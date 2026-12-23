"""Local staging for downloads whose destination is a network/FUSE mount
(Google Drive on Colab, usually reached through a symlink).

A download is written to local disk, verified there, then copied once to
`<dest>.part` and atomically renamed. On an ordinary local disk nothing is
staged (the copy would be pure cost).

`ANIMAFLOW_DOWNLOAD_STAGING`: unset = auto, `off`, or a directory to force
(files go in an `animaflow-staging` folder inside it).

TRADEOFF: a staged partial lives on the runtime's local disk, so it is LOST if
a Colab runtime dies, whereas a partial written straight to Drive survived.
It still survives a ComfyUI restart, a dropped connection and a Retry.

SPACE. A network/FUSE client (Colab's Drive mount) caches what is written to it
on the same local disk, so staging a file of size T for such a destination
needs the rest of the download PLUS T for the copy. That second T stays claimed
until the copy is over. A forced directory with a local destination needs only
the download.

`decide_staging_root` is pure. Everything else is small filesystem work. No
torch/comfy import, stdlib only.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

ENV_VAR = "ANIMAFLOW_DOWNLOAD_STAGING"
STAGING_DIR_NAME = "animaflow-staging"
HEADROOM_BYTES = 2 * 1024 * 1024 * 1024
STALE_AFTER_S = 3 * 24 * 3600
COPY_CHUNK = 4 * 1024 * 1024

# Only files matching this are ever touched by the stale cleanup.
_OURS_RE = re.compile(r"^af-[0-9a-f]{32}\.stage(\.json(\.tmp)?)?$")

# `fuseblk` (ntfs-3g etc.) is a local block device and `fusectl` is not a
# filesystem anyone stores models on.
_LOCAL_FUSE = frozenset({"fuseblk", "fusectl"})
_NETWORK_TYPES = frozenset({
    "nfs", "nfs4", "cifs", "smb", "smb2", "smb3", "smbfs", "9p", "ceph", "glusterfs", "lustre", "davfs", "afs",
})


def parse_mounts(text: str) -> List[Tuple[str, str]]:
    """`/proc/self/mountinfo` or `/proc/mounts` text -> `[(mount_point, fstype)]`."""
    mounts = []
    for line in (text or "").splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        if "-" in fields[5:] and fields[0].isdigit() and fields[1].isdigit():
            dash = fields.index("-", 5)
            if dash + 1 >= len(fields):
                continue
            point, fstype = fields[4], fields[dash + 1]
        else:
            point, fstype = fields[1], fields[2]
        # Spaces and friends are octal-escaped ("\040").
        point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), point)
        mounts.append((point, fstype))
    return mounts


def fs_type_for(path: str, mounts: List[Tuple[str, str]]) -> str:
    """The type of the mount holding `path`: the longest mount-point prefix,
    the later entry winning a tie (it is mounted on top)."""
    best, best_len = "", -1
    for point, fstype in mounts:
        prefix = point.rstrip("/") + "/"
        if (path == point or path.startswith(prefix)) and len(prefix) >= best_len:
            best, best_len = fstype, len(prefix)
    return best


def is_network_fs(fstype: str) -> bool:
    kind = (fstype or "").lower()
    if kind in _LOCAL_FUSE:
        return False
    return kind.startswith("fuse") or kind in _NETWORK_TYPES


def _default_root(tempdir: str) -> str:
    getuid = getattr(os, "getuid", None)
    suffix = f"-{getuid()}" if callable(getuid) else ""
    return os.path.join(tempdir, STAGING_DIR_NAME + suffix)


def decide_staging_root(
    dest_path: str,
    env_value: Optional[str],
    *,
    platform: str,
    mounts_text: str,
    tempdir: str,
    realpath: Callable[[str], str] = os.path.realpath,
) -> Optional[str]:
    """The directory to stage `dest_path` through, or `None` to write beside
    the destination. Judged on the REAL destination (symlinks resolved)."""
    value = (env_value or "").strip()
    if value.lower() == "off":
        return None
    if value:
        return os.path.join(os.path.abspath(os.path.expanduser(value)), STAGING_DIR_NAME)
    if not platform.startswith("linux"):
        return None
    if not is_network_fs(fs_type_for(realpath(dest_path), parse_mounts(mounts_text))):
        return None
    return _default_root(tempdir)


def _read_mounts() -> str:
    for path in ("/proc/self/mountinfo", "/proc/mounts"):
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError:
            continue
    return ""


def _free_space(path: str) -> int:
    return shutil.disk_usage(path).free


# Per staged file, process-wide: (bytes still to download, the copy allowance).
# How simultaneous downloads account for each other; the keys double as "in use".
_reserved: Dict[str, Tuple[int, int]] = {}
_reserved_lock = threading.Lock()


class StagingPolicy:
    """The injectable environment of the staging decision."""

    def __init__(
        self,
        env_value: Optional[str] = None,
        *,
        platform: Optional[str] = None,
        mounts_reader: Callable[[], str] = _read_mounts,
        free_space: Callable[[str], int] = _free_space,
        headroom: int = HEADROOM_BYTES,
        tempdir: Optional[str] = None,
    ):
        self._env_value = env_value
        self._platform = platform
        self._mounts_reader = mounts_reader
        self._free_space = free_space
        self._headroom = headroom
        self._tempdir = tempdir

    def staged_path(self, dest_path: str, source: str) -> Optional[str]:
        """Where `(dest_path, source)` would be staged, or `None`."""
        env_value = self._env_value if self._env_value is not None else os.environ.get(ENV_VAR)
        try:
            root = decide_staging_root(
                dest_path, env_value,
                platform=self._platform or sys.platform,
                mounts_text=self._mounts_reader(),
                tempdir=self._tempdir or tempfile.gettempdir(),
            )
            if root is None:
                return None
            identity = f"{os.path.realpath(dest_path)}\0{source}".encode("utf-8", "surrogateescape")
        except (OSError, ValueError):
            return None
        return os.path.join(root, f"af-{hashlib.sha256(identity).hexdigest()[:32]}.stage")

    def copy_is_cached(self, dest_path: str) -> bool:
        """Whether copying to `dest_path` also costs local disk: its REAL
        location is a network/FUSE mount, however staging was chosen."""
        try:
            mounts = parse_mounts(self._mounts_reader())
            return is_network_fs(fs_type_for(os.path.realpath(dest_path), mounts))
        except (OSError, ValueError):
            return False

    def prepare(self, root: str) -> bool:
        """Create `root` as OUR private directory. Refuses a symlink, a
        non-directory or somebody else's directory."""
        try:
            parent = os.path.dirname(root)
            if parent:
                os.makedirs(parent, exist_ok=True)
            try:
                os.mkdir(root, 0o700)
            except FileExistsError:
                pass
            info = os.lstat(root)
            if not stat.S_ISDIR(info.st_mode):
                return False
            getuid = getattr(os, "getuid", None)
            if callable(getuid):
                if info.st_uid != getuid():
                    return False
                if info.st_mode & 0o077:
                    os.chmod(root, 0o700)
        except OSError:
            return False
        return True

    def reserve(
        self, path: str, remaining: int, copy: int = 0, *, require_copy: bool = True, force: bool = False,
    ) -> bool:
        """Claim `remaining` download bytes plus a `copy` allowance for `path`,
        if they fit alongside every other claim plus the headroom.

        `require_copy=False` only asks the download to fit (a partial worth
        finishing); `force` claims without asking (a finished file that will be
        copied whatever the space). Both still record the copy allowance."""
        claim = (max(0, remaining), max(0, copy))
        with _reserved_lock:
            if not force:
                others = sum(sum(value) for key, value in _reserved.items() if key != path)
                try:
                    free = self._free_space(os.path.dirname(path))
                except OSError:
                    return False
                needed = claim[0] + (claim[1] if require_copy else 0)
                if free < needed + others + self._headroom:
                    return False
            _reserved[path] = claim
        return True

    @staticmethod
    def update(path: str, remaining: int) -> None:
        """Download progress. The copy allowance stays until `release`."""
        with _reserved_lock:
            if path in _reserved:
                _reserved[path] = (max(0, remaining), _reserved[path][1])

    @staticmethod
    def release(path: str) -> None:
        with _reserved_lock:
            _reserved.pop(path, None)


def cleanup_stale(root: str, *, keep: str, now: Callable[[], float] = time.time) -> None:
    """Remove OUR staged files untouched for 3 days. `keep` and anything a
    running download has reserved are left alone."""
    with _reserved_lock:
        busy = set(_reserved) | {keep}
    try:
        names = os.listdir(root)
    except OSError:
        return
    groups: Dict[str, list] = {}
    for name in names:
        if _OURS_RE.match(name):
            groups.setdefault(name.split(".", 1)[0], []).append(os.path.join(root, name))
    cutoff = now() - STALE_AFTER_S
    for stem, paths in groups.items():
        if os.path.join(root, stem + ".stage") in busy:
            continue
        try:
            infos = [os.lstat(p) for p in paths]
            if not all(stat.S_ISREG(i.st_mode) for i in infos) or max(i.st_mtime for i in infos) > cutoff:
                continue
            for path in paths:
                os.remove(path)
        except OSError:
            continue


class CopyCancelled(Exception):
    pass


def copy_file(
    source: str,
    target: str,
    *,
    should_cancel: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[int], None]] = None,
    chunk_size: int = COPY_CHUNK,
) -> int:
    """Copy `source` over `target` (fsynced, closed); returns bytes copied.
    Raises `CopyCancelled` or `OSError`; the caller removes `target`."""
    copied = 0
    with open(source, "rb") as src, open(target, "wb") as dst:
        while True:
            if should_cancel is not None and should_cancel():
                raise CopyCancelled()
            chunk = src.read(chunk_size)
            if not chunk:
                break
            dst.write(chunk)
            copied += len(chunk)
            if on_progress is not None:
                on_progress(copied)
        dst.flush()
        try:
            os.fsync(dst.fileno())
        except OSError as exc:
            # Some FUSE filesystems don't implement fsync at all; a real I/O
            # failure still surfaces.
            import errno

            if exc.errno not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP):
                raise
    return copied

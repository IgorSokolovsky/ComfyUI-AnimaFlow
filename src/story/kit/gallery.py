"""The pictures in ComfyUI's output folder, newest first. Reads only; nothing there is ever changed."""
import os
import time
from pathlib import Path

from .errors import AppError

SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
# EasyMedia's own projects (clips and their frames) and the takes of the "Story Studio (test)" node.
SKIPPED = ("easy_media", "story_studio")
PAGE = 24
MAX_FILES = 20000


def _root(output_dir):
    root = Path(output_dir) if output_dir else None
    if root is None or not root.is_dir():
        raise AppError("ComfyUI's output folder was not found. Check it in Settings, under ComfyUI folders, "
                       "or drop a picture here instead.", 409, "no_folder")
    return root.resolve()


def _files(root):
    waiting, seen = [str(root)], 0
    while waiting:
        try:
            entries = list(os.scandir(waiting.pop()))
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            try:
                if entry.is_dir():
                    if entry.name not in SKIPPED:
                        waiting.append(entry.path)
                elif entry.name.lower().endswith(SUFFIXES):
                    state = entry.stat()
                    seen += 1
                    relative = Path(entry.path).relative_to(root).as_posix()
                    yield {"id": os.fsencode(relative).hex(), "name": entry.name.encode("utf-8", "replace").decode("utf-8"),
                           "time": state.st_mtime}
            except OSError:
                continue
            if seen >= MAX_FILES:
                return


def recent(output_dir, page=0):
    found = sorted(_files(_root(output_dir)), key=lambda row: (row["time"], row["id"]), reverse=True)
    return {"pictures": found[page * PAGE:(page + 1) * PAGE], "more": len(found) > (page + 1) * PAGE,
            "now": time.time()}


def locate(output_dir, picture_id):
    """The file behind an id from recent(), which is its path in the folder written as hex, so it fits in
    an address. Anything outside the folder, or hidden, is refused."""
    root = _root(output_dir)
    missing = AppError("That picture is no longer there.", 404, "not_found")
    try:
        relative = os.fsdecode(bytes.fromhex(picture_id))
    except (TypeError, ValueError):
        raise missing
    if not relative or "\x00" in relative or not relative.lower().endswith(SUFFIXES):
        raise missing
    parts = Path(relative).parts
    if Path(relative).is_absolute() or any(p.startswith(".") or p in SKIPPED for p in parts):
        raise missing
    path = (root / relative).resolve()
    if root not in path.parents or not path.is_file():
        raise missing
    if any(p in SKIPPED for p in path.relative_to(root).parts):  # reached through a link
        raise missing
    return path

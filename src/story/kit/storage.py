"""Atomic JSON files. A disconnect must never leave half a file on Drive."""
import json
import os
import tempfile
from pathlib import Path

from .errors import AppError


class CorruptFile(AppError):
    status = 500
    code = "corrupt_file"


def write_json(path, value):
    write_bytes(path, json.dumps(value, ensure_ascii=False, indent=1).encode("utf-8"))


def write_bytes(path, data):
    """Write to a temporary file in the same folder, fsync, then replace the original."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, str(path))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    _sync_folder(path.parent)


def _sync_folder(folder):
    # Not every file system (Drive's included) can sync a folder; the file is already synced.
    try:
        fd = os.open(str(folder), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def read_json(path):
    """Return the parsed object, None if there is no file, or raise CorruptFile."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise CorruptFile("The file %s is damaged. Story Studio has left it untouched. "
                          "Restore an earlier version from Drive." % path)
    return value

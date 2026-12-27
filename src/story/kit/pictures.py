"""Picture files: which kinds are accepted, one folder per film or character, and small copies.

Small copies need Pillow, which Colab has. Without it the full picture is served instead.
"""
import atexit
import hashlib
import os
import re
import secrets
import shutil
import tempfile
import threading
from collections import namedtuple
from pathlib import Path

from .errors import AppError
from .storage import write_bytes

MAX_PICTURE = 30 * 1024 * 1024
SMALL = 480  # pixels, the longest side
TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}
_ID = re.compile(r"[0-9a-f]{16}")

File = namedtuple("File", "data kind")  # a route returns this to answer with a file instead of JSON


def suffix_of(data):
    """The real type, from the first bytes. The file's name is never trusted."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    raise AppError("Only PNG, JPEG and WebP pictures can be used.", 415, "not_a_picture")


def read_picture(path):
    """Return (bytes, suffix) of a picture on disk."""
    try:
        if os.path.getsize(str(path)) > MAX_PICTURE:
            raise AppError("That picture is larger than 30 MB.", 413, "too_large")
        data = Path(path).read_bytes()
    except OSError:
        raise AppError("That picture is no longer there.", 404, "not_found")
    return data, suffix_of(data)


class Pictures:
    """Works on a "pictures" folder that Projects or Library hands out."""

    def add(self, folder, data):
        if len(data) > MAX_PICTURE:
            raise AppError("That picture is larger than 30 MB.", 413, "too_large")
        suffix = suffix_of(data)
        if suffix == ".png" and b"IEND" not in data[-64:]:
            raise AppError("That picture is not complete. ComfyUI may still be saving it: try again in a moment.")
        picture_id = secrets.token_hex(8)
        write_bytes(folder / (picture_id + suffix), data)
        return {"id": picture_id}

    def path(self, folder, picture_id):
        if isinstance(picture_id, str) and _ID.fullmatch(picture_id):
            for suffix in TYPES:
                path = folder / (picture_id + suffix)
                if path.is_file():
                    return path
        raise AppError("That picture is no longer there.", 404, "not_found")

    def mark_minor(self, folder, picture_id):
        """A marker beside the file: it shows someone who is or may be under 18. Never removed."""
        write_bytes(folder / (picture_id + ".minor"), b"")

    def is_marked(self, path):
        return path.with_suffix(".minor").exists()

    def input_name(self, path, name):
        """What send() will call the file, known before anything is copied."""
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower() if isinstance(name, str) else "").strip("-")[:40]
        return "storykit-%s-%s%s" % (slug or "picture", path.stem[:6], path.suffix)

    def send(self, path, input_dir, name):
        """Copy a picture into ComfyUI's input folder. Load Image only lists that folder itself, so no
        subfolder. The id in the name means a file is never replaced by a different picture."""
        folder = Path(input_dir) if input_dir else None
        if folder is None or not folder.is_dir():
            raise AppError("ComfyUI's input folder was not found. Check it in Settings, under ComfyUI folders.",
                           409, "no_folder")
        target = folder / self.input_name(path, name)
        data, _ = read_picture(path)
        if not target.is_file() or target.stat().st_size != len(data):
            write_bytes(target, data)
        return {"file": target.name}


class Small:
    """Small copies for lists and the timeline, kept beside the program and not on Drive."""

    def __init__(self):
        self._folder = None
        self._busy = threading.Semaphore(2)  # large pictures take a lot of memory

    def file(self, path):
        try:
            state = os.stat(str(path))
        except OSError:
            raise AppError("That picture is no longer there.", 404, "not_found")
        key = hashlib.sha256(("%s|%d|%d" % (path, state.st_mtime_ns, state.st_size)).encode("utf-8", "replace")).hexdigest()
        with self._busy:
            if self._folder is None:
                self._folder = tempfile.mkdtemp(prefix="storykit-small-")
                atexit.register(shutil.rmtree, self._folder, ignore_errors=True)
            kept = Path(self._folder) / (key + ".jpg")
            if not kept.is_file() and not self._make(path, kept):
                data, suffix = read_picture(path)
                return File(data, TYPES[suffix])
            return File(kept.read_bytes(), "image/jpeg")

    @staticmethod
    def _make(path, target):
        try:
            from PIL import Image
        except ImportError:
            return False
        read_picture(path)  # refuses anything that is not one of the accepted kinds
        try:
            with Image.open(str(path), formats=("PNG", "JPEG", "WEBP")) as picture:
                picture.thumbnail((SMALL, SMALL))
                picture.convert("RGB").save(str(target) + ".part", "JPEG", quality=82)
            os.replace(str(target) + ".part", str(target))
            return True
        except Exception:  # damaged or huge: the full file is served and the browser decides
            return False

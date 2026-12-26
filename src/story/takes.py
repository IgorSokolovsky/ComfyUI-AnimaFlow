"""Keep every clip and picture the test makes, under names that are never reused."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading

_PROJECT_NAME = re.compile(r"[a-z0-9_-]{1,40}")
_SOURCE_NAME = re.compile(r"video_(\d+)_(\d+)\.mp4")
_TAKE_NAME = re.compile(r"clip_(\d+)_take_(\d+)\.mp4")
_STATE_FILE = "takes.json"
_LOCK = threading.Lock()


class TakeError(Exception):
    """A problem the user can understand."""


def _check_project(project):
    if not isinstance(project, str) or not _PROJECT_NAME.fullmatch(project):
        raise TakeError("The project name is not valid.")


def _inside(base, *parts):
    """The real path of base/parts, refused if it leaves base."""
    root = os.path.realpath(base)
    path = os.path.realpath(os.path.join(root, *parts))
    if os.path.commonpath([root, path]) != root:
        raise TakeError("That file is outside the allowed folder.")
    return path


def _copy_atomic(source, target):
    handle, temp = tempfile.mkstemp(dir=os.path.dirname(target), suffix=".tmp")
    os.close(handle)
    try:
        shutil.copyfile(source, temp)
        os.replace(temp, target)
    finally:
        if os.path.exists(temp):
            os.remove(temp)


def _write_json(path, data):
    handle, temp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        json.dump(data, stream)
    os.replace(temp, path)


def _read_state(path):
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
        return {"next": dict(data["next"]), "seen": list(data["seen"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"next": {}, "seen": []}


def list_takes(output_dir, project):
    """The kept takes, in clip and take order."""
    _check_project(project)
    subfolder = f"story_studio/{project}"
    folder = _inside(output_dir, "story_studio", project)
    if not os.path.isdir(folder):
        return []
    takes = []
    for name in os.listdir(folder):
        match = _TAKE_NAME.fullmatch(name)
        if match:
            takes.append({
                "clip": int(match.group(1)),
                "take": int(match.group(2)),
                "filename": name,
                "subfolder": subfolder,
            })
    return sorted(takes, key=lambda t: (t["clip"], t["take"]))


def keep_takes(output_dir, project):
    """Copy every clip EasyMedia has written that is not kept yet."""
    _check_project(project)
    source_dir = _inside(output_dir, "easy_media", "projects", project)
    if not os.path.isdir(source_dir):
        return []
    with _LOCK:
        target_dir = _inside(output_dir, "story_studio", project)
        os.makedirs(target_dir, exist_ok=True)
        state_path = os.path.join(target_dir, _STATE_FILE)
        state = _read_state(state_path)

        found = []
        for name in os.listdir(source_dir):
            match = _SOURCE_NAME.fullmatch(name)
            if not match:
                continue
            try:
                path = _inside(source_dir, name)
                stat = os.stat(path)
            except (TakeError, OSError):
                continue
            if stat.st_size:
                found.append((stat.st_mtime_ns, int(match.group(1)) + 1, stat.st_size, path))

        existing = list_takes(output_dir, project)
        added = []
        for mtime, clip, size, path in sorted(found):
            key = f"{clip}:{size}:{mtime}"
            if key in state["seen"]:
                continue
            highest = max((t["take"] for t in existing if t["clip"] == clip), default=0)
            take = max(highest + 1, int(state["next"].get(str(clip), 1)))
            name = f"clip_{clip}_take_{take}.mp4"
            _copy_atomic(path, os.path.join(target_dir, name))
            state["next"][str(clip)] = take + 1
            state["seen"].append(key)
            _write_json(state_path, state)
            existing.append({"clip": clip, "take": take})
            added.append(name)
        return added


def use_picture(output_dir, input_dir, filename, subfolder):
    """Copy the made picture into the input folder and return its new name."""
    if (
        not isinstance(filename, str)
        or not isinstance(subfolder, str)
        or filename != os.path.basename(filename)
        or "\\" in filename
        or "\0" in filename + subfolder
        or filename.startswith(".")
        or not filename.lower().endswith(".png")
    ):
        raise TakeError("The picture name is not valid.")
    parts = [p for p in subfolder.split("/") if p]
    if os.path.isabs(subfolder) or "\\" in subfolder or any(p in (".", "..") for p in parts):
        raise TakeError("The picture folder is not valid.")
    source = _inside(output_dir, *parts, filename)
    if not os.path.isfile(source):
        raise TakeError("The picture was not found in the output folder.")
    with open(source, "rb") as stream:
        digest = hashlib.sha256(stream.read()).hexdigest()[:10]
    name = f"storystudio-test-{digest}.png"
    os.makedirs(input_dir, exist_ok=True)
    _copy_atomic(source, _inside(input_dir, name))
    return name

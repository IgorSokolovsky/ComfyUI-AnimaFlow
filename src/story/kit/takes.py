"""Takes: made clips, kept beside ComfyUI's output, and what EasyMedia says about them.

EasyMedia's project.json is only read. A finished run is found there and its video is copied.
"""
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from ..takes import _copy_atomic
from .storage import CorruptFile, read_json, write_json

SCHEMA_VERSION = 1
KEEP_PENDING = 7 * 24 * 3600
_ID = re.compile(r"[0-9a-f]{16}")
_PROJECT = re.compile(r"story-[0-9a-f]{8}-[a-z0-9]{4,24}")
_CLIP = re.compile(r"[a-z0-9]{4,24}")
_LOCK = threading.RLock()


def video_path(project, name):
    """As EasyMedia's routes want it: relative to the output folder."""
    return "easy_media/projects/%s/%s" % (project, name)


def easy_folder(output_dir, project):
    return Path(output_dir) / "easy_media" / "projects" / project


def prompt_mark(text):
    """FNV-1a over the code points, as film.mjs marks things, so the page can notice a hand edit."""
    mark = 2166136261
    for letter in text:
        mark = ((mark ^ ord(letter)) * 16777619) & 0xFFFFFFFF
    return "%x" % mark


def generations(output_dir, project, index):
    """EasyMedia's saved generations of one segment: {number: record}."""
    path = easy_folder(output_dir, project) / "project.json"
    try:
        found = json.loads(path.read_text(encoding="utf-8"))["segments"][str(index)]["generations"]
        name = re.compile(r"video_%d_[0-9]+\.mp4" % index)
        return {key: record for key, record in found.items()
                if isinstance(record, dict) and name.fullmatch(str(record.get("video")))}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def stamp(record):
    value = record.get("updated_at")
    return value if isinstance(value, (int, float)) else 0


def continuable(output_dir, take):
    """Its generation is still there with the same seed, so a clip can carry on from it."""
    for record in generations(output_dir, take["project"], take["index"]).values():
        if (video_path(take["project"], record["video"]) == take["video"] and record.get("seed") == take["seed"]
                and (Path(output_dir) / take["video"]).is_file()):
            return True
    return False


def _valid(entry):
    return (isinstance(entry, dict) and _PROJECT.fullmatch(str(entry.get("project")))
            and _CLIP.fullmatch(str(entry.get("clip"))) and _ID.fullmatch(str(entry.get("run")))
            and isinstance(entry.get("index"), int) and isinstance(entry.get("lane"), list))


class Takes:
    def __init__(self, clock=time.time):
        self.clock = clock

    def folder(self, output_dir, film_id):
        return Path(output_dir) / "story_studio" / film_id

    def _read(self, path):
        data = read_json(path)
        if data is None:
            return {"schema_version": SCHEMA_VERSION, "next": {}, "takes": [], "pending": []}
        if not (data.get("schema_version") == SCHEMA_VERSION and isinstance(data.get("next"), dict)
                and isinstance(data.get("takes"), list) and isinstance(data.get("pending"), list)
                and all(_valid(entry) for entry in data["takes"] + data["pending"])):
            raise CorruptFile("The file %s is damaged. Story Studio has left it untouched." % path)
        return data

    def add_pending(self, output_dir, film_id, entry):
        """Remember a queued run. Returns its id."""
        path = self.folder(output_dir, film_id) / "takes.json"
        with _LOCK:
            state = self._read(path)
            run = secrets.token_hex(8)
            state["pending"].append(dict(entry, run=run, queued=self.clock()))
            write_json(path, state)
        return run

    def collect(self, output_dir, film_id):
        """Copy every finished run that is not kept yet. Returns the takes."""
        folder = self.folder(output_dir, film_id)
        path = folder / "takes.json"
        with _LOCK:
            state = self._read(path)
            now, changed, waiting = self.clock(), False, []
            # The newest first: a generation belongs to the last run queued before it was written.
            for run in sorted(state["pending"], key=lambda entry: entry["queued"], reverse=True):
                record = self._result(output_dir, state["takes"], run)
                if record is None:
                    if now - run["queued"] < KEEP_PENDING:
                        waiting.append(run)
                    else:
                        changed = True
                    continue
                number = state["next"].get(run["clip"], 1)
                name = "%s_take_%d.mp4" % (run["clip"], number)
                folder.mkdir(parents=True, exist_ok=True)
                _copy_atomic(str(Path(output_dir) / video_path(run["project"], record["video"])), str(folder / name))
                take = {key: value for key, value in run.items() if key != "queued"}
                take.update(id=secrets.token_hex(8), n=number, file=name, at=now, updated_at=stamp(record),
                            video=video_path(run["project"], record["video"]))
                state["takes"].append(take)
                state["next"][run["clip"]] = number + 1
                state["pending"] = [entry for entry in state["pending"] if entry["run"] != run["run"]]
                write_json(path, state)  # at once, so a lost connection cannot collect it twice
                changed = False
            if changed:
                state["pending"] = [entry for entry in state["pending"] if entry in waiting]
                write_json(path, state)
            return state["takes"]

    def _result(self, output_dir, takes, run):
        claimed = {(take["video"], take["updated_at"]) for take in takes}
        found = [record for record in generations(output_dir, run["project"], run["index"]).values()
                 if record.get("seed") == run["seed"] and stamp(record) > run["queued"]
                 and (video_path(run["project"], record["video"]), stamp(record)) not in claimed
                 and (Path(output_dir) / video_path(run["project"], record["video"])).is_file()]
        return min(found, key=stamp) if found else None

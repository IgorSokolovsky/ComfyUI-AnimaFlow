"""The user's workflow for each job, kept in one file beside the films."""
import json
import re
import threading
import time
from pathlib import Path

from .errors import AppError
from .storage import CorruptFile, read_json, write_json

SCHEMA_VERSION = 1
JOBS = ("picture", "edit", "sheet", "video")
SOURCES = ("saved", "stored")
MAX_PROMPT_BYTES = 2 * 1024 * 1024
_SHOWN = ("source", "name", "path", "at")


def clean_path(path):
    """A workflow file the page saved, relative to ComfyUI's workflows folder."""
    if (not isinstance(path, str) or len(path) > 500 or not path.endswith(".json")
            or "\\" in path or "\x00" in path or re.match(r"[A-Za-z]:", path)
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise AppError("The workflow's file path is not valid.")
    return path


class Workflows:
    def __init__(self, data_dir, clock=time.time):
        self.path = Path(data_dir) / "workflows.json"
        self.clock = clock
        self._mutex = threading.RLock()

    def _stored(self):
        data = read_json(self.path)
        if data is None:
            return {}
        entries = data.get("workflows")
        if (data.get("schema_version") != SCHEMA_VERSION or not isinstance(entries, dict)
                or not all(job in JOBS and isinstance(entry, dict) and entry.get("source") in SOURCES
                           and (entry["source"] == "saved" or isinstance(entry.get("prompt"), dict))
                           for job, entry in entries.items())):
            raise CorruptFile("The file %s is damaged. Story Studio has left it untouched." % self.path)
        return entries

    def listing(self):
        try:
            entries, problem = self._stored(), ""
        except CorruptFile as error:
            entries, problem = {}, error.message
        return {"workflows": {job: {name: entries[job].get(name, "") for name in _SHOWN} if job in entries else None
                              for job in JOBS},
                "problem": problem}

    def entry(self, job):
        entry = self._stored().get(job)
        if entry is None:
            names = {"picture": "new pictures", "edit": "changing pictures", "sheet": "character sheets",
                     "video": "video clips"}
            raise AppError("No workflow is chosen for %s. Choose one first." % names[job], 400, "no_workflow")
        return entry

    def stored_prompt(self, job):
        entry = self._stored().get(job)
        if entry is None or entry["source"] != "stored":
            raise AppError("Not found.", 404, "not_found")
        return entry["prompt"]

    def save(self, job, source, name, path, prompt):
        entry = {"source": source, "name": name, "path": path, "at": self.clock()}
        if source == "stored":
            if len(json.dumps(prompt, ensure_ascii=False).encode("utf-8", "replace")) > MAX_PROMPT_BYTES:
                raise AppError("That workflow is larger than 2 MB.", 413, "too_large")
            entry["prompt"] = prompt
        with self._mutex:
            entries = self._stored()  # raises on a damaged file, so it is never overwritten
            entries[job] = entry
            write_json(self.path, {"schema_version": SCHEMA_VERSION, "workflows": entries})

    def delete(self, job):
        with self._mutex:
            entries = self._stored()
            if entries.pop(job, None) is not None:
                write_json(self.path, {"schema_version": SCHEMA_VERSION, "workflows": entries})

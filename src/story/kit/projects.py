"""One main JSON file per project, with a revision number against stale saves."""
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from .errors import AppError
from .film import SCHEMA_VERSION, clean_film, from_stage_1
from .locks import Locks
from .storage import CorruptFile, read_json, write_json

_ID = re.compile(r"[0-9a-f]{16}")


class Projects:
    def __init__(self, data_dir, clock=time.time):
        self.root = Path(data_dir) / "projects"
        self.trash = Path(data_dir) / "trash"
        self.clock = clock
        self.locks = Locks(clock)
        self._mutex = threading.RLock()

    def folder(self, project_id):
        if not isinstance(project_id, str) or not _ID.fullmatch(project_id):
            raise AppError("Unknown project.", 404, "not_found")
        return self.root / project_id

    def _existing(self, project_id):
        folder = self.folder(project_id)
        if not (folder / "project.json").is_file():
            raise AppError("Unknown project.", 404, "not_found")
        return folder

    def load(self, project_id):
        path = self._existing(project_id) / "project.json"
        data = read_json(path)
        version = data.get("schema_version")
        if isinstance(version, int) and version > SCHEMA_VERSION:
            raise AppError("This project was saved by a newer version. Update Story Studio.",
                           409, "newer_schema")
        if version not in range(1, SCHEMA_VERSION + 1) or not isinstance(data.get("revision"), int):
            raise CorruptFile("The file %s is damaged. Story Studio has left it untouched." % path)
        try:
            fields = clean_film(from_stage_1(data) if version == 1 else data)
        except AppError:
            raise CorruptFile("The file %s is damaged. Story Studio has left it untouched." % path)
        kept = {name: data[name] for name in ("id", "revision", "created", "updated") if name in data}
        return dict(kept, schema_version=version, **fields)

    def list(self):
        found = []
        if self.root.is_dir():
            for folder in self.root.iterdir():
                if not _ID.fullmatch(folder.name) or not (folder / "project.json").is_file():
                    continue
                try:
                    data = self.load(folder.name)
                    found.append({"id": folder.name, "title": data["title"], "type": data["type"], "minutes": data["minutes"],
                                  "scenes": len(data["scenes"]),
                                  "updated": data.get("updated", 0), "problem": ""})
                except AppError as error:
                    found.append({"id": folder.name, "title": "", "type": "", "updated": 0,
                                  "problem": error.message})
        return sorted(found, key=lambda item: item["updated"], reverse=True)

    def create(self, title):
        fields = clean_film({"title": title})
        project_id = secrets.token_hex(8)
        now = self.clock()
        data = dict(fields, schema_version=SCHEMA_VERSION, id=project_id, revision=1,
                    created=now, updated=now)
        write_json(self.root / project_id / "project.json", data)
        return data

    def save(self, project_id, token, revision, raw_fields):
        fields = clean_film(raw_fields)
        with self._mutex:
            folder = self._existing(project_id)
            self.locks.require(folder, token)
            data = self.load(project_id)
            if revision != data["revision"]:
                raise AppError("A newer version of this project was saved elsewhere. Your text was "
                               "not saved. Copy what you need, then load the saved version.",
                               409, "stale_revision")
            if data["schema_version"] == 1:  # keep the stage 1 file beside the new one
                shutil.copyfile(str(folder / "project.json"), str(folder / "project.stage1.json"))
            data.update(fields, schema_version=SCHEMA_VERSION, revision=data["revision"] + 1, updated=self.clock())
            write_json(folder / "project.json", data)
            return data

    def pictures_folder(self, project_id, token=None, change=False):
        with self._mutex:
            folder = self._existing(project_id)
            if change:
                self.locks.require(folder, token)
            return folder / "pictures"

    def delete(self, project_id, token):
        """Move the project to the trash folder, so a mistake can be undone by hand on Drive."""
        with self._mutex:
            folder = self._existing(project_id)
            if not self.locks.acquire(folder, token)["held"]:
                raise AppError("This project is open in another tab or session. Close it there, or "
                               "wait 3 minutes, then delete it.", 409, "locked")
            self.trash.mkdir(parents=True, exist_ok=True)
            name = "%s-%d-%s" % (project_id, self.clock(), secrets.token_hex(2))
            os.rename(str(folder), str(self.trash / name))

    def acquire_lock(self, project_id, token, takeover=False):
        with self._mutex:
            return self.locks.acquire(self._existing(project_id), token, takeover)

    def heartbeat(self, project_id, token):
        with self._mutex:
            self.locks.refresh(self._existing(project_id), token)

    def release_lock(self, project_id, token):
        with self._mutex:
            self.locks.release(self._existing(project_id), token)

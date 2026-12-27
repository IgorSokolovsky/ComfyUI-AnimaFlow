"""My characters: people made outside any film. One folder each, with their pictures beside them."""
import os
import re
import secrets
import threading
import time
from pathlib import Path

from .errors import AppError
from .film import clean_person, clean_pictures
from .safety.ages import is_adult_field
from .storage import CorruptFile, read_json, write_json

SCHEMA_VERSION = 2  # 1 had no pictures
_ID = re.compile(r"[0-9a-f]{16}")


def is_minor(person):
    return bool(person.get("minor")) or not is_adult_field(person["age"])


class Library:
    def __init__(self, data_dir, clock=time.time):
        self.root = Path(data_dir) / "characters"
        self.trash = Path(data_dir) / "trash"
        self.clock = clock
        self._mutex = threading.RLock()

    def _file(self, person_id):
        if not isinstance(person_id, str) or not _ID.fullmatch(person_id):
            raise AppError("Unknown character.", 404, "not_found")
        return self.root / person_id / "character.json"

    def load(self, person_id):
        path = self._file(person_id)
        data = read_json(path)
        if data is None:
            raise AppError("Unknown character.", 404, "not_found")
        damaged = CorruptFile("The file %s is damaged. Story Studio has left it untouched." % path)
        version = data.get("schema_version")
        if isinstance(version, int) and version > SCHEMA_VERSION:
            raise AppError("This character was saved by a newer version. Update Story Studio.", 409, "newer_schema")
        if version not in (1, SCHEMA_VERSION) or not isinstance(data.get("revision"), int):
            raise damaged
        try:
            return dict(data, **clean_person(data), **clean_pictures(data))
        except AppError:
            raise damaged

    def list(self):
        found = []
        if self.root.is_dir():
            for folder in self.root.iterdir():
                if _ID.fullmatch(folder.name) and (folder / "character.json").is_file():
                    try:
                        found.append(self.load(folder.name))
                    except AppError as error:
                        found.append({"id": folder.name, "name": "", "age": "", "problem": error.message})
        return sorted(found, key=lambda row: (row["name"].casefold(), row["id"]))

    @staticmethod
    def _checked(raw):
        if not isinstance(raw, dict):
            raise AppError("The character data is missing.")
        person = dict(clean_person(raw), **clean_pictures(raw))
        if not person["name"].strip():
            raise AppError("Give the character a name.")
        return person

    def create(self, raw):
        person = self._checked(raw)
        person_id, now = secrets.token_hex(8), self.clock()
        data = dict(person, schema_version=SCHEMA_VERSION, id=person_id, revision=1, created=now, updated=now)
        write_json(self._file(person_id), data)
        return data

    def save(self, person_id, revision, raw):
        person = self._checked(raw)
        with self._mutex:
            data = self.load(person_id)
            if revision != data["revision"]:
                raise AppError("This character was changed in another tab. Open it again to see the "
                               "saved version.", 409, "stale_revision")
            data.update(person, schema_version=SCHEMA_VERSION, minor=data["minor"] or person["minor"],
                        revision=data["revision"] + 1, updated=self.clock())
            write_json(self._file(person_id), data)
            return data

    def pictures_folder(self, person_id):
        path = self._file(person_id)
        if not path.is_file():
            raise AppError("Unknown character.", 404, "not_found")
        return path.parent / "pictures"

    def delete(self, person_id):
        """Move to the trash folder. Films keep their own copy, so none of them changes."""
        with self._mutex:
            folder = self._file(person_id).parent
            if not folder.is_dir():
                raise AppError("Unknown character.", 404, "not_found")
            self.trash.mkdir(parents=True, exist_ok=True)
            name = "character-%s-%d-%s" % (person_id, self.clock(), secrets.token_hex(2))
            os.rename(str(folder), str(self.trash / name))

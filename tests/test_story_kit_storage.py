"""Atomic saves, revisions, damaged files and locks."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from story_kit_helpers import fields

from src.story.kit.errors import AppError
from src.story.kit.film import SCHEMA_VERSION
from src.story.kit.projects import Projects
from src.story.kit.storage import CorruptFile, read_json, write_json

A, B = "a" * 32, "b" * 32


class Case(unittest.TestCase):
    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix="storykit-test-"))
        self.addCleanup(shutil.rmtree, str(self.data), ignore_errors=True)
        self.now = 1000.0
        self.projects = Projects(self.data, clock=lambda: self.now)
        self.id = self.projects.create("Harbour")["id"]
        self.file = self.data / "projects" / self.id / "project.json"
        self.projects.acquire_lock(self.id, A)

    def code(self, function, *args):
        with self.assertRaises(AppError) as caught:
            function(*args)
        return caught.exception.code


class Saving(Case):
    def test_save_survives_a_new_helper(self):
        self.projects.save(self.id, A, 1, fields("One.", [("Anna", "")]))
        loaded = Projects(self.data).load(self.id)
        self.assertEqual((loaded["idea"], loaded["revision"]), ("One.", 2))
        self.assertEqual([(p["name"], p["age"]) for p in loaded["characters"]], [("Anna", "")])
        self.assertEqual(loaded["schema_version"], SCHEMA_VERSION)

    def test_failed_replace_keeps_the_original(self):
        before = self.file.read_bytes()
        with mock.patch("os.replace", side_effect=OSError("disconnected")):
            with self.assertRaises(OSError):
                self.projects.save(self.id, A, 1, fields("Two."))
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(list(self.file.parent.glob("*.tmp")), [])

    def test_temporary_file_is_synced_in_the_same_folder(self):
        with mock.patch("os.fsync", wraps=os.fsync) as sync, \
                mock.patch("os.replace", wraps=os.replace) as replace:
            write_json(self.data / "x.json", {})
        self.assertTrue(sync.called)
        self.assertEqual(Path(replace.call_args[0][0]).parent, self.data)

    def test_stale_revision_is_refused(self):
        self.projects.save(self.id, A, 1, fields("First."))
        self.assertEqual(self.code(self.projects.save, self.id, A, 1, fields("Old.")),
                         "stale_revision")
        self.assertEqual(self.projects.load(self.id)["idea"], "First.")

    def test_corrupt_file_is_never_overwritten(self):
        for junk in (b'{"schema_version": 1, "revi', b"\xff\xfe", b"[]", b"",
                     b'{"schema_version":1,"revision":1,"characters":5}'):
            self.file.write_bytes(junk)
            with self.assertRaises(CorruptFile):
                self.projects.load(self.id)
            self.assertEqual(self.code(self.projects.save, self.id, A, 1, fields("New.")),
                             "corrupt_file")
            self.assertEqual(self.file.read_bytes(), junk)
        self.assertTrue(self.projects.list()[0]["problem"])

    def test_newer_schema_is_refused(self):
        data = read_json(self.file)
        write_json(self.file, dict(data, schema_version=SCHEMA_VERSION + 1))
        self.assertEqual(self.code(self.projects.load, self.id), "newer_schema")

    def test_stage_1_project_opens_and_is_kept(self):
        old = {"schema_version": 1, "id": self.id, "revision": 4, "created": 1, "updated": 2, "title": "Old",
               "type": "anime", "story": "A long story.", "characters": [{"name": "Anna", "age": "35"}]}
        write_json(self.file, old)
        film = self.projects.load(self.id)
        self.assertEqual((film["idea"], film["type"], film["scenes"]), ("A long story.", "anime", []))
        self.assertEqual((film["characters"][0]["name"], film["characters"][0]["age"]), ("Anna", "35"))
        self.assertNotIn("story", film)
        self.assertEqual(self.projects.list()[0]["title"], "Old")
        self.assertEqual(self.projects.save(self.id, A, 4, film)["schema_version"], SCHEMA_VERSION)
        self.assertEqual(read_json(self.file.parent / "project.stage1.json"), old)
        self.assertEqual(self.projects.load(self.id)["idea"], "A long story.")

    def test_bad_ids(self):
        for bad in ("..", "../x", "A" * 16, "0" * 15, "", None):
            self.assertEqual(self.code(self.projects.load, bad), "not_found")


class Locking(Case):
    def test_second_session_is_refused_until_expiry(self):
        self.now += 179
        self.assertFalse(self.projects.acquire_lock(self.id, B)["held"])
        self.assertEqual(self.code(self.projects.save, self.id, B, 1, fields("B.")), "lock_lost")
        self.now += 2
        self.assertTrue(self.projects.acquire_lock(self.id, B)["held"])
        self.assertEqual(self.code(self.projects.save, self.id, A, 1, fields("A.")), "lock_lost")

    def test_heartbeat_keeps_the_lock(self):
        for _ in range(10):
            self.now += 30
            self.projects.heartbeat(self.id, A)
        self.assertFalse(self.projects.acquire_lock(self.id, B)["held"])

    def test_manual_takeover(self):
        self.assertTrue(self.projects.acquire_lock(self.id, B, takeover=True)["held"])
        self.assertEqual(self.code(self.projects.heartbeat, self.id, A), "lock_lost")
        self.projects.save(self.id, B, 1, fields("B."))

    def test_unclaimed_expired_lock_still_belongs_to_owner(self):
        self.now += 1000
        self.projects.save(self.id, A, 1, fields("Back."))

    def test_release(self):
        self.projects.release_lock(self.id, B)
        self.assertFalse(self.projects.acquire_lock(self.id, B)["held"])
        self.projects.release_lock(self.id, A)
        self.assertTrue(self.projects.acquire_lock(self.id, B)["held"])
        self.assertEqual(self.code(self.projects.save, self.id, A, 1, fields()), "lock_lost")

    def test_late_release_after_reload_does_not_lose_the_lock(self):
        self.projects.acquire_lock(self.id, A)
        self.projects.release_lock(self.id, A)
        self.projects.heartbeat(self.id, A)
        self.assertFalse(self.projects.acquire_lock(self.id, B)["held"])
        self.projects.save(self.id, A, 1, fields("Kept."))

    def test_unlocked_project_still_refuses_a_stale_save(self):
        self.projects.save(self.id, A, 1, fields("First."))
        self.projects.release_lock(self.id, A)
        self.assertEqual(self.code(self.projects.save, self.id, B, 1, fields("Old.")),
                         "stale_revision")

    def test_delete_moves_to_trash(self):
        self.assertEqual(self.code(self.projects.delete, self.id, B), "locked")
        self.projects.delete(self.id, A)
        self.assertEqual(self.projects.list(), [])
        self.assertEqual(self.code(self.projects.save, self.id, A, 1, fields()), "not_found")
        kept = list(self.projects.trash.glob("*/project.json"))
        self.assertEqual(len(kept), 1)
        self.assertEqual(read_json(kept[0])["id"], self.id)

    def test_damaged_lock_needs_takeover(self):
        (self.file.parent / "lock.json").write_text("{")
        self.assertFalse(self.projects.acquire_lock(self.id, A)["held"])
        self.assertTrue(self.projects.acquire_lock(self.id, A, takeover=True)["held"])

    def test_bad_token(self):
        for bad in (None, "", "short", "x" * 100):
            self.assertEqual(self.code(self.projects.acquire_lock, self.id, bad), "bad_request")


if __name__ == "__main__":
    unittest.main()

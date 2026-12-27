"""The data folder, ComfyUI's folders, settings.json, the one context per process and the aiohttp route."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import asyncio
import contextlib
import io
import json
import shutil
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from story_kit_helpers import KEY, ROOT

from src.story import kit_api
from src.story.kit.settings import Settings
from src.story.kit.storage import CorruptFile

HEADERS = {"X-Story-Studio": "1"}


class Folder(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="storykit-test-")).resolve()
        self.addCleanup(shutil.rmtree, str(self.root), ignore_errors=True)
        self.data = self.root / "data"
        self.data.mkdir()
        for name in ("input", "output", "user"):
            (self.root / name).mkdir()
        self.folder_paths = types.SimpleNamespace(
            get_input_directory=lambda: str(self.root / "input"),
            get_output_directory=lambda: str(self.root / "output"),
            get_user_directory=lambda: str(self.root / "user"))

    def build(self, **env):
        env.setdefault("STORY_STUDIO_DATA", str(self.data))
        return kit_api.build_context(env, self.folder_paths, drive=str(self.root / "drive"))


class DataFolder(Folder):
    def choose(self, env=None, mounted=False):
        drive = str(self.root / "drive")
        with mock.patch("os.path.ismount", lambda path: mounted and path == drive):
            return kit_api.choose_data_dir(env or {}, self.folder_paths.get_user_directory, drive)

    def test_the_environment_wins(self):
        (self.root / "drive" / "MyDrive").mkdir(parents=True)
        self.assertEqual(self.choose({"STORY_STUDIO_DATA": str(self.data)}, True), str(self.data))

    def test_a_mounted_drive(self):
        (self.root / "drive" / "MyDrive").mkdir(parents=True)
        self.assertEqual(self.choose(mounted=True), str(self.root / "drive" / "MyDrive" / "StoryKit"))

    def test_otherwise_the_user_folder(self):
        fallback = str(self.root / "user" / "story_studio")
        self.assertEqual(self.choose(mounted=True), fallback)  # no MyDrive
        (self.root / "drive" / "MyDrive").mkdir(parents=True)
        self.assertEqual(self.choose(), fallback)  # a leftover folder, nothing mounted
        self.assertEqual(self.choose({"STORY_STUDIO_DATA": " "}), fallback)


class ComfyFolders(Folder):
    def test_defaults(self):
        values = self.build().settings.values()
        self.assertEqual((values["input_dir"], values["output_dir"]),
                         (str(self.root / "input"), str(self.root / "output")))

    def test_an_existing_saved_folder_wins(self):
        mine = self.root / "mine"
        mine.mkdir()
        (self.data / "settings.json").write_text(json.dumps({"input_dir": str(mine)}))
        self.assertEqual(self.build().settings.values()["input_dir"], str(mine))

    def test_a_missing_saved_folder_falls_back_and_stays_in_the_file(self):
        stored = {"input_dir": "/no/such/input", "output_dir": "/no/such/output"}
        (self.data / "settings.json").write_text(json.dumps(stored))
        context = self.build()
        shown = context.settings.public()["values"]
        self.assertEqual((shown["input_dir"], shown["output_dir"]),
                         (str(self.root / "input"), str(self.root / "output")))
        context.settings.update({"story_model": "a/one"})
        saved = json.loads((self.data / "settings.json").read_text())
        self.assertEqual({name: saved[name] for name in stored}, stored)

    def test_without_a_default_a_missing_folder_is_empty(self):
        (self.data / "settings.json").write_text(json.dumps({"input_dir": "/no/such/input"}))
        self.assertEqual(Settings(self.data).values()["input_dir"], "")


class SettingsFile(Folder):
    def test_missing_key_is_explained_by_a_known_code_only(self):
        self.assertEqual(Settings(self.data, key_problem="no_access").key_status(),
                         {"set": False, "source": "", "problem": "no_access"})
        self.assertEqual(Settings(self.data, key_problem="sk-x").key_status()["problem"], "")
        self.assertEqual(Settings(self.data, env_key="k" * 20, key_problem="empty")
                         .key_status()["problem"], "")

    def test_persisted_without_the_key(self):
        settings = Settings(self.data, env_key=KEY, comfy_input="/default")
        settings.update({"prompt_format": "official", "prompt_model": "a/b"})
        again = Settings(self.data, comfy_input="/default").values()
        self.assertEqual((again["prompt_format"], again["prompt_model"], again["input_dir"]),
                         ("official", "a/b", "/default"))
        self.assertNotIn(KEY, (self.data / "settings.json").read_text())

    def test_damaged_file_is_not_overwritten(self):
        (self.data / "settings.json").write_text("{oops")
        settings = Settings(self.data)
        self.assertTrue(settings.public()["problem"])
        with self.assertRaises(CorruptFile):
            settings.update({"prompt_model": "a/b"})
        self.assertEqual((self.data / "settings.json").read_text(), "{oops")


class EnvironmentKey(Folder):
    def test_read_and_left_alone(self):
        env = {"OPENROUTER_API_KEY": KEY, "STORY_STUDIO_DATA": str(self.data)}
        context = kit_api.build_context(env, self.folder_paths)
        self.assertEqual(env["OPENROUTER_API_KEY"], KEY)
        self.assertEqual(context.settings.key_status(),
                         {"set": True, "source": "environment", "problem": ""})

    def test_never_on_disk_or_in_answers(self):
        context = self.build(OPENROUTER_API_KEY=KEY)
        answers = []
        for method, path, body in (("GET", "/api/settings", None), ("PUT", "/api/settings", {"story_model": "a/one"}),
                                   ("PUT", "/api/settings", {"story_model": KEY}),
                                   ("POST", "/api/projects", {"title": "x"}), ("POST", "/api/projects", {"title": KEY}),
                                   ("GET", "/api/projects", None)):
            raw = b"" if body is None else json.dumps(body).encode()
            headers = dict(HEADERS, **{"Content-Type": "application/json", "Content-Length": str(len(raw))})
            answers.append(kit_api.dispatch(context, method, path, headers, raw)[1])
        self.assertNotIn(KEY[9:].encode(), b"".join(answers))
        self.assertNotIn(KEY[9:].encode(), b"".join(p.read_bytes() for p in self.root.rglob("*") if p.is_file()))


class OneContext(Folder):
    def setUp(self):
        super().setUp()
        patches = (mock.patch.object(kit_api, "_context", None),
                   mock.patch.dict(sys.modules, {"folder_paths": self.folder_paths}),
                   mock.patch.dict(os.environ, {"STORY_STUDIO_DATA": str(self.data), "OPENROUTER_API_KEY": KEY}))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_made_once_by_many_threads(self):
        real, made, found = kit_api.build_context, [], []

        def slow(*args):
            made.append(1)
            time.sleep(.05)
            return real(*args)

        with mock.patch.object(kit_api, "build_context", slow):
            threads = [threading.Thread(target=lambda: found.append(kit_api.get_context())) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual((len(made), len(found), len(set(map(id, found)))), (1, 8, 1))

    def test_a_refused_request_creates_nothing(self):
        self.assertEqual(kit_api.serve("GET", "/api/projects", {}, b"")[0], 403)
        self.assertIsNone(kit_api._context)
        self.assertEqual(kit_api.serve("GET", "/api/projects", HEADERS, b"")[0], 200)
        self.assertIsNotNone(kit_api._context)

    def test_a_failed_start_is_logged_without_the_key_and_tried_again(self):
        log = io.StringIO()
        with mock.patch.object(kit_api, "build_context", side_effect=OSError("no " + KEY)), \
                contextlib.redirect_stderr(log):
            status, body, _, _ = kit_api.serve("GET", "/api/projects", HEADERS, b"")
        self.assertEqual(status, 500)
        self.assertNotIn(KEY.encode(), body)
        self.assertNotIn(KEY, log.getvalue())
        self.assertIn("OSError", log.getvalue())
        self.assertEqual(kit_api.serve("GET", "/api/projects", HEADERS, b"")[0], 200)


class Route(unittest.TestCase):
    """The aiohttp layer, with stand-ins for aiohttp."""

    def setUp(self):
        added, self.seen = [], []

        class Table:
            def route(self, method, path):
                return lambda function: added.append((method, path, function)) or function

        kit_api.register(Table(), types.SimpleNamespace(Response=lambda **parts: parts))
        (self.method, self.path, self.handler), = added

        def serve(method, path, headers, body):
            self.seen.append((method, path, body))
            return 200, b"{}", "application/json", {"Cache-Control": "no-store"}

        patch = mock.patch.object(kit_api, "serve", serve)
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, method, raw_path, body=b"", length="auto", headers=HEADERS):
        reads = []

        class Content:
            left = body

            async def read(self, size):
                reads.append(size)
                chunk, self.left = self.left[:size], self.left[size:]
                return chunk

        request = types.SimpleNamespace(method=method, raw_path=raw_path, headers=headers, content=Content(),
                                        content_length=len(body) if length == "auto" else length)
        self.response = asyncio.run(self.handler(request))
        return reads

    def test_registered_for_every_method_and_depth(self):
        self.assertEqual((self.method, self.path), ("*", "/wtn/story/kit/{rest:.*}"))

    def test_passes_the_request_on(self):
        self.call("POST", "/api/wtn/story/kit/projects/%2e%2e?a=1", b"{}")
        self.assertEqual(self.seen, [("POST", "/api/projects/%2e%2e", b"{}")])
        self.assertEqual(self.response["headers"],
                         {"Cache-Control": "no-store", "Content-Type": "application/json"})

    def test_does_not_read_what_will_be_refused(self):
        for case in (dict(length=kit_api.MAX_BODY + 1), dict(length=None), dict(headers={})):
            self.assertEqual(self.call("POST", "/wtn/story/kit/projects", b"{}", **case), [], case)
        self.assertEqual(self.call("GET", "/wtn/story/kit/projects", b"{}"), [])

    def test_reading_stops_past_the_limit(self):
        self.call("POST", "/wtn/story/kit/projects", b"x" * (kit_api.MAX_BODY + 500), length=10)
        self.assertEqual(len(self.seen[-1][2]), kit_api.MAX_BODY + 1)


class Nodes(unittest.TestCase):
    def test_modules_need_no_comfyui(self):
        for name in ("aiohttp", "torch", "folder_paths", "server", "PIL"):
            sources = [ROOT / "src" / "story" / "kit_api.py"] + list((ROOT / "src" / "story" / "kit").rglob("*.py"))
            for path in sources:
                top = [line for line in path.read_text(encoding="utf-8").splitlines()
                       if line.startswith(("import %s" % name, "from %s" % name))]
                self.assertEqual(top, [], path.name)

    def test_the_two_story_nodes(self):
        from nodes.story.studio import AnimaStoryStudio
        from nodes.story.test_node import AnimaStoryTest

        for node in (AnimaStoryStudio, AnimaStoryTest):
            self.assertEqual((node.CATEGORY, node.EXPERIMENTAL, node.RETURN_TYPES), ("AnimaFlow/Story", True, ()))
            self.assertEqual(node.INPUT_TYPES(), {"required": {}})
            self.assertFalse(getattr(node, "OUTPUT_NODE", False))


if __name__ == "__main__":
    unittest.main()

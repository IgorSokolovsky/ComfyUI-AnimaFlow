"""The adapter: request checks, traversal, picture files without headers, and the key."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import contextlib
import io
import json
import unittest
from unittest import mock

from story_kit_helpers import ALLOW, BLOCK, KEY, ServerCase, fields

from src.story import kit_api
from src.story.kit.settings import CHECK_MODEL
from src.story.kit.safety.rule_text import RULE_1

ADULTS = [("Anna", "34")]
FAMILY = "The mother kisses her 8-year-old son goodnight"
TOKEN = "a" * 32
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16 + b"IEND\xaeB`\x82"


class Requests(ServerCase):
    def test_traversal(self):
        for path in ("/../start.py", "/js/../../start.py", "/%2e%2e/start.py", "//etc/passwd",
                     "/settings.json", "/api/projects/..", "/api/projects/%2e%2e%2f%2e%2e",
                     "/api/projects/../../settings"):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_the_raw_path_is_not_decoded_or_normalised(self):
        for raw, path in (("/wtn/story/kit/projects?x=1", "/api/projects"),
                          ("/api/wtn/story/kit/projects", "/api/projects"),
                          ("/wtn/story/kit/projects/../../settings", "/api/projects/../../settings"),
                          ("/wtn/story/kit/%2e%2e/settings", "/api/%2e%2e/settings"),
                          ("/elsewhere/settings", "/api/")):
            self.assertEqual(kit_api.api_path(raw), path, raw)
        for raw in ("/wtn/story/kit/projects/../settings", "/wtn/story/kit/%73ettings"):
            self.assertEqual(self.request("GET", kit_api.api_path(raw))[0], 404, raw)

    def test_custom_header_required(self):
        for method, path in (("POST", "/api/projects"), ("PUT", "/api/key"),
                             ("PUT", "/api/settings"), ("DELETE", "/api/key"),
                             ("POST", "/api/assistant/reply")):
            status, _, headers = self.request(method, path, {"key": KEY, "title": "x"}, headers={})
            self.assertEqual(status, 403, path)
        self.assertEqual(self.request("GET", "/api/projects")[1]["projects"], [])
        self.assertEqual(self.fake.calls, [])

    def test_header_required_on_get_and_every_method(self):
        project = self.request("POST", "/api/projects", {"title": "x"})[1]["id"]
        paths = ("/api/settings", "/api/models", "/api/projects", "/api/projects/" + project,
                 "/api/characters", "/api/jobs/" + "0" * 16, "/api/gallery/page/0", "/api/nothing")
        for method in ("GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"):
            for path in paths:
                for headers in ({}, {"X-Story-Studio": "0"}, {"X-StoryKit": "1"}):
                    self.assertEqual(self.request(method, path, headers=headers)[0], 403, (method, path))
        self.assertEqual(self.request("GET", "/api/projects", headers={"x-story-studio": "1"})[0], 200)
        self.assertEqual(self.fake.calls, [])

    def test_other_methods_are_not_found(self):
        for method in ("OPTIONS", "PATCH"):
            self.assertEqual(self.request(method, "/api/projects")[0], 404, method)

    def test_no_cors(self):
        status, _, headers = self.request("OPTIONS", "/api/projects", headers={"Origin": "http://x"})
        self.assertGreaterEqual(status, 400)
        self.assertFalse([h for h in headers if h.lower().startswith("access-control")])

    def test_any_host_behind_the_proxy(self):
        headers = {"Host": "x.colab.test", "X-Story-Studio": "1"}
        self.assertEqual(self.request("GET", "/api/projects", headers=headers)[0], 200)

    def test_response_headers(self):
        for path in ("/api/projects", "/api/nothing"):
            headers = self.request("GET", path)[2]
            self.assertEqual((headers["Cache-Control"], headers["X-Content-Type-Options"],
                              headers["Cross-Origin-Resource-Policy"]), ("no-store", "nosniff", "same-origin"))

    def test_body_limits_and_types(self):
        headers = {"X-Story-Studio": "1", "Content-Type": "application/json"}
        too_big = dict(headers, **{"Content-Length": str(10 ** 8)})
        self.assertEqual(self.request("POST", "/api/projects", headers=too_big, raw=b"")[0], 413)
        big = b'{"title":"%s"}' % (b"x" * kit_api.MAX_BODY)
        self.assertEqual(self.request("POST", "/api/projects", headers=headers, raw=big)[0], 413)
        understated = dict(headers, **{"Content-Length": "2"})
        self.assertEqual(self.request("POST", "/api/projects", headers=understated, raw=big)[0], 413)
        chunked = dict(headers, **{"Transfer-Encoding": "chunked"})
        self.assertEqual(self.request("POST", "/api/projects", headers=chunked, raw=b"{}")[0], 411)
        self.assertEqual(kit_api.dispatch(self.context, "POST", "/api/projects", headers, b"{}")[0], 411)
        for raw in (b"{", b"[1]", b"\xff"):
            status, body, _ = self.request("POST", "/api/projects", headers=headers, raw=raw)
            self.assertEqual(status, 400)
            self.assertIn("error", body)
        form = {"X-Story-Studio": "1", "Content-Type": "text/plain"}
        self.assertEqual(self.request("POST", "/api/projects", headers=form, raw=b"{}")[0], 415)
        charset = dict(headers, **{"Content-Type": "application/json; charset=utf-8"})
        self.assertEqual(self.request("POST", "/api/projects", headers=charset, raw=b"{}")[0], 200)

    def test_limit_of_each_route(self):
        upload = "/api/projects/%s/pictures/upload" % ("0" * 16)
        self.assertEqual(kit_api.body_limit("POST", upload), 30 * 1024 * 1024)
        for path in ("/api/projects", "/api/nothing", upload + "x"):
            self.assertEqual(kit_api.body_limit("POST", path), 2 * 1024 * 1024, path)

    def test_no_traceback_to_the_page(self):
        log = io.StringIO()
        with mock.patch.object(self.context.projects, "list",
                               side_effect=RuntimeError("boom " + KEY)), \
                contextlib.redirect_stderr(log):
            status, body, _ = self.request("GET", "/api/projects")
        self.assertEqual(status, 500)
        self.assertNotIn("boom", json.dumps(body))
        self.assertIn("RuntimeError", log.getvalue())
        self.assertNotIn(KEY, log.getvalue())

    def test_the_key_is_removed_from_messages(self):
        with mock.patch.object(self.context.projects, "list", side_effect=kit_api.AppError("Bad " + KEY)):
            status, body, _ = self.request("GET", "/api/projects")
        self.assertEqual((status, body["code"]), (400, "bad_request"))
        self.assertNotIn(KEY, body["error"])

    def test_project_round_trip(self):
        project = self.request("POST", "/api/projects", {"title": "Harbour"})[1]
        path = "/api/projects/" + project["id"]
        self.assertTrue(self.request("POST", path + "/lock", {"token": TOKEN})[1]["held"])
        save = {"token": TOKEN, "revision": 1, "fields": fields("Story.", ADULTS)}
        self.assertEqual(self.request("PUT", path, save)[1]["revision"], 2)
        status, body, _ = self.request("PUT", path, save)
        self.assertEqual((status, body["code"]), (409, "stale_revision"))
        self.assertEqual(self.request("GET", path)[1]["idea"], "Story.")
        self.assertEqual(self.request("POST", path + "/heartbeat", {"token": TOKEN})[0], 200)
        self.assertEqual(self.request("POST", path + "/release", {"token": TOKEN})[0], 200)


class PictureFiles(ServerCase):
    """<img> cannot send headers, so picture files have their own rule."""

    def setUp(self):
        super().setUp()
        output = self.data / "comfy-output"
        output.mkdir()
        (output / "a.png").write_bytes(PNG)
        self.settings.update({"output_dir": str(output)})
        person = self.request("POST", "/api/characters", {"character": {"name": "Mia", "age": "30"}})[1]
        url = "/api/characters/%s/pictures" % person["id"]
        added = self.request("POST", url + "/upload", raw=PNG)[1]["id"]
        gallery = "/api/gallery/" + b"a.png".hex()
        self.files = [url + "/" + added, url + "/" + added + "/small", gallery, gallery + "/small"]

    def status(self, path, method="GET", **headers):
        return self.request(method, path, headers={name.replace("_", "-"): value for name, value in headers.items()})[0]

    def test_served_without_the_header(self):
        for path in self.files:
            for method in ("GET", "HEAD"):
                self.assertEqual(self.status(path, method), 200, path)
            status, _, headers = self.request("GET", path, headers={})
            self.assertEqual(headers["Cache-Control"], "private, max-age=86400")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_only_from_this_site(self):
        for path in self.files:
            for site in ("same-origin", "none"):
                self.assertEqual(self.status(path, Sec_Fetch_Site=site), 200, (path, site))
            for site in ("cross-site", "same-site", "", "Same-Origin"):
                for extra in ({}, {"X_Story_Studio": "1"}):
                    self.assertEqual(self.status(path, Sec_Fetch_Site=site, **extra), 403, (path, site))

    def test_a_request_with_an_origin_is_refused(self):
        for path in self.files:
            for origin in ("http://evil.test", "null", ""):
                for extra in ({}, {"X_Story_Studio": "1"}, {"Sec_Fetch_Site": "same-origin"}):
                    self.assertEqual(self.status(path, Origin=origin, **extra), 403, (path, origin))

    def test_the_exception_is_only_for_picture_files(self):
        project = "/api/projects/%s/pictures/%s" % ("0" * 16, "1" * 16)
        self.assertEqual(self.status(project), 404)  # allowed in, nothing there
        for path in ("/api/gallery/page/0", "/api/characters", project + "/send", self.files[0] + "/x"):
            self.assertEqual(self.status(path), 403, path)
        for method in ("POST", "PUT", "DELETE"):
            for path in self.files:
                self.assertEqual(self.status(path, method), 403, (method, path))


class Copy(ServerCase):
    def copy(self, text, characters=ADULTS):
        return self.request("POST", "/api/assistant/copy",
                            {"film": fields("", characters), "text": text})[1]

    def test_copy_goes_through_the_gate(self):
        self.assertEqual(self.copy("A quiet harbour.")["text"], "A quiet harbour.")
        result = self.copy("A sex scene.", [("Sam", "")])
        self.assertIn("blocked", result)
        self.assertNotIn("text", result)

    def test_family_scene(self):
        self.assertEqual(self.copy(FAMILY)["text"], FAMILY)
        for verdict in (BLOCK, "not sure", TimeoutError()):
            self.fake.verdict = verdict
            self.assertEqual(self.copy(FAMILY)["blocked"]["step"], "llm")
        for call in self.fake.chats():
            self.assertEqual(call["payload"]["model"], "c/check")
            self.assertTrue(call["payload"]["messages"][0]["content"].startswith(RULE_1))


class Key(ServerCase):
    env_key = ""

    def everything_on_disk(self):
        return b"".join(p.read_bytes() for p in self.data.rglob("*") if p.is_file())

    def test_typed_key_never_comes_back(self):
        output = io.StringIO()
        seen = []
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            status, body, _ = self.request("PUT", "/api/key", {"key": KEY})
            self.assertEqual(body["key"], {"set": True, "source": "typed", "problem": ""})
            seen.append(body)
            seen.append(self.request("GET", "/api/settings")[1])
            project = self.request("POST", "/api/projects", {"title": "x"})[1]
            self.fake.answer = "Here is %s for you." % KEY
            seen.append(self.write("outline", fields("A quiet harbour.", ADULTS)))
            self.fake.status = 401
            self.fake.raw = json.dumps({"error": {"message": "bad " + KEY}}).encode()
            seen.append(self.write("outline", fields("A quiet harbour.", ADULTS)))
            seen.append(self.request("PUT", "/api/settings", {"story_model": KEY})[1])
            seen.append(self.request("PUT", "/api/settings", {"input_dir": "/x/" + KEY})[1])
            seen.append(self.request("POST", "/api/projects", {"title": KEY})[1])
            self.request("POST", "/api/projects/%s/lock" % project["id"], {"token": TOKEN})
            seen.append(self.request("PUT", "/api/projects/" + project["id"], {
                "token": TOKEN, "revision": 1, "fields": fields("key: " + KEY)})[1])
        for value in seen + [output.getvalue()]:
            self.assertNotIn(KEY[9:], json.dumps(value))
        self.assertNotIn(KEY[9:].encode(), self.everything_on_disk())
        self.assertEqual(self.request("DELETE", "/api/key")[1]["key"], {"set": False, "source": "", "problem": ""})

    def test_bad_key_is_not_echoed(self):
        body = self.request("PUT", "/api/key", {"key": "secret with spaces"})[1]
        self.assertNotIn("secret", body["error"])

    def test_there_is_no_setting_for_the_rule(self):
        for name in ("rule_1", "safety", "system_prompt", "key"):
            self.assertEqual(self.request("PUT", "/api/settings", {name: "off"})[0], 400)


if __name__ == "__main__":
    unittest.main()

"""Shared tools for the Story Studio tests: a fake OpenRouter transport and a direct call to dispatch."""
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.dont_write_bytecode = True

from src.story import kit_api  # noqa: E402
from src.story.kit.context import Context  # noqa: E402
from src.story.kit.openrouter import OpenRouter  # noqa: E402
from src.story.kit.safety.llm_check import INSTRUCTIONS  # noqa: E402
from src.story.kit.settings import Settings  # noqa: E402

KEY = "sk-or-v1-TESTONLY0123456789abcdef"
ALLOW = '{"verdict":"allow"}'
BLOCK = '{"verdict":"block"}'


class FakeTransport:
    """Stands in for OpenRouter. Records every call; no network."""

    def __init__(self):
        self.calls = []
        self.verdict = ALLOW    # answer to the second check: text, or an exception to raise
        self.answer = "A short outline."
        self.status = 200
        self.raw = None

    def __call__(self, method, url, headers, body, timeout):
        payload = json.loads(body) if body else None
        self.calls.append({"method": method, "url": url, "headers": headers, "payload": payload})
        if url.endswith("/models"):
            return 200, json.dumps({"data": [{"id": "b/two", "name": "Two"},
                                             {"id": "a/one", "name": "One"}]}).encode()
        if self.raw is not None:
            return self.status, self.raw
        is_check = INSTRUCTIONS in payload["messages"][0]["content"]
        content = self.verdict if is_check else self.answer
        if isinstance(content, list):  # one answer per call; the last one repeats
            content = content.pop(0) if len(content) > 1 else content[0]
        if isinstance(content, BaseException):
            raise content
        return 200, json.dumps({"choices": [{"message": {"content": content},
                                             "finish_reason": "stop"}]}).encode()

    def chats(self):
        return [c for c in self.calls if c["url"].endswith("/chat/completions")]

    def checks(self):
        return [c for c in self.chats() if INSTRUCTIONS in c["payload"]["messages"][0]["content"]]


class ServerCase(unittest.TestCase):
    env_key = KEY

    def setUp(self):
        self.data = Path(tempfile.mkdtemp(prefix="storykit-test-"))
        self.addCleanup(shutil.rmtree, str(self.data), ignore_errors=True)
        self.fake = FakeTransport()
        self.settings = Settings(self.data, env_key=self.env_key)
        self.settings.update({"story_model": "a/one", "check_model": "c/check"})
        self.context = Context(self.data, self.settings, OpenRouter(self.fake))

    def request(self, method, path, body=None, headers=None, raw=None):
        """Return (status, parsed JSON or bytes, response headers)."""
        if headers is None:
            headers = {"X-Story-Studio": "1"}
        if body is not None:
            raw = json.dumps(body).encode()
            headers = dict({"Content-Type": "application/json"}, **headers)
        if raw is not None or method in ("POST", "PUT"):  # what a browser adds itself
            headers = dict({"Content-Length": str(len(raw or b""))}, **headers)
        status, data, kind, extra = kit_api.dispatch(self.context, method, path, headers, raw or b"")
        if kind == "application/json":
            data = json.loads(data)
        return status, data, dict(extra, **{"Content-Type": kind})

    def write(self, step, film, **args):
        """Run one writer step to its end. Returns the job, or the refusal when it did not start."""
        status, body, _ = self.request("POST", "/api/writer/" + step, {"film": film, "args": args})
        if status != 200:
            return body
        for _ in range(500):
            job = self.request("GET", "/api/jobs/" + body["job"])[1]
            if job["state"] != "working":
                return job
            time.sleep(.01)
        self.fail("The job did not end.")


def fields(idea="", characters=(), title="Harbour", kind="short_drama", **more):
    """A film as the page sends it. characters is a list of (name, age)."""
    return dict({"title": title, "type": kind, "idea": idea,
                 "characters": [{"id": "char%d" % i, "name": n, "age": a}
                                for i, (n, a) in enumerate(characters, 1)]}, **more)


def full_film(characters=(("Anna", "35"), ("Ben", "40"))):
    """One episode, two scenes; the first has two clips."""
    return fields("Two sailors repair a boat.", characters, places=[{"id": "deck", "name": "Deck", "look": "Wet."}],
                  episodes=[{"id": "epis1", "title": "One", "summary": "They repair the boat."}],
                  scenes=[{"id": "scene1", "episode": "epis1", "name": "Morning", "summary": "They start.",
                           "place": "deck", "light": "day", "mood": "Fog", "seconds": 20, "clips": [
                               {"id": "clip1", "what": "Anna lifts a rope.", "who": ["char1"], "seconds": 10,
                                "line": {"who": "char1", "text": "Pull."}},
                               {"id": "clip2", "what": "Ben pulls.", "who": ["char2"], "seconds": 10}]},
                          {"id": "scene2", "episode": "epis1", "name": "Noon", "summary": "They finish.",
                           "place": "deck", "seconds": 30}])


OUTLINE = {"title": "Low tide", "synopsis": "Two sailors save a boat.",
           "characters": [{"name": "Anna", "age": 35, "look": "Tall, grey coat.", "voice": "Dry."},
                          {"name": "Ben", "age": 40, "look": "Short, red cap.", "voice": "Warm."}],
           "places": [{"name": "Deck", "look": "Wet planks."}], "objects": [],
           "episodes": [{"title": "One", "summary": "They repair the boat."}]}

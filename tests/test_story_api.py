"""Tests for src/story/api.py. Run: python tests/test_story_api.py"""
import logging
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.story import api  # noqa: E402

GRAPH = {
    "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "x"}},
    "2": {"class_type": "KSampler", "inputs": {"positive": ["1", 0], "latent_image": ["1", 0], "seed": 1}},
    "3": {"class_type": "PreviewImage", "inputs": {"images": ["2", 0]}},
}


def fill(**extra):
    return api.respond(api.fill_impl, {"kind": "picture", "prompt": GRAPH, "seed": 5, **extra})


def test_header_is_required():
    assert api.allowed({"X-Story-Studio": "1"})
    assert not api.allowed({})
    assert not api.allowed({"X-Story-Studio": "yes"})


def test_fill_works():
    body, status = fill()
    assert status == 200 and body["prompt"]["2"]["inputs"]["seed"] == 5 and body["notes"]


def test_bad_payloads():
    for payload in (None, [], "x", {}, {"kind": "other", "prompt": GRAPH, "seed": 1},
                    {"kind": "picture", "prompt": GRAPH}, {"kind": "picture", "prompt": GRAPH, "seed": "1"},
                    {"kind": "picture", "prompt": GRAPH, "seed": True},
                    {"kind": "picture", "prompt": GRAPH, "seed": -1},
                    {"kind": "clip", "prompt": GRAPH, "seed": 1}):
        body, status = api.respond(api.fill_impl, payload)
        assert status == 400 and set(body) == {"error"}, payload


def test_no_prompt_text_is_accepted():
    assert fill(text="my words")[1] == 400
    assert fill(user_prompt="my words")[1] == 400
    assert api.respond(api.fill_impl, {"kind": "picture", "prompt": "my words", "seed": 1})[1] == 400
    assert "my words" not in str(fill()[0])


def test_picture_and_takes():
    with tempfile.TemporaryDirectory() as out:
        with open(os.path.join(out, "a.png"), "wb") as stream:
            stream.write(b"p")
        result = api.picture_impl({"filename": "a.png", "subfolder": ""}, out, os.path.join(out, "in"))
        assert result["name"].endswith(".png")
        assert api.takes_impl({"project": "test-00000000"}, out) == {"takes": []}
        body, status = api.respond(lambda p: api.takes_impl(p, out), {"project": "../x"})
        assert status == 400
        body, status = api.respond(lambda p: api.picture_impl(p, out, out), {"filename": "a.png", "path": "x"})
        assert status == 400


def test_unexpected_error_hides_details():
    records = []

    class Keep(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Keep()
    api._log.addHandler(handler)
    api._log.propagate = False
    try:
        def broken_impl(payload):
            raise RuntimeError(f"secret {payload['value']}")

        body, status = api.respond(broken_impl, {"value": "private-story"})
    finally:
        api._log.removeHandler(handler)
        api._log.propagate = True
    assert status == 400
    assert "secret" not in body["error"] and "private-story" not in body["error"]
    assert records and "RuntimeError" in records[0] and "private-story" not in records[0]


def test_free_takes_an_empty_payload_and_the_header():
    class Queue:
        currently_running = {1: "item"}
        flags = []

        def set_flag(self, name, value):
            self.flags.append(name)

    queue = Queue()
    body, status = api.respond(lambda p: api.free_impl(p, queue, lambda: (0, 0)), {})
    assert (body, status) == ({"state": "after_run"}, 200)
    assert queue.flags == ["unload_models", "free_memory"]
    for payload in ({"now": True}, {"prompt": "x"}, [], None):
        assert api.respond(lambda p: api.free_impl(p, queue, lambda: (0, 0)), payload)[1] == 400
    assert len(queue.flags) == 2
    with open(api.__file__, encoding="utf-8") as stream:
        source = stream.read()
    assert "return await _handle(request, free_impl)" in source
    assert source.index("if not allowed(request.headers)") < source.index("payload = await request.json()")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS  {test.__name__}")
        except Exception as error:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {test.__name__}: {type(error).__name__}: {error}")
    print(f"\n{len(tests) - failed}/{len(tests)} tests passed")
    sys.exit(1 if failed else 0)

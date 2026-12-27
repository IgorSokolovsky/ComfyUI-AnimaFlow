"""Tests for src/story/memory.py. Run: python tests/test_story_memory.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.story.memory import free_memory  # noqa: E402

GB = 1024 ** 3


class World:
    """A fake clock, queue and memory reader. The worker takes the flags after `takes_after` seconds."""

    def __init__(self, takes_after=0.0, running_after=None, readings=None):
        self.time = 0.0
        self.takes_after = takes_after
        self.running_after = running_after
        self.readings = readings or [(1 * GB, 2 * GB), (9 * GB, 5 * GB)]
        self.flags = {}
        self.reads = 0
        self.trimmed = 0

    @property
    def currently_running(self):
        running = self.running_after is not None and self.time >= self.running_after
        return {0: "item"} if running else {}

    def set_flag(self, name, value):
        self.flags[name] = value

    def get_flags(self, reset=True):
        assert reset is False
        if self.takes_after is not None and self.time >= self.takes_after:
            self.flags = {}
        return dict(self.flags)

    def read(self):
        self.reads += 1
        return self.readings[min(self.reads - 1, len(self.readings) - 1)]

    def sleep(self, seconds):
        self.time += seconds

    def trim(self):
        self.trimmed += 1

    def run(self, trim=None):
        return free_memory(self, self.read, self.sleep, lambda: self.time, trim or self.trim)


def test_idle_reports_what_was_freed():
    world = World()
    result = world.run()
    assert result == {"state": "done", "vram_freed": 8 * GB, "ram_freed": 3 * GB,
                      "vram_free": 9 * GB, "ram_free": 5 * GB}
    assert world.trimmed == 1


def test_running_does_not_wait_but_sets_both_flags():
    world = World(running_after=0.0)
    assert world.run() == {"state": "after_run"}
    assert world.flags == {"unload_models": True, "free_memory": True}
    assert world.time == 0 and world.trimmed == 0


def test_a_run_that_starts_while_waiting():
    assert World(takes_after=None, running_after=1.0).run() == {"state": "after_run"}


def test_timeout():
    world = World(takes_after=None)
    assert world.run() == {"state": "timeout"}
    assert 20 <= world.time <= 20.5 and world.trimmed == 0


def test_flags_taken_later():
    world = World(takes_after=3.0)
    assert world.run()["state"] == "done"
    assert world.time >= 3.0


def test_waits_until_memory_settles():
    readings = [(GB, GB), (2 * GB, GB), (4 * GB, GB), (8 * GB, GB), (8 * GB, GB)]
    world = World(readings=readings)
    assert world.run()["vram_freed"] == 7 * GB
    assert world.time == 1.5


def test_memory_that_starts_to_rise_late_is_still_counted():
    # One reading before the flags, then equal readings for 0.75 s before the unload shows.
    readings = [(GB, GB)] * 5 + [(9 * GB, 5 * GB)]
    result = World(readings=readings).run()
    assert result["vram_freed"] == 8 * GB and result["ram_freed"] == 4 * GB


def test_settling_gives_up_after_five_seconds():
    world = World(readings=[(n * GB, GB) for n in range(100)])
    assert world.run()["state"] == "done"
    assert world.time == 5.0


def test_a_failing_trim_is_ignored():
    def broken():
        raise OSError("no libc")

    assert World().run(broken)["state"] == "done"


def test_negative_results_become_zero():
    result = World(readings=[(5 * GB, 5 * GB), (4 * GB, 4 * GB)]).run()
    assert result["vram_freed"] == 0 and result["ram_freed"] == 0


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

"""Ask ComfyUI to unload its models and report what that freed. No ComfyUI imports."""
from __future__ import annotations

import ctypes
import sys

MAX_WAIT = 20.0
SETTLE_WAIT = 5.0
MIN_SETTLE = 1.5
STEP = 0.25
STABLE_BYTES = 50 * 1024 * 1024
_FLAGS = ("unload_models", "free_memory")


def trim_heap():
    """Give freed heap pages back to the system (glibc only)."""
    if sys.platform.startswith("linux"):
        ctypes.CDLL("libc.so.6").malloc_trim(0)


def free_memory(queue, read_free, sleep, clock, trim=trim_heap):
    """read_free() returns (free VRAM, free RAM) in bytes."""
    before = read_free()
    for flag in _FLAGS:
        queue.set_flag(flag, True)

    # The worker takes the flags and unloads before it takes another prompt.
    deadline = clock() + MAX_WAIT
    while True:
        if queue.currently_running:
            return {"state": "after_run"}
        flags = queue.get_flags(reset=False)
        if not any(flag in flags for flag in _FLAGS):
            break
        if clock() >= deadline:
            return {"state": "timeout"}
        sleep(STEP)

    # The unload may not have started yet, so early equal readings prove nothing.
    started = clock()
    deadline = started + SETTLE_WAIT
    last = read_free()
    while clock() < deadline:
        sleep(STEP)
        reading = read_free()
        stable = all(abs(new - old) < STABLE_BYTES for new, old in zip(reading, last))
        last = reading
        if stable and clock() - started >= MIN_SETTLE:
            break
    try:
        trim()
    except Exception:  # noqa: BLE001 - only a bonus, never a reason to fail
        pass
    vram, ram = read_free()
    return {
        "state": "done",
        "vram_freed": max(0, vram - before[0]),
        "ram_freed": max(0, ram - before[1]),
        "vram_free": vram,
        "ram_free": ram,
    }

"""Parallel ranged transfer: worker threads pull pieces of one file from a
queue and write each at its own offset through their own file handle.

HTTP-agnostic on purpose: `download.py` supplies `open_piece`, which returns a
validated response for a byte range or raises `PieceError`; every security and
same-file check lives there.

Contract: `progress`, `should_cancel` and `save_ranges` are only ever called
from the CALLING thread, and no worker thread is alive (so nothing is writing)
once `run` returns or raises.
"""
from __future__ import annotations

import collections
import socket
import threading
import time
from typing import Any, Callable, List, Optional, Tuple

MAX_CONNECTIONS_PER_FILE = 4
MAX_CONNECTIONS_TOTAL = 8
PIECE_SIZE = 32 * 1024 * 1024
MIN_PARALLEL_SIZE = 64 * 1024 * 1024
MAX_PIECE_FAILURES = 4  # consecutive, with no byte received
_SIDECAR_EVERY_S = 1.0
_TICK_S = 0.05


class ConnectionBudget:
    """The process-wide connection cap. A download's first connection waits
    for a slot; extra ones are only taken when nobody is waiting."""

    def __init__(self, limit: int = MAX_CONNECTIONS_TOTAL):
        self.limit = limit
        self.in_use = 0
        self.waiting = 0
        self._cond = threading.Condition()

    def acquire(self, cancelled: Optional[Callable[[], bool]] = None) -> bool:
        with self._cond:
            self.waiting += 1
            try:
                while self.in_use >= self.limit:
                    if cancelled is not None and cancelled():
                        return False
                    self._cond.wait(0.1)
                self.in_use += 1
                return True
            finally:
                self.waiting -= 1

    def try_acquire(self) -> bool:
        with self._cond:
            if self.waiting or self.in_use >= self.limit:
                return False
            self.in_use += 1
            return True

    def release(self) -> None:
        with self._cond:
            self.in_use -= 1
            self._cond.notify_all()


BUDGET = ConnectionBudget()


class PieceError(Exception):
    """Why a piece request didn't produce usable bytes. `kind`:
    `"refused"` (the server said no to this connection), `"mismatch"` (a
    different file / range -- never stitch), `"retry"` (transient)."""

    def __init__(self, kind: str, label: str = "", code: Optional[int] = None):
        super().__init__(label or kind)
        self.kind = kind
        self.label = label or kind
        self.code = code


def merge_ranges(ranges: List[Tuple[int, int]]) -> List[List[int]]:
    """Sorted, non-overlapping `[start, end)` pairs."""
    merged: List[List[int]] = []
    for start, end in sorted((int(s), int(e)) for s, e in ranges if e > s):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def missing_pieces(done: List[List[int]], total: int, piece_size: int) -> List[List[int]]:
    """The gaps in `done`, cut into pieces of at most `piece_size`."""
    pieces = []
    cursor = 0
    for start, end in merge_ranges(done) + [[total, total]]:
        while cursor < min(start, total):
            stop = min(cursor + piece_size, start, total)
            pieces.append([cursor, stop])
            cursor = stop
        cursor = max(cursor, end)
    return pieces


def abort_response(response: Any) -> None:
    """Unblock a `read` in another thread: closing the object doesn't, shutting
    the socket down does. Best effort (a fake response has no socket)."""
    try:
        sock = response.fp.raw._sock  # http.client.HTTPResponse
        sock.shutdown(socket.SHUT_RDWR)
    except (AttributeError, OSError, ValueError):
        pass


def _close(response: Any) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001
            pass


def _default_retry_wait(stop: threading.Event, delay: float) -> None:
    stop.wait(delay)


class _Run:
    def __init__(self, part_path, total, done, piece_size, open_piece, chunk_size, retry_wait, budget):
        self.part_path = part_path
        self.total = total
        self.prior = merge_ranges(done)
        # Each piece is [start, position, end].
        self.pieces = [[s, s, e] for s, e in missing_pieces(self.prior, total, piece_size)]
        self.queue = collections.deque(self.pieces)
        self.open_piece = open_piece
        self.chunk_size = chunk_size
        self.retry_wait = retry_wait
        self.budget = budget
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.responses: set = set()
        self.written = sum(e - s for s, e in self.prior)
        self.received = 0
        self.alive = 0
        self.target = 1
        self.streaming = 0
        self.peak = 0
        self.failure: Optional[Tuple[str, Any]] = None  # (status, detail)

    def ranges(self) -> List[List[int]]:
        with self.lock:
            return merge_ranges(self.prior + [[p[0], p[1]] for p in self.pieces])

    def fail(self, status: str, detail: Any) -> None:
        with self.lock:
            if self.failure is None:
                self.failure = (status, detail)
        self.halt()

    def halt(self) -> None:
        self.stop.set()
        with self.lock:
            live = list(self.responses)
        for response in live:
            abort_response(response)
        self.wake.set()

    def take(self, extra: bool) -> Optional[list]:
        """The next piece, or `None` -- in which case this worker is already
        counted out. Atomic with `drop_worker`, so a requeued piece always has
        somebody left to fetch it."""
        with self.lock:
            yielding = extra and self.budget.waiting and self.alive > 1
            if self.stop.is_set() or not self.queue or yielding:
                if yielding:
                    self.target = min(self.target, self.alive - 1)
                self.alive -= 1
                return None
            return self.queue.popleft()

    def drop_worker(self, piece: list) -> bool:
        """A refused connection: hand the piece back and stop using this
        worker, unless it is the only one left."""
        with self.lock:
            if self.alive <= 1:
                return False
            self.queue.appendleft(piece)
            self.alive -= 1
            self.target = min(self.target, self.alive)
            return True

    def worker(self, piece: Optional[list], response: Any, extra: bool) -> None:
        counted = True
        try:
            with open(self.part_path, "r+b", buffering=0) as out:
                while True:
                    if piece is None:
                        piece = self.take(extra)
                        if piece is None:
                            counted = False
                            return
                    outcome = self.fetch(piece, response, out)
                    response = None
                    if outcome == "dropped":
                        counted = False
                        return
                    if outcome == "stop":
                        return
                    piece = None
        except OSError as exc:
            self.fail("write_error", exc)
        except Exception as exc:  # noqa: BLE001 - a worker must report, never vanish
            self.fail("failed", PieceError("retry", type(exc).__name__))
        finally:
            _close(response)
            if counted:
                with self.lock:
                    self.alive -= 1
            if extra:
                self.budget.release()
            self.wake.set()

    def fetch(self, piece: list, response: Any, out: Any) -> str:
        """Finish one piece: `"done"`, `"stop"` or `"dropped"` (handed back).
        `OSError` out of here is always a FILE error."""
        failures = 0
        while not self.stop.is_set():
            before = piece[1]
            error: Optional[PieceError] = None
            streaming = False
            try:
                if response is None:
                    try:
                        response = self.open_piece(piece[1], piece[2])
                    except PieceError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - class name only: the text may hold a signed URL
                        raise PieceError("retry", type(exc).__name__)
                with self.lock:
                    self.responses.add(response)
                    self.streaming += 1
                    self.peak = max(self.peak, self.streaming)
                streaming = True
                while piece[1] < piece[2] and not self.stop.is_set():
                    try:
                        chunk = response.read(min(self.chunk_size, piece[2] - piece[1]))
                    except Exception as exc:  # noqa: BLE001
                        raise PieceError("retry", type(exc).__name__)
                    if not chunk:
                        raise PieceError("retry", "connection closed early")
                    out.seek(piece[1])
                    view = memoryview(chunk)[: piece[2] - piece[1]]
                    size = len(view)
                    while view:
                        view = view[out.write(view):]
                    with self.lock:  # claimed only once written
                        piece[1] += size
                        self.written += size
                        self.received += size
                    self.wake.set()
            except PieceError as exc:
                error = exc
            finally:
                if response is not None:
                    with self.lock:
                        self.responses.discard(response)
                        if streaming:
                            self.streaming -= 1
                    _close(response)
                    response = None
            if piece[1] >= piece[2]:
                return "done"
            if error is None or self.stop.is_set():
                break
            if error.kind == "mismatch":
                self.fail("mismatch", error)
                break
            if error.kind == "refused" and self.drop_worker(piece):
                return "dropped"
            failures = 1 if piece[1] > before else failures + 1
            if failures > MAX_PIECE_FAILURES:
                self.fail("failed", error)
                break
            self.retry_wait(self.stop, 0.5 * (2 ** (failures - 1)))
        return "stop"


def run(
    part_path: str,
    total: int,
    done: List[List[int]],
    *,
    open_piece: Callable[[int, int], Any],
    first_response: Any,
    max_connections: int,
    save_ranges: Callable[[List[List[int]]], None],
    piece_size: int = PIECE_SIZE,
    chunk_size: int = 1024 * 1024,
    progress: Optional[Callable[[int], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    clock: Callable[[], float] = time.monotonic,
    retry_wait: Callable[[threading.Event, float], None] = _default_retry_wait,
    budget: ConnectionBudget = BUDGET,
) -> dict:
    """Fetch every byte of `total` not already in `done` into `part_path`
    (which must exist). `first_response` is already positioned at the first
    missing byte. The caller holds one budget slot for that connection.

    Returns `{"status": "ok"|"cancelled"|"mismatch"|"failed"|"write_error",
    "written": bytes on disk, "received": bytes read now, "connections": peak,
    "error": PieceError|OSError|None}`."""
    state = _Run(part_path, total, done, piece_size, open_piece, chunk_size, retry_wait, budget)
    threads: List[threading.Thread] = []

    def spawn(piece, response, extra):
        with state.lock:
            state.alive += 1
        thread = threading.Thread(
            target=state.worker, args=(piece, response, extra),
            name=f"model-browser-piece-{len(threads)}", daemon=True,
        )
        try:
            thread.start()
        except RuntimeError:
            with state.lock:
                state.alive -= 1
            if extra:
                budget.release()
                state.target = len(threads)
                return
            raise
        threads.append(thread)

    cancelled = False
    reported = state.written
    saved_at = clock()
    try:
        state.target = max(1, max_connections)
        if state.queue:
            spawn(state.queue.popleft(), first_response, False)
        while True:
            while True:
                with state.lock:
                    wanted = state.alive < state.target and bool(state.queue) and not state.stop.is_set()
                if not wanted or not budget.try_acquire():
                    break
                spawn(None, None, True)
            state.wake.wait(_TICK_S)
            state.wake.clear()
            if progress is not None and state.written != reported:
                reported = state.written
                progress(reported)
            if not cancelled and should_cancel is not None and should_cancel():
                cancelled = True
                state.halt()
            if clock() - saved_at >= _SIDECAR_EVERY_S:
                saved_at = clock()
                save_ranges(state.ranges())
            with state.lock:
                if state.alive == 0:
                    break
    finally:
        state.halt()
        for thread in threads:
            thread.join()
        save_ranges(state.ranges())

    if progress is not None and state.written != reported:
        progress(state.written)
    status, error = state.failure or ("ok", None)
    if cancelled:
        status, error = "cancelled", None
    elif status == "ok" and state.written < total:
        status, error = "failed", PieceError("retry", "incomplete")
    return {
        "status": status, "written": state.written, "received": state.received,
        "connections": max(1, state.peak), "error": error,
    }

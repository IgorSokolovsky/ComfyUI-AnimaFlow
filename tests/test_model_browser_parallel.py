"""Parallel pieces, local staging and phase reporting of the model downloader.

Run: `python tests/test_model_browser_parallel.py`. A Range-capable HTTP server
on localhost stands in for Civitai and its CDN; an injected opener maps the
fake https URLs onto it. No external network, no real backoff sleeps.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.model_browser import download, logs, segmented, staging  # noqa: E402

KB = 1024
SIZE = 640 * KB + 123
PIECE = 64 * KB
CONTENT = random.Random(1).randbytes(SIZE)
OTHER = random.Random(2).randbytes(SIZE)
SHA = hashlib.sha256(CONTENT).hexdigest()
URL = "https://civitai.test/api/download/models/1?token=SECRETTOKEN"
SOURCE = "https://civitai.test/api/download/models/1"

# The fake CDN hosts don't resolve; the SSRF check itself is tested elsewhere.
download._is_safe_redirect = lambda url, **kw: True


class Server:
    """`/api/...` redirects to a freshly signed `/cdn?sig=N` when `signing`.
    `hook(n, start, end)` may return a dict altering file request number `n`."""

    def __init__(self, content=CONTENT, *, ranges=True, signing=False, etag='"v1"', delay=0.0):
        self.content, self.ranges, self.signing, self.etag, self.delay = content, ranges, signing, etag, delay
        self.hook = lambda n, start, end: {}
        self.requests = []  # (path, start, end, status)
        self.lock = threading.Lock()
        self.release = threading.Event()
        self.signed = 0
        self.expired = set()
        self.active = self.peak = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.handle(self)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.handle_error = lambda *a: None
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.release.set()
        self.httpd.shutdown()
        self.httpd.server_close()

    def handle(self, h):
        if self.signing and h.path.startswith("/api/"):
            with self.lock:
                self.signed += 1
                sig = self.signed
            h.send_response(302)
            h.send_header("Location", f"{self.base}/cdn?sig={sig}&X-Amz-Signature=SIGNEDSECRET{sig}")
            h.end_headers()
            return
        rng = h.headers.get("Range")
        start, end = 0, len(self.content)
        if rng and self.ranges:
            first, last = rng.split("=")[1].split("-")
            start, end = int(first), (int(last) + 1 if last else len(self.content))
        with self.lock:
            n = len([r for r in self.requests if r[3] is not None])
            sig = h.path.split("sig=")[1].split("&")[0] if "sig=" in h.path else None
            act = self.hook(n, start, end) or {}
            status = act.get("status") or (403 if sig in self.expired else (206 if rng and self.ranges else 200))
            self.requests.append((h.path, start, end, status))
        if status >= 400:
            h.send_response(status)
            h.send_header("Content-Length", "0")
            h.end_headers()
            return
        content = act.get("content", self.content)
        body = content[start:end]
        h.send_response(status)
        h.send_header("Content-Type", "application/octet-stream")
        h.send_header("Content-Length", str(len(body)))
        if act.get("etag", self.etag):
            h.send_header("ETag", act.get("etag", self.etag))
        if status == 206:
            h.send_header("Content-Range", f"bytes {start}-{end - 1}/{len(content)}")
        h.end_headers()
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            cut = act.get("cut")
            limit = len(body) if cut is None else min(cut, len(body))
            for i in range(0, limit, 8 * KB):
                if act.get("stall") is not None and i >= act["stall"]:
                    self.release.wait(20)
                    return
                h.wfile.write(body[i:min(i + 8 * KB, limit)])
                if self.delay:
                    time.sleep(self.delay)
            if cut is not None:
                h.close_connection = True
        except OSError:
            pass
        finally:
            with self.lock:
                self.active -= 1

    def opener(self, url, timeout, headers=None):
        local_url = url.replace("https://civitai.test", self.base).replace("https://cdn.test", self.base)
        request = urllib.request.Request(local_url, headers=headers or {})
        response = urllib.request.urlopen(request, timeout=timeout)
        response.url = response.url.replace(self.base + "/cdn", "https://cdn.test/cdn").replace(
            self.base, "https://civitai.test")
        return response

    def served(self):
        return [r for r in self.requests if r[3] in (200, 206)]


def _threads():
    return [t for t in threading.enumerate() if t.name.startswith("model-browser-")]


def _fetch(server, dest, **kw):
    kw.setdefault("max_connections", 4)
    kw.setdefault("piece_size", PIECE)
    kw.setdefault("parallel_min_size", 128 * KB)
    kw.setdefault("chunk_size", 8 * KB)
    kw.setdefault("retry_wait", lambda stop, delay: None)
    kw.setdefault("timeout", 10)
    result = download.stream_download(URL, dest, opener=server.opener, **kw)
    assert not [t for t in threading.enumerate() if t.name.startswith("model-browser-piece")], "leftover workers"
    assert segmented.BUDGET.in_use == 0, segmented.BUDGET.in_use
    return result


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def _same(path, content=CONTENT):
    assert hashlib.sha256(_read(path)).digest() == hashlib.sha256(content).digest(), "bytes differ"


def _with(fn=None, **server_kw):
    """Run `fn(server, tmpdir)`."""
    server = Server(**server_kw)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            fn(server, tmp)
    finally:
        server.close()


def _policy(tmp, *, free=10 ** 15, **kw):
    kw.setdefault("mounts_reader", lambda: "")  # a local destination
    return staging.StagingPolicy(os.path.join(tmp, "stage"), free_space=lambda p: free, headroom=1000, **kw)


def _stage_files(tmp):
    root = os.path.join(tmp, "stage", staging.STAGING_DIR_NAME)
    return sorted(os.listdir(root)) if os.path.isdir(root) else []


# -- pieces -------------------------------------------------------------------


def test_parallel_is_byte_exact():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        seen, callers = [], set()
        result = _fetch(server, dest, progress_cb=lambda n, t: (seen.append(n), callers.add(threading.get_ident())))
        assert result["reason"] == "ok", result
        _same(dest)
        assert result["connections"] > 1 and server.peak > 1, (result, server.peak)
        assert os.listdir(tmp) == ["a.bin"]
        assert server.requests[0][1:3] == (0, SIZE) and len(server.requests) == 11
        assert seen == sorted(seen) and seen[-1] == SIZE
        assert callers == {threading.get_ident()}, "progress_cb must come from one thread"
        assert "read_s" not in result and result["download_s"] > 0

    _with(run, delay=0.005)


def test_server_without_ranges_streams_the_one_response():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(server, dest)
        assert result["reason"] == "ok" and result["connections"] == 1
        _same(dest)
        assert [r[3] for r in server.requests] == [200]

    _with(run, ranges=False)


def test_small_file_uses_the_probe_response():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(server, dest, parallel_min_size=SIZE + 1)
        assert result["reason"] == "ok" and result["connections"] == 1
        _same(dest)
        assert len(server.requests) == 1

    _with(run)


def test_429_on_extra_connections_reduces_concurrency():
    def run(server, tmp):
        def hook(n, start, end):
            if n and server.active >= 1:
                return {"status": 429}
            return {}

        server.hook = hook
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(server, dest, retry_wait=lambda stop, delay: stop.wait(delay * 0.05))
        assert result["reason"] == "ok", result
        _same(dest)
        assert any(r[3] == 429 for r in server.requests)

    _with(run, delay=0.005)


def test_refused_extra_connections_fall_back_to_the_first_one():
    def run(server, tmp):
        server.hook = lambda n, s, e: {"status": 503} if n in (1, 2, 3) else {}
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(server, dest)
        assert result["reason"] == "ok", result
        _same(dest)

    _with(run, delay=0.002)


def test_mid_piece_drop_resumes_where_it_stopped():
    def run(server, tmp):
        server.hook = lambda n, s, e: {"cut": 24 * KB} if s == 2 * PIECE else {}
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(server, dest)
        assert result["reason"] == "ok", result
        _same(dest)
        assert any(r[1] == 2 * PIECE + 24 * KB and r[2] == 3 * PIECE for r in server.requests), server.requests

    _with(run)


def test_a_piece_that_keeps_failing_fails_the_job_and_resume_fetches_only_the_gaps():
    def run(server, tmp):
        server.hook = lambda n, s, e: {"cut": 0} if PIECE * 3 <= s < PIECE * 4 else {}
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(server, dest, expected_sha256=SHA)
        assert result["reason"] == "offline" and result["kept_bytes"] > 0, result
        assert not os.path.exists(dest)
        meta = json.loads(_read(dest + ".part.json"))
        assert "source" not in meta and meta["seg_source"] == SOURCE and "SECRET" not in json.dumps(meta)
        kept = sum(e - s for s, e in meta["ranges"])
        assert kept == result["kept_bytes"] < SIZE
        assert download._kept_bytes(dest + ".part") == kept

        server.hook = lambda n, s, e: {}
        server.requests.clear()
        phases = []
        result = _fetch(server, dest, expected_sha256=SHA, phase_cb=lambda p, d, t: phases.append(p),
                        max_connections=1)
        assert result["reason"] == "ok" and result["transferred_bytes"] == SIZE - kept, result
        assert result["verify_s"] is not None and phases == ["verifying"]
        _same(dest)
        for _path, start, _end, _status in server.requests[1:]:
            assert not any(s <= start < e for s, e in meta["ranges"]), "refetched a completed range"

    _with(run)


def test_crash_snapshot_resumes_byte_exact():
    """What is on disk mid-transfer (a killed process) claims only real bytes."""
    def run(server, tmp):
        dest, crash = os.path.join(tmp, "a.bin"), os.path.join(tmp, "b.bin")
        ticks = iter(range(0, 10 ** 7, 2))
        snap = []

        def progress(count, total):
            if not snap and count > SIZE // 2 and os.path.exists(dest + ".part.json"):
                meta, data = _read(dest + ".part.json"), _read(dest + ".part")
                snap.append((meta, data))

        assert _fetch(server, dest, progress_cb=progress, clock=lambda: next(ticks))["reason"] == "ok"
        meta = json.loads(snap[0][0])
        kept = sum(e - s for s, e in meta["ranges"])
        assert kept > 0
        for start, end in meta["ranges"]:
            assert snap[0][1][start:end] == CONTENT[start:end], "sidecar claimed unwritten bytes"
        with open(crash + ".part", "wb") as fh:
            fh.write(snap[0][1])
        with open(crash + ".part.json", "wb") as fh:
            fh.write(snap[0][0])
        result = _fetch(server, crash)
        assert result["reason"] == "ok" and result["transferred_bytes"] == SIZE - kept, result
        _same(crash)

    _with(run, delay=0.003)


def _legacy_part(dest, count, content=CONTENT):
    with open(dest + ".part", "wb") as fh:
        fh.write(content[:count])
    with open(dest + ".part.json", "w") as fh:
        json.dump({"etag": '"v1"', "last_modified": None, "total": len(content), "source": SOURCE}, fh)


def test_legacy_single_stream_part_resumes_in_pieces():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        _legacy_part(dest, 100 * KB)
        result = _fetch(server, dest, expected_sha256=SHA)
        assert result["reason"] == "ok" and result["transferred_bytes"] == SIZE - 100 * KB, result
        assert server.requests[0][1] == 100 * KB and min(r[1] for r in server.requests) == 100 * KB
        _same(dest)

    _with(run, delay=0.003)


def test_changed_etag_discards_and_restarts_once_as_a_single_stream():
    def run(server, tmp):
        # Pieces come from a "v2" file; the whole-file requests stay "v1".
        server.hook = lambda n, s, e: {} if (s, e) == (0, SIZE) else {"etag": '"v2"'}
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(server, dest)
        assert result["reason"] == "ok" and result["restarted"] and result["connections"] == 1, result
        assert server.requests[-1][1:] == (0, SIZE, 206) or server.requests[-1][1:] == (0, SIZE, 200)
        assert len([r for r in server.requests if (r[1], r[2]) == (0, SIZE)]) == 2
        _same(dest)
        assert os.listdir(tmp) == ["a.bin"]

    _with(run)


def test_a_different_total_is_never_stitched():
    def run(server, tmp):
        server.hook = lambda n, s, e: {} if (s, e) == (0, SIZE) else {"content": OTHER + b"x"}
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(server, dest)
        assert result["reason"] == "ok" and result["restarted"], result
        _same(dest)

    _with(run)


def test_sha_mismatch_restarts_once_then_fails_clean():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(server, dest, expected_sha256="0" * 64)
        assert result["reason"] == "corrupt" and result["restarted"], result
        assert os.listdir(tmp) == []
        assert len([r for r in server.requests if (r[1], r[2]) == (0, SIZE)]) == 2

    _with(run)


def test_expired_signed_url_is_resolved_again_and_never_leaks():
    def run(server, tmp):
        def hook(n, start, end):
            if n == 1:
                server.expired.add("1")  # every later request on sig=1 gets 403
            return {}

        server.hook = hook
        records = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record.getMessage())
        logger = logging.getLogger(logs.LOGGER_NAME)
        previous, level = logs.current_level, logger.level
        logs.current_level = lambda: "debug"
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            dest = os.path.join(tmp, "a.bin")
            result = _fetch(server, dest)
            assert result["reason"] == "ok", result
            _same(dest)
            assert server.signed >= 2, "never re-resolved"
            assert len([r for r in server.requests if "sig=2" in r[0] or "sig=3" in r[0]]) >= 2
            # ...and a failing run keeps secrets out of the sidecar and result.
            server.expired.clear()
            server.hook = lambda n, s, e: {} if s == 0 else {"cut": 0}
            bad = os.path.join(tmp, "b.bin")
            failed = _fetch(server, bad)
            assert failed["reason"] == "offline", failed
            text = "\n".join(records) + json.dumps([result, failed]) + _read(bad + ".part.json").decode()
            assert records and "SIGNEDSECRET" not in text and "SECRETTOKEN" not in text and "cdn.test" not in text, text
        finally:
            logs.current_level = previous
            logger.removeHandler(handler)
            logger.setLevel(level)

    _with(run, signing=True)


def test_describe_exc_drops_a_signed_query():
    text = download._describe_exc(ValueError("bad https://cdn.x/f?X-Amz-Signature=abc&Expires=1 end"))
    assert "abc" not in text and "https://cdn.x/f?[redacted]" in text, text


def test_over_the_cap_is_refused():
    def run(server, tmp):
        result = _fetch(server, os.path.join(tmp, "a.bin"), max_size_bytes=SIZE - 1)
        assert result["reason"] == "too_large" and os.listdir(tmp) == [], result

    _with(run)


def test_process_wide_connection_cap():
    def run(server, tmp):
        previous = segmented.BUDGET.limit
        segmented.BUDGET.limit = 3
        results = []
        lock = threading.Lock()
        open_now = [0, 0]  # current, peak -- counted on the CLIENT side

        def counting(url, timeout, headers=None):
            response = server.opener(url, timeout, headers)
            with lock:
                open_now[0] += 1
                open_now[1] = max(open_now)
            close, closed = response.close, []

            def counted_close():
                with lock:
                    if not closed:
                        closed.append(1)
                        open_now[0] -= 1
                close()

            response.close = counted_close
            return response

        try:
            def one(name):
                results.append(download.stream_download(
                    URL, os.path.join(tmp, name), opener=counting, max_connections=4, piece_size=PIECE,
                    parallel_min_size=128 * KB, chunk_size=8 * KB))

            threads = [threading.Thread(target=one, args=(f"{i}.bin",)) for i in range(3)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
        finally:
            segmented.BUDGET.limit = previous
        assert [r["reason"] for r in results] == ["ok"] * 3, results
        assert segmented.BUDGET.in_use == 0 and 1 < open_now[1] <= 3, open_now
        for i in range(3):
            _same(os.path.join(tmp, f"{i}.bin"))

    _with(run, delay=0.004)


def test_budget_holds_the_limit():
    budget = segmented.ConnectionBudget(2)
    assert budget.acquire() and budget.try_acquire() and not budget.try_acquire()
    assert budget.acquire(lambda: True) is False
    budget.release()
    assert budget.try_acquire()


# -- cancel -------------------------------------------------------------------


def test_cancel_during_download_stops_stalled_workers_promptly():
    def run(server, tmp):
        server.hook = lambda n, s, e: {"stall": 16 * KB}
        flag = threading.Event()
        threading.Timer(0.4, flag.set).start()
        started = time.monotonic()
        result = _fetch(server, os.path.join(tmp, "a.bin"), should_cancel=flag.is_set, timeout=30)
        assert result["reason"] == "cancelled", result
        assert time.monotonic() - started < 5, "a blocked read was not unblocked"
        assert os.listdir(tmp) == []

    _with(run)


def _cancel_in_phase(phase, staged):
    def run(server, tmp):
        flag = threading.Event()
        dest = os.path.join(tmp, "a.bin")
        result = _fetch(
            server, dest, should_cancel=flag.is_set, expected_sha256=SHA,
            staging=_policy(tmp) if staged else None,
            phase_cb=lambda p, d, t: flag.set() if p == phase else None)
        assert result["reason"] == "cancelled", (phase, result)
        assert not [n for n in os.listdir(tmp) if n != "stage"] and _stage_files(tmp) == [], os.listdir(tmp)

    _with(run)


def test_cancel_during_verify():
    _cancel_in_phase("verifying", False)


def test_cancel_during_save():
    _cancel_in_phase("saving", True)


# -- staging ------------------------------------------------------------------


MOUNTINFO = """\
21 1 8:1 / / rw shared:1 - ext4 /dev/sda1 rw
40 21 0:50 / /content/drive rw,nosuid shared:2 - fuse.drive drive rw
41 21 0:51 / /mnt/nas rw - nfs4 nas:/x rw
42 21 8:2 / /mnt/win rw - fuseblk /dev/sdb1 rw
43 21 0:52 / /mnt/my\\040share rw - cifs //s/x rw
"""
PROC_MOUNTS = "/dev/sda1 / ext4 rw 0 0\ndrive /content/drive fuse.drive rw 0 0\nhost /mnt/h 9p rw 0 0\n"


def test_staging_decision_table():
    def decide(dest, env=None, platform="linux", mounts=MOUNTINFO, realpath=lambda p: p):
        return staging.decide_staging_root(
            dest, env, platform=platform, mounts_text=mounts, tempdir="/tmp", realpath=realpath)

    assert decide("/content/drive/MyDrive/m/a.bin").startswith("/tmp/animaflow-staging")
    assert decide("/mnt/nas/a") and decide("/mnt/my share/a") and decide("/mnt/h/a", mounts=PROC_MOUNTS)
    assert decide("/content/ComfyUI/models/a") is None
    assert decide("/mnt/win/a") is None and decide("/content/drivex/a") is None
    assert decide("/content/drive/a", platform="darwin") is None
    assert decide("/content/drive/a", env="off") is None and decide("/content/drive/a", env="OFF") is None
    assert decide("/home/a", env="/scratch") == "/scratch/animaflow-staging"
    link = lambda p: p.replace("/content/ComfyUI/models", "/content/drive/MyDrive/models")
    assert decide("/content/ComfyUI/models/a", realpath=link)


def test_staging_follows_a_real_symlinked_destination():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        os.mkdir(os.path.join(tmp, "drive"))
        os.symlink(os.path.join(tmp, "drive"), os.path.join(tmp, "models"))
        policy = staging.StagingPolicy(
            "", platform="linux", tempdir=tmp,
            mounts_reader=lambda: f"d {tmp}/drive fuse.drive rw 0 0\n")
        assert policy.staged_path(os.path.join(tmp, "models", "a.bin"), SOURCE)
        assert policy.staged_path(os.path.join(tmp, "a.bin"), SOURCE) is None


def test_staged_download_saves_then_cleans_up():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        events = []
        result = _fetch(server, dest, staging=_policy(tmp), expected_sha256=SHA,
                        phase_cb=lambda p, d, t: events.append((p, d, t, os.path.exists(dest))),
                        progress_cb=lambda n, t: events.append(("downloading", n, t, os.path.exists(dest))))
        assert result["reason"] == "ok" and result["save_s"] is not None and result["verify_s"] is not None, result
        _same(dest)
        assert _stage_files(tmp) == [] and sorted(os.listdir(tmp)) == ["a.bin", "stage"]
        assert not any(e[3] for e in events), "final name visible before the end"
        saves = [e[1] for e in events if e[0] == "saving"]
        assert saves[0] == 0 and saves[-1] == SIZE
        root = os.path.join(tmp, "stage", staging.STAGING_DIR_NAME)
        assert os.stat(root).st_mode & 0o777 == 0o700

    _with(run)


def test_low_local_disk_falls_back_beside_the_destination():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        phases, beside = [], []
        result = _fetch(server, dest, staging=_policy(tmp, free=SIZE), phase_cb=lambda p, d, t: phases.append(p),
                        progress_cb=lambda n, t: beside.append(os.path.exists(dest + ".part")))
        assert result["reason"] == "ok" and "save_s" not in result and phases == [], result
        assert beside and all(beside)
        _same(dest)

    _with(run, delay=0.002)


def test_reservations_count_against_other_downloads():
    with tempfile.TemporaryDirectory() as tmp:
        policy = staging.StagingPolicy(free_space=lambda p: 100, headroom=10)
        a, b = os.path.join(tmp, "a"), os.path.join(tmp, "b")
        try:
            assert policy.reserve(a, 60)
            assert not policy.reserve(b, 40)
            policy.update(a, 10)
            assert policy.reserve(b, 40)
        finally:
            policy.release(a)
            policy.release(b)


def test_planted_symlink_staging_root_is_refused():
    def run(server, tmp):
        os.makedirs(os.path.join(tmp, "stage"))
        os.mkdir(os.path.join(tmp, "victim"))
        os.symlink(os.path.join(tmp, "victim"), os.path.join(tmp, "stage", staging.STAGING_DIR_NAME))
        result = _fetch(server, os.path.join(tmp, "a.bin"), staging=_policy(tmp))
        assert result["reason"] == "ok" and "save_s" not in result, result
        assert os.listdir(os.path.join(tmp, "victim")) == []

    _with(run)


def test_stale_cleanup_touches_only_our_old_idle_files():
    with tempfile.TemporaryDirectory() as tmp:
        names = ["af-" + c * 32 + ".stage" for c in "abcd"] + ["mine.txt"]
        for name in names:
            open(os.path.join(tmp, name), "wb").close()
        old = time.time() - staging.STALE_AFTER_S - 60
        for name in names[:2] + [names[3], "mine.txt"]:
            os.utime(os.path.join(tmp, name), (old, old))
        policy = staging.StagingPolicy(free_space=lambda p: 10 ** 12, headroom=0)
        busy = os.path.join(tmp, names[1])
        policy.reserve(busy, 1)
        try:
            staging.cleanup_stale(tmp, keep=os.path.join(tmp, names[3]))
        finally:
            policy.release(busy)
        assert sorted(os.listdir(tmp)) == sorted(names[1:])


def test_old_partial_beside_the_destination_is_finished_there():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        _legacy_part(dest, 200 * KB)
        phases = []
        result = _fetch(server, dest, staging=_policy(tmp), phase_cb=lambda p, d, t: phases.append(p))
        assert result["reason"] == "ok" and result["transferred_bytes"] == SIZE - 200 * KB, result
        assert "saving" not in phases and _stage_files(tmp) == []
        _same(dest)

    _with(run)


def test_copy_failure_keeps_the_file_and_retry_only_copies():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        real = staging.copy_file

        def broken(source, target, **kw):
            with open(target, "wb") as fh:
                fh.write(b"half")
            assert not os.path.exists(dest)
            raise OSError(5, "Input/output error")

        staging.copy_file = broken
        try:
            result = _fetch(server, dest, staging=_policy(tmp), expected_sha256=SHA)
        finally:
            staging.copy_file = real
        assert result["reason"] == "write_error" and result["kept_bytes"] == SIZE, result
        assert not os.path.exists(dest) and not os.path.exists(dest + ".part")
        assert len(_stage_files(tmp)) == 2
        before = len(server.requests)
        result = _fetch(server, dest, staging=_policy(tmp), expected_sha256=SHA)
        assert result["reason"] == "ok" and len(server.requests) == before, result
        assert "download_s" not in result
        _same(dest)
        assert _stage_files(tmp) == []

    _with(run)


def test_a_file_appearing_during_the_copy_is_not_overwritten():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")

        def phase(p, done, total):
            if p == "saving" and done:
                with open(dest, "wb") as fh:
                    fh.write(b"someone else's")

        result = _fetch(server, dest, staging=_policy(tmp), phase_cb=phase)
        assert result["reason"] == "write_error" and _read(dest) == b"someone else's", result

    _with(run)


# -- space for the copy ---------------------------------------------------------


def _drive_policy(tmp, free, *, network=True):
    """Staged via a forced directory; the destination folder is (or isn't) FUSE."""
    real = os.path.realpath(tmp)
    mounts = f"d {real} fuse.drive rw 0 0\n" if network else f"d {real} ext4 rw 0 0\n"
    return _policy(tmp, free=free, mounts_reader=lambda: mounts)


def _claims():
    return list(staging._reserved.values())


def _staged_partial(policy, dest, count):
    path = policy.staged_path(dest, SOURCE)
    assert policy.prepare(os.path.dirname(path))
    with open(path, "wb") as fh:
        fh.write(CONTENT[:count])
    with open(path + ".json", "w") as fh:
        json.dump({"etag": '"v1"', "last_modified": None, "total": SIZE, "source": SOURCE}, fh)
    return path


def test_network_destination_needs_room_for_the_download_and_the_copy():
    for free, staged in ((2 * SIZE + 1000, True), (2 * SIZE + 999, False)):
        def run(server, tmp):
            dest = os.path.join(tmp, "a.bin")
            result = _fetch(server, dest, staging=_drive_policy(tmp, free))
            assert result["reason"] == "ok" and ("save_s" in result) is staged, (free, result)
            _same(dest)

        _with(run)


def test_auto_staging_counts_the_copy_too():
    def run(server, tmp):
        real = os.path.realpath(tmp)
        os.mkdir(os.path.join(tmp, "drive"))
        policy = staging.StagingPolicy(
            "", platform="linux", tempdir=real, headroom=1000, free_space=lambda p: SIZE + 1000,
            mounts_reader=lambda: f"d {real}/drive fuse.drive rw 0 0\n")
        result = _fetch(server, os.path.join(tmp, "drive", "a.bin"), staging=policy)
        assert result["reason"] == "ok" and "save_s" not in result, result

    _with(run)


def test_forced_directory_with_a_local_destination_needs_one_copy():
    def run(server, tmp):
        result = _fetch(server, os.path.join(tmp, "a.bin"), staging=_drive_policy(tmp, SIZE + 1000, network=False))
        assert result["reason"] == "ok" and "save_s" in result, result

    _with(run)


def test_copy_allowance_is_held_until_the_save_is_over():
    def run(server, tmp):
        policy = _drive_policy(tmp, 3 * SIZE)
        seen = {"downloading": [], "saving": []}
        result = _fetch(
            server, os.path.join(tmp, "a.bin"), staging=policy,
            progress_cb=lambda n, t: seen["downloading"].append(_claims()),
            phase_cb=lambda p, d, t: seen.setdefault(p, []).append(_claims()))
        assert result["reason"] == "ok" and "save_s" in result, result
        assert seen["downloading"][-1] == [(0, SIZE)], seen["downloading"][-1]
        assert seen["saving"] and all(claims == [(0, SIZE)] for claims in seen["saving"]), seen["saving"]
        assert _claims() == []

    _with(run)


def test_simultaneous_downloads_count_each_others_copy():
    with tempfile.TemporaryDirectory() as tmp:
        policy = staging.StagingPolicy(free_space=lambda p: 100, headroom=10)
        a, b = os.path.join(tmp, "a"), os.path.join(tmp, "b")
        try:
            assert policy.reserve(a, 30, 30)
            policy.update(a, 0)
            assert not policy.reserve(b, 31, 30), "a's copy allowance was released early"
            assert not policy.reserve(b, 40, 25)
            assert policy.reserve(b, 30, 30)
        finally:
            policy.release(a)
            policy.release(b)


def test_copying_a_finished_file_again_is_reserved_and_never_refused():
    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        real = staging.copy_file

        def broken(source, target, **kw):
            raise OSError(5, "Input/output error")

        staging.copy_file = broken
        try:
            assert _fetch(server, dest, staging=_drive_policy(tmp, 10 ** 12))["reason"] == "write_error"
        finally:
            staging.copy_file = real
        claims = []
        result = _fetch(server, dest, staging=_drive_policy(tmp, 0),
                        phase_cb=lambda p, d, t: claims.append(_claims()))
        assert result["reason"] == "ok" and "save_s" in result, result
        assert claims and all(c == [(0, SIZE)] for c in claims), claims
        assert _claims() == [] and _stage_files(tmp) == []
        _same(dest)

    _with(run)


def test_a_staged_partial_is_continued_when_only_the_copy_does_not_fit():
    kept = 500 * KB

    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        policy = _drive_policy(tmp, SIZE - kept + 1000)
        _staged_partial(policy, dest, kept)
        during = []
        server.hook = lambda n, s, e: during.append(_claims())
        result = _fetch(server, dest, staging=policy)
        assert result["reason"] == "ok" and result["transferred_bytes"] == SIZE - kept, result
        assert "save_s" in result and not result.get("restarted"), result
        assert during[0], "the partial was not marked in use while the request was open"
        _same(dest)

    _with(run)


def test_a_staged_partial_moves_beside_the_destination_when_even_the_rest_does_not_fit():
    kept = 500 * KB

    def run(server, tmp):
        dest = os.path.join(tmp, "a.bin")
        policy = _drive_policy(tmp, SIZE - kept + 999)
        _staged_partial(policy, dest, kept)
        result = _fetch(server, dest, staging=policy)
        assert result["reason"] == "ok" and result["restarted"] and "save_s" not in result, result
        assert _stage_files(tmp) == []
        _same(dest)

    _with(run)


# -- manager ------------------------------------------------------------------


def test_manager_reports_phases_and_rebaselines_speed():
    now = [0.0]
    step = threading.Semaphore(0)
    ack = threading.Semaphore(0)

    def stream(url, dest, *, progress_cb, phase_cb, **kw):
        def emit(fn):
            step.acquire()
            fn()
            ack.release()

        emit(lambda: progress_cb(0, 1_000_000))
        emit(lambda: progress_cb(500_000, 1_000_000))
        emit(lambda: phase_cb("verifying", 0, None))
        emit(lambda: phase_cb("saving", 0, 1_000_000))
        emit(lambda: phase_cb("saving", 100_000, 1_000_000))
        step.acquire()
        return {"reason": "ok", "message": "", "bytes_written": 1000, "download_s": 2.0, "verify_s": 1.0,
                "save_s": 3.0, "connections": 4, "avg_bps": 500}

    manager = download.DownloadManager(stream_fn=stream, clock=lambda: now[0])

    def tick(at):
        now[0] = at
        step.release()
        assert ack.acquire(timeout=5)
        return manager.progress("j")

    with tempfile.TemporaryDirectory() as tmp:
        manager.start("j", URL, os.path.join(tmp, "a.bin"), civitai_enabled=False)
        assert tick(0)["phase"] == "downloading"
        assert tick(2)["speed_bps"] == 250_000
        state = tick(3)
        assert (state["status"], state["phase"], state["speed_bps"]) == ("downloading", "verifying", None)
        assert tick(10)["speed_bps"] is None, "speed must re-baseline on a phase change"
        state = tick(12)
        assert (state["phase"], state["saved_bytes"], state["save_total"]) == ("saving", 100_000, 1_000_000), state
        assert state["speed_bps"] == 50_000 and state["eta_s"] == 18, state
        assert manager.jobs()["jobs"][0]["saved_bytes"] == 100_000
        step.release()
        for _ in range(500):
            job = manager.jobs()["jobs"][0]
            if job["status"] == "ok":
                break
            time.sleep(0.01)
        assert job["phase"] is None and (job["download_s"], job["save_s"], job["connections"]) == (2.0, 3.0, 4), job


def test_manager_retry_reports_the_kept_pieces_not_the_file_size():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        with open(dest + ".part", "wb") as fh:
            fh.truncate(1000)  # sparse: size is not progress
        download._write_part_meta(dest + ".part", {"seg_source": SOURCE, "total": 1000, "ranges": [[0, 100], [900, 1000]]})
        gate = threading.Event()
        calls = []

        def stream(url, dest_path, **kw):
            calls.append(1)
            if len(calls) == 1:
                return {"reason": "offline", "message": "x", "bytes_written": 0}
            gate.wait(5)
            return {"reason": "ok", "message": "", "bytes_written": 1000}

        manager = download.DownloadManager(stream_fn=stream)
        manager.start("j", URL, dest, civitai_enabled=False)
        for _ in range(500):
            if manager.progress("j")["status"] == "offline":
                break
            time.sleep(0.01)
        manager.retry("j")
        assert manager.progress("j")["bytes"] == 200
        gate.set()


def test_default_manager_is_parallel_and_staging():
    manager = download.DownloadManager()
    assert manager._stream_fn.keywords["max_connections"] == 4
    assert isinstance(manager._stream_fn.keywords["staging"], staging.StagingPolicy)
    assert manager._reports_phase


ALL_TESTS = [value for name, value in list(globals().items()) if name.startswith("test_")]


if __name__ == "__main__":
    failures = []
    for test in ALL_TESTS:
        try:
            test()
            print(f"PASS  {test.__name__}")
        except Exception as exc:  # noqa: BLE001
            failures.append(test.__name__)
            print(f"FAIL  {test.__name__}: {type(exc).__name__}: {exc}")
    leftover = [t.name for t in _threads()]
    if leftover:
        failures.append("leftover threads")
        print("leftover threads", leftover)
    print(f"\n{len(ALL_TESTS) - len(failures)}/{len(ALL_TESTS)} tests passed")
    if failures:
        raise SystemExit(1)

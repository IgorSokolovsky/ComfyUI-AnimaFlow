"""Slow model work runs here while the page asks for the result, so no request stays open for long."""
import secrets
import sys
import threading
import time
import traceback

from .errors import AppError
from .redact import redact

MAX_RUNNING = 4
KEEP_SECONDS = 1800


class Jobs:
    def __init__(self, api_key, clock=time.time):
        self._api_key = api_key  # a function: used only to keep the key out of messages
        self._clock = clock
        self._jobs = {}
        self._mutex = threading.Lock()

    def start(self, work):
        """Run work() in a thread. It returns a JSON value, or raises AppError."""
        with self._mutex:
            now = self._clock()
            for old in [i for i, job in self._jobs.items() if job["ended"] and now - job["ended"] > KEEP_SECONDS]:
                del self._jobs[old]
            if sum(1 for job in self._jobs.values() if not job["ended"]) >= MAX_RUNNING:
                raise AppError("The writer is still busy. Wait for it to finish.", 429, "busy")
            job_id = secrets.token_hex(8)
            self._jobs[job_id] = {"state": "working", "ended": 0}
        threading.Thread(target=self._run, args=(job_id, work), daemon=True).start()
        return job_id

    def _run(self, job_id, work):
        try:
            result = {"state": "done", "result": work()}
        except AppError as error:
            result = {"state": "failed", "error": redact(error.message, self._api_key()), "code": error.code}
        except Exception:
            sys.stderr.write(redact(traceback.format_exc(), self._api_key()))
            result = {"state": "failed", "error": "Something went wrong in Story Studio. See ComfyUI's console.",
                      "code": "internal"}
        with self._mutex:
            self._jobs[job_id] = dict(result, ended=self._clock())

    def get(self, job_id):
        with self._mutex:
            job = self._jobs.get(job_id)
            if job is None:
                raise AppError("The writer's work was lost, because ComfyUI restarted. Try again.",
                               404, "job_lost")
            return {name: value for name, value in job.items() if name != "ended"}

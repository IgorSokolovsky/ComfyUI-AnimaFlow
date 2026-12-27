"""Per-project edit lock, kept in the data folder.

Limit: this is not a distributed lock. When two Colab runtimes share one Drive, Drive can take a
while to show a new or changed file, so both may believe they hold the lock for a short time. The
revision check on save catches this only once the newer project file has synced.
"""
import re

from .errors import AppError
from .storage import CorruptFile, read_json, write_json

EXPIRES_AFTER = 180  # seconds without a heartbeat
_TOKEN = re.compile(r"[A-Za-z0-9\-]{16,64}")
_LOST = ("Another session has taken over this project, or your lock is gone. Your text is still "
         "on screen and has not been saved.")


def _check_token(token):
    if not isinstance(token, str) or not _TOKEN.fullmatch(token):
        raise AppError("The session token is missing or not valid.")


class Locks:
    def __init__(self, clock):
        self.clock = clock

    def _read(self, folder):
        try:
            return read_json(folder / "lock.json")
        except CorruptFile:
            # A damaged lock counts as held by someone else until taken over by hand.
            return {"token": "", "refreshed": self.clock()}

    def _write(self, folder, token):
        write_json(folder / "lock.json", {"token": token, "refreshed": self.clock()})

    def _expired(self, lock):
        refreshed = lock.get("refreshed")
        return not isinstance(refreshed, (int, float)) or self.clock() - refreshed > EXPIRES_AFTER

    def acquire(self, folder, token, takeover=False):
        _check_token(token)
        lock = self._read(folder)
        if lock and lock.get("token") != token and not self._expired(lock) and not takeover:
            return {"held": False, "age": max(0, int(self.clock() - lock["refreshed"]))}
        self._write(folder, token)
        return {"held": True, "age": 0}

    def require(self, folder, token):
        """Raise if another session holds the lock; otherwise take or refresh it.

        An expired lock that nobody else has claimed still belongs to its owner (a laptop that
        slept), and the revision check protects against anything saved in between. A missing lock
        is claimed: on a page reload the old page's release can arrive after the new acquire.
        """
        _check_token(token)
        lock = self._read(folder)
        if lock and lock.get("token") != token:
            raise AppError(_LOST, 409, "lock_lost")
        self._write(folder, token)

    refresh = require

    def release(self, folder, token):
        _check_token(token)
        lock = self._read(folder)
        if lock and lock.get("token") == token:
            (folder / "lock.json").unlink()

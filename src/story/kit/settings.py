"""Settings. Only non-secret values are written to disk; the key stays in memory."""
import os
import re
import threading
from pathlib import Path

from .errors import AppError
from .film import PROMPT_FORMATS
from .storage import CorruptFile, read_json, write_json

_MODEL_ID = re.compile(r"[A-Za-z0-9._:/~\-]{0,200}")
_KEY = re.compile(r"[!-~]{8,400}")
# Why the notebook could not read the Colab Secret. Codes only, never any part of the key.
KEY_PROBLEMS = ("not_found", "no_access", "timeout", "empty", "error")
# The second check has its own model, so an "uncensored" story model never judges Rule 1.
CHECK_MODEL = "anthropic/claude-haiku-5.5"
_DEFAULTS = {"story_model": "", "prompt_model": "", "check_model": CHECK_MODEL, "prompt_format": "six_section",
             "input_dir": "", "output_dir": "", "guide_seen": ""}


class Settings:
    def __init__(self, data_dir, env_key="", comfy_input="", comfy_output="", key_problem=""):
        self.path = Path(data_dir) / "settings.json"
        self._env_key = (env_key or "").strip()
        self._key_problem = key_problem if key_problem in KEY_PROBLEMS else ""
        self._typed_key = ""
        self._folder_defaults = {"input_dir": comfy_input, "output_dir": comfy_output}
        self._lock = threading.Lock()

    # The key: read only by the code that sends requests and by redaction.
    def api_key(self):
        return self._typed_key or self._env_key

    def key_status(self):
        source = "typed" if self._typed_key else ("environment" if self._env_key else "")
        return {"set": bool(source), "source": source,
                "problem": "" if source else self._key_problem}

    def set_key(self, key):
        key = key.strip() if isinstance(key, str) else ""
        if not _KEY.fullmatch(key):
            raise AppError("That does not look like an API key. Paste it without spaces.")
        self._typed_key = key

    def forget_typed_key(self):
        self._typed_key = ""

    def _stored(self):
        stored = read_json(self.path) or {}
        return {name: stored[name] for name in _DEFAULTS
                if isinstance(stored.get(name), str)}

    def values(self):
        """Saved values, with the start-up folders filling the empty and missing ones."""
        values = dict(_DEFAULTS)
        values.update(self._stored())
        for name, default in self._folder_defaults.items():
            # A folder saved on another machine must not break this one. It stays in the file.
            if not os.path.isdir(values[name]):
                values[name] = default
        values["check_model"] = values["check_model"] or CHECK_MODEL
        return values

    def comfy_output(self):
        """Where ComfyUI itself writes and serves files from."""
        return self._folder_defaults["output_dir"] or self.values()["output_dir"]

    def public(self):
        try:
            values, problem = self.values(), ""
        except CorruptFile as error:
            values, problem = dict(_DEFAULTS), error.message
        return {"values": values, "key": self.key_status(), "problem": problem,
                "prompt_formats": list(PROMPT_FORMATS)}

    def update(self, changes):
        if not isinstance(changes, dict) or set(changes) - set(_DEFAULTS):
            raise AppError("Unknown setting.")
        clean = {}
        for name, value in changes.items():
            if not isinstance(value, str) or len(value) > 1000 or "\x00" in value:
                raise AppError("Setting %s must be short text." % name)
            value = value.strip()
            key = self.api_key()
            if value.startswith("sk-") or (key and key in value):
                raise AppError("That looks like an API key. Enter it only in the key box.")
            if name.endswith("_model") and not _MODEL_ID.fullmatch(value):
                raise AppError("That is not a valid model name.")
            if name == "prompt_format" and value not in PROMPT_FORMATS:
                raise AppError("Unknown prompt format.")
            clean[name] = value
        with self._lock:
            stored = self._stored()  # raises on a damaged file, so it is never overwritten
            stored.update(clean)
            write_json(self.path, stored)
        return self.public()

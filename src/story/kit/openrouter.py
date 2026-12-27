"""OpenRouter. send_chat is the ONLY function that sends a chat request."""
import json
import socket
import ssl
import urllib.error
import urllib.request

from .errors import AppError
from .redact import redact
from .safety.rule_text import RULE_1

BASE_URL = "https://openrouter.ai/api/v1"
TIMEOUT = 240  # the writer may need minutes; it runs as a job, so no page request waits
MAX_RESPONSE = 8 * 1024 * 1024


class OpenRouterError(AppError):
    status = 502
    code = "openrouter"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # never carry the key to another address


def urllib_transport(method, url, headers, body, timeout):
    """Return (status, bytes). Raises OSError or TimeoutError when there is no answer."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read(MAX_RESPONSE)
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read(65536)


def _message_for(status, detail):
    known = {
        401: "OpenRouter refused the key. Check that it is correct and still active.",
        402: "The OpenRouter account has not enough credit.",
        403: "OpenRouter refused the request.",
        404: "That model is not available. Choose another one in Settings.",
        408: "OpenRouter timed out. Try again.",
        429: "OpenRouter's rate limit was reached. Wait a little and try again.",
        502: "The model is not available right now. Try again or choose another one.",
        503: "No provider can run this model right now. Try again or choose another one.",
    }
    message = known.get(status, "OpenRouter returned an error (%s)." % status)
    return message + (" Details: " + detail if detail else "")


class OpenRouter:
    def __init__(self, transport=None, timeout=TIMEOUT):
        self.transport = transport or urllib_transport
        self.timeout = timeout

    def _call(self, method, path, key, payload=None):
        # Deliberately no HTTP-Referer, title or other identifying header.
        headers = {"Accept": "application/json", "User-Agent": "python-client"}
        body = None
        if key:
            headers["Authorization"] = "Bearer " + key
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        try:
            status, raw = self.transport(method, BASE_URL + path, headers, body, self.timeout)
        except (socket.timeout, TimeoutError):
            raise OpenRouterError("OpenRouter did not answer in time. Try again.")
        except (OSError, ValueError) as error:
            reason = getattr(error, "reason", error)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise OpenRouterError("OpenRouter did not answer in time. Try again.")
            if isinstance(reason, ssl.SSLError):
                raise OpenRouterError("A secure connection to OpenRouter failed. On a Mac, run "
                                      "Python's 'Install Certificates' command.")
            raise OpenRouterError("Could not reach OpenRouter. Check the internet connection.")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            data = None
        error = data.get("error") if isinstance(data, dict) else None
        if status != 200 or error:
            detail = error.get("message") if isinstance(error, dict) else ""
            code = error.get("code") if isinstance(error, dict) else None
            shown = code if status == 200 and isinstance(code, int) else status
            raise OpenRouterError(_message_for(shown, redact(detail or "", key)[:300]))
        if not isinstance(data, dict):
            raise OpenRouterError("OpenRouter sent a reply Story Studio could not read.")
        return data

    def models(self):
        """The public model list. No key is needed, so none is sent."""
        rows = self._call("GET", "/models", "").get("data")
        if not isinstance(rows, list):
            raise OpenRouterError("OpenRouter sent no model list.")
        models = [{"id": row["id"], "name": str(row.get("name") or row["id"])}
                  for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)]
        return sorted(models, key=lambda model: model["id"])

    def send_chat(self, key, model, instructions, messages, temperature=None):
        """Send one chat request. Rule 1 is always first in the system prompt.

        messages may only be user or assistant turns, so no caller can put a system message
        in front of the rule or replace it.
        """
        if not key:
            raise OpenRouterError("No OpenRouter key is set. Add it in Settings.", 400, "no_key")
        if not model:
            raise OpenRouterError("No model is chosen. Pick one in Settings.", 400, "no_model")
        turns = []
        for message in messages:
            role, content = message.get("role"), message.get("content")
            if role not in ("user", "assistant") or not isinstance(content, str):
                raise ValueError("Only plain user and assistant messages are allowed.")
            turns.append({"role": role, "content": content})
        system = {"role": "system", "content": RULE_1 + "\n\n" + instructions}
        payload = {"model": model, "messages": [system] + turns}
        if temperature is not None:
            payload["temperature"] = temperature
        data = self._call("POST", "/chat/completions", key, payload)
        try:
            choice = data["choices"][0]
            content = choice["message"].get("content")
            finish = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise OpenRouterError("OpenRouter sent a reply Story Studio could not read.")
        if finish == "length":
            raise OpenRouterError("The reply was cut off because it was too long. Ask for less at once.")
        if finish == "content_filter":
            raise OpenRouterError("The provider filtered the reply. Try other wording or another model.")
        if finish == "error":
            raise OpenRouterError("The model failed while replying. Try again.")
        if not isinstance(content, str) or not content.strip():
            raise OpenRouterError("The model sent an empty reply. Try again or choose another model.")
        return redact(content, key)

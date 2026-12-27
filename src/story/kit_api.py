"""HTTP adapter for the Story Studio engine in `kit/`: request checks, then the engine's routes."""
from __future__ import annotations

import json
import os
import sys
import threading
import traceback

from .kit import routes
from .kit.context import Context
from .kit.errors import AppError
from .kit.openrouter import OpenRouter
from .kit.pictures import MAX_PICTURE, File
from .kit.redact import redact
from .kit.settings import Settings

PREFIX = "/wtn/story/kit/"
HEADER = "X-Story-Studio"
TOKEN_HEADER = HEADER + "-Token"
MAX_BODY = 2 * 1024 * 1024
MAX_WORKFLOW_BODY = 6 * 1024 * 1024
DRIVE = "/content/drive"
_METHODS = ("GET", "POST", "PUT", "DELETE")
_PICTURE_FILES = (routes.get_picture, routes.gallery_file)
_JSON = "application/json"
_HEADERS = {
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; object-src 'none'; form-action 'self'",
}

_context = None
_context_lock = threading.Lock()


def api_path(raw_path):
    """The engine's path for a raw request target. Nothing is decoded or normalised."""
    return "/api/" + raw_path.split("?", 1)[0].partition(PREFIX)[2]


def _find(method, path):
    try:
        return routes.find(method, path)
    except AppError:
        return None, None


def body_limit(method, path):
    handler = _find(method, path)[0]
    if handler in routes.TAKES_A_FILE:
        return MAX_PICTURE
    return MAX_WORKFLOW_BODY if handler in routes.TAKES_A_WORKFLOW else MAX_BODY


def check_access(method, path, headers):
    """A custom header makes a browser ask first, so other sites cannot call these routes.

    A picture file is the exception, because <img> cannot send headers. A gallery file's address can
    be guessed, so anything a browser marks as coming from another site is refused.
    """
    headers = {name.lower(): value for name, value in headers.items()}
    method = "GET" if method == "HEAD" else method
    if method == "GET" and _find(method, path)[0] in _PICTURE_FILES:
        if "origin" not in headers and headers.get("sec-fetch-site", "none") in ("same-origin", "none"):
            return
    elif headers.get(HEADER.lower()) == "1":
        return
    raise AppError("This request did not come from the Story Studio page.", 403, "forbidden")


def _bytes(method, headers, body, limit, message):
    declared = headers.get("content-length", "0" if method == "DELETE" else "")
    if headers.get("transfer-encoding") or not (declared.isascii() and declared.isdigit()):
        raise AppError("The request size is missing.", 411)
    if len(declared) > 9 or int(declared) > limit or len(body) > limit:
        raise AppError(message, 413, "too_large")
    return body


def _json_body(method, headers, body, limit):
    raw = _bytes(method, headers, body, limit, "The text is too large to send.")
    if not raw:
        return {}
    if headers.get("content-type", "").split(";", 1)[0].strip().lower() != _JSON:
        raise AppError("Only JSON is accepted.", 415)
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise AppError("The request was not valid JSON.")
    if not isinstance(value, dict):
        raise AppError("The request was not valid.")
    return value


def _answer(status, body, kind, cache=None):
    extra = dict(_HEADERS)
    if cache:
        extra["Cache-Control"] = cache
    return status, body, kind, extra


def _json_answer(value, status=200):
    return _answer(status, json.dumps(value).encode("utf-8"), _JSON)


def _failure(key):
    """The log gets the trace, without the key. The page gets no details."""
    sys.stderr.write(redact(traceback.format_exc(), key))
    return _json_answer({"error": "Something went wrong in Story Studio. See ComfyUI's console.",
                         "code": "internal"}, 500)


def dispatch(context, method, path, headers, body_bytes):
    """Answer one request. Returns (status, body bytes, content type, other headers)."""
    headers = {name.lower(): value for name, value in headers.items()}
    method = "GET" if method == "HEAD" else method
    try:
        check_access(method, path, headers)
        if method not in _METHODS:
            raise AppError("Not found.", 404, "not_found")
        handler, match = routes.find(method, path)
        if method == "GET":
            body = {}
        elif handler in routes.TAKES_A_FILE:
            body = {"data": _bytes(method, headers, body_bytes, MAX_PICTURE, "That picture is larger than 30 MB."),
                    "token": headers.get(TOKEN_HEADER.lower())}
        else:
            body = _json_body(method, headers, body_bytes, body_limit(method, path))
        answer = handler(context, match, body)
        if isinstance(answer, File):  # its address changes when the picture does
            return _answer(200, answer.data, answer.kind, "private, max-age=86400")
        return _json_answer(answer)
    except AppError as error:
        return _json_answer({"error": redact(error.message, context.settings.api_key()),
                             "code": error.code}, error.status)
    except Exception:
        return _failure(context.settings.api_key())


def choose_data_dir(env, user_directory, drive=DRIVE):
    """Where films and characters are kept. user_directory is a function, asked only when needed."""
    chosen = env.get("STORY_STUDIO_DATA", "").strip()
    if chosen:
        return os.path.abspath(os.path.expanduser(chosen))
    # Without the mount check, a leftover empty folder would take the films and lose them on restart.
    mine = os.path.join(drive, "MyDrive")
    if os.path.isdir(mine) and (os.path.ismount(drive) or os.path.ismount(mine)):
        return os.path.join(mine, "StoryKit")
    return os.path.join(user_directory(), "story_studio")


def build_context(env, folder_paths, drive=DRIVE):
    data = choose_data_dir(env, folder_paths.get_user_directory, drive)
    os.makedirs(data, exist_ok=True)
    settings = Settings(data, env_key=env.get("OPENROUTER_API_KEY", ""),
                        comfy_input=folder_paths.get_input_directory(),
                        comfy_output=folder_paths.get_output_directory())
    return Context(data, settings, OpenRouter())


def get_context():
    """One per process, made on the first request. A failure is tried again on the next one."""
    global _context
    with _context_lock:
        if _context is None:
            import folder_paths  # only exists inside ComfyUI

            _context = build_context(os.environ, folder_paths)
        return _context


def serve(method, path, headers, body_bytes):
    try:
        check_access(method, path, headers)  # a refused request creates nothing
        context = get_context()
    except AppError as error:
        return _json_answer({"error": error.message, "code": error.code}, error.status)
    except Exception:
        return _failure(os.environ.get("OPENROUTER_API_KEY", ""))
    return dispatch(context, method, path, headers, body_bytes)


async def read_body(request, method, path):
    """The body, or nothing when the request is to be refused anyway."""
    if method not in ("POST", "PUT", "DELETE"):
        return b""
    try:
        check_access(method, path, request.headers)
    except AppError:
        return b""
    limit = body_limit(method, path)
    if request.content_length is None or request.content_length > limit:
        return b""
    data = bytearray()
    while len(data) <= limit:  # a compressed body can grow past its declared length
        chunk = await request.content.read(min(65536, limit + 1 - len(data)))
        if not chunk:
            break
        data += chunk
    return bytes(data)


def register(route_table, web):
    import asyncio

    @route_table.route("*", PREFIX + "{rest:.*}")
    async def _route_kit(request):
        path = api_path(request.raw_path)
        body = await read_body(request, request.method, path)
        loop = asyncio.get_running_loop()
        status, data, kind, extra = await loop.run_in_executor(
            None, serve, request.method, path, request.headers, body)
        return web.Response(status=status, body=data, headers=dict(extra, **{"Content-Type": kind}))


try:
    from aiohttp import web
    from server import PromptServer

    register(PromptServer.instance.routes, web)
except Exception:  # noqa: BLE001 - not running inside ComfyUI
    pass

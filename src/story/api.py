"""Routes for the Story Studio node. They take a workflow and names, never prompt text."""
from __future__ import annotations

import logging
import time
import traceback

from .fill import FillError, fill_clip, fill_picture
from .memory import free_memory
from .takes import TakeError, keep_takes, list_takes, use_picture

HEADER = "X-Story-Studio"
_MAX_SEED = 2 ** 53
_FILL_KEYS = {"kind", "prompt", "seed", "project", "image", "segment"}
_log = logging.getLogger(__name__)


def allowed(headers):
    """A custom header makes a browser ask first, so other sites cannot call these routes."""
    return headers.get(HEADER) == "1"


def _check_keys(payload, keys):
    if not isinstance(payload, dict) or not set(payload) <= keys:
        raise FillError("The request is not in the right format.")


def _dirs():
    import folder_paths  # only exists inside ComfyUI

    return folder_paths.get_output_directory(), folder_paths.get_input_directory()


def fill_impl(payload):
    _check_keys(payload, _FILL_KEYS)
    seed = payload.get("seed")
    if type(seed) is not int or not 0 <= seed < _MAX_SEED:
        raise FillError("The seed is not valid.")
    kind = payload.get("kind")
    if kind == "picture":
        prompt, notes = fill_picture(payload.get("prompt"), seed)
    elif kind == "clip":
        prompt, notes = fill_clip(
            payload.get("prompt"), seed, payload.get("project"),
            payload.get("image"), payload.get("segment"),
        )
    else:
        raise FillError("The request is not in the right format.")
    return {"prompt": prompt, "notes": notes}


def picture_impl(payload, output_dir=None, input_dir=None):
    _check_keys(payload, {"filename", "subfolder"})
    if output_dir is None:
        output_dir, input_dir = _dirs()
    name = use_picture(output_dir, input_dir, payload.get("filename"), payload.get("subfolder", ""))
    return {"name": name}


def takes_impl(payload, output_dir=None):
    _check_keys(payload, {"project"})
    if output_dir is None:
        output_dir = _dirs()[0]
    keep_takes(output_dir, payload.get("project"))
    return {"takes": list_takes(output_dir, payload.get("project"))}


def _comfy_memory():
    """The prompt queue and a reader of free memory, both only inside ComfyUI."""
    import torch
    from comfy import model_management
    from server import PromptServer

    def read_free():
        device = model_management.get_torch_device()
        return (
            int(model_management.get_free_memory(device)),
            int(model_management.get_free_memory(torch.device("cpu"))),
        )

    return PromptServer.instance.prompt_queue, read_free


def free_impl(payload, queue=None, read_free=None):
    _check_keys(payload, set())
    if queue is None:
        queue, read_free = _comfy_memory()
    return free_memory(queue, read_free, time.sleep, time.monotonic)


def respond(impl, payload):
    """Run one impl and return (body, status)."""
    try:
        return impl(payload), 200
    except (FillError, TakeError) as error:
        return {"error": str(error)}, 400
    except Exception as error:  # noqa: BLE001
        # The message is left out because it can quote the payload.
        _log.error(
            "[AnimaFlow Story] %s failed: %s\n%s", impl.__name__, type(error).__name__,
            "".join(traceback.format_tb(error.__traceback__)),
        )
        return {"error": "Something went wrong. See the ComfyUI console."}, 400


try:
    import asyncio

    from aiohttp import web
    from server import PromptServer

    routes = PromptServer.instance.routes

    async def _handle(request, impl):
        if not allowed(request.headers):
            return web.json_response({"error": "Not allowed."}, status=403)
        try:
            payload = await request.json()
        except ValueError:
            return web.json_response({"error": "The request is not valid JSON."}, status=400)
        loop = asyncio.get_running_loop()
        body, status = await loop.run_in_executor(None, respond, impl, payload)
        return web.json_response(body, status=status)

    @routes.post("/wtn/story/fill")
    async def _route_fill(request):
        return await _handle(request, fill_impl)

    @routes.post("/wtn/story/picture")
    async def _route_picture(request):
        return await _handle(request, picture_impl)

    @routes.post("/wtn/story/takes")
    async def _route_takes(request):
        return await _handle(request, takes_impl)

    @routes.post("/wtn/story/free")
    async def _route_free(request):
        return await _handle(request, free_impl)

except Exception:  # noqa: BLE001 - not running inside ComfyUI
    pass

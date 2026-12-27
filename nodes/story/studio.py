"""Story Studio node. All of its work happens in the browser and in src/story/kit_api.py."""
from __future__ import annotations


class AnimaStoryStudio:
    """A node with no sockets. ComfyUI's Run does nothing with it."""

    CATEGORY = "AnimaFlow/Story"
    EXPERIMENTAL = True
    DESCRIPTION = (
        "Plan a film from idea to video prompts inside one node. "
        "ComfyUI's Run button does nothing with it."
    )
    RETURN_TYPES = ()
    RETURN_NAMES = ()
    OUTPUT_TOOLTIPS = ()
    FUNCTION = "noop"

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {}}

    def noop(self):
        return ()

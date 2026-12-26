"""Story Studio test node. All of its work happens in the browser (js/story/)."""
from __future__ import annotations


class AnimaStoryStudio:
    """A node with no sockets. ComfyUI's Run does nothing with it."""

    CATEGORY = "AnimaFlow/Story"
    EXPERIMENTAL = True
    DESCRIPTION = (
        "Test run of your own picture and video workflows from one node. "
        "Use the buttons on the node; ComfyUI's Run button does nothing with it."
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

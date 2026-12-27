"""AnimaFlow — ComfyUI custom nodes for the Rule Builder prompt-authoring line.

A toolkit of focused utility nodes: prompt-rule transforms driven by the
clean-room rules engine (`src/prompt_rules/core/`) and authored via the
visual Rule Builder overlay. Nodes are registered below via
NODE_CLASS_MAPPINGS / NODE_DISPLAY_NAME_MAPPINGS, which ComfyUI reads at
startup.

Add a node:
  1. Implement its class (e.g. in a `nodes/` package).
  2. Import it here and add it to both mappings below.
"""

from __future__ import annotations

from .nodes.anima.context_bridge import AnimaContextBridge
from .nodes.anima.generator import AnimaGenerator
from .nodes.anima.preview import AnimaPreview
from .nodes.controls.control_panel import AnimaControlPanel
from .nodes.controls.loader_panel import AnimaLoaderPanel
from .nodes.controls.lora_loader import AnimaLoraLoader
from .nodes.prompt_rules.prompt_rules import PromptRulesClip, PromptRulesText
from .nodes.story.studio import AnimaStoryStudio
from .nodes.story.test_node import AnimaStoryTest

# Registers the `/wtn/rules/*` aiohttp routes as an import side effect (see
# `src/prompt_rules/api/rules_api.py`); guarded there so this import is a
# no-op outside a live ComfyUI process instead of raising.
from .src.prompt_rules.api import rules_api as _rules_api  # noqa: F401

# Registers the `/wtn/autocomplete` aiohttp route as an import side effect
# (see `src/autocomplete/api.py`); guarded there the same way as `rules_api`
# above. No node class here — tag autocomplete is a cross-cutting service
# consumed by `js/autocomplete/` and attached generically to any matching
# text widget across the whole pack, so nothing is added to
# NODE_CLASS_MAPPINGS for it.
from .src.autocomplete import api as _autocomplete_api  # noqa: F401

# Registers the `/wtn/anima/preview/save_now` aiohttp route as an import
# side effect (see `src/anima/api.py`) -- the Preview's "Save now" button
# (task item 6), guarded there the same way as `rules_api`/`autocomplete`
# above. No node class here either — it's a route the existing `AnimaPreview`
# node's own frontend calls, not a node in its own right.
from .src.anima import api as _anima_api  # noqa: F401

# Registers the `/wtn/model_browser/*` aiohttp routes as an import side
# effect (see `src/model_browser/api.py`) -- the shared, kind-parameterised
# model browser behind `AnimaLoraLoader`'s picker + Civitai lookup
# (docs/lora-loader-design.md), guarded the same way as `rules_api`/
# `autocomplete`/`anima_api` above. No node class here either — it's routes
# a node's own frontend calls, not a node in its own right.
from .src.model_browser import api as _model_browser_api  # noqa: F401

# Installs the browser-cache fix for this pack's own `.mjs`/`.js` files as an
# import side effect (see `src/web_cache/api.py`) -- ported from
# `../ComfyUI-Pixaroma` (MIT, see THIRD_PARTY_NOTICES.md), guarded the same
# way as every other `api.py` above. No node class or route here either — it
# only attaches an `on_response_prepare` hook and a middleware to the live
# aiohttp app.
from .src.web_cache import api as _web_cache_api  # noqa: F401

# Registers the `/wtn/story/*` routes for the Story Studio (test) node.
from .src.story import api as _story_api  # noqa: F401

# Registers the `/wtn/story/kit/*` routes: films, the writer, characters and pictures.
from .src.story import kit_api as _story_kit_api  # noqa: F401

NODE_CLASS_MAPPINGS: dict[str, type] = {
    "PromptRulesClip": PromptRulesClip,
    "PromptRulesText": PromptRulesText,
    "AnimaControlPanel": AnimaControlPanel,
    "AnimaLoaderPanel": AnimaLoaderPanel,
    "AnimaLoraLoader": AnimaLoraLoader,
    "AnimaContextBridge": AnimaContextBridge,
    "AnimaGenerator": AnimaGenerator,
    "AnimaPreview": AnimaPreview,
    "AnimaStoryStudio": AnimaStoryStudio,
    "AnimaStoryTest": AnimaStoryTest,
}
NODE_DISPLAY_NAME_MAPPINGS: dict[str, str] = {
    "PromptRulesClip": "Prompt Rules (CLIP)",
    "PromptRulesText": "Prompt Rules",
    "AnimaControlPanel": "Anima Control Panel",
    "AnimaLoaderPanel": "Anima Loader Panel",
    "AnimaLoraLoader": "Anima LoRA Loader",
    "AnimaContextBridge": "Anima Context Bridge",
    "AnimaGenerator": "Anima Generator",
    "AnimaPreview": "Anima Preview",
    "AnimaStoryStudio": "Story Studio",
    "AnimaStoryTest": "Story Studio (test)",
}

WEB_DIRECTORY = "./js"

__all__ = [
    "NODE_CLASS_MAPPINGS",
    "NODE_DISPLAY_NAME_MAPPINGS",
    "WEB_DIRECTORY",
]

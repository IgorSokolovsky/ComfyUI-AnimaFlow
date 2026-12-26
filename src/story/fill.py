"""Turn a user's API-format workflow into a test run of the fixed prompts. Pure, no ComfyUI."""
from __future__ import annotations

import copy
import json
import re
import uuid

from .prompts import CLIP_PROMPTS, PICTURE_PROMPT

EDITOR = "easy multiTrackEditor"
PROJECT = "easy multitrackProject"
SAVE_PREFIX = "StoryStudio/test"
SEGMENT_FRAMES = 96

_PROJECT_NAME = re.compile(r"[a-z0-9_-]{1,40}")
_IMAGE_NAME = re.compile(r"[A-Za-z0-9_-]{1,80}\.png")
_TEXT_KEYS = ("text", "prompt")
_SEED_KEYS = ("seed", "noise_seed")
_EDITOR_LINKS = ("prompt_override", "image", "audio", "video", "collector")


class FillError(Exception):
    """A problem the user can understand and fix."""


def _is_link(value):
    return (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], (str, int))
        and type(value[1]) is int
    )


def _checked_copy(prompt):
    if not isinstance(prompt, dict) or not prompt:
        raise FillError("This workflow is empty or not in the right format.")
    for node in prompt.values():
        if (
            not isinstance(node, dict)
            or not isinstance(node.get("class_type"), str)
            or not isinstance(node.get("inputs"), dict)
        ):
            raise FillError("This workflow is not in the ComfyUI API format.")
    return copy.deepcopy(prompt)


def _source(prompt, value):
    """The node id a link points to, or None."""
    if _is_link(value) and str(value[0]) in prompt:
        return str(value[0])
    return None


def _ancestors(prompt, node_id):
    """The node itself and everything it depends on."""
    seen = set()
    todo = [node_id]
    while todo:
        current = todo.pop()
        if current in seen:
            continue
        seen.add(current)
        for value in prompt[current]["inputs"].values():
            source = _source(prompt, value)
            if source is not None:
                todo.append(source)
    return seen


def _is_sampler(node):
    inputs = node["inputs"]
    if _is_link(inputs.get("guider")):
        return True
    return _is_link(inputs.get("positive")) and (
        _is_link(inputs.get("latent_image")) or _is_link(inputs.get("latent"))
    )


def _find_encoder(prompt, start):
    queue = [start]
    seen = set()
    while queue:
        current = queue.pop(0)
        if current in seen:
            continue
        seen.add(current)
        inputs = prompt[current]["inputs"]
        if any(isinstance(inputs.get(k), str) or _is_link(inputs.get(k)) for k in _TEXT_KEYS):
            return current
        preferred = [k for k in inputs if k == "positive" or k.startswith(("conditioning", "cond"))]
        for key in preferred or [k for k in inputs if k != "negative"]:
            source = _source(prompt, inputs[key])
            if source is not None:
                queue.append(source)
    return None


def _positive_start(prompt, node_id):
    """Where the positive conditioning of this node comes from, or None."""
    inputs = prompt[node_id]["inputs"]
    guider = _source(prompt, inputs.get("guider"))
    if guider is not None:
        return guider
    return _source(prompt, inputs.get("positive"))


def _image_sources(prompt, nodes, names):
    found = []
    for node_id in nodes:
        for name in names:
            value = prompt[node_id]["inputs"].get(name)
            if _source(prompt, value) is not None:
                link = (str(value[0]), value[1])
                if link not in found:
                    found.append(link)
                break
    return found


def _final_image(prompt, notes):
    samplers = {i for i, n in prompt.items() if _is_sampler(n)}
    if not samplers:
        raise FillError("No sampler was found in the picture workflow.")

    used = {str(v[0]) for n in prompt.values() for v in n["inputs"].values() if _is_link(v)}
    savers = [i for i, n in prompt.items() if n["class_type"] == "SaveImage"]
    sinks = [i for i in prompt if i not in used]

    for nodes, names in ((savers, ("images",)), (sinks, ("images", "image"))):
        found = [
            link for link in _image_sources(prompt, nodes, names)
            if _ancestors(prompt, link[0]) & samplers
        ]
        if found:
            if len(found) > 1:
                notes.append(f"{len(found)} final images found, using the last stage.")
            return max(found, key=lambda link: len(_ancestors(prompt, link[0])))
    raise FillError("No finished image was found. The picture workflow needs a save or preview node.")


def _new_id(prompt):
    numbers = [int(m.group()) for m in (re.match(r"\d+", str(i)) for i in prompt) if m]
    number = max(numbers, default=0) + 1
    while str(number) in prompt:
        number += 1
    return str(number)


def _set_seeds(prompt, node_ids, seed):
    count = 0
    for node_id in node_ids:
        inputs = prompt[node_id]["inputs"]
        for key in _SEED_KEYS:
            if key in inputs and (type(inputs[key]) is int or _is_link(inputs[key])):
                inputs[key] = seed
                count += 1
    return count


def fill_picture(prompt, seed):
    """Return (new_prompt, notes) that makes the test picture and saves it."""
    prompt = _checked_copy(prompt)
    notes = []
    source, slot = _final_image(prompt, notes)
    kept = _ancestors(prompt, source)

    encoders = set()
    for node_id in kept:
        start = _positive_start(prompt, node_id)
        if start is None:
            continue
        encoder = _find_encoder(prompt, start)
        if encoder is not None:
            encoders.add(encoder)
        elif _is_sampler(prompt[node_id]):
            raise FillError("No text box was found behind the sampler of the picture workflow.")
    for encoder in encoders:
        inputs = prompt[encoder]["inputs"]
        for key in _TEXT_KEYS:
            if key in inputs:
                inputs[key] = PICTURE_PROMPT

    seeds = _set_seeds(prompt, kept, seed)
    # Replaced links can leave helper nodes that nothing uses any more.
    kept = _ancestors(prompt, source)
    result = {i: n for i, n in prompt.items() if i in kept}
    result[_new_id(prompt)] = {
        "class_type": "SaveImage",
        "inputs": {"images": [source, slot], "filename_prefix": SAVE_PREFIX},
        "_meta": {"title": "Story Studio save"},
    }
    notes.append(f"Kept {len(kept)} of {len(prompt)} nodes, set {seeds} seed(s).")
    return result, notes


def _stable_id(*parts):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "/".join(("story-studio",) + parts)))


def _segment(project, number, image_name):
    return {
        "id": _stable_id(project, "segment", str(number)),
        "start_frame": (number - 1) * SEGMENT_FRAMES,
        "end_frame": number * SEGMENT_FRAMES,
        "color": "var(--multitrack-task-bg)",
        "content": {
            "media_type": "none",
            "task_mode": "ref",
            "continuity_mode": "shot" if number == 1 else "context",
            "ref_image_size": "max",
            "images": [{
                "id": _stable_id(project, "image", str(number)),
                "source_type": "input",
                "file_path": image_name,
                "file_name": image_name,
            }],
            "muted": False,
            "volume_db": 0,
            "user_prompt": CLIP_PROMPTS[number],
        },
    }


def _timeline(project, image_name):
    return {
        "muted": False,
        "volume_db": 0,
        "task_markers": [],
        "task_overview": False,
        "total_length": SEGMENT_FRAMES * 2,
        "frame_rate": 24,
        "tracks": [{
            "id": _stable_id(project, "track"),
            "name": "Task 0",
            "type": "task",
            "task_mode": "default",
            "color": "var(--multitrack-task-bg)",
            "muted": False,
            "solo": False,
            "volume_db": 0,
            "locked": False,
            "segments": [_segment(project, n, image_name) for n in (1, 2)],
        }],
    }


def _only(prompt, class_type, label):
    found = [i for i, n in prompt.items() if n["class_type"] == class_type]
    if len(found) != 1:
        raise FillError(
            f"The video workflow needs exactly one {label} node, but it has {len(found)}."
        )
    return found[0]


def fill_clip(prompt, seed, project, image_name, segment):
    """Return (new_prompt, notes) that makes one test clip as a new take."""
    prompt = _checked_copy(prompt)
    if not isinstance(project, str) or not _PROJECT_NAME.fullmatch(project):
        raise FillError("The project name is not valid.")
    if not isinstance(image_name, str) or not _IMAGE_NAME.fullmatch(image_name):
        raise FillError("The picture name is not valid.")
    if type(segment) is not int or segment not in CLIP_PROMPTS:
        raise FillError("Only clip 1 and clip 2 can be made.")

    editor_id = _only(prompt, EDITOR, "MultiTrack Editor")
    project_id = _only(prompt, PROJECT, "MultiTrack Project")
    tracks = _source(prompt, prompt[project_id]["inputs"].get("tracks_info"))
    if tracks is None or editor_id not in _ancestors(prompt, tracks):
        raise FillError("The MultiTrack Editor is not connected to the MultiTrack Project.")

    editor = prompt[editor_id]["inputs"]
    for name in _EDITOR_LINKS:
        if _is_link(editor.get(name)):
            del editor[name]
    editor["track_data"] = json.dumps(_timeline(project, image_name))

    inputs = prompt[project_id]["inputs"]
    inputs["project_name"] = project
    inputs["project_save"] = "new"
    inputs["segment_start_number"] = segment
    inputs["segment_count"] = 1
    inputs["seed"] = seed
    if "1st_pass_only" in inputs:
        inputs["1st_pass_only"] = False

    kept = _ancestors(prompt, project_id)
    _set_seeds(prompt, kept - {project_id}, seed)
    kept = _ancestors(prompt, project_id)
    result = {i: n for i, n in prompt.items() if i in kept}
    result[_new_id(prompt)] = {
        "class_type": "PreviewAny",
        "inputs": {"source": [project_id, 0]},
        "_meta": {"title": "Story Studio output"},
    }
    return result, [f"Kept {len(kept)} of {len(prompt)} nodes, clip {segment}."]

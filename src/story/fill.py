"""Turn a user's API-format workflow into a run with our text, size and picture. Pure, no ComfyUI."""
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
# Prompt boxes of other encoders (SDXL, Flux, Lumina). They are only ever emptied.
_OTHER_TEXT_KEYS = ("text_g", "text_l", "clip_l", "t5xxl", "user_prompt")
# Inputs that never carry conditioning, so no prompt box of the positive side is behind them.
_NOT_CONDITIONING = ("clip", "model", "vae", "image", "pixels", "latent", "samples", "mask", "control_net",
                     "width", "height", "noise", "sampler", "sigmas", "seed")
_EMPTIED = "The other prompt boxes of this workflow were emptied."
_SEED_KEYS = ("seed", "noise_seed")
_EDITOR_LINKS = ("prompt_override", "image", "audio", "video", "collector")
IMAGE_JOBS = ("edit", "sheet")
_NO_PICTURE = (
    "This workflow has no picture to start from. If its Load Image node is bypassed, "
    "switch it on and save the workflow again."
)
_NO_TEXT = "No text box was found behind the sampler of the picture workflow."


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


def _positive_side(prompt, start):
    """Every node the positive conditioning is made from."""
    queue, seen = [start], {start}
    while queue:
        inputs = prompt[queue.pop()]["inputs"]
        for key, value in inputs.items():
            name = key.lower()
            if (key in _TEXT_KEYS or key in _OTHER_TEXT_KEYS or name.startswith(_NOT_CONDITIONING)
                    or "neg" in name or "uncond" in name):
                continue
            source = _source(prompt, value)
            if source is not None and source not in seen:
                seen.add(source)
                queue.append(source)
    return seen


def _write_text(prompt, kept, text, notes):
    """The first encoder behind each positive input gets the text, every other one on the positive
    side is emptied. Returns how many got the text."""
    starts, positive = {}, {}
    for node_id in prompt:
        if node_id in kept:
            start = _positive_start(prompt, node_id)
            if start is not None:
                starts[node_id] = start
                positive[node_id] = _positive_side(prompt, start)
    inside = set().union(*positive.values()) if positive else set()
    encoders = set()
    for node_id, start in starts.items():
        if node_id in inside:  # a step of the conditioning itself, such as ControlNet
            continue
        encoder = _find_encoder(prompt, start)
        if encoder is not None:
            encoders.add(encoder)
        elif _is_sampler(prompt[node_id]):
            raise FillError(_NO_TEXT)
    emptied = False
    for node_id in inside | encoders:
        inputs = prompt[node_id]["inputs"]
        for key in _TEXT_KEYS + _OTHER_TEXT_KEYS:
            value = inputs.get(key)
            if not isinstance(value, str) and not _is_link(value):
                continue
            ours = node_id in encoders and key in _TEXT_KEYS
            emptied = emptied or (not ours and value != "")
            inputs[key] = text if ours else ""
    if emptied:
        notes.append(_EMPTIED)
    return len(encoders)


def _finish(prompt, kept, source, slot, seed, prefix, notes):
    """Set the seeds, drop what the final image does not need and save it."""
    seeds = _set_seeds(prompt, kept, seed)
    # Replaced links can leave helper nodes that nothing uses any more.
    kept = _ancestors(prompt, source)
    result = {i: n for i, n in prompt.items() if i in kept}
    result[_new_id(prompt)] = {
        "class_type": "SaveImage",
        "inputs": {"images": [source, slot], "filename_prefix": prefix},
        "_meta": {"title": "Story Studio save"},
    }
    notes.append(f"Kept {len(kept)} of {len(prompt)} nodes, set {seeds} seed(s).")
    return result, notes


def fill_picture(prompt, seed):
    """Return (new_prompt, notes) that makes the test picture and saves it."""
    prompt = _checked_copy(prompt)
    notes = []
    source, slot = _final_image(prompt, notes)
    kept = _ancestors(prompt, source)
    _write_text(prompt, kept, PICTURE_PROMPT, notes)
    return _finish(prompt, kept, source, slot, seed, SAVE_PREFIX, notes)


def _nearest_first(prompt, start):
    queue, seen = [start], {start}
    while queue:
        current = queue.pop(0)
        yield current
        for value in prompt[current]["inputs"].values():
            source = _source(prompt, value)
            if source is not None and source not in seen:
                seen.add(source)
                queue.append(source)


def _samplers(prompt, kept):
    """The kept samplers, the first stage first."""
    found = [i for i in prompt if i in kept and _is_sampler(prompt[i])]
    return sorted(found, key=lambda i: len(_ancestors(prompt, i)))


def _positive_int(value):
    return type(value) is int and value > 0


def _side(prompt, node_id, name, passed):
    """The number behind a width or height input, following links. Nodes passed go into `passed`."""
    value, seen = prompt[node_id]["inputs"].get(name), set()
    while True:
        source = _source(prompt, value)
        if source is None or source in seen:
            return value if _positive_int(value) else None
        seen.add(source)
        passed.append(source)
        value = prompt[source]["inputs"].get(name)


def _megapixel_area(prompt, node_ids):
    for node_id in node_ids:
        for name, value in prompt[node_id]["inputs"].items():
            if "megapixel" in name.lower() and type(value) in (int, float) and 0 < value <= 64:
                return value * 1024 * 1024
    return None


def _state_area(prompt, node_ids):
    """The pixels of a size picker that keeps "w" and "h" in one of its inputs."""
    for node_id in node_ids:
        for value in prompt[node_id]["inputs"].values():
            if isinstance(value, str) and value.lstrip().startswith("{"):
                try:
                    value = json.loads(value)
                except (ValueError, RecursionError):
                    continue
            if isinstance(value, dict) and _positive_int(value.get("w")) and _positive_int(value.get("h")):
                return value["w"] * value["h"]
    return None


def _shaped(area, aspect, notes):
    """A width and height of this shape with about this many pixels, 1 megapixel when unknown."""
    if area is None:
        area = 1024 * 1024
        notes.append("The workflow's picture size could not be read, so 1 megapixel is used.")
    across, down = aspect
    return {
        name: max(32, int(side ** 0.5 / 32 + 0.5) * 32)
        for name, side in (("width", area * across / down), ("height", area * down / across))
    }


def _empty_latent_creator(prompt, latent):
    """The node at the start of the latent chain when it only makes an empty latent, else None."""
    for node_id in _ancestors(prompt, latent):
        kind = prompt[node_id]["class_type"]
        if "LoadImage" in kind or ("VAE" in kind and "Encode" in kind):
            return None  # an encoded picture: its size is the picture's
    seen = set()
    while latent not in seen:
        seen.add(latent)
        links = {k: _source(prompt, v) for k, v in prompt[latent]["inputs"].items()}
        links = {k: v for k, v in links.items() if v is not None}
        if not links:
            return latent
        onward = [v for k, v in links.items() if "latent" in k.lower() or k == "samples"]
        if not onward:
            break
        latent = onward[0]
    return None


def _set_size(prompt, kept, aspect, notes):
    """Give the picture the wanted shape, keeping the workflow's own number of pixels."""
    for sampler in _samplers(prompt, kept):
        sampled = prompt[sampler]["inputs"]
        key = next((k for k in ("latent_image", "latent") if _source(prompt, sampled.get(k))), None)
        if key is None:
            continue
        latent = _source(prompt, sampled[key])
        for node_id in _nearest_first(prompt, latent):
            inputs = prompt[node_id]["inputs"]
            if "width" in inputs and "height" in inputs:
                passed = []
                width = _side(prompt, node_id, "width", passed)
                height = _side(prompt, node_id, "height", passed)
                if width and height:
                    area = width * height
                else:
                    area = _megapixel_area(prompt, passed) or _state_area(prompt, passed)
                inputs.update(_shaped(area, aspect, notes))
                return
        creator = _empty_latent_creator(prompt, latent)
        if creator is not None:  # a size picker that makes the latent itself cannot be told a shape
            new_id = _new_id(prompt)
            size = _shaped(_state_area(prompt, [creator]), aspect, notes)
            prompt[new_id] = {
                "class_type": "EmptySD3LatentImage",
                "inputs": dict(size, batch_size=1),
                "_meta": {"title": "Story Studio size"},
            }
            sampled[key] = [new_id, 0]
            notes.append("The workflow's size picker was replaced by an empty picture of the wanted shape.")
            return
    notes.append("No width and height were found, so the workflow's own picture size is used.")


def _set_image(prompt, kept, image_name, notes):
    loaders = [
        i for i, n in prompt.items()
        if i in kept and "LoadImage" in n["class_type"] and n["class_type"] != "LoadImageMask"
        and isinstance(n["inputs"].get("image"), str)
    ]
    if not loaders:
        raise FillError(_NO_PICTURE)
    chosen = loaders[0]
    if len(loaders) > 1:
        starts = [_positive_start(prompt, i) for i in _samplers(prompt, kept)]
        feeding = [
            i for start in starts if start is not None
            for i in _nearest_first(prompt, start) if i in loaders
        ]
        chosen = feeding[0] if feeding else chosen
        notes.append(
            f"{len(loaders)} Load Image nodes: the picture goes into node {chosen}, "
            "the others are left as they are."
        )
    prompt[chosen]["inputs"]["image"] = image_name


def fill_job(prompt, job, text, seed, size, image_name, prefix):
    """Return (new_prompt, notes) for one picture, edit or sheet. size is the shape as (across, down)."""
    prompt = _checked_copy(prompt)
    notes = []
    source, slot = _final_image(prompt, notes)
    if not _write_text(prompt, _ancestors(prompt, source), text, notes):
        raise FillError(_NO_TEXT)
    _set_size(prompt, _ancestors(prompt, source), size, notes)
    kept = _ancestors(prompt, source)
    if job in IMAGE_JOBS:
        _set_image(prompt, kept, image_name, notes)
    return _finish(prompt, kept, source, slot, seed, prefix, notes)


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


def _video_nodes(prompt):
    """The one editor and the one project node of a video workflow, checked to be linked."""
    editor_id = _only(prompt, EDITOR, "MultiTrack Editor")
    project_id = _only(prompt, PROJECT, "MultiTrack Project")
    tracks = _source(prompt, prompt[project_id]["inputs"].get("tracks_info"))
    if tracks is None or editor_id not in _ancestors(prompt, tracks):
        raise FillError("The MultiTrack Editor is not connected to the MultiTrack Project.")
    return editor_id, project_id


def _named(inputs, name):
    """An input, also when it is a child of a dynamic choice such as "resolution.width"."""
    return [key for key in inputs if key == name or key.endswith("." + name)]


def _run_video(prompt, editor_id, project_id, track_data, project, number, seed):
    """Put the timeline in, set the project node to make one segment and drop what it does not need."""
    editor = prompt[editor_id]["inputs"]
    for name in _EDITOR_LINKS:
        if _is_link(editor.get(name)):
            del editor[name]
    editor["track_data"] = json.dumps(track_data)

    inputs = prompt[project_id]["inputs"]
    wanted = {"project_name": project, "project_save": "new", "segment_start_number": number,
              "segment_count": 1, "seed": seed}
    for name, value in wanted.items():
        for key in _named(inputs, name) + [name]:
            inputs[key] = value
    for key in _named(inputs, "1st_pass_only"):
        inputs[key] = False

    kept = _ancestors(prompt, project_id)
    _set_seeds(prompt, kept - {project_id}, seed)
    kept = _ancestors(prompt, project_id)
    result = {i: n for i, n in prompt.items() if i in kept}
    result[_new_id(prompt)] = {
        "class_type": "PreviewAny",
        "inputs": {"source": [project_id, 0]},
        "_meta": {"title": "Story Studio output"},
    }
    return result, len(kept)


def fill_clip(prompt, seed, project, image_name, segment):
    """Return (new_prompt, notes) that makes one test clip as a new take."""
    prompt = _checked_copy(prompt)
    if not isinstance(project, str) or not _PROJECT_NAME.fullmatch(project):
        raise FillError("The project name is not valid.")
    if not isinstance(image_name, str) or not _IMAGE_NAME.fullmatch(image_name):
        raise FillError("The picture name is not valid.")
    if type(segment) is not int or segment not in CLIP_PROMPTS:
        raise FillError("Only clip 1 and clip 2 can be made.")

    editor_id, project_id = _video_nodes(prompt)
    result, kept = _run_video(prompt, editor_id, project_id, _timeline(project, image_name), project, segment, seed)
    return result, [f"Kept {kept} of {len(prompt)} nodes, clip {segment}."]


# ---- the clips of a film ----

NEUTRAL_CLIP = "A quiet, empty room."
TAIL_FRAMES = 96  # a last "context" segment: EasyMedia only saves a range when one follows
_ASPECTS = {"wide": ("16:9 (Widescreen)", (16, 9)), "phone": ("9:16 (Portrait Widescreen)", (9, 16)),
            "square": ("1:1 (Square)", (1, 1))}
_BY_PIXELS = "width x height (megapixels)"


def _scalar(prompt, value, *names):
    """The number behind an input that may be a link to a node holding it."""
    seen = set()
    while True:
        source = _source(prompt, value)
        if source is None or source in seen:
            return value if type(value) in (int, float) and value > 0 else None
        seen.add(source)
        inputs = prompt[source]["inputs"]
        value = next((inputs[n] for n in names + ("value",) if n in inputs), None)


def _shape_video(prompt, editor_id, project_id, shape, notes):
    """Give the editor the film's shape and its own number of pixels. Returns the size in words."""
    choice, aspect = _ASPECTS[shape]
    editor = prompt[editor_id]["inputs"]
    ratios = _named(editor, "aspect_ratio")
    widths, heights = _named(editor, "width"), _named(editor, "height")
    if ratios:
        for key in ratios:
            editor[key] = choice
        keys = _named(editor, "megapixels")
        pixels = _scalar(prompt, editor[keys[0]], "megapixels") if keys else None
        if pixels is None and keys and isinstance(editor[keys[0]], str):
            pixels = editor[keys[0]]
        size = f"mp:{float(pixels):g}" if pixels is not None else "mp:?"
    elif widths and heights:
        width = _scalar(prompt, editor[widths[0]], "width")
        height = _scalar(prompt, editor[heights[0]], "height")
        area = width * height if width and height else None
        shaped = _shaped(area, aspect, notes)
        editor[widths[0]], editor[heights[0]] = shaped["width"], shaped["height"]
        size = f"{shaped['width']}x{shaped['height']}"
    else:
        preset = re.search(r"(\d{2,5})\s*x\s*(\d{2,5})", str(editor.get("resolution", "")))
        pixels = round(int(preset[1]) * int(preset[2]) / (1024 * 1024), 2) if preset else 1.0
        if not preset:
            notes.append("The workflow's video size could not be read, so 1 megapixel is used.")
        editor.update({"resolution": _BY_PIXELS, "resolution.aspect_ratio": choice,
                       "resolution.megapixels": pixels})
        size = f"mp:{pixels:g}"
    inputs = prompt[project_id]["inputs"]
    keys = _named(inputs, "upscale_by")
    upscale = _scalar(prompt, inputs[keys[0]], "upscale_by") if keys else None
    return f"{shape}|{size}|up:{upscale if upscale is not None else 1:g}"


def video_size(prompt, shape):
    """The size a clip would be made in. Also tells whether this is a usable video workflow."""
    prompt = _checked_copy(prompt)
    editor_id, project_id = _video_nodes(prompt)
    return _shape_video(prompt, editor_id, project_id, shape, [])


def _clip_timeline(project, lane, text, images):
    """The lane's segments and the tail. Only the last of the lane has the prompt and the pictures."""
    segments, start = [], 0
    for number, frames in enumerate(list(lane) + [TAIL_FRAMES], 1):
        made = number == len(lane)
        segments.append({
            "id": _stable_id(project, "segment", str(number)),
            "start_frame": start,
            "end_frame": start + frames,
            "color": "var(--multitrack-task-bg)",
            "content": {
                "media_type": "none",
                "task_mode": "ref",
                "continuity_mode": "shot" if number == 1 else "context",
                "ref_image_size": "max",
                "images": [{"id": _stable_id(project, "image", str(number), str(index)), "source_type": "input",
                            "file_path": name, "file_name": name}
                           for index, name in enumerate(images)] if made else [],
                "muted": False,
                "volume_db": 0,
                "user_prompt": text if made else NEUTRAL_CLIP,
            },
        })
        start += frames
    return {
        "muted": False, "volume_db": 0, "task_markers": [], "task_overview": False,
        "total_length": start, "frame_rate": 24,
        "tracks": [{
            "id": _stable_id(project, "track"), "name": "Task 0", "type": "task", "task_mode": "default",
            "color": "var(--multitrack-task-bg)", "muted": False, "solo": False, "volume_db": 0,
            "locked": False, "segments": segments,
        }],
    }


def fill_video(prompt, seed, project, lane, text, images, shape):
    """Return (new_prompt, notes, size) that makes the last clip of the lane."""
    prompt = _checked_copy(prompt)
    notes = []
    editor_id, project_id = _video_nodes(prompt)
    size = _shape_video(prompt, editor_id, project_id, shape, notes)
    timeline = _clip_timeline(project, lane, text, images)
    result, kept = _run_video(prompt, editor_id, project_id, timeline, project, len(lane), seed)
    notes.append(f"Kept {kept} of {len(prompt)} nodes, segment {len(lane)}.")
    return result, notes, size

"""Making a clip with the user's video workflow and EasyMedia: what carries on from what, and Rule 1."""
import os
import re

from ..fill import fill_video, video_size
from . import make
from .errors import AppError
from .film import clean_film
from .finish import for_video
from .library import is_minor
from .takes import continuable, easy_folder, generations, prompt_mark, stamp, video_path
from .video.clips import MAX_REFERENCES, basis, find_clip, references

FPS = 24
MAX_FIRST, MAX_CARRIED = 362, 323  # one run samples at most 362 frames, and carrying on needs some more
MAX_GENERATIONS = 10               # EasyMedia keeps this many per segment, then overwrites the oldest
_ARTIFACTS = ("video|audio|locked_audio|render_latent|render_conditioning|context_conditioning|"
              "context_latent|context_latent_low|anchor_latent|anchor_latent_low")
_DELETED = ("video", "locked_audio", "latent", "render_latent", "context_latent", "context_latent_low",
            "render_conditioning", "context_conditioning")
_MAX_SEED = 2 ** 53


def frames(seconds, index):
    """A length on EasyMedia's grid, so that no boundary ever moves between runs."""
    if index == 0:
        return min(5 + 17 * int((seconds * FPS - 5) / 17 + .5), MAX_FIRST)
    found = 17 * int(seconds * FPS / 17 + .5)
    if found > MAX_CARRIED:
        raise AppError("A clip that carries on can last 13 seconds at most.", 400, "too_long")
    return found


def _output(context):
    folder = context.settings.comfy_output()
    if not folder or not os.path.isdir(folder):
        raise AppError("ComfyUI's output folder was not found. Check it in Settings, under ComfyUI folders.",
                       409, "no_folder")
    return folder


def _film_folder(context, film_id):
    """The film's pictures folder. Refuses a film that does not exist."""
    return context.projects.pictures_folder(film_id)


def _shown(context, film_id, take, output):
    return {"id": take["id"], "clip": take["clip"], "n": take["n"], "seconds": take["seconds"],
            "parent": take["parent"], "at": take["at"], "prompt_basis": take["prompt_basis"],
            "prompt_mark": take.get("prompt_mark", ""),
            "continuable": continuable(output, take), "url_filename": take["file"],
            "url_subfolder": "story_studio/%s" % film_id}


def listing(context, film_id):
    _film_folder(context, film_id)
    output = _output(context)
    folder = context.takes.folder(output, film_id)
    return {"takes": [_shown(context, film_id, take, output)
                      for take in context.takes.collect(output, film_id) if (folder / take["file"]).is_file()]}


def collect(context, film_id, run):
    _film_folder(context, film_id)
    output = _output(context)
    for take in context.takes.collect(output, film_id):
        if take["run"] == run:
            return {"take": _shown(context, film_id, take, output)}
    raise AppError("That clip is not finished yet.", 409, "not_ready")


def _parent(film_clip, takes, output):
    """The take of the clip before that this one carries on from: the approved one, else the newest."""
    mine = sorted((t for t in takes if t["clip"] == film_clip["id"]), key=lambda t: t["n"])
    if not mine:
        raise AppError("Make the clip before this one first: this clip carries on from it.", 400, "no_parent")
    chosen = next((t for t in mine if t["id"] == film_clip["approved"]), mine[-1])
    if not continuable(output, chosen):
        raise AppError("Take %d of the clip before can no longer be carried on from. Approve a newer take or "
                       "make it again." % chosen["n"], 400, "parent_gone")
    return chosen


def _used_numbers(folder, index):
    """{number: {file: time}} as EasyMedia counts them: any file of a segment takes its number."""
    name = re.compile(r"(?:%s)_%d_([0-9]+)(?:\.[^.]+)?" % (_ARTIFACTS, index))
    used = {}
    for path in folder.iterdir() if folder.is_dir() else ():
        match = name.fullmatch(path.name)
        if match and 1 <= int(match[1]) <= MAX_GENERATIONS:
            try:
                used.setdefault(int(match[1]), {})[path.name] = path.stat().st_mtime
            except OSError:
                continue
    return used


def _overwrites(used, approved):
    """Whether the number EasyMedia would take next belongs to an approved take."""
    if len(used) < MAX_GENERATIONS:
        return False
    oldest = min(min(times.values()) for times in used.values())
    return any(min(times.values()) == oldest and number in approved for number, times in used.items())


def _room(film, takes, output, project, index):
    """What to delete first, so that EasyMedia does not overwrite an approved take by itself."""
    folder = easy_folder(output, project)
    used = _used_numbers(folder, index)
    found = generations(output, project, index).values()
    approved_takes = {clip["approved"] for scene in film["scenes"] for clip in scene["clips"]}
    kept = {(t["video"], t["updated_at"]) for t in takes if t["id"] in approved_takes}
    approved, others = set(), []
    for record in found:
        if (video_path(project, record["video"]), stamp(record)) in kept:
            approved.add(int(record["video"].rsplit("_", 1)[1].split(".")[0]))
        else:
            others.append(record)
    if not _overwrites(used, approved):
        return []
    for record in sorted(others, key=stamp):
        gone = {str(record.get(field)) for field in _DELETED}  # what EasyMedia's DELETE removes
        left = {number: {name: at for name, at in times.items() if name not in gone}
                for number, times in used.items()}
        if not _overwrites({number: times for number, times in left.items() if times}, approved):
            return [{"project_name": project, "segment_index": index,
                     "file_path": video_path(project, record["video"])}]
    raise AppError("EasyMedia has no place left here without overwriting an approved take.", 400, "full")


def _pictures(context, folder, refs):
    """The file behind picture 1, 2, 3: the sheet if there is one, else the portrait."""
    paths, missing = [], []
    for _, row in refs:
        try:
            paths.append(context.pictures.path(folder, row["sheet"] or row["picture"]))
        except AppError:
            missing.append(row["name"] or "one without a name")
    if missing:
        raise AppError("These have no picture yet: %s." % ", ".join(missing), 400, "missing_pictures")
    return paths


def _check_people(context, folder, film, refs):
    """Rule 1: neither picture of an adult in the clip may be of someone who is or may be under 18."""
    for kind, row in refs:
        if kind != "person" or is_minor(row):
            continue
        message = ("%s's picture shows someone who is or may be under 18, so it cannot be used for an adult "
                   "character. Make a new portrait first." % (row["name"] or "A character"))
        for picture_id in {row["sheet"], row["picture"]} - {""}:
            try:
                path = context.pictures.path(folder, picture_id)
            except AppError:
                continue  # not on disk, so it cannot be sent
            make.check_reference(context, path, row, film, message)


def _children_in_props(context, film, refs, paths):
    """A child in the photo of a place or an object (a family photo) counts as someone under 18 being shown."""
    return [{"name": row["name"], "age": "under 18"} for path, (kind, row) in zip(paths, refs)
            if path and kind != "person" and make.shows_minor(context, path, row, film)]


def copy_prompt(context, film_id, film_data, text, clip_id):
    """The Copy button for a clip's prompt, as strict about its pictures as making the clip."""
    folder = _film_folder(context, film_id)
    film = clean_film(film_data)
    scene, index = find_clip(film, clip_id)
    refs = references(film, scene, scene["clips"][index])
    paths = []
    for _, row in refs:
        try:
            paths.append(context.pictures.path(folder, row["sheet"] or row["picture"]))
        except AppError:
            paths.append(None)  # no picture yet, so there is nothing to judge
    checked = context.assistant.copy(film_data, text, clip_id=clip_id,
                                     also_shown=_children_in_props(context, film, refs, paths))
    if "blocked" not in checked:
        _check_people(context, folder, film, refs)
    return checked


def joining(context, film_id, body):
    _film_folder(context, film_id)
    output = _output(context)
    takes = context.takes.collect(output, film_id)
    return context.films.start(context, film_id, body, output, context.takes.folder(output, film_id), takes)


def finished(context, film_id):
    _film_folder(context, film_id)
    folder = context.takes.folder(_output(context), film_id) / "film"
    return {"files": context.films.listing(folder, "story_studio/%s/film" % film_id)}


def make_clip(context, film_id, body):
    folder = _film_folder(context, film_id)
    film_data, clip_id, seed = body.get("film"), body.get("clip"), body.get("seed")
    if type(seed) is not int or not 0 <= seed < _MAX_SEED:
        raise AppError("The seed is not valid.")
    context.refuse_key({"film": film_data})  # the prompt ends up inside the video file
    film = clean_film(film_data)
    scene, index = find_clip(film, clip_id)
    clip = scene["clips"][index]

    entry = context.workflows.entry("video")
    prompt = body.get("prompt") if entry["source"] == "saved" else entry["prompt"]
    if prompt is None:
        raise AppError("The workflow was not sent. Choose it again.")
    if not clip["prompt"]["text"].strip():
        raise AppError("Write the video prompt of this clip first.", 400, "no_prompt")
    refs = references(film, scene, clip)
    if clip["prompt"]["refs"] != [row["id"] for _, row in refs]:
        raise AppError("The people, the place or the objects changed, so the picture numbers in the prompt are "
                       "wrong. Write it again.", 400, "old_numbers")
    paths = _pictures(context, folder, refs)
    if len(refs) > MAX_REFERENCES:
        raise AppError("This clip uses %d pictures, and %d is the most." % (len(refs), MAX_REFERENCES),
                       400, "too_many")

    carries = clip["continues"] and index > 0
    own = frames(clip["seconds"], 1 if carries else 0)
    output = _output(context)
    takes = context.takes.collect(output, film_id)
    parent = _parent(scene["clips"][index - 1], takes, output) if carries else None
    size = make.filling(video_size, prompt, film["shape"])
    if parent and parent["size"] != size:
        raise AppError("Take %d of the clip before was made in another size. Make it again first." % parent["n"],
                       400, "other_size")
    project = parent["project"] if parent else "story-%s-%s" % (film_id[:8], clip["id"])
    segment = parent["index"] + 1 if parent else 0
    lane = (parent["lane"] if parent else []) + [own]
    remove = _room(film, takes, output, project, segment)

    # Rule 1, the same gate as for a copied video prompt. Nothing is filled or copied before it.
    checked = context.assistant.copy(film_data, clip["prompt"]["text"], clip_id=clip["id"],
                                     also_shown=_children_in_props(context, film, refs, paths))
    if "blocked" in checked:
        return checked
    _check_people(context, folder, film, refs)

    names = [context.pictures.input_name(path, row["name"]) for path, (_, row) in zip(paths, refs)]
    filled, notes, size = make.filling(fill_video, prompt, seed, project, lane, checked["text"], names, film["shape"])
    for path, (_, row) in zip(paths, refs):  # copied last, so a refusal leaves nothing behind
        context.pictures.send(path, context.settings.values()["input_dir"], row["name"])
    run = context.takes.add_pending(output, film_id, {
        "clip": clip["id"], "seconds": clip["seconds"], "frames": own, "lane": lane, "project": project,
        "index": segment, "seed": seed, "size": size, "parent": parent["id"] if parent else "",
        "prompt_basis": basis(for_video(film), scene, index), "prompt_mark": prompt_mark(clip["prompt"]["text"])})
    activate = None
    if parent:
        activate = {"project_name": project, "segment_index": parent["index"], "file_path": parent["video"]}
    return {"prompt": filled, "notes": notes, "run": run, "activate": activate, "remove": remove}

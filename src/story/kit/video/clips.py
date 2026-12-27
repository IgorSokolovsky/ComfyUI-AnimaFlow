"""Questions about one clip: its shots, its reference pictures, and what its prompt is written from."""
import hashlib
import json
import re

from ..errors import AppError

MAX_REFERENCES = 9  # EasyMedia's limit for one segment


def find_clip(film, clip_id):
    """Return (scene, index of the clip in it)."""
    for scene in film["scenes"]:
        for index, clip in enumerate(scene["clips"]):
            if clip["id"] == clip_id:
                return scene, index
    raise AppError("That clip is no longer in the film.", 409, "gone")


def shots(clip):
    """Every shot in order: {at, until, what, line, framing, camera}. A clip without cuts is one shot."""
    found = [dict(clip, at=0)] + clip["cuts"]
    ends = [shot["at"] for shot in found[1:]] + [clip["seconds"]]
    return [{"at": shot["at"], "until": until, "what": shot["what"], "framing": shot["framing"], "camera": shot["camera"],
             "line": shot["line"] if shot["line"] and shot["line"]["text"].strip() else None}
            for shot, until in zip(found, ends)]


def speakers(clip):
    """The ids of who speaks, in order of their first words. "" is an unknown voice."""
    return list(dict.fromkeys(shot["line"]["who"] for shot in shots(clip) if shot["line"]))


def references(film, scene, clip):
    """The rows behind picture 1, 2, 3...: the people who are visible, the place, the objects.
    A row without a picture keeps its number, so a prompt stays right when the picture is made later."""
    found = [("person", row) for row in film["characters"] if row["id"] in clip["who"]]
    found += [("place", row) for row in film["places"] if row["id"] == scene["place"]]
    return found + [("object", row) for row in film["objects"] if row["id"] in clip["objects"]]


def heard_only(film, clip):
    """People who speak in the clip and are not visible."""
    voices = speakers(clip)
    return [row for row in film["characters"] if row["id"] in voices and row["id"] not in clip["who"]]


def shown_people(film, clip_id, text=""):
    """Who a video prompt is about, for the stricter Rule 1 check: visible, speaking, or named in it."""
    scene, index = find_clip(film, clip_id)
    clip = scene["clips"][index]
    everything = " ".join([text, clip["end"]] + [shot["what"] for shot in shots(clip)])
    return [row for row in film["characters"]
            if row["id"] in clip["who"] or row["id"] in speakers(clip)
            or row["name"].strip() and re.search(r"(?<!\w)%s(?!\w)" % re.escape(row["name"].strip()), everything, re.I)]


def starts_from(scene, index):
    return scene["clips"][index - 1]["end"] if index else ""


def basis(film, scene, index):
    """Marks everything a prompt is written from. When it changes, the prompt needs another look."""
    clip = scene["clips"][index]
    used = [film["style"], film["shape"], film["type"], film["music"], scene["light"], scene["mood"], scene["layout"],
            starts_from(scene, index), clip["continues"], clip["seconds"], clip["end"], shots(clip),
            [[row["name"], row.get("age", ""), row["look"], row.get("voice", "")]
             for row in [row for _, row in references(film, scene, clip)] + heard_only(film, clip)]]
    return hashlib.sha256(json.dumps(used).encode()).hexdigest()[:12]

"""Read the writer's replies strictly. Whatever does not fit is asked for again, never half used."""
import json
import math
import re

from ..errors import AppError
from ..film import CAMERAS, FRAMINGS, LIGHTS, MAX_CLIP, MAX_CUTS, MIN_CLIP, clean_video_prompt, new_id, with_length


class BadReply(Exception):
    """The message goes back to the model and to the page, so it never quotes the reply.
    usable: a result that may be used after all when asking again does not make it better."""

    def __init__(self, message, usable=None):
        super().__init__(message)
        self.usable = usable


def read_object(reply):
    reply = reply.strip()
    fenced = re.fullmatch(r"```[a-zA-Z]*[ \t]*\n(.*)\n[ \t]*```", reply, re.S)
    if fenced:
        reply = fenced.group(1).strip()
    first, last = reply.find("{"), reply.rfind("}")
    try:
        value = json.loads(reply[first:last + 1]) if first >= 0 else None
    except (ValueError, RecursionError):
        value = None
    if not isinstance(value, dict):
        raise BadReply("It was not one valid JSON object.")
    return value


def words(value, label, limit, needed=True):
    if value is None and not needed:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise BadReply("%s is missing or not valid." % label)
    value = value.encode("utf-8", "replace").decode("utf-8").strip()
    if needed and not value:
        raise BadReply("%s is empty." % label)
    return value


def items(value, label, low, high):
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise BadReply("The list of %s is missing or not valid." % label)
    if not low <= len(value) <= high:
        wanted = str(low) if low == high else "%d to %d" % (low, high)
        raise BadReply("It must have %s %s, but it has %d." % (wanted, label, len(value)))
    return value


def one_of(value, options, default):
    value = value.strip().lower().replace(" ", "_") if isinstance(value, str) else ""
    return value if value in options else default


def whole(value, label):
    if isinstance(value, str) and re.fullmatch(r"\s*\d{1,4}\s*", value):
        value = int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise BadReply("%s must be a whole number." % label)
    return value


def same(name):
    return " ".join(name.split()).casefold()


def read_person(row, taken):
    """One complete character: a unique name, a numeric age, a look and a voice."""
    name = words(row.get("name"), "A character's name", 100)
    if same(name) in taken:
        raise BadReply("Every character needs a different name that is not used yet.")
    taken.add(same(name))
    age = whole(row.get("age"), "Each character's age")
    if not 1 <= age <= 120:
        raise BadReply("Each character's age must be from 1 to 120.")
    return {"name": name, "age": str(age), "look": words(row.get("look"), "A character's look", 4000),
            "voice": words(row.get("voice"), "A character's voice", 1000), "minor": False}


def read_things(value, label, low, high):
    found, taken = [], set()
    for row in items(value, label, low, high):
        name = words(row.get("name"), "A name in the list of %s" % label, 100)
        if same(name) not in taken:
            taken.add(same(name))
            found.append({"id": new_id(), "name": name,
                          "look": words(row.get("look"), "A look in the list of %s" % label, 4000)})
    return found


def find(rows, name, label):
    wanted = same(name) if isinstance(name, str) else ""
    for row in rows:
        if same(row["name"]) == wanted:
            return row["id"]
    raise BadReply("%s must be one of the names in the list." % label)


def share(lengths, total, low, high):
    """Stretch or shrink lengths so they add up to about the total, each within its limits."""
    lengths = [min(max(value, 1), 3600) for value in lengths]
    factor = total / float(sum(lengths))
    if .85 <= factor <= 1.15:
        factor = 1
    return [int(min(max(round(value * factor), low), high)) for value in lengths]


def read_scenes(value, film, episode_id, total):
    rows = items(value, "scenes", 1, 40)
    lengths = share([whole(row.get("seconds"), "Each scene's length") for row in rows], total, 8, 600)
    return [{"id": new_id(), "episode": episode_id, "name": words(row.get("name"), "A scene's name", 200),
             "summary": words(row.get("summary"), "A scene's summary", 8000),
             "place": find(film["places"], row.get("place"), "Each scene's place"),
             "light": one_of(row.get("light"), LIGHTS, "day"),
             "mood": words(row.get("mood"), "A scene's mood", 1000, needed=False),
             "layout": "", "seconds": length, "clips": []} for row, length in zip(rows, lengths)]


def read_shot(row, film):
    line = words(row.get("line"), "A line", 4000, needed=False)
    return {"what": words(row.get("what"), "What happens in a clip", 4000),
            "line": {"who": find(film["characters"], row.get("speaker"), "Each speaker"), "text": line} if line else None,
            "framing": one_of(row.get("framing"), FRAMINGS, "medium"),
            "camera": one_of(row.get("camera"), CAMERAS, "still")}


def read_cuts(value, seconds, film):
    found, before = [], 0
    for row in items([] if value is None else value, "cuts", 0, MAX_CUTS):
        at = row.get("at")
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not before + .5 <= at <= seconds - .5:
            raise BadReply("Each cut needs \"at\", a number of seconds inside the clip, in rising order.")
        before = round(at, 1)
        found.append(dict(read_shot(row, film), at=before))
    return found


def read_clip(row, film):
    who = row.get("who")
    if not isinstance(who, list):
        raise BadReply("Each clip needs a list of who is visible.")
    who = [find(film["characters"], name, "Each person in a clip") for name in who]
    things = row.get("objects")
    things = {same(name) for name in things if isinstance(name, str)} if isinstance(things, list) else set()
    length = max(whole(row.get("seconds"), "Each clip's length"), 1)
    clip = dict(read_shot(row, film), who=list(dict.fromkeys(who)), seconds=length, cuts=read_cuts(row.get("cuts"), length, film),
                objects=[thing["id"] for thing in film["objects"] if same(thing["name"]) in things],
                continues=row.get("continues") is True, end=words(row.get("end"), "How a clip ends", 4000, needed=False))
    return with_length(clip, min(max(length, MIN_CLIP), MAX_CLIP))


def read_clips(value, film, total):
    clips = [dict({"id": new_id(), "prompt": clean_video_prompt(None)}, **read_clip(row, film)) for row in items(value, "clips", 1, 60)]
    clips = [with_length(clip, length) for clip, length in
             zip(clips, share([c["seconds"] for c in clips], total, MIN_CLIP, MAX_CLIP))]
    if sum(clip["seconds"] for clip in clips) < .6 * total:
        raise BadReply("The clips are too few to fill %d seconds. Use about %d clips." % (total, math.ceil(total / 9.0)))
    return clips


def read_changed_scene(row, film, scene):
    if not isinstance(row, dict):
        raise BadReply("The scene is missing.")
    known, clips = {clip["id"]: clip for clip in scene["clips"]}, []
    for clip in items(row.get("clips"), "clips", 1, 60):
        clip_id = clip.get("id")
        if not isinstance(clip_id, str) or clip_id not in known:
            clip_id = new_id()
        before = known.pop(clip_id, {"id": clip_id, "prompt": clean_video_prompt(None)})  # a repeated id becomes a new clip
        clips.append(dict(before, **read_clip(clip, film)))  # keeps the video prompt, which is then marked
    place = row.get("place")
    return dict(scene, name=words(row.get("name"), "The scene's name", 200),
                summary=words(row.get("summary"), "The scene's summary", 8000, needed=False) or scene["summary"],
                place=find(film["places"], place, "The scene's place") if place else scene["place"],
                light=one_of(row.get("light"), LIGHTS, scene["light"]),
                mood=words(row.get("mood"), "The scene's mood", 1000, needed=False),
                layout=words(row.get("layout"), "Who is where", 4000, needed=False) or scene["layout"], clips=clips)


def pick(rows, wanted, label):
    for row in rows:
        if row["id"] == wanted:
            return row
    raise AppError("That %s is no longer in the film." % label, 409, "gone")

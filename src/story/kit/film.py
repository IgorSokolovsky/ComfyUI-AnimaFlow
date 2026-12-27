"""The film: its fields, their limits, and the change from the stage 1 file format."""
import re
import secrets

from .errors import AppError
from .finish import clean_finish

SCHEMA_VERSION = 4  # 2 had no pictures, 3 no shots, objects or prompts in a clip
TYPES = ("short_drama", "music_video", "anime")
SHAPES = ("wide", "phone", "square")
LIGHTS = ("day", "night")
FRAMINGS = ("wide", "medium", "close")
CAMERAS = ("still", "push_in", "pull_back", "pan", "follow")
MIN_CLIP, MAX_CLIP = 4, 15    # seconds; one clip is one EasyMedia segment
MAX_CUTS = 8                  # hard cuts inside one clip
MAX_MINUTES = 120
MAX_CAST = 12                 # the most the writer may be asked for; more can be added by hand
MAX_IDEA = 200000
LIMITS = {"characters": 100, "places": 200, "objects": 200, "episodes": 40, "scenes": 600, "clips": 60}
# A row's pictures: "origin" is the one that came along from My characters, "main" the portrait or view.
PICTURE_KINDS = ("main", "sheet", "origin")
PROMPTS = ("main", "sheet", "fit", "face")
MAX_PICTURES = 200            # per person, place or object
MAX_PROMPT = 8000
MAX_VIDEO_PROMPT = 20000
PROMPT_FORMATS = ("six_section", "official")
_ID = re.compile(r"[a-z0-9]{4,24}")
_PICTURE_ID = re.compile(r"[0-9a-f]{16}")


def new_id():
    return secrets.token_hex(4)


def text(value, label, limit, default=""):
    if value is None:
        value = default
    if not isinstance(value, str):
        raise AppError("%s must be text." % label)
    if len(value) > limit:
        raise AppError("%s is too long (limit %d characters)." % (label, limit))
    # Lone surrogates cannot be saved as UTF-8.
    return value.encode("utf-8", "replace").decode("utf-8")


def choice(value, options, label, default):
    value = default if value is None else value
    if value not in options:
        raise AppError("%s is not valid." % label)
    return value


def number(value, low, high, label, default):
    value = default if value is None else value
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise AppError("%s must be a whole number from %d to %d." % (label, low, high))
    return value


def rows(raw, name):
    found = raw.get(name)
    found = [] if found is None else found
    if (not isinstance(found, list) or len(found) > LIMITS[name]
            or not all(isinstance(row, dict) for row in found)):
        raise AppError("The list of %s is not valid." % name)
    return found


def _identity(row, seen):
    value = row.get("id")
    if not isinstance(value, str) or not _ID.fullmatch(value) or value in seen:
        raise AppError("The film data is not valid: an id is missing or used twice.")
    seen.add(value)
    return value


def clean_age(value):
    """An age is kept as typed. A missing or unclear one is allowed and counts as under 18."""
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    return text(value, "A character age", 40)


def clean_person(row):
    """The fields that a film's character and a library character share."""
    return {"name": text(row.get("name"), "A character name", 100), "age": clean_age(row.get("age")),
            "look": text(row.get("look"), "A character's look", 4000),
            "voice": text(row.get("voice"), "A character's voice", 1000),
            # Set when it came from a library character under 18: no later age can lift it.
            "minor": row.get("minor") is True}


def clean_pictures(row):
    """Pictures, the chosen picture and sheet, and the prompts. Only ids are kept here; the files are
    beside the film. "basis" marks the description a prompt or picture was made from."""
    listed, found = row.get("pictures"), []
    listed = [] if listed is None else listed
    if not isinstance(listed, list) or len(listed) > MAX_PICTURES or not all(isinstance(p, dict) for p in listed):
        raise AppError("The list of pictures is not valid.")
    for picture in listed:
        picture_id = picture.get("id")
        if (not isinstance(picture_id, str) or not _PICTURE_ID.fullmatch(picture_id)
                or any(picture_id == other["id"] for other in found)):
            raise AppError("The list of pictures is not valid.")
        found.append({"id": picture_id, "kind": choice(picture.get("kind"), PICTURE_KINDS, "A picture's kind", "main"),
                      "prompt": text(picture.get("prompt"), "A picture prompt", MAX_PROMPT),
                      "basis": text(picture.get("basis"), "A picture's basis", 40)})
    kinds = {picture["id"]: picture["kind"] for picture in found}
    picture, sheet = row.get("picture"), row.get("sheet")
    prompts = row.get("prompts")
    prompts = {} if prompts is None else prompts
    if not isinstance(prompts, dict) or not all(isinstance(value, dict) for value in prompts.values()):
        raise AppError("The picture prompts are not valid.")
    return {"pictures": found,
            "picture": picture if isinstance(picture, str) and kinds.get(picture) in ("main", "origin") else "",
            "sheet": sheet if isinstance(sheet, str) and kinds.get(sheet) == "sheet" else "",
            "prompts": {name: {"text": text(prompts[name].get("text"), "A picture prompt", MAX_PROMPT),
                               "basis": text(prompts[name].get("basis"), "A prompt's basis", 40)}
                        for name in PROMPTS if name in prompts}}


def clean_line(line, people):
    if line is None:
        return None
    if not isinstance(line, dict):
        raise AppError("The dialogue of a clip is not valid.")
    return {"who": line.get("who") if line.get("who") in people else "", "text": text(line.get("text"), "Dialogue", 4000)}


def clean_shot(row, people):
    """What a clip and each hard cut inside it have in common."""
    return {"what": text(row.get("what"), "What happens", 4000), "line": clean_line(row.get("line"), people),
            "framing": choice(row.get("framing"), FRAMINGS, "The framing", "medium"),
            "camera": choice(row.get("camera"), CAMERAS, "The camera move", "still")}


def clean_cuts(row, seconds, people):
    """The clip's own fields are its first shot. Every cut starts another one, "at" seconds into the clip."""
    listed, found, before = row.get("cuts"), [], 0
    listed = [] if listed is None else listed
    if not isinstance(listed, list) or len(listed) > MAX_CUTS or not all(isinstance(cut, dict) for cut in listed):
        raise AppError("The shots of a clip are not valid.")
    for cut in listed:
        at = cut.get("at")
        if isinstance(at, bool) or not isinstance(at, (int, float)) or not before < round(at, 1) < seconds:
            raise AppError("The shots of a clip are not in order, or do not fit its length.")
        before = round(at, 1)
        found.append(dict(clean_shot(cut, people), at=before))
    return found


def with_length(clip, seconds):
    """A new length. The cuts keep their times, unless the last shot would become too short."""
    cuts, before = clip["cuts"], 0
    if cuts and cuts[-1]["at"] > seconds - 1:
        factor, cuts = seconds / float(clip["seconds"]), [dict(cut) for cut in cuts]
        for cut in cuts:
            before = cut["at"] = round(max(cut["at"] * factor, before + .1), 1)
    return dict(clip, seconds=seconds, cuts=cuts)


def clean_ids(value, known, label):
    value = [] if value is None else value
    if not isinstance(value, list) or not all(isinstance(name, str) for name in value):
        raise AppError("%s in a clip are not valid." % label)
    return [name for index, name in enumerate(value) if name in known and name not in value[:index]]


def clean_video_prompt(prompt):
    """refs are the ids behind picture 1, 2, 3 when it was written. basis marks what it was written from."""
    prompt = {} if prompt is None else prompt
    refs = prompt.get("refs", []) if isinstance(prompt, dict) else None
    if not isinstance(refs, list) or len(refs) > 400 or not all(isinstance(name, str) and len(name) <= 24 for name in refs):
        raise AppError("The video prompt of a clip is not valid.")
    return {"text": text(prompt.get("text"), "A video prompt", MAX_VIDEO_PROMPT),
            "format": choice(prompt.get("format"), PROMPT_FORMATS, "The prompt format", "six_section"),
            "basis": text(prompt.get("basis"), "A prompt's basis", 40), "refs": list(refs)}


def clean_clip(row, seen, people, things):
    """things: {id: name} of the objects. A film from before stage 3 lists no objects, so there the ones
    that are named in the text count."""
    seconds = number(row.get("seconds"), MIN_CLIP, MAX_CLIP, "A clip's length", 10)
    shot = clean_shot(row, people)
    objects = row.get("objects")
    if objects is None:
        objects = [key for key, name in things.items()
                   if name.strip() and re.search(r"(?<!\w)%s(?!\w)" % re.escape(name.strip()), shot["what"], re.I)]
    approved = row.get("approved") or ""
    if approved and (not isinstance(approved, str) or not _PICTURE_ID.fullmatch(approved)):
        raise AppError("The approved take of a clip is not valid.")
    return dict({"id": _identity(row, seen)}, approved=approved, **shot, who=clean_ids(row.get("who"), people, "The people"),
                objects=clean_ids(objects, things, "The objects"), seconds=seconds,
                cuts=clean_cuts(row, seconds, people), continues=row.get("continues") is True,
                end=text(row.get("end"), "How a clip ends", 4000), prompt=clean_video_prompt(row.get("prompt")))


def clean_film(raw):
    """Return the film's fields in their exact form, or raise AppError."""
    if not isinstance(raw, dict):
        raise AppError("The film data is missing.")
    seen = set()
    film = {"title": text(raw.get("title"), "The title", 200),
            "type": choice(raw.get("type"), TYPES, "The kind of video", "short_drama"),
            "idea": text(raw.get("idea"), "The idea", MAX_IDEA),
            "style": text(raw.get("style"), "The visual style", 2000),
            "shape": choice(raw.get("shape"), SHAPES, "The picture shape", "wide"),
            "minutes": number(raw.get("minutes"), 1, MAX_MINUTES, "The length", 4),
            "cast_size": number(raw.get("cast_size"), 0, MAX_CAST, "The number of characters", 4),
            "synopsis": text(raw.get("synopsis"), "The synopsis", 20000),
            "music": text(raw.get("music"), "The music", 2000),
            "finish": clean_finish(raw.get("finish"))}
    film["characters"] = []
    for row in rows(raw, "characters"):
        source = text(row.get("source"), "A character's source", 32)
        film["characters"].append(dict(clean_person(row), id=_identity(row, seen), source=source,
                                       **clean_pictures(row)))
    for name in ("places", "objects"):
        film[name] = [dict({"id": _identity(row, seen), "name": text(row.get("name"), "A name", 100),
                            "look": text(row.get("look"), "A description", 4000)}, **clean_pictures(row))
                      for row in rows(raw, name)]
    film["episodes"] = [{"id": _identity(row, seen), "title": text(row.get("title"), "An episode title", 200),
                         "summary": text(row.get("summary"), "An episode summary", 8000)}
                        for row in rows(raw, "episodes")]
    people = {row["id"] for row in film["characters"]}
    places = {row["id"] for row in film["places"]}
    things = {row["id"]: row["name"] for row in film["objects"]}
    episodes = {row["id"] for row in film["episodes"]}
    film["scenes"] = []
    for row in rows(raw, "scenes"):
        if row.get("episode") not in episodes:
            raise AppError("The film data is not valid: a scene has no episode.")
        film["scenes"].append({
            "id": _identity(row, seen), "episode": row["episode"],
            "name": text(row.get("name"), "A scene name", 200),
            "summary": text(row.get("summary"), "A scene summary", 8000),
            "place": row.get("place") if row.get("place") in places else "",
            "light": choice(row.get("light"), LIGHTS, "The light", "day"),
            "mood": text(row.get("mood"), "Weather and mood", 1000),
            "layout": text(row.get("layout"), "Who is where", 4000),
            "seconds": number(row.get("seconds"), MIN_CLIP, 3600, "A scene's length", 40),
            "clips": [clean_clip(clip, seen, people, things) for clip in rows(row, "clips")]})
        if film["scenes"][-1]["clips"]:
            film["scenes"][-1]["clips"][0]["continues"] = False  # nothing to carry on from
    return film


def from_stage_1(data):
    """Stage 1 kept one Story text and names with ages. The text becomes the idea."""
    changed = {name: value for name, value in data.items() if name not in ("story", "characters")}
    people = data.get("characters")
    people = [dict(row, id=new_id()) if isinstance(row, dict) else row
              for row in people] if isinstance(people, list) else people
    return dict(changed, idea=data.get("story", ""), characters=people)

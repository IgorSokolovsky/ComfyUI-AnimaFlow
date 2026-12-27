"""One-click pictures: Rule 1 first, then the user's own workflow is filled and handed to the page."""
import re

from ..fill import IMAGE_JOBS, FillError, fill_job, fill_video
from ..prompts import PICTURE_PROMPT
from .errors import AppError
from .film import clean_film, clean_person
from .library import is_minor
from .safety import terms
from .safety.ages import ADULT, MAX_HUMAN, ages_in_text
from .safety.normalize import variants
from .workflows import SOURCES, clean_path

_JOB_FOR = {"main": "picture", "fit": "edit", "face": "edit", "sheet": "sheet"}
_KINDS = ("characters", "places", "objects")
_SHAPES = {"wide": (16, 9), "phone": (9, 16), "square": (1, 1)}
_TRIAL_SIZE = {"picture": (1, 1), "edit": (3, 4), "sheet": (16, 9)}
_MAX_SEED = 2 ** 53
_MINOR_PICTURE = ("This picture shows someone who is or may be under 18, so it cannot be the start for an "
                  "adult character. Make a new portrait first.")


# "young" or "little" directly before an adult noun, with at most two words between.
_OF_AN_ADULT = re.compile(
    r"(?<![a-z\-])(?:young|younger|little)"
    r"(?=((?: [a-z][a-z'\-]*){0,2}?) (?:woman|women|man|men|lady|ladies|gentleman|gentlemen|adults?|person|people)"
    r"(?![a-z\-]))")
# These between the two words mean the first one does not describe the adult.
_NOT_DESCRIBING = frozenset("a an the and or of to as at by in on for with like than near beside her his "
                            "their this that is are not one".split())


# A number from 5 to 17 standing alone may be a second age ("a young woman, seventeen"). Not part of a
# longer number, a decimal, a ratio or a size such as 1.5, 16:9, 8x10 or 85mm.
_BARE_CHILD_AGE = re.compile(
    r"(?<![a-z0-9])(?<![0-9][.,:/'x\u00d7])"
    r"(?:[5-9]|1[0-7]|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen)"
    r"(?![a-z0-9])(?![.,:/'x\u00d7][0-9])")
_TENS_AND_UNIT = re.compile(r"(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[ \-][a-z]+")


def _adult_wording(match):
    between = match.group(1).strip()
    plain = not (_NOT_DESCRIBING.intersection(between.split())
                 or terms.MINOR.search(between) or terms.AGE_FRAMING.search(between))
    return "" if plain else match.group()


def shows_child(prompt):
    """Whether the prompt a picture was made from states an age under 18 or has child wording.

    "A 25-year-old young woman" is an adult; the same words with no adult age are not taken as one.
    This is only about reference pictures: the gate for sexual content does not use it.
    """
    ages = ages_in_text(prompt)
    if any(age < ADULT for age in ages):
        return True
    forms = variants(prompt)  # the forms the fixed rules match against
    if (ages and all(age <= MAX_HUMAN for age in ages)
            and not any(_BARE_CHILD_AGE.search(_TENS_AND_UNIT.sub(" ", form)) for form in forms)):
        forms = [_OF_AN_ADULT.sub(_adult_wording, form) for form in forms]
    return any(terms.MINOR.search(form) for form in forms)


def filling(function, *args):
    """Run a filler; what it cannot use is the user's workflow."""
    try:
        return function(*args)
    except FillError as error:
        raise AppError(str(error), 400, "bad_workflow")


def save_workflow(context, job, body):
    """A workflow is kept only when a trial run with a neutral text can be made from it."""
    source, name, prompt = body.get("source"), body.get("name"), body.get("prompt")
    if source not in SOURCES:
        raise AppError("Unknown kind of workflow.")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise AppError("Give the workflow a name of up to 200 characters.")
    name = name.strip().encode("utf-8", "replace").decode("utf-8")
    path = clean_path(body.get("path")) if source == "saved" else ""
    context.refuse_key({"name": name, "path": path, "prompt": prompt if source == "stored" else None})
    if job == "video":
        notes = filling(fill_video, prompt, 1, "story-trial", [124], PICTURE_PROMPT, [], "wide")[1]
    else:
        notes = filling(fill_job, prompt, job, PICTURE_PROMPT, 1, _TRIAL_SIZE[job], "trial.png", "StoryStudio/trial")[1]
    context.workflows.save(job, source, name, path, prompt)
    return dict(context.workflows.listing(), notes=notes)


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "picture"


def _film_item(raw_film, kind, item_id):
    film = clean_film(raw_film)
    for row in film[kind]:
        if row["id"] == item_id:
            return film, row
    raise AppError("That is no longer in the film.", 404, "gone")


def _library_item(context, raw_person, item_id):
    """(who the gate judges, the saved character or None). Saved as under 18 stays under 18."""
    if not isinstance(raw_person, dict):
        raise AppError("The character data is missing.")
    person = clean_person(raw_person)
    try:
        saved = context.library.load(item_id)
    except AppError as error:
        if error.code != "not_found":
            raise
        saved = None
    if saved and is_minor(saved):
        person["minor"] = True
    return person, saved


def _picture_path(context, image, owner, owner_id, row):
    """The file of the picture to start from. It must be one of this item's own pictures."""
    if not isinstance(image, dict):
        raise AppError("Choose a picture to start from.", 400, "no_picture")
    listed = [picture["id"] for picture in (row or {}).get("pictures", [])]
    if (image.get("owner") != owner or (owner_id is not None and image.get("id") != owner_id)
            or image.get("picture") not in listed):
        raise AppError("That picture does not belong to this item.", 400, "wrong_picture")
    if owner == "projects":
        folder = context.projects.pictures_folder(image.get("id"))
    else:
        folder = context.library.pictures_folder(image.get("id"))
    return context.pictures.path(folder, image["picture"])


def shows_minor(context, path, row, film):
    """Whether there is evidence that this picture of the row shows someone who is or may be under 18."""
    picture_id = path.stem
    others = [other for other in (film["characters"] if film else []) if other is not row]
    return (any(shows_child(entry["prompt"]) for entry in row["pictures"] if entry["id"] == picture_id)
            or any(is_minor(other) and any(entry["id"] == picture_id for entry in other["pictures"])
                   for other in others)
            or context.pictures.is_marked(path))


def check_reference(context, path, row, film, message=_MINOR_PICTURE):
    """Rule 1: an edit or sheet of an adult never starts from a picture of someone under 18."""
    if shows_minor(context, path, row, film):
        raise AppError(message, 400, "minor_picture")


def make(context, body):
    film_data, kind, item_id = body.get("film"), body.get("kind"), body.get("id")
    want, text, seed = body.get("want"), body.get("text"), body.get("seed")
    if not isinstance(want, str) or want not in _JOB_FOR or kind not in _KINDS:
        raise AppError("Unknown picture.")
    if (kind != "characters" and want != "main") or (film_data is None and want in ("fit", "face")):
        raise AppError("That kind of picture cannot be made here.")
    if film_data is None and kind != "characters":
        raise AppError("The film data is missing.")
    if type(seed) is not int or not 0 <= seed < _MAX_SEED:
        raise AppError("The seed is not valid.")
    job = _JOB_FOR[want]
    entry = context.workflows.entry(job)
    prompt = body.get("prompt") if entry["source"] == "saved" else entry["prompt"]
    if prompt is None:
        raise AppError("The workflow was not sent. Choose it again.")
    context.refuse_key({"text": text, "film": film_data, "person": body.get("person")})

    if film_data is None:
        film = None
        person, row = _library_item(context, body.get("person"), item_id)
        title, name, owner, owner_id = person["name"], person["name"], "characters", item_id
        size = _SHAPES["wide"] if want == "sheet" else (3, 4)
    else:
        film, row = _film_item(film_data, kind, item_id)
        person = row if kind == "characters" else None  # never a person sent beside a film
        title, name, owner, owner_id = film["title"], row["name"], "projects", None
        if want == "sheet":
            size = _SHAPES["wide"]
        elif kind == "characters":
            size = (3, 4)
        else:
            size = _SHAPES[film["shape"]] if kind == "places" else (1, 1)

    # Rule 1, the same gate as for a copied picture prompt. Nothing is copied or filled before it.
    checked = context.assistant.copy(film_data, text, person)
    if "blocked" in checked:
        return checked

    path = image_name = None
    if job in IMAGE_JOBS:
        path = _picture_path(context, body.get("image"), owner, owner_id, row)
        if not is_minor(person):
            check_reference(context, path, row, film)
        image_name = context.pictures.input_name(path, name)
    prefix = "StoryStudio/%s/%s-%s" % (_slug(title), _slug(name), want)
    filled, notes = filling(fill_job, prompt, job, checked["text"], seed, size, image_name, prefix)
    if path:  # copied last, so a refused or failed run leaves nothing in ComfyUI's input folder
        context.pictures.send(path, context.settings.values()["input_dir"], name)
    return {"prompt": filled, "notes": notes, "job": job}

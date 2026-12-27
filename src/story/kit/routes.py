"""The JSON API. Each handler takes (context, match, body) and returns a JSON value."""
import re
import time

from . import clips, gallery, make
from .errors import AppError
from .film import clean_film, clean_person
from .film_out import audio_files
from .finish import NO_MUSIC, for_video
from .library import is_minor
from .pictures import TYPES, File, read_picture
from .video.checks import review

MODELS_CACHE_SECONDS = 600


def _need(body, name):
    if name not in body:
        raise AppError("Missing value: %s." % name)
    return body[name]


def get_settings(context, match, body):
    return context.settings.public()


def put_settings(context, match, body):
    return context.settings.update(body)


def set_key(context, match, body):
    context.settings.set_key(_need(body, "key"))
    return context.settings.public()


def forget_key(context, match, body):
    context.settings.forget_typed_key()
    return context.settings.public()


def models(context, match, body):
    cached = context.models_cache
    if cached is None or time.time() - cached[0] > MODELS_CACHE_SECONDS:
        cached = context.models_cache = (time.time(), context.openrouter.models())
    return {"models": cached[1]}


def list_projects(context, match, body):
    return {"projects": context.projects.list()}


def create_project(context, match, body):
    context.refuse_key(body)
    return context.projects.create(body.get("title", ""))


def _reviewed(film):
    """The page shows what to look at in each clip after every save. bases holds the clip's basis with and
    without its own music text, so that only changing the music does not count as a changed clip."""
    seen = for_video(film)
    checks = review(seen)
    other = review(film if seen is not film else dict(film, music=NO_MUSIC))
    for scene in film["scenes"]:
        for clip in scene["clips"]:
            found = checks[clip["id"]]
            found["bases"] = [found["basis"], other[clip["id"]]["basis"]]
            # A clip that is not made yet keeps the note: its prompt should be written again first.
            if clip["approved"] and clip["prompt"]["basis"] == found["bases"][1]:
                found["notes"] = [note for note in found["notes"] if note["about"] != "changed"]
    return dict(film, checks=checks)


def get_project(context, match, body):
    return _reviewed(context.projects.load(match["id"]))


def save_project(context, match, body):
    context.refuse_key(body)
    return _reviewed(context.projects.save(match["id"], body.get("token"), _need(body, "revision"),
                                           _need(body, "fields")))


def delete_project(context, match, body):
    context.projects.delete(match["id"], body.get("token"))
    return {"deleted": True}


def lock(context, match, body):
    return context.projects.acquire_lock(match["id"], body.get("token"),
                                         body.get("takeover") is True)


def heartbeat(context, match, body):
    context.projects.heartbeat(match["id"], body.get("token"))
    return {"held": True}


def release(context, match, body):
    context.projects.release_lock(match["id"], body.get("token"))
    return {"held": False}


def list_characters(context, match, body):
    return {"characters": context.library.list()}


def create_character(context, match, body):
    context.refuse_key(body)
    return context.library.create(_need(body, "character"))


def save_character(context, match, body):
    context.refuse_key(body)
    return context.library.save(match["id"], _need(body, "revision"), _need(body, "character"))


def delete_character(context, match, body):
    context.library.delete(match["id"])
    return {"deleted": True}


def _video_prompt(context, film_data, args):
    """The writer's video step. With an own track it is told there is no music, and that sentence is not
    handed back as the film's music."""
    seen = for_video(dict(film_data, finish=clean_film(film_data)["finish"]))
    work = context.writer.prepare("video", seen, args)
    if seen.get("music") == film_data.get("music"):
        return work
    return lambda: {name: value for name, value in work().items() if name != "music"}


def start_writer(context, match, body):
    context.refuse_key(body)
    film, args = _need(body, "film"), body.get("args", {})
    if match["step"] == "video" and isinstance(film, dict):
        work = _video_prompt(context, film, args)
    else:
        work = context.writer.prepare(match["step"], film, args)
    return {"job": context.jobs.start(work)}


def get_job(context, match, body):
    return context.jobs.get(match["id"])


def copy_check(context, match, body):
    if body.get("id") and body.get("clip"):
        return clips.copy_prompt(context, body["id"], _need(body, "film"), _need(body, "text"), body["clip"])
    return context.assistant.copy(_need(body, "film"), _need(body, "text"), body.get("person"),
                                  body.get("clip"))


# ---- pictures: beside a film, or beside someone in My characters ----

def _pictures(context, owner, owner_id, token=None, change=False):
    if owner == "projects":
        return context.projects.pictures_folder(owner_id, token, change)
    return context.library.pictures_folder(owner_id)


def _show(context, path, match):
    if match["small"]:
        return context.small.file(path)
    data, suffix = read_picture(path)
    return File(data, TYPES[suffix])


def get_picture(context, match, body):
    folder = _pictures(context, match["owner"], match["id"])
    return _show(context, context.pictures.path(folder, match["picture"]), match)


def upload_picture(context, match, body):
    folder = _pictures(context, match["owner"], match["id"], body["token"], change=True)
    return context.pictures.add(folder, body["data"])


def _check_face(person, wearer):
    """Rule 1: the face of someone under 18 is never given to an adult character."""
    if is_minor(person) and not is_minor(clean_person(wearer if isinstance(wearer, dict) else {})):
        raise AppError("%s is or may be under 18, so their face cannot be used for an adult character."
                       % person["name"], 400, "minor_face")


def import_picture(context, match, body):
    """Copy a picture in: from ComfyUI's output folder, or from another film or character."""
    folder = _pictures(context, match["owner"], match["id"], body.get("token"), change=True)
    minor = False
    if "gallery" in body:
        source = gallery.locate(context.settings.values()["output_dir"], body["gallery"])
    else:
        owner = _need(body, "owner")
        if owner not in ("projects", "characters"):
            raise AppError("Unknown picture.")
        source = context.pictures.path(_pictures(context, owner, _need(body, "id")), _need(body, "picture"))
        if owner == "characters":
            person = context.library.load(body["id"])
            if "face_for" in body:
                _check_face(person, body["face_for"])
            rows, minor = [person], is_minor(person)
        else:
            rows = context.projects.load(body["id"])["characters"]
        minor = minor or context.pictures.is_marked(source) or any(
            entry["id"] == body["picture"] and (is_minor(row) or make.shows_child(entry["prompt"]))
            for row in rows for entry in row["pictures"])
    added = context.pictures.add(folder, read_picture(source)[0])
    if minor:  # the copy carries it on, so it can never start an adult's picture
        context.pictures.mark_minor(folder, added["id"])
    return added


def send_picture(context, match, body):
    folder = _pictures(context, match["owner"], match["id"])
    return context.pictures.send(context.pictures.path(folder, match["picture"]),
                                 context.settings.values()["input_dir"], body.get("name"))


def list_gallery(context, match, body):
    return gallery.recent(context.settings.values()["output_dir"], int(match["page"]))


def gallery_file(context, match, body):
    return _show(context, gallery.locate(context.settings.values()["output_dir"], match["picture"]), match)


# ---- one-click pictures, with the user's own workflows ----

def list_workflows(context, match, body):
    return context.workflows.listing()


def save_workflow(context, match, body):
    return make.save_workflow(context, match["job"], body)


def delete_workflow(context, match, body):
    context.workflows.delete(match["job"])
    return context.workflows.listing()


def workflow_prompt(context, match, body):
    return {"prompt": context.workflows.stored_prompt(match["job"])}


def make_picture(context, match, body):
    return make.make(context, body)


# ---- clips and their takes ----

def list_takes(context, match, body):
    return clips.listing(context, match["id"])


def make_clip(context, match, body):
    return clips.make_clip(context, match["id"], body)


def collect_take(context, match, body):
    return clips.collect(context, match["id"], _need(body, "run"))


# ---- the finished film ----

def list_audio(context, match, body):
    return {"files": audio_files(context.settings.values()["input_dir"])}


def join_film(context, match, body):
    return clips.joining(context, match["id"], body)


def join_status(context, match, body):
    return context.films.status(match["id"], match["run"])


def stop_join(context, match, body):
    return context.films.stop(match["id"], match["run"])


def list_films(context, match, body):
    return clips.finished(context, match["id"])


TAKES_A_FILE = (upload_picture,)
TAKES_A_WORKFLOW = (save_workflow, make_picture, make_clip)


_P = r"/api/projects/(?P<id>[0-9a-f]{16})"
_C = r"/api/characters/(?P<id>[0-9a-f]{16})"
_F = r"/api/(?P<owner>projects|characters)/(?P<id>[0-9a-f]{16})/pictures"
_W = r"/api/workflows/(?P<job>picture|edit|sheet|video)"
ROUTES = [(method, re.compile(pattern), handler) for method, pattern, handler in (
    ("GET", r"/api/settings", get_settings),
    ("PUT", r"/api/settings", put_settings),
    ("PUT", r"/api/key", set_key),
    ("DELETE", r"/api/key", forget_key),
    ("GET", r"/api/models", models),
    ("GET", r"/api/projects", list_projects),
    ("POST", r"/api/projects", create_project),
    ("GET", _P, get_project),
    ("PUT", _P, save_project),
    ("DELETE", _P, delete_project),
    ("POST", _P + r"/lock", lock),
    ("POST", _P + r"/heartbeat", heartbeat),
    ("POST", _P + r"/release", release),
    ("GET", r"/api/characters", list_characters),
    ("POST", r"/api/characters", create_character),
    ("PUT", _C, save_character),
    ("DELETE", _C, delete_character),
    ("POST", r"/api/writer/(?P<step>[a-z]+)", start_writer),
    ("GET", r"/api/jobs/(?P<id>[0-9a-f]{16})", get_job),
    ("POST", r"/api/assistant/copy", copy_check),
    ("POST", _F, import_picture),
    ("POST", _F + r"/upload", upload_picture),
    ("GET", _F + r"/(?P<picture>[0-9a-f]{16})(?P<small>/small)?", get_picture),
    ("POST", _F + r"/(?P<picture>[0-9a-f]{16})/send", send_picture),
    ("GET", r"/api/workflows", list_workflows),
    ("PUT", _W, save_workflow),
    ("DELETE", _W, delete_workflow),
    ("GET", _W + r"/prompt", workflow_prompt),
    ("POST", r"/api/make", make_picture),
    ("GET", _P + r"/takes", list_takes),
    ("POST", _P + r"/clips/make", make_clip),
    ("POST", _P + r"/takes/collect", collect_take),
    ("GET", r"/api/audio", list_audio),
    ("POST", _P + r"/film", join_film),
    ("GET", _P + r"/film/(?P<run>[0-9a-f]{16})", join_status),
    ("DELETE", _P + r"/film/(?P<run>[0-9a-f]{16})", stop_join),
    ("GET", _P + r"/films", list_films),
    ("GET", r"/api/gallery/page/(?P<page>[0-9]{1,4})", list_gallery),
    ("GET", r"/api/gallery/(?P<picture>[0-9a-f]{2,8000})(?P<small>/small)?", gallery_file),
)]


def find(method, path):
    for route_method, pattern, handler in ROUTES:
        match = pattern.fullmatch(path)
        if match and route_method == method:
            return handler, match.groupdict()
    raise AppError("Not found.", 404, "not_found")

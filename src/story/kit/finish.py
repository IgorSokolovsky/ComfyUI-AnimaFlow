"""The film's finishing choices, and what an own music track changes in video prompts."""
import re

from .errors import AppError

NO_MUSIC = "No music. Only speech, room tone and sound effects."
AUDIO_SUFFIXES = (".mp3", ".wav", ".flac", ".m4a", ".ogg", ".opus", ".aac")
FADES = ("cut", "fade")
SUBTITLES = ("off", "in", "file", "both")


def track_name(value):
    """A file name in ComfyUI's input folder, or "". Never a path."""
    if value in (None, ""):
        return ""
    if (not isinstance(value, str) or len(value) > 200 or "/" in value or "\\" in value or "\x00" in value
            or value.startswith(".") or not value.lower().endswith(AUDIO_SUFFIXES)):
        raise AppError("The music track's file name is not valid.")
    return value.encode("utf-8", "replace").decode("utf-8")


def _volume(value, default):
    value = default if value is None else value
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise AppError("A volume must be a whole number from 0 to 100.")
    return value


def clean_finish(raw):
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise AppError("The finishing choices are not valid.")
    fade, subtitles = raw.get("fade") or "cut", raw.get("subtitles") or "off"
    if fade not in FADES or subtitles not in SUBTITLES:
        raise AppError("The finishing choices are not valid.")
    return {"track": track_name(raw.get("track")), "volume": _volume(raw.get("volume"), 50),
            "clip_volume": _volume(raw.get("clip_volume"), 100), "quieter": raw.get("quieter") is not False,
            "fade": fade, "subtitles": subtitles, "upscale": raw.get("upscale") is True}


def for_video(film):
    """The film as video prompts see it: with an own track, new clips are asked for without music.
    Everything that reads film["music"] for a video prompt goes through here."""
    finish = film.get("finish")
    if isinstance(finish, dict) and finish.get("track"):
        return dict(film, music=NO_MUSIC)
    return film

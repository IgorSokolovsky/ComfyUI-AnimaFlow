"""The finished film: the approved takes joined with ffmpeg, with music and subtitles. CPU only."""
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading

from . import subtitles
from .assistant import facts, scene_passages
from .errors import AppError
from .film import clean_film
from .finish import AUDIO_SUFFIXES
from .safety.fixed import Passage
from .storage import CorruptFile, read_json, write_json

SCHEMA_VERSION = 1
FPS = 24
RATE = 48000
PER_FRAME = RATE // FPS
FADE, CLICK, MUSIC_FADE = .4, .01, 2.0
MAX_AUDIO_FILES = 500


class Stopped(Exception):
    pass


def audio_files(input_dir):
    """The audio files directly in ComfyUI's input folder, newest first."""
    if not input_dir or not os.path.isdir(input_dir):
        raise AppError("ComfyUI's input folder was not found. Check it in Settings, under ComfyUI folders.",
                       409, "no_folder")
    found = []
    for entry in os.scandir(input_dir):
        try:
            if (entry.name.lower().endswith(AUDIO_SUFFIXES) and not entry.name.startswith(".")
                    and entry.is_file(follow_symlinks=False)):
                found.append((entry.stat().st_mtime, entry.name.encode("utf-8", "replace").decode("utf-8")))
        except OSError:
            continue
    return [name for _, name in sorted(found, reverse=True)[:MAX_AUDIO_FILES]]


def _tools():
    tools = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not all(tools):
        raise AppError("Joining needs ffmpeg and ffprobe, and they were not found on this machine.",
                       409, "no_ffmpeg")
    return tools


def probe(ffprobe, path):
    """{width, height, seconds, frames at 24 fps, sound} of a video file, or None when it cannot be read."""
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-protocol_whitelist", "file", "-count_packets", "-show_streams",
             "-of", "json", "file:" + str(path)],
            capture_output=True, timeout=120, check=True, stdin=subprocess.DEVNULL).stdout
        streams = json.loads(out.decode("utf-8", "replace"))["streams"]
        video = next(s for s in streams if s.get("codec_type") == "video")
        top, bottom = video["avg_frame_rate"].split("/")
        seconds = int(video["nb_read_packets"]) / (int(top) / int(bottom))
        width, height = int(video["width"]), int(video["height"])
        turned = [d.get("rotation") for d in video.get("side_data_list", []) if d.get("rotation") is not None]
        if turned and abs(int(turned[0])) % 180 == 90:
            width, height = height, width
        return {"width": width, "height": height, "seconds": seconds, "frames": max(1, int(round(seconds * FPS))),
                "sound": any(s.get("codec_type") == "audio" for s in streams)}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, StopIteration, ZeroDivisionError):
        return None


class Run:
    def __init__(self, film_id):
        self.id, self.film_id = secrets.token_hex(8), film_id
        self.cancel, self.thread = threading.Event(), None
        self.state = {"state": "working", "done": 0.0, "text": "Getting ready"}

    def step(self, done, text):
        if self.cancel.is_set():
            raise Stopped()
        self.state = {"state": "working", "done": round(done, 3), "text": text}

    def ffmpeg(self, args, cwd):
        """Run ffmpeg to its end. Stop kills it."""
        if self.cancel.is_set():
            raise Stopped()
        process = subprocess.Popen(args, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE)
        try:
            while True:
                try:
                    errors = process.communicate(timeout=.1)[1]
                    break
                except subprocess.TimeoutExpired:
                    if self.cancel.is_set():
                        raise Stopped()
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        if process.returncode:
            sys.stderr.write("[AnimaFlow Story] ffmpeg failed: %s\n" % errors.decode("utf-8", "replace")[-2000:])
            raise AppError("ffmpeg could not join the film. See ComfyUI's console.", 500, "join_failed")


def _picks(film, episode, takes, folder):
    """([(scene, clip index, take)], how many clips are left out) in film order."""
    by_id = {take["id"]: take for take in takes}
    picked, left = [], 0
    for part in film["episodes"]:
        if episode and part["id"] != episode:
            continue
        for scene in (s for s in film["scenes"] if s["episode"] == part["id"]):
            for index, clip in enumerate(scene["clips"]):
                take = by_id.get(clip["approved"])
                if take and take["clip"] == clip["id"] and (folder / take["file"]).is_file():
                    picked.append((scene, index, take))
                else:
                    left += 1
    return picked, left


def _gate(context, film, picked):
    """Rule 1 over the title and every word of the clips that would be joined."""
    subject = [Passage("Title", film["title"])]
    for scene in film["scenes"]:
        clips = [s["clips"][i] for s, i, _ in picked if s is scene]
        if clips:
            subject += scene_passages(dict(scene, clips=clips), "Scene " + scene["name"])
    return context.assistant.gate(film["characters"], [p for p in subject if p.text.strip()], facts(film))


def _clip_args(ffmpeg, source, info, size, fades, cues, target):
    """Bring one take to the common form: size, 24 fps, stereo sound exactly as long as the picture."""
    width, height, count = size[0], size[1], info["frames"]
    seconds = count / FPS
    fade_in, fade_out = fades
    video = ("[0:v:0]scale=%d:%d:force_original_aspect_ratio=decrease,pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1,"
             "fps=%d,tpad=stop_mode=clone:stop_duration=2,trim=end_frame=%d,setpts=PTS-STARTPTS"
             % (width, height, width, height, FPS, count))
    if fade_in:
        video += ",fade=t=in:st=0:d=%g" % FADE
    if fade_out:
        video += ",fade=t=out:st=%.4f:d=%g" % (max(0, seconds - FADE), FADE)
    sound = "[0:a:0]" if info["sound"] else "anullsrc=r=%d:cl=stereo," % RATE
    sound += ("aresample=%d,aformat=sample_fmts=fltp:channel_layouts=stereo,apad,atrim=end_sample=%d,"
              "asetpts=PTS-STARTPTS" % (RATE, count * PER_FRAME))
    for on, way, length in ((True, "in", CLICK), (True, "out", CLICK), (fade_in, "in", FADE), (fade_out, "out", FADE)):
        if on:
            sound += ",afade=t=%s:st=%.4f:d=%g" % (way, 0 if way == "in" else max(0, seconds - length), length)
    inputs, last = ["-protocol_whitelist", "file", "-i", "file:" + str(source)], "v0"
    graph = [video + "[v0]"]
    for number, (picture, start, end) in enumerate(cues, 1):
        inputs += ["-i", picture]
        graph.append("[%s][%d:v]overlay=x=(W-w)/2:y=H-h-%d:enable='between(t,%.3f,%.3f)'[v%d]"
                     % (last, number, max(2, height // 18), start, end - 1 / (2 * FPS), number))
        last = "v%d" % number
    graph.append("[%s]format=yuv420p[v]" % last)
    graph.append(sound + "[a]")
    return ([ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error"] + inputs
            + ["-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]", "-map_metadata", "-1",
               "-map_chapters", "-1", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-bf", "0",
               "-r", str(FPS), "-video_track_timescale", "12288", "-c:a", "pcm_s16le", "-f", "mov", target])


def _mix_args(ffmpeg, finish, music, seconds, target):
    """Join the prepared clips without encoding the picture again, then mix the sound."""
    inputs = ["-f", "concat", "-safe", "0", "-protocol_whitelist", "file", "-i", "list.txt"]
    clips = "volume=%g" % (finish["clip_volume"] / 100)
    limit = "alimiter=limit=0.89:level=disabled"
    if not music:
        graph = "[0:a:0]%s,%s[a]" % (clips, limit)
    else:
        inputs += ["-stream_loop", "-1", "-protocol_whitelist", "file", "-i", "file:" + music]
        track = ("[1:a:0]aresample=%d,aformat=sample_fmts=fltp:channel_layouts=stereo,atrim=duration=%.4f,"
                 "volume=%g,afade=t=out:st=%.4f:d=%g"
                 % (RATE, seconds, finish["volume"] / 100, max(0, seconds - MUSIC_FADE), min(MUSIC_FADE, seconds)))
        if finish["quieter"]:
            graph = ("[0:a:0]asplit[heard][key];[heard]%s[clips];%s[music];"
                     "[music][key]sidechaincompress=threshold=0.02:ratio=8:attack=20:release=400[low];"
                     "[clips][low]amix=inputs=2:duration=first:normalize=0,%s[a]" % (clips, track, limit))
        else:
            graph = ("[0:a:0]%s[clips];%s[music];[clips][music]amix=inputs=2:duration=first:normalize=0,%s[a]"
                     % (clips, track, limit))
    return ([ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error"] + inputs
            + ["-filter_complex", graph, "-map", "0:v:0", "-map", "[a]", "-map_metadata", "-1",
               "-map_chapters", "-1", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", "%.4f" % seconds,
               "-movflags", "+faststart", target])


def _slug(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-") or "film"


class Films:
    """Joins, one at a time, and the list of finished files."""

    def __init__(self):
        self._lock = threading.RLock()
        self._runs = {}
        self._busy = None

    # ---- the record of finished files ----

    def _read(self, folder):
        data = read_json(folder / "films.json")
        if data is None:
            return {"schema_version": SCHEMA_VERSION, "next": {}, "files": {}}
        if not (data.get("schema_version") == SCHEMA_VERSION and isinstance(data.get("next"), dict)
                and isinstance(data.get("files"), dict) and all(isinstance(v, dict) for v in data["files"].values())):
            raise CorruptFile("The file %s is damaged. Story Studio has left it untouched." % (folder / "films.json"))
        return data

    def listing(self, folder, subfolder):
        """Finished films, newest first, also the ones ComfyUI upscaled beside them."""
        ffprobe = shutil.which("ffprobe")
        with self._lock:
            state = self._read(folder)
            found, changed = [], False
            for path in folder.glob("*.mp4") if folder.is_dir() else ():
                made = re.fullmatch(r"([a-z0-9-]+_[0-9]+)(_2x(?:_[0-9]+_?)?)?\.mp4", path.name)
                if not made:
                    continue
                stat = path.stat()
                entry = state["files"].get(path.name)
                if not entry or entry.get("size") != stat.st_size:
                    info = probe(ffprobe, path) if ffprobe else None
                    if not info:
                        continue  # still being written, or not a video
                    entry = {"seconds": round(info["seconds"], 2), "size": stat.st_size, "width": info["width"],
                             "height": info["height"], "at": stat.st_mtime}
                    state["files"][path.name] = entry
                    changed = True
                srt = made[1] + ".srt"
                found.append(dict(entry, name=path.name, subfolder=subfolder, upscaled=bool(made[2]),
                                  srt=srt if (folder / srt).is_file() else ""))
            if changed:
                write_json(folder / "films.json", state)
        return sorted(found, key=lambda row: (row["at"], row["name"]), reverse=True)

    def _publish(self, run, folder, slug, video, srt_text):
        """Copy into the output folder under a number that is never used again."""
        with self._lock:
            state = self._read(folder)
            number = state["next"].get(slug, 1)
            while (folder / ("%s_%d.mp4" % (slug, number))).exists():
                number += 1
            state["next"][slug] = number + 1
            write_json(folder / "films.json", state)
        name = "%s_%d" % (slug, number)
        written, partial = [], folder / (".%s.part" % name)
        try:
            if srt_text is not None:
                partial.write_bytes(srt_text.encode("utf-8"))
                os.replace(partial, folder / (name + ".srt"))
                written.append(folder / (name + ".srt"))
            shutil.copyfile(video, partial)
            if run.cancel.is_set():
                raise Stopped()
            os.replace(partial, folder / (name + ".mp4"))
        except BaseException:
            for path in written:
                path.unlink()
            raise
        finally:
            if partial.exists():
                partial.unlink()
        return name + ".mp4"

    # ---- joining ----

    def start(self, context, film_id, body, output, takes_folder, takes):
        context.refuse_key({"film": body.get("film")})  # it can be drawn into the video
        film = clean_film(body.get("film"))
        episode = body.get("episode") or ""
        parts = [row["id"] for row in film["episodes"]]
        if episode and episode not in parts:
            raise AppError("That episode is no longer in the film.", 409, "gone")
        run = Run(film_id)
        with self._lock:
            if self._busy:
                raise AppError("A film is being joined already. Wait for it, or stop it.", 429, "busy")
            self._busy = run.id
        try:
            picked, left = _picks(film, episode, takes, takes_folder)
            if not picked:
                raise AppError("No clip has an approved take yet.", 400, "no_clips")
            tools = _tools()
            finish = film["finish"]
            music = ""
            if finish["track"]:
                music = os.path.join(context.settings.values()["input_dir"] or "", finish["track"])
                if finish["track"] not in audio_files(context.settings.values()["input_dir"]):
                    raise AppError("The music track is no longer in ComfyUI's input folder.", 409, "no_track")
            if finish["subtitles"] in ("in", "both"):
                try:
                    import PIL  # noqa: F401 - ComfyUI always has it
                except ImportError:
                    raise AppError("Drawing subtitles into the film needs Pillow.", 409, "no_pillow")
            size = sum((takes_folder / take["file"]).stat().st_size for _, _, take in picked)
            if (shutil.disk_usage(tempfile.gettempdir()).free < size * 8 + 200 * 1024 * 1024
                    or shutil.disk_usage(output).free < size * 4 + 100 * 1024 * 1024):
                raise AppError("There is not enough free space to join the film.", 409, "no_space")
            # Rule 1 before anything is joined or written.
            blocked = _gate(context, film, picked)
            if blocked:
                self._busy = None
                return blocked
            slug = _slug(film["title"])
            if episode:
                slug += "-episode-%d" % (parts.index(episode) + 1)
            run.thread = threading.Thread(
                target=self._work, daemon=True,
                args=(run, tools, finish, music, picked, takes_folder, takes_folder / "film", slug))
            self._runs[run.id] = run
            run.thread.start()
        except BaseException:
            self._busy = None
            raise
        return {"run": run.id, "clips": len(picked), "left_out": left}

    def _work(self, run, tools, finish, music, picked, takes_folder, folder, slug):
        temp = None
        try:
            temp = tempfile.mkdtemp(prefix="story-film-")
            name, notes = self._join(run, temp, tools, finish, music, picked, takes_folder, folder, slug)
            entry = next(row for row in self.listing(folder, "story_studio/%s/film" % run.film_id)
                         if row["name"] == name)
            result = {"state": "done", "file": entry, "notes": notes}
        except Stopped:
            result = {"state": "stopped"}
        except AppError as error:
            result = {"state": "failed", "error": error.message, "code": error.code}
        except Exception as error:  # noqa: BLE001 - the message could quote the script
            sys.stderr.write("[AnimaFlow Story] joining failed: %s\n" % type(error).__name__)
            result = {"state": "failed", "error": "The film could not be joined. See ComfyUI's console.",
                      "code": "join_failed"}
        finally:
            if temp:
                shutil.rmtree(temp, ignore_errors=True)
        with self._lock:
            self._busy = None
            run.state = result

    def _join(self, run, temp, tools, finish, music, picked, takes_folder, folder, slug):
        ffmpeg, ffprobe = tools
        infos = []
        for scene, index, take in picked:
            info = probe(ffprobe, takes_folder / take["file"])
            if not info:
                raise AppError("Take %d of a clip cannot be read. Make it again." % take["n"], 409, "bad_take")
            infos.append(info)
        size = [side - side % 2 for side in (infos[0]["width"], infos[0]["height"])]
        draw, notes, cues, names, at, words = finish["subtitles"] in ("in", "both"), [], [], [], 0.0, ""
        for number, ((scene, index, take), info) in enumerate(zip(picked, infos)):
            run.step(number / (len(picked) + 1), "Preparing clip %d of %d" % (number + 1, len(picked)))
            clip = scene["clips"][index]
            seconds = info["frames"] / FPS
            own = subtitles.clip_cues(clip, seconds, clip["continues"] and index > 0) if finish["subtitles"] != "off" else []
            cues += [(at + start, at + end, rows) for start, end, rows in own]
            drawn = []
            if draw:
                for position, (start, end, rows) in enumerate(own):
                    picture = "cue%d_%d.png" % (number, position)
                    subtitles.draw(rows, size[1], size[0], os.path.join(temp, picture))
                    drawn.append((picture, start, end))
                    words += " ".join(rows) + " "
            fades = (finish["fade"] == "fade" and number > 0 and picked[number - 1][0] is not scene,
                     finish["fade"] == "fade" and number + 1 < len(picked) and picked[number + 1][0] is not scene)
            names.append("clip%d.mov" % number)
            run.ffmpeg(_clip_args(ffmpeg, takes_folder / take["file"], info, size, fades, drawn, names[-1]), temp)
            at += seconds
        if draw and words:
            lacking = subtitles.missing_letters(words)
            if lacking:
                notes.append("The subtitle font lacks these letters: %s. The .srt file has them." % " ".join(lacking[:20]))
            if subtitles.right_to_left_broken(words):
                notes.append("Right-to-left text may be drawn in the wrong order here. The .srt file is correct.")
        run.step(len(picked) / (len(picked) + 1), "Joining the clips")
        with open(os.path.join(temp, "list.txt"), "w", encoding="utf-8") as stream:
            stream.write("".join("file '%s'\n" % name for name in names))
        run.ffmpeg(_mix_args(ffmpeg, finish, music, at, "film.mp4"), temp)
        folder.mkdir(parents=True, exist_ok=True)
        srt_text = subtitles.srt(cues) if finish["subtitles"] in ("file", "both") and cues else None
        if finish["subtitles"] != "off" and not cues:
            notes.append("These clips have no dialogue, so there are no subtitles.")
        return self._publish(run, folder, slug, os.path.join(temp, "film.mp4"), srt_text), notes

    def _run(self, film_id, run_id):
        run = self._runs.get(run_id)
        if run is None or run.film_id != film_id:
            raise AppError("That join was lost, because ComfyUI restarted. Start it again.", 404, "run_lost")
        return run

    def status(self, film_id, run_id):
        return self._run(film_id, run_id).state

    def stop(self, film_id, run_id):
        run = self._run(film_id, run_id)
        run.cancel.set()
        run.thread.join(10)
        return run.state

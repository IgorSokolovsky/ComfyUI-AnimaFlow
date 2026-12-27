"""The finished film: joining real tiny videos with ffmpeg, music, subtitles, Stop and Rule 1."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from story_kit_helpers import BLOCK, ServerCase, fields

from src.story.kit import film_out, subtitles
from src.story.kit.film import clean_film
from src.story.kit.finish import NO_MUSIC, clean_finish, for_video
from src.story.kit.video.checks import review

try:
    import PIL  # noqa: F401
    HAS_PIL = True
except ImportError:
    HAS_PIL = False
HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
if not HAS_FFMPEG:
    print("SKIP: ffmpeg or ffprobe is missing, so nothing is joined here.")
if not HAS_PIL:
    print("SKIP: Pillow is missing, so no subtitles are drawn here.")

TOKEN = "a" * 32
SECRET = "SECRETPROMPT"
MADE = None  # the source videos, made once


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-nostdin", "-y", "-hide_banner"] + [str(a) for a in args],
                          capture_output=True, check=True).stderr.decode("utf-8", "replace")


def make_video(path, frames, shade="black", size="128x72", tone=None, volume=1.0):
    args = ["-f", "lavfi", "-i", "color=c=%s:s=%s:r=24:d=%f" % (shade, size, frames / 24)]
    if tone:
        args += ["-f", "lavfi", "-i", "sine=f=%d:r=44100:d=%f" % (tone, frames / 24), "-af", "volume=%g" % (volume * 8),
                 "-c:a", "aac"]
    ffmpeg(*args, "-frames:v", frames, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast",
           "-metadata", "comment=" + SECRET, "-metadata", "title=" + SECRET, path)


def sources():
    global MADE
    if MADE is None:
        MADE = Path(tempfile.mkdtemp(prefix="storykit-sources-"))
        make_video(MADE / "white24.mp4", 24, "white", tone=2000)
        make_video(MADE / "gray30.mp4", 30, "gray")  # no sound
        make_video(MADE / "white18.mp4", 18, "white", "96x96", tone=2000)
        make_video(MADE / "black48.mp4", 48)
        make_video(MADE / "loud48.mp4", 48, tone=2000)
        ffmpeg("-f", "lavfi", "-i", "sine=f=440:d=0.5", "-af", "volume=8", "-metadata", "title=" + SECRET,
               MADE / "short.wav")
        ffmpeg("-f", "lavfi", "-i", "sine=f=440:d=12", "-af", "volume=8", MADE / "long.wav")
    return MADE


def tearDownModule():
    if MADE:
        shutil.rmtree(str(MADE), ignore_errors=True)


def frame(path, at):
    """One picture as rows of gray values."""
    info = film_out.probe("ffprobe", path)
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", "%.4f" % at, "-i", str(path), "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    width = info["width"]
    return [raw[n:n + width] for n in range(0, len(raw), width)]


def shade(path, at):
    pixels = b"".join(frame(path, at))
    return sum(pixels) / len(pixels)


def level(path, start, length, band=None, what="mean"):
    chain = ("bandpass=f=%d:width_type=h:w=40,bandpass=f=%d:width_type=h:w=40," % (band, band) if band else "")
    out = ffmpeg("-ss", start, "-t", length, "-i", path, "-vn", "-af", chain + "volumedetect", "-f", "null", "-")
    return float(re.search(what + r"_volume: (-?[\d.]+) dB", out)[1])


class FilmCase(ServerCase):
    def setUp(self):
        super().setUp()
        self.comfy = Path(tempfile.mkdtemp(prefix="storykit-comfy-"))
        self.addCleanup(shutil.rmtree, str(self.comfy), ignore_errors=True)
        for name in ("input", "output"):
            (self.comfy / name).mkdir()
        self.settings.update({"input_dir": str(self.comfy / "input"), "output_dir": str(self.comfy / "output")})
        self.project = self.request("POST", "/api/projects", {"title": "x"})[1]["id"]
        self.url = "/api/projects/" + self.project
        self.takes = self.comfy / "output" / "story_studio" / self.project
        self.takes.mkdir(parents=True)
        self.addCleanup(self.wait_idle)

    def wait_idle(self):
        for run in self.context.films._runs.values():
            run.cancel.set()
            run.thread.join(20)

    def film(self, names=("white24", "gray30", "white18"), scenes=(2, 1), title="Low \"tide\" ü", lines=(), **finish):
        """A film whose clips each have an approved take made from a source video."""
        clips, records = [], []
        for number, name in enumerate(names, 1):
            clip = {"id": "clip%d" % number, "what": "Waves.", "seconds": 4, "approved": "%016x" % number}
            if number <= len(lines) and lines[number - 1]:
                clip.update(who=["anna"], line={"who": "anna", "text": lines[number - 1]})
            clips.append(clip)
            shutil.copy(str(sources() / (name + ".mp4")), str(self.takes / ("clip%d_take_1.mp4" % number)))
            records.append({"id": clip["approved"], "clip": clip["id"], "n": 1, "file": "clip%d_take_1.mp4" % number,
                            "seconds": 4, "frames": 90, "lane": [90], "project": "story-%s-%s" % (self.project[:8], clip["id"]),
                            "index": 0, "video": "x", "seed": 1, "size": "x", "parent": "", "prompt_basis": "",
                            "at": 1, "run": clip["approved"], "updated_at": 1})
        (self.takes / "takes.json").write_text(json.dumps(
            {"schema_version": 1, "next": {}, "takes": records, "pending": []}))
        rows, at = [], 0
        for number, count in enumerate(scenes, 1):
            rows.append({"id": "scene%d" % number, "episode": "epis1", "name": "S%d" % number,
                         "clips": clips[at:at + count]})
            at += count
        return fields("Boats.", title=title, characters=[], episodes=[{"id": "epis1", "title": "One"}], scenes=rows,
                      finish=finish) | {"characters": [{"id": "anna", "name": "Anna", "age": "35"}]}

    def start(self, film, episode=""):
        return self.request("POST", self.url + "/film", {"film": film, "episode": episode})

    def wait(self, run):
        for _ in range(600):
            state = self.request("GET", self.url + "/film/" + run)[1]
            if state["state"] != "working":
                return state
            time.sleep(.05)
        self.fail("The join did not end.")

    def join(self, film, episode=""):
        status, answer, _ = self.start(film, episode)
        self.assertEqual(status, 200, answer)
        self.assertIn("run", answer)
        state = self.wait(answer["run"])
        self.assertEqual(state["state"], "done", state)
        entry = state["file"]
        return self.comfy / "output" / entry["subfolder"] / entry["name"], state, answer

    def made(self):
        folder = self.takes / "film"
        return sorted(p.name for p in folder.iterdir() if p.suffix != ".json") if folder.is_dir() else []


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg is missing")
class Joined(FilmCase):
    def test_lengths_order_sizes_and_silence(self):
        path, state, answer = self.join(self.film())
        self.assertEqual((answer["clips"], answer["left_out"]), (3, 0))
        info = film_out.probe("ffprobe", path)
        self.assertEqual((info["frames"], info["width"], info["height"], info["sound"]), (72, 128, 72, True))
        self.assertEqual([state["file"][k] for k in ("name", "srt", "upscaled", "seconds")], ["low-tide_1.mp4", "", False, 3.0])
        self.assertGreater(shade(path, .5), 200)
        self.assertTrue(90 < shade(path, 1.5) < 170)
        square = frame(path, 2.6)  # 96x96 fits inside 128x72 with black bars at the sides
        self.assertLess(square[36][10], 30)
        self.assertGreater(square[36][64], 200)
        self.assertGreater(level(path, .2, .6), -30)
        self.assertLess(level(path, 1.2, .8), -60)  # the take without sound

    def test_left_out_and_episodes(self):
        film = self.film()
        film["scenes"][0]["clips"][1]["approved"] = ""
        film["episodes"].append({"id": "epis2", "title": "Two"})
        film["scenes"][1]["episode"] = "epis2"
        path, state, answer = self.join(film)
        self.assertEqual((answer["clips"], answer["left_out"], film_out.probe("ffprobe", path)["frames"]), (2, 1, 42))
        path, state, answer = self.join(film, "epis2")
        self.assertEqual((answer["clips"], answer["left_out"], path.name), (1, 0, "low-tide-episode-2_1.mp4"))
        self.assertEqual(self.join(film)[0].name, "low-tide_2.mp4")
        path.unlink()
        self.assertEqual(self.join(film, "epis2")[0].name, "low-tide-episode-2_2.mp4")  # never used again
        names = [row["name"] for row in self.request("GET", self.url + "/films")[1]["files"]]
        self.assertEqual(names[0], "low-tide-episode-2_2.mp4")
        self.assertNotIn("low-tide-episode-2_1.mp4", names)
        self.assertEqual(self.start(film, "gone")[1]["code"], "gone")

    def test_cut_or_fade_only_between_scenes(self):
        names = ("white24", "white24", "white24")
        cut = self.join(self.film(names))[0]
        fade = self.join(self.film(names, fade="fade"))[0]
        self.assertGreater(shade(cut, 2 - 1 / 24), 200)
        self.assertLess(shade(fade, 2 - 1 / 24), 60)
        self.assertLess(shade(fade, 2), 60)
        self.assertGreater(shade(fade, 1), 200)  # inside the scene
        self.assertGreater(shade(fade, 0), 200)  # not at the film's start

    def music(self, name, **finish):
        shutil.copy(str(sources() / name), str(self.comfy / "input" / name))
        return self.join(self.film(("loud48", "black48"), (2,), track=name, **finish))[0]

    def test_short_music_loops_and_long_music_is_cut(self):
        for name in ("short.wav", "long.wav"):
            path = self.music(name, clip_volume=0, volume=80, quieter=False)
            self.assertEqual(film_out.probe("ffprobe", path)["frames"], 96)
            sound = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=duration",
                                    "-of", "csv=p=0", str(path)], capture_output=True, check=True).stdout
            self.assertAlmostEqual(float(sound), 4.0, delta=.1)
            self.assertGreater(level(path, 1.5, .5, band=440), -35, name)
            self.assertLess(level(path, 3.9, .1, band=440), level(path, 1.5, .5, band=440) - 12, name)  # faded out

    def test_quieter_during_sound_and_no_clipping(self):
        for quieter in (True, False):
            path = self.music("long.wav", quieter=quieter, volume=100)
            during, after = level(path, .5, 1.0, band=440), level(path, 2.6, .3, band=440)  # sound, then silence
            if quieter:
                self.assertLess(during, after - 6)
            else:
                self.assertAlmostEqual(during, after, delta=3)
            self.assertLess(level(path, 0, 4, what="max"), -0.1)

    def test_nothing_of_the_takes_metadata_is_kept(self):
        shutil.copy(str(sources() / "short.wav"), str(self.comfy / "input" / "short.wav"))
        path = self.join(self.film(track="short.wav"))[0]
        self.assertIn(SECRET.encode(), (self.takes / "clip1_take_1.mp4").read_bytes())
        self.assertNotIn(SECRET.encode(), path.read_bytes())

    def test_srt_follows_the_real_lengths(self):
        line = "“Why?” she asked — ça va? " + "very long words here " * 8
        film = self.film(lines=("First.", "Second.", line), subtitles="file")
        state = self.join(film)[1]
        text = (self.takes / "film" / state["file"]["srt"]).read_text(encoding="utf-8")
        blocks = text.strip().split("\n\n")
        self.assertIn("00:00:00,200 --> 00:00:00,900\nFirst.", blocks[0])
        self.assertIn("00:00:01,200 --> 00:00:02,150\nSecond.", blocks[1])
        self.assertIn("00:00:02,450 --> ", blocks[2])
        self.assertIn("“Why?”", blocks[2])
        self.assertIn(" --> 00:00:02,900", blocks[-1])
        for block in blocks:
            rows = block.split("\n")[2:]
            self.assertTrue(1 <= len(rows) <= 2 and all(len(row) <= 42 for row in rows), block)
        self.assertNotIn("Anna", text)

    @unittest.skipUnless(HAS_PIL, "Pillow is missing")
    def test_drawn_in_at_the_right_time_and_place(self):
        film = self.film(("black48", "black48"), (2,), lines=("", "Ça “va” — it's 5:00, 100%!"), subtitles="in")
        path, state, _ = self.join(film)
        self.assertEqual(state["file"]["srt"], "")

        def bright(at, rows):
            return sum(value > 180 for row in frame(path, at)[rows] for value in row)

        for at in (.5, 1.9, 2.05, 3.99):
            self.assertEqual(bright(at, slice(None)), 0, at)
        self.assertGreater(bright(3.0, slice(36, None)), 40)
        self.assertEqual(bright(3.0, slice(0, 36)), 0)

    def test_blocked_writes_nothing(self):
        for change in ({"age": "9"}, {"age": ""}):
            film = self.film(lines=("A sex scene.",), subtitles="file")
            film["characters"][0].update(change)
            status, answer, _ = self.start(film)
            self.assertEqual((status, list(answer)), (200, ["blocked"]), answer)
            self.assertEqual(self.made(), [])
        self.fake.verdict = BLOCK
        film = self.film(title="A kiss")
        film["characters"][0]["age"] = "9"
        self.assertIn("blocked", self.start(film)[1])
        self.assertIsNone(self.context.films._busy)

    def slow(self):
        """Make preparing a clip take for ever, and remember the processes and temp folders."""
        processes, folders = [], []
        real_popen, real_temp = subprocess.Popen, tempfile.mkdtemp

        def popen(args, **more):
            process = real_popen(args, **more)
            processes.append(process)
            return process

        def mkdtemp(**more):
            folders.append(real_temp(**more))
            return folders[-1]

        for patch in (mock.patch.object(film_out, "_clip_args",
                                        lambda ff, *a: [ff, "-nostdin", "-v", "error", "-y", "-re", "-f", "lavfi", "-i",
                                                        "color=s=64x64:d=60", a[-1]]),
                      mock.patch.object(film_out.subprocess, "Popen", popen),
                      mock.patch.object(film_out.tempfile, "mkdtemp", mkdtemp)):
            patch.start()
            self.addCleanup(patch.stop)
        return processes, folders

    def test_stop_and_one_at_a_time(self):
        processes, folders = self.slow()
        film = self.film()
        run = self.start(film)[1]["run"]
        self.assertEqual(self.start(film)[1]["code"], "busy")
        for _ in range(200):
            if processes and processes[-1].poll() is None:
                break
            time.sleep(.02)
        self.assertEqual(self.request("GET", self.url + "/film/" + run)[1]["state"], "working")
        self.assertEqual(self.request("DELETE", self.url + "/film/" + run)[1], {"state": "stopped"})
        self.assertIsNotNone(processes[-1].poll())
        self.assertEqual((self.made(), [p for p in folders if os.path.exists(p)]), ([], []))
        self.assertIsNone(self.context.films._busy)
        other = self.request("GET", "/api/projects/%s/film/%s" % ("0" * 16, run))[1]
        self.assertEqual(other["code"], "run_lost")

    def test_a_failure_leaves_nothing(self):
        film = self.film()
        (self.takes / "clip2_take_1.mp4").write_bytes(b"not a video")
        status, answer, _ = self.start(film)
        state = self.wait(answer["run"])
        self.assertEqual((state["state"], state["code"], self.made()), ("failed", "bad_take", []))
        self.assertIsNone(self.context.films._busy)

    def test_upscaled_files_are_listed(self):
        path = self.join(self.film(subtitles="file", lines=("Hi.",)))[0]
        shutil.copy(str(sources() / "black48.mp4"), str(path.with_name(path.stem + "_2x_00001_.mp4")))
        files = self.request("GET", self.url + "/films")[1]["files"]
        self.assertEqual(sorted((f["upscaled"], f["srt"]) for f in files),
                         [(False, "low-tide_1.srt"), (True, "low-tide_1.srt")])


class Asked(FilmCase):
    def test_refusals(self):
        film = self.film(("white24",), (1,))
        with mock.patch.object(film_out.shutil, "which", return_value=None):
            self.assertEqual(self.start(film)[1]["code"], "no_ffmpeg")
        film["scenes"][0]["clips"][0]["approved"] = ""
        self.assertEqual(self.start(film)[1]["code"], "no_clips")
        self.assertIsNone(self.context.films._busy)
        self.assertEqual(self.request("GET", self.url + "/film/" + "0" * 16)[1]["code"], "run_lost")
        self.assertEqual(self.request("POST", "/api/projects/%s/film" % ("0" * 16), {})[0], 404)
        for method, path in (("GET", "/api/audio"), ("POST", self.url + "/film"), ("GET", self.url + "/films"),
                             ("GET", self.url + "/film/" + "0" * 16), ("DELETE", self.url + "/film/" + "0" * 16)):
            self.assertEqual(self.request(method, path, {}, headers={})[0], 403, (method, path))

    def test_audio_files_and_track_names(self):
        folder = self.comfy / "input"
        for age, name in enumerate(("b.MP3", "a.wav", "c.txt", ".d.mp3", "e.flac")):
            (folder / name).write_bytes(b"x")
            os.utime(str(folder / name), (1000 - age, 1000 - age))
        (folder / "sub").mkdir()
        (folder / "sub" / "f.mp3").write_bytes(b"x")
        (self.comfy / "secret.mp3").write_bytes(b"x")
        os.symlink(str(self.comfy / "secret.mp3"), str(folder / "link.mp3"))
        self.assertEqual(self.request("GET", "/api/audio")[1], {"files": ["b.MP3", "a.wav", "e.flac"]})
        for bad in ("../secret.mp3", "/etc/x.mp3", "sub/f.mp3", "a\\b.mp3", ".d.mp3", "c.txt", 5, "a\x00.mp3"):
            self.assertEqual(self.start(self.film(("white24",), (1,), track=bad))[0], 400, bad)
        if HAS_FFMPEG:
            self.assertEqual(self.start(self.film(("white24",), (1,), track="link.mp3"))[1]["code"], "no_track")

    def test_older_films_and_bad_choices(self):
        self.assertEqual(clean_film(fields())["finish"], {"track": "", "volume": 50, "clip_volume": 100, "quieter": True,
                                                          "fade": "cut", "subtitles": "off", "upscale": False})
        chosen = clean_film(fields(finish={"track": "a.mp3", "volume": 0, "subtitles": "both", "upscale": True}))
        self.assertEqual(clean_film(chosen), chosen)
        for bad in ({"volume": 101}, {"volume": "5"}, {"clip_volume": True}, {"fade": "wipe"}, {"subtitles": "yes"}, 5):
            self.assertEqual(self.request("POST", "/api/assistant/copy", {"film": fields(finish=bad), "text": "x"})[0], 400)
        self.assertNotIn("finish", json.dumps(clean_finish(None)))


class Cues(unittest.TestCase):
    CLIP = {"seconds": 10, "what": "x", "framing": "medium", "camera": "still",
            "line": {"who": "a", "text": "One."},
            "cuts": [{"at": 4, "what": "y", "framing": "medium", "camera": "still", "line": {"who": "a", "text": "Two."}}]}

    def test_times(self):
        def times(seconds, carries=False):
            return [(start, end) for start, end, _ in subtitles.clip_cues(self.CLIP, seconds, carries)]

        self.assertEqual(times(10), [(.2, 3.9), (4.2, 9.9)])
        self.assertEqual(times(9.75), [(.2, 3.9), (4.2, 9.65)])
        self.assertEqual(times(10.125), [(.2, 3.9), (4.2, 10.025)])
        self.assertEqual(times(10, True)[0], (2.0, 3.9))
        self.assertEqual(times(3.9), [(.2, 3.8)])  # the second shot is not in the take

    def test_long_lines_share_the_time(self):
        clip = dict(self.CLIP, cuts=[], line={"who": "a", "text": "word " * 60 + "x" * 100})
        cues = subtitles.clip_cues(clip, 10, False)
        self.assertGreater(len(cues), 2)
        self.assertEqual((cues[0][0], cues[-1][1]), (.2, 9.9))
        for (_, end, rows), (start, _, _) in zip(cues, cues[1:]):
            self.assertEqual(end, start)
        self.assertTrue(all(len(rows) <= 2 and max(map(len, rows)) <= 42 for _, _, rows in cues))
        self.assertEqual(subtitles.srt([(3725.5, 3726, ["a", "b"])]), "1\n01:02:05,500 --> 01:02:06,000\na\nb\n\n")

    @unittest.skipUnless(HAS_PIL, "Pillow is missing")
    def test_missing_letters_are_named(self):
        self.assertEqual(subtitles.missing_letters("Plain text, ça!"), [])
        self.assertEqual(subtitles.missing_letters("a \U00013000 b"), ["\U00013000"])


class OwnTrack(FilmCase):
    def saved(self, **finish):
        film = self.film(("white24",), (1,), **finish)
        film.update(music="Low cello.", places=[], objects=[])
        film["scenes"][0]["clips"][0].update(who=["anna"], end="Still.")
        film["scenes"][0]["layout"] = "Left."
        return film

    def test_the_writer_is_told_there_is_no_music(self):
        reply = {"people": [{"name": "Anna", "text": "Her."}], "objects": [], "set": "a", "continuity": "b",
                 "style": "c", "audio": "d", "shots": ["Anna waits."], "end": "Still.", "layout": "Left.", "music": "x"}
        for track, music in (("", "Low cello."), ("song.mp3", NO_MUSIC)):
            self.fake.calls.clear()
            self.fake.answer = json.dumps(reply)
            job = self.write("video", self.saved(track=track), id="clip1")
            self.assertEqual(job["state"], "done", job)
            sent = self.fake.chats()[-1]["payload"]["messages"][1]["content"]
            self.assertIn(music, sent)
            self.assertEqual("Low cello." in sent, not track)
            self.assertEqual(job["result"].get("music"), None if track else "Low cello.")
            written = job["result"]["prompt"]["basis"]
        self.assertEqual(review(for_video(clean_film(self.saved(track="song.mp3"))))["clip1"]["basis"], written)

    def test_checks_change_and_the_film_keeps_its_music(self):
        self.request("POST", self.url + "/lock", {"token": TOKEN})
        first = self.request("PUT", self.url, {"token": TOKEN, "revision": 1, "fields": self.saved()})[1]
        then = self.request("PUT", self.url, {"token": TOKEN, "revision": 2, "fields": self.saved(track="song.mp3")})[1]
        self.assertNotEqual(first["checks"]["clip1"]["basis"], then["checks"]["clip1"]["basis"])
        self.assertEqual((then["music"], then["finish"]["track"]), ("Low cello.", "song.mp3"))

    def test_only_the_music_differing_is_not_a_changed_clip(self):
        self.request("POST", self.url + "/lock", {"token": TOKEN})
        revision = [1]

        def checks(track, written, approved=True, end="Still."):
            film = self.saved(track=track)
            clip = film["scenes"][0]["clips"][0]
            clip.update(end=end, prompt={"text": "Anna waits.", "refs": ["anna"], "basis": written})
            if not approved:
                clip["approved"] = ""
            saved = self.request("PUT", self.url, {"token": TOKEN, "revision": revision[0], "fields": film})[1]
            revision[0] = saved["revision"]
            found = saved["checks"]["clip1"]
            return found, "changed" in [note["about"] for note in found["notes"]]

        plain, silent = checks("", "")[0]["bases"]
        self.assertNotEqual(plain, silent)
        for track, written in (("song.mp3", plain), ("", silent)):  # a track chosen, a track removed
            found, noted = checks(track, written)
            self.assertEqual((found["basis"], found["bases"], noted),
                             (found["bases"][0], [silent, plain] if track else [plain, silent], False))
            self.assertTrue(checks(track, written, approved=False)[1])
            self.assertTrue(checks(track, written, end="Gone.")[1])  # something else changed too
        self.assertFalse(checks("", plain, approved=False)[1])


if __name__ == "__main__":
    unittest.main()

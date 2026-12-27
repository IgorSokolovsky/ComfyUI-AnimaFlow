"""Clips and takes: what is sent to EasyMedia, carrying on, collecting, and Rule 1."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from story_kit_easymedia import EasyMedia, snap
from story_kit_graphs import video, z_image
from story_kit_helpers import BLOCK, KEY, ServerCase, fields

from src.story.kit.clips import frames
from src.story.kit.errors import AppError
from src.story.kit.film import clean_film
from src.story.kit.takes import prompt_mark

TOKEN = "a" * 32
VECTOR = "Caf\u00e9 \U0001F3AC"  # the page's test uses the same text
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16 + b"IEND\xaeB`\x82"


class ClipCase(ServerCase):
    def setUp(self):
        super().setUp()
        self.comfy = Path(tempfile.mkdtemp(prefix="storykit-comfy-"))
        self.addCleanup(shutil.rmtree, str(self.comfy), ignore_errors=True)
        for name in ("input", "output"):
            (self.comfy / name).mkdir()
        self.settings.update({"input_dir": str(self.comfy / "input"), "output_dir": str(self.comfy / "output")})
        self.now = 1000.0
        self.context.takes.clock = lambda: self.now
        self.easy = EasyMedia(self.comfy / "output", lambda: self.now)
        self.project = self.request("POST", "/api/projects", {"title": "Low tide"})[1]["id"]
        self.request("POST", "/api/projects/%s/lock" % self.project, {"token": TOKEN})
        self.url = "/api/projects/" + self.project
        self.workflow(video())
        self.seed = 100
        self.film = self.new_film()

    def workflow(self, graph, source="stored"):
        status, body, _ = self.request("PUT", "/api/workflows/video",
                                       {"source": source, "name": "Video", "path": "v.json", "prompt": graph})
        self.assertEqual(status, 200, body)

    def picture(self):
        return self.request("POST", self.url + "/pictures/upload", raw=PNG,
                            headers={"X-Story-Studio": "1", "X-Story-Studio-Token": TOKEN})[1]["id"]

    def row(self, row_id, name, **more):
        picture = self.picture()
        return dict({"id": row_id, "name": name, "look": "Plain.", "picture": picture,
                     "pictures": [{"id": picture, "kind": "main"}]}, **more)

    def new_film(self, seconds=(10, 10, 10)):
        clips = [{"id": "clip%d" % n, "what": "Anna waits.", "who": ["anna"], "seconds": s, "continues": n > 1,
                  "prompt": {"text": "@Picture 1 waits at @Picture 2.", "refs": ["anna", "deck"]}}
                 for n, s in enumerate(seconds, 1)]
        return fields("Boats.", title="Low tide", characters=[], places=[self.row("deck", "Deck")],
                      episodes=[{"id": "epis1", "title": "One", "summary": "x"}],
                      scenes=[{"id": "scene1", "episode": "epis1", "name": "Dawn", "place": "deck", "clips": clips}]
                      ) | {"characters": [self.row("anna", "Anna", age="35")]}

    def clip(self, number):
        return self.film["scenes"][0]["clips"][number - 1]

    def make(self, number, **more):
        self.seed += 1
        body = dict({"film": self.film, "clip": "clip%d" % number, "seed": self.seed}, **more)
        status, answer, _ = self.request("POST", self.url + "/clips/make", body)
        return answer

    def play(self, answer):
        """What the page does with the answer. Returns the collected take."""
        self.assertIn("prompt", answer)
        if answer["activate"]:
            self.easy.select(answer["activate"])
        for call in answer["remove"]:
            self.easy.delete(call)
        self.easy.run(answer["prompt"])
        self.now += 10
        status, body, _ = self.request("POST", self.url + "/takes/collect", {"run": answer["run"]})
        self.assertEqual(status, 200, body)
        return body["take"]

    def takes(self):
        return self.request("GET", self.url + "/takes")[1]["takes"]

    def copied(self):
        return sorted(p.name for p in (self.comfy / "input").iterdir())

    def code(self, answer):
        self.assertNotIn("prompt", answer)
        return answer["code"]


class Made(ClipCase):
    def test_what_is_sent(self):
        answer = self.make(1)
        self.assertEqual((answer["activate"], answer["remove"]), (None, []))
        prompt = answer["prompt"]
        self.assertNotIn("4", prompt)
        self.assertNotIn("5", prompt)
        inputs = prompt["3"]["inputs"]
        self.assertEqual((inputs["project_name"], inputs["project_save"], inputs["segment_start_number"],
                          inputs["segment_count"], inputs["seed"], inputs["1st_pass_only"]),
                         ("story-%s-clip1" % self.project[:8], "new", 1, 1, self.seed, False))
        self.assertEqual(prompt["2"]["inputs"]["resolution.aspect_ratio"], "16:9 (Widescreen)")
        self.assertEqual(prompt["2"]["inputs"]["resolution.megapixels"], 1)
        made, tail = json.loads(prompt["2"]["inputs"]["track_data"])["tracks"][0]["segments"]
        self.assertEqual((made["start_frame"], made["end_frame"], tail["end_frame"]), (0, 243, 339))
        self.assertEqual((made["content"]["continuity_mode"], tail["content"]["continuity_mode"]), ("shot", "context"))
        self.assertEqual(made["content"]["user_prompt"], "@Picture 1 waits at @Picture 2.")
        self.assertEqual((tail["content"]["user_prompt"], tail["content"]["images"]), ("A quiet, empty room.", []))
        names = [image["file_path"] for image in made["content"]["images"]]
        self.assertEqual([name.split("-")[1] for name in names], ["anna", "deck"])
        self.assertEqual(sorted(names), self.copied())
        self.assertEqual(made["content"]["ref_image_size"], "max")

    def test_the_sheet_wins_over_the_portrait(self):
        anna = self.film["characters"][0]
        sheet = self.picture()
        anna["pictures"].append({"id": sheet, "kind": "sheet"})
        anna["sheet"] = sheet
        self.make(1)
        self.assertIn("storykit-anna-%s.png" % sheet[:6], self.copied())

    def test_a_chain_remade_and_approved(self):
        first = self.play(self.make(1))
        second = self.play(self.make(2))
        third = self.play(self.make(3))
        self.assertEqual((second["parent"], third["parent"]), (first["id"], second["id"]))
        self.assertEqual((first["n"], first["continuable"], first["url_subfolder"]),
                         (1, True, "story_studio/" + self.project))
        self.assertTrue((self.comfy / "output" / first["url_subfolder"] / first["url_filename"]).is_file())
        again = self.play(self.make(2))
        self.assertEqual((again["n"], again["parent"]), (2, first["id"]))
        answer = self.make(3)  # the newest take of the clip before
        self.assertTrue(answer["activate"]["file_path"].endswith("video_1_2.mp4"))
        self.assertEqual(self.play(answer)["parent"], again["id"])
        self.clip(2)["approved"] = second["id"]
        answer = self.make(3)
        self.assertTrue(answer["activate"]["file_path"].endswith("video_1_1.mp4"))
        self.assertEqual(self.play(answer)["parent"], second["id"])
        self.assertEqual(len(self.takes()), 6)
        self.clip(2)["approved"] = "f" * 16  # no such take: the newest
        self.assertEqual(self.play(self.make(3))["parent"], again["id"])

    def test_a_shot_that_does_not_carry_on(self):
        self.play(self.make(1))
        self.clip(2)["continues"] = False
        answer = self.make(2)
        self.assertEqual((answer["activate"], answer["prompt"]["3"]["inputs"]["segment_start_number"]), (None, 1))

    def test_boundaries_never_move(self):
        for first in range(4, 16):
            for second in range(4, 14):
                for third in range(4, 14):
                    lane = [frames(first, 0), frames(second, 1), frames(third, 2)]
                    total = 0
                    for own in lane:
                        total += own
                        self.assertEqual(snap(total), total, (first, second, third))
        self.assertEqual((frames(15, 0), frames(13, 1)), (362, 306))
        for seconds in (14, 15):
            with self.assertRaises(AppError):
                frames(seconds, 1)

    def test_every_length_in_the_stand_in(self):
        self.film = self.new_film((4, 4, 4))
        for first, second in ((4, 13), (15, 4), (7, 11), (12, 9), (9, 13)):
            self.clip(1)["seconds"], self.clip(2)["seconds"] = first, second
            self.play(self.make(1))
            self.play(self.make(2))
            self.play(self.make(3))

    def test_shapes_and_sizes(self):
        for shape, ratio, size in (("phone", "9:16 (Portrait Widescreen)", 9 / 16), ("square", "1:1 (Square)", 1)):
            self.film["shape"] = shape
            self.assertEqual(self.make(1)["prompt"]["2"]["inputs"]["resolution.aspect_ratio"], ratio)
            self.workflow(video(**{"resolution": "width x height (custom)", "resolution.width": 1344,
                                   "resolution.height": 768}))
            editor = self.make(1)["prompt"]["2"]["inputs"]
            width, height = editor["resolution.width"], editor["resolution.height"]
            self.assertEqual((width % 32, height % 32), (0, 0))
            self.assertAlmostEqual(width / height, size, delta=.05)
            self.workflow(video(resolution="1344 x 768 (16:9)"))
            editor = self.make(1)["prompt"]["2"]["inputs"]
            self.assertEqual((editor["resolution"], editor["resolution.aspect_ratio"], editor["resolution.megapixels"]),
                             ("width x height (megapixels)", ratio, .98))
            self.workflow(video())

    def test_a_saved_workflow_is_sent_each_time(self):
        self.workflow(video(), "saved")
        self.assertEqual(self.make(1)["code"], "bad_request")
        self.assertIn("prompt", self.make(1, prompt=video()))
        self.assertEqual(self.code(self.make(1, prompt=z_image())), "bad_workflow")


class Collected(ClipCase):
    def test_a_run_finished_with_the_page_closed_is_collected_once(self):
        answer = self.make(1)
        self.assertEqual(self.takes(), [])
        status, body, _ = self.request("POST", self.url + "/takes/collect", {"run": answer["run"]})
        self.assertEqual((status, body["code"]), (409, "not_ready"))
        self.easy.run(answer["prompt"])
        self.now += 3600
        self.assertEqual(len(self.takes()), 1)
        self.assertEqual(len(self.takes()), 1)
        take = self.request("POST", self.url + "/takes/collect", {"run": answer["run"]})[1]["take"]
        self.assertEqual(take["id"], self.takes()[0]["id"])

    def test_two_queued_runs_and_a_failed_one(self):
        failed, first = self.make(1), self.make(1)
        self.now += 5
        second = self.make(1)
        self.easy.run(first["prompt"])
        self.easy.run(second["prompt"])
        self.now += 5
        self.assertEqual([t["n"] for t in self.takes()], [1, 2])
        self.assertEqual(self.request("POST", self.url + "/takes/collect", {"run": failed["run"]})[1]["code"], "not_ready")

    def test_old_runs_are_forgotten_after_a_week(self):
        answer = self.make(1)
        self.now += 8 * 24 * 3600
        self.assertEqual(self.takes(), [])
        self.easy.run(answer["prompt"])
        self.assertEqual(self.takes(), [])

    def test_a_number_is_never_used_again(self):
        take = self.play(self.make(1))
        (self.comfy / "output" / take["url_subfolder"] / take["url_filename"]).unlink()
        self.assertEqual(self.takes(), [])
        self.assertEqual(self.play(self.make(1))["n"], 2)

    def test_takes_outlive_their_generation(self):
        take = self.play(self.make(1))
        self.easy.delete({"project_name": "story-%s-clip1" % self.project[:8], "segment_index": 0,
                          "file_path": "easy_media/projects/story-%s-clip1/video_0_1.mp4" % self.project[:8]})
        self.assertEqual([(t["id"], t["continuable"]) for t in self.takes()], [(take["id"], False)])
        self.play(self.make(1))  # the freed number again, with another seed
        self.assertEqual([t["continuable"] for t in self.takes()], [False, True])

    def test_room_for_an_eleventh(self):
        first = self.play(self.make(1))
        for _ in range(9):
            self.play(self.make(1))
        self.clip(1)["approved"] = first["id"]
        answer = self.make(1)
        self.assertEqual([call["file_path"].rsplit("/", 1)[1] for call in answer["remove"]], ["video_0_2.mp4"])
        self.play(answer)
        takes = {t["n"]: t["continuable"] for t in self.takes()}
        self.assertEqual((takes[1], takes[2], takes[11]), (True, False, True))

    def approve_all_but(self, *numbers):
        """Ten clips of one film never share a segment, so takes are marked approved by hand."""
        state = self.comfy / "output" / "story_studio" / self.project / "takes.json"
        clips = self.film["scenes"][0]["clips"]
        del clips[3:]
        for take in json.loads(state.read_text())["takes"]:
            if take["n"] not in numbers:
                clips.append({"id": "spare%d" % take["n"], "what": "x", "seconds": 4, "approved": take["id"]})

    def names(self, calls):
        return [call["file_path"].rsplit("/", 1)[1] for call in calls]

    def ten(self):
        for _ in range(10):
            self.play(self.make(1))
        return "story-%s-clip1" % self.project[:8]

    def test_full(self):
        self.ten()
        self.approve_all_but()
        self.assertEqual(self.code(self.make(1)), "full")

    def test_nothing_is_removed_when_easymedia_would_not_overwrite_an_approved_take(self):
        self.ten()
        self.assertEqual(self.make(1)["remove"], [])  # it takes the oldest, which nobody approved
        self.approve_all_but(1, 5)
        self.assertEqual(self.make(1)["remove"], [])

    def test_a_leftover_takes_a_number(self):
        project = "story-%s-clip1" % self.project[:8]
        for number in (1, 2):  # failed runs left these: no record
            self.easy.file(project, "anchor_latent_0_%d.safetensors" % number, 500 + number)
        takes = [self.play(self.make(1)) for _ in range(8)]
        self.clip(1)["approved"] = takes[0]["id"]
        answer = self.make(1)  # the oldest number is a leftover, so nothing is at risk
        self.assertEqual(answer["remove"], [])
        self.play(answer)
        self.assertTrue(all(t["continuable"] for t in self.takes()))

    def test_leftovers_older_than_nothing(self):
        project = self.ten()
        self.approve_all_but(2, 3)  # 1 is approved and the next to be overwritten
        self.easy.file(project, "audio_0_2.wav", self.now)  # DELETE will not remove this one
        answer = self.make(1)
        self.assertEqual(self.names(answer["remove"]), ["video_0_3.mp4"])  # deleting 2 would free nothing
        self.play(answer)
        self.assertTrue((self.easy.root / project / "video_0_1.mp4").is_file())
        self.assertEqual([t["continuable"] for t in self.takes()][:3], [True, True, False])

    def test_no_delete_can_help(self):
        project = self.ten()
        self.approve_all_but(2)
        self.easy.file(project, "audio_0_2.wav", self.now)
        self.assertEqual(self.code(self.make(1)), "full")

    def test_prompt_mark(self):
        self.assertEqual(prompt_mark(""), "811c9dc5")
        self.assertEqual(prompt_mark(VECTOR), "124b1188")
        self.clip(1)["prompt"]["text"] = "@Picture 1 at @Picture 2. " + VECTOR
        take = self.play(self.make(1))
        self.assertEqual(take["prompt_mark"], prompt_mark(self.clip(1)["prompt"]["text"]))
        self.assertEqual(self.takes()[0]["prompt_mark"], take["prompt_mark"])


class Refused(ClipCase):
    def refused(self, code, number=1, **more):
        before = self.copied()
        answer = self.make(number, **more)
        self.assertEqual(self.code(answer), code, answer)
        self.assertTrue(answer["error"].endswith("."), answer["error"])
        self.assertEqual(self.copied(), before)
        return answer["error"]

    def test_gone_and_bad_requests(self):
        self.refused("gone", 9)
        for more in ({"seed": -1}, {"seed": "1"}, {"film": None}):
            self.assertEqual(self.code(self.make(1, **more)), "bad_request")
        self.assertEqual(self.request("POST", "/api/projects/%s/clips/make" % ("0" * 16), {})[0], 404)
        self.assertEqual(self.request("GET", "/api/projects/%s/takes" % ("0" * 16))[0], 404)
        self.assertEqual(self.request("GET", "/api/projects/../takes")[0], 404)

    def test_workflow_and_prompt(self):
        self.request("DELETE", "/api/workflows/video")
        self.refused("no_workflow")
        self.workflow(video())
        self.clip(1)["prompt"]["text"] = " "
        self.refused("no_prompt")
        self.clip(1)["prompt"] = {"text": "x", "refs": ["anna"]}
        self.refused("old_numbers")

    def test_pictures(self):
        self.film["characters"][0].update(picture="", pictures=[])
        self.assertIn("Anna", self.refused("missing_pictures"))
        self.film = self.new_film()
        self.film["objects"] = [self.row("obj%d" % n, "thing %d" % n) for n in range(8)]
        ids = [row["id"] for row in self.film["objects"]]
        self.clip(1).update(objects=ids, prompt={"text": "x", "refs": ["anna", "deck"] + ids})
        self.refused("too_many")

    def test_carrying_on(self):
        self.clip(2)["seconds"] = 14
        self.assertIn("13 seconds", self.refused("too_long", 2))
        self.clip(2)["seconds"] = 10
        self.refused("no_parent", 2)
        self.play(self.make(1))
        self.film["shape"] = "phone"
        self.refused("other_size", 2)
        self.film["shape"] = "wide"
        self.workflow(video(**{"resolution": "width x height (megapixels)", "resolution.aspect_ratio": "16:9 (Widescreen)",
                               "resolution.megapixels": 2}))
        self.refused("other_size", 2)
        self.workflow(video())
        shutil.rmtree(str(self.comfy / "output" / "easy_media"))
        self.assertIn("Take 1", self.refused("parent_gone", 2))

    def test_folder_and_damaged_takes(self):
        folder = self.comfy / "output" / "story_studio" / self.project
        folder.mkdir(parents=True)
        for junk in ('{oops', '{"schema_version": 1, "next": {}, "takes": [], "pending": [{"project": "../../x"}]}'):
            (folder / "takes.json").write_text(junk)
            self.refused("corrupt_file")
            self.assertEqual(self.request("GET", self.url + "/takes")[1]["code"], "corrupt_file")
            self.assertEqual((folder / "takes.json").read_text(), junk)
        shutil.rmtree(str(self.comfy / "output"))
        self.assertEqual(self.request("GET", self.url + "/takes")[1]["code"], "no_folder")

    def test_a_video_path_from_easymedia_stays_inside_its_project(self):
        answer = self.make(1)
        self.easy.run(answer["prompt"])
        project = "story-%s-clip1" % self.project[:8]
        manifest = self.easy.manifest(project)
        manifest["segments"]["0"]["generations"]["1"]["video"] = "../../../secret.mp4"
        (self.comfy / "secret.mp4").write_bytes(b"x")
        self.easy._write(project, manifest)
        self.now += 5
        self.assertEqual(self.takes(), [])

    def test_the_header_is_required(self):
        for method, path in (("GET", "/takes"), ("POST", "/clips/make"), ("POST", "/takes/collect")):
            self.assertEqual(self.request(method, self.url + path, {}, headers={})[0], 403, path)


class Rule1(ClipCase):
    def blocked(self, number=1):
        answer = self.make(number)
        self.assertEqual(list(answer), ["blocked"], answer)
        self.assertEqual(self.copied(), [])

    def test_blocked_text(self):
        for change in ({"age": "9"}, {"age": ""}, {"minor": True}):
            self.film["characters"][0].update(dict({"age": "35", "minor": False}, **change))
            for text in ("@Picture 1 is shirtless at @Picture 2.", "A sex scene. @Picture 1 @Picture 2"):
                self.clip(1)["prompt"]["text"] = text
                self.blocked()
        self.film["characters"][0].update(age="9", minor=False)
        self.clip(1)["prompt"]["text"] = "@Picture 1 waves at @Picture 2."
        self.fake.verdict = BLOCK
        self.blocked()
        self.assertFalse((self.comfy / "output" / "story_studio" / self.project / "takes.json").exists())

    def test_one_of_several_people_has_a_minors_picture(self):
        self.film["characters"].append(self.row("ben1", "Ben", age="40"))
        self.clip(1).update(who=["anna", "ben1"], prompt={"text": "x waits.", "refs": ["anna", "ben1", "deck"]})
        self.assertIn("prompt", self.make(1))
        for path in (self.comfy / "input").iterdir():
            path.unlink()
        ben = self.film["characters"][1]
        sheet = self.picture()
        ben["pictures"].append({"id": sheet, "kind": "sheet", "prompt": "A 25-year-old man."})
        ben["sheet"] = sheet
        for entry in ben["pictures"]:  # the portrait is checked even when the sheet is what gets sent
            entry["prompt"] = "A 12-year-old boy."
            answer = self.make(1)
            self.assertEqual(self.code(answer), "minor_picture")
            self.assertIn("Ben", answer["error"])
            self.assertEqual(self.copied(), [])
            entry["prompt"] = ""
        folder = self.data / "projects" / self.project / "pictures"
        (folder / (sheet + ".minor")).write_bytes(b"")
        self.assertEqual(self.code(self.make(1)), "minor_picture")
        ben["age"] = "12"  # his own picture, for a clip with nothing to block
        self.assertIn("prompt", self.make(1))

    def test_the_key_is_refused(self):
        self.clip(1)["prompt"]["text"] = KEY
        self.assertEqual(self.code(self.make(1)), "bad_request")
        self.assertEqual(self.copied(), [])


class Props(ClipCase):
    """A child in the photo of a place or an object: the prompt is judged as showing someone under 18."""

    def with_photo(self, **entry):
        self.film = self.new_film()
        photo = self.row("photo", "family photo")
        photo["pictures"][0].update(entry)
        self.film["objects"] = [photo]
        self.clip(1).update(objects=["photo"], prompt={"text": "", "refs": ["anna", "deck", "photo"]})
        return photo

    def judge(self, text):
        for path in (self.comfy / "input").iterdir():
            path.unlink()
        self.clip(1)["prompt"]["text"] = text
        return self.make(1)

    def test_every_kind_of_evidence(self):
        explicit = "@Picture 1 @Picture 2. A sex scene."
        plain = "@Picture 1 holds @Picture 3 at @Picture 2."
        for evidence in ("prompt", "marker", "listed", "place"):
            photo = self.with_photo()
            if evidence == "prompt":
                photo["pictures"][0]["prompt"] = "A family with their 8-year-old son."
            elif evidence == "marker":
                (self.data / "projects" / self.project / "pictures" / (photo["picture"] + ".minor")).write_bytes(b"")
            elif evidence == "listed":
                self.film["characters"].append(self.row("tim1", "Tim", age="8", pictures=photo["pictures"],
                                                        picture=photo["picture"]))
            else:
                self.film["places"][0]["pictures"][0]["prompt"] = "A nursery with a little girl."
            answer = self.judge(explicit)
            self.assertEqual((list(answer), answer.get("blocked", {}).get("step")), (["blocked"], "fixed"), evidence)
            self.assertEqual(self.copied(), [], evidence)
            self.assertIn("prompt", self.judge(plain), evidence)

    def test_without_evidence_nothing_changes(self):
        self.with_photo(prompt="A wedding photo of a 30-year-old woman.")
        self.fake.calls.clear()
        self.assertIn("prompt", self.judge("@Picture 1 holds @Picture 3 at @Picture 2."))
        self.assertEqual(self.fake.checks(), [])


class Films(unittest.TestCase):
    def test_approved(self):
        film = fields(episodes=[{"id": "epis1"}], scenes=[{"id": "scene1", "episode": "epis1",
                                                          "clips": [{"id": "clip1"}]}])
        self.assertEqual(clean_film(film)["scenes"][0]["clips"][0]["approved"], "")
        film["scenes"][0]["clips"][0]["approved"] = "a" * 16
        self.assertEqual(clean_film(clean_film(film))["scenes"][0]["clips"][0]["approved"], "a" * 16)
        for bad in ("x", "../" * 8, 5, ["a" * 16]):
            film["scenes"][0]["clips"][0]["approved"] = bad
            with self.assertRaises(AppError):
                clean_film(film)


if __name__ == "__main__":
    unittest.main()

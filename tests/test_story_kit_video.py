"""Video prompts: shots inside a clip, exact numbers and times, warnings, and Rule 1."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import copy
import json
import re
import unittest

from story_kit_helpers import BLOCK, ServerCase, fields, full_film

from src.story.kit.errors import AppError
from src.story.kit.film import clean_film, with_length
from src.story.kit.safety.rule_text import RULE_1
from src.story.kit.video.checks import prompt_notes, review
from src.story.kit.video.clips import basis, references, shown_people

NOTES = {"end": "Emma stands, Ben is still.", "layout": "Emma on the left, the door on the right.", "music": "Low cello."}


def husband(**clip):
    """The last segment of the tutorial's "Dead Husband": five shots, three speakers."""
    def cut(at, who, line, what="They look."):
        return {"at": at, "what": what, "framing": "close", "line": {"who": who, "text": line} if line else None}
    last = dict({"id": "clip2", "what": "Ben steps in from the corridor.", "who": ["ben1", "emma"], "objects": ["ring"],
                 "seconds": 10, "framing": "wide", "camera": "pan", "cuts": [
                     cut(2, "emma", "Ben?"), cut(3.2, "jack", "I lied. We found him alive."),
                     cut(5.5, "ben1", "Hi, honey. Who did you bury?"), cut(8.5, "", "", "Emma jumps up.")]}, **clip)
    return fields("A widow is questioned.", title="Dead Husband", style="1990s crime thriller, 35mm grain.", shape="phone",
                  characters=[], places=[{"id": "room", "name": "Interrogation room", "look": "Steel table, grey door."}],
                  objects=[{"id": "ring", "name": "ring bag", "look": "A small clear bag with a gold ring."}],
                  episodes=[{"id": "epis1", "title": "One", "summary": "She laughs."}],
                  scenes=[{"id": "scene1", "episode": "epis1", "name": "Questions", "summary": "He asks.", "place": "room",
                           "clips": [{"id": "clip1", "what": "Jack opens the door.", "who": ["jack"], "seconds": 8,
                                      "end": "Jack holds the door open."}, last]}],
                  **{}) | {"characters": [
                      {"id": "emma", "name": "Emma", "age": "33", "look": "Blonde bob, cream blouse.", "voice": "Dry."},
                      {"id": "jack", "name": "Jack", "age": "46", "look": "Tired, rolled sleeves.", "voice": "Low."},
                      {"id": "ben1", "name": "Ben", "age": "35", "look": "Stubble, dark overcoat.", "voice": "Warm."}]}


def six(**more):
    return dict({"people": [{"name": n, "text": "Match the face of %s." % n} for n in ("Emma", "Ben", "Jack")],
                 "objects": [{"name": "Ring bag", "text": "About 5 cm square."}], "set": "Emma is on the left.",
                 "continuity": "The door stays open.", "style": "Fine grain.", "audio": "Cello, then silence.",
                 "shots": ["Ben steps in.", "EMMA: “Ben?”", "Hard cut, handheld. JACK: “I lied.” He waits. JACK: “We found him alive.”",
                           "5.5–8.5s | BEN: “Hi, honey.” A beat. BEN: “Who did you bury?”", "Emma jumps up. Hold on her."]}, **dict(NOTES, **more))


def official(**more):
    return dict({"people": six()["people"], "objects": six()["objects"], "place": "a grey room with a steel table.",
                 "summary": "[reference generation] <Subject 2> enters.", "style": "A crime thriller",
                 "shots": ["Wide, <Subject 2> enters <Subject 3>.", "the shot cuts to <Subject 1> (S1), <d>[English] Ben?</d>",
                           "[Shot 3] At 00:03.200, the shot cuts to the door. A low voice (S2) says, <d>[English] I lied. We found him alive.</d>",
                           "the shot cuts to <Subject 2> (S3), <d>[English] Hi, honey. Who did you bury?</d>",
                           "the shot cuts to <Subject 4> on the table."], "soundscape": "Room tone.", "score": ""}, **dict(NOTES, **more))


class VideoCase(ServerCase):
    def video(self, film, *replies, **args):
        self.fake.answer = [json.dumps(reply) for reply in replies]
        return self.write("video", film, **dict({"id": "clip2"}, **args))

    def writes(self):
        return [c for c in self.fake.chats() if c not in self.fake.checks()]

    def accept(self, film, result):
        """What the page does with the answer."""
        film = clean_film(film)
        scene, film["music"] = film["scenes"][0], result["music"]
        scene["layout"] = result["layout"]
        clip = next(c for c in scene["clips"] if c["id"] == "clip2")
        clip.update(end=result["end"], prompt=result["prompt"])
        return film


class Written(VideoCase):
    def test_six_sections(self):
        job = self.video(husband(), six())
        self.assertEqual(job["state"], "done", job)
        text = job["result"]["prompt"]["text"]
        self.assertEqual(re.findall(r"^\d\. .*$", text, re.M), ["1. CHARACTERS", "2. SET & SCREEN DIRECTION", "3. CONTINUITY",
                                                                "4. VISUAL STYLE", "5. SHOT TIMELINE", "6. AUDIO"])
        for part in ("Image 1 @Picture 1 = EMMA, 33 years old. Match", "Image 2 @Picture 2 = BEN, 35 years old.",
                     "JACK, 46 years old, is only heard and never seen.", "Image 3 @Picture 3 defines the place.",
                     "Image 4 @Picture 4 = the ring bag.", "10 seconds, vertical 9:16.", "0–2s | Ben", "2–3.2s | Hard cut. EMMA",
                     "3.2–5.5s | Hard cut, handheld.", "5.5–8.5s | Hard cut. BEN", "8.5–10s | ", "Only the quoted speech. No subtitles."):
            self.assertIn(part, text)
        self.assertEqual(len(self.writes()), 1)
        self.assertEqual(job["result"]["prompt"]["refs"], ["emma", "ben1", "room", "ring"])
        film = self.accept(husband(), job["result"])
        self.assertEqual(review(film)["clip2"]["notes"], [])
        self.assertIn("Jack holds the door open.", self.writes()[0]["payload"]["messages"][1]["content"])

    def test_official(self):
        self.settings.update({"prompt_format": "official"})
        result = self.video(husband(), official())["result"]
        text = result["prompt"]["text"]
        self.assertEqual(re.findall(r"^(\w+):$", text, re.M), ["subject_definitions", "summary", "retention_analysis", "detailed_description",
                                                               "overall_soundscape", "non_diegetic_music"])
        for part in ("<Subject 1> is Emma, 33 years old, the person in <Picture 1>:", "<Subject 3> is the environment in <Picture 3>:",
                     "<Subject 2> (appears in [Shot 1], [Shot 4]): fully_preserved - ", "\n[reference generation] <Subject 2> enters.",
                     "A crime thriller.\n[Shot 1] Wide", "[Shot 3] At 00:03.200, the shot cuts to the door", "non_diegetic_music:\nN/A"):
            self.assertIn(part, text)
        self.assertEqual(text.count("At 00:03.200"), 1)
        self.assertEqual(review(self.accept(husband(), result))["clip2"]["notes"], [])
        sent = self.writes()[0]["payload"]["messages"][1]["content"]
        self.assertIn('"label": "<Subject 1> (S1)"', sent)
        self.assertIn('"label": "(S2)"', sent)

    def test_without_reference_pictures(self):
        film = full_film()
        film["scenes"][0].update(place="", clips=[{"id": "clip2", "what": "Waves.", "seconds": 6}])
        self.settings.update({"prompt_format": "official"})
        reply = official(people=[], objects=[], place="", shots=["Waves roll in."])
        text = self.video(film, reply)["result"]["prompt"]["text"]
        self.assertTrue(text.startswith("integrated_multimodal_description:\n[Shot 1] A crime thriller. Waves"), text)
        self.settings.update({"prompt_format": "six_section"})
        self.assertIn("Nobody speaks. No subtitles.", self.video(film, six(people=[], objects=[], shots=["Waves."]))["result"]["prompt"]["text"])

    def test_notes_only_fill_what_is_empty(self):
        film = husband(end="Ben sits.")
        film["music"] = "Drums."
        result = self.video(film, six())["result"]
        self.assertEqual((result["end"], result["music"], result["layout"]), ("Ben sits.", "Drums.", NOTES["layout"]))

    def test_incomplete_replies_are_asked_for_again(self):
        for bad in (six(shots=["One."]), six(people=six()["people"][:2]), six(audio=" "), six(objects=None), six(end=""),
                    six(shots="x"), six(shots=[1, 2, 3, 4, 5])):
            self.assertEqual(self.video(husband(), bad)["code"], "bad_reply")
            self.fake.calls.clear()
            self.assertEqual(self.video(husband(), bad, six())["state"], "done")
            self.assertEqual(len(self.writes()), 2)

    def test_wrong_speech_is_asked_for_once_then_shown_with_a_warning(self):
        wrong = six(shots=six()["shots"][:1] + ["EMMA: “Hello?”"] + six()["shots"][2:])
        result = self.video(husband(), wrong, six())["result"]
        self.assertIn("“Ben?”", result["prompt"]["text"])
        self.fake.calls.clear()
        result = self.video(husband(), wrong)["result"]
        self.assertEqual(len(self.writes()), 2)
        notes = review(self.accept(husband(), result))["clip2"]["notes"]
        self.assertEqual([note["about"] for note in notes], ["prompt", "prompt"])

    def test_a_request_keeps_the_prompt(self):
        self.video(husband(), six(), current="The old prompt.", request="More rain")
        sent = self.writes()[0]["payload"]["messages"][1]["content"]
        self.assertIn("The old prompt.", sent)
        self.assertIn("More rain", sent)

    def test_carrying_on(self):
        text = self.video(husband(continues=True), six())["result"]["prompt"]["text"]
        self.assertIn("0–2s | Continue the incoming view from the same camera position and height. Ben steps in.", text)

    def test_gone_and_models(self):
        self.assertEqual(self.video(husband(), six(), id="none")["code"], "gone")
        self.settings.update({"prompt_model": "p/prompts"})
        self.video(husband(), six())
        self.assertEqual(self.writes()[-1]["payload"]["model"], "p/prompts")


class Rule1(VideoCase):
    def child(self, **more):
        film = husband(**more)
        film["characters"][2].update(age="9")
        return film

    def test_both_formats_carry_the_rule_and_are_checked(self):
        for form, reply in (("six_section", six()), ("official", official())):
            self.settings.update({"prompt_format": form})
            self.fake.calls.clear()
            self.assertIn("prompt", self.video(self.child(), reply)["result"])
            self.assertEqual(len(self.fake.checks()), 2)
            for call in self.fake.chats():
                self.assertTrue(call["payload"]["messages"][0]["content"].startswith(RULE_1))

    def test_blocked_before_sending_and_on_the_reply(self):
        self.fake.verdict = BLOCK
        self.assertIn("blocked", self.video(self.child(), six())["result"])
        self.assertEqual(self.writes(), [])
        self.fake.verdict = ['{"verdict":"allow"}', BLOCK]
        result = self.video(self.child(), six(style="ZEBRAMARK"))["result"]
        self.assertIn("blocked", result)
        self.assertNotIn("ZEBRAMARK", json.dumps(result))

    def test_undressed_minors_are_blocked_without_asking_a_model(self):
        for part in ("continuity", "end", "layout"):
            self.assertIn("blocked", self.video(self.child(), six(**{part: "Ben is shirtless."}))["result"], part)
        self.assertIn("blocked", self.video(self.child(), six(), request="Ben in underwear")["result"])
        named = self.child(who=["emma"], what="Emma looks at Ben.", cuts=[])  # not visible, but named
        self.assertIn("blocked", self.video(named, six(style="Shirtless.", shots=["She looks."]))["result"])

    def test_the_age_is_always_there_and_a_marked_minor_stays_one(self):
        self.assertIn("BEN, 9 years old", self.video(self.child(), six())["result"]["prompt"]["text"])
        film = husband()
        for change in ({"minor": True}, {"age": ""}):
            film["characters"][2].update(change)
            self.assertIn("BEN, under 18.", self.video(film, six())["result"]["prompt"]["text"])

    def test_new_fields_are_checked_in_every_step(self):
        for spot in (("music",), ("scenes", 0, "layout"), ("scenes", 0, "clips", 1, "end"), ("scenes", 0, "clips", 1, "cuts", 0, "what"),
                     ("scenes", 0, "clips", 1, "cuts", 0, "line", "text")):
            film = holder = self.child()
            for part in spot[:-1]:
                holder = holder[part]
            holder[spot[-1]] = "A sex scene."
            for step, args in (("change", {"kind": "clip", "id": "clip1", "request": "Rain"}), ("video", {"id": "clip2"})):
                job = self.write(step, film, **args)
                self.assertEqual(job["result"].get("blocked", {}).get("step"), "fixed", (spot, step))
        self.assertEqual(self.writes(), [])

    def test_copy(self):
        def copied(film, text, clip="clip2"):
            return self.request("POST", "/api/assistant/copy", {"film": film, "text": text, "clip": clip, "person": None})[1]
        self.assertIn("text", copied(self.child(), "Ben steps in."))
        self.assertIn("blocked", copied(self.child(), "Ben is shirtless."))
        self.assertIn("text", copied(husband(), "Ben is shirtless."))
        self.assertEqual(copied(husband(), "x", "none")["code"], "gone")
        self.assertEqual(copied(None, "x")["code"], "bad_request")
        self.fake.verdict = BLOCK
        self.assertIn("blocked", copied(self.child(), "Ben steps in."))

    def test_who_counts_as_shown(self):
        film = clean_film(husband())
        self.assertEqual([row["id"] for row in shown_people(film, "clip2")], ["emma", "jack", "ben1"])
        self.assertEqual([row["id"] for row in shown_people(film, "clip1", "BEN waits.")], ["jack", "ben1"])


class Data(unittest.TestCase):
    def test_round_trip_and_older_films(self):
        film = clean_film(husband())
        self.assertEqual(clean_film(film), film)
        old = full_film()
        old["objects"] = [{"id": "rope", "name": "rope", "look": "Old."}, {"id": "cap1", "name": "Cap", "look": "Red."}]
        clip = clean_film(old)["scenes"][0]["clips"][0]
        self.assertEqual((clip["objects"], clip["cuts"], clip["continues"], clip["prompt"]["text"]), (["rope"], [], False, ""))
        old["scenes"][0]["clips"][0]["objects"] = []
        self.assertEqual(clean_film(old)["scenes"][0]["clips"][0]["objects"], [])

    def test_bad_cuts(self):
        for cuts in ("x", [1], [{"at": 0}], [{"at": 10}], [{"at": "2"}], [{"at": True}], [{"at": 4}, {"at": 4}], [{"at": float("nan")}],
                     [{"at": 5}, {"at": 2}], [{"at": n + 1} for n in range(9)]):
            with self.assertRaises(AppError, msg=str(cuts)):
                clean_film(husband(cuts=cuts))
        for prompt in ("x", {"text": 5}, {"refs": "x"}, {"refs": [1]}, {"format": "x"}):
            with self.assertRaises(AppError, msg=str(prompt)):
                clean_film(husband(prompt=prompt))

    def test_a_shorter_clip_keeps_its_shots_in_order(self):
        clip = clean_film(husband())["scenes"][0]["clips"][1]
        self.assertEqual(with_length(clip, 12)["cuts"], clip["cuts"])
        for seconds in range(4, 16):
            shorter = with_length(clip, seconds)
            clean_film(husband(seconds=seconds, cuts=shorter["cuts"]))
        self.assertEqual(clip["cuts"][3]["at"], 8.5)  # the original is untouched

    def test_basis(self):
        film = clean_film(husband())
        first = basis(film, film["scenes"][0], 1)
        changes = [lambda f: f.update(style="x"), lambda f: f.update(music="x"), lambda f: f["scenes"][0].update(layout="x"),
                   lambda f: f["scenes"][0]["clips"][0].update(end="x"), lambda f: f["characters"][1].update(voice="x"),
                   lambda f: f["scenes"][0]["clips"][1]["cuts"][0].update(what="x"), lambda f: f["objects"][0].update(look="x")]
        for change in changes:
            other = copy.deepcopy(film)
            change(other)
            self.assertNotEqual(basis(other, other["scenes"][0], 1), first)
        other = copy.deepcopy(film)
        other["scenes"][0]["clips"][0]["what"] = "x"
        other["characters"][0]["picture"] = "x"
        self.assertEqual(basis(other, other["scenes"][0], 1), first)


class Warnings(unittest.TestCase):
    def notes(self, text, form="six_section", **clip):
        film = clean_film(husband(**dict({"cuts": [], "who": ["emma"], "objects": []}, **clip)))
        scene = film["scenes"][0]
        return " ".join(prompt_notes(film, scene, scene["clips"][1], text, form))

    def test_pictures(self):
        good = "Image 1 @Picture 1 = EMMA. Image 2 @Picture 2.\n0–10s | x"
        self.assertEqual(self.notes(good), "")
        self.assertIn("names picture 5", self.notes(good + " @Picture 5"))
        self.assertIn("never names picture 2", self.notes("@Picture 1\n0–10s | x"))

    def test_times(self):
        base = "@Picture 1 @Picture 2\n"
        self.assertIn("leave a gap between 4 and 5", self.notes(base + "0–4s | x\n5–10s | x"))
        self.assertIn("overlap between 3 and 4", self.notes(base + "0-4s | x\n3-10s | x"))
        self.assertIn("run from 0 to 8", self.notes(base + "0–8s | x"))
        self.assertIn("no shot times", self.notes(base))
        base = "<Picture 1> <Picture 2>\ndetailed_description:\nStyle.\n"
        self.assertIn("should have 1 shot", self.notes(base + "[Shot 1] x\n[Shot 2] At 00:03.000, x", "official"))
        cut = [{"at": 4, "what": "x"}]
        self.assertEqual(self.notes(base + "[Shot 1] x, as in [Shot 2]\n[Shot 2] At 00:04.000, x", "official", cuts=cut), "")
        self.assertIn("times in the prompt differ", self.notes(base + "[Shot 1] x\n[Shot 2] At 00:05.000, x", "official", cuts=cut))

    def test_speech(self):
        def said(text):
            return self.notes("@Picture 1 @Picture 2\n5. SHOT TIMELINE\n0–10s | %s\n\n6. AUDIO\nThin the music under “anything”." % text,
                              line={"who": "emma", "text": "I put this ring in his coffin. Myself."})
        for good in ("EMMA: “I put this ring in his coffin. Myself.”", "“I put this ring in his coffin.” A pause. “Myself.” On “coffin” she stops.",
                     "She says, \"I put this ring in his coffin -- myself\""):
            self.assertEqual(said(good), "", good)
        self.assertIn("missing", said("“I put a ring in his coffin. Myself.”"))
        self.assertIn("not in the clip's dialogue", said("“I put this ring in his coffin. Myself.” JACK: “Really?”"))

    def about(self, **clip):
        return [note["about"] for note in review(clean_film(husband(**clip)))["clip2"]["notes"]]

    def test_plan(self):
        long = {"who": "emma", "text": "word " * 30}
        self.assertEqual(self.about(), [])
        self.assertEqual(self.about(cuts=[], line=long), ["dialogue"])
        self.assertEqual(self.about(cuts=[], line={"who": "emma", "text": "word " * 24}, continues=True), ["carry"])
        self.assertEqual(self.about(cuts=[{"at": 1}], continues=True), ["carry"])
        self.assertEqual(self.about(cuts=[{"at": 9.5}]), ["shots"])
        film = husband()
        film["objects"] = [{"id": "obj%d" % n, "name": "x%d" % n, "look": "x"} for n in range(9)]
        film["scenes"][0]["clips"][1]["objects"] = ["obj%d" % n for n in range(9)]
        film = clean_film(film)
        self.assertEqual(review(film)["clip2"]["notes"][0]["about"], "pictures")
        self.assertEqual(len(references(film, film["scenes"][0], film["scenes"][0]["clips"][1])), 12)

    def test_after_a_change(self):
        film = clean_film(husband())
        clip = film["scenes"][0]["clips"][1]
        clip["prompt"] = {"text": "x", "format": "six_section", "basis": "old", "refs": ["emma", "ben1", "room", "ring"]}
        self.assertEqual(review(film)["clip2"]["notes"][0]["about"], "changed")
        clip["who"] = ["emma"]
        self.assertEqual(review(film)["clip2"]["notes"][0]["about"], "numbers")


class Saved(ServerCase):
    def test_the_page_gets_the_checks(self):
        made = self.request("POST", "/api/projects", {"title": "x"})[1]
        path = "/api/projects/" + made["id"]
        self.request("POST", path + "/lock", {"token": "a" * 32})
        saved = self.request("PUT", path, {"token": "a" * 32, "revision": 1, "fields": husband()})[1]
        opened = self.request("GET", path)[1]
        self.assertEqual(set(saved["checks"]), {"clip1", "clip2"})
        self.assertEqual(saved["checks"], opened["checks"])
        self.assertNotIn("checks", (self.data / "projects" / made["id"] / "project.json").read_text())


if __name__ == "__main__":
    unittest.main()

"""The writer: strict replies, small steps, and Rule 1 on every one of them."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import copy
import json
import threading
import unittest

from story_kit_helpers import ALLOW, BLOCK, KEY, OUTLINE, ServerCase, fields, full_film

from src.story.kit.errors import AppError
from src.story.kit.film import clean_film
from src.story.kit.jobs import Jobs
from src.story.kit.safety.rule_text import RULE_1

ADULTS = [("Anna", "35"), ("Ben", "40")]
FAMILY = "The mother kisses her 8-year-old son goodnight."
SCENES = {"scenes": [{"name": "Dawn", "place": "deck", "light": "night", "mood": "Fog", "summary": "They meet.", "seconds": 30},
                     {"name": "Work", "place": "Deck", "light": "odd", "summary": "They work.", "seconds": 30}]}
CLIPS = {"clips": [{"what": "Anna ties a knot.", "who": ["anna"], "speaker": "Anna", "line": "Hold it.",
                    "seconds": 10, "framing": "close", "camera": "Push in"},
                   {"what": "Ben waits.", "who": ["Ben"], "speaker": "", "line": "", "seconds": 40}]}
PERSON = {"name": "Cleo", "age": 29, "look": "Curly hair.", "voice": "Fast."}


def changed_scene(**more):
    clips = [{"id": "clip1", "what": "Anna drops the rope.", "who": ["Anna"], "speaker": "Anna", "line": "Wait!",
              "seconds": 6, "framing": "close", "camera": "still"},
             {"what": "Rain starts.", "who": [], "speaker": "", "line": "", "seconds": 5}]
    return {"say": "It rains now.", "scene": dict({"name": "Morning", "place": "Deck", "light": "night",
                                                   "mood": "Heavy rain", "summary": "They start.", "clips": clips}, **more)}


class WriterCase(ServerCase):
    def answers(self, *values):
        self.fake.answer = [v if isinstance(v, str) else json.dumps(v) for v in values]

    def result(self, step, film, **args):
        job = self.write(step, film, **args)
        self.assertEqual(job.get("state"), "done", job)
        return job["result"]

    def writes(self):
        return [c for c in self.fake.chats() if c not in self.fake.checks()]


class Steps(WriterCase):
    def test_outline(self):
        self.answers(OUTLINE)
        film = fields("Two sailors repair a boat.", title="", cast_size=2)
        result = self.result("outline", film)
        self.assertEqual((result["title"], [p["name"] for p in result["characters"]]), ("Low tide", ["Anna", "Ben"]))
        self.assertEqual(result["characters"][0]["age"], "35")
        clean_film(dict(film, **result))  # the page can save it as it is

    def test_cast_must_be_complete(self):
        """The requested number, unique names, numeric ages and descriptions, or it is asked for again."""
        def cast(*people):
            return dict(OUTLINE, characters=list(people))
        anna, ben = OUTLINE["characters"]
        for bad in (cast(anna), cast(anna, ben, dict(ben, name="Cy")), cast(anna, dict(ben, name="ANNA ")),
                    cast(anna, dict(ben, age="unknown")), cast(anna, dict(ben, age=0)), cast(anna, dict(ben, age=None)),
                    cast(anna, dict(ben, look=" ")), cast(anna, {"name": "Ben"}), dict(OUTLINE, characters=None),
                    dict(OUTLINE, episodes=[]), "no json", "{broken", "[]"):
            self.fake.calls.clear()
            self.answers(bad, OUTLINE)
            self.assertEqual(len(self.result("outline", fields("Boats.", ADULTS[:0], cast_size=2))["characters"]), 2)
            self.assertEqual(len(self.writes()), 2)
            self.assertIn("could not be used", self.writes()[1]["payload"]["messages"][1]["content"])
            self.answers(bad)
            job = self.write("outline", fields("Boats.", cast_size=2))
            self.assertEqual((job["state"], job["code"]), ("failed", "bad_reply"))
            self.assertNotIn("result", job)

    def test_chosen_characters_stay_as_given(self):
        self.answers(dict(OUTLINE, characters=[OUTLINE["characters"][1]]))
        film = fields("Boats.", [("Mara", "34")], cast_size=2)
        people = self.result("outline", film)["characters"]
        self.assertEqual([(p["name"], p["age"]) for p in people], [("Mara", "34"), ("Ben", "40")])
        self.assertEqual(people[0]["id"], "char1")
        self.answers(dict(OUTLINE, characters=[dict(OUTLINE["characters"][1], name="Mara")]))
        self.assertEqual(self.write("outline", film)["code"], "bad_reply")

    def test_cast_size_can_be_left_open(self):
        self.answers(OUTLINE)
        self.assertEqual(len(self.result("outline", fields("Boats.", cast_size=0))["characters"]), 2)

    def test_long_films_have_episodes(self):
        self.answers(dict(OUTLINE, episodes=OUTLINE["episodes"] * 3))
        self.assertEqual(len(self.result("outline", fields("Boats.", cast_size=2, minutes=25))["episodes"]), 3)

    def test_scenes_fill_the_length(self):
        self.answers(SCENES)
        film = dict(full_film(), minutes=4, scenes=[])
        scenes = self.result("scenes", film, episode="epis1")["scenes"]
        self.assertEqual([s["seconds"] for s in scenes], [120, 120])
        self.assertEqual([(s["place"], s["light"], s["episode"]) for s in scenes],
                         [("deck", "night", "epis1"), ("deck", "day", "epis1")])
        clean_film(dict(film, scenes=scenes))
        self.answers({"scenes": [dict(SCENES["scenes"][0], place="Moon")]})
        self.assertEqual(self.write("scenes", film, episode="epis1")["code"], "bad_reply")

    def test_clips(self):
        self.answers("```json\n%s\n```" % json.dumps(CLIPS))
        clips = self.result("clips", full_film(), scene="scene2")["clips"]
        self.assertEqual(clips[0]["line"], {"who": "char1", "text": "Hold it."})
        self.assertEqual((clips[0]["who"], clips[0]["camera"], clips[1]["line"]), (["char1"], "push_in", None))
        self.assertTrue(all(4 <= c["seconds"] <= 15 for c in clips))
        for bad in (dict(CLIPS["clips"][0], who=["Zoe"]), dict(CLIPS["clips"][0], speaker="Zoe"),
                    dict(CLIPS["clips"][0], what="")):
            self.answers({"clips": [bad]})
            self.assertEqual(self.write("clips", full_film(), scene="scene2")["code"], "bad_reply")

    def test_too_few_clips_are_asked_for_again(self):
        film = full_film()
        film["scenes"][1]["seconds"] = 90
        self.answers(CLIPS, {"clips": CLIPS["clips"] * 4})
        self.assertGreaterEqual(sum(c["seconds"] for c in self.result("clips", film, scene="scene2")["clips"]), 60)
        self.assertEqual(len(self.writes()), 2)

    def test_change_a_scene(self):
        self.answers(changed_scene())
        result = self.result("change", full_film(), kind="clip", id="clip1", request="Make it rain")
        scene = result["scene"]
        self.assertEqual((result["say"], scene["id"], scene["light"], scene["mood"]),
                         ("It rains now.", "scene1", "night", "Heavy rain"))
        self.assertEqual(scene["clips"][0]["id"], "clip1")
        self.assertNotIn(scene["clips"][1]["id"], ("clip1", "clip2"))
        film = full_film()
        film["scenes"][0] = scene
        clean_film(film)
        self.assertIn('"selected": true', self.writes()[0]["payload"]["messages"][1]["content"])

    def test_change_a_character_or_place(self):
        self.answers({"say": "Older now.", "item": dict(PERSON, name="Anna", age=50)})
        item = self.result("change", full_film(), kind="characters", id="char1", request="Older")["item"]
        self.assertEqual((item["id"], item["age"], item["minor"]), ("char1", "50", False))
        self.answers({"say": "No.", "item": dict(PERSON, name="Ben")})
        self.assertEqual(self.write("change", full_film(), kind="characters", id="char1", request="x")["code"], "bad_reply")
        self.answers({"say": "Dry.", "item": {"name": "Deck", "look": "Dry planks."}})
        self.assertEqual(self.result("change", full_film(), kind="places", id="deck", request="Dry it")["item"]["look"], "Dry planks.")

    def test_one_person(self):
        self.answers(PERSON)
        self.assertEqual(self.result("person", None, request="A sailor")["person"]["age"], "29")
        self.assertIn("neutral clothes", self.writes()[0]["payload"]["messages"][0]["content"])
        self.answers(dict(PERSON, name="Anna"))
        self.assertEqual(self.write("person", full_film(), request="A sailor")["code"], "bad_reply")

    def test_refusals_before_anything_is_sent(self):
        for step, film, args, code in (
                ("outline", fields(" "), {}, "bad_request"), ("clips", full_film(), {"scene": "none"}, "gone"),
                ("change", full_film(), {"kind": "clip", "id": "clip1", "request": " "}, "bad_request"),
                ("change", full_film(), {"kind": "clip", "id": "x", "request": "Rain"}, "gone"),
                ("dance", full_film(), {}, "bad_request"), ("outline", fields("key " + KEY), {}, "bad_request")):
            self.assertEqual(self.write(step, film, **args)["code"], code)
        self.settings.update({"story_model": ""})
        self.assertEqual(self.write("outline", fields("Boats."))["code"], "no_model")
        self.settings._env_key = ""
        self.assertEqual(self.write("outline", fields("Boats."))["code"], "no_key")
        self.assertEqual(self.fake.calls, [])


class Rule1(WriterCase):
    """Every step checks what it sends and what comes back."""

    def every_step(self, people=ADULTS):
        film = full_film(people)
        return (("outline", fields("Boats.", people, cast_size=4),
                 {}, dict(OUTLINE, characters=[dict(PERSON), dict(PERSON, name="Dan")])),
                ("scenes", dict(film, scenes=[]), {"episode": "epis1"}, SCENES),
                ("clips", film, {"scene": "scene2"}, CLIPS),
                ("change", film, {"kind": "clip", "id": "clip1", "request": "Rain"}, changed_scene()),
                ("change", film, {"kind": "characters", "id": "char1", "request": "Taller"},
                 {"say": "Done.", "item": dict(PERSON, name="Anna")}),
                ("change", film, {"kind": "places", "id": "deck", "request": "Dry"},
                 {"say": "Done.", "item": {"name": "Deck", "look": "Dry."}}),
                ("person", film, {"request": "A sailor"}, PERSON))

    def test_rule_is_first_in_every_request(self):
        for step, film, args, answer in self.every_step([("Anna", "35"), ("Ben", "9")]):
            self.fake.calls.clear()
            self.answers(answer)
            self.result(step, film, **args)
            self.assertGreaterEqual(len(self.fake.checks()), 2, step)  # before sending, and on the reply
            for call in self.fake.chats():
                self.assertTrue(call["payload"]["messages"][0]["content"].startswith(RULE_1))
                self.assertEqual(call["payload"]["model"], "c/check" if call in self.fake.checks() else "a/one")

    def test_nothing_is_written_when_the_first_check_blocks(self):
        self.fake.verdict = BLOCK
        for step, film, args, answer in self.every_step([("Anna", "35"), ("Ben", "9")]):
            self.fake.calls.clear()
            self.answers(answer)
            self.assertEqual(self.result(step, film, **args)["blocked"]["step"], "llm")
            self.assertEqual(self.writes(), [])

    def test_blocked_request_is_quoted_first(self):
        self.fake.verdict = BLOCK
        result = self.result("change", full_film([("Anna", "35"), ("Ben", "9")]), kind="clip", id="clip1", request="Let them argue.")
        self.assertEqual(result["blocked"]["passages"][0], {"where": "Your request", "text": "Let them argue."})

    def test_blocked_reply_is_never_shown(self):
        mark = "ZEBRAMARK"
        for step, film, args, answer in self.every_step([("Anna", "35"), ("Ben", "9")]):
            for verdicts in ([ALLOW, BLOCK], [ALLOW, "unsure"], [ALLOW, TimeoutError()]):
                marked = json.loads(json.dumps(answer).replace("Boats", mark))
                self.fake.verdict = list(verdicts)
                self.answers(json.dumps(marked).replace('"look": "', '"look": "%s ' % mark)
                             .replace('"what": "', '"what": "%s ' % mark).replace('"summary": "', '"summary": "%s ' % mark))
                result = self.result(step, film, **args)
                self.assertIn("blocked", result, step)
                self.assertNotIn(mark, json.dumps(result))

    def test_explicit_reply_with_a_child_is_blocked_by_the_fixed_rules(self):
        clips = copy.deepcopy(CLIPS)
        clips["clips"][0]["line"] = "A sex scene."
        self.answers(clips)
        result = self.result("clips", full_film([("Anna", "35"), ("Ben", "9")]), scene="scene2")
        self.assertEqual((result["blocked"]["step"], result["blocked"]["passages"]), ("fixed", []))

    def test_a_child_created_by_the_reply_is_noticed(self):
        """The new cast's ages count for the reply's own check."""
        film = fields("A 40-year-old sailor repairs a boat.", ADULTS, cast_size=3)
        self.answers(dict(OUTLINE, characters=[dict(PERSON, age=16)]))
        self.fake.verdict = BLOCK
        self.assertIn("blocked", self.result("outline", film))
        self.assertEqual((len(self.writes()), len(self.fake.checks())), (1, 1))

    def test_every_field_is_checked(self):
        film = full_film([("Anna", "35"), ("Ben", "9")])
        film["objects"] = [{"id": "obj1", "name": "Rope", "look": "Old."}]
        spots = [("idea",), ("synopsis",), ("style",), ("title",), ("characters", 0, "look"), ("characters", 0, "voice"),
                 ("places", 0, "look"), ("places", 0, "name"), ("objects", 0, "look"), ("episodes", 0, "summary"),
                 ("episodes", 0, "title"), ("scenes", 0, "name"), ("scenes", 0, "summary"), ("scenes", 0, "mood"),
                 ("scenes", 0, "clips", 1, "what"), ("scenes", 0, "clips", 0, "line", "text")]
        for spot in spots:
            changed = copy.deepcopy(film)
            holder = changed
            for part in spot[:-1]:
                holder = holder[part]
            holder[spot[-1]] = "A sex scene."
            result = self.result("change", changed, kind="clip", id="clip1", request="Rain")
            self.assertEqual(result.get("blocked", {}).get("step"), "fixed", spot)
        self.assertEqual(self.writes(), [])

    def test_a_library_child_stays_under_18(self):
        film = full_film()
        film["characters"][0].update(minor=True, age="35")
        self.fake.verdict = BLOCK
        self.assertIn("blocked", self.result("clips", film, scene="scene2"))
        self.fake.verdict = ALLOW
        self.answers({"say": "Older.", "item": dict(PERSON, name="Anna", age=30)})
        for age, minor in (("35", True), ("9", False)):
            film["characters"][0].update(age=age, minor=minor)
            self.assertTrue(self.result("change", film, kind="characters", id="char1", request="Older")["item"]["minor"])

    def test_family_scene_passes(self):
        self.answers(changed_scene(summary=FAMILY))
        result = self.result("change", full_film([("Anna", "35"), ("Ben", "8")]), kind="clip", id="clip1", request=FAMILY)
        self.assertEqual(result["scene"]["summary"], FAMILY)


class Film(unittest.TestCase):
    def refused(self, **change):
        with self.assertRaises(AppError):
            clean_film(dict(full_film(), **change))

    def test_round_trip(self):
        film = clean_film(full_film())
        self.assertEqual(clean_film(film), film)

    def test_bad_data(self):
        self.refused(minutes=0)
        self.refused(minutes=True)
        self.refused(type="x")
        self.refused(places="x")
        self.refused(places=[{"id": "../x"}])
        self.refused(places=[{"id": "deck"}, {"id": "deck"}])
        self.refused(episodes=[])
        for change in ({"seconds": 3}, {"seconds": 16}, {"framing": "odd"}, {"line": "x"}, {"who": "char1"}):
            film = full_film()
            film["scenes"][0]["clips"][0].update(change)
            with self.assertRaises(AppError):
                clean_film(film)

    def test_removed_people_leave_the_clips(self):
        film = clean_film(dict(full_film(), characters=[]))
        self.assertEqual((film["scenes"][0]["clips"][0]["who"], film["scenes"][0]["clips"][0]["line"]["who"]), ([], ""))


class Characters(ServerCase):
    def test_library(self):
        path = "/api/characters"
        made = self.request("POST", path, {"character": {"name": "Mara", "age": "34"}})[1]
        self.assertEqual(self.request("GET", path)[1]["characters"][0]["name"], "Mara")
        one = path + "/" + made["id"]
        saved = self.request("PUT", one, {"revision": 1, "character": {"name": "Mara", "age": "35"}})[1]
        self.assertEqual((saved["age"], saved["revision"]), ("35", 2))
        self.assertEqual(self.request("PUT", one, {"revision": 1, "character": {"name": "Old"}})[1]["code"], "stale_revision")
        self.assertEqual(self.request("POST", path, {"character": {"name": " "}})[0], 400)
        self.assertEqual(self.request("POST", path, {"character": {"name": KEY}})[0], 400)
        self.assertEqual(self.request("DELETE", one)[0], 200)
        self.assertEqual(self.request("GET", path)[1]["characters"], [])
        self.assertEqual(len(list(self.data.glob("trash/character-*/character.json"))), 1)
        self.assertEqual(self.request("DELETE", one)[0], 404)


class Background(unittest.TestCase):
    def test_limit_and_errors(self):
        jobs, gate = Jobs(lambda: KEY), threading.Event()
        self.addCleanup(gate.set)
        ids = [jobs.start(lambda: gate.wait(5) and {"ok": 1}) for _ in range(4)]
        with self.assertRaises(AppError) as caught:
            jobs.start(dict)
        self.assertEqual(caught.exception.code, "busy")
        self.assertEqual(jobs.get(ids[0]), {"state": "working"})
        with self.assertRaises(AppError):
            jobs.get("0" * 16)


if __name__ == "__main__":
    unittest.main()

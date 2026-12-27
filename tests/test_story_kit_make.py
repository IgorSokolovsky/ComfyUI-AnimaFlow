"""The user's workflows and one-click pictures: storage, Rule 1 before anything, and whose picture it is."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from story_kit_graphs import h3_image, node, qwen_edit, z_image
from story_kit_helpers import BLOCK, KEY, ServerCase, fields, full_film

from src.story import kit_api
from src.story.kit import make, routes
from src.story.kit.workflows import MAX_PROMPT_BYTES

TOKEN = "a" * 32
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16 + b"IEND\xaeB`\x82"
GRAPHS = {"picture": z_image, "edit": qwen_edit, "sheet": h3_image}


class WorkflowCase(ServerCase):
    def setUp(self):
        super().setUp()
        self.input = Path(tempfile.mkdtemp(prefix="storykit-input-"))
        self.addCleanup(shutil.rmtree, str(self.input), ignore_errors=True)
        self.settings.update({"input_dir": str(self.input)})
        self.file = self.data / "workflows.json"

    def choose(self, job, source="stored", graph=None, **more):
        body = dict({"source": source, "name": "Mine", "path": "story/mine.json",
                     "prompt": graph or GRAPHS[job]()}, **more)
        return self.request("PUT", "/api/workflows/" + job, body)

    def listing(self):
        return self.request("GET", "/api/workflows")[1]


class Storage(WorkflowCase):
    def test_save_replace_read_delete(self):
        self.assertEqual(self.listing(), {"workflows": {"picture": None, "edit": None, "sheet": None, "video": None}, "problem": ""})
        status, answer, _ = self.choose("picture")
        self.assertEqual((status, answer["problem"]), (200, ""), answer)
        self.assertTrue(answer["notes"])
        entry = answer["workflows"]["picture"]
        self.assertEqual((sorted(entry), entry["source"], entry["name"], entry["path"]),
                         (["at", "name", "path", "source"], "stored", "Mine", ""))
        self.assertEqual(self.request("GET", "/api/workflows/picture/prompt")[1], {"prompt": z_image()})

        answer = self.choose("picture", "saved", name="Other")[1]
        self.assertEqual(answer["workflows"]["picture"]["path"], "story/mine.json")
        self.assertNotIn("user positive", self.file.read_text())  # a saved file is not copied
        self.assertEqual(self.request("GET", "/api/workflows/picture/prompt")[0], 404)
        self.assertEqual(self.request("GET", "/api/workflows/edit/prompt")[0], 404)

        self.choose("edit")
        answer = self.request("DELETE", "/api/workflows/picture")[1]
        self.assertIsNone(answer["workflows"]["picture"])
        self.assertEqual(answer["workflows"]["edit"]["source"], "stored")
        self.assertEqual(self.request("DELETE", "/api/workflows/picture")[0], 200)
        self.assertEqual(self.choose("sound", graph=z_image())[0], 404)

    def test_a_damaged_file_is_reported_and_left(self):
        for junk in (b"{oops", b"[]", b'{"schema_version":1,"workflows":5}',
                     b'{"schema_version":1,"workflows":{"picture":{"source":"stored"}}}'):
            self.file.write_bytes(junk)
            self.assertTrue(self.listing()["problem"], junk)
            self.assertEqual(self.choose("picture")[1]["code"], "corrupt_file")
            self.assertEqual(self.request("DELETE", "/api/workflows/picture")[1]["code"], "corrupt_file")
            self.assertEqual(self.file.read_bytes(), junk)

    def test_paths(self):
        for path in ("../x.json", "a/../../x.json", "/x.json", "a\\x.json", "C:/x.json", "a//x.json", "./x.json",
                     "x.txt", "", None, 5, "a\x00.json"):
            self.assertEqual(self.choose("picture", "saved", path=path)[0], 400, path)
        self.assertFalse(self.file.exists())

    def test_too_large(self):
        graph = z_image()
        graph["5"]["inputs"]["text"] = "x" * MAX_PROMPT_BYTES
        self.assertEqual(self.choose("picture", graph=graph)[0], 413)
        self.assertEqual(self.choose("picture", graph=graph, name="n" * (6 * 1024 * 1024))[0], 413)
        self.assertFalse(self.file.exists())

    def test_a_trial_fill_refuses(self):
        for job, graph, word in (("edit", z_image(), "no picture"), ("sheet", z_image(), "no picture"),
                                 ("picture", {"1": node("Nothing")}, "sampler")):
            status, body, _ = self.choose(job, graph=graph)
            self.assertEqual((status, body["code"]), (400, "bad_workflow"))
            self.assertIn(word, body["error"])
        self.assertEqual(self.choose("picture", source="web")[0], 400)
        self.assertEqual(self.choose("picture", name=" ")[0], 400)
        self.assertFalse(self.file.exists())

    def test_the_key_is_not_kept(self):
        graph = z_image()
        graph["5"]["inputs"]["text"] = KEY
        self.assertEqual(self.choose("picture", graph=graph)[0], 400)
        self.assertFalse(self.file.exists())


class MakeCase(WorkflowCase):
    def setUp(self):
        super().setUp()
        for job in GRAPHS:
            self.assertEqual(self.choose(job)[0], 200)
        self.project = self.request("POST", "/api/projects", {"title": "x"})[1]["id"]
        self.request("POST", "/api/projects/%s/lock" % self.project, {"token": TOKEN})

    def upload(self, url):
        return self.request("POST", url + "/upload", raw=PNG,
                            headers={"X-Story-Studio": "1", "X-Story-Studio-Token": TOKEN})[1]["id"]

    def film(self, people=(("Anna", "35"), ("Tim", "8"))):
        film = full_film(people)
        film["title"] = "Low Tide!"
        for row in film["characters"]:
            picture = self.upload("/api/projects/%s/pictures" % self.project)
            row["pictures"] = [{"id": picture, "kind": "main"}]
        return film

    def image(self, row):
        return {"owner": "projects", "id": self.project, "picture": row["pictures"][0]["id"]}

    def make(self, film, want="main", text="A calm portrait.", item="char1", kind="characters", **more):
        body = dict({"film": film, "kind": kind, "id": item, "want": want, "text": text, "seed": 5}, **more)
        if film and kind == "characters":
            body.setdefault("image", self.image(next(r for r in film["characters"] if r["id"] == item)))
        return self.request("POST", "/api/make", body)

    def sent(self):
        return sorted(path.name for path in self.input.iterdir())


class Make(MakeCase):
    def test_every_want(self):
        film = self.film()
        for want, job, save in (("main", "picture", "anna-main"), ("fit", "edit", "anna-fit"),
                                ("face", "edit", "anna-face"), ("sheet", "sheet", "anna-sheet")):
            status, answer, _ = self.make(film, want)
            self.assertEqual((status, answer["job"]), (200, job), answer)
            values = [v for n in answer["prompt"].values() for v in n["inputs"].values()]
            self.assertIn("A calm portrait.", values)
            self.assertIn("StoryStudio/low-tide/" + save, values)
            self.assertEqual(any(v in self.sent() for v in values if isinstance(v, str)), job != "picture")
        self.assertEqual(len(self.sent()), 1)

    def test_places_and_objects_take_their_shape(self):
        film = self.film()
        film["shape"] = "phone"
        film["objects"] = [{"id": "rope", "name": "", "look": "Old."}]
        for kind, item, ratio, save in (("places", "deck", 9 / 16, "deck-main"), ("objects", "rope", 1, "picture-main")):
            answer = self.make(film, item=item, kind=kind)[1]
            latent = next(n["inputs"] for n in answer["prompt"].values() if n["class_type"] == "EmptySD3LatentImage")
            self.assertAlmostEqual(latent["width"] / latent["height"], ratio, delta=.03)
            self.assertIn("StoryStudio/low-tide/" + save, json.dumps(answer["prompt"]))
        for bad in ({"want": "sheet"}, {"want": "fit"}, {"want": "x"}, {"item": "gone"}):
            self.assertGreaterEqual(self.make(film, **dict({"item": "deck", "kind": "places"}, **bad))[0], 400, bad)

    def test_a_saved_workflow_is_sent_each_time(self):
        self.choose("picture", "saved")
        film = self.film()
        self.assertEqual(self.make(film)[0], 400)
        graph = z_image()
        graph["8"]["inputs"]["sampler_name"] = "fresh"
        answer = self.make(film, prompt=graph)[1]
        self.assertEqual(answer["prompt"]["8"]["inputs"]["sampler_name"], "fresh")
        answer = self.make(film, prompt={"1": node("Nothing")})[1]
        self.assertEqual(answer["code"], "bad_workflow")
        self.choose("picture")
        self.assertNotIn("sampler_name", self.make(film, prompt=graph)[1]["prompt"]["8"]["inputs"])

    def test_no_workflow(self):
        self.request("DELETE", "/api/workflows/sheet")
        status, body, _ = self.make(self.film(), "sheet")
        self.assertEqual((status, body["code"]), (400, "no_workflow"))
        self.assertIn("character sheets", body["error"])

    def assertBlocked(self, result):
        status, answer, _ = result
        self.assertEqual((status, list(answer)), (200, ["blocked"]), answer)

    def test_rule_1_comes_before_anything_is_copied_or_filled(self):
        film = self.film()
        with mock.patch.object(make, "fill_job") as fill:
            for want in ("main", "fit", "face", "sheet"):
                for word in ("nude", "shirtless", "in underwear"):
                    self.assertBlocked(self.make(film, want, "An 8-year-old, %s." % word, "char2"))
            self.fake.verdict = BLOCK
            self.assertBlocked(self.make(film, "fit", "An 8-year-old boy in a coat.", "char2"))
        self.assertEqual((fill.call_count, self.sent()), (0, []))

    def test_a_marked_minor_and_a_missing_age(self):
        for change in ({"minor": True}, {"age": ""}):
            film = self.film((("Anna", "35"), ("Ben", "40")))
            film["characters"][0].update(change)
            for want in ("main", "fit", "face", "sheet"):
                self.assertBlocked(self.make(film, want, "A shirtless portrait."))
        self.assertEqual(self.sent(), [])

    def test_the_person_comes_from_the_film(self):
        film = self.film()
        adult = {"name": "Tim", "age": "40"}
        self.assertBlocked(self.make(film, "main", "A shirtless portrait.", "char2", person=adult))
        self.assertIn("prompt", self.make(film, "main", "A shirtless boxer.", "char1", person={"age": "8"})[1])

    def test_only_the_items_own_picture(self):
        film = self.film((("Anna", "35"), ("Ben", "40")))
        own = self.image(film["characters"][0])
        other = self.image(film["characters"][1])
        unlisted = dict(own, picture=self.upload("/api/projects/%s/pictures" % self.project))
        for image in (other, unlisted, dict(own, owner="characters"), dict(own, picture="../x"), None, "x"):
            self.assertEqual(self.make(film, "fit", image=image)[0], 400, image)
        self.assertEqual(self.make(film, "fit", image=dict(own, id="0" * 16))[0], 404)
        self.assertEqual(self.sent(), [])

    def test_bad_requests(self):
        film = self.film()
        for more in ({"seed": -1}, {"seed": "1"}, {"seed": 2 ** 53}, {"seed": True}, {"text": " "}, {"text": None},
                     {"text": "key " + KEY}):
            self.assertEqual(self.make(film, **more)[0], 400, more)
        self.assertEqual(self.make(None, kind="places", item="deck")[0], 400)

    def test_the_large_body_limit(self):
        for path in ("/api/make", "/api/workflows/edit"):
            method = "POST" if path.endswith("make") else "PUT"
            self.assertEqual(kit_api.body_limit(method, path), 6 * 1024 * 1024)
        big = {"film": self.film(), "kind": "characters", "id": "char1", "want": "main", "text": "A calm portrait.",
               "seed": 1, "prompt": {"pad": "x" * (3 * 1024 * 1024)}}
        self.assertEqual(self.request("POST", "/api/make", big)[0], 200)
        big["prompt"] = {"pad": "x" * (6 * 1024 * 1024)}
        self.assertEqual(self.request("POST", "/api/make", big)[0], 413)


class MyCharacters(MakeCase):
    def person(self, age="35", name="Mia Lee"):
        made = self.request("POST", "/api/characters", {"character": {"name": name, "age": age}})[1]
        picture = self.upload("/api/characters/%s/pictures" % made["id"])
        row = {"name": name, "age": age, "pictures": [{"id": picture, "kind": "main"}]}
        self.request("PUT", "/api/characters/" + made["id"], {"revision": 1, "character": row})
        return made["id"], {"owner": "characters", "id": made["id"], "picture": picture}

    def ask(self, item, person, want="sheet", text="A character sheet.", **more):
        return self.request("POST", "/api/make", dict(
            {"film": None, "kind": "characters", "id": item, "person": person, "want": want, "text": text, "seed": 1},
            **more))

    def test_picture_and_sheet(self):
        item, image = self.person()
        answer = self.ask(item, {"name": "Mia Lee", "age": "35"}, image=image)[1]
        self.assertIn("StoryStudio/mia-lee/mia-lee-sheet", json.dumps(answer))
        self.assertIn(self.sent()[0], json.dumps(answer["prompt"]))
        answer = self.ask(item, {"name": "Mia Lee", "age": "35"}, "main")[1]
        self.assertEqual(answer["job"], "picture")
        self.assertEqual(self.ask(item, {"name": "Mia", "age": "35"}, "fit", image=image)[0], 400)
        self.assertEqual(self.ask(item, None, "main")[0], 400)

    def test_someone_elses_picture(self):
        item, _ = self.person()
        _, other = self.person(name="Cleo")
        self.assertEqual(self.ask(item, {"name": "Mia", "age": "35"}, image=other)[1]["code"], "wrong_picture")
        self.assertEqual(self.sent(), [])

    def test_saved_as_a_minor_stays_one(self):
        item, image = self.person("9")
        answer = self.ask(item, {"name": "Mia", "age": "35"}, text="A shirtless sheet.", image=image)[1]
        self.assertEqual(list(answer), ["blocked"])
        self.assertEqual(self.sent(), [])


class ReferencePictures(MakeCase):
    """A picture of someone under 18 never starts an edit or sheet for an adult."""

    def assertRefused(self, result):
        self.assertEqual((result[0], result[1].get("code")), (400, "minor_picture"), result[1])

    def adult_film(self, prompt=""):
        film = self.film((("Anna", "30"), ("Ben", "40")))
        film["characters"][0]["pictures"][0]["prompt"] = prompt
        return film

    def check_all(self, film, refused=True, image=None):
        for want in ("sheet", "fit", "face"):
            result = self.make(film, want, **({"image": image} if image else {}))
            if refused:
                self.assertRefused(result)
            else:
                self.assertEqual(result[0], 200, result[1])
        if refused:
            self.assertEqual(self.sent(), [])

    def test_an_old_child_portrait_after_the_age_was_raised(self):
        for prompt in ("A 12-year-old boy in a coat.", "A child in a coat.", "Someone under 18.", "Shown as a S\u200bchoolgirl."):
            self.check_all(self.adult_film(prompt))
        film = self.adult_film("A 12-year-old boy in a coat.")
        for change in ({"age": "12"}, {"minor": True}):
            film["characters"][0].update(dict({"age": "30", "minor": False}, **change))
            self.check_all(film, refused=False)

    def test_adult_pictures_are_unaffected(self):
        for prompt in ("", "A 30-year-old woman in a grey coat."):
            self.check_all(self.adult_film(prompt), refused=False)
        self.assertEqual(self.make(self.adult_film("A child."), "main")[0], 200)

    def test_listed_by_a_minor_in_the_film(self):
        film = self.adult_film()
        film["characters"][1]["pictures"] += film["characters"][0]["pictures"]
        self.check_all(film, refused=False)
        film["characters"][1]["age"] = "9"
        self.check_all(self.shared(film))

    def shared(self, film):
        for path in self.input.iterdir():
            path.unlink()
        return film

    def test_a_marker(self):
        film = self.adult_film()
        folder = self.data / "projects" / self.project / "pictures"
        picture = film["characters"][0]["pictures"][0]["id"]
        (folder / (picture + ".minor")).write_bytes(b"")
        self.check_all(film)
        url = "/api/projects/%s/pictures/%s" % (self.project, picture)
        for end in ("", "/small"):
            self.assertEqual(self.request("GET", url + end, headers={})[0], 200)

    def take(self, url, owner, owner_id, picture, **more):
        status, added, _ = self.request("POST", url, dict(
            {"token": TOKEN, "owner": owner, "id": owner_id, "picture": picture}, **more))
        self.assertEqual(status, 200, added)
        return added["id"]

    def person(self, age):
        made = self.request("POST", "/api/characters", {"character": {"name": "Mia", "age": age}})[1]["id"]
        return made, "/api/characters/%s/pictures" % made

    def marked(self, folder, picture):
        return (self.data / folder / "pictures" / (picture + ".minor")).exists()

    def test_the_marker_travels_library_film_library_film(self):
        child, library = self.person("9")
        films = "/api/projects/%s/pictures" % self.project
        first = self.take(films, "characters", child, self.upload(library))  # no face_for
        self.assertTrue(self.marked("projects/" + self.project, first))
        adult, other = self.person("30")
        second = self.take(other, "projects", self.project, first)
        self.assertTrue(self.marked("characters/" + adult, second))
        third = self.take(films, "characters", adult, second, face_for={"age": "30"})
        self.assertTrue(self.marked("projects/" + self.project, third))
        film = self.adult_film()
        film["characters"][0]["pictures"] = [{"id": third, "kind": "main"}]
        self.check_all(film)
        answer = self.request("POST", "/api/make", {
            "film": None, "kind": "characters", "id": adult, "person": {"name": "Mia", "age": "30"}, "want": "sheet",
            "text": "A sheet.", "seed": 1, "image": {"owner": "characters", "id": adult, "picture": second}})
        self.assertEqual(answer[1]["code"], "wrong_picture")  # not listed by that character yet
        self.request("PUT", "/api/characters/" + adult, {"revision": 1, "character": {
            "name": "Mia", "age": "30", "pictures": [{"id": second, "kind": "main"}]}})
        answer = self.request("POST", "/api/make", {
            "film": None, "kind": "characters", "id": adult, "person": {"name": "Mia", "age": "30"}, "want": "sheet",
            "text": "A sheet.", "seed": 1, "image": {"owner": "characters", "id": adult, "picture": second}})
        self.assertRefused(answer)
        self.assertEqual(self.request("DELETE", "/api/characters/" + adult, {})[0], 200)

    def test_copied_from_a_film_row(self):
        film = self.film((("Anna", "9"), ("Ben", "40")))
        film["characters"][1]["pictures"][0]["prompt"] = "A 12-year-old."
        self.assertEqual(self.request("PUT", "/api/projects/" + self.project,
                                      {"token": TOKEN, "revision": 1, "fields": film})[0], 200)
        _, library = self.person("30")
        for row in film["characters"]:  # listed by a minor; made from a child's prompt
            added = self.take(library, "projects", self.project, row["pictures"][0]["id"])
            self.assertTrue(self.marked("characters/" + library.split("/")[3], added))
        plain = self.upload("/api/projects/%s/pictures" % self.project)
        added = self.take(library, "projects", self.project, plain)
        self.assertFalse(self.marked("characters/" + library.split("/")[3], added))

    def test_a_failed_fill_copies_nothing(self):
        film = self.adult_film()
        self.choose("edit", "saved")
        self.assertEqual(self.make(film, "fit", prompt=z_image())[1]["code"], "bad_workflow")
        self.assertEqual(self.sent(), [])
        answer = self.make(film, "fit", prompt=qwen_edit())[1]
        self.assertIn(self.sent()[0], json.dumps(answer["prompt"]))


class AdultWording(MakeCase):
    """"young" and "little" before an adult noun, beside an adult age, do not mean a child."""

    ALLOWED = ("An 18-year-old young woman.", "A 25-year-old young blonde woman in a grey coat.",
               "A little woman, 40 years old.", "A 70-year-old little old lady.", "A 30-year-old, two young men.",
               "A 25-year-old young woman, 85mm lens, 16:9.", "A 25-year-old young woman, 24 fps, f 1.5, twenty-five.")
    REFUSED = ("A little girl.", "An 18-year-old little girl.", "An 18-year-old young girl.", "A 25-year-old boy.",
               "A young woman.", "A little woman.", "A 16-year-old young woman.",
               "A 25-year-old young woman beside a 9-year-old.",
               "A 25-year-old young woman who looks like a child.", "A 25-year-old young woman, a schoolgirl.",
               "An 18-year-old, very young.", "A 30-year-old man with a little scar.",
               "A 25-year-old young school girl woman.", "A 25-year-old little one person.",
               "A 25-year-old, younger than the man.", "A 25-year-old young-looking woman.",
               "A 500-year-old young woman.", "A 25-year-old woman, a l1ttle girl.",
               "A young woman, seventeen, next to a 30-year-old man.", "A young woman, 17, next to a 30-year-old man.",
               "An 18-year-old young woman, sixteen really.")

    def test_wording(self):
        for prompt in self.ALLOWED:
            self.assertFalse(make.shows_child(prompt), prompt)
        for prompt in self.REFUSED:
            self.assertTrue(make.shows_child(prompt), prompt)

    def test_sheet_and_import(self):
        for prompt, allowed in (("A 25-year-old young woman.", True), ("A 25-year-old little girl.", False)):
            film = self.film((("Anna", "25"), ("Ben", "40")))
            picture = film["characters"][0]["pictures"][0]
            picture["prompt"] = prompt
            status, answer, _ = self.make(film, "sheet")
            self.assertEqual((status, answer.get("code")), (200, None) if allowed else (400, "minor_picture"), prompt)
            saved = self.request("GET", "/api/projects/" + self.project)[1]
            self.assertEqual(self.request("PUT", "/api/projects/" + self.project, {
                "token": TOKEN, "revision": saved["revision"], "fields": film})[0], 200)
            person = self.request("POST", "/api/characters", {"character": {"name": "Mia", "age": "30"}})[1]["id"]
            added = self.request("POST", "/api/characters/%s/pictures" % person, {
                "token": TOKEN, "owner": "projects", "id": self.project, "picture": picture["id"]})[1]["id"]
            marker = self.data / "characters" / person / "pictures" / (added + ".minor")
            self.assertEqual(marker.exists(), not allowed, prompt)

    def test_the_gate_for_sexual_text_is_unchanged(self):
        film = self.film((("Anna", "25"), ("Ben", "40")))
        for words in ("A 25-year-old young woman.", "A little woman, 40 years old."):
            text = words + " A sex scene."
            for answer in (self.make(film, "sheet", text)[1],
                           self.request("POST", "/api/assistant/copy", {"film": film, "text": text})[1]):
                self.assertEqual(answer["blocked"]["step"], "fixed", text)
        self.assertEqual(self.sent(), [])


class Access(MakeCase):
    ROUTES = (("GET", "/api/workflows"), ("PUT", "/api/workflows/picture"), ("DELETE", "/api/workflows/picture"),
              ("GET", "/api/workflows/picture/prompt"), ("POST", "/api/make"))

    def test_the_header_is_required(self):
        before = self.file.read_bytes()
        for method, path in self.ROUTES:
            self.assertEqual(self.request(method, path, {}, headers={})[0], 403, (method, path))
        self.assertEqual(self.file.read_bytes(), before)

    def test_only_make_turns_text_into_a_run_and_it_asks_the_gate(self):
        new = [(method, pattern.pattern) for method, pattern, handler in routes.ROUTES
               if method in ("POST", "PUT") and ("make" in pattern.pattern or "workflows" in pattern.pattern)]
        self.assertEqual(len(new), 3)  # clips/make is covered in test_story_kit_clips.py
        film = self.film()
        gate = self.context.assistant.copy
        with mock.patch.object(self.context.assistant, "copy", wraps=gate) as asked:
            self.make(film, text="A quiet face.")
            self.assertEqual(asked.call_args[0][1], "A quiet face.")
        answer = self.choose("picture", text="never used")[1]
        self.assertNotIn("never used", json.dumps(answer))


if __name__ == "__main__":
    unittest.main()

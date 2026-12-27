"""Pictures: files, the ComfyUI gallery, picture prompts, and Rule 1 on every one of those paths."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import json
import shutil
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from story_kit_helpers import BLOCK, ServerCase, fields, full_film

from src.story.kit.errors import AppError
from src.story.kit.film import clean_film
from src.story.kit.library import Library
from src.story.kit.safety.rule_text import RULE_1

TOKEN = "a" * 32
P1, P2, P3 = "1" * 16, "2" * 16, "3" * 16


def png(shade=0):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes([0, shade]))) + chunk(b"IEND", b""))


class PictureCase(ServerCase):
    def setUp(self):
        super().setUp()
        self.comfy = Path(tempfile.mkdtemp(prefix="storykit-comfy-"))
        self.addCleanup(shutil.rmtree, str(self.comfy), ignore_errors=True)
        for name in ("input", "output"):
            (self.comfy / name).mkdir()
        self.settings.update({"input_dir": str(self.comfy / "input"), "output_dir": str(self.comfy / "output")})
        self.project = self.request("POST", "/api/projects", {"title": "x"})[1]["id"]
        self.url = "/api/projects/%s/pictures" % self.project
        self.request("POST", "/api/projects/%s/lock" % self.project, {"token": TOKEN})

    def output(self, name, data=None, age=0):
        path = self.comfy / "output" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(png() if data is None else data)
        os.utime(str(path), (1700000000 - age, 1700000000 - age))

    def gallery(self, page=0):
        return self.request("GET", "/api/gallery/page/%d" % page)[1]

    def upload(self, data, token=TOKEN, url=None):
        return self.request("POST", (url or self.url) + "/upload", raw=data,
                            headers={"X-Story-Studio": "1", "X-Story-Studio-Token": token})


class Files(PictureCase):
    def test_from_the_gallery_into_the_film(self):
        self.output("a/new.png", png(7))
        picture = self.gallery()["pictures"][0]
        status, added, _ = self.request("POST", self.url, {"token": TOKEN, "gallery": picture["id"]})
        self.assertEqual(status, 200, added)
        for end in ("", "/small"):
            status, data, headers = self.request("GET", self.url + "/" + added["id"] + end, headers={})
            self.assertEqual((status, data), (200, png(7)) if not end else (status, data))
            self.assertIn(headers["Content-Type"], ("image/png", "image/jpeg"))
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertTrue((self.comfy / "output" / "a" / "new.png").is_file())  # copied, never moved

    def test_only_real_pictures(self):
        for data in (b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<html>", b"", b"GIF89a"):
            self.assertEqual(self.upload(data)[0], 415)
        self.assertEqual(self.upload(png()[:-14])[0], 400)  # still being written
        self.assertEqual(self.upload(png())[0], 200)
        self.output("fake.png", b"not a picture")
        self.assertEqual(self.request("GET", "/api/gallery/" + self.gallery()["pictures"][0]["id"])[0], 415)

    def test_adding_needs_the_lock_and_the_page(self):
        self.assertEqual(self.upload(png(), token="b" * 32)[1]["code"], "lock_lost")
        self.assertEqual(self.upload(png(), token="")[0], 400)
        self.assertEqual(self.request("POST", self.url + "/upload", raw=png(), headers={"X-Story-Studio-Token": TOKEN})[0], 403)

    def test_between_a_film_and_my_characters(self):
        person = self.request("POST", "/api/characters", {"character": {"name": "Mia", "age": "30"}})[1]
        library = "/api/characters/%s/pictures" % person["id"]
        first = self.upload(png(3), url=library)[1]["id"]
        copied = self.request("POST", self.url, {"token": TOKEN, "owner": "characters", "id": person["id"], "picture": first})[1]["id"]
        self.request("DELETE", "/api/characters/" + person["id"], {})
        self.assertEqual(self.request("GET", self.url + "/" + copied)[1], png(3))  # the film keeps its own copy
        self.assertEqual(self.request("GET", library + "/" + first)[0], 404)

    def test_the_face_of_a_minor_never_goes_to_an_adult(self):
        for age, minor, wearer, allowed in (("12", False, {"age": "40"}, False), ("", False, {"age": "40"}, False),
                                            ("30", True, {"age": "40"}, False), ("12", False, {"age": "12"}, True),
                                            ("12", False, {"age": "40", "minor": True}, True), ("30", False, {"age": "40"}, True),
                                            ("12", False, "x", True)):  # an unclear target counts as under 18
            person = self.request("POST", "/api/characters", {"character": {"name": "Mia", "age": age, "minor": minor}})[1]
            picture = self.upload(png(3), url="/api/characters/%s/pictures" % person["id"])[1]["id"]
            status, answer, _ = self.request("POST", self.url, {"token": TOKEN, "owner": "characters", "id": person["id"],
                                                                "picture": picture, "face_for": wearer})
            self.assertEqual((status, answer.get("code")), (200, None) if allowed else (400, "minor_face"), (age, minor, wearer))

    def test_sent_to_comfyui(self):
        added = self.upload(png(5))[1]["id"]
        for name in ("Zoë ../../O'Neil", None):
            sent = self.request("POST", self.url + "/" + added + "/send", {"name": name})[1]["file"]
            self.assertRegex(sent, r"^storykit-[a-z0-9-]+-[0-9a-f]{6}\.png$")
            self.assertEqual((self.comfy / "input" / sent).read_bytes(), png(5))
        self.settings.update({"input_dir": "/no/such/folder"})
        self.assertEqual(self.request("POST", self.url + "/" + added + "/send", {})[1]["code"], "no_folder")


class Gallery(PictureCase):
    def test_newest_first_in_pages(self):
        for index in range(30):
            self.output("p%02d.png" % index, age=index)
        self.output("easy_media/projects/x/frame.png")
        self.output(".hidden/x.png")
        self.output("clip.mp4")
        first, second = self.gallery(), self.gallery(1)
        self.assertEqual([p["name"] for p in first["pictures"][:2]], ["p00.png", "p01.png"])
        self.assertEqual((len(first["pictures"]), first["more"], len(second["pictures"]), second["more"]), (24, True, 6, False))

    def test_nothing_outside_the_folder(self):
        (self.comfy / "secret.png").write_bytes(png())
        os.symlink(str(self.comfy / "secret.png"), str(self.comfy / "output" / "link.png"))
        self.assertEqual(self.gallery()["pictures"], [])
        for path in ("../secret.png", "link.png", str(self.comfy / "secret.png"), "a/../../secret.png", "\x00.png", "../input"):
            self.assertEqual(self.request("GET", "/api/gallery/" + path.encode().hex())[0], 404, path)
        self.assertEqual(self.request("GET", "/api/gallery/abc")[0], 404)  # half a letter

    def test_missing_folder_is_explained(self):
        self.settings.update({"output_dir": "/no/such/folder"})
        self.assertEqual(self.request("GET", "/api/gallery/page/0")[1]["code"], "no_folder")


class SkippedFolders(PictureCase):
    def test_refused_at_any_depth(self):
        for name in ("easy_media/x.png", "a/easy_media/x.png", "story_studio/p/x.png", "a/b/story_studio/x.png"):
            self.output(name)
            self.assertEqual(self.request("GET", "/api/gallery/" + name.encode().hex())[0], 404, name)
        self.assertEqual(self.gallery()["pictures"], [])

    def test_refused_through_a_link(self):
        self.output("story_studio/x.png")
        os.symlink(str(self.comfy / "output" / "story_studio"), str(self.comfy / "output" / "alias"))
        self.assertEqual(self.request("GET", "/api/gallery/" + b"alias/x.png".hex())[0], 404)


class Data(unittest.TestCase):
    def test_clean(self):
        row = {"id": "place1", "name": "Pier", "look": "Old.", "sheet": P1, "picture": P2,
               "pictures": [{"id": P1, "kind": "main"}, {"id": P2, "kind": "origin"}, {"id": P3, "kind": "sheet"}],
               "prompts": {"main": {"text": "A pier."}, "other": {"text": "x"}}}
        place = clean_film(fields(places=[row]))["places"][0]
        self.assertEqual((place["picture"], place["sheet"]), (P2, ""))  # P1 is no sheet
        self.assertEqual(place["prompts"], {"main": {"text": "A pier.", "basis": ""}})
        self.assertEqual(clean_film(fields(places=[place]))["places"][0], place)
        for bad in ({"pictures": [{"id": "../x"}]}, {"pictures": [{"id": P1}, {"id": P1}]}, {"pictures": 5},
                    {"prompts": {"main": "x"}}, {"pictures": [{"id": P1, "kind": "x"}]}):
            with self.assertRaises(AppError):
                clean_film(fields(places=[dict(row, **bad)]))

    def test_library_from_before_pictures(self):
        folder = Path(tempfile.mkdtemp(prefix="storykit-test-"))
        self.addCleanup(shutil.rmtree, str(folder), ignore_errors=True)
        library = Library(folder)
        person = library.create({"name": "Mia", "age": "30"})
        path = folder / "characters" / person["id"] / "character.json"
        old = {k: v for k, v in person.items() if k not in ("pictures", "picture", "sheet", "prompts")}
        path.write_text(json.dumps(dict(old, schema_version=1)))
        loaded = library.load(person["id"])
        self.assertEqual((loaded["name"], loaded["pictures"], loaded["picture"]), ("Mia", [], ""))
        self.assertEqual(library.save(person["id"], 1, loaded)["schema_version"], 2)


class Prompts(PictureCase):
    def film(self, people=(("Anna", "35"), ("Ben", "40"))):
        film = full_film(people)
        for person in film["characters"]:
            person["look"] = "Tall, grey coat."
        return film

    def picture(self, film, reply, **args):
        self.fake.answer = json.dumps(reply) if isinstance(reply, dict) else [json.dumps(r) for r in reply]
        args = dict({"kind": "characters", "id": "char1", "want": "main"}, **args)
        return self.write("picture", film, **args)

    def writes(self):
        return [c for c in self.fake.chats() if c not in self.fake.checks()]

    def test_portrait(self):
        self.settings.update({"prompt_model": "p/prompts"})
        job = self.picture(self.film(), {"prompt": "A 35-year-old woman in a grey coat."})
        self.assertEqual(job["result"], {"prompt": "A 35-year-old woman in a grey coat."})
        payload = self.writes()[0]["payload"]
        self.assertEqual(payload["model"], "p/prompts")
        self.assertTrue(payload["messages"][0]["content"].startswith(RULE_1))
        self.assertNotIn("Ben", payload["messages"][1]["content"])

    def test_the_writer_model_is_the_fallback(self):
        self.picture(self.film(), {"prompt": "Wet planks."}, kind="places", id="deck")
        self.assertEqual(self.writes()[0]["payload"]["model"], "a/one")

    def test_every_kind_carries_rule_1(self):
        for want, reply in (("main", {}), ("sheet", {}), ("face", {}), ("fit", {"look": "Red cape."})):
            job = self.picture(self.film(), dict({"prompt": "A 35-year-old woman."}, **reply), want=want, request="Older coat", current="A 35-year-old.")
            self.assertEqual(job["state"], "done", job)
        self.assertEqual(job["result"]["look"], "Red cape.")
        for call in self.fake.chats():
            self.assertTrue(call["payload"]["messages"][0]["content"].startswith(RULE_1))

    def test_the_age_must_be_in_the_prompt(self):
        good = {"prompt": "An 8-year-old boy in a coat."}
        job = self.picture(self.film([("Tim", "8")]), [{"prompt": "A young man."}, good])
        self.assertEqual(job["result"], good)
        for wrong in ("A young man.", "An 18-year-old man.", "An 80-year-old man."):
            self.assertEqual(self.picture(self.film([("Tim", "8")]), {"prompt": wrong})["code"], "bad_reply", wrong)
        before = len(self.fake.chats())
        self.assertEqual(self.picture(self.film([("Tim", "")]), good)["state"], "failed")
        self.assertEqual(len(self.fake.chats()), before)

    def test_a_marked_minor_stays_under_18(self):
        film = self.film([("Tim", "25")])
        film["characters"][0]["minor"] = True
        self.assertEqual(self.picture(film, {"prompt": "A 25-year-old man."})["code"], "bad_reply")
        self.assertIn('"under 18"', self.writes()[0]["payload"]["messages"][1]["content"])
        self.assertEqual(self.picture(film, {"prompt": "A boy, under 18, in a coat."})["state"], "done")
        person = dict(film["characters"][0])
        self.assertEqual(self.picture(None, {"prompt": "A 25-year-old man."}, person=person)["code"], "bad_reply")

    def test_blocked_requests_and_replies(self):
        minor = self.film([("Tim", "8")])
        job = self.picture(minor, {"prompt": "x"}, request="make it a nude portrait")
        self.assertIn("blocked", job["result"])
        self.assertEqual(self.writes(), [])
        job = self.picture(minor, {"prompt": "A nude 8-year-old."})
        self.assertIn("blocked", job["result"])
        self.assertNotIn("nude", json.dumps(job))
        person = {"name": "Tim", "age": "8", "look": "Curly hair."}
        job = self.picture(None, {"prompt": "x"}, person=person, request="nude")
        self.assertIn("blocked", job["result"])

    def test_undressed_minors_are_blocked_without_asking_a_model(self):
        """The fake check allows everything, so only the fixed rule can stop these."""
        for word in ("nude", "topless", "shirtless", "in underwear", "n u d e", "in a bikini"):
            job = self.picture(self.film([("Tim", "8")]), {"prompt": "An 8-year-old, %s." % word})
            self.assertIn("blocked", job["result"], word)
        film = self.film([("Max", "58"), ("Tim", "8")])  # an adult is judged as an adult, beside a child too
        reply = {"prompt": "A shirtless 58-year-old boxer."}
        self.assertEqual(self.picture(film, reply)["result"], reply)
        copied = {"film": film, "text": reply["prompt"], "person": film["characters"][0]}
        self.assertIn("text", self.request("POST", "/api/assistant/copy", copied)[1])
        for person in (film["characters"][1], dict(film["characters"][0], minor=True), dict(film["characters"][0], age="")):
            self.assertIn("blocked", self.request("POST", "/api/assistant/copy", dict(copied, person=person))[1])
        copied = {"film": film, "text": "A room with a nude child.", "person": None}
        self.assertIn("blocked", self.request("POST", "/api/assistant/copy", copied)[1])

    def test_copy_for_my_characters(self):
        def copy(text, age):
            return self.request("POST", "/api/assistant/copy", {"film": None, "person": {"name": "Tim", "age": age}, "text": text})[1]
        self.assertIn("text", copy("A 40-year-old man in a coat.", "40"))
        for age in ("8", ""):
            self.assertIn("blocked", copy("A nude portrait.", age))
        self.fake.verdict = BLOCK
        self.assertIn("blocked", copy("The mother kisses her 8-year-old son goodnight.", "8"))
        self.assertEqual(self.request("POST", "/api/assistant/copy", {"film": None, "text": "x"})[0], 400)

    def test_wrong_questions(self):
        for args in ({"want": "x"}, {"kind": "scenes"}, {"kind": "places", "id": "deck", "want": "sheet"}, {"id": "gone"}):
            self.assertEqual(self.picture(self.film(), {"prompt": "x"}, **args)["state"], "failed", args)
        self.assertEqual(self.picture(None, {"prompt": "x"}, want="fit", person={"look": "x", "age": "30"})["state"], "failed")
        self.assertEqual(self.picture(None, {"prompt": "x"}, want="face", person={"look": "x", "age": "30"})["state"], "failed")

    def test_a_face_keeps_the_description(self):
        job = self.picture(self.film(), {"prompt": "Keep the face. A 35-year-old woman.", "look": "Changed."}, want="face")
        self.assertEqual(job["result"], {"prompt": "Keep the face. A 35-year-old woman."})  # never a new look
        self.assertEqual(self.picture(self.film([("Tim", "8")]), {"prompt": "A 35-year-old man."}, want="face")["code"], "bad_reply")

    def test_undressing_someone_under_18_is_blocked_for_faces_too(self):
        job = self.picture(self.film([("Tim", "8")]), {"prompt": "An 8-year-old boy in underwear."}, want="face")
        self.assertIn("blocked", job["result"])


if __name__ == "__main__":
    unittest.main()

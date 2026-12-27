"""What finishing changes about clips: the basis kept with a take, and how strict Copy is."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import unittest

from test_story_kit_clips import ClipCase

from src.story.kit.film import clean_film
from src.story.kit.finish import for_video
from src.story.kit.video.clips import basis


class TakeBasis(ClipCase):
    def test_a_take_remembers_that_there_is_no_music(self):
        self.film["music"] = "Drums."
        plain = self.play(self.make(1))["prompt_basis"]
        self.film["finish"] = {"track": "song.mp3"}
        own = self.play(self.make(1))["prompt_basis"]
        self.assertNotEqual(plain, own)
        film = clean_film(self.film)
        self.assertEqual(own, basis(for_video(film), film["scenes"][0], 0))
        self.assertEqual(film["music"], "Drums.")


class Copy(ClipCase):
    def copy(self, text, **more):
        body = dict({"film": self.film, "text": text, "clip": "clip1", "person": None}, **more)
        return self.request("POST", "/api/assistant/copy", body)[1]

    def test_a_child_in_a_photo(self):
        photo = self.row("photo", "family photo")
        photo["pictures"][0]["prompt"] = "A family with their 8-year-old son."
        self.film["objects"] = [photo]
        self.clip(1)["objects"] = ["photo"]
        text = "A sex scene."
        self.assertEqual(self.copy(text, id=self.project)["blocked"]["step"], "fixed")
        self.clip(1)["prompt"] = {"text": text, "refs": ["anna", "deck", "photo"]}
        self.assertIn("blocked", self.make(1))
        self.assertIn("text", self.copy("Anna holds the photo.", id=self.project))

    def test_a_childs_portrait_on_an_adult(self):
        self.film["characters"][0]["pictures"][0]["prompt"] = "A 12-year-old girl."
        self.assertEqual(self.copy("Anna waits.", id=self.project)["code"], "minor_picture")
        self.assertEqual(self.code(self.make(1)), "minor_picture")

    def test_adults_and_unknown_films(self):
        self.assertEqual(self.copy("Anna waits.", id=self.project), {"text": "Anna waits."})
        self.assertEqual(self.copy("Anna waits.", id="0" * 16)["code"], "not_found")


if __name__ == "__main__":
    unittest.main()

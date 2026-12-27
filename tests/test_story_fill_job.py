"""fill_job: text, picture, size, seeds and the saved file for the one-click pictures."""
import copy
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from story_kit_graphs import h3_image, node, qwen_edit, z_image  # noqa: E402

from src.story.fill import FillError, fill_job, fill_picture  # noqa: E402


def fill(graph, job="picture", size=(3, 4), image="storykit-anna-abc123.png"):
    return fill_job(graph, job, "OUR TEXT", 77, size, None if job == "picture" else image, "StoryStudio/film/anna-main")


def saved(out):
    return [n["inputs"] for n in out.values() if n["class_type"] == "SaveImage"]


def side(out, node_id):
    return out[node_id]["inputs"]["width"], out[node_id]["inputs"]["height"]


class ZImage(unittest.TestCase):
    def test_text_size_seed_and_save(self):
        graph = z_image()
        before = copy.deepcopy(graph)
        out, notes = fill(graph)
        self.assertEqual(graph, before)
        self.assertEqual((out["4"]["inputs"]["text"], out["5"]["inputs"]["text"]), ("OUR TEXT", "user negative"))
        self.assertEqual(out["8"]["inputs"]["seed"], 77)
        self.assertEqual(side(out, "7"), (896, 1184))
        self.assertNotIn("6", out)
        self.assertNotIn("10", out)
        self.assertEqual(saved(out), [{"images": ["9", 0], "filename_prefix": "StoryStudio/film/anna-main"}])
        self.assertTrue(notes)

    def test_every_shape_keeps_the_area_and_multiples_of_32(self):
        for shape in ((1, 1), (16, 9), (9, 16), (3, 4)):
            width, height = side(fill(z_image(), size=shape)[0], "7")
            self.assertEqual((width % 32, height % 32), (0, 0))
            self.assertAlmostEqual(width / height, shape[0] / shape[1], delta=.06)
            self.assertAlmostEqual(width * height / (1024 * 1024), 1, delta=.08)

    def test_ids_do_not_collide(self):
        graph = z_image()
        graph["11:3"] = node("Unused")
        out, _ = fill(graph)
        new = [i for i in out if out[i]["class_type"] == "SaveImage"]
        self.assertEqual(new, ["12"])

    def test_a_size_that_cannot_be_read_is_one_megapixel(self):
        graph = z_image()
        graph["6"]["inputs"] = {"size": "{broken"}
        out, notes = fill(graph, size=(1, 1))
        self.assertEqual(side(out, "7"), (1024, 1024))
        self.assertTrue(any("1 megapixel" in note for note in notes))

    def test_no_size_node_leaves_the_size(self):
        graph = z_image()
        graph["7"] = node("LatentFromElsewhere", source=["3", 0])
        out, notes = fill(graph)
        self.assertEqual(out["7"]["inputs"], {"source": ["3", 0]})
        self.assertTrue(any("own picture size" in note for note in notes))

    def test_refusals(self):
        with self.assertRaises(FillError):
            fill_job({}, "picture", "x", 1, (1, 1), None, "p")
        graph = z_image()
        graph["4"] = node("ConditioningZeroOut")  # no text box: the file's own text must never run
        with self.assertRaisesRegex(FillError, "No text box"):
            fill(graph)
        graph["8"]["inputs"].pop("positive")
        with self.assertRaises(FillError):
            fill(graph)
        for job in ("edit", "sheet"):
            with self.assertRaisesRegex(FillError, "no picture to start from"):
                fill(z_image(), job)


class PositiveSide(unittest.TestCase):
    def combined(self):
        graph = z_image()
        graph["20"] = node("CLIPTextEncode", text="a nude figure", clip=["2", 0])
        graph["21"] = node("ConditioningCombine", conditioning_1=["4", 0], conditioning_2=["20", 0])
        graph["8"]["inputs"]["positive"] = ["21", 0]
        return graph

    def test_the_second_and_third_encoder_are_emptied(self):
        graph = self.combined()
        graph["22"] = node("PrimitiveString", value="sexy pose")
        graph["23"] = node("CLIPTextEncodeFlux", clip=["2", 0], clip_l=["22", 0], t5xxl="erotic")
        graph["24"] = node("ConditioningConcat", conditioning_to=["21", 0], conditioning_from=["23", 0])
        graph["8"]["inputs"]["positive"] = ["24", 0]
        for out, notes in (fill(graph), fill_picture(graph, 1)):
            self.assertEqual((out["20"]["inputs"]["text"], out["23"]["inputs"]["clip_l"],
                              out["23"]["inputs"]["t5xxl"]), ("", "", ""))
            self.assertNotIn("22", out)
            for word in ("nude", "sexy", "erotic", "user positive"):
                self.assertNotIn(word, json.dumps(out))
            self.assertEqual(out["5"]["inputs"]["text"], "user negative")
            self.assertIn("The other prompt boxes of this workflow were emptied.", notes)
        self.assertEqual(fill(graph)[0]["4"]["inputs"]["text"], "OUR TEXT")

    def test_through_controlnet_and_a_guider(self):
        graph = self.combined()
        graph["25"] = node("ControlNetApplyAdvanced", positive=["20", 0], negative=["5", 0])
        graph["21"]["inputs"]["conditioning_2"] = ["25", 0]
        graph["26"] = node("CFGGuider", model=["1", 0], positive=["21", 0], negative=["5", 0])
        graph["8"] = node("SamplerCustomAdvanced", guider=["26", 0], latent_image=["7", 0])
        out, _ = fill(graph)
        self.assertEqual([out[i]["inputs"]["text"] for i in ("4", "20", "5")], ["OUR TEXT", "", "user negative"])

    def test_a_shared_encoder_counts_as_positive(self):
        graph = self.combined()
        graph["8"]["inputs"]["negative"] = ["20", 0]
        self.assertEqual(fill(graph)[0]["20"]["inputs"]["text"], "")
        graph = z_image()
        graph["8"]["inputs"]["negative"] = ["4", 0]
        out, notes = fill(graph)
        self.assertEqual(out["4"]["inputs"]["text"], "OUR TEXT")
        self.assertFalse(any("emptied" in note for note in notes))


class QwenEdit(unittest.TestCase):
    def test_picture_text_and_size(self):
        out, _ = fill(qwen_edit(), "edit")
        self.assertEqual(out["5"]["inputs"]["image"], "storykit-anna-abc123.png")
        self.assertEqual((out["7"]["inputs"]["prompt"], out["8"]["inputs"]["prompt"]), ("OUR TEXT", "user negative"))
        self.assertEqual(out["7"]["inputs"]["image"], ["6", 0])
        self.assertEqual(out["6"]["inputs"]["megapixels"], 1.0)  # resize nodes are not touched
        width, height = side(out, "12")
        self.assertEqual((width % 32, height % 32), (0, 0))
        self.assertAlmostEqual(width * height / (3008 * 1088), 1, delta=.05)
        self.assertAlmostEqual(width / height, .75, delta=.03)
        self.assertIn("4", out)

    def picker(self, **inputs):
        """The latent comes straight from a size picker that has no links in."""
        graph = qwen_edit()
        graph["12"] = node("SizePickerWithLatent", **inputs)
        graph["13"]["inputs"]["latent_image"] = ["12", 2]
        return graph

    def new_latent(self, out):
        source = out["13"]["inputs"]["latent_image"]
        self.assertEqual((source[1], out[source[0]]["class_type"], out[source[0]]["inputs"]["batch_size"]),
                         (0, "EmptySD3LatentImage", 1))
        self.assertNotIn("12", out)
        return side(out, source[0])

    def test_a_size_picker_that_makes_the_latent_is_replaced(self):
        for state in ('{"w": 3008, "h": 1088}', {"w": 3008, "h": 1088}):
            out, notes = fill(self.picker(SizesState=state), "edit")
            self.assertEqual(self.new_latent(out), (1568, 2080))
            self.assertEqual(len(saved(out)), 1)
            self.assertTrue(any("size picker" in note for note in notes))
        out, notes = fill(self.picker(), "edit", (1, 1))  # converted without its state
        self.assertEqual(self.new_latent(out), (1024, 1024))
        self.assertTrue(any("1 megapixel" in note for note in notes))

    def test_a_latent_chain_back_to_an_empty_one(self):
        graph = self.picker()
        graph["16"] = node("LatentBatch", latent=["12", 2])
        graph["13"]["inputs"]["latent_image"] = ["16", 0]
        out = fill(graph, "edit", (1, 1))[0]
        self.assertNotIn("16", out)
        self.assertEqual(self.new_latent(out), (1024, 1024))

    def test_an_encoded_picture_is_left_alone(self):
        graph = qwen_edit()
        graph["13"]["inputs"]["latent_image"] = ["9", 0]
        graph["6"] = node("ImageScaleToTotalPixels", image=["5", 0], megapixels=1.0)
        out, notes = fill(graph, "edit")
        self.assertEqual(out["13"]["inputs"]["latent_image"], ["9", 0])
        self.assertFalse(any(n["class_type"] == "EmptySD3LatentImage" for n in out.values()))
        self.assertTrue(any("own picture size" in note for note in notes))

    def test_without_the_speed_lora(self):
        graph = qwen_edit()
        del graph["4"]
        graph["13"]["inputs"]["model"] = ["1", 0]
        self.assertNotIn("4", fill(graph, "edit")[0])

    def test_several_load_nodes_take_the_one_behind_the_positive_side(self):
        graph = qwen_edit()
        graph["20"] = node("LoadImage", image="style.png")
        graph["21"] = node("ImageBlend", image1=["14", 0], image2=["20", 0])
        graph["15"]["inputs"]["images"] = ["21", 0]
        graph = {key: graph[key] for key in sorted(graph, key=lambda i: i != "20")}  # listed first
        out, notes = fill(graph, "edit")
        self.assertEqual(out["5"]["inputs"]["image"], "storykit-anna-abc123.png")
        self.assertEqual(out["20"]["inputs"]["image"], "style.png")
        self.assertTrue(any("Load Image nodes" in note for note in notes))

    def test_a_mask_loader_is_not_a_picture(self):
        graph = qwen_edit()
        graph["5"] = node("LoadImageMask", image="mask.png")
        with self.assertRaisesRegex(FillError, "no picture"):
            fill(graph, "edit")


class H3Image(unittest.TestCase):
    def test_chain_is_replaced_and_dropped(self):
        for job, shape in (("edit", (3, 4)), ("sheet", (16, 9))):
            out, _ = fill(h3_image(), job, shape)
            self.assertEqual(out["9"]["inputs"]["prompt"], "OUR TEXT")
            for gone in ("4", "5", "6", "8", "12"):
                self.assertNotIn(gone, out)
            self.assertEqual(out["7"]["inputs"]["image"], "storykit-anna-abc123.png")
            width, height = side(out, "9")
            self.assertAlmostEqual(width * height / (1344 * 768), 1, delta=.05)
            self.assertAlmostEqual(width / height, shape[0] / shape[1], delta=.05)

    def test_size_read_from_the_linked_source(self):
        graph = h3_image()
        graph["9"]["inputs"].update(width=1344)  # one number, one link
        out, notes = fill(graph, "edit", (1, 1))
        self.assertEqual(side(out, "9"), (1024, 1024))
        self.assertFalse(any("megapixel" in note for note in notes))

    def enhancer(self):
        """The real shape: a prompt enhancer behind the switch, a preview between switch and prompt,
        dotted picture inputs and a megapixel selector for the size."""
        graph = h3_image()
        graph["8"] = node("ResolutionSelector", aspect_ratio="16:9 (Widescreen)", megapixels=4, multiple=32)
        graph["9"]["inputs"]["images.image_1"] = graph["9"]["inputs"].pop("image_1")
        graph["20"] = node("CLIPLoader", clip_name="enhancer.safetensors")
        graph["21"] = node("TextGenerateV2", clip=["20", 0], prompt=["5", 0], **{"images.image1": ["7", 0]})
        graph["22"] = node("JsonExtractString", json_string=["21", 0], key="expanded_caption")
        graph["6"]["inputs"]["on_true"] = ["22", 0]
        graph["23"] = node("PreviewAny", source=["6", 0])
        graph["9"]["inputs"]["prompt"] = ["23", 0]
        return graph

    def test_the_prompt_enhancer_drops_out(self):
        for job in ("edit", "sheet"):
            out, _ = fill(self.enhancer(), job, (16, 9))
            self.assertEqual(out["9"]["inputs"]["prompt"], "OUR TEXT")
            self.assertEqual(out["9"]["inputs"]["images.image_1"], ["7", 0])
            for gone in ("4", "5", "6", "8", "20", "21", "22", "23"):
                self.assertNotIn(gone, out)

    def test_area_from_a_megapixel_selector(self):
        out, notes = fill(self.enhancer(), "sheet", (16, 9))
        width, height = side(out, "9")
        self.assertAlmostEqual(width * height / (4 * 1024 * 1024), 1, delta=.05)
        self.assertFalse(any("could not be read" in note for note in notes))

    def test_a_bypassed_load_node_is_refused(self):
        graph = h3_image()
        del graph["7"], graph["9"]["inputs"]["image_1"]
        for job in ("edit", "sheet"):
            with self.assertRaisesRegex(FillError, "bypassed"):
                fill(graph, job)


if __name__ == "__main__":
    unittest.main()

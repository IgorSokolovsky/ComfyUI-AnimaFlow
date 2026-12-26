"""Tests for src/story/fill.py. Run: python tests/test_story_fill.py"""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.story.fill import FillError, fill_clip, fill_picture  # noqa: E402
from src.story.prompts import CLIP_1_PROMPT, CLIP_2_PROMPT, PICTURE_PROMPT  # noqa: E402


def node(class_type, **inputs):
    return {"class_type": class_type, "inputs": inputs}


def picture_graph(sink="PreviewImage", sink_key="images"):
    return {
        "1": node("Loader"),
        "2": node("CLIPTextEncode", text="user positive", clip=["1", 1]),
        "3": node("CLIPTextEncode", text="user negative", clip=["1", 1]),
        "4": node("EmptyLatent", width=512),
        "5": node("KSampler", positive=["2", 0], negative=["3", 0], latent_image=["4", 0], seed=1, model=["1", 0]),
        "57:8": node("VAEDecode", samples=["5", 0], vae=["1", 2]),
        "6": node(sink, **{sink_key: ["57:8", 0]}),
    }


def of_class(prompt, class_type):
    return [n for n in prompt.values() if n["class_type"] == class_type]


def raises(fn, *args):
    try:
        fn(*args)
    except FillError as error:
        return str(error)
    raise AssertionError("no FillError")


def test_picture_text_seed_and_save():
    graph = picture_graph()
    before = copy.deepcopy(graph)
    out, notes = fill_picture(graph, 77)
    assert graph == before, "input was changed"
    assert out["2"]["inputs"]["text"] == PICTURE_PROMPT
    assert out["3"]["inputs"]["text"] == "user negative"
    assert out["5"]["inputs"]["seed"] == 77
    assert "6" not in out and notes
    save = of_class(out, "SaveImage")
    assert len(save) == 1
    assert save[0]["inputs"] == {"images": ["57:8", 0], "filename_prefix": "StoryStudio/test"}
    assert len(out) == len(set(out)) and "58" in out


def test_text_and_seed_as_links_are_replaced_and_helpers_dropped():
    graph = picture_graph()
    graph["10"] = node("StringConcat", a="x")
    graph["11"] = node("SeedNode", value=5)
    graph["2"]["inputs"]["text"] = ["10", 0]
    graph["5"]["inputs"]["seed"] = ["11", 0]
    out, _ = fill_picture(graph, 9)
    assert out["2"]["inputs"]["text"] == PICTURE_PROMPT
    assert out["5"]["inputs"]["seed"] == 9
    assert "10" not in out and "11" not in out


def test_encoder_behind_other_conditioning_nodes_and_guider():
    graph = picture_graph()
    graph["20"] = node("FluxGuidance", conditioning=["2", 0])
    graph["21"] = node("BasicGuider", conditioning=["20", 0], model=["1", 0])
    graph["22"] = node("RandomNoise", noise_seed=3)
    graph["5"] = node("SamplerCustomAdvanced", guider=["21", 0], latent_image=["4", 0], noise=["22", 0])
    out, _ = fill_picture(graph, 4)
    assert out["2"]["inputs"]["text"] == PICTURE_PROMPT
    assert out["22"]["inputs"]["noise_seed"] == 4


def test_negative_branch_is_never_used():
    graph = picture_graph()
    graph["20"] = node("ControlNetApply", negative=["3", 0], positive=["2", 0])
    graph["5"]["inputs"]["positive"] = ["20", 0]
    out, _ = fill_picture(graph, 1)
    assert out["2"]["inputs"]["text"] == PICTURE_PROMPT
    assert out["3"]["inputs"]["text"] == "user negative"


def test_preview_only_with_image_input():
    out, _ = fill_picture(picture_graph("PixaromaPreview", "image"), 1)
    assert of_class(out, "SaveImage")[0]["inputs"]["images"] == ["57:8", 0]


def test_save_image_wins_over_other_sinks():
    graph = picture_graph("SaveImage")
    graph["7"] = node("VAEDecode", samples=["4", 0])
    graph["8"] = node("Upscale", image=["57:8", 0])
    graph["9"] = node("PreviewImage", images=["8", 0])
    out, _ = fill_picture(graph, 1)
    assert of_class(out, "SaveImage")[0]["inputs"]["images"] == ["57:8", 0]
    assert len(of_class(out, "SaveImage")) == 1 and "8" not in out


def test_two_sinks_prefers_the_one_after_the_sampler():
    graph = picture_graph()
    graph["7"] = node("LoadImage", image="ref.png")
    graph["8"] = node("PreviewImage", images=["7", 0])
    out, _ = fill_picture(graph, 1)
    assert of_class(out, "SaveImage")[0]["inputs"]["images"] == ["57:8", 0]
    assert "7" not in out


def test_two_stages_use_the_last_one():
    graph = picture_graph()
    graph["7"] = node("Refine", image=["57:8", 0])
    graph["8"] = node("PreviewImage", images=["7", 0])
    out, _ = fill_picture(graph, 1)
    assert of_class(out, "SaveImage")[0]["inputs"]["images"] == ["7", 0]


def test_picture_errors():
    graph = picture_graph()
    del graph["5"]["inputs"]["latent_image"]
    assert "sampler" in raises(fill_picture, graph, 1)
    graph = picture_graph()
    del graph["2"]["inputs"]["text"]
    assert "text box" in raises(fill_picture, graph, 1)
    graph = picture_graph()
    del graph["6"]
    assert "finished image" in raises(fill_picture, graph, 1)
    raises(fill_picture, {}, 1)
    raises(fill_picture, "a prompt", 1)
    raises(fill_picture, {"1": {"class_type": "X"}}, 1)


def clip_graph():
    return {
        "1": node("Loader"),
        "2": node("Seedy", seed=["9", 0]),
        "9": node("Primitive", value=1),
        "29": node("easy multiTrackEditor", track_data="old", format="MiniMax",
                   prompt_override=["3", 0], image=["3", 0], audio=["3", 0], video=["3", 0], collector=["3", 0]),
        "3": node("Unused"),
        "60": node("easy multitrackProject", tracks_info=["29", 0], model_loader=["1", 0], extra=["2", 0],
                   project_name="Mine", project_save="override", segment_start_number=5, segment_count=-1,
                   seed=1, **{"1st_pass_only": True}),
        "61": node("easy multitrackProjectVideoCombine", project_name=["60", 0]),
        "70": node("easy rtxVideoSuperResolution", video=["61", 0]),
        "36": node("SaveVideo", video=["70", 0]),
    }


def test_clip_settings_and_timeline():
    graph = clip_graph()
    before = copy.deepcopy(graph)
    for segment in (1, 2):
        out, notes = fill_clip(graph, 5, "test-0123abcd", "storystudio-test-aa.png", segment)
        assert graph == before, "input was changed"
        inputs = out["60"]["inputs"]
        assert inputs["project_save"] == "new" and inputs["segment_count"] == 1
        assert inputs["segment_start_number"] == segment and inputs["seed"] == 5
        assert inputs["project_name"] == "test-0123abcd" and inputs["1st_pass_only"] is False
        assert not {"prompt_override", "image", "audio", "video", "collector"} & set(out["29"]["inputs"])
        assert not {"61", "70", "36", "3"} & set(out)
        assert of_class(out, "PreviewAny")[0]["inputs"] == {"source": ["60", 0]}
        assert out["2"]["inputs"]["seed"] == 5 and "9" not in out
        data = json.loads(out["29"]["inputs"]["track_data"])
        assert data["total_length"] == 192 and data["frame_rate"] == 24
        first, second = data["tracks"][0]["segments"]
        assert (first["start_frame"], first["end_frame"], second["start_frame"], second["end_frame"]) == (0, 96, 96, 192)
        assert first["content"]["continuity_mode"] == "shot" and second["content"]["continuity_mode"] == "context"
        assert first["content"]["user_prompt"] == CLIP_1_PROMPT
        assert second["content"]["user_prompt"] == CLIP_2_PROMPT
        assert first["content"]["images"][0]["file_path"] == "storystudio-test-aa.png"
        assert notes


def test_clip_timeline_ids_are_stable():
    one = fill_clip(clip_graph(), 1, "test-0123abcd", "a.png", 1)[0]
    two = fill_clip(clip_graph(), 2, "test-0123abcd", "a.png", 2)[0]
    assert one["29"]["inputs"]["track_data"] == two["29"]["inputs"]["track_data"]


def test_clip_needs_exactly_one_editor_and_project():
    args = (1, "test-0123abcd", "a.png", 1)
    for node_id, label in (("29", "Editor"), ("60", "Project")):
        graph = clip_graph()
        del graph[node_id]
        assert label in raises(fill_clip, graph, *args)
        graph = clip_graph()
        graph["99"] = copy.deepcopy(graph[node_id])
        assert "2" in raises(fill_clip, graph, *args)
    graph = clip_graph()
    graph["60"]["inputs"]["tracks_info"] = ["1", 0]
    assert "not connected" in raises(fill_clip, graph, *args)


def test_clip_refuses_odd_values():
    graph = clip_graph()
    for project, image, segment in (("../x", "a.png", 1), ("Big", "a.png", 1), ("ok", "../a.png", 1),
                                    ("ok", "a.jpg", 1), ("ok", "a.png", 3), ("ok", "a.png", True)):
        raises(fill_clip, graph, 1, project, image, segment)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS  {test.__name__}")
        except Exception as error:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {test.__name__}: {type(error).__name__}: {error}")
    print(f"\n{len(tests) - failed}/{len(tests)} tests passed")
    sys.exit(1 if failed else 0)

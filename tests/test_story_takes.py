"""Tests for src/story/takes.py. Run: python tests/test_story_takes.py"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.story.takes import TakeError, keep_takes, list_takes, use_picture  # noqa: E402

PROJECT = "test-0123abcd"


def write(path, data, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as stream:
        stream.write(data)
    if mtime is not None:
        os.utime(path, ns=(mtime, mtime))


def source(out, name):
    return os.path.join(out, "easy_media", "projects", PROJECT, name)


def raises(fn, *args):
    try:
        fn(*args)
    except TakeError:
        return
    raise AssertionError(f"no TakeError for {args}")


def read(out, take):
    with open(os.path.join(out, take["subfolder"], take["filename"]), "rb") as stream:
        return stream.read()


def test_recycled_names_keep_every_take():
    with tempfile.TemporaryDirectory() as out:
        for round_ in range(12):
            write(source(out, f"video_0_{round_ % 10 + 1}.mp4"), f"take {round_}".encode(), 10**18 + round_)
            assert len(keep_takes(out, PROJECT)) == 1
            assert keep_takes(out, PROJECT) == []
        takes = list_takes(out, PROJECT)
        assert [t["take"] for t in takes] == list(range(1, 13))
        assert [read(out, t) for t in takes] == [f"take {i}".encode() for i in range(12)]


def test_numbers_are_never_reused():
    with tempfile.TemporaryDirectory() as out:
        write(source(out, "video_0_1.mp4"), b"a", 1000)
        keep_takes(out, PROJECT)
        take = list_takes(out, PROJECT)[0]
        os.remove(os.path.join(out, take["subfolder"], take["filename"]))
        write(source(out, "video_0_1.mp4"), b"bb", 2000)
        keep_takes(out, PROJECT)
        assert [t["take"] for t in list_takes(out, PROJECT)] == [2]


def test_segments_are_clips_and_empty_files_wait():
    with tempfile.TemporaryDirectory() as out:
        write(source(out, "video_1_1.mp4"), b"second")
        write(source(out, "video_0_1.mp4"), b"")
        write(source(out, "other.mp4"), b"x")
        keep_takes(out, PROJECT)
        assert [(t["clip"], t["take"]) for t in list_takes(out, PROJECT)] == [(2, 1)]
        write(source(out, "video_0_1.mp4"), b"now there")
        keep_takes(out, PROJECT)
        assert [(t["clip"], t["take"]) for t in list_takes(out, PROJECT)] == [(1, 1), (2, 1)]
        assert not [n for n in os.listdir(os.path.join(out, "story_studio", PROJECT)) if n.endswith(".tmp")]


def test_no_project_yet():
    with tempfile.TemporaryDirectory() as out:
        assert keep_takes(out, PROJECT) == [] and list_takes(out, PROJECT) == []


def test_odd_names_are_refused():
    with tempfile.TemporaryDirectory() as out:
        for name in ("", "..", "a/b", "A", "x" * 41, None, 5):
            raises(keep_takes, out, name)
            raises(list_takes, out, name)
        write(os.path.join(out, "a.png"), b"png")
        for filename, subfolder in (("../a.png", ""), ("a.jpg", ""), (".a.png", ""), ("a.png", ".."),
                                    ("a.png", "/etc"), ("a.png", "x\\y"), ("a.png", "x/../.."),
                                    (None, ""), ("missing.png", ""), ("a\0.png", "")):
            raises(use_picture, out, out, filename, subfolder)


def test_symlinks_out_of_the_folder_are_refused():
    with tempfile.TemporaryDirectory() as out, tempfile.TemporaryDirectory() as other:
        write(os.path.join(other, "secret.png"), b"secret")
        write(os.path.join(other, "secret.mp4"), b"secret")
        os.symlink(os.path.join(other, "secret.png"), os.path.join(out, "link.png"))
        raises(use_picture, out, out, "link.png", "")
        os.symlink(other, os.path.join(out, "dir"))
        raises(use_picture, out, out, "secret.png", "dir")
        os.makedirs(os.path.dirname(source(out, "x")))
        os.symlink(os.path.join(other, "secret.mp4"), source(out, "video_0_1.mp4"))
        assert keep_takes(out, PROJECT) == []


def test_use_picture_copies_and_follows_a_linked_output_folder():
    with tempfile.TemporaryDirectory() as real, tempfile.TemporaryDirectory() as base:
        out = os.path.join(base, "output")
        os.symlink(real, out)
        write(os.path.join(real, "StoryStudio", "test_00001_.png"), b"picture")
        into = os.path.join(base, "input")
        name = use_picture(out, into, "test_00001_.png", "StoryStudio")
        assert name.startswith("storystudio-test-") and name.endswith(".png")
        with open(os.path.join(into, name), "rb") as stream:
            assert stream.read() == b"picture"
        assert use_picture(out, into, "test_00001_.png", "StoryStudio") == name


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

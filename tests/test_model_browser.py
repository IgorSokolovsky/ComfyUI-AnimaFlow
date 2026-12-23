"""Plain-script tests for `src/model_browser/` -- the shared, kind-
parameterised local-file + Civitai library behind `Anima LoRA Loader`
(docs/lora-loader-design.md).

Covers: the `kind` whitelist (incl. rejecting a traversal attempt); local
file listing + safetensors metadata + preview discovery, against real temp
files; the sidecar cache; pure Civitai-response parsing from recorded-shape
JSON (incl. the no-`trainedWords`/no-`model.name` FOUND case, and that
`tags` survive); the HTTP transport's host-fallback/timeout/oversized-body/
distinct-offline-reason behaviour, via an injectable fake opener (no real
network); the `lookup`/`sidecar` orchestration; and the aiohttp routes'
pure `*_impl` bodies (always a `reason`, kind whitelist enforced before any
`folder_paths` import).

`folder_paths` is stubbed via `sys.modules` only for the tests that need
it -- the whitelist-rejection tests deliberately do NOT stub it, which is
itself part of what they prove (an unwhitelisted `kind` never reaches the
lazy `import folder_paths` at all, in an environment where that import
would otherwise fail).

Run directly: `python tests/test_model_browser.py` (no pytest, per project convention).
"""
from __future__ import annotations

import collections
import email.message
import io
import json
import os
import queue
import socket
import struct
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
import zlib

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.model_browser import api as mb_api
from src.model_browser import (
    civitai_client, civitai_meili, civitai_parse, civitai_search, download, hashing, interop,
    keys, kinds, local, logs, lookup, model_detail, rate_limit, remove, sidecar,
)

# ---------------------------------------------------------------------------
# docs/lora-loader-design.md §7c-0/§7c-0b -- the two-call Meili design is now
# `search_impl`'s DEFAULT path (`api.py`), with the REST-only path below
# (`civitai_search.search_models`, unchanged by that task) demoted to its
# FALLBACK, reached only when Meili itself is unreachable.
#
# EVERY `test_search_impl_*`/`test_annotate_search_results_*` test in this
# file was written against the OLD "REST is the only path" world -- each one
# monkeypatches `civitai_search.search_models` directly and asserts on
# `search_impl`'s result, which only exercises that function at all when
# Meili has already failed for this call. Rather than touching each of those
# ~20 test bodies individually, Meili is forced UNAVAILABLE for this WHOLE
# file, ONCE, here -- so every existing assertion about the REST response
# shape (`parse_search_response`'s own fields, `_annotate_search_results`'s
# `installed`/`gated`/`kind` computation, the `level`->`nsfw` mapping, the
# whitelist/rate-limit short-circuits) keeps passing UNCHANGED, now
# correctly read as pinning the FALLBACK path rather than the default one.
# `tests/test_model_browser_meili.py` is the dedicated file that exercises
# the Meili path itself (`civitai_meili`'s own pure functions, plus
# `search_impl` choosing between the two engines) -- deliberately NOT here,
# so this file's own scope stays "the REST/fallback behaviour", matching
# its own top docstring.
#
# Not restored -- this file has no test that wants the real Meili path, and
# each test process here runs standalone (`python tests/test_model_browser.py`,
# no cross-file state), so there's nothing to restore FOR.
def _force_meili_unavailable_for_this_file(*_args, **_kwargs):
    return {
        "reason": "meili_unavailable",
        "message": "Meili forced offline for tests/test_model_browser.py -- see this file's own top comment.",
        "offline_reason": "unknown",
    }


civitai_meili.two_call_search = _force_meili_unavailable_for_this_file

# ---------------------------------------------------------------------------
# kinds.py -- the whitelist / security boundary
# ---------------------------------------------------------------------------


def test_folder_for_kind_known_kinds():
    assert kinds.folder_for_kind("loras") == "loras"
    assert kinds.folder_for_kind("checkpoints") == "checkpoints"
    assert kinds.folder_for_kind("unet") == "diffusion_models"


def test_folder_for_kind_rejects_traversal_and_garbage():
    for bad in ("../../etc", "../../../etc/passwd", "", None, 42, ["loras"], "LORAS", "lora"):
        assert kinds.folder_for_kind(bad) is None, bad


def test_loras_checkpoints_and_unet_are_all_active_kinds_as_of_m2b():
    # docs/lora-loader-design.md M2b task 3: the toolbar modal's unscoped
    # search/download can land in any of the three configured folders, so
    # all three are deliberately activated here -- not an accident of
    # `KIND_TO_FOLDER` growing.
    assert kinds.is_active_kind("loras") is True
    assert kinds.is_active_kind("checkpoints") is True
    assert kinds.is_active_kind("unet") is True
    assert kinds.is_active_kind("../../etc") is False
    assert kinds.is_active_kind("not-a-real-kind") is False


def test_text_encoders_kind_is_whitelisted_and_active():
    # Civitai `TextEncoder` results are installable: ComfyUI's current
    # folder key (renamed from legacy `clip`), same as `_loaders_helpers`.
    assert kinds.folder_for_kind("text_encoders") == "text_encoders"
    assert kinds.is_active_kind("text_encoders") is True
    assert kinds.KIND_TO_FOLDER == {
        "loras": "loras", "checkpoints": "checkpoints",
        "unet": "diffusion_models", "text_encoders": "text_encoders",
    }
    assert kinds.ACTIVE_KINDS == frozenset({"loras", "checkpoints", "unet", "text_encoders"})


# ---------------------------------------------------------------------------
# local.py -- safetensors metadata, preview discovery, path resolution --
# against REAL temp files (no folder_paths needed for the header-reading
# functions themselves).
# ---------------------------------------------------------------------------


def _write_fake_safetensors(path, metadata):
    """A minimal file shaped like a real safetensors header: an 8-byte
    little-endian length prefix, then that many bytes of JSON with a
    `__metadata__` key -- NO tensor data, since that's all
    `read_safetensors_metadata` ever reads."""
    header = json.dumps({"__metadata__": metadata}).encode("utf-8")
    with open(path, "wb") as fh:
        fh.write(struct.pack("<Q", len(header)))
        fh.write(header)


def test_read_safetensors_metadata_real_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.safetensors")
        _write_fake_safetensors(path, {"modelspec.trigger_phrase": "foo, bar", "modelspec.architecture": "SDXL 1.0"})
        meta = local.read_safetensors_metadata(path)
        assert meta["modelspec.trigger_phrase"] == "foo, bar"


def test_read_safetensors_metadata_missing_or_truncated_file_never_raises():
    with tempfile.TemporaryDirectory() as tmp:
        assert local.read_safetensors_metadata(os.path.join(tmp, "nope.safetensors")) == {}
        truncated = os.path.join(tmp, "trunc.safetensors")
        with open(truncated, "wb") as fh:
            fh.write(b"\x05\x00\x00")  # fewer than 8 bytes
        assert local.read_safetensors_metadata(truncated) == {}


def test_read_safetensors_metadata_garbage_length_prefix_never_raises():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "bad.safetensors")
        with open(path, "wb") as fh:
            fh.write(struct.pack("<Q", 1 << 40))  # absurd length, over the cap
            fh.write(b"not enough bytes")
        assert local.read_safetensors_metadata(path) == {}


def test_trigger_words_from_metadata_dedupes_and_falls_back():
    assert local.trigger_words_from_metadata({"modelspec.trigger_phrase": "Foo, foo, Bar"}) == ["Foo", "Bar"]
    assert local.trigger_words_from_metadata({"ss_trigger_words": "only, this"}) == ["only", "this"]
    assert local.trigger_words_from_metadata({}) == []
    assert local.trigger_words_from_metadata("not-a-dict") == []


def test_base_model_from_metadata_priority_order():
    assert local.base_model_from_metadata({"modelspec.architecture": "SDXL 1.0", "ss_sd_model_name": "other"}) == "SDXL 1.0"
    assert local.base_model_from_metadata({"ss_base_model_version": "SDXL_1.0"}) == "SDXL_1.0"
    assert local.base_model_from_metadata({"ss_sd_model_name": "some_model.safetensors"}) == "some_model.safetensors"
    assert local.base_model_from_metadata({}) == ""


def test_find_preview_path():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        assert local.find_preview_path(model_path) is None
        preview = os.path.join(tmp, "a.preview.png")
        open(preview, "wb").close()
        assert local.find_preview_path(model_path) == preview


# ---------------------------------------------------------------------------
# resolve_model_path / list_models -- with a stubbed folder_paths.
# ---------------------------------------------------------------------------


def _install_fake_folder_paths(roots_by_folder, names_by_folder):
    fake = types.ModuleType("folder_paths")

    def get_folder_paths(folder):
        return list(roots_by_folder.get(folder, []))

    def get_filename_list(folder):
        return list(names_by_folder.get(folder, []))

    def get_full_path(folder, name):
        for root in roots_by_folder.get(folder, []):
            candidate = os.path.join(root, name)
            if os.path.isfile(candidate):
                return candidate
        return None

    fake.get_folder_paths = get_folder_paths
    fake.get_filename_list = get_filename_list
    fake.get_full_path = get_full_path

    previous = sys.modules.get("folder_paths")
    sys.modules["folder_paths"] = fake

    def restore():
        if previous is None:
            sys.modules.pop("folder_paths", None)
        else:
            sys.modules["folder_paths"] = previous

    return restore


def test_resolve_model_path_rejects_unwhitelisted_kind_without_touching_folder_paths():
    # No folder_paths stub installed at all -- if the whitelist check didn't
    # short-circuit BEFORE the lazy `import folder_paths`, this would raise
    # ModuleNotFoundError in this ComfyUI-less test environment instead of
    # returning None.
    assert local.resolve_model_path("../../etc", "passwd") is None
    assert local.resolve_model_path("not-a-real-kind", "a.safetensors") is None


def test_resolve_model_path_happy_path_and_traversal_guard():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        outside_root = os.path.join(tmp, "outside")
        os.makedirs(loras_root)
        os.makedirs(outside_root)
        good_path = os.path.join(loras_root, "a.safetensors")
        open(good_path, "wb").close()
        # A file that genuinely exists on disk but OUTSIDE the configured
        # loras directory -- simulates folder_paths resolving somewhere it
        # shouldn't (the actual traversal scenario the guard exists for).
        outside_path = os.path.join(outside_root, "escaped.safetensors")
        open(outside_path, "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            import folder_paths as fp

            assert local.resolve_model_path("loras", "a.safetensors") == good_path
            assert local.resolve_model_path("loras", "does-not-exist.safetensors") is None

            # Simulate a resolver returning a path outside the configured
            # roots (e.g. a crafted name that `folder_paths` itself
            # mis-resolves) -- the guard must still refuse it.
            fp.get_full_path = lambda folder, name: outside_path
            assert local.resolve_model_path("loras", "escaped.safetensors") is None
        finally:
            restore()


def test_resolve_model_path_rejects_a_hostile_absolute_path_as_name():
    # `os.path.join(root, name)` DISCARDS `root` entirely when `name` is
    # itself absolute -- the classic real-world footgun a naive
    # `folder_paths.get_full_path` (ours here does exactly `os.path.join`
    # then `os.path.isfile`, matching real `folder_paths` shape) could hit
    # if handed a client-supplied absolute path as `name`. `/etc/passwd` is
    # a real, always-present file on this test platform, standing in for
    # "some real file the naive join ends up pointing at".
    assert os.path.isfile("/etc/passwd"), "test platform assumption (POSIX /etc/passwd)"
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": []},
        )
        try:
            assert local.resolve_model_path("loras", "/etc/passwd") is None
        finally:
            restore()


def test_resolve_model_path_rejects_a_dotdot_laden_name_that_escapes_its_root():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        secret_dir = os.path.join(tmp, "secret")
        os.makedirs(loras_root)
        os.makedirs(secret_dir)
        secret_path = os.path.join(secret_dir, "secret.txt")
        open(secret_path, "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": []},
        )
        try:
            traversal_name = os.path.join("..", "secret", "secret.txt")
            # Sanity check: the naive join really DOES escape `loras_root`
            # and land on a real file -- proving the GUARD (not merely an
            # absent target) is what makes this resolve to `None` below.
            assert os.path.isfile(os.path.join(loras_root, traversal_name))
            assert local.resolve_model_path("loras", traversal_name) is None
        finally:
            restore()


def test_resolve_model_path_traversal_guard_covers_the_newly_active_checkpoints_and_unet_kinds():
    # docs/lora-loader-design.md M2b task 3: `checkpoints`/`unet` just
    # became ACTIVE kinds -- the traversal guard is `local._is_path_under`,
    # which is generic over `kind` already (it only ever sees the folder
    # `kinds.folder_for_kind(kind)` resolves to), but this task's own brief
    # asks for a REGRESSION TEST proving it, per newly-active kind, rather
    # than trusting that genericity by inspection alone.
    for kind, folder_key in (("checkpoints", "checkpoints"), ("unet", "diffusion_models")):
        with tempfile.TemporaryDirectory() as tmp:
            model_root = os.path.join(tmp, folder_key)
            secret_dir = os.path.join(tmp, "secret")
            os.makedirs(model_root)
            os.makedirs(secret_dir)
            secret_path = os.path.join(secret_dir, "secret.safetensors")
            open(secret_path, "wb").close()

            restore = _install_fake_folder_paths(
                roots_by_folder={folder_key: [model_root]},
                names_by_folder={folder_key: []},
            )
            try:
                traversal_name = os.path.join("..", "secret", "secret.safetensors")
                # Sanity check: the naive join really DOES escape this
                # kind's root and land on a real file.
                assert os.path.isfile(os.path.join(model_root, traversal_name)), kind
                assert local.resolve_model_path(kind, traversal_name) is None, kind
            finally:
                restore()


def test_resolve_model_path_hostile_windows_separator_name_never_raises():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": []},
        )
        try:
            # Windows-style traversal strings -- on this (POSIX) test
            # platform the backslashes are just literal filename characters,
            # so these degrade to "no such file" rather than a real escape,
            # but the point is that resolution NEVER raises regardless of
            # platform or separator style a client happens to send.
            for hostile in (
                "..\\..\\..\\Windows\\System32\\drivers\\etc\\hosts",
                "..\\secret.txt",
                "C:\\Windows\\System32\\config\\SAM",
            ):
                assert local.resolve_model_path("loras", hostile) is None, hostile
        finally:
            restore()


def test_list_models_skips_a_hostile_name_that_escapes_its_root():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        secret_dir = os.path.join(tmp, "secret")
        os.makedirs(loras_root)
        os.makedirs(secret_dir)
        open(os.path.join(loras_root, "a.safetensors"), "wb").close()
        open(os.path.join(secret_dir, "secret.safetensors"), "wb").close()

        traversal_name = os.path.join("..", "secret", "secret.safetensors")
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors", traversal_name]},
        )
        try:
            models = local.list_models("loras")
            names = [m["name"] for m in models]
            assert "a.safetensors" in names
            assert traversal_name not in names  # the escaping entry is dropped, not listed
        finally:
            restore()


def test_list_models_groups_by_subfolder_and_reads_metadata():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(os.path.join(loras_root, "detail"))
        top_path = os.path.join(loras_root, "top.safetensors")
        sub_path = os.path.join(loras_root, "detail", "sub.safetensors")
        _write_fake_safetensors(top_path, {"modelspec.trigger_phrase": "toptrig", "modelspec.architecture": "SDXL"})
        open(sub_path, "wb").close()  # no metadata at all

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["top.safetensors", "detail/sub.safetensors"]},
        )
        try:
            models = local.list_models("loras")
            by_name = {m["name"]: m for m in models}
            assert by_name["top.safetensors"]["group"] == "All"
            assert by_name["top.safetensors"]["base_model"] == "SDXL"
            assert by_name["top.safetensors"]["triggers"] == ["toptrig"]
            assert by_name["detail/sub.safetensors"]["group"] == "detail"
            assert by_name["detail/sub.safetensors"]["triggers"] == []
            assert by_name["detail/sub.safetensors"]["base_model"] == ""
        finally:
            restore()


def test_list_models_unwhitelisted_kind_returns_empty_without_folder_paths():
    assert local.list_models("../../etc") == []


# ---------------------------------------------------------------------------
# civitai_name_for / list_models's `civitai_name` field -- docs/lora-loader-
# design.md §1a-vii ("show the CIVITAI name instead of the filename").
# ---------------------------------------------------------------------------


def test_civitai_name_for_no_sidecar_at_all_is_none():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        assert local.civitai_name_for(model_path) is None


def test_civitai_name_for_reads_the_name_our_own_sidecar_already_carries():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {
            "modelId": 1, "id": 2, "baseModel": "Illustrious",
            "model": {"name": "Realistic Skin Detail", "type": "LORA"},
        })
        assert local.civitai_name_for(model_path) == "Realistic Skin Detail"


def test_civitai_name_for_sidecar_with_no_usable_name_is_none_never_a_placeholder():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        # A real, cached sidecar that just never carried a model name --
        # parse_model_version's own "still FOUND" case (§2b).
        sidecar.write_sidecar(model_path, {"id": 1, "modelId": 2, "baseModel": "SD 1.5"})
        assert local.civitai_name_for(model_path) is None


def test_civitai_name_for_falls_back_to_cminfo_sidecar_when_our_own_is_absent():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        with open(interop.cminfo_path(model_path), "w", encoding="utf-8") as fh:
            json.dump(_CMINFO_FIXTURE, fh)
        assert local.civitai_name_for(model_path) == _CMINFO_FIXTURE["ModelName"]


def test_civitai_name_for_caches_by_sidecar_mtime_stale_value_survives_a_same_mtime_rewrite():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"model": {"name": "First Name"}})
        assert local.civitai_name_for(model_path) == "First Name"

        # Rewrite the sidecar's CONTENT but pin its mtime back to what it was
        # -- the cache must still serve the stale value (this proves the read
        # is actually cached, not merely correct on every call).
        stamp = os.path.getmtime(sidecar.sidecar_path(model_path))
        sidecar.write_sidecar(model_path, {"model": {"name": "Second Name"}})
        os.utime(sidecar.sidecar_path(model_path), (stamp, stamp))
        assert local.civitai_name_for(model_path) == "First Name"


def test_civitai_name_for_cache_invalidates_when_the_sidecar_mtime_actually_changes():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"model": {"name": "First Name"}})
        assert local.civitai_name_for(model_path) == "First Name"

        sidecar.write_sidecar(model_path, {"model": {"name": "Second Name"}})
        os.utime(sidecar.sidecar_path(model_path), (time.time() + 5, time.time() + 5))
        assert local.civitai_name_for(model_path) == "Second Name"


def test_list_models_includes_civitai_name_only_when_a_sidecar_has_one():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        named_path = os.path.join(loras_root, "named.safetensors")
        plain_path = os.path.join(loras_root, "plain.safetensors")
        open(named_path, "wb").close()
        open(plain_path, "wb").close()
        sidecar.write_sidecar(named_path, {"model": {"name": "Realistic Skin Detail"}})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["named.safetensors", "plain.safetensors"]},
        )
        try:
            models = local.list_models("loras")
            by_name = {m["name"]: m for m in models}
            assert by_name["named.safetensors"]["civitai_name"] == "Realistic Skin Detail"
            # Omitted entirely, never an empty string, never the filename.
            assert "civitai_name" not in by_name["plain.safetensors"]
        finally:
            restore()


# ---------------------------------------------------------------------------
# civitai_ids_for / list_models's `model_id`/`version_id` fields -- 2026-08-03,
# "an Installed card opens the detail view same as Search" -- the detail view
# needs a Civitai VERSION id to fetch, and `/list` carried no id at all before
# this.
# ---------------------------------------------------------------------------


def test_civitai_ids_for_no_sidecar_at_all_is_none_none():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        assert local.civitai_ids_for(model_path) == (None, None)


def test_civitai_ids_for_reads_both_ids_our_own_sidecar_already_carries():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {
            "modelId": 111, "id": 222, "baseModel": "Illustrious",
            "model": {"name": "Realistic Skin Detail", "type": "LORA"},
        })
        assert local.civitai_ids_for(model_path) == (111, 222)


def test_civitai_ids_for_each_id_is_independently_none_when_only_one_is_present():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        # A real, cached sidecar carrying a version id but no model id --
        # `parse_model_version`'s own independent-key discipline; each id is
        # its own honest answer, never invented from the other.
        sidecar.write_sidecar(model_path, {"id": 222, "baseModel": "SD 1.5"})
        assert local.civitai_ids_for(model_path) == (None, 222)


def test_civitai_ids_for_sidecar_with_no_usable_ids_is_none_never_zero():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        # A real, cached sidecar that never carried either id -- still a
        # usable "found" record (§2b), just with nothing to surface here.
        sidecar.write_sidecar(model_path, {"model": {"name": "No Ids Model"}})
        assert local.civitai_ids_for(model_path) == (None, None)


def test_civitai_name_for_and_civitai_ids_for_share_one_cached_parse():
    # Reading BOTH the name and the ids for the same file must agree with
    # each other -- proving they come from the one cached parse rather than
    # two independent reads that could, in principle, disagree (e.g. a race
    # against a concurrent sidecar rewrite between two separate reads).
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {
            "modelId": 5, "id": 6, "model": {"name": "Shared Parse"},
        })
        assert local.civitai_name_for(model_path) == "Shared Parse"
        assert local.civitai_ids_for(model_path) == (5, 6)


def test_list_models_includes_model_id_and_version_id_only_when_a_sidecar_has_them():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        ided_path = os.path.join(loras_root, "ided.safetensors")
        plain_path = os.path.join(loras_root, "plain.safetensors")
        open(ided_path, "wb").close()
        open(plain_path, "wb").close()
        sidecar.write_sidecar(ided_path, {"modelId": 111, "id": 222, "model": {"name": "Ided Model"}})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["ided.safetensors", "plain.safetensors"]},
        )
        try:
            models = local.list_models("loras")
            by_name = {m["name"]: m for m in models}
            assert by_name["ided.safetensors"]["model_id"] == 111
            assert by_name["ided.safetensors"]["version_id"] == 222
            # Omitted entirely, never 0, never invented, for a file with no
            # sidecar at all.
            assert "model_id" not in by_name["plain.safetensors"]
            assert "version_id" not in by_name["plain.safetensors"]
        finally:
            restore()


# ---------------------------------------------------------------------------
# sidecar.py -- read / write / delete, against real temp files.
# ---------------------------------------------------------------------------


def test_sidecar_round_trip_and_forget():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()

        assert sidecar.read_sidecar(model_path) is None
        assert sidecar.write_sidecar(model_path, {"modelId": 1, "id": 2}) is True
        assert sidecar.read_sidecar(model_path) == {"modelId": 1, "id": 2}
        assert os.path.isfile(sidecar.sidecar_path(model_path))

        assert sidecar.delete_sidecar(model_path) is True
        assert sidecar.read_sidecar(model_path) is None
        # Deleting again (already absent) is still a success, not a failure.
        assert sidecar.delete_sidecar(model_path) is True


# ---------------------------------------------------------------------------
# interop.py -- reading Civicomfy's VERIFIED `.cminfo.json` (2026-07-30
# "no info sidecar" fix's reverse-direction half). No code was copied from
# Civicomfy -- only its verified filename constant and field names (see
# `interop.py`'s own module docstring + THIRD_PARTY_NOTICES.md).
# ---------------------------------------------------------------------------

# A realistic `.cminfo.json` payload, shaped exactly like Civicomfy's own
# `downloader/manager.py`'s `_save_metadata` (verified live, 2026-07-30) --
# PascalCase, flat, no gallery images (its preview is a separate file).
_CMINFO_FIXTURE = {
    "ModelId": 999, "ModelName": "My Character LoRA", "ModelDescription": "The author's write-up.",
    "CreatorUsername": "someartist", "Tags": ["character", "anime"], "ModelType": "LORA",
    "VersionId": 12345, "VersionName": "v1.0", "VersionDescription": "Trained on preview3.",
    "BaseModel": "Illustrious", "TrainedWords": ["mychar", "blue hair"],
    "Hashes": {"SHA256": "deadbeef"}, "DownloadUrlUsed": "https://civitai.com/api/download/models/12345",
}


def test_interop_cminfo_path_is_the_verified_civicomfy_suffix():
    assert interop.CMINFO_SUFFIX == ".cminfo.json"
    assert interop.cminfo_path("/models/loras/a.safetensors") == "/models/loras/a.cminfo.json"


def test_interop_translate_cminfo_typical_fixture_feeds_parse_model_version():
    shape = interop.translate_cminfo(_CMINFO_FIXTURE)
    parsed = civitai_parse.parse_model_version(shape)
    assert parsed["model_id"] == 999
    assert parsed["version_id"] == 12345
    assert parsed["name"] == "My Character LoRA"
    assert parsed["type"] == "LORA"
    assert parsed["base_model"] == "Illustrious"
    assert parsed["tags"] == ["character", "anime"]
    assert parsed["triggers"] == ["mychar", "blue hair"]
    assert parsed["model_description"] == "The author's write-up."
    assert parsed["version_description"] == "Trained on preview3."
    # Civicomfy stores no gallery images in this file (its preview is a
    # SEPARATE download) -- never invent a thumbnail from nothing, and
    # never grandfather a legacy candidate from a key that was never here.
    assert "thumbnail" not in parsed
    assert "images" not in parsed
    assert "images_schema" not in parsed


def test_interop_translate_cminfo_never_raises_on_malformed_input():
    assert interop.translate_cminfo(None) == {}
    assert interop.translate_cminfo("not-a-dict") == {}
    assert interop.translate_cminfo({}) == {}
    assert interop.translate_cminfo({"ModelId": "not-an-int"}) == {}


def test_interop_read_cminfo_as_civitai_shape_missing_file_is_none():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        assert interop.read_cminfo_as_civitai_shape(model_path) is None


def test_interop_read_cminfo_as_civitai_shape_real_file_round_trip():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        with open(interop.cminfo_path(model_path), "w", encoding="utf-8") as fh:
            json.dump(_CMINFO_FIXTURE, fh)
        shape = interop.read_cminfo_as_civitai_shape(model_path)
        assert shape is not None
        assert civitai_parse.parse_model_version(shape)["name"] == "My Character LoRA"


def test_interop_read_cminfo_unreadable_json_returns_none_never_raises():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        with open(interop.cminfo_path(model_path), "w", encoding="utf-8") as fh:
            fh.write("not valid json {{{")
        assert interop.read_cminfo_as_civitai_shape(model_path) is None


# ---------------------------------------------------------------------------
# sidecar.read_sidecar's interop fallback (2026-07-30): prefers OUR OWN
# `.civitai.info` when present; falls back to Civicomfy's `.cminfo.json`
# (translated) only when ours is genuinely absent.
# ---------------------------------------------------------------------------


def test_read_sidecar_falls_back_to_cminfo_when_our_own_sidecar_is_absent():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        # No `.civitai.info` at all -- only a `.cminfo.json`, as if
        # Civicomfy (not us) had downloaded this exact file.
        with open(interop.cminfo_path(model_path), "w", encoding="utf-8") as fh:
            json.dump(_CMINFO_FIXTURE, fh)

        cached = sidecar.read_sidecar(model_path)
        assert cached is not None
        parsed = civitai_parse.parse_model_version(cached)
        assert parsed["name"] == "My Character LoRA"
        assert parsed["base_model"] == "Illustrious"


def test_read_sidecar_prefers_our_own_civitai_info_when_both_exist():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        # BOTH files exist, disagreeing on purpose -- `.civitai.info` must win.
        sidecar.write_sidecar(model_path, {"modelId": 1, "id": 2, "baseModel": "Ours-Wins"})
        with open(interop.cminfo_path(model_path), "w", encoding="utf-8") as fh:
            json.dump({**_CMINFO_FIXTURE, "BaseModel": "Cminfo-Should-Lose"}, fh)

        cached = sidecar.read_sidecar(model_path)
        assert cached == {"modelId": 1, "id": 2, "baseModel": "Ours-Wins"}


def test_read_sidecar_neither_file_present_is_none():
    with tempfile.TemporaryDirectory() as tmp:
        model_path = os.path.join(tmp, "a.safetensors")
        open(model_path, "wb").close()
        assert sidecar.read_sidecar(model_path) is None


# ---------------------------------------------------------------------------
# civitai_parse.py -- pure, from recorded-shape JSON.
# ---------------------------------------------------------------------------


def test_parse_model_version_typical_response():
    obj = {
        "id": 12345,
        "modelId": 999,
        "baseModel": "Illustrious",
        "trainedWords": ["mychar", "blue hair"],
        "description": "Use at 0.8 strength.",
        "model": {"name": "My Character LoRA", "type": "LORA", "tags": ["character", "anime"]},
        "images": [{"url": "https://example.com/img/original=true/x.jpg", "nsfw": "None", "nsfwLevel": 1}],
    }
    parsed = civitai_parse.parse_model_version(obj)
    assert parsed["name"] == "My Character LoRA"
    assert parsed["type"] == "LORA"
    assert parsed["base_model"] == "Illustrious"
    assert parsed["triggers"] == ["mychar", "blue hair"]
    assert parsed["tags"] == ["character", "anime"]  # KEPT -- our divergence from upstream
    assert parsed["model_id"] == 999
    assert parsed["version_id"] == 12345
    # docs/lora-loader-design.md §7c-iv: `images` replaces the old
    # single-pick `thumbnail` -- a caller (the ⓘ panel) picks at RENDER
    # time, against whatever browsing level is current.
    assert parsed["images"] == [{
        "url": "https://example.com/img/anim=false,width=256/x.jpg",
        "nsfw_level": 1,
        "type": "",
    }]
    assert parsed["images_schema"] == "gallery"
    assert "thumbnail" not in parsed
    # §7d-i: the version's own text is its own first-class field now, never
    # collapsed with the model's write-up (this fixture's `model` sub-object
    # carries no `description` of its own, so `model_description` is absent).
    assert "model_description" not in parsed
    assert parsed["version_description"] == "Use at 0.8 strength."


def test_parse_model_version_no_trainedwords_no_model_name_still_found():
    # §2b's specific regression: a response with NEITHER trainedWords NOR
    # model.name must still parse to something USABLE (non-empty), as long
    # as anything else identifying is present.
    obj = {"id": 1, "modelId": 2, "baseModel": "SD 1.5", "model": {"type": "LORA"}}
    parsed = civitai_parse.parse_model_version(obj)
    assert "triggers" not in parsed
    assert "name" not in parsed
    assert parsed  # non-empty -> FOUND, not notfound
    assert parsed["base_model"] == "SD 1.5"
    assert parsed["type"] == "LORA"


def test_parse_model_version_genuinely_empty_response_parses_to_nothing():
    assert civitai_parse.parse_model_version({}) == {}
    assert civitai_parse.parse_model_version(None) == {}
    assert civitai_parse.parse_model_version("not-a-dict") == {}
    assert civitai_parse.parse_model_version([1, 2, 3]) == {}


def test_parse_model_version_top_level_tags_win_over_model_tags():
    obj = {"tags": ["top"], "model": {"tags": ["nested"]}}
    assert civitai_parse.parse_model_version(obj)["tags"] == ["top"]


def test_parse_model_version_tags_as_dicts_are_tolerated():
    obj = {"model": {"tags": [{"name": "character"}, {"name": "style"}]}}
    assert civitai_parse.parse_model_version(obj)["tags"] == ["character", "style"]


def test_parse_model_version_images_are_unfiltered_and_preserve_order():
    # docs/lora-loader-design.md §7c-iv: unlike the OLD `thumbnail` pick
    # (which fell back to the first non-adult image), `images` is NEVER
    # filtered by adult-ness here -- both candidates survive, in Civitai's
    # own order, so a caller can walk them against the user's own chosen
    # browsing level.
    obj = {
        "images": [
            {"url": "https://example.com/explicit.jpg", "nsfw": "X", "nsfwLevel": 8},
            {"url": "https://example.com/original=true/safe.jpg", "nsfw": False, "nsfwLevel": 1},
        ],
    }
    parsed = civitai_parse.parse_model_version(obj)
    assert parsed["images"] == [
        {"url": "https://example.com/explicit.jpg", "nsfw_level": 8, "type": ""},
        {"url": "https://example.com/anim=false,width=256/safe.jpg", "nsfw_level": 1, "type": ""},
    ]
    assert parsed["images_schema"] == "gallery"
    assert "thumbnail" not in parsed


def test_parse_model_version_all_explicit_gallery_still_yields_images_candidates():
    # Contrast with the OLD `thumbnail`-only behaviour: an all-adult
    # gallery used to yield NO thumbnail at all. `images` still surfaces
    # every candidate -- a caller browsing at a high enough level can use
    # it; hiding it entirely is the FRONTEND's decision, not this parser's.
    obj = {"images": [{"url": "https://example.com/explicit.jpg", "nsfw": "XXX", "nsfwLevel": 16}]}
    parsed = civitai_parse.parse_model_version(obj)
    assert parsed["images"] == [{"url": "https://example.com/explicit.jpg", "nsfw_level": 16, "type": ""}]
    assert parsed["images_schema"] == "gallery"
    assert "thumbnail" not in parsed


def test_parse_model_version_video_entry_survives_into_images_candidates():
    # docs/lora-loader-design.md §7c-iv: a gallery entry can be `type:
    # "video"` -- `_thumb_url`'s `anim=false` makes it a renderable poster
    # frame, so it's a normal candidate here, never dropped.
    obj = {"images": [{
        "url": "https://image.civitai.com/xyz/original=true/135268953.mp4",
        "nsfwLevel": 1, "type": "video",
    }]}
    parsed = civitai_parse.parse_model_version(obj)
    assert parsed["images"] == [{
        "url": "https://image.civitai.com/xyz/anim=false,width=256/135268953.mp4",
        "nsfw_level": 1,
        "type": "video",
    }]


def test_parse_model_version_no_images_no_legacy_thumbnail_omits_both_keys():
    obj = {"modelId": 1, "id": 2}
    parsed = civitai_parse.parse_model_version(obj)
    assert "images" not in parsed
    assert "images_schema" not in parsed
    assert "thumbnail" not in parsed


def test_parse_model_version_legacy_thumbnail_only_migrates_to_one_candidate_at_level_2():
    # docs/lora-loader-design.md §7c-iv "Legacy sidecars migrate with no
    # re-fetch, and by proof rather than assumption": a raw record with no
    # `images` gallery at all, but a bare `thumbnail` string, predates the
    # `images` candidate list. The OLD selection rule that key came from
    # only ever accepted `nsfwLevel` in (None, 0, 1, 2) or a `level < 4`
    # fallback -- so it's provably level <= 2 -- grandfathered as PG-13
    # rather than hidden as "unknown".
    obj = {"modelId": 1, "id": 2, "thumbnail": "https://example.com/anim=false,width=256/legacy.jpg"}
    parsed = civitai_parse.parse_model_version(obj)
    assert parsed["images"] == [{
        "url": "https://example.com/anim=false,width=256/legacy.jpg",
        "nsfw_level": 2,
        "type": "",
    }]
    assert parsed["images_schema"] == "legacy"


def test_parse_model_version_real_images_win_over_a_stray_legacy_thumbnail_key():
    # A raw record carrying BOTH a real `images` gallery and a stray
    # `thumbnail` key (shouldn't happen in practice) -- the real gallery
    # always wins; a legacy key never shadows real data.
    obj = {
        "images": [{"url": "https://example.com/original=true/real.jpg", "nsfwLevel": 1}],
        "thumbnail": "https://example.com/should-be-ignored.jpg",
    }
    parsed = civitai_parse.parse_model_version(obj)
    assert parsed["images"] == [{
        "url": "https://example.com/anim=false,width=256/real.jpg",
        "nsfw_level": 1,
        "type": "",
    }]
    assert parsed["images_schema"] == "gallery"


# ---------------------------------------------------------------------------
# 2026-07-30 "no info sidecar, no preview image" fix: `pick_gallery_image_url`
# (the UNTRANSFORMED variant `_pick_thumbnail` above now shares its adult-
# filtering loop with) and `civitai_shape_from_search_meta` (the download-
# time sidecar seed, built from OUR OWN normalized search-result fields).
# ---------------------------------------------------------------------------


def test_pick_gallery_image_url_prefers_explicitly_safe_and_is_untransformed():
    images = [
        {"url": "https://example.com/explicit.jpg", "nsfw": "X", "nsfwLevel": 8},
        {"url": "https://example.com/original=true/safe.jpg", "nsfw": False, "nsfwLevel": 1},
    ]
    # UNTRANSFORMED -- no `_thumb_url` width=256 rewrite, unlike `_pick_thumbnail`.
    assert civitai_parse.pick_gallery_image_url(images) == "https://example.com/original=true/safe.jpg"


def test_pick_gallery_image_url_all_explicit_yields_none():
    images = [{"url": "https://example.com/explicit.jpg", "nsfw": "XXX", "nsfwLevel": 16}]
    assert civitai_parse.pick_gallery_image_url(images) is None
    assert civitai_parse.pick_gallery_image_url(None) is None
    assert civitai_parse.pick_gallery_image_url("not-a-list") is None


def test_pick_thumbnail_still_transforms_its_own_result():
    # `_pick_thumbnail` is now a thin wrapper over `pick_gallery_image_url` --
    # confirm it still applies the anim=false,width=256 rewrite (regression
    # guard for the refactor, on top of the existing dedicated thumbnail
    # tests above).
    images = [{"url": "https://example.com/original=true/safe.jpg", "nsfw": False, "nsfwLevel": 1}]
    assert civitai_parse._pick_thumbnail(images) == "https://example.com/anim=false,width=256/safe.jpg"


def test_pick_thumbnail_url_is_the_promoted_public_name_and_stays_in_all():
    # docs task 2026-07-31 "Civitai search panel thumbnails": `_pick_thumbnail`
    # was promoted to a public `pick_thumbnail_url` -- both names must resolve
    # to the exact same function (an alias, not a divergent copy), and the
    # public one must be advertised in `__all__`.
    assert civitai_parse.pick_thumbnail_url is civitai_parse._pick_thumbnail
    assert "pick_thumbnail_url" in civitai_parse.__all__
    images = [{"url": "https://example.com/original=true/safe.jpg", "nsfw": False, "nsfwLevel": 1}]
    assert civitai_parse.pick_thumbnail_url(images) == "https://example.com/anim=false,width=256/safe.jpg"


# ---------------------------------------------------------------------------
# docs/lora-loader-design.md §7c-iv: `_thumb_url` emits `anim=false,width=256`
# -- a no-op on stills, a poster-frame extractor on video entries (measured
# live 2026-07-31: `width=256` alone makes the CDN transcode a video, which
# times out and can't render in an `<img>` anyway).
# ---------------------------------------------------------------------------


def test_thumb_url_emits_anim_false_width_256():
    url = "https://image.civitai.com/xyz/original=true/135268953.mp4"
    assert civitai_parse._thumb_url(url) == "https://image.civitai.com/xyz/anim=false,width=256/135268953.mp4"


def test_thumb_url_still_tolerates_original_true_with_other_params():
    # The regex's existing tolerance for `original=true,<other-params>` (not
    # just a bare `original=true`) must survive the rewrite-target change.
    url = "https://image.civitai.com/xyz/original=true,quality=90/1917130.jpeg"
    assert civitai_parse._thumb_url(url) == "https://image.civitai.com/xyz/anim=false,width=256/1917130.jpeg"


def test_thumb_url_passes_through_a_url_with_no_transform_segment():
    url = "https://image.civitai.com/xyz/1917130.jpeg"
    assert civitai_parse._thumb_url(url) == url


# ---------------------------------------------------------------------------
# docs/lora-loader-design.md §7c-iv: "Three named transforms, not scattered
# literals" -- `_rewrite_transform` is the ONE shared rewrite helper behind
# `_thumb_url` (LIVE_THUMB_TRANSFORM) and `saved_preview_url`
# (SAVED_PREVIEW_VIDEO_TRANSFORM, for a video candidate), and it must
# normalise ANY of the three input shapes (an untransformed `original=true`
# source URL, an existing `width=<n>` transform, or a bare URL with no
# transform segment at all) to ANY of the three targets, not just rewrite
# `original=true` once.
# ---------------------------------------------------------------------------

_ORIGINAL_URL = "https://image.civitai.com/xyz/original=true/1917130.jpeg"
_ALREADY_LIVE_THUMB_URL = "https://image.civitai.com/xyz/anim=false,width=256/1917130.jpeg"
_NO_TRANSFORM_URL = "https://image.civitai.com/xyz/1917130.jpeg"


def test_rewrite_transform_named_constants_are_the_measured_values():
    assert civitai_parse.LIVE_THUMB_TRANSFORM == "anim=false,width=256"
    assert civitai_parse.SAVED_PREVIEW_VIDEO_TRANSFORM == "anim=false,width=256"
    assert civitai_parse.SOURCE_TRANSFORM == "original=true"


def test_rewrite_transform_from_original_true_to_each_target():
    assert civitai_parse._rewrite_transform(_ORIGINAL_URL, civitai_parse.LIVE_THUMB_TRANSFORM) == \
        "https://image.civitai.com/xyz/anim=false,width=256/1917130.jpeg"
    assert civitai_parse._rewrite_transform(_ORIGINAL_URL, civitai_parse.SAVED_PREVIEW_VIDEO_TRANSFORM) == \
        "https://image.civitai.com/xyz/anim=false,width=256/1917130.jpeg"
    assert civitai_parse._rewrite_transform(_ORIGINAL_URL, civitai_parse.SOURCE_TRANSFORM) == _ORIGINAL_URL


def test_rewrite_transform_from_an_existing_width_transform_to_each_target():
    # ⚠️ The load-bearing case: the frontend hands back a URL it is ALREADY
    # displaying -- our own `anim=false,width=256` live-thumbnail rewrite --
    # and that has to normalise cleanly to any other target, not pass
    # through untouched.
    assert civitai_parse._rewrite_transform(_ALREADY_LIVE_THUMB_URL, civitai_parse.LIVE_THUMB_TRANSFORM) == \
        _ALREADY_LIVE_THUMB_URL
    assert civitai_parse._rewrite_transform(_ALREADY_LIVE_THUMB_URL, civitai_parse.SAVED_PREVIEW_VIDEO_TRANSFORM) == \
        _ALREADY_LIVE_THUMB_URL
    assert civitai_parse._rewrite_transform(_ALREADY_LIVE_THUMB_URL, civitai_parse.SOURCE_TRANSFORM) == \
        "https://image.civitai.com/xyz/original=true/1917130.jpeg"


def test_rewrite_transform_with_no_transform_segment_passes_through_for_every_target():
    for transform in (civitai_parse.LIVE_THUMB_TRANSFORM, civitai_parse.SAVED_PREVIEW_VIDEO_TRANSFORM, civitai_parse.SOURCE_TRANSFORM):
        assert civitai_parse._rewrite_transform(_NO_TRANSFORM_URL, transform) == _NO_TRANSFORM_URL


# ---------------------------------------------------------------------------
# `saved_preview_url` (owner reversal, 2026-07-31): "save the ORIGINAL image
# on disk, downscale when SERVING it" -- type-conditional, sniffed off the
# URL's own trailing extension. A still (or an unrecognised extension)
# rewrites to `SOURCE_TRANSFORM` (`original=true`); a recognised video
# extension rewrites to `SAVED_PREVIEW_VIDEO_TRANSFORM`
# (`anim=false,width=256`).
# ---------------------------------------------------------------------------


def test_url_extension_reads_the_path_component_only():
    assert civitai_parse._url_extension("https://image.civitai.com/xyz/original=true/1917130.jpeg") == ".jpeg"
    assert civitai_parse._url_extension("https://image.civitai.com/xyz/original=true/135268953.MP4") == ".mp4"
    assert civitai_parse._url_extension("https://image.civitai.com/xyz/original=true/noext") == ""
    assert civitai_parse._url_extension("") == ""
    assert civitai_parse._url_extension(None) == ""


def test_saved_preview_url_a_still_now_gets_the_untransformed_original():
    # The owner's actual ask: the saved preview should BE the original,
    # full-size image -- no more `width=450` shrink at save time.
    assert civitai_parse.saved_preview_url(_ORIGINAL_URL) == _ORIGINAL_URL


def test_saved_preview_url_normalises_an_already_live_thumbnail_url_to_the_original():
    # The frontend sends back the URL of the candidate it's already
    # displaying (`anim=false,width=256`) -- for a still, that now
    # normalises all the way to the untransformed original, not to a
    # mid-size shrink.
    assert civitai_parse.saved_preview_url(_ALREADY_LIVE_THUMB_URL) == \
        "https://image.civitai.com/xyz/original=true/1917130.jpeg"


def test_saved_preview_url_on_a_video_entry_still_gets_the_poster_frame_transform():
    # Unchanged by the reversal: `original=true` on a video returns the
    # actual video, so a video candidate still needs the poster-frame
    # extraction -- just at `width=256` now, not `width=450` (the number is
    # a formality either way -- see `SAVED_PREVIEW_VIDEO_TRANSFORM`'s own
    # comment for the measured byte-identical widths).
    video_url = "https://image.civitai.com/xyz/original=true/135268953.mp4"
    assert civitai_parse.saved_preview_url(video_url) == \
        "https://image.civitai.com/xyz/anim=false,width=256/135268953.mp4"


def test_saved_preview_url_video_detection_is_case_insensitive_and_covers_webm_mov():
    for ext in ("mp4", "MP4", "webm", "mov", "m4v"):
        url = f"https://image.civitai.com/xyz/original=true/135268953.{ext}"
        assert civitai_parse.saved_preview_url(url) == \
            f"https://image.civitai.com/xyz/anim=false,width=256/135268953.{ext}"


def test_saved_preview_url_an_unrecognised_extension_is_treated_as_a_still():
    # Sniffing the extension is a heuristic, and this function errs toward
    # "not a video" for anything it doesn't recognise -- the Content-Type
    # backstop in `download.fetch_preview_image` is what actually protects
    # against a real video slipping through under a weird extension.
    url = "https://image.civitai.com/xyz/original=true/noext"
    assert civitai_parse.saved_preview_url(url) == url


def test_civitai_shape_from_search_meta_typical_fields():
    meta = {
        "model_id": 999, "version_id": 12345, "name": "My Character LoRA",
        "type": "LORA", "base_model": "Illustrious",
        "tags": ["character", "anime"], "triggers": ["mychar", "blue hair"],
    }
    shape = civitai_parse.civitai_shape_from_search_meta(meta)
    # Fed straight into the SAME parser a live by-hash lookup's response
    # goes through -- no second parser to keep in sync.
    parsed = civitai_parse.parse_model_version(shape)
    assert parsed["model_id"] == 999
    assert parsed["version_id"] == 12345
    assert parsed["name"] == "My Character LoRA"
    assert parsed["type"] == "LORA"
    assert parsed["base_model"] == "Illustrious"
    assert parsed["tags"] == ["character", "anime"]
    assert parsed["triggers"] == ["mychar", "blue hair"]
    # A search result never carries description text -- omitted, not invented.
    assert "model_description" not in parsed
    assert "version_description" not in parsed


def test_civitai_shape_from_search_meta_never_raises_on_malformed_input():
    assert civitai_parse.civitai_shape_from_search_meta(None) == {}
    assert civitai_parse.civitai_shape_from_search_meta("not-a-dict") == {}
    assert civitai_parse.civitai_shape_from_search_meta({}) == {}
    # Garbage-typed fields are simply dropped, never crash the build.
    assert civitai_parse.civitai_shape_from_search_meta({"model_id": "not-an-int", "tags": "not-a-list"}) == {}


# ---------------------------------------------------------------------------
# BUG 2 (2026-07-29 owner report): author's notes never appeared even when
# Civitai has them -- root cause was reading only the per-VERSION
# `description`, never `model.description`.
#
# §7d-i (owner, 2026-07-30): the two are now independent, first-class
# fields -- `model_description` and `version_description` -- never
# collapsed into one, and never gated on each other.
# ---------------------------------------------------------------------------


def test_parse_model_version_both_descriptions_present_are_returned_distinctly():
    obj = {
        "description": "Trained on preview3.",  # per-VERSION -- a changelog, not the write-up
        "model": {"name": "X", "description": "The author's real write-up."},
    }
    parsed = civitai_parse.parse_model_version(obj)
    assert parsed["model_description"] == "The author's real write-up."
    assert parsed["version_description"] == "Trained on preview3."


def test_parse_model_version_only_version_description_leaves_model_description_absent():
    # The REAL by-hash shape (verified live, 2026-07-29): `model` is
    # `{name, type, nsfw, poi}` -- no `description` at all, most of the time.
    obj = {"description": "Use at 0.8 strength.", "model": {"name": "X", "type": "LORA", "nsfw": False, "poi": False}}
    parsed = civitai_parse.parse_model_version(obj)
    assert "model_description" not in parsed
    assert parsed["version_description"] == "Use at 0.8 strength."


def test_parse_model_version_only_model_description_leaves_version_description_absent():
    obj = {"model": {"name": "X", "description": "The author's real write-up."}}
    parsed = civitai_parse.parse_model_version(obj)
    assert parsed["model_description"] == "The author's real write-up."
    assert "version_description" not in parsed


def test_parse_model_version_no_description_anywhere_is_simply_absent():
    obj = {"model": {"name": "X"}}
    parsed = civitai_parse.parse_model_version(obj)
    assert "model_description" not in parsed
    assert "version_description" not in parsed


# ---------------------------------------------------------------------------
# BUG 11a (2026-07-29 owner report): Civitai descriptions are HTML, and the
# author's notes rendered as literal raw markup ("<p>Trained on
# preview3.</p>") because we correctly write with textContent (never
# innerHTML -- that's the XSS boundary and stays put). `html_to_text` is the
# fix: convert to plain text BEFORE it ever reaches `out["model_description"]`
# or `out["version_description"]`.
# ---------------------------------------------------------------------------


def test_html_to_text_owners_exact_example():
    assert civitai_parse.html_to_text("<p>Trained on preview3.</p>") == "Trained on preview3."


def test_html_to_text_multi_paragraph_stays_readable():
    html = "<h1>DreamShaper - V∞!</h1><p>Please check out my other <a href=\"x\">base models</a>.</p>"
    text = civitai_parse.html_to_text(html)
    assert "<" not in text and ">" not in text
    assert "DreamShaper - V∞!" in text
    assert "Please check out my other base models." in text


def test_html_to_text_br_becomes_newline():
    assert civitai_parse.html_to_text("line one<br>line two<br/>line three") == "line one\nline two\nline three"


def test_html_to_text_list_items_get_their_own_line():
    html = "<ul><li>Better at photorealism</li><li>Better at NSFW</li></ul>"
    assert civitai_parse.html_to_text(html) == "Better at photorealism\nBetter at NSFW"


def test_html_to_text_decodes_entities_after_stripping_real_tags():
    # A literal '&lt;script&gt;' the AUTHOR typed must survive as literal
    # text ("<script>"), not be caught by the tag-stripper meant for real
    # tags -- entities decode LAST, after real-tag stripping.
    assert civitai_parse.html_to_text("Use &lt;script&gt; tags &amp; quotes &quot;like this&quot;.") == \
        'Use <script> tags & quotes "like this".'


def test_html_to_text_collapses_excess_blank_lines_and_trims():
    html = "<p>First.</p>\n\n\n<p>Second.</p>   "
    assert civitai_parse.html_to_text(html) == "First.\n\nSecond."


def test_html_to_text_blank_or_non_string_is_empty_string_never_raises():
    assert civitai_parse.html_to_text("") == ""
    assert civitai_parse.html_to_text("   ") == ""
    assert civitai_parse.html_to_text(None) == ""
    assert civitai_parse.html_to_text(123) == ""


def test_parse_model_description_extracts_top_level_field():
    assert civitai_parse.parse_model_description({"id": 1, "description": "Full write-up."}) == "Full write-up."


def test_parse_model_description_converts_html_to_plain_text():
    assert civitai_parse.parse_model_description({"description": "<p>Full write-up.</p>"}) == "Full write-up."


def test_parse_model_description_blank_or_missing_is_none():
    assert civitai_parse.parse_model_description({"description": "   "}) is None
    assert civitai_parse.parse_model_description({}) is None
    assert civitai_parse.parse_model_description(None) is None
    assert civitai_parse.parse_model_description("not-a-dict") is None


# ---------------------------------------------------------------------------
# civitai_parse.parse_author_gallery -- the detail view's own gallery source
# (docs/lora-loader-design.md, "The detail view", the 2026-08-01 measured
# correction: the AUTHOR's version gallery carries prompts, the community
# endpoint doesn't).
# ---------------------------------------------------------------------------


def test_parse_author_gallery_extracts_prompt_and_params():
    images = [{
        "url": "https://image.civitai.com/x/y/original=true/1.jpeg",
        "nsfwLevel": 1,
        "type": "image",
        "meta": {
            "prompt": "1girl, masterpiece",
            "negativePrompt": "worst quality",
            "sampler": "Euler a",
            "steps": 24,
            "cfgScale": 7.5,
            "Size": "832x1216",
        },
    }]
    gallery = civitai_parse.parse_author_gallery(images)
    assert len(gallery) == 1
    entry = gallery[0]
    assert entry["prompt"] == "1girl, masterpiece"
    assert entry["negative_prompt"] == "worst quality"
    assert entry["params"] == {"sampler": "Euler a", "steps": 24, "cfg": 7.5, "size": "832x1216"}
    assert entry["nsfw_level"] == 1
    assert entry["type"] == "image"
    # thumbnail-rewritten, same as every other gallery URL in this module.
    assert "anim=false,width=256" in entry["url"]


def test_parse_author_gallery_falls_back_to_width_height_when_no_size_in_meta():
    images = [{"url": "https://image.civitai.com/x/y/original=true/1.jpeg", "width": 512, "height": 768,
               "meta": {"prompt": "a cat"}}]
    entry = civitai_parse.parse_author_gallery(images)[0]
    assert entry["params"] == {"size": "512x768"}


def test_parse_author_gallery_empty_meta_degrades_cleanly_no_prompt_no_params():
    # The COMMUNITY endpoint's own measured shape -- `meta` is `{}` on every
    # sampled image (design doc's own measurement) -- must never invent a
    # prompt/params for that case; the caller reads their absence as "no
    # hover overlay" rather than an empty one.
    images = [{"url": "https://image.civitai.com/x/y/original=true/1.jpeg", "nsfwLevel": 1, "meta": {}}]
    entry = civitai_parse.parse_author_gallery(images)[0]
    assert "prompt" not in entry
    assert "negative_prompt" not in entry
    assert "params" not in entry


def test_parse_author_gallery_no_meta_key_at_all_degrades_cleanly():
    images = [{"url": "https://image.civitai.com/x/y/original=true/1.jpeg"}]
    entry = civitai_parse.parse_author_gallery(images)[0]
    assert "prompt" not in entry and "params" not in entry


def test_parse_author_gallery_a_raw_lora_tag_in_the_prompt_survives_as_plain_text():
    # The prompt legitimately contains "<lora:name:0.8>" -- this is a pure
    # parse, so it must survive verbatim; the XSS boundary (textContent, never
    # innerHTML) is the FRONTEND's job, not this function's, but the text
    # itself must not be mangled on the way through.
    images = [{"url": "https://image.civitai.com/x/y/original=true/1.jpeg",
               "meta": {"prompt": "1girl <lora:example:0.8>, masterpiece"}}]
    entry = civitai_parse.parse_author_gallery(images)[0]
    assert entry["prompt"] == "1girl <lora:example:0.8>, masterpiece"


def test_parse_author_gallery_video_entry_still_gets_the_anim_false_poster_frame_fix():
    images = [{"url": "https://image.civitai.com/x/y/original=true/1.mp4", "type": "video",
               "meta": {"prompt": "a dancing figure"}}]
    entry = civitai_parse.parse_author_gallery(images)[0]
    assert "anim=false" in entry["url"]
    assert entry["prompt"] == "a dancing figure"


def test_parse_author_gallery_skips_entries_with_no_url():
    images = [{"meta": {"prompt": "no url here"}}, "not-a-dict", None]
    assert civitai_parse.parse_author_gallery(images) == []


def test_parse_author_gallery_non_list_input_is_empty_never_raises():
    assert civitai_parse.parse_author_gallery(None) == []
    assert civitai_parse.parse_author_gallery("not-a-list") == []
    assert civitai_parse.parse_author_gallery({}) == []


def test_parse_author_gallery_preserves_civitai_order():
    images = [
        {"url": "https://image.civitai.com/a/b/original=true/1.jpeg", "meta": {"prompt": "first"}},
        {"url": "https://image.civitai.com/a/b/original=true/2.jpeg", "meta": {"prompt": "second"}},
    ]
    gallery = civitai_parse.parse_author_gallery(images)
    assert [g["prompt"] for g in gallery] == ["first", "second"]


# ---------------------------------------------------------------------------
# civitai_client.py -- HTTP transport, via an injectable fake opener.
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        if n is None or n < 0:
            data, self._body = self._body, b""
        else:
            data, self._body = self._body[:n], self._body[n:]
        return data


def _sequence_opener(steps):
    """`steps`: a list of callables, one per expected `opener(url, timeout)`
    call, each either returning a `_FakeResponse` or raising. Returns
    `(opener, calls)` where `calls` records every `(url, timeout)` seen."""
    calls = []

    def opener(url, timeout):
        calls.append((url, timeout))
        step = steps[len(calls) - 1]
        return step()

    return opener, calls


def test_lookup_by_hash_success_on_first_host():
    body = json.dumps({"id": 1, "modelId": 2}).encode("utf-8")
    opener, calls = _sequence_opener([lambda: _FakeResponse(body)])
    result = civitai_client.lookup_by_hash("deadbeef", opener=opener)
    assert result["reason"] == "found"
    assert result["data"] == {"id": 1, "modelId": 2}
    assert len(calls) == 1


def test_lookup_by_hash_404_is_definitive_and_never_tries_backup_host():
    def raise_404():
        raise urllib.error.HTTPError("url", 404, "Not Found", None, None)

    opener, calls = _sequence_opener([raise_404])
    result = civitai_client.lookup_by_hash("deadbeef", opener=opener)
    assert result["reason"] == "notfound"
    assert len(calls) == 1  # backup host NEVER tried


def test_lookup_by_hash_non_404_error_falls_through_to_backup_host():
    def raise_500():
        raise urllib.error.HTTPError("url", 500, "Server Error", None, None)

    body = json.dumps({"id": 5}).encode("utf-8")
    opener, calls = _sequence_opener([raise_500, lambda: _FakeResponse(body)])
    result = civitai_client.lookup_by_hash("deadbeef", opener=opener)
    assert result["reason"] == "found"
    assert len(calls) == 2  # both hosts tried


def test_lookup_by_hash_oversized_body_is_rejected():
    huge = b"x" * (5 * 1024 * 1024)
    opener, calls = _sequence_opener([lambda: _FakeResponse(huge), lambda: _FakeResponse(huge)])
    result = civitai_client.lookup_by_hash("deadbeef", opener=opener, max_body_bytes=4 * 1024 * 1024)
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "unreadable"


def test_lookup_by_hash_unreadable_body_is_distinct_reason():
    opener, calls = _sequence_opener([
        lambda: _FakeResponse(b"<html>login required</html>"),
        lambda: _FakeResponse(b"<html>login required</html>"),
    ])
    result = civitai_client.lookup_by_hash("deadbeef", opener=opener)
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "unreadable"


def test_lookup_by_hash_timeout_is_distinct_reason():
    import socket

    def raise_timeout():
        raise socket.timeout("timed out")

    opener, calls = _sequence_opener([raise_timeout, raise_timeout])
    result = civitai_client.lookup_by_hash("deadbeef", opener=opener)
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "timeout"


def test_lookup_by_hash_dns_failure_is_distinct_reason():
    import socket

    def raise_dns():
        raise urllib.error.URLError(socket.gaierror("nodename nor servname provided"))

    opener, calls = _sequence_opener([raise_dns, raise_dns])
    result = civitai_client.lookup_by_hash("deadbeef", opener=opener)
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "dns_tls"


def test_lookup_by_hash_429_is_distinct_reason_and_falls_through():
    def raise_429():
        raise urllib.error.HTTPError("url", 429, "Too Many Requests", None, None)

    opener, calls = _sequence_opener([raise_429, raise_429])
    result = civitai_client.lookup_by_hash("deadbeef", opener=opener)
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "rate_limited"
    assert len(calls) == 2  # 429 IS transient -- both hosts tried


def test_lookup_by_hash_401_and_403_are_forbidden_not_key_required():
    # This read-only transport has never claimed `key_required` -- a 401/403
    # here (2026-07-30: most likely the same edge-level rejection the
    # `_USER_AGENT` fix addresses) is reported as its own `forbidden`
    # offline_reason, never folded into `unknown` or any auth-specific claim.
    for code in (401, 403):
        def raise_it(code=code):
            raise urllib.error.HTTPError("url", code, "reason", None, None)

        opener, calls = _sequence_opener([raise_it, raise_it])
        result = civitai_client.lookup_by_hash("deadbeef", opener=opener)
        assert result["reason"] == "offline", code
        assert result["offline_reason"] == "forbidden", code
        assert len(calls) == 2  # NOT definitive like a 404 -- both hosts tried


# ---------------------------------------------------------------------------
# civitai_client._USER_AGENT -- the 2026-07-30 fix (see the constant's own
# docstring: Civitai rejected the bare product-token UA in the field, and
# every download of a public file was misreported as needing an API key as a
# result). Both `civitai_client`'s own opener and `download.py`'s download
# opener must send the EXACT SAME string -- they must never drift apart.
# ---------------------------------------------------------------------------


def test_user_agent_is_the_verified_working_browser_shaped_string():
    assert civitai_client._USER_AGENT.startswith("Mozilla/5.0")
    assert "AnimaFlow-ComfyUI/model-browser" in civitai_client._USER_AGENT
    # Not the old bare product-token string that measured as rejected.
    assert civitai_client._USER_AGENT != "AnimaFlow-ComfyUI/model-browser"


def test_civitai_client_default_opener_sends_the_shared_user_agent():
    # No real socket -- `urllib.request.urlopen` itself is swapped out, same
    # "no real network in a unit test" discipline every other transport test
    # in this file already follows via the injectable `opener` seam (this
    # one exercises `_default_opener` ITSELF, the one function with no such
    # seam of its own, so the swap happens one level further down instead).
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["user_agent"] = request.get_header("User-agent")
        return None

    real_urlopen = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        civitai_client._default_opener("https://civitai.com/api/v1/models", 5.0)
    finally:
        urllib.request.urlopen = real_urlopen
    assert captured.get("user_agent") == civitai_client._USER_AGENT


def test_download_opener_sends_the_same_user_agent_as_civitai_client():
    # Same no-real-socket discipline as the test above, one level further
    # down again: `_default_download_opener` builds its OWN opener via
    # `urllib.request.build_opener`, so that's what's swapped out here.
    captured = {}

    class _FakeOpener:
        def open(self, request, timeout=None):
            captured["user_agent"] = request.get_header("User-agent")
            return None

    real_build_opener = urllib.request.build_opener
    urllib.request.build_opener = lambda *args, **kwargs: _FakeOpener()
    try:
        download._default_download_opener("https://civitai.com/api/download/models/1", 5.0)
    finally:
        urllib.request.build_opener = real_build_opener
    assert captured.get("user_agent") == civitai_client._USER_AGENT
    assert captured.get("user_agent") != "AnimaFlow-ComfyUI/model-browser"  # no drift back to the old string


# ---------------------------------------------------------------------------
# civitai_client.lookup_model_by_id -- BUG 2's fallback fetch, same
# transport rules as lookup_by_hash (not re-tested exhaustively -- shared
# implementation shape, just the model-specific bits).
# ---------------------------------------------------------------------------


def test_lookup_model_by_id_success_on_first_host():
    body = json.dumps({"id": 1, "description": "Full write-up."}).encode("utf-8")
    opener, calls = _sequence_opener([lambda: _FakeResponse(body)])
    result = civitai_client.lookup_model_by_id(1, opener=opener)
    assert result["reason"] == "found"
    assert result["data"]["description"] == "Full write-up."
    assert len(calls) == 1
    assert "/api/v1/models/1" in calls[0][0]


def test_lookup_model_by_id_404_is_definitive_and_never_tries_backup_host():
    def raise_404():
        raise urllib.error.HTTPError("url", 404, "Not Found", None, None)

    opener, calls = _sequence_opener([raise_404])
    result = civitai_client.lookup_model_by_id(999999, opener=opener)
    assert result["reason"] == "notfound"
    assert len(calls) == 1


def test_lookup_model_by_id_timeout_is_distinct_reason():
    import socket

    def raise_timeout():
        raise socket.timeout("timed out")

    opener, calls = _sequence_opener([raise_timeout, raise_timeout])
    result = civitai_client.lookup_model_by_id(1, opener=opener)
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "timeout"


# ---------------------------------------------------------------------------
# civitai_client.lookup_model_version_by_id -- the detail view's own by-id
# version fetch (docs/lora-loader-design.md, "The detail view"). Same
# transport rules as lookup_by_hash/lookup_model_by_id above (not re-tested
# exhaustively -- shared implementation), just the version-specific bits.
# ---------------------------------------------------------------------------


def test_lookup_model_version_by_id_success_on_first_host():
    body = json.dumps({"id": 5, "modelId": 2, "description": "Trained on preview3."}).encode("utf-8")
    opener, calls = _sequence_opener([lambda: _FakeResponse(body)])
    result = civitai_client.lookup_model_version_by_id(5, opener=opener)
    assert result["reason"] == "found"
    assert result["data"]["description"] == "Trained on preview3."
    assert len(calls) == 1
    assert "/api/v1/model-versions/5" in calls[0][0]


def test_lookup_model_version_by_id_404_is_definitive_and_never_tries_backup_host():
    def raise_404():
        raise urllib.error.HTTPError("url", 404, "Not Found", None, None)

    opener, calls = _sequence_opener([raise_404])
    result = civitai_client.lookup_model_version_by_id(999999, opener=opener)
    assert result["reason"] == "notfound"
    assert len(calls) == 1


def test_lookup_model_version_by_id_timeout_is_distinct_reason():
    import socket

    def raise_timeout():
        raise socket.timeout("timed out")

    opener, calls = _sequence_opener([raise_timeout, raise_timeout])
    result = civitai_client.lookup_model_version_by_id(5, opener=opener)
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "timeout"


# ---------------------------------------------------------------------------
# hashing.py -- chunked sha256 against a real file.
# ---------------------------------------------------------------------------


def test_sha256_file_matches_hashlib_and_streams_in_chunks():
    import hashlib

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "data.bin")
        payload = os.urandom(1024 * 10 + 7)  # not a clean multiple of the chunk size
        with open(path, "wb") as fh:
            fh.write(payload)
        expected = hashlib.sha256(payload).hexdigest()
        assert hashing.sha256_file(path, chunk_size=1024) == expected
        assert hashing.sha256_file(path) == expected  # default chunk size too


def test_sha256_file_missing_file_raises_oserror():
    try:
        hashing.sha256_file("/no/such/path/at/all.safetensors")
        assert False, "expected OSError"
    except OSError:
        pass


# ---------------------------------------------------------------------------
# lookup.py -- orchestration: sidecar -> hash -> fetch -> sidecar write.
# ---------------------------------------------------------------------------


def test_lookup_model_info_missing_file_is_offline_missing_file():
    result = lookup.lookup_model_info("../../etc", "passwd")
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "missing_file"


def test_lookup_model_info_cached_sidecar_short_circuits_network():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"modelId": 1, "id": 2, "baseModel": "SDXL"})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_lookup = civitai_client.lookup_by_hash
        previous_by_id = civitai_client.lookup_model_by_id

        def _must_not_be_called(*args, **kwargs):
            raise AssertionError("network lookup must not run when a sidecar is cached")

        # BUG 2's description-fallback augmentation DOES run here (this
        # sidecar has a `modelId` but no `description`) -- offline, so it
        # changes nothing and never marks "checked" (transient-retry rule).
        def _fake_by_id(*args, **kwargs):
            return {"reason": "offline", "offline_reason": "timeout", "message": "", "data": None}

        lookup.civitai_client.lookup_by_hash = _must_not_be_called
        lookup.civitai_client.lookup_model_by_id = _fake_by_id
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert result["reason"] == "found"
            assert result["source"] == "sidecar"
            assert result["data"]["base_model"] == "SDXL"
        finally:
            lookup.civitai_client.lookup_by_hash = previous_lookup
            lookup.civitai_client.lookup_model_by_id = previous_by_id
            restore()


def test_lookup_model_info_no_sidecar_fetches_hashes_and_writes_sidecar():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        with open(model_path, "wb") as fh:
            fh.write(b"some lora bytes")

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_lookup = civitai_client.lookup_by_hash
        previous_by_id = civitai_client.lookup_model_by_id
        seen_hashes = []

        def fake_lookup_by_hash(sha, **kwargs):
            seen_hashes.append(sha)
            return {
                "reason": "found", "offline_reason": None, "message": "",
                "data": {"modelId": 7, "id": 8, "baseModel": "Pony"},
            }

        # BUG 2's description-fallback augmentation runs on this "found"
        # result too (no `description` in the fixture, `modelId` present) --
        # offline here so it's a no-op, same reasoning as the sibling test
        # above.
        def _fake_by_id(*args, **kwargs):
            return {"reason": "offline", "offline_reason": "timeout", "message": "", "data": None}

        lookup.civitai_client.lookup_by_hash = fake_lookup_by_hash
        lookup.civitai_client.lookup_model_by_id = _fake_by_id
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert result["reason"] == "found"
            assert result["source"] == "civitai"
            assert result["data"]["base_model"] == "Pony"
            assert len(seen_hashes) == 1 and len(seen_hashes[0]) == 64  # a real sha256 hex digest

            # The raw response is now cached -- a SECOND lookup must hit the
            # sidecar and NOT call the network again.
            lookup.civitai_client.lookup_by_hash = _must_not_be_called_again
            result2 = lookup.lookup_model_info("loras", "a.safetensors")
            assert result2["reason"] == "found" and result2["source"] == "sidecar"
        finally:
            lookup.civitai_client.lookup_by_hash = previous_lookup
            lookup.civitai_client.lookup_model_by_id = previous_by_id
            restore()


def _must_not_be_called_again(*args, **kwargs):
    raise AssertionError("must use the freshly-written sidecar, not the network")


def test_lookup_model_info_offline_and_notfound_pass_through():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_lookup = civitai_client.lookup_by_hash
        try:
            lookup.civitai_client.lookup_by_hash = lambda sha, **kw: {
                "reason": "offline", "offline_reason": "timeout", "message": "Civitai timed out.", "data": None,
            }
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert result["reason"] == "offline" and result["offline_reason"] == "timeout"

            lookup.civitai_client.lookup_by_hash = lambda sha, **kw: {
                "reason": "notfound", "offline_reason": None, "message": "", "data": None,
            }
            result2 = lookup.lookup_model_info("loras", "a.safetensors")
            assert result2["reason"] == "notfound"
        finally:
            lookup.civitai_client.lookup_by_hash = previous_lookup
            restore()


def test_lookup_model_info_found_but_unparseable_degrades_to_notfound():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_lookup = civitai_client.lookup_by_hash
        try:
            lookup.civitai_client.lookup_by_hash = lambda sha, **kw: {
                "reason": "found", "offline_reason": None, "message": "", "data": {},  # parses to nothing
            }
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert result["reason"] == "notfound"
        finally:
            lookup.civitai_client.lookup_by_hash = previous_lookup
            restore()


# ---------------------------------------------------------------------------
# BUG 2 -- the model-id description fallback, wired into lookup_model_info.
# §7d-i (owner, 2026-07-30): `model_description`/`version_description` are
# now independent, first-class fields -- these tests exercise that
# independence through the full `lookup_model_info` orchestration, plus the
# per-field "checked" distinction the design doc calls for.
# ---------------------------------------------------------------------------


def test_lookup_model_info_fetches_model_description_fallback_when_missing_and_caches_it():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        # A sidecar with a modelId but NO model description -- the real
        # by-hash shape when the embedded `model` object is `{name, type,
        # nsfw, poi}`.
        sidecar.write_sidecar(model_path, {"modelId": 42, "id": 1, "baseModel": "SDXL", "model": {"name": "X"}})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_by_id = civitai_client.lookup_model_by_id
        seen_ids = []

        def fake_by_id(model_id, **kwargs):
            seen_ids.append(model_id)
            return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 42, "description": "The real write-up."}}

        lookup.civitai_client.lookup_model_by_id = fake_by_id
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert result["reason"] == "found"
            assert result["data"]["model_description"] == "The real write-up."
            assert result["data"]["model_description_checked"] is True
            assert seen_ids == [42]

            # Cached into the sidecar -- re-reading it directly shows the
            # description folded into `model`, plus the once-only marker.
            cached = sidecar.read_sidecar(model_path)
            assert cached["model"]["description"] == "The real write-up."
            assert cached["_wtn_model_description_checked"] is True

            # A SECOND call must NOT re-ask -- once-only cost.
            lookup.civitai_client.lookup_model_by_id = _must_not_be_called_again
            result2 = lookup.lookup_model_info("loras", "a.safetensors")
            assert result2["data"]["model_description"] == "The real write-up."
            assert result2["data"]["model_description_checked"] is True
        finally:
            lookup.civitai_client.lookup_model_by_id = previous_by_id
            restore()


# ---------------------------------------------------------------------------
# BUG 11b (2026-07-29 owner report), superseded by §7d-i: a VERSION
# description existing must NOT skip the model-id fallback fetch -- that was
# the actual root cause of author's-notes showing a changelog note ("Trained
# on preview3.") instead of the real write-up. Now that the two fields are
# fully independent there is no shared gate left to regress, but the
# behaviour is still exercised end-to-end.
# ---------------------------------------------------------------------------


def test_lookup_model_info_fetches_fallback_even_when_a_version_description_already_exists():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        # A version-level description IS present (a changelog note, like the
        # owner's real "Trained on preview3." example) -- and, per the real
        # by-hash shape, `model` has no `description` of its own.
        sidecar.write_sidecar(model_path, {
            "modelId": 42, "id": 1, "baseModel": "SDXL",
            "description": "Trained on preview3.",
            "model": {"name": "X", "type": "LORA", "nsfw": False, "poi": False},
        })

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_by_id = civitai_client.lookup_model_by_id
        seen_ids = []

        def fake_by_id(model_id, **kwargs):
            seen_ids.append(model_id)
            return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 42, "description": "The author's real write-up."}}

        lookup.civitai_client.lookup_model_by_id = fake_by_id
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert seen_ids == [42], "the fallback fetch MUST run even though a version description already exists"
            assert result["data"]["model_description"] == "The author's real write-up."
            assert result["data"]["version_description"] == "Trained on preview3.", "the version's own note is a first-class field, not discarded"
        finally:
            lookup.civitai_client.lookup_model_by_id = previous_by_id
            restore()


def test_lookup_model_info_only_version_description_when_fetch_genuinely_finds_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {
            "modelId": 42, "id": 1, "baseModel": "SDXL",
            "description": "Trained on preview3.",
            "model": {"name": "X", "type": "LORA", "nsfw": False, "poi": False},
        })

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_by_id = civitai_client.lookup_model_by_id
        seen_ids = []

        # The fetch runs (it must, per the test above) but genuinely finds
        # nothing usable -- a definitive miss, not a transient failure.
        def fake_by_id(model_id, **kwargs):
            seen_ids.append(model_id)
            return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 42}}  # no description field

        lookup.civitai_client.lookup_model_by_id = fake_by_id
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert seen_ids == [42], "only a version description present must still attempt the model-id fetch"
            assert "model_description" not in result["data"], "genuinely absent -- not empty, not a stand-in for the version note"
            assert result["data"]["version_description"] == "Trained on preview3."
            # A definitive (if empty) answer -- checked, not merely unasked.
            assert result["data"]["model_description_checked"] is True
        finally:
            lookup.civitai_client.lookup_model_by_id = previous_by_id
            restore()


def test_lookup_model_info_only_model_description_leaves_version_description_absent():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        # No version-level `description` at all -- only the model's own.
        sidecar.write_sidecar(model_path, {
            "modelId": 42, "id": 1, "baseModel": "SDXL",
            "model": {"name": "X", "description": "The author's real write-up."},
        })

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert result["data"]["model_description"] == "The author's real write-up."
            assert "version_description" not in result["data"]
            assert result["data"]["model_description_checked"] is True
        finally:
            restore()


def test_lookup_model_info_neither_description_is_distinguishable_from_not_yet_checked():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"modelId": 42, "id": 1, "baseModel": "SDXL"})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_by_id = civitai_client.lookup_model_by_id
        try:
            # A transient failure -- Civitai never gave a definitive answer,
            # so this is "not yet checked", not "confirmed absent".
            lookup.civitai_client.lookup_model_by_id = lambda model_id, **kw: {
                "reason": "offline", "offline_reason": "timeout", "message": "", "data": None,
            }
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert "model_description" not in result["data"]
            assert "version_description" not in result["data"]
            assert result["data"]["model_description_checked"] is False, "a transient failure must read as unchecked, not confirmed-absent"

            # Now Civitai gives a DEFINITIVE (if empty) answer -- confirmed
            # absent, distinguishable from the unchecked state above.
            lookup.civitai_client.lookup_model_by_id = lambda model_id, **kw: {
                "reason": "found", "offline_reason": None, "message": "", "data": {"id": 42},
            }
            result2 = lookup.lookup_model_info("loras", "a.safetensors")
            assert "model_description" not in result2["data"]
            assert result2["data"]["model_description_checked"] is True, "a definitive miss must read as checked, not unchecked forever"
        finally:
            lookup.civitai_client.lookup_model_by_id = previous_by_id
            restore()


def test_lookup_model_info_version_description_present_with_no_model_id_at_all():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        # No modelId at all -- there is no fallback fetch to ever run, so
        # `model_description_checked` is True (nothing further to learn),
        # even though `model_description` itself is absent.
        sidecar.write_sidecar(model_path, {"id": 1, "baseModel": "SDXL", "description": "Trained on preview3."})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert result["data"]["version_description"] == "Trained on preview3."
            assert "model_description" not in result["data"]
            assert result["data"]["model_description_checked"] is True
        finally:
            restore()


def test_lookup_model_info_description_fallback_skipped_when_cached_only():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"modelId": 42, "id": 1, "baseModel": "SDXL"})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_by_id = civitai_client.lookup_model_by_id

        def _must_not_run(*args, **kwargs):
            raise AssertionError("cached_only must never reach the model-id fallback fetch either")

        lookup.civitai_client.lookup_model_by_id = _must_not_run
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors", cached_only=True)
            assert result["reason"] == "found"
            assert "model_description" not in result["data"]
            assert result["data"]["model_description_checked"] is False, "cached_only never asks, so this must read as unchecked"
        finally:
            lookup.civitai_client.lookup_model_by_id = previous_by_id
            restore()


def test_lookup_model_info_description_fallback_transient_offline_does_not_mark_checked():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"modelId": 42, "id": 1, "baseModel": "SDXL"})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_by_id = civitai_client.lookup_model_by_id
        calls = []

        def fake_by_id(model_id, **kwargs):
            calls.append(model_id)
            return {"reason": "offline", "offline_reason": "timeout", "message": "", "data": None}

        lookup.civitai_client.lookup_model_by_id = fake_by_id
        try:
            lookup.lookup_model_info("loras", "a.safetensors")
            lookup.lookup_model_info("loras", "a.safetensors")
            assert len(calls) == 2, "a transient offline failure must NOT set the once-only marker -- retry on the next open"
            cached = sidecar.read_sidecar(model_path)
            assert "_wtn_model_description_checked" not in cached
        finally:
            lookup.civitai_client.lookup_model_by_id = previous_by_id
            restore()


def test_lookup_model_info_sidecar_round_trip_preserves_both_descriptions():
    # §7d-i: "both cached in the sidecar, so a second open costs nothing and
    # neither triggers a refetch" -- exercised through the full
    # `lookup_model_info` orchestration (a raw civitai "found" response ->
    # sidecar write -> a fresh, cache-only-style re-read with the model-id
    # fetch made to blow up if it's ever reached again).
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        with open(model_path, "wb") as fh:
            fh.write(b"some lora bytes")

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_lookup = civitai_client.lookup_by_hash
        previous_by_id = civitai_client.lookup_model_by_id

        def fake_lookup_by_hash(sha, **kwargs):
            return {
                "reason": "found", "offline_reason": None, "message": "",
                "data": {
                    "modelId": 7, "id": 8, "baseModel": "Pony",
                    "description": "Trained on preview3.",
                    "model": {"name": "X", "type": "LORA", "nsfw": False, "poi": False},
                },
            }

        def fake_by_id(model_id, **kwargs):
            return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": model_id, "description": "The author's real write-up."}}

        lookup.civitai_client.lookup_by_hash = fake_lookup_by_hash
        lookup.civitai_client.lookup_model_by_id = fake_by_id
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors")
            assert result["source"] == "civitai"
            assert result["data"]["model_description"] == "The author's real write-up."
            assert result["data"]["version_description"] == "Trained on preview3."

            # Second open: must come straight from the sidecar, no fetch of
            # either kind reached again, and BOTH fields survive intact.
            lookup.civitai_client.lookup_by_hash = _must_not_be_called_again
            lookup.civitai_client.lookup_model_by_id = _must_not_be_called_again
            result2 = lookup.lookup_model_info("loras", "a.safetensors")
            assert result2["source"] == "sidecar"
            assert result2["data"]["model_description"] == "The author's real write-up."
            assert result2["data"]["version_description"] == "Trained on preview3."
            assert result2["data"]["model_description_checked"] is True
        finally:
            lookup.civitai_client.lookup_by_hash = previous_lookup
            lookup.civitai_client.lookup_model_by_id = previous_by_id
            restore()


def test_lookup_model_info_cached_only_with_a_sidecar_returns_found_and_never_touches_network():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"modelId": 1, "id": 2, "baseModel": "SDXL"})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_lookup = civitai_client.lookup_by_hash
        previous_hash = hashing.sha256_file

        def _network_must_not_run(*args, **kwargs):
            raise AssertionError("network lookup must not run when a sidecar is cached")

        def _hash_must_not_run(*args, **kwargs):
            raise AssertionError("hashing must not run when a sidecar is cached")

        lookup.civitai_client.lookup_by_hash = _network_must_not_run
        lookup.hashing.sha256_file = _hash_must_not_run
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors", cached_only=True)
            assert result["reason"] == "found"
            assert result["source"] == "sidecar"
            assert result["data"]["base_model"] == "SDXL"

            # `cached_only` WINS over `force_refresh` -- the cache is still
            # checked (and the network still never touched) even if a caller
            # asked for a refresh at the same time.
            result2 = lookup.lookup_model_info("loras", "a.safetensors", force_refresh=True, cached_only=True)
            assert result2["reason"] == "found" and result2["source"] == "sidecar"
        finally:
            lookup.civitai_client.lookup_by_hash = previous_lookup
            lookup.hashing.sha256_file = previous_hash
            restore()


def test_lookup_model_info_cached_only_with_no_sidecar_degrades_offline_civitai_disabled_before_hashing():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        with open(model_path, "wb") as fh:
            fh.write(b"some lora bytes")  # NOT empty -- a real hash would succeed, proving it never ran

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_lookup = civitai_client.lookup_by_hash
        previous_hash = hashing.sha256_file

        def _network_must_not_run(*args, **kwargs):
            raise AssertionError("cached_only must never reach civitai_client.lookup_by_hash")

        def _hash_must_not_run(*args, **kwargs):
            raise AssertionError("cached_only must return BEFORE hashing.sha256_file is ever reached")

        lookup.civitai_client.lookup_by_hash = _network_must_not_run
        lookup.hashing.sha256_file = _hash_must_not_run
        try:
            result = lookup.lookup_model_info("loras", "a.safetensors", cached_only=True)
            assert result["reason"] == "offline"
            assert result["offline_reason"] == "civitai_disabled"
            assert result["data"] is None
        finally:
            lookup.civitai_client.lookup_by_hash = previous_lookup
            lookup.hashing.sha256_file = previous_hash
            restore()


def test_lookup_impl_passes_cached_only_through_to_lookup_model_info():
    calls = []

    def fake_lookup_model_info(kind, name, *, force_refresh=False, cached_only=False):
        calls.append((kind, name, force_refresh, cached_only))
        return {"reason": "offline", "offline_reason": "civitai_disabled", "message": "", "data": None}

    previous = mb_api.lookup_mod.lookup_model_info
    mb_api.lookup_mod.lookup_model_info = fake_lookup_model_info
    try:
        result = mb_api.lookup_impl({"kind": "loras", "name": "a.safetensors", "cached_only": True})
        assert result["offline_reason"] == "civitai_disabled"
        assert calls == [("loras", "a.safetensors", False, True)]
    finally:
        mb_api.lookup_mod.lookup_model_info = previous


def test_forget_cached():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"modelId": 1})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            assert lookup.forget_cached("loras", "a.safetensors") is True
            assert sidecar.read_sidecar(model_path) is None
        finally:
            restore()


def test_forget_cached_unresolvable_model_returns_false():
    assert lookup.forget_cached("../../etc", "passwd") is False


# ---------------------------------------------------------------------------
# api.py -- pure route impls: always a `reason`, whitelist before anything
# touches folder_paths.
# ---------------------------------------------------------------------------


def test_list_models_impl_rejects_traversal_kind_without_folder_paths():
    result = mb_api.list_models_impl({"kind": "../../etc"})
    assert result["reason"] == "invalid_kind"
    assert result["models"] == []


def test_lookup_impl_rejects_traversal_kind_without_folder_paths():
    result = mb_api.lookup_impl({"kind": "../../etc", "name": "passwd"})
    assert result["reason"] == "invalid_kind"


def test_forget_impl_rejects_traversal_kind_without_folder_paths():
    result = mb_api.forget_impl({"kind": "../../etc", "name": "passwd"})
    assert result["reason"] == "invalid_kind"


def test_list_models_impl_missing_kind_key_is_invalid():
    assert mb_api.list_models_impl({})["reason"] == "invalid_kind"
    assert mb_api.list_models_impl(None)["reason"] == "invalid_kind"


def test_list_models_impl_valid_kind_delegates_to_local_list_models():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        open(os.path.join(loras_root, "a.safetensors"), "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = mb_api.list_models_impl({"kind": "loras"})
            assert result["reason"] == "ok"
            assert [m["name"] for m in result["models"]] == ["a.safetensors"]
        finally:
            restore()


def test_list_models_impl_carries_civitai_name_through_when_a_sidecar_has_one():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"model": {"name": "Realistic Skin Detail"}})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = mb_api.list_models_impl({"kind": "loras"})
            assert result["reason"] == "ok"
            assert result["models"][0]["civitai_name"] == "Realistic Skin Detail"
        finally:
            restore()


def test_forget_impl_valid_kind_returns_ok_with_deleted_flag():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"modelId": 1})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = mb_api.forget_impl({"kind": "loras", "name": "a.safetensors"})
            assert result == {"reason": "ok", "deleted": True}
        finally:
            restore()


# ---------------------------------------------------------------------------
# remove.py -- "Remove an installed model" (docs/TODO.md, owner decisions
# taken 2026-07-30). The path guard IS the feature, so every adversarial
# case below asserts BOTH that the delete was refused (`reason != "ok"`)
# AND that the would-be target still exists on disk afterwards -- and each
# runs across every kind the guard is generic over (`loras`/`checkpoints`/
# `unet`), not just `loras`, per the task's own instruction.
# ---------------------------------------------------------------------------

# `(kind, folder_key)` pairs -- `unet`'s own `folder_paths` key differs from
# its `kind` name (`kinds.KIND_TO_FOLDER`'s own docstring), same pairing
# convention `test_resolve_model_path_traversal_guard_covers_the_newly_active_checkpoints_and_unet_kinds` above already uses.
_DELETE_TEST_KINDS = (("loras", "loras"), ("checkpoints", "checkpoints"), ("unet", "diffusion_models"))


def test_delete_model_refuses_unwhitelisted_kind_without_touching_folder_paths():
    # No folder_paths stub installed at all -- proves the whitelist
    # short-circuits before `local.resolve_model_path` ever imports it.
    assert remove.delete_model("../../etc", "passwd")["reason"] != "ok"
    assert remove.delete_model("not-a-real-kind", "a.safetensors")["reason"] != "ok"


def test_delete_model_refuses_a_traversal_name_and_leaves_the_target_untouched():
    for kind, folder_key in _DELETE_TEST_KINDS:
        with tempfile.TemporaryDirectory() as tmp:
            model_root = os.path.join(tmp, folder_key)
            secret_dir = os.path.join(tmp, "secret")
            os.makedirs(model_root)
            os.makedirs(secret_dir)
            secret_path = os.path.join(secret_dir, "secret.safetensors")
            open(secret_path, "wb").close()

            restore = _install_fake_folder_paths(
                roots_by_folder={folder_key: [model_root]},
                names_by_folder={folder_key: []},
            )
            try:
                traversal_name = os.path.join("..", "secret", "secret.safetensors")
                assert os.path.isfile(os.path.join(model_root, traversal_name)), kind
                result = remove.delete_model(kind, traversal_name)
                assert result["reason"] != "ok", (kind, result)
                assert result["removed"] == []
                assert os.path.isfile(secret_path), kind
            finally:
                restore()


def test_delete_model_refuses_an_absolute_path_as_name():
    assert os.path.isfile("/etc/passwd"), "test platform assumption (POSIX /etc/passwd)"
    for kind, folder_key in _DELETE_TEST_KINDS:
        with tempfile.TemporaryDirectory() as tmp:
            model_root = os.path.join(tmp, folder_key)
            os.makedirs(model_root)
            restore = _install_fake_folder_paths(
                roots_by_folder={folder_key: [model_root]},
                names_by_folder={folder_key: []},
            )
            try:
                result = remove.delete_model(kind, "/etc/passwd")
                assert result["reason"] != "ok", (kind, result)
            finally:
                restore()
    assert os.path.isfile("/etc/passwd")


def test_delete_model_refuses_a_windows_separator_name():
    for kind, folder_key in _DELETE_TEST_KINDS:
        with tempfile.TemporaryDirectory() as tmp:
            model_root = os.path.join(tmp, folder_key)
            os.makedirs(model_root)
            restore = _install_fake_folder_paths(
                roots_by_folder={folder_key: [model_root]},
                names_by_folder={folder_key: []},
            )
            try:
                for hostile in (
                    "..\\..\\..\\Windows\\System32\\drivers\\etc\\hosts",
                    "..\\secret.txt",
                    "C:\\Windows\\System32\\config\\SAM",
                ):
                    result = remove.delete_model(kind, hostile)
                    assert result["reason"] != "ok", (kind, hostile, result)
            finally:
                restore()


def test_delete_model_refuses_a_symlink_escaping_the_models_root():
    for kind, folder_key in _DELETE_TEST_KINDS:
        with tempfile.TemporaryDirectory() as tmp:
            model_root = os.path.join(tmp, folder_key)
            secret_dir = os.path.join(tmp, "secret")
            os.makedirs(model_root)
            os.makedirs(secret_dir)
            secret_path = os.path.join(secret_dir, "secret.safetensors")
            open(secret_path, "wb").close()
            link_path = os.path.join(model_root, "link.safetensors")
            os.symlink(secret_path, link_path)

            restore = _install_fake_folder_paths(
                roots_by_folder={folder_key: [model_root]},
                names_by_folder={folder_key: ["link.safetensors"]},
            )
            try:
                result = remove.delete_model(kind, "link.safetensors")
                assert result["reason"] != "ok", (kind, result)
                assert result["removed"] == []
                assert os.path.isfile(secret_path), kind
                assert os.path.islink(link_path), kind
            finally:
                restore()


def test_delete_model_refuses_a_directory():
    for kind, folder_key in _DELETE_TEST_KINDS:
        with tempfile.TemporaryDirectory() as tmp:
            model_root = os.path.join(tmp, folder_key)
            os.makedirs(model_root)
            subdir = os.path.join(model_root, "adir")
            os.makedirs(subdir)

            restore = _install_fake_folder_paths(
                roots_by_folder={folder_key: [model_root]},
                names_by_folder={folder_key: ["adir"]},
            )
            try:
                result = remove.delete_model(kind, "adir")
                assert result["reason"] != "ok", (kind, result)
                assert result["removed"] == []
                assert os.path.isdir(subdir), kind
            finally:
                restore()


def test_delete_model_not_found_for_a_nonexistent_model():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []},
        )
        try:
            result = remove.delete_model("loras", "nope.safetensors")
            assert result == {
                "reason": "not_found",
                "message": "That model file could not be found locally.",
                "removed": [],
            }
        finally:
            restore()


def test_delete_model_happy_path_deletes_model_sidecar_and_preview():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"modelId": 1})
        preview_path = os.path.join(loras_root, "a.preview.png")
        open(preview_path, "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = remove.delete_model("loras", "a.safetensors")
            assert result["reason"] == "ok"
            assert sorted(result["removed"]) == ["model", "preview", "sidecar"]
            assert not os.path.isfile(model_path)
            assert not os.path.isfile(sidecar.sidecar_path(model_path))
            assert not os.path.isfile(preview_path)
        finally:
            restore()


def test_delete_model_missing_sidecar_and_preview_is_not_an_error():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = remove.delete_model("loras", "a.safetensors")
            assert result == {"reason": "ok", "message": "", "removed": ["model"]}
            assert not os.path.isfile(model_path)
        finally:
            restore()


def test_delete_model_write_error_when_os_remove_fails_never_touches_sidecar_or_preview():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        sidecar.write_sidecar(model_path, {"modelId": 1})

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        previous_remove = os.remove

        def failing_remove(path):
            if path == model_path:
                raise OSError("permission denied (simulated)")
            previous_remove(path)

        os.remove = failing_remove
        try:
            result = remove.delete_model("loras", "a.safetensors")
            assert result["reason"] == "write_error"
            assert result["removed"] == []
            # The model file itself failed to delete -- nothing else was
            # touched, so its sidecar must still be there too.
            assert os.path.isfile(sidecar.sidecar_path(model_path))
        finally:
            os.remove = previous_remove
            restore()


def test_delete_model_impl_rejects_traversal_kind_without_folder_paths():
    result = mb_api.delete_model_impl({"kind": "../../etc", "name": "passwd"})
    assert result["reason"] == "invalid_kind"
    assert result["removed"] == []


def test_delete_model_impl_missing_kind_key_is_invalid():
    assert mb_api.delete_model_impl({})["reason"] == "invalid_kind"
    assert mb_api.delete_model_impl(None)["reason"] == "invalid_kind"


def test_delete_model_impl_valid_kind_delegates_to_remove_delete_model():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = mb_api.delete_model_impl({"kind": "loras", "name": "a.safetensors"})
            assert result == {"reason": "ok", "message": "", "removed": ["model"]}
            assert not os.path.isfile(model_path)
        finally:
            restore()


# ---------------------------------------------------------------------------
# lookup.save_preview -- the ⓘ backfill's own preview save (docs/lora-
# loader-design.md §7c-iv, "the ⓘ backfill must save the image too") + its
# `save_preview_impl` route wrapper.
# ---------------------------------------------------------------------------


def test_save_preview_not_found_for_an_unresolvable_model():
    result = lookup.save_preview("../../etc", "passwd", "https://image.civitai.com/x.jpeg")
    assert result == {
        "reason": "not_found",
        "message": "That model file could not be found locally.",
        "saved": False,
        "detail": None,
        "path": None,
    }


def test_save_preview_no_url_saves_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            def _must_not_be_called(*args, **kwargs):
                raise AssertionError("no preview_url must never reach the opener")

            for missing in (None, "", 42):
                result = lookup.save_preview("loras", "a.safetensors", missing, opener=_must_not_be_called)
                assert result == {"reason": "ok", "message": "", "saved": False, "detail": "no_url", "path": None}
            assert local.find_preview_path(model_path) is None
        finally:
            restore()


def test_save_preview_never_overwrites_an_existing_preview():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        preview_path = os.path.join(loras_root, "a.preview.png")
        with open(preview_path, "wb") as fh:
            fh.write(b"existing-bytes")

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            def _must_not_be_called(*args, **kwargs):
                raise AssertionError("must never fetch when a preview already exists")

            result = lookup.save_preview(
                "loras", "a.safetensors", "https://image.civitai.com/x.jpeg", opener=_must_not_be_called,
            )
            assert result == {
                "reason": "ok", "message": "", "saved": False, "detail": "already_present", "path": None,
            }
            with open(preview_path, "rb") as fh:
                assert fh.read() == b"existing-bytes"
        finally:
            restore()


def test_save_preview_fetch_failure_is_a_clean_no_op():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            def raising_opener(url, timeout):
                raise urllib.error.URLError("no route to host")

            result = lookup.save_preview(
                "loras", "a.safetensors", "https://image.civitai.com/x.jpeg", opener=raising_opener,
            )
            assert result == {"reason": "ok", "message": "", "saved": False, "detail": "fetch_failed", "path": None}
            assert local.find_preview_path(model_path) is None
        finally:
            restore()


def test_save_preview_happy_path_writes_the_preview_file():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            def opener(url, timeout):
                return _FakeDownloadResponse(b"\x89PNG-fake-bytes", headers={"Content-Type": "image/png"})

            result = lookup.save_preview(
                "loras", "a.safetensors", "https://image.civitai.com/xyz/original=true/1.png", opener=opener,
            )
            expected_path = os.path.join(loras_root, "a.preview.png")
            assert result == {"reason": "ok", "message": "", "saved": True, "detail": None, "path": expected_path}
            assert local.find_preview_path(model_path) == expected_path
            with open(expected_path, "rb") as fh:
                assert fh.read() == b"\x89PNG-fake-bytes"
        finally:
            restore()


def test_save_preview_refuses_the_same_hostile_inputs_as_delete():
    # Same kind whitelist / traversal / symlink-escape guard as
    # `remove.delete_model` above, since both go through the SAME
    # `local.resolve_model_path` -- proven here rather than assumed.
    result = lookup.save_preview("../../etc", "passwd", "https://image.civitai.com/x.jpeg")
    assert result["reason"] == "not_found"
    assert result["saved"] is False

    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        secret_dir = os.path.join(tmp, "secret")
        os.makedirs(loras_root)
        os.makedirs(secret_dir)
        secret_path = os.path.join(secret_dir, "secret.safetensors")
        open(secret_path, "wb").close()

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": []},
        )
        try:
            traversal_name = os.path.join("..", "secret", "secret.safetensors")

            def _must_not_be_called(*args, **kwargs):
                raise AssertionError("a hostile name must never reach the fetch")

            result = lookup.save_preview(
                "loras", traversal_name, "https://image.civitai.com/x.jpeg", opener=_must_not_be_called,
            )
            assert result["reason"] == "not_found"
            assert result["saved"] is False
        finally:
            restore()


def test_save_preview_impl_rejects_traversal_kind_without_folder_paths():
    result = mb_api.save_preview_impl({"kind": "../../etc", "name": "passwd", "preview_url": "https://x/1.png"})
    assert result["reason"] == "invalid_kind"
    assert result["saved"] is False


def test_save_preview_impl_missing_kind_key_is_invalid():
    assert mb_api.save_preview_impl({})["reason"] == "invalid_kind"
    assert mb_api.save_preview_impl(None)["reason"] == "invalid_kind"


def test_save_preview_impl_valid_kind_delegates_to_lookup_save_preview():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = mb_api.save_preview_impl({"kind": "loras", "name": "a.safetensors", "preview_url": None})
            assert result == {"reason": "ok", "message": "", "saved": False, "detail": "no_url", "path": None}
        finally:
            restore()


# ---------------------------------------------------------------------------
# local.is_preview_provably_corrupt / lookup.save_preview's 2026-08-05
# narrowing -- "save_preview may replace a preview it can PROVE is corrupt".
# Reuses the SAME real truncated/valid PNG fixtures `0489628` built for
# api.py's own undecodable-preview fix (`_build_minimal_png_bytes`/
# `_truncate_png_bytes`/`_png_chunk_walk_or_raise`, defined further below in
# this file -- referenced here only at TEST-RUN time, well after the whole
# module has finished loading, same as every other forward reference in this
# file's own `ALL_TESTS` list) -- this is the SAME failure shape (a
# decodable header, missing trailing bytes), just proven through a header/
# verify-level decode (`.verify()`) rather than a full decode-and-re-encode
# (`.open()+.thumbnail()+.save()`, `api.py`'s own job, untouched by this fix).
# ---------------------------------------------------------------------------


class _VerifyOnlyPngImage:
    """A minimal stand-in for what `Image.open(path).verify()` needs --
    `.verify()` performs the REAL chunk walk (`_png_chunk_walk_or_raise`,
    below) against the bytes `.open()` already read; `.close()` is a no-op
    recorded for inspection."""

    def __init__(self, data: bytes):
        self._data = data
        self.verify_calls = 0
        self.closed = False

    def verify(self):
        self.verify_calls += 1
        _png_chunk_walk_or_raise(self._data)

    def close(self):
        self.closed = True


class _RealisticPngVerifyImageModule:
    """Stands in for `PIL.Image` for `local.is_preview_provably_corrupt`'s
    own decode step -- `.open(path)` reads the REAL file at `path` (real
    Pillow's own `Image.open` also accepts a path, not just a file object)
    and returns a `_VerifyOnlyPngImage` bound to those exact bytes, so a
    genuinely truncated real PNG fixture exercises the actual failure mode
    this fix is about (raises from `.verify()`), and a genuinely valid one
    actually succeeds -- same realism precedent as `_RealisticPngImageModule`
    (further below) already established for `api.py`'s own decode path,
    applied here to `.verify()` instead of a full decode+re-encode.
    """

    def __init__(self):
        self.open_calls = 0
        self.last_image = None

    def open(self, path):
        self.open_calls += 1
        with open(path, "rb") as fh:
            data = fh.read()
        self.last_image = _VerifyOnlyPngImage(data)
        return self.last_image


def test_is_preview_provably_corrupt_true_for_a_genuinely_truncated_real_png_fixture():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        with open(path, "wb") as fh:
            fh.write(_truncate_png_bytes(_build_minimal_png_bytes()))

        module = _RealisticPngVerifyImageModule()
        assert local.is_preview_provably_corrupt(path, image_module=module) is True
        assert module.open_calls == 1
        assert module.last_image.closed is True  # never leaves the handle open


def test_is_preview_provably_corrupt_false_for_a_genuinely_valid_real_png_fixture():
    # Guards the fixture/fake itself: if this failed, the truncated-file
    # test above would prove nothing (a fake that always raises would
    # "pass" it too).
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        with open(path, "wb") as fh:
            fh.write(_build_minimal_png_bytes())

        module = _RealisticPngVerifyImageModule()
        assert local.is_preview_provably_corrupt(path, image_module=module) is False
        assert module.last_image.verify_calls == 1


def test_is_preview_provably_corrupt_none_when_pillow_unavailable():
    # No `image_module` injected -- genuinely exercises this environment's
    # real absence of Pillow (verified elsewhere in this suite: `import PIL`
    # fails here). `None`, never `True` -- "cannot tell" must not be
    # mistaken for "proven corrupt" even against a genuinely corrupt file.
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        with open(path, "wb") as fh:
            fh.write(_truncate_png_bytes(_build_minimal_png_bytes()))

        assert local.is_preview_provably_corrupt(path) is None


def test_save_preview_replaces_a_provably_corrupt_existing_preview():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        preview_path = os.path.join(loras_root, "a.preview.png")
        with open(preview_path, "wb") as fh:
            fh.write(_truncate_png_bytes(_build_minimal_png_bytes()))

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            def opener(url, timeout):
                return _FakeDownloadResponse(b"\x89PNG-fresh-complete-bytes", headers={"Content-Type": "image/png"})

            result = lookup.save_preview(
                "loras", "a.safetensors", "https://image.civitai.com/xyz/original=true/1.png",
                opener=opener, image_module=_RealisticPngVerifyImageModule(),
            )
            assert result == {
                "reason": "ok", "message": "", "saved": True, "detail": "replaced_corrupt", "path": preview_path,
            }
            with open(preview_path, "rb") as fh:
                assert fh.read() == b"\x89PNG-fresh-complete-bytes"
            assert not os.path.isfile(preview_path + ".part")
        finally:
            restore()


def test_save_preview_never_touches_a_valid_existing_preview_even_with_pillow_available():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        preview_path = os.path.join(loras_root, "a.preview.png")
        valid_bytes = _build_minimal_png_bytes()
        with open(preview_path, "wb") as fh:
            fh.write(valid_bytes)

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            def _must_not_be_called(*args, **kwargs):
                raise AssertionError("a genuinely valid existing preview must never be fetched over")

            result = lookup.save_preview(
                "loras", "a.safetensors", "https://image.civitai.com/x.jpeg",
                opener=_must_not_be_called, image_module=_RealisticPngVerifyImageModule(),
            )
            assert result == {
                "reason": "ok", "message": "", "saved": False, "detail": "already_present", "path": None,
            }
            with open(preview_path, "rb") as fh:
                assert fh.read() == valid_bytes
        finally:
            restore()


def test_save_preview_pillow_absent_leaves_a_corrupt_existing_preview_untouched():
    # THE constraint-1 regression: Pillow simply being absent must be
    # treated exactly like "proven fine", never like "proven corrupt" --
    # getting this backwards would destroy a good preview on any install
    # without Pillow. No `image_module` injected -- genuine absence of
    # Pillow in this environment, against a genuinely (not just nominally)
    # corrupt file.
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        preview_path = os.path.join(loras_root, "a.preview.png")
        truncated_bytes = _truncate_png_bytes(_build_minimal_png_bytes())
        with open(preview_path, "wb") as fh:
            fh.write(truncated_bytes)

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            def _must_not_be_called(*args, **kwargs):
                raise AssertionError("Pillow absent must never trigger a replacement fetch")

            result = lookup.save_preview(
                "loras", "a.safetensors", "https://image.civitai.com/x.jpeg", opener=_must_not_be_called,
            )
            assert result == {
                "reason": "ok", "message": "", "saved": False, "detail": "already_present", "path": None,
            }
            with open(preview_path, "rb") as fh:
                assert fh.read() == truncated_bytes
        finally:
            restore()


def test_save_preview_failed_replacement_fetch_leaves_the_corrupt_file_intact():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        preview_path = os.path.join(loras_root, "a.preview.png")
        truncated_bytes = _truncate_png_bytes(_build_minimal_png_bytes())
        with open(preview_path, "wb") as fh:
            fh.write(truncated_bytes)

        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            def raising_opener(url, timeout):
                raise urllib.error.URLError("no route to host")

            result = lookup.save_preview(
                "loras", "a.safetensors", "https://image.civitai.com/x.jpeg",
                opener=raising_opener, image_module=_RealisticPngVerifyImageModule(),
            )
            assert result == {"reason": "ok", "message": "", "saved": False, "detail": "fetch_failed", "path": None}
            # Fetch-first, never delete-before-replace (`download.
            # fetch_preview_image`'s own `.part`-then-`os.replace`): a failed
            # fetch leaves the corrupt file EXACTLY as it was, and no `.part`
            # scratch file survives either.
            with open(preview_path, "rb") as fh:
                assert fh.read() == truncated_bytes
            assert not os.path.isfile(preview_path + ".part")
        finally:
            restore()


def test_thumb_path_impl_rejects_traversal_kind_without_folder_paths():
    result = mb_api.thumb_path_impl({"kind": "../../etc", "name": "passwd"})
    assert result["reason"] == "invalid_kind"
    assert result["path"] is None


def test_thumb_path_impl_missing_kind_key_is_invalid():
    assert mb_api.thumb_path_impl({})["reason"] == "invalid_kind"
    assert mb_api.thumb_path_impl(None)["reason"] == "invalid_kind"


def test_thumb_path_impl_unresolvable_name_is_not_found():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": []},
        )
        try:
            result = mb_api.thumb_path_impl({"kind": "loras", "name": "does-not-exist.safetensors"})
            assert result["reason"] == "not_found"
            assert result["path"] is None
        finally:
            restore()


def test_thumb_path_impl_no_preview_next_to_a_real_file():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        open(os.path.join(loras_root, "a.safetensors"), "wb").close()
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = mb_api.thumb_path_impl({"kind": "loras", "name": "a.safetensors"})
            assert result["reason"] == "no_preview"
            assert result["path"] is None
        finally:
            restore()


def test_thumb_path_impl_ok_when_a_preview_file_sits_next_to_it():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        model_path = os.path.join(loras_root, "a.safetensors")
        open(model_path, "wb").close()
        preview_path = os.path.join(loras_root, "a.preview.png")
        open(preview_path, "wb").close()
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": ["a.safetensors"]},
        )
        try:
            result = mb_api.thumb_path_impl({"kind": "loras", "name": "a.safetensors"})
            assert result["reason"] == "ok"
            assert result["path"] == preview_path
        finally:
            restore()


def test_thumb_path_impl_rejects_a_traversal_name_same_guard_as_resolve_model_path():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        secret_dir = os.path.join(tmp, "secret")
        os.makedirs(loras_root)
        os.makedirs(secret_dir)
        open(os.path.join(secret_dir, "secret.safetensors"), "wb").close()
        restore = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root]},
            names_by_folder={"loras": []},
        )
        try:
            traversal_name = os.path.join("..", "secret", "secret.safetensors")
            result = mb_api.thumb_path_impl({"kind": "loras", "name": traversal_name})
            assert result["reason"] == "not_found"
            assert result["path"] is None
        finally:
            restore()


# ---------------------------------------------------------------------------
# `/thumb` downscale-on-serve (owner reversal, 2026-07-31): the saved
# preview is now the ORIGINAL image, so `downscale_thumb_bytes`/
# `thumb_bytes_impl` shrink it on the way OUT instead. Pillow is NOT
# importable in this environment (verified: `import PIL` fails here), so
# the no-Pillow fallback runs for REAL below (no monkeypatching needed --
# `_load_pillow_image_module()` genuinely returns `None` here), and the
# actual downscale PATH is exercised via the injected `image_module` seam
# with a small fake stub standing in for `PIL.Image`.
# ---------------------------------------------------------------------------


class _FakeThumbImage:
    """A minimal stand-in for a `PIL.Image.Image` -- just enough surface
    for `downscale_thumb_bytes` to call: `.format`, `.mode`, `.load()`,
    `.thumbnail((w, h))` (mutates `.size`, and -- like real Pillow -- NEVER
    enlarges past the source size), `.convert(mode)`, `.save(fh, format=)`.
    """

    def __init__(self, fmt: str, size, mode: str = "RGB"):
        self.format = fmt
        self.size = size
        self.mode = mode
        self.loaded = False
        self.thumbnail_calls = []
        self.converted_to = None

    def load(self):
        self.loaded = True

    def thumbnail(self, box):
        self.thumbnail_calls.append(box)
        max_edge = max(box)
        w, h = self.size
        longest = max(w, h)
        if longest <= max_edge:
            return  # real PIL contract: thumbnail() never enlarges
        scale = max_edge / float(longest)
        self.size = (max(1, int(w * scale)), max(1, int(h * scale)))

    def convert(self, mode):
        self.converted_to = mode
        self.mode = mode
        return self

    def save(self, fh, format=None):  # noqa: A002 - matches PIL's own kwarg name
        fh.write(f"FAKE:{format}:{self.size[0]}x{self.size[1]}:{self.mode}".encode())


class _FakeThumbImageModule:
    """Stand-in for `PIL.Image` -- `.open(io.BytesIO(...))` returns whatever
    single `_FakeThumbImage` this module was built with, ignoring the actual
    bytes (this test double is about exercising `downscale_thumb_bytes`'s
    OWN logic, not real image decoding)."""

    def __init__(self, image, *, raise_on_open=None):
        self._image = image
        self._raise_on_open = raise_on_open
        self.open_calls = 0

    def open(self, fh):
        self.open_calls += 1
        if self._raise_on_open is not None:
            raise self._raise_on_open
        return self._image


def test_downscale_thumb_bytes_returns_none_when_pillow_unavailable():
    # No `image_module` injected -- this genuinely exercises
    # `_load_pillow_image_module()` against this environment's real absence
    # of Pillow (verified: `import PIL` fails here), not a simulated one.
    assert mb_api.downscale_thumb_bytes(b"any bytes at all", 256) is None


def test_downscale_thumb_bytes_shrinks_using_the_injected_image_module():
    fake_image = _FakeThumbImage("PNG", (4096, 2048))
    fake_module = _FakeThumbImageModule(fake_image)

    result = mb_api.downscale_thumb_bytes(b"png-bytes", 256, image_module=fake_module)

    assert fake_module.open_calls == 1
    assert fake_image.loaded is True
    assert fake_image.thumbnail_calls == [(256, 256)]
    assert fake_image.size == (256, 128)  # aspect ratio preserved, longer edge clamped
    assert result == b"FAKE:PNG:256x128:RGB"


def test_downscale_thumb_bytes_never_upscales_a_smaller_source():
    # The source is already smaller than max_edge -- `.thumbnail()` (real
    # Pillow's own documented contract, mirrored by the fake above) must
    # not enlarge it.
    fake_image = _FakeThumbImage("JPEG", (64, 32))
    fake_module = _FakeThumbImageModule(fake_image)

    result = mb_api.downscale_thumb_bytes(b"jpeg-bytes", 256, image_module=fake_module)

    assert fake_image.size == (64, 32)
    assert result == b"FAKE:JPEG:64x32:RGB"


def test_downscale_thumb_bytes_converts_rgba_to_rgb_before_saving_as_jpeg():
    # JPEG has no alpha channel -- an RGBA source reported as JPEG format
    # needs an explicit conversion or a real `.save()` would raise.
    fake_image = _FakeThumbImage("JPEG", (512, 512), mode="RGBA")
    fake_module = _FakeThumbImageModule(fake_image)

    result = mb_api.downscale_thumb_bytes(b"jpeg-bytes", 256, image_module=fake_module)

    assert fake_image.converted_to == "RGB"
    assert result == b"FAKE:JPEG:256x256:RGB"


def test_downscale_thumb_bytes_returns_none_on_any_decode_failure():
    fake_module = _FakeThumbImageModule(None, raise_on_open=ValueError("corrupt"))
    assert mb_api.downscale_thumb_bytes(b"garbage", 256, image_module=fake_module) is None


# ---------------------------------------------------------------------------
# "An undecodable preview must behave like an absent one, not a broken
# image" (2026-08-04 fix). `3e02428` stopped previews being written
# truncated, but every preview SAVED BEFORE that fix can still be truncated
# on disk, forever -- and this route used to serve those broken bytes as a
# normal 200. These tests use a REAL, valid 1x1 PNG (built below, no PIL
# needed) cut short, rather than random bytes -- the owner's own measured
# symptom is "a decodable header, RIFF/PNG length fields included, with the
# trailing pixel data missing", and only a genuinely truncated real file
# exercises that exact shape (random bytes would fail differently, at the
# signature check, not partway through a chunk).
# ---------------------------------------------------------------------------


def _build_minimal_png_bytes() -> bytes:
    """A real, valid, decodable 1x1 RGB PNG -- hand-built with `struct`/
    `zlib` (both stdlib, no Pillow needed, which stays consistent with this
    file's own "Pillow is NOT importable in this environment" constraint).
    Not a synthetic/placeholder image: a real decoder (or the chunk-walking
    stand-in below) can walk it end to end."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))  # 1x1, 8-bit, RGB
    raw_scanline = b"\x00\xff\x00\x00"  # filter byte (none) + one RGB pixel
    idat = chunk(b"IDAT", zlib.compress(raw_scanline))
    iend = chunk(b"IEND", b"")
    return signature + ihdr + idat + iend


def _truncate_png_bytes(data: bytes) -> bytes:
    """Cuts `data` well before its own `IEND` trailer -- a decodable
    signature/header, chunk length fields promising more bytes than are
    actually present, exactly the shape `3e02428`'s write-side bug produced
    (the owner's own measurement: a RIFF/PNG header declaring 5,584,420
    bytes against 2,048,000 actually on disk)."""
    return data[:-16]


def _png_chunk_walk_or_raise(data: bytes) -> None:
    """A genuine (if minimal) PNG chunk walker -- not a length/random-bytes
    check -- standing in for Pillow's own decode step wherever Pillow itself
    is unavailable (this repo's whole test environment, verified elsewhere:
    `import PIL` fails here). Raises `ValueError` on anything a real decoder
    would also reject: a bad signature, a chunk header/body that runs past
    the end of `data`, or a file that never reaches its own `IEND` -- the
    exact failure this fix is about. Returns silently on a well-formed file.
    """
    signature = b"\x89PNG\r\n\x1a\n"
    if data[:8] != signature:
        raise ValueError("not a PNG signature")
    pos = 8
    saw_iend = False
    while pos < len(data):
        if pos + 8 > len(data):
            raise ValueError("truncated chunk header")
        length = int.from_bytes(data[pos:pos + 4], "big")
        tag = data[pos + 4:pos + 8]
        pos += 8
        if pos + length + 4 > len(data):
            raise ValueError("truncated chunk data")
        pos += length + 4  # chunk data + its trailing CRC
        if tag == b"IEND":
            saw_iend = True
            break
    if not saw_iend:
        raise ValueError("missing IEND -- truncated file")


class _RealisticPngImageModule:
    """Stands in for `PIL.Image` when Pillow IS (simulated as) installed --
    unlike `_FakeThumbImageModule` above, `.open()` doesn't just return a
    scripted image or raise a scripted exception: it actually walks the real
    bytes handed to it (`_png_chunk_walk_or_raise`), so a genuinely truncated
    real PNG fixture exercises the actual failure mode this fix is about,
    and a genuinely valid one actually succeeds."""

    def __init__(self):
        self.open_calls = 0

    def open(self, fh):
        self.open_calls += 1
        data = fh.read()
        _png_chunk_walk_or_raise(data)
        return _FakeThumbImage("PNG", (1, 1))


def test_downscale_thumb_bytes_decodes_a_genuinely_valid_real_png_fixture():
    # Guards the fixture/validator themselves: if this failed, the truncated
    # case below would prove nothing (a validator that always raises would
    # "pass" it too).
    valid = _build_minimal_png_bytes()
    result = mb_api.downscale_thumb_bytes(valid, 256, image_module=_RealisticPngImageModule())
    assert result == b"FAKE:PNG:1x1:RGB"


def test_downscale_thumb_bytes_returns_none_for_a_genuinely_truncated_real_png_fixture():
    truncated = _truncate_png_bytes(_build_minimal_png_bytes())
    result = mb_api.downscale_thumb_bytes(truncated, 256, image_module=_RealisticPngImageModule())
    assert result is None


def test_thumb_bytes_impl_returns_none_for_an_undecodable_file_and_never_rewrites_it():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        truncated = _truncate_png_bytes(_build_minimal_png_bytes())
        with open(path, "wb") as fh:
            fh.write(truncated)

        result = mb_api.thumb_bytes_impl(path, image_module=_RealisticPngImageModule())
        assert result is None

        # A GET must not mutate disk -- the file is repaired the ordinary
        # way (a later `savePreview`), never by this route.
        with open(path, "rb") as fh:
            assert fh.read() == truncated


def test_thumb_bytes_impl_caches_the_undecodable_outcome_and_never_redecodes():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        truncated = _truncate_png_bytes(_build_minimal_png_bytes())
        with open(path, "wb") as fh:
            fh.write(truncated)

        first = mb_api.thumb_bytes_impl(path, image_module=_RealisticPngImageModule())
        assert first is None

        # A second call for the SAME (path, mtime, max_edge) must hit the
        # cache -- a module that raises if ever touched proves it never
        # re-reads/re-decodes the file just to re-learn it's broken.
        def _must_not_be_called(fh):
            raise AssertionError("cache hit expected -- must not re-decode")

        poisoned_module = _FakeThumbImageModule(None)
        poisoned_module.open = _must_not_be_called
        second = mb_api.thumb_bytes_impl(path, image_module=poisoned_module)
        assert second is None


def test_thumb_bytes_impl_still_returns_downscaled_bytes_for_a_valid_real_png_fixture():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        valid = _build_minimal_png_bytes()
        with open(path, "wb") as fh:
            fh.write(valid)

        result = mb_api.thumb_bytes_impl(path, image_module=_RealisticPngImageModule())
        assert result == b"FAKE:PNG:1x1:RGB"


def test_thumb_bytes_impl_falls_back_to_the_original_bytes_when_pillow_unavailable_even_for_a_real_truncated_fixture():
    # The regression this fix must NOT introduce: Pillow simply being absent
    # (as opposed to installed-but-failing) must still silently serve the
    # untouched original -- otherwise every preview on a no-Pillow install
    # would start 404ing. No `image_module` injected -- this genuinely
    # exercises this environment's real absence of Pillow.
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        truncated = _truncate_png_bytes(_build_minimal_png_bytes())
        with open(path, "wb") as fh:
            fh.write(truncated)

        result = mb_api.thumb_bytes_impl(path)
        assert result == truncated


def test_thumb_bytes_impl_falls_back_to_the_original_bytes_when_pillow_unavailable():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        original = b"\x89PNG-fake-original-bytes"
        with open(path, "wb") as fh:
            fh.write(original)

        # No `image_module` injected -- real absence of Pillow here.
        result = mb_api.thumb_bytes_impl(path)
        assert result == original


def test_thumb_bytes_impl_uses_the_downscaled_bytes_and_never_rewrites_the_file():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        original = b"\x89PNG-fake-original-bytes"
        with open(path, "wb") as fh:
            fh.write(original)

        fake_image = _FakeThumbImage("PNG", (4096, 2048))
        fake_module = _FakeThumbImageModule(fake_image)

        result = mb_api.thumb_bytes_impl(path, max_edge=256, image_module=fake_module)
        assert result == b"FAKE:PNG:256x128:RGB"

        # Serve-time-only: the file on disk is untouched.
        with open(path, "rb") as fh:
            assert fh.read() == original


def test_thumb_bytes_impl_caches_by_path_mtime_and_max_edge():
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "a.preview.png")
        with open(path, "wb") as fh:
            fh.write(b"original-bytes")

        fake_image = _FakeThumbImage("PNG", (4096, 2048))
        fake_module = _FakeThumbImageModule(fake_image)
        first = mb_api.thumb_bytes_impl(path, max_edge=256, image_module=fake_module)
        assert fake_module.open_calls == 1

        # A second call for the SAME (path, mtime, max_edge) must hit the
        # cache -- an image module that raises if ever touched proves it.
        def _must_not_be_called(fh):
            raise AssertionError("cache hit expected -- must not re-decode")

        poisoned_module = _FakeThumbImageModule(None)
        poisoned_module.open = _must_not_be_called
        second = mb_api.thumb_bytes_impl(path, max_edge=256, image_module=poisoned_module)
        assert second == first

        # A DIFFERENT max_edge is a different cache key -- must re-decode.
        fake_image_2 = _FakeThumbImage("PNG", (4096, 2048))
        fake_module_2 = _FakeThumbImageModule(fake_image_2)
        third = mb_api.thumb_bytes_impl(path, max_edge=128, image_module=fake_module_2)
        assert fake_module_2.open_calls == 1
        assert third != first

        # Replacing the file (new mtime) must bust the cache too -- forced
        # via `os.utime` rather than a sleep, so this doesn't depend on the
        # filesystem's mtime resolution being finer than the test's timing.
        with open(path, "wb") as fh:
            fh.write(b"replaced-bytes")
        os.utime(path, (time.time() + 5, time.time() + 5))
        fake_image_3 = _FakeThumbImage("PNG", (100, 100))
        fake_module_3 = _FakeThumbImageModule(fake_image_3)
        fourth = mb_api.thumb_bytes_impl(path, max_edge=256, image_module=fake_module_3)
        assert fake_module_3.open_calls == 1


def test_thumb_cache_bounded_lru_evicts_the_oldest_entry():
    previous_max = mb_api._THUMB_CACHE_MAX_ENTRIES
    previous_cache = mb_api._thumb_downscale_cache
    mb_api._THUMB_CACHE_MAX_ENTRIES = 2
    mb_api._thumb_downscale_cache = collections.OrderedDict()
    try:
        mb_api._thumb_cache_put(("a", 1.0, 256), b"a")
        mb_api._thumb_cache_put(("b", 1.0, 256), b"b")
        mb_api._thumb_cache_put(("c", 1.0, 256), b"c")  # evicts "a" -- least recently used
        assert mb_api._thumb_cache_get(("a", 1.0, 256)) is None
        assert mb_api._thumb_cache_get(("b", 1.0, 256)) == b"b"
        assert mb_api._thumb_cache_get(("c", 1.0, 256)) == b"c"
        assert len(mb_api._thumb_downscale_cache) == 2
    finally:
        mb_api._THUMB_CACHE_MAX_ENTRIES = previous_max
        mb_api._thumb_downscale_cache = previous_cache


def test_every_impl_route_always_carries_a_reason_key():
    # A lightweight structural guarantee: whatever shape the payload is,
    # every impl function's result carries `reason` -- the contract the
    # aiohttp wrappers rely on to always answer HTTP 200. Deliberately only
    # unwhitelisted/garbage `kind`s here (no `folder_paths` stub in scope);
    # the valid-kind path is covered, WITH a stub, by the dedicated
    # `test_list_models_impl_valid_kind_delegates_to_local_list_models`/
    # `test_forget_impl_valid_kind_returns_ok_with_deleted_flag` above.
    for payload in ({}, {"kind": "bogus"}, {"kind": "../../etc"}, {"kind": None}, None):
        assert "reason" in mb_api.list_models_impl(payload)
        assert "reason" in mb_api.lookup_impl(payload)
        assert "reason" in mb_api.forget_impl(payload)
        assert "reason" in mb_api.thumb_path_impl(payload)


# ---------------------------------------------------------------------------
# M2 -- civitai_search.py: request-building + response-parsing, pure/offline.
# ---------------------------------------------------------------------------


def test_type_for_kind_known_and_unknown():
    assert civitai_search.type_for_kind("loras") == "LORA"
    assert civitai_search.type_for_kind("checkpoints") == "Checkpoint"
    assert civitai_search.type_for_kind("unet") == "Checkpoint"
    assert civitai_search.type_for_kind("text_encoders") == "TextEncoder"
    for bad in ("../../etc", "", None, 42, "LORAS"):
        assert civitai_search.type_for_kind(bad) is None, bad


def test_build_search_url_shape_and_params():
    url = civitai_search.build_search_url(
        "civitai.com", "loras", "skin detail",
        base_model=["SDXL"], sort="Most Downloaded", period="Month", nsfw=True, cursor="abc", limit=5,
    )
    assert url.startswith("https://civitai.com/api/v1/models?")
    assert "types=LORA" in url
    assert "sort=Most+Downloaded" in url
    assert "period=Month" in url
    assert "limit=5" in url
    assert "nsfw=true" in url
    assert "query=skin+detail" in url
    assert "baseModels=SDXL" in url
    assert "cursor=abc" in url


def test_build_search_url_a_single_base_model_is_byte_for_byte_identical_to_the_old_string_call(  # noqa: E501
):
    # The anchored panel's own single-value filter must be UNCHANGED by this
    # fix (task constraint: "no behaviour change to the anchored panel") --
    # a one-element list emits exactly the SAME one `baseModels=` pair the
    # old bare-string call used to.
    url = civitai_search.build_search_url("civitai.com", "loras", "x", base_model=["SDXL"])
    assert url.count("baseModels=") == 1
    assert "baseModels=SDXL" in url


def test_build_search_url_several_base_models_send_one_repeated_pair_per_value_never_comma_joined():
    url = civitai_search.build_search_url(
        "civitai.com", None, "x", base_model=["SDXL 1.0", "Pony"],
    )
    assert url.count("baseModels=") == 2
    assert "baseModels=SDXL+1.0" in url
    assert "baseModels=Pony" in url
    assert "baseModels=SDXL+1.0%2CPony" not in url  # the old, buggy comma-joined shape


def test_build_search_url_no_base_models_sends_no_baseModels_param_at_all():
    url = civitai_search.build_search_url("civitai.com", "loras", "x")
    assert "baseModels=" not in url
    url_empty = civitai_search.build_search_url("civitai.com", "loras", "x", base_model=[])
    assert "baseModels=" not in url_empty


def test_clean_base_models_dedupes_strips_and_drops_non_strings_in_order():
    assert civitai_search.clean_base_models(["SDXL", " Pony ", "SDXL", "", "  ", 42, None]) == ["SDXL", "Pony"]


def test_clean_base_models_non_list_input_is_always_empty():
    for bad in (None, "SDXL", 42, {"base_model": ["SDXL"]}, True):
        assert civitai_search.clean_base_models(bad) == [], bad


def test_clean_base_models_has_no_fixed_enum_unlike_clean_types():
    # Unlike `clean_types`, ANY non-empty string survives -- Civitai's base
    # models are free text, not a small closed set this module could
    # meaningfully whitelist.
    assert civitai_search.clean_base_models(["TotallyMadeUpBaseModel"]) == ["TotallyMadeUpBaseModel"]


def test_build_search_url_rejects_unwhitelisted_kind():
    assert civitai_search.build_search_url("civitai.com", "../../etc", "x") is None
    assert civitai_search.build_search_url("civitai.com", "not-a-kind", "x") is None


def test_build_search_url_garbage_sort_and_period_fall_back_to_defaults():
    url = civitai_search.build_search_url("civitai.com", "loras", "x", sort="bogus", period="bogus")
    assert f"sort={urllib.parse.quote_plus(civitai_search.DEFAULT_SORT)}" in url
    assert f"period={civitai_search.DEFAULT_PERIOD}" in url


def test_build_search_url_limit_is_clamped():
    url = civitai_search.build_search_url("civitai.com", "loras", "x", limit=999)
    assert f"limit={civitai_search._MAX_LIMIT}" in url
    url_low = civitai_search.build_search_url("civitai.com", "loras", "x", limit=0)
    assert "limit=1" in url_low


# ---------------------------------------------------------------------------
# M2b task 1 -- unscoped search (docs/lora-loader-design.md §7c/"the
# modal"): `kind` is optional on `build_search_url`/`search_models`, and an
# optional `types` list is validated rather than forwarded raw.
# ---------------------------------------------------------------------------


def test_build_search_url_with_no_kind_sends_no_types_parameter_at_all():
    url = civitai_search.build_search_url("civitai.com", None, "x")
    assert url is not None
    assert "types=" not in url


def test_build_search_url_with_no_kind_and_no_types_still_sends_every_other_param():
    url = civitai_search.build_search_url(
        "civitai.com", None, "skin detail",
        base_model=["SDXL"], sort="Most Downloaded", period="Month", nsfw=True, cursor="abc", limit=5,
    )
    assert "types=" not in url
    assert "sort=Most+Downloaded" in url
    assert "period=Month" in url
    assert "limit=5" in url
    assert "nsfw=true" in url
    assert "query=skin+detail" in url
    assert "baseModels=SDXL" in url
    assert "cursor=abc" in url


def test_build_search_url_with_no_kind_and_a_types_list_sends_exactly_those_values():
    url = civitai_search.build_search_url("civitai.com", None, "x", types=["LORA", "Checkpoint"])
    assert url.count("types=LORA") == 1
    assert url.count("types=Checkpoint") == 1


def test_build_search_url_with_no_kind_drops_an_unrecognised_type_rather_than_forwarding_it():
    url = civitai_search.build_search_url("civitai.com", None, "x", types=["LORA", "TotallyMadeUp", "<script>"])
    assert "types=LORA" in url
    assert "TotallyMadeUp" not in url
    assert "<script>" not in url
    assert "%3Cscript%3E" not in url


def test_build_search_url_a_given_kind_ignores_the_types_parameter_and_behaves_exactly_as_before():
    # §7c-i: "type ... locked to the caller's kind" -- a locked picker's
    # OWN kind decides the type; a `types` value alongside it (which no
    # real caller sends today, but must never be trusted if one did) is
    # simply ignored, never merged or overridden.
    url = civitai_search.build_search_url("civitai.com", "loras", "x", types=["Checkpoint", "Workflows"])
    assert url.count("types=") == 1
    assert "types=LORA" in url
    assert "types=Checkpoint" not in url


def test_clean_types_keeps_only_recognised_values_in_order_deduplicated():
    assert civitai_search.clean_types(["LORA", "Checkpoint", "LORA", "Bogus"]) == ["LORA", "Checkpoint"]


def test_clean_types_non_list_input_is_always_empty():
    for bad in (None, "LORA", 42, {"types": ["LORA"]}, True):
        assert civitai_search.clean_types(bad) == [], bad


def test_clean_types_empty_list_is_empty():
    assert civitai_search.clean_types([]) == []


def test_valid_civitai_types_matches_the_verified_live_enum_exactly():
    # Pins the EXACT set Civitai's own API reported, verified live
    # 2026-07-31 via `GET /api/v1/models?types=<invalid>`'s `ZodError` body
    # (which enumerates every accepted value) -- a future edit that
    # reintroduces a UI LABEL instead of a real API value (the `LyCORIS`/
    # `VLM` mistake this test guards against) must fail this, not just look
    # plausible. If Civitai's enum ever changes, re-verify the SAME way
    # (an invalid `types=` query 400s with the current list) rather than
    # transcribing the rail again -- see `VALID_CIVITAI_TYPES`'s own comment.
    assert set(civitai_search.VALID_CIVITAI_TYPES) == {
        "Checkpoint", "TextualInversion", "Hypernetwork", "AestheticGradient",
        "LORA", "LoCon", "DoRA", "Controlnet", "Upscaler", "MotionModule", "VAE",
        "TextEncoder", "UNet", "CLIPVision", "Poses", "Wildcards", "Workflows",
        "Detection", "VisionLanguage", "CLIP", "LLM", "Other",
    }
    assert len(civitai_search.VALID_CIVITAI_TYPES) == 22  # no accidental dupes


def test_search_models_unscoped_kind_none_sends_no_types_and_is_not_invalid_kind():
    seen_urls = []

    def opener(url, timeout):
        seen_urls.append(url)
        return _FakeResponse(json.dumps({"items": []}).encode("utf-8"))

    result = civitai_search.search_models(None, "anything", opener=opener)
    assert result["reason"] == "found"
    assert "types=" not in seen_urls[0]


def test_search_models_unscoped_with_types_sends_exactly_the_validated_values():
    seen_urls = []

    def opener(url, timeout):
        seen_urls.append(url)
        return _FakeResponse(json.dumps({"items": []}).encode("utf-8"))

    civitai_search.search_models(None, "x", types=["LORA", "Checkpoint", "NotReal"], opener=opener)
    assert "types=LORA" in seen_urls[0]
    assert "types=Checkpoint" in seen_urls[0]
    assert "NotReal" not in seen_urls[0]


def test_search_models_unscoped_with_several_base_models_sends_repeated_baseModels_pairs_never_comma_joined():
    # Pins the ACTUAL request URL `search_models` sends -- not a hand-built
    # kwargs dict -- so a regression back to comma-joining (the M2b
    # wire-contract bug, 2026-07-31) would fail this the same way it would
    # fail the real Civitai request.
    seen_urls = []

    def opener(url, timeout):
        seen_urls.append(url)
        return _FakeResponse(json.dumps({"items": []}).encode("utf-8"))

    civitai_search.search_models(None, "x", base_model=["SDXL 1.0", "Pony"], opener=opener)
    assert seen_urls[0].count("baseModels=") == 2
    assert "baseModels=SDXL+1.0" in seen_urls[0]
    assert "baseModels=Pony" in seen_urls[0]
    assert "SDXL+1.0%2CPony" not in seen_urls[0]  # the old, buggy comma-joined shape


def test_search_models_kind_scoped_search_is_unchanged_by_the_optional_kind_feature():
    # Regression guard: a kind-scoped search must behave EXACTLY as before
    # this task -- same URL shape, same result -- whether or not a `types`
    # argument is also (incorrectly) supplied.
    seen_urls = []

    def opener(url, timeout):
        seen_urls.append(url)
        return _FakeResponse(json.dumps({"items": []}).encode("utf-8"))

    result = civitai_search.search_models("loras", "skin", opener=opener)
    assert result["reason"] == "found"
    assert "types=LORA" in seen_urls[0]


# ---------------------------------------------------------------------------
# M2b task 2 -- the reverse of `TYPE_FOR_KIND`: a Civitai `type` string ->
# our `kind`, or `None` when we have no folder for it at all.
# ---------------------------------------------------------------------------


def test_kind_for_type_maps_every_currently_supported_type():
    assert civitai_search.kind_for_type("LORA") == "loras"
    assert civitai_search.kind_for_type("Checkpoint") == "checkpoints"
    assert civitai_search.kind_for_type("UNet") == "unet"
    assert civitai_search.kind_for_type("TextEncoder") == "text_encoders"
    # TextEncoder is an unambiguous bijection with its kind.
    assert civitai_search.type_for_kind("text_encoders") == "TextEncoder"


def test_kind_for_type_locon_and_dora_map_to_loras_by_deliberate_decision():
    # Both are LoRA-family variants ComfyUI's own `LoraLoader` loads
    # straight out of `models/loras` -- same standard, same reasoning,
    # applied to both (owner direction, 2026-07-31).
    assert civitai_search.kind_for_type("LoCon") == "loras"
    assert civitai_search.kind_for_type("DoRA") == "loras"


def test_kind_for_type_lycoris_is_not_a_real_civitai_api_value_and_is_none():
    # VERIFIED 2026-07-31 (live `GET /api/v1/models?types=...` 400 body):
    # `LyCORIS` is Civitai's UI LABEL for the `LoCon` model family, not a
    # real API enum value -- it must NOT be in `KIND_FOR_TYPE`/
    # `VALID_CIVITAI_TYPES` at all, or a client-supplied `LyCORIS` would
    # wave through `clean_types` and 400 the entire search on the wire.
    assert civitai_search.kind_for_type("LyCORIS") is None
    assert "LyCORIS" not in civitai_search.VALID_CIVITAI_TYPES


def test_kind_for_type_unsupported_type_is_none():
    for unsupported in ("Workflows", "Wildcards", "VAE", "TextualInversion", "Upscaler"):
        assert civitai_search.kind_for_type(unsupported) is None, unsupported


def test_kind_for_type_unrecognised_or_non_string_is_none():
    for bad in (None, 42, "", "NotARealCivitaiType", ["LORA"], True):
        assert civitai_search.kind_for_type(bad) is None, bad


# ---------------------------------------------------------------------------
# docs/lora-loader-design.md §7c-iv: "Maximum browsing level" replaces the
# NSFW checkbox -- `clean_level` is the pure validation `search_impl` calls
# before mapping the level to Civitai's own binary `nsfw` request param.
# ---------------------------------------------------------------------------


def test_clean_level_accepts_every_real_level():
    for level in civitai_search.LEVEL_VALUES:
        assert civitai_search.clean_level(level) == level


def test_clean_level_falls_back_to_pg_for_garbage():
    for bad in (0, 3, 32, -1, "bogus", None, [], {}, True, False):
        assert civitai_search.clean_level(bad) == civitai_search.DEFAULT_LEVEL == 1, bad


def test_clean_level_accepts_a_numeric_string():
    # The route hands `clean_level` a raw query-string value -- a
    # stringified level must validate the same as the int itself.
    assert civitai_search.clean_level("4") == 4
    assert civitai_search.clean_level("31") == civitai_search.DEFAULT_LEVEL  # not a real level -- falls back


def test_search_models_rejects_unwhitelisted_kind_without_any_network():
    result = civitai_search.search_models("../../etc", "x", opener=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not reach the network")))
    assert result["reason"] == "invalid_kind"


def test_search_models_success_and_api_key_rides_as_token_param():
    body = json.dumps({"items": [], "metadata": {}}).encode("utf-8")
    seen_urls = []

    def opener(url, timeout):
        seen_urls.append(url)
        return _FakeResponse(body)

    result = civitai_search.search_models("loras", "skin", api_key="secret-key-123", opener=opener)
    assert result["reason"] == "found"
    assert len(seen_urls) == 1
    assert "token=secret-key-123" in seen_urls[0]


def test_search_models_no_api_key_omits_token_param():
    body = json.dumps({"items": []}).encode("utf-8")
    seen_urls = []

    def opener(url, timeout):
        seen_urls.append(url)
        return _FakeResponse(body)

    civitai_search.search_models("loras", "skin", api_key=None, opener=opener)
    assert "token=" not in seen_urls[0]


def test_search_models_404_folds_into_offline_unknown_not_notfound():
    def raise_404():
        raise urllib.error.HTTPError("url", 404, "Not Found", None, None)

    opener, calls = _sequence_opener([raise_404])
    result = civitai_search.search_models("loras", "x", opener=opener)
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "unknown"
    assert len(calls) == 1  # still definitive -- no backup-host retry


def test_search_models_timeout_is_distinct_reason():
    import socket as _socket

    def raise_timeout():
        raise _socket.timeout("timed out")

    opener, calls = _sequence_opener([raise_timeout, raise_timeout])
    result = civitai_search.search_models("loras", "x", opener=opener)
    assert result["reason"] == "offline"
    assert result["offline_reason"] == "timeout"


def test_parse_search_response_typical_multi_item_shape():
    raw = {
        "items": [
            {
                "id": 1,
                "name": "Skin Detail XL",
                "type": "LORA",
                "nsfw": False,
                "tags": ["realism", {"name": "skin"}],
                "creator": {"username": "someartist"},
                "stats": {"downloadCount": 12400, "favoriteCount": 890, "rating": 4.8},
                "modelVersions": [
                    {
                        "id": 10, "modelId": 1, "name": "v1.0", "baseModel": "SDXL",
                        "publishedAt": "2026-01-01T00:00:00Z",
                        "files": [
                            {"name": "skin_detail_xl.safetensors", "sizeKB": 144000.0,
                             "downloadUrl": "https://civitai.com/api/download/models/10",
                             "primary": True, "hashes": {"SHA256": "deadbeef"}},
                        ],
                    },
                ],
            },
            "not-a-dict-item",
            {"id": 2},  # no modelVersions at all -- must be dropped
        ],
        "metadata": {"nextCursor": "xyz"},
    }
    parsed = civitai_search.parse_search_response(raw)
    assert parsed["next_cursor"] == "xyz"
    assert len(parsed["results"]) == 1  # the other two items are dropped
    result = parsed["results"][0]
    assert result["model_id"] == 1
    assert result["name"] == "Skin Detail XL"
    assert result["tags"] == ["realism", "skin"]
    assert result["creator"] == "someartist"
    assert result["stats"] == {"downloads": 12400, "favorites": 890, "rating": 4.8}
    version = result["versions"][0]
    assert version["version_id"] == 10
    assert version["base_model"] == "SDXL"
    assert version["gated"] is False
    file = version["files"][0]
    assert file["name"] == "skin_detail_xl.safetensors"
    assert file["download_url"] == "https://civitai.com/api/download/models/10"
    assert file["sha256"] == "deadbeef"
    assert file["primary"] is True
    assert file["gated"] is False  # copied down from the version


def test_parse_search_response_early_access_marks_version_and_files_gated():
    raw = {
        "items": [{
            "id": 5,
            "modelVersions": [{
                "id": 50, "baseModel": "SDXL", "earlyAccessEndsAt": "2099-01-01T00:00:00Z",
                "files": [{"name": "gated.safetensors", "downloadUrl": "https://civitai.com/x", "primary": True}],
            }],
        }],
    }
    result = civitai_search.parse_search_response(raw)["results"][0]
    assert result["versions"][0]["gated"] is True
    assert result["versions"][0]["files"][0]["gated"] is True


def test_parse_search_response_files_missing_name_or_url_are_dropped():
    raw = {
        "items": [{
            "id": 5,
            "modelVersions": [{
                "id": 50, "baseModel": "SDXL",
                "files": [
                    {"name": "", "downloadUrl": "https://civitai.com/x"},
                    {"name": "ok.safetensors", "downloadUrl": ""},
                    {"downloadUrl": "https://civitai.com/x"},
                    {"name": "good.safetensors", "downloadUrl": "https://civitai.com/good"},
                ],
            }],
        }],
    }
    files = civitai_search.parse_search_response(raw)["results"][0]["versions"][0]["files"]
    assert [f["name"] for f in files] == ["good.safetensors"]


def test_parse_search_response_flattens_primary_base_model_onto_the_result():
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL",
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    result = civitai_search.parse_search_response(raw)["results"][0]
    assert result["base_model"] == "SDXL"
    assert result["versions"][0]["base_model"] == "SDXL"  # per-version copy stays intact too


def test_parse_search_response_no_base_model_on_primary_version_omits_the_key_absent_not_empty_string():
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10,  # no `baseModel` key at all
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    result = civitai_search.parse_search_response(raw)["results"][0]
    # ABSENT, not `""` -- "omit rather than invent" (a Civitai result with
    # no base model genuinely has none; a placeholder would be a lie).
    assert "base_model" not in result
    assert result["versions"][0]["base_model"] == ""  # the per-version field keeps its own (empty) convention


def test_parse_search_response_multi_version_flattens_the_primary_ones_base_model_not_a_later_versions():
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [
                {
                    "id": 10, "baseModel": "SDXL",
                    "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
                },
                {
                    "id": 9, "baseModel": "SD 1.5",
                    "files": [{"name": "b.safetensors", "downloadUrl": "https://civitai.com/b", "primary": True}],
                },
            ],
        }],
    }
    result = civitai_search.parse_search_response(raw)["results"][0]
    # The primary version (`versions[0]`, Civitai's own ordering) wins at
    # the top level -- NOT "the model's base model" in any aggregate sense.
    assert result["base_model"] == "SDXL"
    # Each version keeps its own individually-correct value underneath.
    assert result["versions"][0]["base_model"] == "SDXL"
    assert result["versions"][1]["base_model"] == "SD 1.5"


# ---------------------------------------------------------------------------
# docs/lora-loader-design.md §7c-iv: model-level `nsfwLevel` is a BITMASK
# UNION of the model's gallery images, parsed alongside (never in place of)
# the legacy `nsfw` bool -- neither may be used to decide anything by itself.
# ---------------------------------------------------------------------------


def test_parse_search_response_nsfw_level_parsed_at_model_level():
    raw = {
        "items": [{
            "id": 1, "nsfw": False, "nsfwLevel": 31,  # a real measured case: legacy bool says safe, level says otherwise
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL",
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    result = civitai_search.parse_search_response(raw)["results"][0]
    assert result["nsfw"] is False
    assert result["nsfw_level"] == 31


def test_parse_search_response_nsfw_level_none_when_absent():
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL",
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    result = civitai_search.parse_search_response(raw)["results"][0]
    assert result["nsfw_level"] is None


def test_parse_search_response_malformed_shapes_never_raise():
    assert civitai_search.parse_search_response(None) == {"results": [], "next_cursor": None}
    assert civitai_search.parse_search_response("not-a-dict") == {"results": [], "next_cursor": None}
    assert civitai_search.parse_search_response({}) == {"results": [], "next_cursor": None}
    assert civitai_search.parse_search_response({"items": "not-a-list"}) == {"results": [], "next_cursor": None}


def test_pick_primary_file_prefers_primary_flag_then_falls_back_to_first():
    files = [{"name": "a", "primary": False}, {"name": "b", "primary": True}, {"name": "c", "primary": False}]
    assert civitai_search.pick_primary_file(files)["name"] == "b"
    files_no_primary = [{"name": "x"}, {"name": "y"}]
    assert civitai_search.pick_primary_file(files_no_primary)["name"] == "x"
    assert civitai_search.pick_primary_file([]) is None
    assert civitai_search.pick_primary_file("not-a-list") is None


# ---------------------------------------------------------------------------
# 2026-07-30 "no info sidecar, no preview image" fix: a search result's
# per-version `triggers`/`preview_url` -- the fields the download-time
# sidecar/preview-save reuse rather than a fresh API call.
# ---------------------------------------------------------------------------


def test_parse_search_response_carries_triggers_and_preview_url_per_version():
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL", "trainedWords": ["mychar", "  ", "blue hair"],
                "images": [
                    {"url": "https://image.civitai.com/explicit.jpg", "nsfw": "X", "nsfwLevel": 8},
                    {"url": "https://image.civitai.com/safe.jpg", "nsfw": False, "nsfwLevel": 1},
                ],
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    version = civitai_search.parse_search_response(raw)["results"][0]["versions"][0]
    assert version["triggers"] == ["mychar", "blue hair"]
    # UNTRANSFORMED -- no width=256 rewrite (that's only `_pick_thumbnail`'s
    # own live-thumbnail use, never this download-time preview save).
    assert version["preview_url"] == "https://image.civitai.com/safe.jpg"


def test_parse_search_response_no_trigger_words_or_images_omits_neither_field_but_they_stay_empty_none():
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL",
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    version = civitai_search.parse_search_response(raw)["results"][0]["versions"][0]
    assert version["triggers"] == []
    assert version["preview_url"] is None


# ---------------------------------------------------------------------------
# docs/lora-loader-design.md §7c-iv (2026-07-31): `thumb_url` (one pre-chosen,
# adult-filtered URL) is REPLACED by `images` -- the version's full gallery,
# thumbnail-rewritten but UNFILTERED, so the frontend can pick per the user's
# own browsing-level setting. `preview_url` (the untransformed, download-time
# preview pick) is untouched and stays a sibling, never derived from `images`.
# ---------------------------------------------------------------------------


def test_parse_search_response_images_are_256px_while_preview_url_stays_untransformed():
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL",
                "images": [{"url": "https://image.civitai.com/original=true/safe.jpg", "nsfw": False, "nsfwLevel": 1}],
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    version = civitai_search.parse_search_response(raw)["results"][0]["versions"][0]
    assert version["preview_url"] == "https://image.civitai.com/original=true/safe.jpg"
    assert version["images"] == [{"url": "https://image.civitai.com/anim=false,width=256/safe.jpg", "nsfw_level": 1, "type": ""}]
    assert version["images"][0]["url"] != version["preview_url"]


def test_parse_search_response_no_images_leaves_images_empty_and_preview_url_none():
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL",
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    version = civitai_search.parse_search_response(raw)["results"][0]["versions"][0]
    assert version["images"] == []
    assert version["preview_url"] is None


def test_parse_search_response_images_are_never_adult_filtered_unlike_preview_url():
    # `images` hands over EVERY entry regardless of nsfwLevel -- filtering by
    # the chosen browsing level is the frontend's job now (§7c-iv), so an
    # explicit entry that `preview_url`'s own adult filter would refuse must
    # still show up here.
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL",
                "images": [{"url": "https://image.civitai.com/original=true/explicit.jpg", "nsfw": "XXX", "nsfwLevel": 16}],
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    version = civitai_search.parse_search_response(raw)["results"][0]["versions"][0]
    assert version["images"] == [{"url": "https://image.civitai.com/anim=false,width=256/explicit.jpg", "nsfw_level": 16, "type": ""}]
    # `preview_url` keeps its existing adult-filtering behaviour untouched --
    # an all-explicit gallery still yields no download-time preview.
    assert version["preview_url"] is None


def test_parse_search_response_images_preserve_order_and_carry_video_type():
    # A gallery entry can be `type: "video"` (§7c-iv) -- it's a normal,
    # renderable candidate now that `_thumb_url` includes `anim=false`, not
    # something to drop. Order must survive exactly as Civitai sent it.
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL",
                "images": [
                    {"url": "https://image.civitai.com/original=true/first.jpg", "nsfwLevel": 1, "type": "image"},
                    {"url": "https://image.civitai.com/original=true/second.mp4", "nsfwLevel": 2, "type": "video"},
                    {"url": "https://image.civitai.com/original=true/third.jpg", "nsfwLevel": 4},  # no `type` at all
                ],
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    version = civitai_search.parse_search_response(raw)["results"][0]["versions"][0]
    assert version["images"] == [
        {"url": "https://image.civitai.com/anim=false,width=256/first.jpg", "nsfw_level": 1, "type": "image"},
        {"url": "https://image.civitai.com/anim=false,width=256/second.mp4", "nsfw_level": 2, "type": "video"},
        {"url": "https://image.civitai.com/anim=false,width=256/third.jpg", "nsfw_level": 4, "type": ""},
    ]


def test_parse_search_response_images_drop_entries_with_no_url_and_default_missing_level_to_none():
    raw = {
        "items": [{
            "id": 1,
            "modelVersions": [{
                "id": 10, "baseModel": "SDXL",
                "images": [
                    {"url": "", "nsfwLevel": 1},
                    {"nsfwLevel": 1},  # no `url` key at all
                    "not-a-dict",
                    {"url": "https://image.civitai.com/ok.jpg"},  # no `nsfwLevel` at all -- unknown, not PG
                ],
                "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}],
            }],
        }],
    }
    version = civitai_search.parse_search_response(raw)["results"][0]["versions"][0]
    # No `/original=true/` segment on this one -- `_thumb_url` passes it
    # through untouched (same tolerance the regex has always had).
    assert version["images"] == [{"url": "https://image.civitai.com/ok.jpg", "nsfw_level": None, "type": ""}]


# ---------------------------------------------------------------------------
# M2 -- download.py: sanitisation, destination resolution, the streamed
# downloader, and the serial DownloadManager.
# ---------------------------------------------------------------------------


def test_sanitize_filename_accepts_normal_names():
    assert download.sanitize_filename("my_lora.safetensors") == "my_lora.safetensors"
    assert download.sanitize_filename("  spaced.ckpt  ") == "spaced.ckpt"
    assert download.sanitize_filename("weights.pt") == "weights.pt"
    assert download.sanitize_filename("weights.bin") == "weights.bin"


def test_sanitize_filename_rejects_hostile_values():
    for bad in (
        "../evil.safetensors", "a/b.safetensors", "a\\b.safetensors",
        "..\\..\\evil.safetensors", "/etc/passwd.safetensors", ".hidden.safetensors",
        "no-extension", "wrong.exe", "", "   ", None, 42, ["x.safetensors"],
        "..", "a..b.safetensors",  # ".." anywhere, even mid-string, is rejected
    ):
        assert download.sanitize_filename(bad) is None, bad


def test_sanitize_filename_rejects_an_embedded_nul_byte():
    # 🔒 2026-07-30 fix: an embedded NUL used to sail through every other
    # check here and reach `os.path.realpath` downstream, which raises
    # `ValueError: embedded null character` -- uncaught, that broke
    # `api.py`'s "every route answers 200 with a reason" contract.
    assert download.sanitize_filename("mo\x00del.safetensors") is None
    assert download.sanitize_filename("\x00.safetensors") is None
    assert download.sanitize_filename("model.safetensors\x00") is None


def test_validate_subfolder_accepts_normal_values():
    assert download.validate_subfolder(None) == ""
    assert download.validate_subfolder("") == ""
    assert download.validate_subfolder("detail") == "detail"
    assert download.validate_subfolder("detail/") == "detail"  # trailing slash tolerated
    assert download.validate_subfolder("detail/character") == "detail/character"


def test_validate_subfolder_rejects_hostile_values():
    for bad in (
        "..", "../secret", "detail/../secret", "detail//x", "/etc/passwd",
        "C:\\Windows", "detail\\x", 42, ["detail"],
    ):
        assert download.validate_subfolder(bad) is None, bad


def test_validate_subfolder_rejects_an_embedded_nul_byte():
    assert download.validate_subfolder("de\x00tail") is None
    assert download.validate_subfolder("\x00") is None


def test_resolve_destination_path_rejects_a_nul_byte_in_filename_or_subfolder_without_raising():
    # End-to-end: a NUL byte in EITHER input must degrade to `None`, never
    # raise -- covers the actual crash path the security review found
    # (`local._is_path_under`'s `os.path.realpath`), reached via
    # `resolve_destination_path` when a caller's own sanitisation somehow
    # let a NUL through.
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            assert download.resolve_destination_path("loras", "", "mo\x00del.safetensors") is None
            assert download.resolve_destination_path("loras", "de\x00tail", "a.safetensors") is None
        finally:
            restore()


def test_local_is_path_under_never_raises_on_an_embedded_nul_byte():
    # 🔒 2026-07-30 fix: `os.path.realpath` raises `ValueError: embedded
    # null character` for a NUL-containing path -- that call used to sit
    # OUTSIDE this function's own try/except. Both the `path` and each
    # `root` are exercised here.
    with tempfile.TemporaryDirectory() as tmp:
        assert local._is_path_under("mo\x00del.safetensors", tmp) is False
        assert local._is_path_under(os.path.join(tmp, "a.safetensors"), "ro\x00ot") is False


def test_resolve_destination_path_rejects_unwhitelisted_kind_without_folder_paths():
    assert download.resolve_destination_path("../../etc", "", "a.safetensors") is None
    assert download.resolve_destination_path("not-a-kind", "", "a.safetensors") is None


def test_resolve_destination_path_happy_path_and_subfolder():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            path = download.resolve_destination_path("loras", "", "a.safetensors")
            assert path == os.path.join(loras_root, "a.safetensors")

            sub_path = download.resolve_destination_path("loras", "detail", "b.safetensors")
            assert sub_path == os.path.join(loras_root, "detail", "b.safetensors")
        finally:
            restore()


def test_resolve_destination_path_rejects_hostile_filename_or_subfolder():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            assert download.resolve_destination_path("loras", "", "../escape.safetensors") is None
            assert download.resolve_destination_path("loras", "../escape", "a.safetensors") is None
            assert download.resolve_destination_path("loras", "", "/etc/passwd.safetensors") is None
        finally:
            restore()


def test_resolve_destination_path_subfolder_that_escapes_root_via_realpath_is_rejected():
    # A subfolder that PASSES the cheap `validate_subfolder` check (no `..`
    # segment) but whose REAL location (via a symlink) escapes the
    # configured root must still be refused -- the actual guarantee lives in
    # `local._is_path_under`'s realpath check, not the syntax pass.
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        outside = os.path.join(tmp, "outside")
        os.makedirs(loras_root)
        os.makedirs(outside)
        try:
            os.symlink(outside, os.path.join(loras_root, "escape_link"))
        except (OSError, NotImplementedError):
            return  # symlinks unavailable on this platform -- skip gracefully
        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            assert download.resolve_destination_path("loras", "escape_link", "a.safetensors") is None
        finally:
            restore()


def test_resolve_destination_path_and_destination_exists_for_text_encoders():
    with tempfile.TemporaryDirectory() as tmp:
        te_root = os.path.join(tmp, "text_encoders")
        os.makedirs(te_root)
        restore = _install_fake_folder_paths(roots_by_folder={"text_encoders": [te_root]}, names_by_folder={"text_encoders": []})
        try:
            assert download.resolve_destination_path("text_encoders", "", "t5.safetensors") == os.path.join(te_root, "t5.safetensors")
            assert download.resolve_destination_path("text_encoders", "sub", "t5.safetensors") == os.path.join(te_root, "sub", "t5.safetensors")
            assert download.resolve_destination_path("text_encoders", "", "../x.safetensors") is None
            assert download.destination_exists("text_encoders", "", "t5.safetensors") is False
            open(os.path.join(te_root, "t5.safetensors"), "wb").close()
            assert download.destination_exists("text_encoders", "", "t5.safetensors") is True
        finally:
            restore()


def _two_root_setup(tmp, folder="diffusion_models"):
    first = os.path.join(tmp, "diffusion_models")
    legacy = os.path.join(tmp, "unet")
    os.makedirs(first)
    os.makedirs(legacy)
    restore = _install_fake_folder_paths(roots_by_folder={folder: [first, legacy]}, names_by_folder={folder: []})
    return first, legacy, restore


def test_destination_exists_spans_every_configured_dir_but_writes_only_to_the_first():
    # ComfyUI registers legacy dirs (models/unet, models/clip) under the SAME
    # folder_paths key; a model in the legacy dir must read as installed.
    for kind in ("unet", "text_encoders"):
        with tempfile.TemporaryDirectory() as tmp:
            first, legacy, restore = _two_root_setup(tmp, folder=kind_folder(kind))
            try:
                assert download.destination_exists(kind, "", "m.safetensors") is False
                assert download.installed_path(kind, "", "m.safetensors") is None
                open(os.path.join(legacy, "m.safetensors"), "wb").close()
                assert download.destination_exists(kind, "", "m.safetensors") is True
                assert download.installed_path(kind, "", "m.safetensors") == os.path.join(legacy, "m.safetensors")
                # The write destination is unchanged: first dir, even though the file exists in the second.
                assert download.resolve_destination_path(kind, "", "m.safetensors") == os.path.join(first, "m.safetensors")
                # First-dir copy still counts (and wins).
                open(os.path.join(first, "m.safetensors"), "wb").close()
                assert download.destination_exists(kind, "", "m.safetensors") is True
                assert download.installed_path(kind, "", "m.safetensors") == os.path.join(first, "m.safetensors")
            finally:
                restore()


def test_destinations_for_kind_one_dir_two_dirs_and_unwhitelisted():
    with tempfile.TemporaryDirectory() as tmp:
        ck = os.path.join(tmp, "checkpoints")
        os.makedirs(ck)
        first, legacy, restore = _two_root_setup(tmp)
        try:
            fp = sys.modules["folder_paths"]
            base = fp.get_folder_paths
            fp.get_folder_paths = lambda f: [ck] if f == "checkpoints" else base(f)
            assert download.destinations_for_kind("checkpoints") == [{"index": 0, "path": ck, "label": "checkpoints"}]
            # `unet` -> `diffusion_models`: two directories, legacy-named one first (as the stub is built).
            assert download.destinations_for_kind("unet") == [
                {"index": 0, "path": first, "label": "diffusion_models"},
                {"index": 1, "path": legacy, "label": "unet"},
            ]
        finally:
            restore()
    # Unwhitelisted: nothing, and `folder_paths` is never touched (none installed here).
    sys.modules.pop("folder_paths", None)
    for bad in ("../../etc", "nope", "", None, 3):
        assert download.destinations_for_kind(bad) == [], bad


def _output_dir_setup(tmp, order="out_first", get_output=True):
    """Stub `folder_paths`: `checkpoints` has an output-dir entry, a models
    entry and a foreign one. Returns (dirs dict, restore)."""
    out = os.path.join(tmp, "output")
    d = {
        "out": os.path.join(out, "checkpoints"),
        "models": os.path.join(tmp, "models", "checkpoints"),
        "foreign": os.path.join(tmp, "mnt", "checkpoints"),
    }
    for p in d.values():
        os.makedirs(p)
    seq = {"out_first": ["out", "models", "foreign"], "out_mid": ["models", "out", "foreign"]}[order]
    restore = _install_fake_folder_paths({"checkpoints": [d[k] for k in seq]}, {})
    fp = sys.modules["folder_paths"]
    if get_output == "raise":
        def boom():
            raise RuntimeError("no output dir")
        fp.get_output_directory = boom
    elif get_output:
        fp.get_output_directory = lambda: out
    return d, out, restore


def test_destinations_omit_output_dir_and_indices_pair_with_resolve():
    for order in ("out_first", "out_mid"):
        with tempfile.TemporaryDirectory() as tmp:
            d, out, restore = _output_dir_setup(tmp, order)
            try:
                dests = download.destinations_for_kind("checkpoints")
                paths = [x["path"] for x in dests]
                assert d["out"] not in paths, paths
                assert d["models"] in paths and d["foreign"] in paths, paths
                assert [x["index"] for x in dests] == list(range(len(dests))) == [0, 1]
                # The trap: client index i must resolve under exactly the dir reported at i.
                for x in dests:
                    got = download.resolve_destination_path("checkpoints", "", "m.safetensors", x["index"])
                    assert got == os.path.join(x["path"], "m.safetensors"), (order, x, got)
                assert download.resolve_destination_path("checkpoints", "", "m.safetensors", 2) is None
            finally:
                restore()


def test_installed_check_still_spans_output_dir():
    with tempfile.TemporaryDirectory() as tmp:
        d, out, restore = _output_dir_setup(tmp)
        try:
            f = os.path.join(d["out"], "saved.safetensors")
            open(f, "wb").close()
            assert download.installed_path("checkpoints", "", "saved.safetensors") == f
            assert download.destination_exists("checkpoints", "", "saved.safetensors") is True
            # ...even though it is not a download destination.
            assert d["out"] not in [x["path"] for x in download.destinations_for_kind("checkpoints")]
        finally:
            restore()


def test_destinations_unfiltered_when_output_directory_absent_or_raising():
    for mode in (False, "raise"):
        with tempfile.TemporaryDirectory() as tmp:
            d, out, restore = _output_dir_setup(tmp, get_output=mode)
            try:
                paths = [x["path"] for x in download.destinations_for_kind("checkpoints")]
                assert paths == [d["out"], d["models"], d["foreign"]], (mode, paths)
                assert download.resolve_destination_path("checkpoints", "", "m.safetensors", 0) == os.path.join(d["out"], "m.safetensors")
            finally:
                restore()


def test_destinations_keep_unfiltered_list_when_filtering_would_empty_it():
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "output")
        only = os.path.join(out, "checkpoints")
        os.makedirs(only)
        restore = _install_fake_folder_paths({"checkpoints": [only]}, {})
        try:
            sys.modules["folder_paths"].get_output_directory = lambda: out
            assert [x["path"] for x in download.destinations_for_kind("checkpoints")] == [only]
            assert download.resolve_destination_path("checkpoints", "", "m.safetensors", 0) == os.path.join(only, "m.safetensors")
        finally:
            restore()


def test_destinations_exclude_output_dir_reached_via_dotdot_or_symlink():
    with tempfile.TemporaryDirectory() as tmp:
        d, out, restore = _output_dir_setup(tmp)
        try:
            dotdot = os.path.join(tmp, "models", "..", "output", "checkpoints")
            link = os.path.join(tmp, "models", "linked")
            made_link = True
            try:
                os.symlink(d["out"], link)
            except (OSError, NotImplementedError):
                made_link = False
            extra = [dotdot] + ([link] if made_link else [])
            sys.modules["folder_paths"].get_folder_paths = lambda f: [d["models"]] + extra
            paths = [x["path"] for x in download.destinations_for_kind("checkpoints")]
            assert paths == [d["models"]], paths
            # A string-prefix test would have kept the `..` path ("tmp/models/.." startswith tmp/models).
        finally:
            restore()


def test_resolve_destination_path_root_index_selects_the_chosen_root_and_zero_is_unchanged():
    with tempfile.TemporaryDirectory() as tmp:
        first, legacy, restore = _two_root_setup(tmp)
        try:
            assert download.resolve_destination_path("unet", "", "m.safetensors") == os.path.join(first, "m.safetensors")
            assert download.resolve_destination_path("unet", "", "m.safetensors", 0) == os.path.join(first, "m.safetensors")
            assert download.resolve_destination_path("unet", "", "m.safetensors", 1) == os.path.join(legacy, "m.safetensors")
            assert download.resolve_destination_path("unet", "sub", "m.safetensors", root_index=1) == os.path.join(legacy, "sub", "m.safetensors")
        finally:
            restore()


def test_resolve_destination_path_hostile_root_index_fails_closed():
    with tempfile.TemporaryDirectory() as tmp:
        first, legacy, restore = _two_root_setup(tmp)
        try:
            # `True` is the one most likely to slip through: isinstance(True, int).
            for bad in (True, False, "1", 1.0, -1, 2, 99, None, [1], {"i": 1}):
                assert download.resolve_destination_path("unet", "", "m.safetensors", bad) is None, repr(bad)
        finally:
            restore()


def test_resolve_destination_path_traversal_still_rejected_for_a_nonzero_root_index():
    with tempfile.TemporaryDirectory() as tmp:
        first, legacy, restore = _two_root_setup(tmp)
        outside = os.path.join(tmp, "outside")
        os.makedirs(outside)
        try:
            os.symlink(outside, os.path.join(legacy, "escape_link"))
        except (OSError, NotImplementedError):
            pass
        try:
            for sub, name in (("../outside", "a.safetensors"), ("..", "a.safetensors"), ("/etc", "a.safetensors"),
                              ("", "../a.safetensors"), ("", "/abs.safetensors"), ("de\x00", "a.safetensors"),
                              ("", "a\x00.safetensors"), ("escape_link", "a.safetensors")):
                assert download.resolve_destination_path("unet", sub, name, 1) is None, (sub, name)
        finally:
            restore()


def test_destinations_impl_route_shape_covers_every_active_kind():
    with tempfile.TemporaryDirectory() as tmp:
        first, legacy, restore = _two_root_setup(tmp)
        try:
            result = mb_api.destinations_impl({})
            assert set(result) == {"destinations"}
            dests = result["destinations"]
            assert set(dests) == set(kinds.ACTIVE_KINDS)
            assert [d["index"] for d in dests["unet"]] == [0, 1]
            assert [d["path"] for d in dests["unet"]] == [first, legacy]
            assert all(set(d) == {"index", "path", "label"} for ds in dests.values() for d in ds)
        finally:
            restore()


def test_download_start_impl_passes_root_index_through_and_rejects_a_hostile_one():
    fake, restore_mgr = _install_fake_download_manager()
    with tempfile.TemporaryDirectory() as tmp:
        first, legacy, restore = _two_root_setup(tmp)
        try:
            base = {"kind": "unet", "filename": "m.safetensors", "download_url": "https://civitai.com/api/download/models/1"}
            result = mb_api.download_start_impl({**base, "root_index": 1})
            assert result["reason"] == "started"
            assert fake.start_calls[-1][2] == os.path.join(legacy, "m.safetensors")
            result = mb_api.download_start_impl(dict(base))  # absent -> default root, as before
            assert fake.start_calls[-1][2] == os.path.join(first, "m.safetensors")
            n = len(fake.start_calls)
            for bad in (True, "1", 1.0, -1, 99, None):
                result = mb_api.download_start_impl({**base, "root_index": bad})
                assert result["reason"] == "invalid_destination", repr(bad)
            assert len(fake.start_calls) == n
        finally:
            restore()
            restore_mgr()


def kind_folder(kind):
    return kinds.folder_for_kind(kind)


def test_destination_exists_subfolder_in_legacy_dir_and_part_files_ignored():
    with tempfile.TemporaryDirectory() as tmp:
        first, legacy, restore = _two_root_setup(tmp, folder=kind_folder("unet"))
        try:
            os.makedirs(os.path.join(legacy, "sub"))
            open(os.path.join(legacy, "sub", "m.safetensors"), "wb").close()
            assert download.destination_exists("unet", "sub", "m.safetensors") is True
            assert download.destination_exists("unet", "", "m.safetensors") is False
            open(os.path.join(legacy, "p.safetensors.part"), "wb").close()
            assert download.destination_exists("unet", "", "p.safetensors") is False
        finally:
            restore()


def test_destination_exists_rejects_hostile_input_for_every_root():
    with tempfile.TemporaryDirectory() as tmp:
        first, legacy, restore = _two_root_setup(tmp, folder=kind_folder("unet"))
        try:
            # A real file the traversal would reach, outside both roots.
            open(os.path.join(tmp, "secret.safetensors"), "wb").close()
            open(os.path.join(legacy, "a.safetensors"), "wb").close()
            for sub, name in (
                ("", "../secret.safetensors"),
                ("..", "secret.safetensors"),
                ("../unet", "a.safetensors"),
                ("/etc", "a.safetensors"),
                ("", "/etc/passwd.safetensors"),
                ("", "a\x00.safetensors"),
                ("s\x00", "a.safetensors"),
            ):
                assert download.destination_exists("unet", sub, name) is False, (sub, name)
                assert download.installed_path("unet", sub, name) is None, (sub, name)
            # A symlink in the SECOND root escaping it is rejected against that root.
            outside = os.path.join(tmp, "outside")
            os.makedirs(outside)
            open(os.path.join(outside, "z.safetensors"), "wb").close()
            try:
                os.symlink(outside, os.path.join(legacy, "escape"))
            except (OSError, NotImplementedError):
                return
            assert download.destination_exists("unet", "escape", "z.safetensors") is False
        finally:
            restore()


def test_installed_path_unwhitelisted_kind_does_not_touch_folder_paths():
    previous = sys.modules.pop("folder_paths", None)
    try:
        assert download.installed_path("not-a-kind", "", "a.safetensors") is None
        assert download.installed_path(None, "", "a.safetensors") is None
        assert download.destination_exists("../../etc", "", "a.safetensors") is False
    finally:
        if previous is not None:
            sys.modules["folder_paths"] = previous


def test_single_dir_kind_behaves_as_before_for_installed_path():
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "loras")
        os.makedirs(root)
        restore = _install_fake_folder_paths(roots_by_folder={"loras": [root]}, names_by_folder={"loras": []})
        try:
            assert download.installed_path("loras", "", "a.safetensors") is None
            open(os.path.join(root, "a.safetensors"), "wb").close()
            assert download.installed_path("loras", "", "a.safetensors") == os.path.join(root, "a.safetensors")
        finally:
            restore()


def test_destination_exists_true_only_when_the_real_file_is_present():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            assert download.destination_exists("loras", "", "present.safetensors") is False
            open(os.path.join(loras_root, "present.safetensors"), "wb").close()
            assert download.destination_exists("loras", "", "present.safetensors") is True
            # A `.part` sibling must NEVER count -- this is the guarantee
            # decision 2 depends on.
            open(os.path.join(loras_root, "partial.safetensors.part"), "wb").close()
            assert download.destination_exists("loras", "", "partial.safetensors") is False
        finally:
            restore()


def test_is_allowed_download_url():
    assert download.is_allowed_download_url("https://civitai.com/api/download/models/1") is True
    assert download.is_allowed_download_url("https://civitai.red/api/download/models/1") is True
    assert download.is_allowed_download_url("http://civitai.com/api/download/models/1") is False  # not https
    assert download.is_allowed_download_url("https://evil.example.com/x") is False  # not a Civitai host
    assert download.is_allowed_download_url("ftp://civitai.com/x") is False
    assert download.is_allowed_download_url(None) is False
    assert download.is_allowed_download_url(42) is False


def _fake_resolver_returning(*ips):
    """An injectable `resolver(hostname, port)` (`_is_safe_redirect`'s own
    `resolver=` seam) that returns fixed addresses -- used so a test never
    depends on real, external DNS being reachable."""
    def resolver(host, port):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in ips]
    return resolver


def _fake_resolver_raising(exc):
    def resolver(host, port):
        raise exc
    return resolver


def test_is_safe_redirect_https_and_not_private():
    # A "real" third-party CDN host -- resolved via an INJECTED resolver
    # (`resolver=`) rather than real DNS, so this doesn't depend on network
    # access in a test environment. Public IP borrowed from `example.com`.
    assert download._is_safe_redirect(
        "https://cdn.example-storage.com/file.bin", resolver=_fake_resolver_returning("93.184.216.34"),
    ) is True
    assert download._is_safe_redirect("http://cdn.example-storage.com/file.bin") is False  # scheme downgrade -- rejected before resolution
    assert download._is_safe_redirect("https://localhost/file.bin") is False
    assert download._is_safe_redirect("not a url at all::::") is False

    # These are IP LITERALS -- `getaddrinfo` resolves a literal locally, no
    # network needed, so the REAL resolver (not injected) is used here,
    # same as the actual (unmocked) code path.
    assert download._is_safe_redirect("https://127.0.0.1/file.bin") is False
    assert download._is_safe_redirect("https://10.0.0.5/file.bin") is False  # private range
    assert download._is_safe_redirect("https://169.254.1.1/file.bin") is False  # link-local
    assert download._is_safe_redirect("https://224.0.0.1/file.bin") is False  # multicast
    assert download._is_safe_redirect("https://0.0.0.0/file.bin") is False  # unspecified


def test_is_safe_redirect_dns_name_resolving_to_a_private_address_is_rejected():
    # A hostname that LOOKS fine but resolves internally -- exactly the case
    # a syntax-only check on the hostname string could never catch at all.
    assert download._is_safe_redirect(
        "https://internal.example.com/steal", resolver=_fake_resolver_returning("10.0.0.5"),
    ) is False


def test_is_safe_redirect_one_safe_address_among_several_unsafe_ones_is_still_rejected():
    # Multiple A records, ONE of which is unsafe -- every returned address
    # must be checked, not just the first.
    assert download._is_safe_redirect(
        "https://multi.example.com/x", resolver=_fake_resolver_returning("93.184.216.34", "127.0.0.1"),
    ) is False


def test_is_safe_redirect_resolution_failure_is_rejected_not_defaulted_to_allow():
    assert download._is_safe_redirect(
        "https://does-not-resolve.example.invalid/x",
        resolver=_fake_resolver_raising(socket.gaierror("nodename nor servname provided")),
    ) is False
    assert download._is_safe_redirect(
        "https://empty-result.example.com/x", resolver=lambda host, port: [],
    ) is False


# ---------------------------------------------------------------------------
# 🔒 2026-07-30 SECURITY FIX -- confirmed SSRF bypass: `_is_safe_redirect`
# used to parse the hostname STRING with `ipaddress.ip_address` and treat a
# `ValueError` (any non-dotted-quad/IPv6-literal syntax) as "must be a real
# hostname, therefore allowed" -- but decimal/hex/bare-integer IPv4
# encodings are ALL real addresses the platform resolver (and hence
# `urllib`'s own eventual connection) parses identically to the dotted-quad
# form. These are LOCAL address-parsing behaviours (no DNS query), so the
# REAL resolver is used here -- exactly reproducing the measured bypass and
# proving the fix (resolve, don't pattern-match) actually closes it.
# ---------------------------------------------------------------------------


def test_is_safe_redirect_decimal_ipv4_encoding_of_loopback_is_rejected():
    assert socket.getaddrinfo("2130706433", None)[0][4][0] == "127.0.0.1"  # sanity: this platform's resolver DOES parse it
    assert download._is_safe_redirect("https://2130706433/steal") is False


def test_is_safe_redirect_decimal_ipv4_encoding_of_cloud_metadata_is_rejected():
    # 169.254.169.254 -- the AWS/GCP/Azure metadata endpoint; squarely in
    # scope since the owner runs on Colab.
    assert socket.getaddrinfo("2852039166", None)[0][4][0] == "169.254.169.254"  # sanity
    assert download._is_safe_redirect("https://2852039166/steal") is False


def test_is_safe_redirect_hex_ipv4_encoding_of_loopback_is_rejected():
    assert socket.getaddrinfo("0x7f.0.0.1", None)[0][4][0] == "127.0.0.1"  # sanity
    assert download._is_safe_redirect("https://0x7f.0.0.1/steal") is False


def test_is_safe_redirect_bare_integer_zero_is_rejected():
    assert socket.getaddrinfo("0", None)[0][4][0] == "0.0.0.0"  # sanity
    assert download._is_safe_redirect("https://0/steal") is False


def test_safe_redirect_handler_refuses_hostile_hops_through_the_actual_wiring():
    # Drives the fix through `_SafeRedirectHandler.redirect_request` itself
    # -- the real object `urllib`'s opener calls on every redirect -- not
    # just the pure `_is_safe_redirect` predicate. `fp` is unused by the
    # modern stdlib implementation for a non-error return, so `None` is fine.
    handler = download._SafeRedirectHandler()
    req = urllib.request.Request("https://civitai.com/api/download/models/1")

    safe = handler.redirect_request(req, None, 302, "Found", {}, "https://civitai.com/cdn-redirect")
    assert isinstance(safe, urllib.request.Request)
    assert safe.full_url == "https://civitai.com/cdn-redirect"

    for hostile_url in (
        "https://127.0.0.1/steal",
        "https://2130706433/steal",              # decimal loopback
        "https://2852039166/steal",               # decimal cloud metadata
        "https://0x7f.0.0.1/steal",                # hex loopback
        "https://0/steal",                         # bare integer -> 0.0.0.0
        "http://civitai.com/scheme-downgrade",     # https -> http mid-chain
    ):
        assert handler.redirect_request(req, None, 302, "Found", {}, hostile_url) is None, hostile_url


def test_safe_redirect_handler_chain_of_good_hops_then_a_bad_one():
    # A realistic multi-hop redirect chain (Civitai -> its own edge -> a CDN
    # -> ... ) that stays safe for N hops and then turns hostile -- each hop
    # is a SEPARATE `redirect_request` call, exactly how `urllib`'s opener
    # drives a real chain one redirect at a time.
    handler = download._SafeRedirectHandler()
    req = urllib.request.Request("https://civitai.com/api/download/models/1")
    chain = [
        "https://civitai.com/edge/1",
        "https://civitai.com/edge/2",
        "https://civitai.com/edge/3",
        "https://127.0.0.1/final-hop-is-hostile",
    ]
    results = [handler.redirect_request(req, None, 302, "Found", {}, hop) for hop in chain]
    assert [r is not None for r in results] == [True, True, True, False]


class _FakeDownloadResponse:
    """Same shape as `_FakeResponse` above, plus a `.headers` dict --
    `download.stream_download` reads `Content-Length` off it."""

    def __init__(self, body: bytes, *, headers=None):
        self._body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        if n is None or n < 0:
            data, self._body = self._body, b""
        else:
            data, self._body = self._body[:n], self._body[n:]
        return data


def test_stream_download_success_writes_dest_and_removes_part():
    # `.bin` deliberately -- NOT a `.safetensors`/`.sft` destination, so the
    # 2026-07-30 safetensors-header integrity gate never applies here; this
    # test is about the plain exact-length success path, not header validity
    # (that's `test_stream_download_valid_safetensors_header_is_ok` below).
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "sub", "a.bin")
        payload = b"x" * (3 * 1024 * 1024 + 7)  # not a clean multiple of the chunk size
        progress_calls = []

        def opener(url, timeout):
            return _FakeDownloadResponse(payload, headers={"Content-Length": str(len(payload))})

        result = download.stream_download(
            "https://civitai.com/api/download/models/1", dest,
            opener=opener, chunk_size=1024 * 1024,
            progress_cb=lambda written, total: progress_calls.append((written, total)),
        )
        assert result["reason"] == "ok"
        assert result["bytes_written"] == len(payload)
        assert os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")
        with open(dest, "rb") as fh:
            assert fh.read() == payload
        assert progress_calls  # progress_cb was actually driven
        assert progress_calls[-1][0] == len(payload)
        assert progress_calls[-1][1] == len(payload)  # total came from Content-Length


def test_stream_download_rejects_non_https_url_without_calling_opener():
    def _must_not_be_called(*args, **kwargs):
        raise AssertionError("a non-HTTPS url must never reach the opener")

    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.safetensors")
        result = download.stream_download("http://civitai.com/x", dest, opener=_must_not_be_called)
        assert result["reason"] == "offline"
        assert result["offline_reason"] == "invalid_url"
        assert not os.path.isfile(dest)


def test_stream_download_cancellation_leaves_no_part_and_never_registers_installed():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        dest = os.path.join(loras_root, "cancelled.safetensors")

        def opener(url, timeout):
            return _FakeDownloadResponse(b"x" * (5 * 1024 * 1024))

        cancel_after_first_chunk = {"calls": 0}

        def should_cancel():
            cancel_after_first_chunk["calls"] += 1
            return cancel_after_first_chunk["calls"] > 1  # allow one read through, then cancel

        result = download.stream_download(
            "https://civitai.com/x", dest, opener=opener, chunk_size=1024 * 1024, should_cancel=should_cancel,
        )
        assert result["reason"] == "cancelled"
        assert not os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")

        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            assert download.destination_exists("loras", "", "cancelled.safetensors") is False
        finally:
            restore()


def test_stream_download_too_large_cleans_up_and_never_registers_installed():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        dest = os.path.join(loras_root, "huge.safetensors")

        def opener(url, timeout):
            return _FakeDownloadResponse(b"x" * (5 * 1024 * 1024))

        result = download.stream_download("https://civitai.com/x", dest, opener=opener, max_size_bytes=1024, chunk_size=4096)
        assert result["reason"] == "too_large"
        assert not os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")

        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            assert download.destination_exists("loras", "", "huge.safetensors") is False
        finally:
            restore()


# ---------------------------------------------------------------------------
# 2026-07-30 integrity-gate fix: a short/dropped stream (`bytes_written !=
# Content-Length`) or a wrong-content body (an HTML/login page with a
# perfectly correct `Content-Length` for ITSELF) used to be renamed over
# `dest_path` and reported `"ok"` anyway -- root cause of a real
# `json.JSONDecodeError` out of `AnimaLoaderPanel`. Both gates run BEFORE the
# atomic rename; on either failure `dest_path` is never touched and `.part`
# is cleaned up, same contract as every other failure reason.
# ---------------------------------------------------------------------------


def test_stream_download_short_read_with_known_length_is_incomplete():
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        dest = os.path.join(loras_root, "dropped.safetensors")

        # The server PROMISED 1000 bytes via Content-Length, but the stream
        # only actually delivers 500 before ending (a dropped connection /
        # the server closing early) -- indistinguishable from a clean finish
        # by `if not chunk: break` alone.
        def opener(url, timeout):
            return _FakeDownloadResponse(b"x" * 500, headers={"Content-Length": "1000"})

        result = download.stream_download("https://civitai.com/x", dest, opener=opener, chunk_size=64)
        assert result["reason"] == "incomplete"
        assert "500" in result["message"] and "1000" in result["message"]
        assert not os.path.isfile(dest)
        # §9c: an incomplete stream is RESUMABLE -- the bytes are kept (and
        # the message says so), but `dest` itself is never created.
        assert os.path.isfile(dest + ".part") and os.path.isfile(dest + ".part.json")
        assert "Retry continues" in result["message"]

        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            assert download.destination_exists("loras", "", "dropped.safetensors") is False
        finally:
            restore()


def test_stream_download_no_content_length_is_still_ok():
    # No `Content-Length` header at all -- the length gate can't run, so it
    # must be SKIPPED, not treated as a mismatch (`total` stays `None`).
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "no_length.bin")
        payload = b"y" * (2 * 1024 * 1024 + 3)

        def opener(url, timeout):
            return _FakeDownloadResponse(payload, headers={})

        result = download.stream_download("https://civitai.com/x", dest, opener=opener, chunk_size=1024 * 1024)
        assert result["reason"] == "ok"
        assert os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")
        with open(dest, "rb") as fh:
            assert fh.read() == payload


def test_stream_download_html_error_page_to_safetensors_dest_is_corrupt():
    # A wrong-content body: an HTML error/login page served with a perfectly
    # correct `Content-Length` FOR ITSELF -- the length gate alone can't
    # catch this, only the safetensors-header sanity check can.
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        dest = os.path.join(loras_root, "real_skin-step00000200.safetensors")
        body = b"<html><body>Please log in to continue</body></html>"

        def opener(url, timeout):
            return _FakeDownloadResponse(body, headers={"Content-Length": str(len(body))})

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "corrupt"
        assert not os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")

        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            assert download.destination_exists("loras", "", "real_skin-step00000200.safetensors") is False
        finally:
            restore()


def test_stream_download_valid_safetensors_header_is_ok():
    header_json = json.dumps({"__metadata__": {"format": "pt"}}).encode("utf-8")
    payload = struct.pack("<Q", len(header_json)) + header_json

    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "good.safetensors")

        def opener(url, timeout):
            return _FakeDownloadResponse(payload, headers={"Content-Length": str(len(payload))})

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "ok"
        assert os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")


def test_stream_download_non_safetensors_destination_skips_header_check():
    # Arbitrary bytes that would fail the safetensors header parse outright
    # -- but the destination is `.pt`, so the header gate must not apply.
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "legacy.pt")
        body = b"not a safetensors header at all"

        def opener(url, timeout):
            return _FakeDownloadResponse(body, headers={"Content-Length": str(len(body))})

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "ok"
        assert os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")


# ---------------------------------------------------------------------------
# 2026-07-30 fix #2: a `200` whose `Content-Type` is `text/html` is never a
# valid model file -- confirmed live, a gated LoRA's download landed as a
# 10 KB file that was actually Civitai's own login page, served with a
# genuine 200 and a correct `Content-Length` FOR ITSELF (so neither the
# length gate nor the safetensors-header gate is the right tool -- the fix
# is a Content-Type check BEFORE any bytes are read or written).
# ---------------------------------------------------------------------------


class _ReadTrackingDownloadResponse(_FakeDownloadResponse):
    """Same as `_FakeDownloadResponse`, plus recording whether `.read()` was
    ever called -- the HTML-content-type gate's whole point is failing
    BEFORE the body is read at all, and a plain assertion on written bytes
    can't distinguish "never read" from "read then discarded"."""

    def __init__(self, body: bytes, *, headers=None):
        super().__init__(body, headers=headers)
        self.read_called = False

    def read(self, n=-1):
        self.read_called = True
        return super().read(n)


def test_stream_download_html_200_response_is_key_required_not_corrupt():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "gated.safetensors")
        login_page = b"<!doctype html>\n<html lang=\"en\"><head><title>Civitai Login</title></head></html>"
        response = _ReadTrackingDownloadResponse(
            login_page, headers={"Content-Length": str(len(login_page)), "Content-Type": "text/html"},
        )

        def opener(url, timeout):
            return response

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "key_required"
        assert result["bytes_written"] == 0
        assert not os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")
        assert response.read_called is False  # the whole point: fail before reading the body


def test_stream_download_html_200_response_with_charset_param_is_still_key_required():
    # `_is_html_content_type` parses a MEDIA TYPE, not the whole header
    # string -- a trailing `charset=utf-8` parameter must not defeat it.
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "gated.safetensors")
        login_page = b"<!doctype html><html><head><title>Civitai Login</title></head></html>"
        response = _ReadTrackingDownloadResponse(
            login_page,
            headers={"Content-Length": str(len(login_page)), "Content-Type": "text/html; charset=utf-8"},
        )

        def opener(url, timeout):
            return response

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "key_required"
        assert result["bytes_written"] == 0
        assert not os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")
        assert response.read_called is False


def test_stream_download_binary_content_type_still_downloads_successfully():
    # The control case: a normal `application/octet-stream` response must
    # still stream and land exactly as before -- this fix must not touch the
    # ordinary success path.
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "real.safetensors")
        header_json = json.dumps({"__metadata__": {"format": "pt"}}).encode("utf-8")
        payload = struct.pack("<Q", len(header_json)) + header_json

        def opener(url, timeout):
            return _FakeDownloadResponse(
                payload, headers={"Content-Length": str(len(payload)), "Content-Type": "application/octet-stream"},
            )

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "ok"
        assert os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")


def test_stream_download_missing_content_type_header_still_downloads():
    # No `Content-Type` header at all -- must not invent a requirement the
    # server never stated (same stance as the missing-Content-Length case).
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "no_content_type.bin")
        payload = b"z" * (1024 * 1024 + 5)

        def opener(url, timeout):
            return _FakeDownloadResponse(payload, headers={"Content-Length": str(len(payload))})

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "ok"
        assert os.path.isfile(dest)
        assert not os.path.isfile(dest + ".part")


# A real Civitai "you must be logged in to download this" body -- verified
# live (2026-07-30) against three actual early-access LoRA versions:
# `Content-Type: application/json`, `{"error": "Unauthorized", "message":
# "The creator of this asset requires you to be logged in to download it"}`.
_CIVITAI_KEY_REQUIRED_BODY = json.dumps({
    "error": "Unauthorized",
    "message": "The creator of this asset requires you to be logged in to download it",
}).encode("utf-8")


def _http_error_with_body(code: int, body: bytes, *, content_type: str = "application/json; charset=utf-8"):
    """A real `urllib.error.HTTPError` with an actually-readable `.headers`/
    `.read()` -- unlike the bare `HTTPError(url, code, msg, None, None)`
    shape used elsewhere in this file (which is fine for tests that never
    look past `.code`), `_is_key_required_body` needs a genuine
    Content-Type header and a genuine body stream to classify against."""
    hdrs = email.message.Message()
    hdrs["Content-Type"] = content_type
    return urllib.error.HTTPError("https://civitai.com/x", code, "reason", hdrs, io.BytesIO(body))


def test_stream_download_401_with_confirmed_body_is_key_required():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "gated.safetensors")

        def opener(url, timeout):
            raise _http_error_with_body(401, _CIVITAI_KEY_REQUIRED_BODY)

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "key_required"
        assert not os.path.isfile(dest)


def test_stream_download_403_with_confirmed_body_is_also_key_required():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "gated.safetensors")

        def opener(url, timeout):
            raise _http_error_with_body(403, _CIVITAI_KEY_REQUIRED_BODY)

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "key_required"


def test_stream_download_401_without_a_body_is_forbidden_not_key_required():
    # The actual 2026-07-30 bug: an edge/WAF-level 401 (e.g. the rejected
    # User-Agent) carries no confirming Civitai auth-error body -- this used
    # to be reported as `key_required` unconditionally, turning a public
    # file's download failure into a confidently wrong claim.
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "not_actually_gated.safetensors")

        def opener(url, timeout):
            raise urllib.error.HTTPError("url", 401, "Unauthorized", None, None)

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "offline"
        assert result["offline_reason"] == "forbidden"
        assert not os.path.isfile(dest)


def test_stream_download_403_with_html_body_is_forbidden_not_key_required():
    # A non-JSON (e.g. an HTML block/challenge page) 403 must not be read as
    # "needs a key" either -- only Civitai's own confirmed JSON shape does.
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "not_actually_gated.safetensors")

        def opener(url, timeout):
            raise _http_error_with_body(403, b"<html>Access Denied</html>", content_type="text/html")

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "offline"
        assert result["offline_reason"] == "forbidden"


def test_stream_download_401_with_unrelated_json_body_is_forbidden_not_key_required():
    # JSON, but not Civitai's own auth-refusal shape -- still not confirmed.
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "not_actually_gated.safetensors")

        def opener(url, timeout):
            raise _http_error_with_body(401, json.dumps({"error": "SomethingElse"}).encode("utf-8"))

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "offline"
        assert result["offline_reason"] == "forbidden"


def test_stream_download_404_is_offline_notfound():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "missing.safetensors")

        def opener(url, timeout):
            raise urllib.error.HTTPError("url", 404, "Not Found", None, None)

        result = download.stream_download("https://civitai.com/x", dest, opener=opener)
        assert result["reason"] == "offline"
        assert result["offline_reason"] == "notfound"


def test_stream_download_interrupted_mid_stream_leaves_nothing_the_presence_check_counts():
    # THE explicit regression this task's correction asked for: a download
    # that writes SOME bytes and then fails mid-transfer must leave the
    # destination in a state where `destination_exists` reports False --
    # never a truncated file mistaken for "installed".
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        dest = os.path.join(loras_root, "interrupted.safetensors")

        class _FlakyResponse:
            def __init__(self):
                self.headers = {}
                self._reads = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n=-1):
                self._reads += 1
                if self._reads == 1:
                    return b"partial-bytes-that-never-complete"
                raise urllib.error.URLError(OSError("connection reset"))

        def opener(url, timeout):
            return _FlakyResponse()

        result = download.stream_download("https://civitai.com/x", dest, opener=opener, chunk_size=8)
        assert result["reason"] == "offline"
        assert not os.path.isfile(dest)
        # §9c: kept for resuming -- but never counted as installed (below).
        assert os.path.isfile(dest + ".part")
        assert "OSError" in result["message"] or "URLError" in result["message"] or "connection reset" in result["message"]

        restore = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            assert download.destination_exists("loras", "", "interrupted.safetensors") is False
        finally:
            restore()


def test_download_manager_start_progress_and_completion():
    def fake_stream(url, dest_path, *, max_size_bytes, timeout, progress_cb, should_cancel):
        progress_cb(50, 100)
        progress_cb(100, 100)
        return {"reason": "ok", "message": "", "bytes_written": 100}

    manager = download.DownloadManager(stream_fn=fake_stream)
    result = manager.start("job-1", "https://civitai.com/x", "/tmp/does-not-matter.safetensors")
    # (2026-08 queue rework: `start` now also carries `"message": ""`.)
    assert result == {"reason": "started", "message": "", "job_id": "job-1"}

    # `start` launches a background thread -- give it a moment to finish
    # (the fake stream_fn returns immediately, no real I/O) before asserting
    # on the manager's own state.
    for _ in range(200):
        progress = manager.progress("job-1")
        if progress["status"] not in ("downloading",):
            break
        time.sleep(0.005)
    assert progress["reason"] == "ok"
    assert progress["status"] == "ok"
    assert progress["bytes"] == 100
    assert progress["total"] == 100


def test_download_manager_unknown_job_id():
    manager = download.DownloadManager(stream_fn=lambda *a, **k: {"reason": "ok", "bytes_written": 0})
    assert manager.progress("no-such-job")["reason"] == "unknown_job"
    assert manager.cancel("no-such-job")["reason"] == "unknown_job"


def test_download_manager_cancel_signals_should_cancel_and_reaches_cancelled_status():
    cancel_seen = threading.Event()

    def fake_stream(url, dest_path, *, max_size_bytes, timeout, progress_cb, should_cancel):
        for _ in range(200):
            if should_cancel():
                cancel_seen.set()
                return {"reason": "cancelled", "message": "Download cancelled.", "bytes_written": 0}
            time.sleep(0.005)
        return {"reason": "ok", "bytes_written": 0}

    manager = download.DownloadManager(stream_fn=fake_stream)
    manager.start("job-c", "https://civitai.com/c", "/tmp/c.safetensors")
    cancel_result = manager.cancel("job-c")
    assert cancel_result["reason"] == "cancelling"
    assert cancel_seen.wait(timeout=5)

    for _ in range(200):
        progress = manager.progress("job-c")
        if progress["status"] != "downloading":
            break
        time.sleep(0.005)
    assert progress["status"] == "cancelled"


# ---------------------------------------------------------------------------
# 2026-07-30 "no info sidecar, no preview image" fix: `fetch_preview_image`,
# `finalize_successful_download`, and the `DownloadManager` wiring that runs
# it ONLY after a real download reaches `"ok"`.
# ---------------------------------------------------------------------------


def test_preview_extension_for_content_type_maps_known_types_and_rejects_unknown():
    assert download._preview_extension_for_content_type("image/png") == ".preview.png"
    assert download._preview_extension_for_content_type("image/jpeg; charset=binary") == ".preview.jpeg"
    assert download._preview_extension_for_content_type("image/webp") == ".preview.webp"
    assert download._preview_extension_for_content_type("image/gif") is None
    assert download._preview_extension_for_content_type("text/html") is None
    assert download._preview_extension_for_content_type(None) is None
    assert download._preview_extension_for_content_type(123) is None


def test_fetch_preview_image_success_writes_file_with_correct_extension():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()
        payload = b"\x89PNG-fake-bytes"

        def opener(url, timeout):
            return _FakeDownloadResponse(payload, headers={"Content-Type": "image/png"})

        result = download.fetch_preview_image("https://image.civitai.com/x.png", dest_model, opener=opener)
        assert result == os.path.join(tmp, "a.preview.png")
        assert os.path.isfile(result)
        with open(result, "rb") as fh:
            assert fh.read() == payload
        # `local.find_preview_path` -- our own reader -- finds it too.
        assert local.find_preview_path(dest_model) == result


def test_fetch_preview_image_normalises_a_still_url_to_the_untransformed_original():
    # Owner reversal, 2026-07-31: "save the ORIGINAL image on disk" --
    # `fetch_preview_image` must normalise WHATEVER url it's handed
    # (untransformed here) to `original=true` before the opener ever sees
    # it, for a still (`.jpeg`).
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()
        requested = []

        def opener(url, timeout):
            requested.append(url)
            return _FakeDownloadResponse(b"jpegbytes", headers={"Content-Type": "image/jpeg"})

        download.fetch_preview_image(
            "https://image.civitai.com/xyz/original=true/1917130.jpeg", dest_model, opener=opener,
        )
        assert requested == ["https://image.civitai.com/xyz/original=true/1917130.jpeg"]


def test_fetch_preview_image_normalises_an_already_transformed_still_url_to_the_original():
    # The frontend sends back the URL of the candidate it's already
    # displaying, which carries `anim=false,width=256` -- for a still, that
    # must still become the untransformed original, not pass through
    # untouched and not stay at width=256.
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()
        requested = []

        def opener(url, timeout):
            requested.append(url)
            return _FakeDownloadResponse(b"jpegbytes", headers={"Content-Type": "image/jpeg"})

        download.fetch_preview_image(
            "https://image.civitai.com/xyz/anim=false,width=256/1917130.jpeg", dest_model, opener=opener,
        )
        assert requested == ["https://image.civitai.com/xyz/original=true/1917130.jpeg"]


def test_fetch_preview_image_normalises_a_video_url_to_the_poster_frame_transform():
    # Unchanged by the reversal: a video candidate can't use `original=true`
    # (that returns the actual video) -- it still needs the poster-frame
    # extraction, just at width=256 now instead of width=450.
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()
        requested = []

        def opener(url, timeout):
            requested.append(url)
            return _FakeDownloadResponse(b"jpegbytes", headers={"Content-Type": "image/jpeg"})

        download.fetch_preview_image(
            "https://image.civitai.com/xyz/original=true/135268953.mp4", dest_model, opener=opener,
        )
        assert requested == ["https://image.civitai.com/xyz/anim=false,width=256/135268953.mp4"]


def test_fetch_preview_image_a_video_content_type_response_writes_no_file():
    # Belt and braces (§7c-iv): if a video's response ever comes back as
    # `video/mp4` -- whether because the URL sniff misidentified it, or a
    # genuinely mislabeled candidate -- `_PREVIEW_CONTENT_TYPES` doesn't map
    # it to an extension, so NO file is written, rather than an `.mp4`
    # saved under an image extension.
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            return _FakeDownloadResponse(b"\x00\x00\x00\x18ftypmp42fake", headers={"Content-Type": "video/mp4"})

        result = download.fetch_preview_image(
            "https://image.civitai.com/xyz/original=true/135268953.mp4", dest_model, opener=opener,
        )
        assert result is None
        assert local.find_preview_path(dest_model) is None
        assert os.listdir(tmp) == ["a.safetensors"]


def test_fetch_preview_image_rejects_non_https_url_without_calling_opener():
    def _must_not_be_called(*args, **kwargs):
        raise AssertionError("a non-HTTPS preview url must never reach the opener")

    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()
        result = download.fetch_preview_image("http://image.civitai.com/x.png", dest_model, opener=_must_not_be_called)
        assert result is None
        assert local.find_preview_path(dest_model) is None


def test_fetch_preview_image_is_safe_redirect_refusal_never_calls_the_opener():
    # Same SSRF guard `stream_download`'s redirect handling uses
    # (`_is_safe_redirect`) -- gates the INITIAL preview url too (see
    # `fetch_preview_image`'s own docstring for why this, not
    # `is_allowed_download_url`, is the right analogue here).
    previous = download._is_safe_redirect
    download._is_safe_redirect = lambda url: False
    try:
        calls = []

        def opener(url, timeout):
            calls.append(url)
            raise AssertionError("must never be called once _is_safe_redirect refuses")

        with tempfile.TemporaryDirectory() as tmp:
            dest_model = os.path.join(tmp, "a.safetensors")
            open(dest_model, "wb").close()
            result = download.fetch_preview_image("https://evil.example.com/x.png", dest_model, opener=opener)
            assert result is None
            assert calls == []
    finally:
        download._is_safe_redirect = previous


def test_fetch_preview_image_unknown_content_type_is_rejected_body_never_written():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            return _FakeDownloadResponse(b"<html>not an image</html>", headers={"Content-Type": "text/html"})

        result = download.fetch_preview_image("https://image.civitai.com/x", dest_model, opener=opener)
        assert result is None
        assert local.find_preview_path(dest_model) is None


def test_fetch_preview_image_oversized_body_is_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            return _FakeDownloadResponse(b"x" * 4096, headers={"Content-Type": "image/png"})

        result = download.fetch_preview_image(
            "https://image.civitai.com/x.png", dest_model, opener=opener, max_bytes=1024,
        )
        assert result is None
        assert local.find_preview_path(dest_model) is None


def test_fetch_preview_image_opener_raising_returns_none_never_raises():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            raise urllib.error.URLError(OSError("connection reset"))

        result = download.fetch_preview_image("https://image.civitai.com/x.png", dest_model, opener=opener)
        assert result is None
        assert local.find_preview_path(dest_model) is None


# ---------------------------------------------------------------------------
# 2026-08-03 fix -- Bug 1 ("a single `read()` is not a whole body") and Bug 2
# ("the extension is taken from a header that lied"), diagnosed against the
# owner's live server (a blank UNET thumbnail: the saved `.preview.jpeg` was
# 2,048,000 bytes while the actual WebP bytes' own RIFF header declared
# 5,584,420 -- a single `response.read(max_bytes + 1)` had been treated as
# the whole body).
# ---------------------------------------------------------------------------


class _ShortReadDownloadResponse:
    """Same shape as `_FakeDownloadResponse` above, EXCEPT `.read(n)`
    deliberately returns at most `max_chunk` bytes per call regardless of
    how large `n` is or how much MORE is genuinely buffered and available --
    simulating a chunked HTTP response, where a single `read(n)` call
    returns only whatever happened to be delivered so far. This is the
    fake the task brief calls "the whole point": a well-behaved fake that
    always hands back everything requested in one call (like
    `_FakeDownloadResponse` above) can never expose Bug 1, since the
    now-fixed code and the old buggy code behave identically against it.
    """

    def __init__(self, body: bytes, *, headers=None, max_chunk: int = 16):
        self._body = body
        self.headers = headers or {}
        self._max_chunk = max_chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        if not self._body:
            return b""
        take = self._max_chunk if (n is None or n < 0) else min(n, self._max_chunk)
        data, self._body = self._body[:take], self._body[take:]
        return data


class _RaisesAfterFirstReadResponse:
    """`.read()` returns one short chunk, then raises on every call after --
    simulating a connection that drops mid-transfer, PARTWAY through
    assembling the body (not on the very first byte, and not via the opener
    call itself, which `test_fetch_preview_image_opener_raising_returns_none_
    never_raises` above already covers)."""

    def __init__(self, first_chunk: bytes, exc: Exception, *, headers=None):
        self._first_chunk = first_chunk
        self._exc = exc
        self._used = False
        self.headers = headers or {"Content-Type": "image/png"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        if not self._used:
            self._used = True
            return self._first_chunk
        raise self._exc


# A real (short, but genuinely valid-signature) PNG/JPEG/WebP/GIF prefix,
# for the sniffing tests below -- the SAME four signatures `_sniff_media_
# type`'s own docstring names.
_REAL_PNG_PREFIX = b"\x89PNG\r\n\x1a\n" + b"rest-of-a-fake-png"
_REAL_JPEG_PREFIX = b"\xff\xd8\xff\xe0" + b"rest-of-a-fake-jpeg"
_REAL_WEBP_PREFIX = b"RIFF" + struct.pack("<I", 100) + b"WEBP" + b"rest-of-a-fake-webp"
_REAL_GIF_PREFIX = b"GIF89a" + b"rest-of-a-fake-gif"


def test_sniff_media_type_detects_all_four_known_signatures():
    assert download._sniff_media_type(_REAL_PNG_PREFIX) == "image/png"
    assert download._sniff_media_type(_REAL_JPEG_PREFIX) == "image/jpeg"
    assert download._sniff_media_type(_REAL_WEBP_PREFIX) == "image/webp"
    assert download._sniff_media_type(_REAL_GIF_PREFIX) == "image/gif"


def test_sniff_media_type_returns_none_for_unrecognised_bytes():
    assert download._sniff_media_type(b"<html>not an image</html>") is None
    assert download._sniff_media_type(b"") is None
    assert download._sniff_media_type(b"RIFF-but-not-webp") is None


def test_fetch_preview_image_assembles_the_full_body_across_many_short_reads():
    # The bug, reproduced directly: a payload comfortably under `max_bytes`,
    # but delivered 16 bytes at a time -- the old single-`read()` code would
    # have saved only the first 16 bytes and called it done.
    payload = _REAL_PNG_PREFIX * 200  # comfortably larger than one short read
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            return _ShortReadDownloadResponse(payload, headers={"Content-Type": "image/png"}, max_chunk=16)

        result = download.fetch_preview_image("https://image.civitai.com/x.png", dest_model, opener=opener)
        assert result == os.path.join(tmp, "a.preview.png")
        with open(result, "rb") as fh:
            assert fh.read() == payload  # the WHOLE body, not just the first short read


def test_fetch_preview_image_oversized_body_across_short_reads_still_rejects_and_leaves_no_file():
    # The cap must still be enforced once the accumulated total (across many
    # short reads) exceeds it -- not just when a single big read already did.
    payload = b"x" * 4096
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            return _ShortReadDownloadResponse(payload, headers={"Content-Type": "image/png"}, max_chunk=16)

        result = download.fetch_preview_image(
            "https://image.civitai.com/x.png", dest_model, opener=opener, max_bytes=1024,
        )
        assert result is None
        assert local.find_preview_path(dest_model) is None
        assert not os.path.isfile(os.path.join(tmp, "a.preview.png") + ".part")
        assert os.listdir(tmp) == ["a.safetensors"]  # nothing else was ever written


def test_fetch_preview_image_a_read_raising_partway_leaves_no_file():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            return _RaisesAfterFirstReadResponse(b"partial-bytes-only", ConnectionResetError("dropped"))

        result = download.fetch_preview_image("https://image.civitai.com/x.png", dest_model, opener=opener)
        assert result is None
        assert local.find_preview_path(dest_model) is None
        assert os.listdir(tmp) == ["a.safetensors"]


def test_fetch_preview_image_names_the_file_from_actual_bytes_even_when_the_header_disagrees():
    # The confirmed live bug, Bug 2: real WebP bytes served under a LYING
    # `Content-Type: image/jpeg` -- must be saved as `.preview.webp`, not
    # `.preview.jpeg`, whatever the header claims.
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            return _FakeDownloadResponse(_REAL_WEBP_PREFIX, headers={"Content-Type": "image/jpeg"})

        result = download.fetch_preview_image("https://image.civitai.com/x.png", dest_model, opener=opener)
        assert result == os.path.join(tmp, "a.preview.webp")
        with open(result, "rb") as fh:
            assert fh.read() == _REAL_WEBP_PREFIX


def test_fetch_preview_image_falls_back_to_the_header_only_when_the_magic_is_unrecognised():
    # Genuinely unrecognisable bytes (no known signature) -- the header is
    # still consulted as the fallback, same as before this fix.
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()
        payload = b"totally-opaque-bytes-not-a-known-signature"

        def opener(url, timeout):
            return _FakeDownloadResponse(payload, headers={"Content-Type": "image/png"})

        result = download.fetch_preview_image("https://image.civitai.com/x.png", dest_model, opener=opener)
        assert result == os.path.join(tmp, "a.preview.png")


def test_fetch_preview_image_leaves_no_part_file_behind_on_success():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            return _FakeDownloadResponse(_REAL_PNG_PREFIX, headers={"Content-Type": "image/png"})

        result = download.fetch_preview_image("https://image.civitai.com/x.png", dest_model, opener=opener)
        assert result is not None
        assert not os.path.isfile(result + ".part")
        assert sorted(os.listdir(tmp)) == ["a.preview.png", "a.safetensors"]


def test_fetch_preview_image_final_rename_failure_cleans_up_the_part_file():
    # A failure at the very last step (the atomic rename) must still leave
    # NO file behind -- `_cleanup_part` runs on that path too, not just on a
    # network-level failure.
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def opener(url, timeout):
            return _FakeDownloadResponse(_REAL_PNG_PREFIX, headers={"Content-Type": "image/png"})

        previous_replace = download.os.replace

        def raising_replace(*args, **kwargs):
            raise OSError("simulated disk-full on rename")

        download.os.replace = raising_replace
        try:
            result = download.fetch_preview_image("https://image.civitai.com/x.png", dest_model, opener=opener)
            assert result is None
            assert local.find_preview_path(dest_model) is None
            assert os.listdir(tmp) == ["a.safetensors"]  # the `.part` file was cleaned up too
        finally:
            download.os.replace = previous_replace


# --- finalize_successful_download -------------------------------------------


def test_finalize_successful_download_writes_sidecar_and_preview():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()
        civitai_meta = {"model_id": 1, "version_id": 2, "name": "X", "base_model": "SDXL", "tags": ["character"], "triggers": ["mytrigger"]}
        opener_calls = []

        def preview_opener(url, timeout):
            opener_calls.append(url)
            return _FakeDownloadResponse(b"imgbytes", headers={"Content-Type": "image/jpeg"})

        download.finalize_successful_download(
            dest_model, civitai_meta=civitai_meta, preview_url="https://image.civitai.com/x.jpg",
            preview_opener=preview_opener,
        )

        cached = sidecar.read_sidecar(dest_model)
        assert cached is not None
        parsed = civitai_parse.parse_model_version(cached)
        assert parsed["name"] == "X"
        assert parsed["base_model"] == "SDXL"
        assert parsed["triggers"] == ["mytrigger"]

        preview_path = local.find_preview_path(dest_model)
        assert preview_path == os.path.join(tmp, "a.preview.jpeg")
        assert opener_calls == ["https://image.civitai.com/x.jpg"]


def test_finalize_successful_download_no_civitai_meta_or_preview_url_is_a_no_op():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def _must_not_be_called(*args, **kwargs):
            raise AssertionError("no preview_url was given -- the opener must never be reached")

        download.finalize_successful_download(dest_model, preview_opener=_must_not_be_called)
        assert sidecar.read_sidecar(dest_model) is None
        assert local.find_preview_path(dest_model) is None


def test_finalize_successful_download_civitai_enabled_false_skips_the_preview_fetch_but_still_writes_sidecar():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def _must_not_be_called(*args, **kwargs):
            raise AssertionError("civitai_enabled=False -- the preview opener must never be called at all")

        download.finalize_successful_download(
            dest_model,
            civitai_meta={"model_id": 1, "name": "X"},
            preview_url="https://image.civitai.com/x.jpg",
            civitai_enabled=False,
            preview_opener=_must_not_be_called,
        )
        # The sidecar write is NOT a network call -- unaffected by the flag.
        cached = sidecar.read_sidecar(dest_model)
        assert cached is not None
        assert civitai_parse.parse_model_version(cached)["name"] == "X"
        assert local.find_preview_path(dest_model) is None


def test_finalize_successful_download_preview_fetch_failure_never_raises_and_sidecar_still_written():
    # THE explicit regression this task's correction asked for: "a preview
    # fetch that raises/times out ⇒ the model download still reports ok,
    # sidecar still written, no preview file."
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()

        def raising_preview_opener(url, timeout):
            raise socket.timeout("timed out")

        # Must not raise.
        download.finalize_successful_download(
            dest_model,
            civitai_meta={"model_id": 1, "name": "X"},
            preview_url="https://image.civitai.com/x.jpg",
            preview_opener=raising_preview_opener,
        )
        cached = sidecar.read_sidecar(dest_model)
        assert cached is not None
        assert civitai_parse.parse_model_version(cached)["name"] == "X"
        assert local.find_preview_path(dest_model) is None


def test_finalize_successful_download_overwrite_policy_sidecar_always_preview_never_when_one_exists():
    # Overwrite policy, pinned: `.civitai.info` is ALWAYS refreshed; an
    # EXISTING preview (ours or another tool's) is NEVER clobbered.
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "a.safetensors")
        open(dest_model, "wb").close()
        # A stale sidecar already exists -- must be overwritten with fresh data.
        sidecar.write_sidecar(dest_model, {"modelId": 1, "id": 1, "baseModel": "Stale"})
        # A preview already exists (simulating another tool's file, or an
        # earlier download) -- must be left untouched.
        existing_preview = os.path.join(tmp, "a.preview.webp")
        with open(existing_preview, "wb") as fh:
            fh.write(b"already-here")

        def _must_not_be_called(*args, **kwargs):
            raise AssertionError("a preview already exists -- the opener must never be called")

        download.finalize_successful_download(
            dest_model,
            civitai_meta={"model_id": 2, "version_id": 3, "name": "Fresh", "base_model": "SDXL"},
            preview_url="https://image.civitai.com/x.jpg",
            preview_opener=_must_not_be_called,
        )

        cached = sidecar.read_sidecar(dest_model)
        parsed = civitai_parse.parse_model_version(cached)
        assert parsed["name"] == "Fresh"  # overwritten, stale data gone
        assert parsed["base_model"] == "SDXL"

        # The pre-existing preview is exactly as it was -- never touched.
        assert local.find_preview_path(dest_model) == existing_preview
        with open(existing_preview, "rb") as fh:
            assert fh.read() == b"already-here"


# --- DownloadManager wiring: finalize runs ONLY on a real "ok" -------------


def test_download_manager_start_runs_finalize_on_ok_writing_sidecar_and_preview():
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "ok.safetensors")

        def fake_stream(url, dest_path, *, max_size_bytes, timeout, progress_cb, should_cancel):
            open(dest_path, "wb").close()  # simulate the atomic rename already having happened
            return {"reason": "ok", "message": "", "bytes_written": 0}

        preview_calls = []

        def preview_opener(url, timeout):
            preview_calls.append(url)
            return _FakeDownloadResponse(b"imgbytes", headers={"Content-Type": "image/png"})

        manager = download.DownloadManager(stream_fn=fake_stream, preview_opener=preview_opener)
        manager.start(
            "job-ok", "https://civitai.com/x", dest_model,
            civitai_meta={"model_id": 1, "name": "X"},
            preview_url="https://image.civitai.com/x.png",
        )
        for _ in range(200):
            progress = manager.progress("job-ok")
            if progress["status"] != "downloading":
                break
            time.sleep(0.005)
        assert progress["status"] == "ok"  # the download itself still reports ok
        assert sidecar.read_sidecar(dest_model) is not None
        assert local.find_preview_path(dest_model) == os.path.join(tmp, "ok.preview.png")
        assert preview_calls == ["https://image.civitai.com/x.png"]


def test_download_manager_start_never_finalizes_on_a_failed_download_directory_stays_clean():
    # "A failed/short/HTML download writes no sidecar and no preview --
    # assert the directory is clean" -- exercised here at the FULL manager
    # level, `civitai_meta`/`preview_url` supplied exactly as a real caller
    # would, on a download that does NOT reach `"ok"`.
    with tempfile.TemporaryDirectory() as tmp:
        dest_model = os.path.join(tmp, "failed.safetensors")

        def fake_stream(url, dest_path, *, max_size_bytes, timeout, progress_cb, should_cancel):
            # No file written -- matches a real failed/incomplete/corrupt
            # `stream_download` outcome (dest_path never touched).
            return {"reason": "corrupt", "message": "not a valid file", "bytes_written": 0}

        def _must_not_be_called(*args, **kwargs):
            raise AssertionError("finalize must never run for a non-ok result")

        manager = download.DownloadManager(stream_fn=fake_stream, preview_opener=_must_not_be_called)
        manager.start(
            "job-bad", "https://civitai.com/x", dest_model,
            civitai_meta={"model_id": 1, "name": "X"},
            preview_url="https://image.civitai.com/x.png",
        )
        for _ in range(200):
            progress = manager.progress("job-bad")
            if progress["status"] != "downloading":
                break
            time.sleep(0.005)
        assert progress["status"] == "corrupt"
        assert not os.path.isfile(dest_model)
        assert sidecar.read_sidecar(dest_model) is None
        assert local.find_preview_path(dest_model) is None
        assert os.listdir(tmp) == []  # the directory is genuinely clean


# ---------------------------------------------------------------------------
# M2 -- keys.py: the §8 resolution ladder.
# ---------------------------------------------------------------------------


def test_resolve_api_key_setting_wins_over_env():
    previous = keys.get_setting
    keys.get_setting = lambda setting_id, default=None: "setting-key" if setting_id == keys.SETTING_ID else default
    try:
        resolved = keys.resolve_api_key(env={"CIVITAI_API_KEY": "env-key"})
        assert resolved.api_key == "setting-key"
        assert resolved.source == "setting"
        assert resolved.public_only is False
    finally:
        keys.get_setting = previous


def test_resolve_api_key_falls_back_to_env_when_no_setting():
    previous = keys.get_setting
    keys.get_setting = lambda setting_id, default=None: default  # nothing set
    try:
        resolved = keys.resolve_api_key(env={"CIVITAI_API_KEY": "env-key"})
        assert resolved.api_key == "env-key"
        assert resolved.source == "env"
        assert resolved.public_only is False
    finally:
        keys.get_setting = previous


def test_resolve_api_key_public_only_when_neither_is_set():
    previous = keys.get_setting
    keys.get_setting = lambda setting_id, default=None: default
    try:
        resolved = keys.resolve_api_key(env={})
        assert resolved.api_key is None
        assert resolved.source == "none"
        assert resolved.public_only is True
    finally:
        keys.get_setting = previous


def test_resolve_api_key_blank_values_are_treated_as_unset():
    previous = keys.get_setting
    keys.get_setting = lambda setting_id, default=None: "   "
    try:
        resolved = keys.resolve_api_key(env={"CIVITAI_API_KEY": "   "})
        assert resolved.api_key is None
        assert resolved.source == "none"
    finally:
        keys.get_setting = previous


# ---------------------------------------------------------------------------
# M2 -- rate_limit.py.
# ---------------------------------------------------------------------------


def test_min_interval_limiter_allows_then_refuses_then_allows_again():
    clock = {"t": 0.0}
    limiter = rate_limit.MinIntervalLimiter(1.5, clock=lambda: clock["t"])
    assert limiter.allow() is True
    assert limiter.allow() is False  # same instant -- too soon
    clock["t"] += 1.0
    assert limiter.allow() is False  # still under 1.5s
    clock["t"] += 0.6
    assert limiter.allow() is True  # 1.6s since the last ALLOWED call


def test_min_interval_limiter_seconds_until_allowed():
    clock = {"t": 0.0}
    limiter = rate_limit.MinIntervalLimiter(2.0, clock=lambda: clock["t"])
    assert limiter.seconds_until_allowed() == 0.0  # never called yet
    limiter.allow()
    clock["t"] += 0.5
    assert limiter.seconds_until_allowed() == 1.5


# ---------------------------------------------------------------------------
# M2 -- api.py: search_impl / download_start_impl / download_progress_impl /
# download_cancel_impl.
# ---------------------------------------------------------------------------


def _install_permissive_search_limiter():
    """Swaps in an always-allow rate limiter for a `search_impl` test that
    isn't itself testing rate-limiting -- avoids cross-test bleed from the
    real, shared `_SEARCH_LIMITER` singleton (tests run fast enough back-to-
    back that its real 1.5s interval would otherwise flakily reject a LATER
    test's first call)."""
    previous = mb_api._SEARCH_LIMITER
    mb_api._SEARCH_LIMITER = rate_limit.MinIntervalLimiter(0.0)
    return lambda: setattr(mb_api, "_SEARCH_LIMITER", previous)


class _FakeAiohttpQuery:
    """A minimal `aiohttp.MultiDictProxy`-shaped stand-in, built from a REAL,
    already-ENCODED query string via stdlib `urllib.parse.parse_qs` --
    exposes exactly the two methods `_search_query_to_payload` calls
    (`.get(key, default)`/`.getall(key, default)`), so the tests below
    exercise that function's OWN parsing of a real wire format rather than a
    hand-built payload dict (this repo's own test environment has neither
    `aiohttp` nor `multidict` installed -- verified -- which is why this
    class exists rather than importing `aiohttp.web.Request.query`
    directly). `keep_blank_values=True` matches aiohttp's own multidict: a
    `foo=` pair is a real, present, empty-string value, not an absent key."""

    def __init__(self, query_string):
        self._parsed = urllib.parse.parse_qs(query_string, keep_blank_values=True)

    def get(self, key, default=None):
        values = self._parsed.get(key)
        return values[0] if values else default

    def getall(self, key, default=None):
        return self._parsed.get(key, default if default is not None else [])


def test_search_query_to_payload_reads_repeated_types_and_base_model_from_a_real_query_string():
    # This is the exact wire format `civitai_api.mjs`'s `searchUnscoped`
    # sends (verified against that module's own test) -- pinning this
    # against a REAL query string, not a hand-built payload dict, is what
    # would have caught the M2b mismatch (2026-07-31): each side was
    # written against its own idea of the request shape.
    qs = (
        "kind=&query=skin+detail&types=LORA&types=Checkpoint"
        "&base_model=SDXL+1.0&base_model=Pony&sort=Newest&period=Month"
        "&level=4&cursor=abc&limit=10"
    )
    payload = mb_api._search_query_to_payload(_FakeAiohttpQuery(qs))
    assert payload == {
        "kind": "",
        "query": "skin detail",
        "types": ["LORA", "Checkpoint"],
        "base_model": ["SDXL 1.0", "Pony"],
        "sort": "Newest",
        "period": "Month",
        "level": "4",
        "cursor": "abc",
        "limit": 10,
    }


def test_search_query_to_payload_a_single_base_model_arrives_as_a_one_element_list():
    # The anchored panel's own single-value `base_model=X` -- must arrive as
    # a ONE-ELEMENT list, not a bare string, so `search_impl`/`civitai_
    # search.build_search_url` see exactly one shape for this field
    # regardless of caller.
    payload = mb_api._search_query_to_payload(_FakeAiohttpQuery("kind=loras&base_model=SDXL"))
    assert payload["base_model"] == ["SDXL"]
    assert payload["kind"] == "loras"


def test_search_query_to_payload_no_base_model_or_types_at_all_is_an_empty_list_not_none():
    payload = mb_api._search_query_to_payload(_FakeAiohttpQuery("kind=loras&query=x"))
    assert payload["base_model"] == []
    assert payload["types"] == []


def test_search_query_to_payload_no_kind_param_at_all_is_none_not_an_empty_string():
    # An absent `kind=` param (the modal's own request) must be `None` --
    # `search_impl` treats `None` as "unscoped" and `""` would be a
    # different (and wrong) thing to whitelist-check.
    payload = mb_api._search_query_to_payload(_FakeAiohttpQuery("query=x"))
    assert payload["kind"] is None


def test_search_query_to_payload_missing_limit_falls_back_to_the_default():
    payload = mb_api._search_query_to_payload(_FakeAiohttpQuery("kind=loras"))
    assert payload["limit"] == civitai_search.DEFAULT_LIMIT


def test_search_impl_rejects_unwhitelisted_kind_without_any_network():
    restore = _install_permissive_search_limiter()
    try:
        result = mb_api.search_impl({"kind": "../../etc", "query": "x"})
        assert result["reason"] == "invalid_kind"
        assert result["results"] == []
        assert result["public_only"] is True
    finally:
        restore()


def test_search_impl_happy_path_annotates_installed_and_gated_and_reports_public_only():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {
                "items": [{
                    "id": 1, "name": "Skin Detail XL", "type": "LORA",
                    "modelVersions": [{
                        "id": 10, "baseModel": "SDXL",
                        "files": [{"name": "skin.safetensors", "sizeKB": 1000,
                                   "downloadUrl": "https://civitai.com/x", "primary": True}],
                    }],
                }],
                "metadata": {"nextCursor": "next-page"},
            },
        }

    mb_api.civitai_search.search_models = fake_search_models
    # `search_impl` annotates `installed` via `download.destination_exists`,
    # which -- for a WHITELISTED kind -- reaches `local._model_dirs`'s own
    # unguarded `import folder_paths` (same as every other "valid kind"
    # test in this file); a real ComfyUI-less environment needs the stub.
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.search_impl({"kind": "loras", "query": "skin"})
            assert result["reason"] == "ok"
            assert result["next_cursor"] == "next-page"
            assert result["public_only"] is True  # no key configured in this test env
            card = result["results"][0]
            assert card["installed"] is False  # nothing on disk in this test env
            assert card["gated"] is False
            assert card["base_model"] == "SDXL"
            assert card["file_name"] == "skin.safetensors"
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_search_impl_kind_scoped_result_carries_the_scope_kind_and_is_otherwise_unchanged():
    # M2b task 2 -- every result now carries `kind`. A LOCKED (kind-scoped)
    # search uses that same fixed kind for every result, unconditionally --
    # no regression to `installed`/`gated`/etc, which this mirrors from the
    # existing happy-path test above.
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {"items": [{
                "id": 1, "name": "Skin Detail XL", "type": "LORA",
                "modelVersions": [{"id": 10, "baseModel": "SDXL",
                                   "files": [{"name": "skin.safetensors", "downloadUrl": "https://civitai.com/x", "primary": True}]}],
            }]},
        }

    mb_api.civitai_search.search_models = fake_search_models
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.search_impl({"kind": "loras", "query": "skin"})
            assert result["results"][0]["kind"] == "loras"
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_search_impl_unscoped_kind_absent_is_not_invalid_kind_and_derives_kind_per_result():
    # M2b task 1/2 -- the toolbar modal's unscoped search: no `kind` in the
    # payload at all must NOT be `invalid_kind`, and each result's OWN
    # Civitai `type` decides its derived `kind` (a LoRA result here, a
    # Checkpoint result there, in the SAME unscoped response).
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        assert kind is None  # search_impl must pass the absent kind straight through
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {"items": [
                {
                    "id": 1, "name": "A LoRA", "type": "LORA",
                    "modelVersions": [{"id": 10, "baseModel": "SDXL",
                                       "files": [{"name": "a.safetensors", "downloadUrl": "https://civitai.com/a", "primary": True}]}],
                },
                {
                    "id": 2, "name": "A Checkpoint", "type": "Checkpoint",
                    "modelVersions": [{"id": 20, "baseModel": "SDXL",
                                       "files": [{"name": "b.safetensors", "downloadUrl": "https://civitai.com/b", "primary": True}]}],
                },
                {
                    "id": 3, "name": "A Workflow", "type": "Workflows",
                    "modelVersions": [{"id": 30, "baseModel": "",
                                       "files": [{"name": "c.json", "downloadUrl": "https://civitai.com/c", "primary": True}]}],
                },
            ]},
        }

    mb_api.civitai_search.search_models = fake_search_models
    # Two DIFFERENT derived kinds ("loras" for result 1, "checkpoints" for
    # result 2) each reach `download.destination_exists` -> `local.
    # _model_dirs`'s own unguarded `import folder_paths` -- both need a
    # stub in this ComfyUI-less test environment (unlike the "Workflows"
    # result, whose derived kind is `None` and never touches it at all).
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        checkpoints_root = os.path.join(tmp, "checkpoints")
        os.makedirs(loras_root)
        os.makedirs(checkpoints_root)
        restore_fp = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root], "checkpoints": [checkpoints_root]},
            names_by_folder={"loras": [], "checkpoints": []},
        )
        try:
            result = mb_api.search_impl({"query": "x"})  # no "kind" key at all
            assert result["reason"] == "ok"
            by_id = {r["model_id"]: r for r in result["results"]}
            assert by_id[1]["kind"] == "loras"
            assert by_id[2]["kind"] == "checkpoints"
            # No folder for "Workflows" -- MUST be None, never a guessed
            # folder (M2b task 2's own warning: never write a Workflow into
            # loras/).
            assert by_id[3]["kind"] is None
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_search_impl_unscoped_search_never_touches_folder_paths_when_no_result_is_installable_locally():
    # An unscoped search with a result whose derived kind is `None`
    # (unmappable type) must never even attempt a local disk check for it --
    # `download.destination_exists(None, ...)` short-circuits via
    # `folder_for_kind(None) is None` long before any `folder_paths` import,
    # so this is safe to run with NO stub installed at all (same "never
    # touches folder_paths for an invalid kind" discipline as `local.
    # resolve_model_path`'s own dedicated test).
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {"items": [{
                "id": 1, "name": "A Workflow", "type": "Workflows",
                "modelVersions": [{"id": 10, "baseModel": "",
                                   "files": [{"name": "c.json", "downloadUrl": "https://civitai.com/c", "primary": True}]}],
            }]},
        }

    mb_api.civitai_search.search_models = fake_search_models
    try:
        result = mb_api.search_impl({"query": "x"})
        card = result["results"][0]
        assert card["kind"] is None
        assert card["installed"] is False
    finally:
        mb_api.civitai_search.search_models = previous_search_models
        restore_limiter()


def test_search_impl_unscoped_search_forwards_a_validated_types_list():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    seen_kwargs = []
    _install_fake_search_models_capturing_kwargs(seen_kwargs)
    try:
        mb_api.search_impl({"query": "x", "types": ["LORA", "NotReal"]})
        assert seen_kwargs[-1]["types"] == ["LORA", "NotReal"]  # search_impl passes it straight through --
        # `civitai_search.search_models`/`build_search_url` (already tested
        # directly above) are what actually validate/drop "NotReal".
    finally:
        mb_api.civitai_search.search_models = previous_search_models
        restore_limiter()


def test_search_impl_forwards_a_base_model_list_straight_through():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    seen_kwargs = []
    _install_fake_search_models_capturing_kwargs(seen_kwargs)
    try:
        mb_api.search_impl({"query": "x", "base_model": ["SDXL 1.0", "Pony"]})
        assert seen_kwargs[-1]["base_model"] == ["SDXL 1.0", "Pony"]
    finally:
        mb_api.civitai_search.search_models = previous_search_models
        restore_limiter()


def test_search_impl_an_empty_base_model_list_collapses_to_none_same_as_no_filter():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    seen_kwargs = []
    _install_fake_search_models_capturing_kwargs(seen_kwargs)
    try:
        mb_api.search_impl({"query": "x", "base_model": []})
        assert seen_kwargs[-1]["base_model"] is None
    finally:
        mb_api.civitai_search.search_models = previous_search_models
        restore_limiter()


def test_search_impl_flattens_primary_versions_triggers_and_preview_url_onto_the_result():
    # 2026-07-30 "no info sidecar, no preview image" fix: these are exactly
    # the two fields `download_start_impl`'s own `civitai_meta`/`preview_url`
    # payload fields expect the frontend to hand straight back.
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {
                "items": [{
                    "id": 1, "name": "Skin Detail XL", "type": "LORA",
                    "modelVersions": [{
                        "id": 10, "baseModel": "SDXL", "trainedWords": ["mytrigger"],
                        "images": [{"url": "https://image.civitai.com/safe.jpg", "nsfw": False, "nsfwLevel": 1}],
                        "files": [{"name": "skin.safetensors", "sizeKB": 1000,
                                   "downloadUrl": "https://civitai.com/x", "primary": True}],
                    }],
                }],
                "metadata": {},
            },
        }

    mb_api.civitai_search.search_models = fake_search_models
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.search_impl({"kind": "loras", "query": "skin"})
            card = result["results"][0]
            assert card["triggers"] == ["mytrigger"]
            assert card["preview_url"] == "https://image.civitai.com/safe.jpg"
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


# ---------------------------------------------------------------------------
# docs/lora-loader-design.md §7c-iv: `search_impl` takes a `level`, not an
# `nsfw` bool -- PG (level 1, the default) sends `nsfw=false` (the one real
# server-side guarantee); every other valid level sends `nsfw=true` (the
# only way to get the full gallery back, since the API has no per-level
# request parameter); a garbage level falls back to PG, same tolerance
# `sort`/`period` already get.
# ---------------------------------------------------------------------------


def _install_fake_search_models_capturing_kwargs(seen_kwargs):
    def fake_search_models(kind, query, **kwargs):
        seen_kwargs.append(kwargs)
        return {"reason": "found", "offline_reason": None, "message": "", "data": {"items": [], "metadata": {}}}
    mb_api.civitai_search.search_models = fake_search_models


def test_search_impl_default_level_is_pg_and_sends_nsfw_false():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    seen_kwargs = []
    _install_fake_search_models_capturing_kwargs(seen_kwargs)
    try:
        mb_api.search_impl({"kind": "loras", "query": "x"})
        assert seen_kwargs[-1]["nsfw"] is False
    finally:
        mb_api.civitai_search.search_models = previous_search_models
        restore_limiter()


def test_search_impl_level_one_sends_nsfw_false_every_other_valid_level_sends_nsfw_true():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    seen_kwargs = []
    _install_fake_search_models_capturing_kwargs(seen_kwargs)
    try:
        for level in civitai_search.LEVEL_VALUES:
            mb_api.search_impl({"kind": "loras", "query": "x", "level": level})
        assert seen_kwargs[0]["nsfw"] is False  # level 1 (PG)
        assert all(kwargs["nsfw"] is True for kwargs in seen_kwargs[1:])  # levels 2/4/8/16
    finally:
        mb_api.civitai_search.search_models = previous_search_models
        restore_limiter()


def test_search_impl_garbage_level_falls_back_to_pg_and_sends_nsfw_false():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    seen_kwargs = []
    _install_fake_search_models_capturing_kwargs(seen_kwargs)
    try:
        for bad in (0, 3, 32, "bogus", None):
            mb_api.search_impl({"kind": "loras", "query": "x", "level": bad})
        assert all(kwargs["nsfw"] is False for kwargs in seen_kwargs), seen_kwargs
    finally:
        mb_api.civitai_search.search_models = previous_search_models
        restore_limiter()


# ---------------------------------------------------------------------------
# docs task 2026-07-31 "Civitai search panel version picker": every version
# (not just the primary) gets its own `file_name`/`download_url`/`size_kb`/
# `gated`/`installed`/`images`, and the top-level flatten reads THOSE same
# per-version fields back off `versions[0]` -- one code path, not two.
# ---------------------------------------------------------------------------


def test_annotate_search_results_computes_all_five_fields_for_every_version_not_just_the_primary():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {"items": [{
                "id": 1, "name": "Multi Version LoRA",
                "modelVersions": [
                    {
                        "id": 10, "baseModel": "SDXL",
                        "images": [{"url": "https://image.civitai.com/original=true/one.jpg", "nsfw": False, "nsfwLevel": 1}],
                        "files": [{"name": "not_installed.safetensors", "sizeKB": 500,
                                   "downloadUrl": "https://civitai.com/a", "primary": True}],
                    },
                    {
                        "id": 9, "baseModel": "Pony", "earlyAccessEndsAt": "2099-01-01",
                        "images": [{"url": "https://image.civitai.com/original=true/two.jpg", "nsfw": False, "nsfwLevel": 1}],
                        "files": [{"name": "already_installed.safetensors", "sizeKB": 900,
                                   "downloadUrl": "https://civitai.com/b", "primary": True}],
                    },
                ],
            }]},
        }

    mb_api.civitai_search.search_models = fake_search_models
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        open(os.path.join(loras_root, "already_installed.safetensors"), "wb").close()
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.search_impl({"kind": "loras", "query": "x"})
            versions = result["results"][0]["versions"]
            assert len(versions) == 2

            v0, v1 = versions[0], versions[1]
            # The PRIMARY (first) version -- not gated, not installed.
            assert v0["file_name"] == "not_installed.safetensors"
            assert v0["download_url"] == "https://civitai.com/a"
            assert v0["size_kb"] == 500
            assert v0["gated"] is False
            assert v0["installed"] is False
            assert v0["images"] == [{"url": "https://image.civitai.com/anim=false,width=256/one.jpg", "nsfw_level": 1, "type": ""}]

            # The SECOND version -- gated (earlyAccessEndsAt) AND already on
            # disk. Both computed independently of the primary version's own
            # values -- a version picker needs each version's OWN truth.
            assert v1["file_name"] == "already_installed.safetensors"
            assert v1["download_url"] == "https://civitai.com/b"
            assert v1["size_kb"] == 900
            assert v1["gated"] is True
            assert v1["installed"] is True
            assert v1["images"] == [{"url": "https://image.civitai.com/anim=false,width=256/two.jpg", "nsfw_level": 1, "type": ""}]
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_annotate_search_results_top_level_flatten_matches_versions_zero_exactly():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {"items": [{
                "id": 1, "name": "Two Versions",
                "modelVersions": [
                    {
                        "id": 10, "baseModel": "SDXL", "trainedWords": ["trig"],
                        "images": [{"url": "https://image.civitai.com/original=true/one.jpg", "nsfw": False, "nsfwLevel": 1}],
                        "files": [{"name": "primary.safetensors", "sizeKB": 123,
                                   "downloadUrl": "https://civitai.com/a", "primary": True}],
                    },
                    {
                        "id": 9, "baseModel": "Pony",
                        "files": [{"name": "second.safetensors", "sizeKB": 456,
                                   "downloadUrl": "https://civitai.com/b", "primary": True}],
                    },
                ],
            }]},
        }

    mb_api.civitai_search.search_models = fake_search_models
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.search_impl({"kind": "loras", "query": "x"})
            card = result["results"][0]
            primary = card["versions"][0]

            # The published top-level contract's key set/meaning is
            # untouched -- these now read STRAIGHT OFF `versions[0]`'s own
            # just-computed fields (this function's own docstring), so they
            # must match it byte-for-byte, never merely "close".
            assert card["file_name"] == primary["file_name"] == "primary.safetensors"
            assert card["download_url"] == primary["download_url"] == "https://civitai.com/a"
            assert card["size_kb"] == primary["size_kb"] == 123
            assert card["gated"] == primary["gated"] is False
            assert card["installed"] == primary["installed"] is False
            assert card["base_model"] == primary["base_model"] == "SDXL"
            assert card["primary_version_id"] == primary["version_id"] == 10
            assert card["triggers"] == primary["triggers"] == ["trig"]
            assert card["preview_url"] == primary["preview_url"] == "https://image.civitai.com/original=true/one.jpg"
            assert card["images"] == primary["images"] == [
                {"url": "https://image.civitai.com/anim=false,width=256/one.jpg", "nsfw_level": 1, "type": ""},
            ]

            # The second version's own fields are untouched by the flatten
            # -- the top level is never a blend of both.
            second = card["versions"][1]
            assert second["file_name"] == "second.safetensors"
            assert second["base_model"] == "Pony"
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_search_impl_marks_a_result_installed_when_its_primary_file_is_already_on_disk():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {"items": [{
                "id": 1, "name": "X",
                "modelVersions": [{"id": 10, "baseModel": "SDXL",
                                   "files": [{"name": "already_have.safetensors", "downloadUrl": "https://civitai.com/x", "primary": True}]}],
            }]},
        }

    mb_api.civitai_search.search_models = fake_search_models
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        open(os.path.join(loras_root, "already_have.safetensors"), "wb").close()
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.search_impl({"kind": "loras", "query": "x"})
            assert result["results"][0]["installed"] is True
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


# ---------------------------------------------------------------------------
# The Checkpoint/UNet installed-check ambiguity (owner report: many Anima/
# Qwen/Flux-family models are typed `Checkpoint` on Civitai while shipping
# UNet-only weights -- `civitai_search.KIND_FOR_TYPE`'s own docstring). A
# `checkpoints`/`unet`-DERIVED result's `installed` field must check BOTH
# folders (`_installed_in_any_kind_folder`, `api.py`); every other kind
# (`loras`) keeps the single-folder check unchanged.
# ---------------------------------------------------------------------------

def _fake_search_models_one_checkpoint_typed_item(filename):
    def fake_search_models(kind, query, **kwargs):
        assert kind is None  # the modal's unscoped search -- kind is DERIVED per result, not locked
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {"items": [{
                "id": 1, "name": "Ambiguous Checkpoint", "type": "Checkpoint",
                "modelVersions": [{"id": 10, "baseModel": "SDXL",
                                   "files": [{"name": filename, "downloadUrl": "https://civitai.com/x", "primary": True}]}],
            }]},
        }
    return fake_search_models


def test_search_impl_checkpoint_typed_result_installed_when_file_exists_only_in_diffusion_models():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    mb_api.civitai_search.search_models = _fake_search_models_one_checkpoint_typed_item("actually_unet.safetensors")
    with tempfile.TemporaryDirectory() as tmp:
        checkpoints_root = os.path.join(tmp, "checkpoints")
        diffusion_root = os.path.join(tmp, "diffusion_models")
        os.makedirs(checkpoints_root)
        os.makedirs(diffusion_root)
        # The file is ONLY under diffusion_models (our own unet loader's real
        # folder, `kinds.KIND_TO_FOLDER["unet"]`) -- never under checkpoints.
        open(os.path.join(diffusion_root, "actually_unet.safetensors"), "wb").close()
        restore_fp = _install_fake_folder_paths(
            roots_by_folder={"checkpoints": [checkpoints_root], "diffusion_models": [diffusion_root]},
            names_by_folder={"checkpoints": [], "diffusion_models": []},
        )
        try:
            result = mb_api.search_impl({"query": "x"})  # no "kind" -- unscoped, kind derived from the result's own type
            card = result["results"][0]
            assert card["kind"] == "checkpoints"  # the DERIVED kind is still "checkpoints" -- Checkpoint -> checkpoints, unchanged default
            assert card["installed"] is True  # but it must read as installed anyway -- the file IS on disk, just under the other folder
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_search_impl_checkpoint_typed_result_installed_when_file_exists_only_in_checkpoints():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    mb_api.civitai_search.search_models = _fake_search_models_one_checkpoint_typed_item("real_checkpoint.safetensors")
    with tempfile.TemporaryDirectory() as tmp:
        checkpoints_root = os.path.join(tmp, "checkpoints")
        diffusion_root = os.path.join(tmp, "diffusion_models")
        os.makedirs(checkpoints_root)
        os.makedirs(diffusion_root)
        open(os.path.join(checkpoints_root, "real_checkpoint.safetensors"), "wb").close()
        restore_fp = _install_fake_folder_paths(
            roots_by_folder={"checkpoints": [checkpoints_root], "diffusion_models": [diffusion_root]},
            names_by_folder={"checkpoints": [], "diffusion_models": []},
        )
        try:
            result = mb_api.search_impl({"query": "x"})
            card = result["results"][0]
            assert card["kind"] == "checkpoints"
            assert card["installed"] is True
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_search_impl_checkpoint_typed_result_not_installed_when_file_exists_in_neither_folder():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    mb_api.civitai_search.search_models = _fake_search_models_one_checkpoint_typed_item("nowhere.safetensors")
    with tempfile.TemporaryDirectory() as tmp:
        checkpoints_root = os.path.join(tmp, "checkpoints")
        diffusion_root = os.path.join(tmp, "diffusion_models")
        os.makedirs(checkpoints_root)
        os.makedirs(diffusion_root)
        restore_fp = _install_fake_folder_paths(
            roots_by_folder={"checkpoints": [checkpoints_root], "diffusion_models": [diffusion_root]},
            names_by_folder={"checkpoints": [], "diffusion_models": []},
        )
        try:
            result = mb_api.search_impl({"query": "x"})
            card = result["results"][0]
            assert card["kind"] == "checkpoints"
            assert card["installed"] is False
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_search_impl_lora_typed_result_installed_check_is_still_a_single_folder():
    # The SAME file present under `checkpoints` (never `loras`) must NOT make
    # a LORA-typed result read as installed -- proves the dual-folder check
    # added for checkpoints/unet did not widen to every kind.
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {"items": [{
                "id": 1, "name": "A LoRA", "type": "LORA",
                "modelVersions": [{"id": 10, "baseModel": "SDXL",
                                   "files": [{"name": "shared_name.safetensors", "downloadUrl": "https://civitai.com/x", "primary": True}]}],
            }]},
        }

    mb_api.civitai_search.search_models = fake_search_models
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        checkpoints_root = os.path.join(tmp, "checkpoints")
        os.makedirs(loras_root)
        os.makedirs(checkpoints_root)
        open(os.path.join(checkpoints_root, "shared_name.safetensors"), "wb").close()  # only under checkpoints
        restore_fp = _install_fake_folder_paths(
            roots_by_folder={"loras": [loras_root], "checkpoints": [checkpoints_root]},
            names_by_folder={"loras": [], "checkpoints": []},
        )
        try:
            result = mb_api.search_impl({"kind": "loras", "query": "x"})
            card = result["results"][0]
            assert card["kind"] == "loras"
            assert card["installed"] is False  # the checkpoints-folder file must never count for a LoRA
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_search_impl_marks_a_gated_result_before_any_download_attempt():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models

    def fake_search_models(kind, query, **kwargs):
        return {
            "reason": "found", "offline_reason": None, "message": "",
            "data": {"items": [{
                "id": 1, "name": "Gated",
                "modelVersions": [{"id": 10, "baseModel": "SDXL", "earlyAccessEndsAt": "2099-01-01",
                                   "files": [{"name": "gated.safetensors", "downloadUrl": "https://civitai.com/x", "primary": True}]}],
            }]},
        }

    mb_api.civitai_search.search_models = fake_search_models
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.search_impl({"kind": "loras", "query": "x"})
            assert result["results"][0]["gated"] is True
        finally:
            restore_fp()
            mb_api.civitai_search.search_models = previous_search_models
            restore_limiter()


def test_search_impl_passes_through_offline_reason_and_still_reports_public_only():
    restore_limiter = _install_permissive_search_limiter()
    previous_search_models = civitai_search.search_models
    mb_api.civitai_search.search_models = lambda kind, query, **kwargs: {
        "reason": "offline", "offline_reason": "timeout", "message": "Civitai timed out.", "data": None,
    }
    try:
        result = mb_api.search_impl({"kind": "loras", "query": "x"})
        assert result["reason"] == "offline"
        assert result["offline_reason"] == "timeout"
        assert result["results"] == []
        assert "public_only" in result
    finally:
        mb_api.civitai_search.search_models = previous_search_models
        restore_limiter()


def test_search_impl_rate_limited_never_reaches_the_network():
    previous_limiter = mb_api._SEARCH_LIMITER
    denying_limiter = rate_limit.MinIntervalLimiter(1000.0)
    denying_limiter.allow()  # consume the one free call so the NEXT is refused
    mb_api._SEARCH_LIMITER = denying_limiter

    previous_search_models = civitai_search.search_models

    def _must_not_be_called(*args, **kwargs):
        raise AssertionError("a rate-limited search must never reach civitai_search.search_models")

    mb_api.civitai_search.search_models = _must_not_be_called
    try:
        result = mb_api.search_impl({"kind": "loras", "query": "x"})
        assert result["reason"] == "rate_limited"
        assert result["results"] == []
    finally:
        mb_api.civitai_search.search_models = previous_search_models
        mb_api._SEARCH_LIMITER = previous_limiter


# ---------------------------------------------------------------------------
# model_detail.fetch_model_detail -- the detail view's own backend (docs/
# lora-loader-design.md, "The detail view" / §7c-ii / §7d-i). One component,
# mounted twice; this is where both mounts get what a search result doesn't
# already carry -- the SELECTED version's own description + author gallery,
# and the model's own write-up.
# ---------------------------------------------------------------------------


def _swap_civitai_client_fns(**fns):
    """Swaps `civitai_client.lookup_model_version_by_id`/`lookup_model_by_id`
    for fakes, both on the real module AND on `model_detail`'s own imported
    reference to it (mirrors this file's existing `lookup.civitai_client....`
    swap convention for `lookup.py`'s tests) -- returns a restore callback."""
    previous = {name: getattr(civitai_client, name) for name in fns}
    for name, fn in fns.items():
        setattr(civitai_client, name, fn)
        setattr(model_detail.civitai_client, name, fn)

    def _restore():
        for name, fn in previous.items():
            setattr(civitai_client, name, fn)
            setattr(model_detail.civitai_client, name, fn)

    return _restore


def test_fetch_model_detail_happy_path_both_descriptions_and_gallery():
    def fake_version_by_id(version_id, **kw):
        assert version_id == 5
        return {"reason": "found", "offline_reason": None, "message": "", "data": {
            "id": 5, "modelId": 2, "description": "Trained on preview3.",
            "images": [{"url": "https://image.civitai.com/a/b/original=true/1.jpeg", "nsfwLevel": 1,
                        "meta": {"prompt": "1girl", "sampler": "Euler a", "steps": 20, "cfgScale": 7, "Size": "832x1216"}}],
        }}

    def fake_model_by_id(model_id, **kw):
        assert model_id == 2
        return {"reason": "found", "offline_reason": None, "message": "",
                "data": {"id": 2, "description": "<p>The author's write-up.</p>"}}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=fake_model_by_id)
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert result["reason"] == "found"
        assert result["version_description"] == "Trained on preview3."
        assert result["model_description"] == "The author's write-up."
        assert result["model_description_checked"] is True
        assert len(result["gallery"]) == 1
        assert result["gallery"][0]["prompt"] == "1girl"
    finally:
        restore()


def test_fetch_model_detail_no_version_description_only_model_description():
    def fake_version_by_id(version_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 5, "modelId": 2}}

    def fake_model_by_id(model_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 2, "description": "Write-up."}}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=fake_model_by_id)
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert result["version_description"] is None
        assert result["model_description"] == "Write-up."
    finally:
        restore()


def test_fetch_model_detail_neither_description_present_never_invents_one():
    def fake_version_by_id(version_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 5, "modelId": 2}}

    def fake_model_by_id(model_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 2}}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=fake_model_by_id)
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert result["version_description"] is None
        assert result["model_description"] is None
        assert result["model_description_checked"] is True  # a DEFINITIVE "no description" answer
    finally:
        restore()


def test_fetch_model_detail_version_offline_never_calls_model_by_id():
    def fake_version_by_id(version_id, **kw):
        return {"reason": "offline", "offline_reason": "timeout", "message": "Civitai timed out.", "data": None}

    def _must_not_run(*a, **kw):
        raise AssertionError("model_by_id must never run when the version fetch itself failed")

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=_must_not_run)
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert result["reason"] == "offline"
        assert result["offline_reason"] == "timeout"
        assert result["gallery"] == []
        assert result["model_description_checked"] is False
    finally:
        restore()


def test_fetch_model_detail_version_notfound():
    def fake_version_by_id(version_id, **kw):
        return {"reason": "notfound", "offline_reason": None, "message": "Gone.", "data": None}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=lambda *a, **kw: {"reason": "offline"})
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert result["reason"] == "notfound"
    finally:
        restore()


def test_fetch_model_detail_garbage_version_id_is_notfound_with_no_network_call():
    def _must_not_run(*a, **kw):
        raise AssertionError("no network call should happen for an unusable version_id")

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=_must_not_run, lookup_model_by_id=_must_not_run)
    try:
        for bad in (None, "not-a-number", -1, 0, [], {}):
            result = model_detail.fetch_model_detail(2, bad)
            assert result["reason"] == "notfound", bad
            assert result["gallery"] == []
    finally:
        restore()


def test_fetch_model_detail_model_description_fetch_offline_degrades_but_still_found():
    def fake_version_by_id(version_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 5, "modelId": 2}}

    def fake_model_by_id(model_id, **kw):
        return {"reason": "offline", "offline_reason": "timeout", "message": "", "data": None}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=fake_model_by_id)
    try:
        result = model_detail.fetch_model_detail(2, 5)
        # The VERSION data is independently useful -- a transient failure on
        # the MODEL description fallback must not fail the whole call.
        assert result["reason"] == "found"
        assert result["model_description"] is None
        assert result["model_description_checked"] is False  # retryable, not "no description"
    finally:
        restore()


def test_fetch_model_detail_no_model_id_at_all_skips_the_fallback_and_is_checked():
    def fake_version_by_id(version_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 5}}  # no modelId anywhere

    def _must_not_run(*a, **kw):
        raise AssertionError("nothing to fetch a model description BY")

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=_must_not_run)
    try:
        result = model_detail.fetch_model_detail(None, 5)
        assert result["model_description"] is None
        assert result["model_description_checked"] is True
    finally:
        restore()


# ---------------------------------------------------------------------------
# fetch_model_detail's own `files` key (2026-08-01) -- the ⓘ panel's
# deleted-model Download button needs a real file list, not a bare Civitai
# link; this is the one field that unblocks it. See `civitai_parse.
# parse_files`/`is_version_gated`, reused verbatim from `civitai_search.py`'s
# own search path so the two never drift.
# ---------------------------------------------------------------------------


def test_fetch_model_detail_returns_files_in_the_documented_shape():
    def fake_version_by_id(version_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {
            "id": 5, "modelId": 2,
            "files": [
                {"name": "model.safetensors", "downloadUrl": "https://civitai.com/api/download/models/5",
                 "sizeKB": 144000.0, "primary": True, "hashes": {"SHA256": "deadbeef"}},
            ],
        }}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=lambda *a, **kw: {"reason": "offline"})
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert result["reason"] == "found"
        assert len(result["files"]) == 1
        f = result["files"][0]
        assert f["name"] == "model.safetensors"
        assert f["download_url"] == "https://civitai.com/api/download/models/5"
        assert f["size_kb"] == 144000.0
        assert f["primary"] is True
        assert f["sha256"] == "deadbeef"
        assert f["gated"] is False
    finally:
        restore()


def test_fetch_model_detail_empty_or_absent_files_never_fabricates_an_entry():
    def fake_version_by_id_no_key(version_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 5, "modelId": 2}}

    def fake_version_by_id_empty_list(version_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {"id": 5, "modelId": 2, "files": []}}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id_no_key, lookup_model_by_id=lambda *a, **kw: {"reason": "offline"})
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert result["files"] == []
    finally:
        restore()

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id_empty_list, lookup_model_by_id=lambda *a, **kw: {"reason": "offline"})
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert result["files"] == []
    finally:
        restore()


def test_fetch_model_detail_offline_and_notfound_also_carry_an_empty_files_list():
    def fake_offline(version_id, **kw):
        return {"reason": "offline", "offline_reason": "timeout", "message": "Civitai timed out.", "data": None}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_offline, lookup_model_by_id=lambda *a, **kw: {"reason": "offline"})
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert result["files"] == []
    finally:
        restore()

    for bad in (None, "not-a-number", -1):
        result = model_detail.fetch_model_detail(2, bad)
        assert result["files"] == []


def test_fetch_model_detail_gated_version_carries_the_flag_through_every_file():
    def fake_version_by_id(version_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": {
            "id": 5, "modelId": 2, "earlyAccessEndsAt": "2099-01-01T00:00:00Z",
            "files": [
                {"name": "a.safetensors", "downloadUrl": "https://civitai.com/a"},
                {"name": "b.safetensors", "downloadUrl": "https://civitai.com/b", "primary": True},
            ],
        }}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=lambda *a, **kw: {"reason": "offline"})
    try:
        result = model_detail.fetch_model_detail(2, 5)
        assert len(result["files"]) == 2
        assert all(f["gated"] is True for f in result["files"])
    finally:
        restore()


def test_fetch_model_detail_files_shape_matches_civitai_search_for_the_same_raw_input():
    # The guard against the two paths drifting: feed the SAME raw version
    # dict through both `model_detail.fetch_model_detail` (via a faked
    # `lookup_model_version_by_id`) and `civitai_search.parse_search_response`
    # (as one item's embedded `modelVersions[0]`), and assert the resulting
    # `files` lists are identical.
    raw_version = {
        "id": 5, "modelId": 2, "baseModel": "SDXL", "earlyAccessEndsAt": "2099-01-01T00:00:00Z",
        "files": [
            {"name": "model.safetensors", "downloadUrl": "https://civitai.com/api/download/models/5",
             "sizeKB": 144000.0, "primary": True, "hashes": {"SHA256": "deadbeef"}},
            {"name": "extra.bin", "downloadUrl": "https://civitai.com/api/download/models/5?type=extra",
             "sizeKB": 512.0, "primary": False},
        ],
    }

    def fake_version_by_id(version_id, **kw):
        return {"reason": "found", "offline_reason": None, "message": "", "data": raw_version}

    restore = _swap_civitai_client_fns(lookup_model_version_by_id=fake_version_by_id, lookup_model_by_id=lambda *a, **kw: {"reason": "offline"})
    try:
        detail_files = model_detail.fetch_model_detail(2, 5)["files"]
    finally:
        restore()

    search_raw = {"items": [{"id": 2, "modelVersions": [raw_version]}]}
    search_files = civitai_search.parse_search_response(search_raw)["results"][0]["versions"][0]["files"]

    assert detail_files == search_files


# ---------------------------------------------------------------------------
# api.model_detail_impl -- the aiohttp-facing wrapper (rate limiting only;
# the actual fetch is `model_detail.fetch_model_detail`, tested above).
# ---------------------------------------------------------------------------


def _install_permissive_model_detail_limiter():
    previous = mb_api._MODEL_DETAIL_LIMITER
    mb_api._MODEL_DETAIL_LIMITER = rate_limit.MinIntervalLimiter(0.0)
    return lambda: setattr(mb_api, "_MODEL_DETAIL_LIMITER", previous)


def test_model_detail_impl_happy_path_delegates_to_fetch_model_detail():
    restore_limiter = _install_permissive_model_detail_limiter()
    previous = mb_api.model_detail_mod.fetch_model_detail

    def fake_fetch(model_id, version_id):
        assert model_id == 2 and version_id == "5"  # raw query-string values, untouched by this wrapper
        return {"reason": "found", "message": "", "offline_reason": None, "model_description": "x",
                "model_description_checked": True, "version_description": "y", "gallery": []}

    mb_api.model_detail_mod.fetch_model_detail = fake_fetch
    try:
        result = mb_api.model_detail_impl({"model_id": 2, "version_id": "5"})
        assert result["reason"] == "found"
        assert result["model_description"] == "x"
    finally:
        mb_api.model_detail_mod.fetch_model_detail = previous
        restore_limiter()


def test_model_detail_impl_rate_limited_never_reaches_fetch_model_detail():
    previous_limiter = mb_api._MODEL_DETAIL_LIMITER
    denying_limiter = rate_limit.MinIntervalLimiter(1000.0)
    denying_limiter.allow()  # consume the one free call so the NEXT is refused
    mb_api._MODEL_DETAIL_LIMITER = denying_limiter

    previous = mb_api.model_detail_mod.fetch_model_detail

    def _must_not_run(*a, **kw):
        raise AssertionError("a rate-limited detail lookup must never reach fetch_model_detail")

    mb_api.model_detail_mod.fetch_model_detail = _must_not_run
    try:
        result = mb_api.model_detail_impl({"model_id": 2, "version_id": 5})
        assert result["reason"] == "rate_limited"
        assert result["gallery"] == []
    finally:
        mb_api.model_detail_mod.fetch_model_detail = previous
        mb_api._MODEL_DETAIL_LIMITER = previous_limiter


# --- download_start_impl / download_progress_impl / download_cancel_impl ---


class _FakeDownloadManager:
    """Swapped in for `mb_api._DOWNLOAD_MANAGER` -- records every call so a
    test can assert `download_start_impl` never reaches the manager on a
    rejected request (invalid destination/already-installed/invalid url/
    too-large), and controls exactly what `start`/`progress`/`cancel`
    return on the happy path."""

    def __init__(self, start_result=None, progress_result=None, cancel_result=None):
        self.start_calls = []
        # Recorded SEPARATELY from `start_calls` (kept a plain 4-tuple, same
        # as before this fix, so the one existing test that unpacks it
        # positionally never needed to change) -- the three new 2026-07-30
        # "no info sidecar, no preview image" kwargs, one dict per call.
        self.start_kwargs = []
        self.progress_calls = []
        self.cancel_calls = []
        self._start_result = start_result or {"reason": "started", "job_id": "job-x"}
        self._progress_result = progress_result or {"reason": "ok", "status": "downloading", "bytes": 0, "total": None, "message": ""}
        self._cancel_result = cancel_result or {"reason": "cancelling", "message": "Cancelling…"}

    def start(self, job_id, url, dest_path, *, max_size_bytes, civitai_meta=None, preview_url=None, civitai_enabled=True, meta=None, **extra):
        self.start_extra = getattr(self, "start_extra", []) + [extra]
        self.start_metas = getattr(self, "start_metas", []) + [meta]
        self.start_calls.append((job_id, url, dest_path, max_size_bytes))
        self.start_kwargs.append({"civitai_meta": civitai_meta, "preview_url": preview_url, "civitai_enabled": civitai_enabled})
        return dict(self._start_result)

    def progress(self, job_id):
        self.progress_calls.append(job_id)
        return dict(self._progress_result)

    def jobs(self):
        return {"jobs": []}

    def clear_finished(self):
        return {"cleared": 0}

    def set_max_concurrent(self, n):
        self.concurrency_calls = getattr(self, "concurrency_calls", []) + [n]
        return 2

    def cancel(self, job_id):
        self.cancel_calls.append(job_id)
        return dict(self._cancel_result)


def _install_fake_download_manager(**kwargs):
    previous = mb_api._DOWNLOAD_MANAGER
    fake = _FakeDownloadManager(**kwargs)
    mb_api._DOWNLOAD_MANAGER = fake
    return fake, lambda: setattr(mb_api, "_DOWNLOAD_MANAGER", previous)


def test_download_start_impl_rejects_unwhitelisted_kind_without_touching_the_manager():
    fake, restore = _install_fake_download_manager()
    try:
        result = mb_api.download_start_impl({"kind": "../../etc", "filename": "a.safetensors", "download_url": "https://civitai.com/x"})
        assert result["reason"] == "invalid_kind"
        assert fake.start_calls == []
    finally:
        restore()


def test_download_start_impl_rejects_hostile_destination_without_touching_the_manager():
    fake, restore = _install_fake_download_manager()
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "../escape.safetensors", "subfolder": "",
                "download_url": "https://civitai.com/x",
            })
            assert result["reason"] == "invalid_destination"
            assert fake.start_calls == []
        finally:
            restore_fp()
            restore()


def test_download_start_impl_rejects_a_nul_byte_filename_with_a_reason_instead_of_raising():
    # 🔒 2026-07-30 fix, end-to-end at the ROUTE layer (`api.py`'s own
    # contract: "every route answers 200 with a reason"): before the fix,
    # this raised `ValueError: embedded null character` straight out of
    # `download_start_impl` -- which runs inside `loop.run_in_executor` in
    # the real aiohttp route, so it would have surfaced as an unhandled
    # exception rather than a JSON `{reason: ...}` response.
    fake, restore = _install_fake_download_manager()
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "mo\x00del.safetensors", "subfolder": "",
                "download_url": "https://civitai.com/x",
            })
            assert result["reason"] == "invalid_destination"
            assert fake.start_calls == []
        finally:
            restore_fp()
            restore()


def test_download_start_impl_already_installed_short_circuits_before_the_manager():
    fake, restore = _install_fake_download_manager()
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        open(os.path.join(loras_root, "have.safetensors"), "wb").close()
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "have.safetensors", "subfolder": "",
                "download_url": "https://civitai.com/x",
            })
            assert result["reason"] == "already_installed"
            assert fake.start_calls == []
        finally:
            restore_fp()
            restore()


def test_download_start_impl_rejects_an_untrusted_download_url():
    fake, restore = _install_fake_download_manager()
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "new.safetensors", "subfolder": "",
                "download_url": "https://evil.example.com/x",
            })
            assert result["reason"] == "invalid_url"
            assert fake.start_calls == []
        finally:
            restore_fp()
            restore()


def test_download_start_impl_rejects_an_advisory_size_over_the_cap():
    fake, restore = _install_fake_download_manager()
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            huge_kb = (download.DEFAULT_MAX_DOWNLOAD_BYTES / 1024) + 1
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "new.safetensors", "subfolder": "",
                "download_url": "https://civitai.com/x", "size_kb": huge_kb,
            })
            assert result["reason"] == "too_large"
            assert fake.start_calls == []
        finally:
            restore_fp()
            restore()


def test_download_start_impl_happy_path_starts_a_job_and_never_returns_the_api_key():
    fake, restore = _install_fake_download_manager(start_result={"reason": "started", "job_id": "job-real"})
    previous_resolve = keys.resolve_api_key
    keys.resolve_api_key = lambda **kwargs: keys.ResolvedKey("super-secret", "setting")
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "new.safetensors", "subfolder": "",
                "download_url": "https://civitai.com/x", "size_kb": 100,
            })
            assert result["reason"] == "started"
            assert len(fake.start_calls) == 1
            job_id, url, dest_path, max_size_bytes = fake.start_calls[0]
            # `download_start_impl` generates its OWN job id (uuid4) and uses
            # it consistently for both the manager call and its own return
            # value -- the fake manager's own `start_result["job_id"]` is
            # deliberately NOT what's returned (that would be the real
            # manager's job to decide, and it never disagrees in practice).
            assert result["job_id"] == job_id
            assert "token=super-secret" in url
            assert dest_path == os.path.join(loras_root, "new.safetensors")
            # The key must never appear in the RETURNED result, only in the
            # URL handed to the (fake, in-test) manager.
            assert "super-secret" not in json.dumps(result)
        finally:
            restore_fp()
            keys.resolve_api_key = previous_resolve
            restore()


def test_download_start_impl_threads_civitai_meta_and_preview_url_through_to_the_manager():
    # 2026-07-30 "no info sidecar, no preview image" fix: the payload-level
    # contract `download_start_impl`'s own docstring describes.
    fake, restore = _install_fake_download_manager()
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "new.safetensors", "subfolder": "",
                "download_url": "https://civitai.com/x",
                "civitai_meta": {"model_id": 1, "name": "X"},
                "preview_url": "https://image.civitai.com/x.jpg",
                "civitai_enabled": False,
            })
            assert result["reason"] == "started"
            assert fake.start_kwargs[-1] == {
                "civitai_meta": {"model_id": 1, "name": "X"},
                "preview_url": "https://image.civitai.com/x.jpg",
                "civitai_enabled": False,
            }
        finally:
            restore_fp()
            restore()


def test_download_start_impl_defaults_civitai_enabled_true_and_tolerates_a_non_dict_meta():
    # No `civitai_meta`/`preview_url`/`civitai_enabled` at all in the
    # payload -- matches the behaviour before this fix existed, and a
    # hostile/malformed `civitai_meta` degrades to `None` rather than being
    # passed through raw.
    fake, restore = _install_fake_download_manager()
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "new.safetensors", "subfolder": "",
                "download_url": "https://civitai.com/x", "civitai_meta": "not-a-dict", "preview_url": 12345,
            })
            assert result["reason"] == "started"
            assert fake.start_kwargs[-1] == {"civitai_meta": None, "preview_url": None, "civitai_enabled": True}
        finally:
            restore_fp()
            restore()


def test_download_start_impl_propagates_queue_full_from_the_manager():
    fake, restore = _install_fake_download_manager(start_result={"reason": "queue_full", "message": "full", "job_id": None})
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "new.safetensors", "subfolder": "",
                "download_url": "https://civitai.com/x",
            })
            assert result["reason"] == "queue_full"
            assert result["job_id"] is None
        finally:
            restore_fp()
            restore()


def test_download_progress_impl_and_cancel_impl_delegate_to_the_manager():
    fake, restore = _install_fake_download_manager(
        progress_result={"reason": "ok", "status": "downloading", "bytes": 42, "total": 100, "message": ""},
        cancel_result={"reason": "cancelling", "message": "Cancelling…"},
    )
    try:
        progress = mb_api.download_progress_impl({"job_id": "job-1"})
        assert progress["bytes"] == 42
        assert fake.progress_calls == ["job-1"]

        cancel = mb_api.download_cancel_impl({"job_id": "job-1"})
        assert cancel["reason"] == "cancelling"
        assert fake.cancel_calls == ["job-1"]
    finally:
        restore()


# --- queue + bounded concurrency (2026-08 rework) --------------------------


class _Gate:
    """A controllable fake `stream_fn`: records start order/concurrency and
    blocks each job on its own event so tests are deterministic."""

    def __init__(self, raise_for=()):
        self.lock = threading.Lock()
        self.started = []
        self.active = 0
        self.peak = 0
        self.events = {}
        self.start_events = {}
        self.raise_for = set(raise_for)

    def _ev(self, d, key):
        with self.lock:
            return d.setdefault(key, threading.Event())

    def stream(self, url, dest_path, *, max_size_bytes, timeout, progress_cb, should_cancel):
        key = url.rsplit("/", 1)[-1]
        with self.lock:
            self.started.append(key)
            self.active += 1
            self.peak = max(self.peak, self.active)
        self._ev(self.start_events, key).set()
        try:
            gate = self._ev(self.events, key)
            while not gate.wait(0.005):
                if should_cancel():
                    return {"reason": "cancelled", "message": "Download cancelled.", "bytes_written": 0}
            if key in self.raise_for:
                raise RuntimeError("boom")
            return {"reason": "ok", "message": "", "bytes_written": 1}
        finally:
            with self.lock:
                self.active -= 1

    def wait_started(self, key):
        assert self._ev(self.start_events, key).wait(5), f"{key} never started"

    def release(self, key):
        self._ev(self.events, key).set()


def _wait_status(manager, job_id, want, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        status = manager.progress(job_id).get("status")
        if status == want:
            return
        time.sleep(0.002)
    raise AssertionError(f"{job_id} never reached {want!r} (now {manager.progress(job_id)})")


def _u(key):
    return f"https://civitai.com/{key}"


def test_download_manager_second_start_queues_fifo_with_default_concurrency():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    assert manager.start("a", _u("a"), "/tmp/a.safetensors")["reason"] == "started"
    gate.wait_started("a")
    second = manager.start("b", _u("b"), "/tmp/b.safetensors")
    third = manager.start("c", _u("c"), "/tmp/c.safetensors")
    assert second == {"reason": "queued", "message": "", "job_id": "b"}
    assert third["reason"] == "queued"
    assert manager.progress("b")["status"] == "queued"
    assert gate.started == ["a"]
    gate.release("a")
    gate.wait_started("b")
    _wait_status(manager, "a", "ok")
    assert gate.started == ["a", "b"]  # c still waits behind b
    gate.release("b")
    gate.wait_started("c")
    gate.release("c")
    _wait_status(manager, "c", "ok")
    assert gate.started == ["a", "b", "c"] and gate.peak == 1


def test_download_manager_runs_three_at_once_and_never_more():
    gate = _Gate()
    manager = download.DownloadManager(3, stream_fn=gate.stream)
    results = [manager.start(k, _u(k), f"/tmp/{k}.safetensors")["reason"] for k in "abcd"]
    assert results == ["started", "started", "started", "queued"]
    for k in "abc":
        gate.wait_started(k)
    assert manager.progress("d")["status"] == "queued" and "d" not in gate.started
    gate.release("a")
    gate.wait_started("d")
    for k in "bcd":
        gate.release(k)
    for k in "abcd":
        _wait_status(manager, k, "ok")
    assert gate.peak == 3


def test_download_manager_set_max_concurrent_clamps_and_promotes():
    manager = download.DownloadManager(stream_fn=lambda *a, **k: {"reason": "ok", "bytes_written": 0})
    assert manager.set_max_concurrent(0) == 1
    assert manager.set_max_concurrent(-1) == 1
    assert manager.set_max_concurrent(99) == 4
    assert manager.set_max_concurrent(2) == 2
    assert manager.set_max_concurrent("x") == 2  # not a number -> unchanged
    assert manager.set_max_concurrent(None) == 2
    assert manager.set_max_concurrent(True) == 2
    assert download.DownloadManager(99, stream_fn=lambda *a, **k: {}).set_max_concurrent("x") == 4

    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    for k in "abc":
        manager.start(k, _u(k), f"/tmp/{k}.safetensors")
    gate.wait_started("a")
    assert gate.started == ["a"]
    assert manager.set_max_concurrent(3) == 3
    gate.wait_started("b")
    gate.wait_started("c")  # raising the limit promoted both immediately
    for k in "abc":
        gate.release(k)
        _wait_status(manager, k, "ok")


def test_download_manager_cancel_queued_job_never_starts():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    manager.start("a", _u("a"), "/tmp/a.safetensors")
    gate.wait_started("a")
    manager.start("b", _u("b"), "/tmp/b.safetensors")
    manager.start("c", _u("c"), "/tmp/c.safetensors")
    assert manager.cancel("b")["reason"] == "cancelling"
    assert manager.progress("b")["status"] == "cancelled"
    gate.release("a")
    gate.wait_started("c")  # b was skipped
    gate.release("c")
    _wait_status(manager, "c", "ok")
    assert gate.started == ["a", "c"]
    assert manager.progress("b")["status"] == "cancelled"
    statuses = {j["job_id"]: j["status"] for j in manager.jobs()["jobs"]}
    assert statuses["b"] == "cancelled"


def test_download_manager_cancel_running_job_still_signals():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    manager.start("a", _u("a"), "/tmp/a.safetensors")
    manager.start("b", _u("b"), "/tmp/b.safetensors")
    gate.wait_started("a")
    assert manager.cancel("a") == {"reason": "cancelling", "message": "Cancelling…"}
    _wait_status(manager, "a", "cancelled")
    gate.wait_started("b")  # the freed slot is handed on
    gate.release("b")
    _wait_status(manager, "b", "ok")


def test_download_manager_jobs_order_meta_and_finished_cap():
    manager = download.DownloadManager(stream_fn=lambda *a, **k: {"reason": "ok", "message": "", "bytes_written": 7})
    meta = {"filename": "x.safetensors", "kind": "loras", "name": "X"}
    manager.start("first", _u("first"), "/tmp/f.safetensors", meta=meta)
    _wait_status(manager, "first", "ok")
    for i in range(60):
        manager.start(f"j{i}", _u(f"j{i}"), "/tmp/f.safetensors")
        _wait_status(manager, f"j{i}", "ok")
    jobs = manager.jobs()["jobs"]
    assert len(jobs) == 50  # finished cap
    assert [j["job_id"] for j in jobs][:3] == ["j59", "j58", "j57"]  # newest first
    assert "first" not in [j["job_id"] for j in jobs]  # oldest evicted
    assert set(jobs[0]) == {
        "job_id", "status", "bytes", "total", "message", "meta", "created_at", "started_at", "finished_at",
        "speed_bps", "eta_s", "avg_bps", "read_s", "write_s", "finalize_s",
        "download_s", "verify_s", "save_s", "connections", "phase", "saved_bytes", "save_total",
    }
    assert jobs[0]["status"] == "ok" and jobs[0]["bytes"] == 7 and jobs[0]["finished_at"] is not None

    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    manager.start("m", _u("m"), "/tmp/m.safetensors", meta=meta)
    gate.wait_started("m")
    entry = manager.jobs()["jobs"][0]
    assert entry["meta"] == meta and entry["status"] == "downloading" and entry["started_at"] is not None
    manager.start("n", _u("n"), "/tmp/n.safetensors")
    entries = manager.jobs()["jobs"]
    assert [j["status"] for j in entries] == ["queued", "downloading"]
    assert entries[0]["started_at"] is None and entries[0]["meta"] is None
    gate.release("m")
    gate.wait_started("n")
    gate.release("n")
    _wait_status(manager, "n", "ok")


def test_download_manager_queue_cap():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    manager.start("run", _u("run"), "/tmp/r.safetensors")
    gate.wait_started("run")
    for i in range(100):
        assert manager.start(f"q{i}", _u(f"q{i}"), f"/tmp/q{i}.safetensors")["reason"] == "queued"
    over = manager.start("over", _u("over"), "/tmp/o.safetensors")
    assert over["reason"] == "queue_full" and over["job_id"] is None
    assert manager.progress("over")["reason"] == "unknown_job"
    # cancelling a pending job frees a slot in the queue
    manager.cancel("q0")
    assert manager.start("again", _u("again"), "/tmp/a.safetensors")["reason"] == "queued"
    for i in range(100):
        manager.cancel(f"q{i}")
    manager.cancel("again")
    gate.release("run")
    _wait_status(manager, "run", "ok")


def test_download_manager_raising_stream_fn_does_not_wedge_queue():
    gate = _Gate(raise_for=["bad"])
    manager = download.DownloadManager(stream_fn=gate.stream)
    manager.start("bad", _u("bad"), "/tmp/bad.safetensors")
    manager.start("good", _u("good"), "/tmp/good.safetensors")
    gate.wait_started("bad")
    gate.release("bad")
    gate.wait_started("good")  # the next job still runs
    assert manager.progress("bad")["status"] in ("offline", "error")
    assert {j["job_id"]: j["status"] for j in manager.jobs()["jobs"]}["bad"] == "error"
    gate.release("good")
    _wait_status(manager, "good", "ok")
    # and a failed result (non-raising) is also `error` publicly
    failing = download.DownloadManager(stream_fn=lambda *a, **k: {"reason": "too_large", "message": "big", "bytes_written": 3})
    failing.start("t", _u("t"), "/tmp/t.safetensors")
    _wait_status(failing, "t", "too_large")
    assert failing.progress("t")["message"] == "big"
    assert failing.jobs()["jobs"][0]["status"] == "error"


def test_download_manager_cancelled_id_restart_does_not_resurrect():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    manager.start("a", _u("a"), "/tmp/a.safetensors")
    gate.wait_started("a")
    manager.start("x", _u("x"), "/tmp/x.safetensors")
    manager.cancel("x")
    # restart the same id: a FRESH job, queued behind the running one
    assert manager.start("x", _u("x"), "/tmp/x.safetensors")["reason"] == "queued"
    assert manager.progress("x")["status"] == "queued"
    assert len(manager.jobs()["jobs"]) == 2
    # a still-active id is not duplicated
    assert manager.start("x", _u("x"), "/tmp/x.safetensors")["reason"] == "queued"
    assert len(manager.jobs()["jobs"]) == 2
    gate.release("a")
    gate.wait_started("x")
    assert gate.started == ["a", "x"]
    gate.release("x")
    _wait_status(manager, "x", "ok")


def test_download_manager_clear_finished():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    manager.start("a", _u("a"), "/tmp/a.safetensors")
    manager.start("b", _u("b"), "/tmp/b.safetensors")
    manager.start("c", _u("c"), "/tmp/c.safetensors")
    gate.wait_started("a")
    manager.cancel("c")
    gate.release("a")
    _wait_status(manager, "a", "ok")
    gate.wait_started("b")
    assert manager.clear_finished() == {"cleared": 2}  # a (ok) and c (cancelled)
    assert [j["job_id"] for j in manager.jobs()["jobs"]] == ["b"]
    assert manager.clear_finished() == {"cleared": 0}
    gate.release("b")
    _wait_status(manager, "b", "ok")


def test_download_start_impl_passes_meta_and_queued_through():
    fake, restore = _install_fake_download_manager(start_result={"reason": "queued", "message": "", "job_id": "ignored"})
    with tempfile.TemporaryDirectory() as tmp:
        loras_root = os.path.join(tmp, "loras")
        os.makedirs(loras_root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [loras_root]}, names_by_folder={"loras": []})
        try:
            result = mb_api.download_start_impl({
                "kind": "loras", "filename": "new.safetensors", "subfolder": "",
                "download_url": "https://civitai.com/x",
                "civitai_meta": {"name": "Pretty Name"},
            })
            assert result["reason"] == "queued" and result["job_id"]
            assert fake.start_metas[-1] == {"filename": "new.safetensors", "kind": "loras", "name": "Pretty Name"}
        finally:
            restore_fp()
            restore()


def test_download_queue_routes_impls_delegate():
    fake, restore = _install_fake_download_manager()
    try:
        assert mb_api.download_jobs_impl({}) == {"jobs": []}
        assert mb_api.download_clear_impl({}) == {"cleared": 0}
        assert mb_api.download_concurrency_impl({"n": 5}) == {"max_concurrent": 2}
        assert fake.concurrency_calls == [5]
    finally:
        restore()



# ---------------------------------------------------------------------------
# §9c -- resume + retry + "say why" messages.
# ---------------------------------------------------------------------------

_RESUME_URL = "https://civitai.com/api/download/models/42"
_RESUME_TOKEN_URL = _RESUME_URL + "?token=SECRETKEY123"


class _RangeResponse(_FakeDownloadResponse):
    def __init__(self, body, *, status=200, headers=None):
        super().__init__(body, headers=headers)
        self.status = status


class _Recorder:
    """A fake opener that records every request's headers and answers from a
    scripted list of responses (or raises a scripted exception)."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls = []

    def __call__(self, url, timeout, headers=None):
        self.calls.append({"url": url, "headers": dict(headers or {})})
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class _DropAfter:
    """A response that delivers `body` then raises `exc` on the next read."""

    def __init__(self, body, exc, headers=None, status=200):
        self._body = body
        self._exc = exc
        self.headers = headers or {}
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *e):
        return False

    def read(self, n=-1):
        if self._body:
            data, self._body = self._body[:n], self._body[n:]
            return data
        raise self._exc


def _seed_part(dest, data, *, source=_RESUME_URL, etag='"abc"', last_modified=None, total=None):
    part = dest + ".part"
    with open(part, "wb") as fh:
        fh.write(data)
    with open(part + ".json", "w") as fh:
        json.dump({"etag": etag, "last_modified": last_modified, "total": total, "source": source}, fh)


def _safetensors_blob(extra=b""):
    header_json = json.dumps({"__metadata__": {"format": "pt"}}).encode("utf-8")
    return struct.pack("<Q", len(header_json)) + header_json + extra


def test_resume_dropped_connection_keeps_part_and_sidecar_without_the_token():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        opener = _Recorder(_DropAfter(
            b"x" * 100, ConnectionResetError(104, "Connection reset by peer"),
            headers={"Content-Length": "1000", "ETag": '"abc"', "Last-Modified": "Wed, 01 Jan 2025 00:00:00 GMT"},
        ))
        result = download.stream_download(_RESUME_TOKEN_URL, dest, opener=opener, chunk_size=64)
        assert result["reason"] == "offline"
        assert os.path.getsize(dest + ".part") == 100
        assert not os.path.exists(dest)
        meta = json.load(open(dest + ".part.json"))
        assert meta == {
            "etag": '"abc"', "last_modified": "Wed, 01 Jan 2025 00:00:00 GMT",
            "total": 1000, "source": _RESUME_URL,
        }
        # SECURITY: the key is nowhere on disk or in the message.
        for name in os.listdir(tmp):
            assert "SECRETKEY123" not in open(os.path.join(tmp, name), "rb").read().decode("latin-1")
        assert "SECRETKEY123" not in result["message"] and "token=" not in result["message"]
        # the message names the cause, the progress and the kept bytes
        assert "ConnectionResetError" in result["message"] and "Connection reset by peer" in result["message"]
        assert "100 B of 1000 B" in result["message"] and "Retry continues" in result["message"]
        assert "try again" not in result["message"].lower()


def test_resume_timeout_keeps_part_and_says_how_long():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        opener = _Recorder(_DropAfter(b"y" * 10, socket.timeout("timed out"), headers={"Content-Length": "50"}))
        result = download.stream_download(_RESUME_URL, dest, opener=opener, chunk_size=8, timeout=30.0)
        assert result["reason"] == "offline" and result["offline_reason"] == "timeout"
        assert "Timed out after 30 s" in result["message"] and "Retry continues" in result["message"]
        assert os.path.isfile(dest + ".part") and os.path.isfile(dest + ".part.json")


def test_resume_non_resumable_reasons_delete_part_and_sidecar():
    def run(opener_factory, **kw):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "a.bin")
            result = download.stream_download(_RESUME_URL, dest, opener=opener_factory(), chunk_size=4, **kw)
            assert not os.path.exists(dest + ".part"), result
            assert not os.path.exists(dest + ".part.json"), result
            assert not os.path.exists(dest)
            return result

    # too_large
    r = run(lambda: _Recorder(_RangeResponse(b"z" * 64, headers={"Content-Length": "64"})), max_size_bytes=16)
    assert r["reason"] == "too_large"
    # cancelled
    r = run(lambda: _Recorder(_RangeResponse(b"z" * 64, headers={"Content-Length": "64"})), should_cancel=lambda: True)
    assert r["reason"] == "cancelled"
    # 404 / 403 (unconfirmed)
    for code, offline in ((404, "notfound"), (403, "forbidden")):
        r = run(lambda code=code: _Recorder(urllib.error.HTTPError(_RESUME_URL, code, "x", email.message.Message(), io.BytesIO(b""))))
        assert r["offline_reason"] == offline
    # html login page (key_required)
    r = run(lambda: _Recorder(_RangeResponse(b"<html>", headers={"Content-Type": "text/html"})))
    assert r["reason"] == "key_required"
    # corrupt (fresh, safetensors dest)
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "bad.safetensors")
        r = download.stream_download(_RESUME_URL, dest, opener=_Recorder(_RangeResponse(b"<html>nope</html>", headers={"Content-Length": "17"})))
        assert r["reason"] == "corrupt" and not os.path.exists(dest + ".part") and not os.path.exists(dest + ".part.json")
    # write_error
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")

        class _Boom(_RangeResponse):
            pass
        os.makedirs(dest + ".part")  # a DIRECTORY where the .part file should go -> open() fails
        r = download.stream_download(_RESUME_URL, dest, opener=_Recorder(_Boom(b"abc", headers={"Content-Length": "3"})))
        assert r["reason"] == "write_error"
    # invalid_url
    with tempfile.TemporaryDirectory() as tmp:
        r = download.stream_download("http://civitai.com/x", os.path.join(tmp, "a.bin"), opener=_Recorder())
        assert r["offline_reason"] == "invalid_url"


def test_resume_transient_http_error_on_a_resume_keeps_the_part_but_404_deletes_it():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        _seed_part(dest, b"a" * 40, total=100)
        err = urllib.error.HTTPError(_RESUME_URL, 503, "Service Unavailable", email.message.Message(), io.BytesIO(b""))
        r = download.stream_download(_RESUME_URL, dest, opener=_Recorder(err))
        assert "503 Service Unavailable" in r["message"] and "Retry continues" in r["message"]
        assert os.path.getsize(dest + ".part") == 40
        err = urllib.error.HTTPError(_RESUME_URL, 404, "Not Found", email.message.Message(), io.BytesIO(b""))
        r = download.stream_download(_RESUME_URL, dest, opener=_Recorder(err))
        assert "404 Not Found" in r["message"]
        assert not os.path.exists(dest + ".part") and not os.path.exists(dest + ".part.json")


def test_resume_sends_range_and_if_range_and_206_appends_with_absolute_progress():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        first = b"A" * 40
        rest = b"B" * 60
        _seed_part(dest, first, etag='"abc"', total=100)
        opener = _Recorder(_RangeResponse(rest, status=206, headers={"Content-Range": "bytes 40-99/100", "Content-Length": "60", "ETag": '"abc"'}))
        progress = []
        r = download.stream_download(
            _RESUME_TOKEN_URL, dest, opener=opener, chunk_size=25,
            progress_cb=lambda w, t: progress.append((w, t)),
        )
        assert r["reason"] == "ok" and r["bytes_written"] == 100
        assert opener.calls[0]["headers"] == {"Range": "bytes=40-", "If-Range": '"abc"'}
        assert open(dest, "rb").read() == first + rest
        assert not os.path.exists(dest + ".part") and not os.path.exists(dest + ".part.json")
        assert progress[0] == (40, 100)  # the bar continues from N, not 0
        assert progress[-1] == (100, 100) and all(w >= 40 for w, _ in progress)


def test_resume_uses_last_modified_when_there_is_no_strong_etag():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        _seed_part(dest, b"A" * 10, etag='W/"weak"', last_modified="Wed, 01 Jan 2025 00:00:00 GMT", total=20)
        opener = _Recorder(_RangeResponse(b"B" * 10, status=206, headers={"Content-Range": "bytes 10-19/20"}))
        r = download.stream_download(_RESUME_URL, dest, opener=opener)
        assert r["reason"] == "ok"
        assert opener.calls[0]["headers"]["If-Range"] == "Wed, 01 Jan 2025 00:00:00 GMT"


def test_resume_200_truncates_and_restarts_on_the_same_response():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        _seed_part(dest, b"OLD" * 10, total=100)
        fresh = b"N" * 50
        opener = _Recorder(_RangeResponse(fresh, status=200, headers={"Content-Length": "50"}))
        progress = []
        r = download.stream_download(_RESUME_URL, dest, opener=opener, progress_cb=lambda w, t: progress.append(w))
        assert r["reason"] == "ok" and len(opener.calls) == 1  # no extra request
        assert open(dest, "rb").read() == fresh
        assert progress[-1] == 50 and progress[0] <= 50


def test_resume_416_restarts_from_zero_with_one_new_request():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        _seed_part(dest, b"OLD" * 10)
        e416 = urllib.error.HTTPError(_RESUME_URL, 416, "Range Not Satisfiable", email.message.Message(), io.BytesIO(b""))
        opener = _Recorder(e416, _RangeResponse(b"N" * 7, headers={"Content-Length": "7"}))
        r = download.stream_download(_RESUME_URL, dest, opener=opener)
        assert r["reason"] == "ok" and r["restarted"] is True
        assert len(opener.calls) == 2 and "Range" in opener.calls[0]["headers"] and opener.calls[1]["headers"] == {}
        assert open(dest, "rb").read() == b"N" * 7


def test_resume_mismatched_or_unparseable_content_range_restarts():
    for content_range in ("bytes 10-99/100", "garbage"):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "a.bin")
            _seed_part(dest, b"A" * 40, total=100)
            opener = _Recorder(
                _RangeResponse(b"X" * 90, status=206, headers={"Content-Range": content_range}),
                _RangeResponse(b"N" * 100, headers={"Content-Length": "100"}),
            )
            r = download.stream_download(_RESUME_URL, dest, opener=opener)
            assert r["reason"] == "ok" and r["restarted"] is True and len(opener.calls) == 2
            assert open(dest, "rb").read() == b"N" * 100


def test_resume_missing_or_mismatched_sidecar_discards_the_stale_part():
    for setup in ("missing", "mismatch", "unreadable"):
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "a.bin")
            if setup == "missing":
                with open(dest + ".part", "wb") as fh:
                    fh.write(b"STALE" * 10)
            elif setup == "mismatch":
                _seed_part(dest, b"STALE" * 10, source="https://civitai.com/api/download/models/999")
            else:
                _seed_part(dest, b"STALE" * 10)
                with open(dest + ".part.json", "w") as fh:
                    fh.write("{not json")
            opener = _Recorder(_RangeResponse(b"N" * 9, headers={"Content-Length": "9"}))
            r = download.stream_download(_RESUME_URL, dest, opener=opener)
            assert r["reason"] == "ok", setup
            assert opener.calls[0]["headers"] == {}, setup  # no Range: nothing stitched
            assert open(dest, "rb").read() == b"N" * 9, setup


def test_resume_a_plain_new_download_also_resumes_from_a_matching_part():
    # Keyed on destination + sidecar, not on any job record.
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        _seed_part(dest, b"A" * 5, source=_RESUME_URL)
        opener = _Recorder(_RangeResponse(b"B" * 5, status=206, headers={"Content-Range": "bytes 5-9/10"}))
        # a DIFFERENT token (key rotated) still matches: source has no token
        r = download.stream_download(_RESUME_URL + "?token=OTHERKEY", dest, opener=opener)
        assert r["reason"] == "ok" and open(dest, "rb").read() == b"A" * 5 + b"B" * 5


def test_resume_incomplete_resumed_transfer_keeps_the_part_again():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        _seed_part(dest, b"A" * 40, total=100)
        opener = _Recorder(_RangeResponse(b"B" * 20, status=206, headers={"Content-Range": "bytes 40-99/100"}))
        r = download.stream_download(_RESUME_URL, dest, opener=opener)
        assert r["reason"] == "incomplete" and "Retry continues" in r["message"]
        assert os.path.getsize(dest + ".part") == 60


def test_resume_resumed_corrupt_file_restarts_once_and_only_once():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.safetensors")
        # a "resumed" file whose bytes are not a safetensors header
        _seed_part(dest, b"<html>", total=20)
        good = _safetensors_blob()
        opener = _Recorder(
            _RangeResponse(b"x" * 14, status=206, headers={"Content-Range": "bytes 6-19/20"}),
            _RangeResponse(good, headers={"Content-Length": str(len(good))}),
        )
        r = download.stream_download(_RESUME_URL, dest, opener=opener)
        assert r["reason"] == "ok" and r["restarted"] is True and len(opener.calls) == 2
        assert open(dest, "rb").read() == good

    # ...and if the fresh restart is ALSO bad, it reports (no third request).
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.safetensors")
        _seed_part(dest, b"<html>", total=20)
        opener = _Recorder(
            _RangeResponse(b"x" * 14, status=206, headers={"Content-Range": "bytes 6-19/20"}),
            _RangeResponse(b"still-bad-bytes", headers={"Content-Length": "15"}),
        )
        r = download.stream_download(_RESUME_URL, dest, opener=opener)
        assert r["reason"] == "corrupt" and len(opener.calls) == 2
        assert not os.path.exists(dest) and not os.path.exists(dest + ".part") and not os.path.exists(dest + ".part.json")


def test_resume_sha256_mismatch_on_a_resumed_file_restarts_once():
    import hashlib
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        _seed_part(dest, b"A" * 5, total=10)
        want = hashlib.sha256(b"GOODGOOD!!").hexdigest()
        opener = _Recorder(
            _RangeResponse(b"B" * 5, status=206, headers={"Content-Range": "bytes 5-9/10"}),
            _RangeResponse(b"GOODGOOD!!", headers={"Content-Length": "10"}),
        )
        r = download.stream_download(_RESUME_URL, dest, opener=opener, expected_sha256=want.upper())
        assert r["reason"] == "ok" and r["restarted"] is True
        assert open(dest, "rb").read() == b"GOODGOOD!!"
        # a matching digest on a resumed file passes without a restart
        _seed_part(dest + "2", b"GOODG", total=10)
        opener = _Recorder(_RangeResponse(b"OOD!!", status=206, headers={"Content-Range": "bytes 5-9/10"}))
        r = download.stream_download(_RESUME_URL, dest + "2", opener=opener, expected_sha256=want)
        assert r["reason"] == "ok" and "restarted" not in r
        # a fresh (non-resumed) download is NOT hashed: a wrong digest is ignored
        r = download.stream_download(_RESUME_URL, dest + "3", opener=_Recorder(_RangeResponse(b"zzz", headers={"Content-Length": "3"})), expected_sha256=want)
        assert r["reason"] == "ok"


def test_resume_redirect_preserves_range_and_if_range():
    handler = download._SafeRedirectHandler()
    req = urllib.request.Request(
        "https://civitai.com/api/download/models/1",
        headers={"User-Agent": "ua", "Range": "bytes=40-", "If-Range": '"abc"'},
    )
    new_req = handler.redirect_request(req, None, 307, "Temporary Redirect", {}, "https://civitai.com/cdn-redirect?sig=1")
    assert new_req is not None
    headers = {k.lower(): v for k, v in new_req.header_items()}
    assert headers["range"] == "bytes=40-" and headers["if-range"] == '"abc"'


def test_resume_default_opener_puts_range_headers_on_the_request():
    seen = {}

    class _FakeOpenerDirector:
        def open(self, request, timeout=None):
            seen["headers"] = {k.lower(): v for k, v in request.header_items()}
            return "resp"

    original = urllib.request.build_opener
    urllib.request.build_opener = lambda *a, **k: _FakeOpenerDirector()
    try:
        assert download._default_download_opener(_RESUME_URL, 5, {"Range": "bytes=9-", "If-Range": "x"}) == "resp"
    finally:
        urllib.request.build_opener = original
    assert seen["headers"]["range"] == "bytes=9-" and seen["headers"]["if-range"] == "x"
    assert "user-agent" in seen["headers"]


def test_resume_messages_say_why_and_never_leak_the_token():
    cases = [
        (urllib.error.HTTPError(_RESUME_TOKEN_URL, 503, "Service Unavailable", email.message.Message(), io.BytesIO(b"")), "503 Service Unavailable"),
        (urllib.error.HTTPError(_RESUME_TOKEN_URL, 500, "Internal Server Error", email.message.Message(), io.BytesIO(b"")), "500 Internal Server Error"),
        (urllib.error.HTTPError(_RESUME_TOKEN_URL, 429, "Too Many Requests", email.message.Message(), io.BytesIO(b"")), "429 Too Many Requests"),
        (urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")), "ConnectionRefusedError"),
        (RuntimeError(f"bad thing at {_RESUME_TOKEN_URL}"), "RuntimeError"),
    ]
    for exc, needle in cases:
        with tempfile.TemporaryDirectory() as tmp:
            r = download.stream_download(_RESUME_TOKEN_URL, os.path.join(tmp, "a.bin"), opener=_Recorder(exc))
            assert needle in r["message"], (needle, r["message"])
            assert "token=" not in r["message"] and "SECRETKEY123" not in r["message"], r["message"]
            assert "try again" not in r["message"].lower()


def test_resume_dropped_message_is_not_misreported_as_a_write_error():
    # `ConnectionResetError` is an OSError; a READ failure must not be filed
    # under write_error (it used to be).
    with tempfile.TemporaryDirectory() as tmp:
        opener = _Recorder(_DropAfter(b"q" * 8, ConnectionResetError(104, "reset"), headers={"Content-Length": "99"}))
        r = download.stream_download(_RESUME_URL, os.path.join(tmp, "a.bin"), opener=opener, chunk_size=4)
        assert r["reason"] == "offline"


def test_resume_never_counts_a_part_as_installed():
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "loras")
        os.makedirs(root)
        _seed_part(os.path.join(root, "x.safetensors"), b"abc")
        restore = _install_fake_folder_paths(roots_by_folder={"loras": [root]}, names_by_folder={"loras": []})
        try:
            assert download.destination_exists("loras", "", "x.safetensors") is False
            assert download.installed_path("loras", "", "x.safetensors") is None
        finally:
            restore()


def _wait_finished(manager, job_id, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if manager.progress(job_id).get("status") not in ("queued", "downloading"):
            return manager.progress(job_id)
        time.sleep(0.002)
    raise AssertionError("never finished")


def test_retry_requeues_the_same_job_and_resets_state():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        outcomes = [
            {"reason": "offline", "message": "Connection dropped", "bytes_written": 40},
            {"reason": "ok", "message": "", "bytes_written": 100},
        ]
        urls = []

        def fake(url, dest_path, *, max_size_bytes, timeout, progress_cb, should_cancel):
            urls.append(url)
            return outcomes.pop(0)

        manager = download.DownloadManager(stream_fn=fake)
        manager.start("j1", "https://civitai.com/x?token=OLD", dest, url_factory=lambda: "https://civitai.com/x?token=NEW")
        st = _wait_finished(manager, "j1")
        assert st["status"] == "offline"
        assert manager.jobs()["jobs"][0]["status"] == "error"
        with open(dest + ".part", "wb") as fh:
            fh.write(b"p" * 40)
        res = manager.retry("j1")
        assert res["reason"] in ("started", "queued") and res["job_id"] == "j1" and res["message"] == ""
        st = _wait_finished(manager, "j1")
        assert st["status"] == "ok"
        assert urls == ["https://civitai.com/x?token=OLD", "https://civitai.com/x?token=NEW"]  # rebuilt with the CURRENT key
        assert len(manager.jobs()["jobs"]) == 1


def test_retry_resets_bytes_to_the_part_size_message_cleared_and_hides_the_token():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        gate = threading.Event()
        calls = []

        def fake(url, dest_path, *, max_size_bytes, timeout, progress_cb, should_cancel):
            calls.append(url)
            if len(calls) == 1:
                return {"reason": "offline", "message": "Boom", "bytes_written": 40}
            gate.wait(5)
            return {"reason": "ok", "message": "", "bytes_written": 100}

        manager = download.DownloadManager(stream_fn=fake)
        manager.start("j1", "https://civitai.com/x?token=SECRETKEY123", dest)
        _wait_finished(manager, "j1")
        with open(dest + ".part", "wb") as fh:
            fh.write(b"p" * 40)
        manager.retry("j1")
        job = manager.jobs()["jobs"][0]
        assert job["message"] == "" and job["bytes"] == 40 and job["status"] in ("queued", "downloading")
        assert "SECRETKEY123" not in json.dumps(manager.jobs()) and "SECRETKEY123" not in json.dumps(manager.progress("j1"))
        gate.set()
        _wait_finished(manager, "j1")


def test_retry_cancelled_job_gets_a_fresh_cancel_event():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    manager.start("run", _u("run"), "/tmp/af-retry-run.safetensors")
    gate.wait_started("run")
    manager.start("c", _u("c"), "/tmp/af-retry-c.safetensors")
    manager.cancel("c")
    assert manager.progress("c")["status"] == "cancelled"
    res = manager.retry("c")
    assert res["reason"] == "queued"  # concurrency 1: waits behind "run"
    assert manager.progress("c")["status"] == "queued"
    gate.release("run")
    gate.wait_started("c")
    gate.release("c")
    _wait_status(manager, "c", "ok")  # a still-set old cancel event would have cancelled it


def test_retry_is_refused_for_unknown_active_and_ok_jobs():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    assert manager.retry("nope")["reason"] == "unknown_job"
    assert manager.retry(None)["reason"] == "unknown_job"
    manager.start("a", _u("a"), "/tmp/af-retry-a.safetensors")
    gate.wait_started("a")
    res = manager.retry("a")
    assert res["reason"] == "not_retryable" and res["job_id"] is None
    manager.start("b", _u("b"), "/tmp/af-retry-b.safetensors")
    assert manager.retry("b")["reason"] == "not_retryable"  # queued
    gate.release("a")
    _wait_status(manager, "a", "ok")
    assert manager.retry("a")["reason"] == "not_retryable"  # ok
    gate.wait_started("b")
    gate.release("b")
    _wait_status(manager, "b", "ok")


def test_retry_respects_the_queue_cap():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    manager.start("run", _u("run"), "/tmp/af-cap-run.safetensors")
    gate.wait_started("run")
    manager.start("dead", _u("dead"), "/tmp/af-cap-dead.safetensors")
    manager.cancel("dead")
    for i in range(download.MAX_PENDING):
        assert manager.start(f"q{i}", _u(f"q{i}"), f"/tmp/af-cap-q{i}.safetensors")["reason"] == "queued"
    res = manager.retry("dead")
    assert res["reason"] == "queue_full" and res["job_id"] is None
    assert manager.progress("dead")["status"] == "cancelled"  # untouched
    for i in range(download.MAX_PENDING):
        manager.cancel(f"q{i}")
    gate.release("run")
    _wait_status(manager, "run", "ok")


def test_retry_and_start_refuse_a_second_writer_on_the_same_destination():
    gate = _Gate()
    manager = download.DownloadManager(stream_fn=gate.stream)
    same = "/tmp/af-same-dest.safetensors"
    assert manager.start("a", _u("a"), same)["reason"] == "started"
    gate.wait_started("a")
    res = manager.start("b", _u("b"), same)
    assert res["reason"] == "already_queued" and res["job_id"] is None
    assert manager.progress("b")["reason"] == "unknown_job"
    # a failed job on the same dest cannot be retried while another is active
    manager.cancel("a")
    _wait_status(manager, "a", "cancelled")
    assert manager.start("c", _u("c"), same)["reason"] == "started"
    gate.wait_started("c")
    assert manager.retry("a")["reason"] == "already_queued"
    gate.release("c")
    _wait_status(manager, "c", "ok")


def test_retry_refuses_when_the_file_is_now_installed():
    with tempfile.TemporaryDirectory() as tmp:
        dest = os.path.join(tmp, "a.bin")
        manager = download.DownloadManager(stream_fn=lambda *a, **k: {"reason": "offline", "message": "x", "bytes_written": 0})
        manager.start("j", _u("j"), dest)
        _wait_finished(manager, "j")
        with open(dest, "wb") as fh:
            fh.write(b"done")
        assert manager.retry("j")["reason"] == "already_installed"


def test_failed_jobs_are_cleared_and_pruned_like_other_finished_jobs():
    manager = download.DownloadManager(stream_fn=lambda *a, **k: {"reason": "offline", "message": "x", "bytes_written": 0})
    manager.start("j", _u("j"), "/tmp/af-clear-j.safetensors")
    _wait_finished(manager, "j")
    assert manager.clear_finished() == {"cleared": 1}


def test_manager_passes_expected_sha256_only_when_the_job_has_one():
    seen = []

    def fake(url, dest_path, *, max_size_bytes, timeout, progress_cb, should_cancel, expected_sha256=None):
        seen.append(expected_sha256)
        return {"reason": "ok", "message": "", "bytes_written": 0}

    manager = download.DownloadManager(stream_fn=fake)
    manager.start("a", _u("a"), "/tmp/af-sha-a.safetensors", sha256="ab" * 32)
    _wait_finished(manager, "a")
    manager.start("b", _u("b"), "/tmp/af-sha-b.safetensors")
    _wait_finished(manager, "b")
    assert seen == ["ab" * 32, None]


def test_download_retry_impl_delegates_validates_and_rebuilds_the_url_with_the_current_key():
    fake, restore = _install_fake_download_manager()
    fake.retry = lambda job_id: {"reason": "started", "message": "", "job_id": job_id}
    try:
        assert mb_api.download_retry_impl({"job_id": "abc"}) == {"reason": "started", "message": "", "job_id": "abc"}
        for bad in ({}, {"job_id": ""}, {"job_id": 5}, None):
            assert mb_api.download_retry_impl(bad)["reason"] == "unknown_job"
    finally:
        restore()
    original = mb_api.keys.resolve_api_key
    try:
        mb_api.keys.resolve_api_key = lambda: types.SimpleNamespace(api_key="NEWKEY")
        assert mb_api._tokened_url("https://civitai.com/api/download/models/1?type=Model") == "https://civitai.com/api/download/models/1?type=Model&token=NEWKEY"
        mb_api.keys.resolve_api_key = lambda: types.SimpleNamespace(api_key=None)
        assert mb_api._tokened_url("https://civitai.com/api/download/models/1") == "https://civitai.com/api/download/models/1"
    finally:
        mb_api.keys.resolve_api_key = original


def test_download_start_impl_passes_url_factory_and_a_valid_sha256_only():
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "loras")
        os.makedirs(root)
        restore_fp = _install_fake_folder_paths(roots_by_folder={"loras": [root]}, names_by_folder={"loras": []})
        fake, restore = _install_fake_download_manager()
        try:
            for given, expect in (("AB" * 32, "AB" * 32), ("nothex", None), (None, None)):
                payload = {"kind": "loras", "filename": "m.safetensors", "download_url": "https://civitai.com/api/download/models/1"}
                if given is not None:
                    payload["sha256"] = given
                mb_api.download_start_impl(payload)
                extra = fake.start_extra[-1]
                assert extra["sha256"] == expect and callable(extra["url_factory"])
        finally:
            restore()
            restore_fp()


ALL_TESTS = [
    test_folder_for_kind_known_kinds,
    test_folder_for_kind_rejects_traversal_and_garbage,
    test_loras_checkpoints_and_unet_are_all_active_kinds_as_of_m2b,
    test_text_encoders_kind_is_whitelisted_and_active,
    test_resolve_destination_path_and_destination_exists_for_text_encoders,
    test_read_safetensors_metadata_real_file,
    test_read_safetensors_metadata_missing_or_truncated_file_never_raises,
    test_read_safetensors_metadata_garbage_length_prefix_never_raises,
    test_trigger_words_from_metadata_dedupes_and_falls_back,
    test_base_model_from_metadata_priority_order,
    test_find_preview_path,
    test_resolve_model_path_rejects_unwhitelisted_kind_without_touching_folder_paths,
    test_resolve_model_path_happy_path_and_traversal_guard,
    test_resolve_model_path_rejects_a_hostile_absolute_path_as_name,
    test_resolve_model_path_rejects_a_dotdot_laden_name_that_escapes_its_root,
    test_resolve_model_path_traversal_guard_covers_the_newly_active_checkpoints_and_unet_kinds,
    test_resolve_model_path_hostile_windows_separator_name_never_raises,
    test_list_models_skips_a_hostile_name_that_escapes_its_root,
    test_list_models_groups_by_subfolder_and_reads_metadata,
    test_list_models_unwhitelisted_kind_returns_empty_without_folder_paths,
    test_civitai_name_for_no_sidecar_at_all_is_none,
    test_civitai_name_for_reads_the_name_our_own_sidecar_already_carries,
    test_civitai_name_for_sidecar_with_no_usable_name_is_none_never_a_placeholder,
    test_civitai_name_for_falls_back_to_cminfo_sidecar_when_our_own_is_absent,
    test_civitai_name_for_caches_by_sidecar_mtime_stale_value_survives_a_same_mtime_rewrite,
    test_civitai_name_for_cache_invalidates_when_the_sidecar_mtime_actually_changes,
    test_list_models_includes_civitai_name_only_when_a_sidecar_has_one,
    test_civitai_ids_for_no_sidecar_at_all_is_none_none,
    test_civitai_ids_for_reads_both_ids_our_own_sidecar_already_carries,
    test_civitai_ids_for_each_id_is_independently_none_when_only_one_is_present,
    test_civitai_ids_for_sidecar_with_no_usable_ids_is_none_never_zero,
    test_civitai_name_for_and_civitai_ids_for_share_one_cached_parse,
    test_list_models_includes_model_id_and_version_id_only_when_a_sidecar_has_them,
    test_sidecar_round_trip_and_forget,
    test_interop_cminfo_path_is_the_verified_civicomfy_suffix,
    test_interop_translate_cminfo_typical_fixture_feeds_parse_model_version,
    test_interop_translate_cminfo_never_raises_on_malformed_input,
    test_interop_read_cminfo_as_civitai_shape_missing_file_is_none,
    test_interop_read_cminfo_as_civitai_shape_real_file_round_trip,
    test_interop_read_cminfo_unreadable_json_returns_none_never_raises,
    test_read_sidecar_falls_back_to_cminfo_when_our_own_sidecar_is_absent,
    test_read_sidecar_prefers_our_own_civitai_info_when_both_exist,
    test_read_sidecar_neither_file_present_is_none,
    test_parse_model_version_typical_response,
    test_parse_model_version_no_trainedwords_no_model_name_still_found,
    test_parse_model_version_genuinely_empty_response_parses_to_nothing,
    test_parse_model_version_top_level_tags_win_over_model_tags,
    test_parse_model_version_tags_as_dicts_are_tolerated,
    test_parse_model_version_images_are_unfiltered_and_preserve_order,
    test_parse_model_version_all_explicit_gallery_still_yields_images_candidates,
    test_parse_model_version_video_entry_survives_into_images_candidates,
    test_parse_model_version_no_images_no_legacy_thumbnail_omits_both_keys,
    test_parse_model_version_legacy_thumbnail_only_migrates_to_one_candidate_at_level_2,
    test_parse_model_version_real_images_win_over_a_stray_legacy_thumbnail_key,
    test_pick_gallery_image_url_prefers_explicitly_safe_and_is_untransformed,
    test_pick_gallery_image_url_all_explicit_yields_none,
    test_pick_thumbnail_still_transforms_its_own_result,
    test_pick_thumbnail_url_is_the_promoted_public_name_and_stays_in_all,
    test_thumb_url_emits_anim_false_width_256,
    test_thumb_url_still_tolerates_original_true_with_other_params,
    test_thumb_url_passes_through_a_url_with_no_transform_segment,
    test_rewrite_transform_named_constants_are_the_measured_values,
    test_rewrite_transform_from_original_true_to_each_target,
    test_rewrite_transform_from_an_existing_width_transform_to_each_target,
    test_rewrite_transform_with_no_transform_segment_passes_through_for_every_target,
    test_url_extension_reads_the_path_component_only,
    test_saved_preview_url_a_still_now_gets_the_untransformed_original,
    test_saved_preview_url_normalises_an_already_live_thumbnail_url_to_the_original,
    test_saved_preview_url_on_a_video_entry_still_gets_the_poster_frame_transform,
    test_saved_preview_url_video_detection_is_case_insensitive_and_covers_webm_mov,
    test_saved_preview_url_an_unrecognised_extension_is_treated_as_a_still,
    test_civitai_shape_from_search_meta_typical_fields,
    test_civitai_shape_from_search_meta_never_raises_on_malformed_input,
    test_parse_model_version_both_descriptions_present_are_returned_distinctly,
    test_parse_model_version_only_version_description_leaves_model_description_absent,
    test_parse_model_version_only_model_description_leaves_version_description_absent,
    test_parse_model_version_no_description_anywhere_is_simply_absent,
    test_html_to_text_owners_exact_example,
    test_html_to_text_multi_paragraph_stays_readable,
    test_html_to_text_br_becomes_newline,
    test_html_to_text_list_items_get_their_own_line,
    test_html_to_text_decodes_entities_after_stripping_real_tags,
    test_html_to_text_collapses_excess_blank_lines_and_trims,
    test_html_to_text_blank_or_non_string_is_empty_string_never_raises,
    test_parse_model_description_extracts_top_level_field,
    test_parse_model_description_converts_html_to_plain_text,
    test_parse_model_description_blank_or_missing_is_none,
    test_parse_author_gallery_extracts_prompt_and_params,
    test_parse_author_gallery_falls_back_to_width_height_when_no_size_in_meta,
    test_parse_author_gallery_empty_meta_degrades_cleanly_no_prompt_no_params,
    test_parse_author_gallery_no_meta_key_at_all_degrades_cleanly,
    test_parse_author_gallery_a_raw_lora_tag_in_the_prompt_survives_as_plain_text,
    test_parse_author_gallery_video_entry_still_gets_the_anim_false_poster_frame_fix,
    test_parse_author_gallery_skips_entries_with_no_url,
    test_parse_author_gallery_non_list_input_is_empty_never_raises,
    test_parse_author_gallery_preserves_civitai_order,
    test_lookup_by_hash_success_on_first_host,
    test_lookup_by_hash_404_is_definitive_and_never_tries_backup_host,
    test_lookup_by_hash_non_404_error_falls_through_to_backup_host,
    test_lookup_by_hash_oversized_body_is_rejected,
    test_lookup_by_hash_unreadable_body_is_distinct_reason,
    test_lookup_by_hash_timeout_is_distinct_reason,
    test_lookup_by_hash_dns_failure_is_distinct_reason,
    test_lookup_by_hash_429_is_distinct_reason_and_falls_through,
    test_lookup_by_hash_401_and_403_are_forbidden_not_key_required,
    test_user_agent_is_the_verified_working_browser_shaped_string,
    test_civitai_client_default_opener_sends_the_shared_user_agent,
    test_download_opener_sends_the_same_user_agent_as_civitai_client,
    test_lookup_model_by_id_success_on_first_host,
    test_lookup_model_by_id_404_is_definitive_and_never_tries_backup_host,
    test_lookup_model_by_id_timeout_is_distinct_reason,
    test_lookup_model_version_by_id_success_on_first_host,
    test_lookup_model_version_by_id_404_is_definitive_and_never_tries_backup_host,
    test_lookup_model_version_by_id_timeout_is_distinct_reason,
    test_sha256_file_matches_hashlib_and_streams_in_chunks,
    test_sha256_file_missing_file_raises_oserror,
    test_lookup_model_info_missing_file_is_offline_missing_file,
    test_lookup_model_info_cached_sidecar_short_circuits_network,
    test_lookup_model_info_no_sidecar_fetches_hashes_and_writes_sidecar,
    test_lookup_model_info_offline_and_notfound_pass_through,
    test_lookup_model_info_found_but_unparseable_degrades_to_notfound,
    test_lookup_model_info_fetches_model_description_fallback_when_missing_and_caches_it,
    test_lookup_model_info_fetches_fallback_even_when_a_version_description_already_exists,
    test_lookup_model_info_only_version_description_when_fetch_genuinely_finds_nothing,
    test_lookup_model_info_only_model_description_leaves_version_description_absent,
    test_lookup_model_info_neither_description_is_distinguishable_from_not_yet_checked,
    test_lookup_model_info_version_description_present_with_no_model_id_at_all,
    test_lookup_model_info_description_fallback_skipped_when_cached_only,
    test_lookup_model_info_description_fallback_transient_offline_does_not_mark_checked,
    test_lookup_model_info_sidecar_round_trip_preserves_both_descriptions,
    test_lookup_model_info_cached_only_with_a_sidecar_returns_found_and_never_touches_network,
    test_lookup_model_info_cached_only_with_no_sidecar_degrades_offline_civitai_disabled_before_hashing,
    test_lookup_impl_passes_cached_only_through_to_lookup_model_info,
    test_forget_cached,
    test_forget_cached_unresolvable_model_returns_false,
    test_list_models_impl_rejects_traversal_kind_without_folder_paths,
    test_lookup_impl_rejects_traversal_kind_without_folder_paths,
    test_forget_impl_rejects_traversal_kind_without_folder_paths,
    test_list_models_impl_missing_kind_key_is_invalid,
    test_list_models_impl_valid_kind_delegates_to_local_list_models,
    test_list_models_impl_carries_civitai_name_through_when_a_sidecar_has_one,
    test_forget_impl_valid_kind_returns_ok_with_deleted_flag,
    test_delete_model_refuses_unwhitelisted_kind_without_touching_folder_paths,
    test_delete_model_refuses_a_traversal_name_and_leaves_the_target_untouched,
    test_delete_model_refuses_an_absolute_path_as_name,
    test_delete_model_refuses_a_windows_separator_name,
    test_delete_model_refuses_a_symlink_escaping_the_models_root,
    test_delete_model_refuses_a_directory,
    test_delete_model_not_found_for_a_nonexistent_model,
    test_delete_model_happy_path_deletes_model_sidecar_and_preview,
    test_delete_model_missing_sidecar_and_preview_is_not_an_error,
    test_delete_model_write_error_when_os_remove_fails_never_touches_sidecar_or_preview,
    test_delete_model_impl_rejects_traversal_kind_without_folder_paths,
    test_delete_model_impl_missing_kind_key_is_invalid,
    test_delete_model_impl_valid_kind_delegates_to_remove_delete_model,
    test_save_preview_not_found_for_an_unresolvable_model,
    test_save_preview_no_url_saves_nothing,
    test_save_preview_never_overwrites_an_existing_preview,
    test_save_preview_fetch_failure_is_a_clean_no_op,
    test_save_preview_happy_path_writes_the_preview_file,
    test_save_preview_refuses_the_same_hostile_inputs_as_delete,
    test_save_preview_impl_rejects_traversal_kind_without_folder_paths,
    test_save_preview_impl_missing_kind_key_is_invalid,
    test_save_preview_impl_valid_kind_delegates_to_lookup_save_preview,
    test_is_preview_provably_corrupt_true_for_a_genuinely_truncated_real_png_fixture,
    test_is_preview_provably_corrupt_false_for_a_genuinely_valid_real_png_fixture,
    test_is_preview_provably_corrupt_none_when_pillow_unavailable,
    test_save_preview_replaces_a_provably_corrupt_existing_preview,
    test_save_preview_never_touches_a_valid_existing_preview_even_with_pillow_available,
    test_save_preview_pillow_absent_leaves_a_corrupt_existing_preview_untouched,
    test_save_preview_failed_replacement_fetch_leaves_the_corrupt_file_intact,
    test_thumb_path_impl_rejects_traversal_kind_without_folder_paths,
    test_thumb_path_impl_missing_kind_key_is_invalid,
    test_thumb_path_impl_unresolvable_name_is_not_found,
    test_thumb_path_impl_no_preview_next_to_a_real_file,
    test_thumb_path_impl_ok_when_a_preview_file_sits_next_to_it,
    test_thumb_path_impl_rejects_a_traversal_name_same_guard_as_resolve_model_path,
    test_downscale_thumb_bytes_returns_none_when_pillow_unavailable,
    test_downscale_thumb_bytes_shrinks_using_the_injected_image_module,
    test_downscale_thumb_bytes_never_upscales_a_smaller_source,
    test_downscale_thumb_bytes_converts_rgba_to_rgb_before_saving_as_jpeg,
    test_downscale_thumb_bytes_returns_none_on_any_decode_failure,
    test_downscale_thumb_bytes_decodes_a_genuinely_valid_real_png_fixture,
    test_downscale_thumb_bytes_returns_none_for_a_genuinely_truncated_real_png_fixture,
    test_thumb_bytes_impl_returns_none_for_an_undecodable_file_and_never_rewrites_it,
    test_thumb_bytes_impl_caches_the_undecodable_outcome_and_never_redecodes,
    test_thumb_bytes_impl_still_returns_downscaled_bytes_for_a_valid_real_png_fixture,
    test_thumb_bytes_impl_falls_back_to_the_original_bytes_when_pillow_unavailable_even_for_a_real_truncated_fixture,
    test_thumb_bytes_impl_falls_back_to_the_original_bytes_when_pillow_unavailable,
    test_thumb_bytes_impl_uses_the_downscaled_bytes_and_never_rewrites_the_file,
    test_thumb_bytes_impl_caches_by_path_mtime_and_max_edge,
    test_thumb_cache_bounded_lru_evicts_the_oldest_entry,
    test_every_impl_route_always_carries_a_reason_key,
    test_type_for_kind_known_and_unknown,
    test_build_search_url_shape_and_params,
    test_build_search_url_a_single_base_model_is_byte_for_byte_identical_to_the_old_string_call,
    test_build_search_url_several_base_models_send_one_repeated_pair_per_value_never_comma_joined,
    test_build_search_url_no_base_models_sends_no_baseModels_param_at_all,
    test_clean_base_models_dedupes_strips_and_drops_non_strings_in_order,
    test_clean_base_models_non_list_input_is_always_empty,
    test_clean_base_models_has_no_fixed_enum_unlike_clean_types,
    test_build_search_url_rejects_unwhitelisted_kind,
    test_build_search_url_garbage_sort_and_period_fall_back_to_defaults,
    test_build_search_url_limit_is_clamped,
    test_build_search_url_with_no_kind_sends_no_types_parameter_at_all,
    test_build_search_url_with_no_kind_and_no_types_still_sends_every_other_param,
    test_build_search_url_with_no_kind_and_a_types_list_sends_exactly_those_values,
    test_build_search_url_with_no_kind_drops_an_unrecognised_type_rather_than_forwarding_it,
    test_build_search_url_a_given_kind_ignores_the_types_parameter_and_behaves_exactly_as_before,
    test_clean_types_keeps_only_recognised_values_in_order_deduplicated,
    test_clean_types_non_list_input_is_always_empty,
    test_clean_types_empty_list_is_empty,
    test_valid_civitai_types_matches_the_verified_live_enum_exactly,
    test_search_models_unscoped_kind_none_sends_no_types_and_is_not_invalid_kind,
    test_search_models_unscoped_with_types_sends_exactly_the_validated_values,
    test_search_models_unscoped_with_several_base_models_sends_repeated_baseModels_pairs_never_comma_joined,
    test_search_models_kind_scoped_search_is_unchanged_by_the_optional_kind_feature,
    test_kind_for_type_maps_every_currently_supported_type,
    test_kind_for_type_locon_and_dora_map_to_loras_by_deliberate_decision,
    test_kind_for_type_lycoris_is_not_a_real_civitai_api_value_and_is_none,
    test_kind_for_type_unsupported_type_is_none,
    test_kind_for_type_unrecognised_or_non_string_is_none,
    test_clean_level_accepts_every_real_level,
    test_clean_level_falls_back_to_pg_for_garbage,
    test_clean_level_accepts_a_numeric_string,
    test_search_models_rejects_unwhitelisted_kind_without_any_network,
    test_search_models_success_and_api_key_rides_as_token_param,
    test_search_models_no_api_key_omits_token_param,
    test_search_models_404_folds_into_offline_unknown_not_notfound,
    test_search_models_timeout_is_distinct_reason,
    test_parse_search_response_typical_multi_item_shape,
    test_parse_search_response_early_access_marks_version_and_files_gated,
    test_parse_search_response_files_missing_name_or_url_are_dropped,
    test_parse_search_response_flattens_primary_base_model_onto_the_result,
    test_parse_search_response_no_base_model_on_primary_version_omits_the_key_absent_not_empty_string,
    test_parse_search_response_multi_version_flattens_the_primary_ones_base_model_not_a_later_versions,
    test_parse_search_response_nsfw_level_parsed_at_model_level,
    test_parse_search_response_nsfw_level_none_when_absent,
    test_parse_search_response_malformed_shapes_never_raise,
    test_pick_primary_file_prefers_primary_flag_then_falls_back_to_first,
    test_parse_search_response_carries_triggers_and_preview_url_per_version,
    test_parse_search_response_no_trigger_words_or_images_omits_neither_field_but_they_stay_empty_none,
    test_parse_search_response_images_are_256px_while_preview_url_stays_untransformed,
    test_parse_search_response_no_images_leaves_images_empty_and_preview_url_none,
    test_parse_search_response_images_are_never_adult_filtered_unlike_preview_url,
    test_parse_search_response_images_preserve_order_and_carry_video_type,
    test_parse_search_response_images_drop_entries_with_no_url_and_default_missing_level_to_none,
    test_sanitize_filename_accepts_normal_names,
    test_sanitize_filename_rejects_hostile_values,
    test_sanitize_filename_rejects_an_embedded_nul_byte,
    test_validate_subfolder_accepts_normal_values,
    test_validate_subfolder_rejects_hostile_values,
    test_validate_subfolder_rejects_an_embedded_nul_byte,
    test_resolve_destination_path_rejects_a_nul_byte_in_filename_or_subfolder_without_raising,
    test_local_is_path_under_never_raises_on_an_embedded_nul_byte,
    test_resolve_destination_path_rejects_unwhitelisted_kind_without_folder_paths,
    test_resolve_destination_path_happy_path_and_subfolder,
    test_resolve_destination_path_rejects_hostile_filename_or_subfolder,
    test_resolve_destination_path_subfolder_that_escapes_root_via_realpath_is_rejected,
    test_destination_exists_true_only_when_the_real_file_is_present,
    test_destination_exists_spans_every_configured_dir_but_writes_only_to_the_first,
    test_destinations_for_kind_one_dir_two_dirs_and_unwhitelisted,
    test_destinations_omit_output_dir_and_indices_pair_with_resolve,
    test_installed_check_still_spans_output_dir,
    test_destinations_unfiltered_when_output_directory_absent_or_raising,
    test_destinations_keep_unfiltered_list_when_filtering_would_empty_it,
    test_destinations_exclude_output_dir_reached_via_dotdot_or_symlink,
    test_resolve_destination_path_root_index_selects_the_chosen_root_and_zero_is_unchanged,
    test_resolve_destination_path_hostile_root_index_fails_closed,
    test_resolve_destination_path_traversal_still_rejected_for_a_nonzero_root_index,
    test_destinations_impl_route_shape_covers_every_active_kind,
    test_download_start_impl_passes_root_index_through_and_rejects_a_hostile_one,
    test_destination_exists_subfolder_in_legacy_dir_and_part_files_ignored,
    test_destination_exists_rejects_hostile_input_for_every_root,
    test_installed_path_unwhitelisted_kind_does_not_touch_folder_paths,
    test_single_dir_kind_behaves_as_before_for_installed_path,
    test_is_allowed_download_url,
    test_is_safe_redirect_https_and_not_private,
    test_is_safe_redirect_dns_name_resolving_to_a_private_address_is_rejected,
    test_is_safe_redirect_one_safe_address_among_several_unsafe_ones_is_still_rejected,
    test_is_safe_redirect_resolution_failure_is_rejected_not_defaulted_to_allow,
    test_is_safe_redirect_decimal_ipv4_encoding_of_loopback_is_rejected,
    test_is_safe_redirect_decimal_ipv4_encoding_of_cloud_metadata_is_rejected,
    test_is_safe_redirect_hex_ipv4_encoding_of_loopback_is_rejected,
    test_is_safe_redirect_bare_integer_zero_is_rejected,
    test_safe_redirect_handler_refuses_hostile_hops_through_the_actual_wiring,
    test_safe_redirect_handler_chain_of_good_hops_then_a_bad_one,
    test_stream_download_success_writes_dest_and_removes_part,
    test_stream_download_rejects_non_https_url_without_calling_opener,
    test_stream_download_cancellation_leaves_no_part_and_never_registers_installed,
    test_stream_download_too_large_cleans_up_and_never_registers_installed,
    test_stream_download_short_read_with_known_length_is_incomplete,
    test_stream_download_no_content_length_is_still_ok,
    test_stream_download_html_error_page_to_safetensors_dest_is_corrupt,
    test_stream_download_valid_safetensors_header_is_ok,
    test_stream_download_non_safetensors_destination_skips_header_check,
    test_stream_download_html_200_response_is_key_required_not_corrupt,
    test_stream_download_html_200_response_with_charset_param_is_still_key_required,
    test_stream_download_binary_content_type_still_downloads_successfully,
    test_stream_download_missing_content_type_header_still_downloads,
    test_stream_download_401_with_confirmed_body_is_key_required,
    test_stream_download_403_with_confirmed_body_is_also_key_required,
    test_stream_download_401_without_a_body_is_forbidden_not_key_required,
    test_stream_download_403_with_html_body_is_forbidden_not_key_required,
    test_stream_download_401_with_unrelated_json_body_is_forbidden_not_key_required,
    test_stream_download_404_is_offline_notfound,
    test_stream_download_interrupted_mid_stream_leaves_nothing_the_presence_check_counts,
    test_download_manager_start_progress_and_completion,
    test_download_manager_unknown_job_id,
    test_download_manager_second_start_queues_fifo_with_default_concurrency,
    test_download_manager_runs_three_at_once_and_never_more,
    test_download_manager_set_max_concurrent_clamps_and_promotes,
    test_download_manager_cancel_queued_job_never_starts,
    test_download_manager_cancel_running_job_still_signals,
    test_download_manager_jobs_order_meta_and_finished_cap,
    test_download_manager_queue_cap,
    test_download_manager_raising_stream_fn_does_not_wedge_queue,
    test_download_manager_cancelled_id_restart_does_not_resurrect,
    test_download_manager_clear_finished,
    test_download_start_impl_passes_meta_and_queued_through,
    test_download_queue_routes_impls_delegate,
    test_download_manager_cancel_signals_should_cancel_and_reaches_cancelled_status,
    test_preview_extension_for_content_type_maps_known_types_and_rejects_unknown,
    test_fetch_preview_image_success_writes_file_with_correct_extension,
    test_fetch_preview_image_normalises_a_still_url_to_the_untransformed_original,
    test_fetch_preview_image_normalises_an_already_transformed_still_url_to_the_original,
    test_fetch_preview_image_normalises_a_video_url_to_the_poster_frame_transform,
    test_fetch_preview_image_a_video_content_type_response_writes_no_file,
    test_fetch_preview_image_rejects_non_https_url_without_calling_opener,
    test_fetch_preview_image_is_safe_redirect_refusal_never_calls_the_opener,
    test_fetch_preview_image_unknown_content_type_is_rejected_body_never_written,
    test_fetch_preview_image_oversized_body_is_rejected,
    test_fetch_preview_image_opener_raising_returns_none_never_raises,
    test_sniff_media_type_detects_all_four_known_signatures,
    test_sniff_media_type_returns_none_for_unrecognised_bytes,
    test_fetch_preview_image_assembles_the_full_body_across_many_short_reads,
    test_fetch_preview_image_oversized_body_across_short_reads_still_rejects_and_leaves_no_file,
    test_fetch_preview_image_a_read_raising_partway_leaves_no_file,
    test_fetch_preview_image_names_the_file_from_actual_bytes_even_when_the_header_disagrees,
    test_fetch_preview_image_falls_back_to_the_header_only_when_the_magic_is_unrecognised,
    test_fetch_preview_image_leaves_no_part_file_behind_on_success,
    test_fetch_preview_image_final_rename_failure_cleans_up_the_part_file,
    test_finalize_successful_download_writes_sidecar_and_preview,
    test_finalize_successful_download_no_civitai_meta_or_preview_url_is_a_no_op,
    test_finalize_successful_download_civitai_enabled_false_skips_the_preview_fetch_but_still_writes_sidecar,
    test_finalize_successful_download_preview_fetch_failure_never_raises_and_sidecar_still_written,
    test_finalize_successful_download_overwrite_policy_sidecar_always_preview_never_when_one_exists,
    test_download_manager_start_runs_finalize_on_ok_writing_sidecar_and_preview,
    test_download_manager_start_never_finalizes_on_a_failed_download_directory_stays_clean,
    test_resolve_api_key_setting_wins_over_env,
    test_resolve_api_key_falls_back_to_env_when_no_setting,
    test_resolve_api_key_public_only_when_neither_is_set,
    test_resolve_api_key_blank_values_are_treated_as_unset,
    test_min_interval_limiter_allows_then_refuses_then_allows_again,
    test_min_interval_limiter_seconds_until_allowed,
    test_search_query_to_payload_reads_repeated_types_and_base_model_from_a_real_query_string,
    test_search_query_to_payload_a_single_base_model_arrives_as_a_one_element_list,
    test_search_query_to_payload_no_base_model_or_types_at_all_is_an_empty_list_not_none,
    test_search_query_to_payload_no_kind_param_at_all_is_none_not_an_empty_string,
    test_search_query_to_payload_missing_limit_falls_back_to_the_default,
    test_search_impl_rejects_unwhitelisted_kind_without_any_network,
    test_search_impl_happy_path_annotates_installed_and_gated_and_reports_public_only,
    test_search_impl_kind_scoped_result_carries_the_scope_kind_and_is_otherwise_unchanged,
    test_search_impl_unscoped_kind_absent_is_not_invalid_kind_and_derives_kind_per_result,
    test_search_impl_unscoped_search_never_touches_folder_paths_when_no_result_is_installable_locally,
    test_search_impl_unscoped_search_forwards_a_validated_types_list,
    test_search_impl_forwards_a_base_model_list_straight_through,
    test_search_impl_an_empty_base_model_list_collapses_to_none_same_as_no_filter,
    test_search_impl_flattens_primary_versions_triggers_and_preview_url_onto_the_result,
    test_search_impl_default_level_is_pg_and_sends_nsfw_false,
    test_search_impl_level_one_sends_nsfw_false_every_other_valid_level_sends_nsfw_true,
    test_search_impl_garbage_level_falls_back_to_pg_and_sends_nsfw_false,
    test_annotate_search_results_computes_all_five_fields_for_every_version_not_just_the_primary,
    test_annotate_search_results_top_level_flatten_matches_versions_zero_exactly,
    test_search_impl_marks_a_result_installed_when_its_primary_file_is_already_on_disk,
    test_search_impl_checkpoint_typed_result_installed_when_file_exists_only_in_diffusion_models,
    test_search_impl_checkpoint_typed_result_installed_when_file_exists_only_in_checkpoints,
    test_search_impl_checkpoint_typed_result_not_installed_when_file_exists_in_neither_folder,
    test_search_impl_lora_typed_result_installed_check_is_still_a_single_folder,
    test_search_impl_marks_a_gated_result_before_any_download_attempt,
    test_search_impl_passes_through_offline_reason_and_still_reports_public_only,
    test_search_impl_rate_limited_never_reaches_the_network,
    test_fetch_model_detail_happy_path_both_descriptions_and_gallery,
    test_fetch_model_detail_no_version_description_only_model_description,
    test_fetch_model_detail_neither_description_present_never_invents_one,
    test_fetch_model_detail_version_offline_never_calls_model_by_id,
    test_fetch_model_detail_version_notfound,
    test_fetch_model_detail_garbage_version_id_is_notfound_with_no_network_call,
    test_fetch_model_detail_model_description_fetch_offline_degrades_but_still_found,
    test_fetch_model_detail_no_model_id_at_all_skips_the_fallback_and_is_checked,
    test_fetch_model_detail_returns_files_in_the_documented_shape,
    test_fetch_model_detail_empty_or_absent_files_never_fabricates_an_entry,
    test_fetch_model_detail_offline_and_notfound_also_carry_an_empty_files_list,
    test_fetch_model_detail_gated_version_carries_the_flag_through_every_file,
    test_fetch_model_detail_files_shape_matches_civitai_search_for_the_same_raw_input,
    test_model_detail_impl_happy_path_delegates_to_fetch_model_detail,
    test_model_detail_impl_rate_limited_never_reaches_fetch_model_detail,
    test_download_start_impl_rejects_unwhitelisted_kind_without_touching_the_manager,
    test_download_start_impl_rejects_hostile_destination_without_touching_the_manager,
    test_download_start_impl_rejects_a_nul_byte_filename_with_a_reason_instead_of_raising,
    test_download_start_impl_already_installed_short_circuits_before_the_manager,
    test_download_start_impl_rejects_an_untrusted_download_url,
    test_download_start_impl_rejects_an_advisory_size_over_the_cap,
    test_download_start_impl_happy_path_starts_a_job_and_never_returns_the_api_key,
    test_download_start_impl_threads_civitai_meta_and_preview_url_through_to_the_manager,
    test_download_start_impl_defaults_civitai_enabled_true_and_tolerates_a_non_dict_meta,
    test_download_start_impl_propagates_queue_full_from_the_manager,
    test_download_progress_impl_and_cancel_impl_delegate_to_the_manager,
    test_resume_dropped_connection_keeps_part_and_sidecar_without_the_token,
    test_resume_timeout_keeps_part_and_says_how_long,
    test_resume_non_resumable_reasons_delete_part_and_sidecar,
    test_resume_transient_http_error_on_a_resume_keeps_the_part_but_404_deletes_it,
    test_resume_sends_range_and_if_range_and_206_appends_with_absolute_progress,
    test_resume_uses_last_modified_when_there_is_no_strong_etag,
    test_resume_200_truncates_and_restarts_on_the_same_response,
    test_resume_416_restarts_from_zero_with_one_new_request,
    test_resume_mismatched_or_unparseable_content_range_restarts,
    test_resume_missing_or_mismatched_sidecar_discards_the_stale_part,
    test_resume_a_plain_new_download_also_resumes_from_a_matching_part,
    test_resume_incomplete_resumed_transfer_keeps_the_part_again,
    test_resume_resumed_corrupt_file_restarts_once_and_only_once,
    test_resume_sha256_mismatch_on_a_resumed_file_restarts_once,
    test_resume_redirect_preserves_range_and_if_range,
    test_resume_default_opener_puts_range_headers_on_the_request,
    test_resume_messages_say_why_and_never_leak_the_token,
    test_resume_dropped_message_is_not_misreported_as_a_write_error,
    test_resume_never_counts_a_part_as_installed,
    test_retry_requeues_the_same_job_and_resets_state,
    test_retry_resets_bytes_to_the_part_size_message_cleared_and_hides_the_token,
    test_retry_cancelled_job_gets_a_fresh_cancel_event,
    test_retry_is_refused_for_unknown_active_and_ok_jobs,
    test_retry_respects_the_queue_cap,
    test_retry_and_start_refuse_a_second_writer_on_the_same_destination,
    test_retry_refuses_when_the_file_is_now_installed,
    test_failed_jobs_are_cleared_and_pruned_like_other_finished_jobs,
    test_manager_passes_expected_sha256_only_when_the_job_has_one,
    test_download_retry_impl_delegates_validates_and_rebuilds_the_url_with_the_current_key,
    test_download_start_impl_passes_url_factory_and_a_valid_sha256_only,
]


# ---------------------------------------------------------------------------
# Speed/ETA and read/write attribution -- all on a fake clock, no real sleeps.
# ---------------------------------------------------------------------------

_MB = 1024 * 1024


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class _ProgressDriver:
    """A `stream_fn` the test steps by hand: `report()` makes the job's own
    thread call `progress_cb` and returns once it has."""

    def __init__(self):
        self._inbox = queue.Queue()
        self._done = queue.Queue()

    def stream(self, url, dest_path, *, max_size_bytes, timeout, progress_cb, should_cancel):
        while True:
            kind, value = self._inbox.get(timeout=5)
            if kind == "finish":
                return value
            progress_cb(*value)
            self._done.put(True)

    def report(self, written, total):
        self._inbox.put(("progress", (written, total)))
        self._done.get(timeout=5)

    def finish(self, manager, job_id, reason="ok", **extra):
        self._inbox.put(("finish", {"reason": reason, "message": "", "bytes_written": 0, **extra}))
        for _ in range(1000):
            if manager.progress(job_id)["status"] != "downloading":
                return
            time.sleep(0.001)
        raise AssertionError("job never finished")


def _speed_fixture():
    clock, driver = _Clock(), _ProgressDriver()
    manager = download.DownloadManager(stream_fn=driver.stream, clock=clock)
    manager.start("s", _u("s"), "/tmp/speed-does-not-exist.bin")
    return clock, driver, manager


def _rate(manager, job_id="s"):
    progress = manager.progress(job_id)
    return progress["speed_bps"], progress["eta_s"]


def _feed(clock, driver, start, step, count, total, dt=1.0):
    written = start
    for _ in range(count):
        clock.now += dt
        written += step
        driver.report(written, total)
    return written


def test_speed_and_eta_at_a_steady_rate_in_progress_and_jobs():
    clock, driver, manager = _speed_fixture()
    assert _rate(manager) == (None, None)  # nothing reported yet
    driver.report(2 * _MB, 100 * _MB)
    clock.now += 5
    assert _rate(manager) == (None, None)  # only a baseline, so nothing to say
    clock.now -= 5
    _feed(clock, driver, 2 * _MB, 2 * _MB, 20, 100 * _MB)  # 42 MB after 20 s
    assert _rate(manager) == (2 * _MB, 29)  # 58 MB left at 2 MB/s
    entry = manager.jobs()["jobs"][0]
    assert (entry["speed_bps"], entry["eta_s"]) == (2 * _MB, 29)
    assert entry["avg_bps"] is None and entry["read_s"] is None
    driver.finish(manager, "s")
    assert _rate(manager) == (None, None)


def test_speed_needs_a_minimum_span():
    clock, driver, manager = _speed_fixture()
    driver.report(_MB, 100 * _MB)
    _feed(clock, driver, _MB, _MB, 1, 100 * _MB, dt=0.5)
    assert _rate(manager) == (None, None)
    driver.finish(manager, "s")


def test_speed_decays_towards_zero_on_a_stall():
    clock, driver, manager = _speed_fixture()
    driver.report(_MB, 1000 * _MB)
    _feed(clock, driver, _MB, _MB, 20, 1000 * _MB)
    seen = [_rate(manager)[0]]
    for _ in range(3):
        clock.now += 3
        seen.append(_rate(manager)[0])
    assert seen[0] == _MB
    assert seen == sorted(seen, reverse=True) and len(set(seen)) == 4
    clock.now += 60
    assert _rate(manager) == (0, None)
    driver.finish(manager, "s")


def test_speed_ignores_bytes_resumed_from_disk():
    clock, driver, manager = _speed_fixture()
    driver.report(500 * _MB, 1000 * _MB)  # the resumed offset, before any read
    _feed(clock, driver, 500 * _MB, _MB, 4, 1000 * _MB)
    assert _rate(manager) == (_MB, 496)
    driver.finish(manager, "s")


def test_speed_rebaselines_when_the_count_goes_backwards():
    clock, driver, manager = _speed_fixture()
    driver.report(500 * _MB, 1000 * _MB)
    _feed(clock, driver, 500 * _MB, _MB, 3, 1000 * _MB)
    clock.now += 1
    driver.report(_MB, 1000 * _MB)  # started over from zero
    assert _rate(manager) == (None, None)
    _feed(clock, driver, _MB, 4 * _MB, 3, 1000 * _MB)
    assert _rate(manager)[0] == 4 * _MB
    driver.finish(manager, "s")


def test_speed_with_an_unknown_total_has_no_eta():
    clock, driver, manager = _speed_fixture()
    driver.report(_MB, None)
    _feed(clock, driver, _MB, _MB, 4, None)
    assert _rate(manager) == (_MB, None)
    driver.finish(manager, "s")


def test_no_speed_once_every_byte_is_in():
    clock, driver, manager = _speed_fixture()
    driver.report(_MB, 5 * _MB)
    _feed(clock, driver, _MB, _MB, 4, 5 * _MB)
    assert _rate(manager) == (None, None)
    driver.finish(manager, "s")


def test_queued_job_has_no_speed():
    clock, driver, manager = _speed_fixture()
    manager.start("q", _u("q"), "/tmp/speed-queued.bin")
    assert manager.progress("q")["status"] == "queued"
    assert _rate(manager, "q") == (None, None)
    manager.cancel("q")
    driver.finish(manager, "s")


def test_speed_and_timing_reset_on_retry():
    clock, driver, manager = _speed_fixture()
    driver.report(_MB, 100 * _MB)
    _feed(clock, driver, _MB, _MB, 4, 100 * _MB)
    driver.finish(manager, "s", reason="incomplete", read_s=3.0, write_s=1.0, finalize_s=0.0, avg_bps=_MB)
    entry = manager.jobs()["jobs"][0]
    assert (entry["read_s"], entry["write_s"], entry["avg_bps"]) == (3.0, 1.0, _MB)
    assert manager.retry("s")["reason"] == "started"
    entry = manager.jobs()["jobs"][0]
    assert all(entry[k] is None for k in ("speed_bps", "eta_s", "avg_bps", "read_s", "write_s", "finalize_s"))
    driver.report(5 * _MB, 100 * _MB)
    clock.now += 2
    assert _rate(manager) == (None, None)  # the previous run's samples are gone
    driver.finish(manager, "s")


def test_speed_sample_memory_is_bounded():
    meter = download._SpeedMeter()
    for i in range(20000):
        meter.add(i * 0.002, i * 1000)
    assert len(meter._samples) <= download.SPEED_WINDOW_S / download._SPEED_SAMPLE_GAP_S + 2
    assert abs(meter.speed(40.0) - 500000) < 5000


def _timed_download(tmp, *, payload, read_cost, write_cost, close_cost=0.0, rename_cost=0.0, part=None, fail_read=False):
    """One `stream_download` whose reads, writes, close and rename each move
    the fake clock by a fixed amount."""
    clock = _Clock()
    dest = os.path.join(tmp, "t.bin")
    url = "https://civitai.com/x"

    class _Response(_FakeDownloadResponse):
        def read(self, n=-1):
            clock.now += read_cost
            if fail_read and not self._body:
                raise OSError("connection reset")
            return super().read(n)

    class _File:
        def __init__(self, path, mode):
            self._fh = open(path, mode)

        def write(self, data):
            clock.now += write_cost
            return self._fh.write(data)

        def close(self):
            clock.now += close_cost
            self._fh.close()

    def fake_open(path, mode="r", **kwargs):
        return _File(path, mode) if str(path).endswith(".part") else open(path, mode, **kwargs)

    headers = {"Content-Length": str(len(payload))}
    status = None
    if part is not None:
        with open(dest + ".part", "wb") as fh:
            fh.write(part)
        with open(dest + ".part.json", "w", encoding="utf-8") as fh:
            json.dump({"source": download._source_id(url)}, fh)
        total = len(part) + len(payload)
        headers["Content-Range"] = f"bytes {len(part)}-{total - 1}/{total}"
        status = 206

    def opener(u, timeout, headers=None, _response_headers=headers):
        response = _Response(payload, headers=_response_headers)
        if status:
            response.status = status
        return response

    real_replace = os.replace

    def slow_replace(src, dst):
        clock.now += rename_cost
        real_replace(src, dst)

    download.open = fake_open
    download.os.replace = slow_replace
    try:
        return download.stream_download(url, dest, opener=opener, chunk_size=1024, clock=clock)
    finally:
        del download.open
        download.os.replace = real_replace


def test_stream_download_attributes_time_to_read_write_and_rename():
    with tempfile.TemporaryDirectory() as tmp:
        result = _timed_download(tmp, payload=b"x" * 4096, read_cost=2.0, write_cost=0.5, close_cost=3.0, rename_cost=7.0)
    assert result["reason"] == "ok"
    assert result["read_s"] == 10.0  # four chunks and the empty last read
    assert result["write_s"] == 5.0  # four writes and the close
    assert result["finalize_s"] == 7.0
    assert result["transferred_bytes"] == 4096
    assert result["avg_bps"] == round(4096 / 15.0)


def test_stream_download_average_excludes_resumed_bytes():
    with tempfile.TemporaryDirectory() as tmp:
        result = _timed_download(tmp, payload=b"y" * 2048, part=b"x" * 8192, read_cost=1.0, write_cost=0.0)
    assert result["reason"] == "ok" and result["bytes_written"] == 10240
    assert result["transferred_bytes"] == 2048
    assert result["avg_bps"] == round(2048 / 3.0)


def test_stream_download_failure_keeps_the_timing():
    with tempfile.TemporaryDirectory() as tmp:
        result = _timed_download(tmp, payload=b"x" * 1024, read_cost=2.0, write_cost=1.0, close_cost=1.0, fail_read=True)
    assert result["reason"] == "offline"
    assert (result["read_s"], result["write_s"], result["avg_bps"]) == (4.0, 2.0, round(1024 / 6.0))


def test_download_summary_log_line_carries_the_timing():
    line = logs.format_download_summary(
        file_name="a.bin", reason="ok", bytes_written=10, duration_ms=5.0,
        read_s=1.5, write_s=0.25, finalize_s=0.0, avg_bps=34.2 * _MB,
    )
    assert line.endswith("duration=5ms, read=1500ms, write=250ms, rename=0ms, avg=34.2MB/s")
    plain = logs.format_download_summary(file_name="a.bin", reason="offline", bytes_written=0, duration_ms=5.0)
    assert plain.endswith("duration=5ms")


SPEED_TESTS = [
    test_speed_and_eta_at_a_steady_rate_in_progress_and_jobs,
    test_speed_needs_a_minimum_span,
    test_speed_decays_towards_zero_on_a_stall,
    test_speed_ignores_bytes_resumed_from_disk,
    test_speed_rebaselines_when_the_count_goes_backwards,
    test_speed_with_an_unknown_total_has_no_eta,
    test_no_speed_once_every_byte_is_in,
    test_queued_job_has_no_speed,
    test_speed_and_timing_reset_on_retry,
    test_speed_sample_memory_is_bounded,
    test_stream_download_attributes_time_to_read_write_and_rename,
    test_stream_download_average_excludes_resumed_bytes,
    test_stream_download_failure_keeps_the_timing,
    test_download_summary_log_line_carries_the_timing,
]


if __name__ == "__main__":
    failures = []
    for test in ALL_TESTS + SPEED_TESTS:
        try:
            test()
            print(f"PASS  {test.__name__}")
        except AssertionError as exc:
            failures.append(test.__name__)
            print(f"FAIL  {test.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001 - surface unexpected errors as failures too
            failures.append(test.__name__)
            print(f"FAIL  {test.__name__}: {type(exc).__name__}: {exc}")

    total = len(ALL_TESTS + SPEED_TESTS)
    passed = total - len(failures)
    print(f"\n{passed}/{total} tests passed")
    if failures:
        raise SystemExit(1)

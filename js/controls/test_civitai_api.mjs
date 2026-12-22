/**
 * test_civitai_api.mjs — regression tests for `civitai_api.mjs`'s client-
 * side fetch + cache layer: the per-kind list cache (including the "keep
 * the stale copy on a failed/errored fetch" rule), the "unknown, not
 * missing, before first load" contract for `hasFile`, `invalidateList`, the
 * still-empty-but-real `invalidateInfo` seam, and `thumbUrl`'s query-string
 * shape. Plain `node js/controls/test_civitai_api.mjs` -- stubs
 * `globalThis.fetch` rather than hitting a real server (this module has no
 * DOM dependency at all, only `fetch`).
 */

import assert from "node:assert/strict";

import {
  listModels,
  invalidateList,
  hasFile,
  civitaiNameFor,
  cachedList,
  isListCached,
  invalidateInfo,
  lookupInfo,
  forgetInfo,
  cachedInfo,
  cachedCategoryTag,
  thumbUrl,
  searchModels,
  searchUnscoped,
  startDownload,
  retryDownload,
  fetchDestinations,
  deleteModel,
  savePreview,
  listDownloadJobs,
  clearFinishedDownloads,
  setDownloadConcurrency,
  clampDownloadConcurrency,
  DOWNLOAD_CONCURRENCY_MIN,
  DOWNLOAD_CONCURRENCY_MAX,
} from "./civitai_api.mjs";

let failures = 0;
let count = 0;
function test(name, fn) {
  count += 1;
  try {
    fn();
    console.log(`ok - ${name}`);
  } catch (err) {
    failures += 1;
    console.error(`FAIL - ${name}`);
    console.error(err && err.stack ? err.stack : err);
  }
}
async function asyncTest(name, fn) {
  count += 1;
  try {
    await fn();
    console.log(`ok - ${name}`);
  } catch (err) {
    failures += 1;
    console.error(`FAIL - ${name}`);
    console.error(err && err.stack ? err.stack : err);
  }
}

const _origFetch = globalThis.fetch;
function stubFetch(handler) {
  globalThis.fetch = handler;
}
function restoreFetch() {
  globalThis.fetch = _origFetch;
}

function jsonResponse(body) {
  return { json: async () => body };
}

// =========================================================================
// hasFile -- "unknown, not missing, before first load"
// =========================================================================

test("hasFile: null (unknown) for a kind that has never been fetched", () => {
  assert.equal(hasFile("kind-never-fetched-1", "a.safetensors"), null);
});

test("hasFile: null for a missing kind/name argument, never throws", () => {
  assert.equal(hasFile(null, "a.safetensors"), null);
  assert.equal(hasFile("loras", null), null);
  assert.equal(hasFile("", ""), null);
});

// =========================================================================
// civitaiNameFor -- §1a-vii ("show the CIVITAI name instead of the
// filename"), read with no network of its own from the already-fetched list.
// =========================================================================

// BUG (2026-08-02 owner report, "the LoRA row names sometimes go back to
// filename"): `civitaiNameFor` is now tri-state, same "unknown, not missing"
// discipline as `hasFile` -- `undefined` ("we don't know yet, ask again
// later") must never be confused with `null` ("we asked, and there really is
// none"). A missing kind/name argument is still a settled `null` (an
// incomplete pair has nothing to look up, ever -- there's no "ask again
// later" for it).
test("civitaiNameFor: undefined (unknown) for a kind that has never been fetched -- NOT null, so a caller can tell 'ask again' apart from 'genuinely no name'", () => {
  assert.equal(civitaiNameFor("kind-never-fetched-civitai-name", "a.safetensors"), undefined);
});

test("civitaiNameFor: still a settled null for a missing kind/name argument -- an incomplete pair is never 'ask again later'", () => {
  assert.equal(civitaiNameFor(null, "a.safetensors"), null);
  assert.equal(civitaiNameFor("loras", null), null);
  assert.equal(civitaiNameFor("", ""), null);
});

await asyncTest("civitaiNameFor: the entry's civitai_name once the list resolves; null for an entry with none, or a name not in the list", async () => {
  const kind = "kind-civitai-name-a";
  stubFetch(async () => jsonResponse({
    reason: "ok",
    models: [
      { name: "named.safetensors", civitai_name: "Realistic Skin Detail" },
      { name: "plain.safetensors" },
    ],
  }));
  try {
    await listModels(kind);
    assert.equal(civitaiNameFor(kind, "named.safetensors"), "Realistic Skin Detail");
    assert.equal(civitaiNameFor(kind, "plain.safetensors"), null, "no civitai_name field at all -- never a placeholder");
    assert.equal(civitaiNameFor(kind, "not-in-the-list.safetensors"), null);
  } finally {
    restoreFetch();
  }
});

await asyncTest("civitaiNameFor: a blank/whitespace-only civitai_name is treated as absent, not shown", async () => {
  const kind = "kind-civitai-name-blank";
  stubFetch(async () => jsonResponse({ reason: "ok", models: [{ name: "a.safetensors", civitai_name: "   " }] }));
  try {
    await listModels(kind);
    assert.equal(civitaiNameFor(kind, "a.safetensors"), null);
  } finally {
    restoreFetch();
  }
});

// =========================================================================
// BUG (2026-08-02 owner report) -- verifying the actual premise: does an
// `invalidateList` with no refetch really turn a KNOWN Civitai name back
// into an "unknown" (not merely re-derive the same conclusion from reading
// the source). This is the exact node harness the task brief asked for --
// seed the cache, read `civitaiNameFor`, call `invalidateList`, read it
// again -- settled by running it, not by inspecting the code.
// =========================================================================

await asyncTest(
  "PREMISE CHECK: invalidateList(kind) alone turns a KNOWN Civitai name back into unknown (undefined), not a settled null -- the tri-state civitaiNameFor now makes that distinction visible; the OLD (pre-fix) contract would have made this indistinguishable from 'genuinely no name'",
  async () => {
    const kind = "kind-premise-check";
    stubFetch(async () => jsonResponse({
      reason: "ok",
      models: [{ name: "real_skin.safetensors", civitai_name: "Anima Real Skin Enhancer" }],
    }));
    try {
      await listModels(kind);
      assert.equal(civitaiNameFor(kind, "real_skin.safetensors"), "Anima Real Skin Enhancer", "sanity: the name is known before invalidation");

      invalidateList(kind);
      assert.equal(
        civitaiNameFor(kind, "real_skin.safetensors"),
        undefined,
        "PREMISE CONFIRMED: a bare invalidateList with no refetch does turn a known name into 'unknown' -- this is what fed the filename fallback before this fix",
      );

      // The correct pattern (`lora_interaction.mjs`'s own `refreshLoraModels`,
      // now also `model_info.mjs`'s own `runLookup`): invalidate THEN
      // refetch. Once that refetch lands, the name is known again.
      await listModels(kind, true);
      assert.equal(civitaiNameFor(kind, "real_skin.safetensors"), "Anima Real Skin Enhancer", "a refetch after invalidate restores the known name");
    } finally {
      restoreFetch();
    }
  },
);

// =========================================================================
// listModels / hasFile -- the real fetch + cache round trip
// =========================================================================

await asyncTest("listModels: fetches once, caches, and hasFile flips from null to a real boolean", async () => {
  const kind = "kind-a";
  let calls = 0;
  stubFetch(async () => {
    calls += 1;
    return jsonResponse({ reason: "ok", models: [{ name: "a.safetensors" }, { name: "b.safetensors" }] });
  });
  try {
    assert.equal(hasFile(kind, "a.safetensors"), null); // before first load

    const models = await listModels(kind);
    assert.equal(models.length, 2);
    assert.equal(calls, 1);

    assert.equal(hasFile(kind, "a.safetensors"), true);
    assert.equal(hasFile(kind, "does-not-exist.safetensors"), false);

    // Second call -- served from cache, no second fetch.
    const again = await listModels(kind);
    assert.equal(again, models); // same cached array reference
    assert.equal(calls, 1);
  } finally {
    restoreFetch();
  }
});

await asyncTest("listModels: concurrent non-forced calls for the SAME kind de-dupe to one fetch", async () => {
  const kind = "kind-b";
  let calls = 0;
  let resolveFetch;
  const gate = new Promise((resolve) => {
    resolveFetch = resolve;
  });
  stubFetch(async () => {
    calls += 1;
    await gate;
    return jsonResponse({ reason: "ok", models: [{ name: "x.safetensors" }] });
  });
  try {
    const p1 = listModels(kind);
    const p2 = listModels(kind);
    resolveFetch();
    const [r1, r2] = await Promise.all([p1, p2]);
    assert.equal(calls, 1);
    assert.deepEqual(r1, r2);
  } finally {
    restoreFetch();
  }
});

await asyncTest("listModels: a network failure keeps the PREVIOUSLY cached list, never wipes it to []", async () => {
  const kind = "kind-c";
  stubFetch(async () => jsonResponse({ reason: "ok", models: [{ name: "keep-me.safetensors" }] }));
  try {
    await listModels(kind);
    assert.equal(hasFile(kind, "keep-me.safetensors"), true);
  } finally {
    restoreFetch();
  }

  stubFetch(async () => {
    throw new Error("network is down");
  });
  try {
    const models = await listModels(kind, true); // force -- must still degrade gracefully
    assert.equal(models.length, 1);
    assert.equal(models[0].name, "keep-me.safetensors");
    // The stale cache is what a caller MUST still see -- a transient failure
    // must never false-flag a row as missing.
    assert.equal(hasFile(kind, "keep-me.safetensors"), true);
  } finally {
    restoreFetch();
  }
});

await asyncTest("listModels: a non-'ok' reason (e.g. a server-side scan failure) also keeps the stale list", async () => {
  const kind = "kind-d";
  stubFetch(async () => jsonResponse({ reason: "ok", models: [{ name: "still-here.safetensors" }] }));
  try {
    await listModels(kind);
  } finally {
    restoreFetch();
  }

  stubFetch(async () => jsonResponse({ reason: "invalid_kind", models: [] }));
  try {
    const models = await listModels(kind, true);
    assert.equal(models.length, 1);
    assert.equal(models[0].name, "still-here.safetensors");
  } finally {
    restoreFetch();
  }
});

test("invalidateList: drops a single kind's cache without touching another kind's", () => {
  // Populate two kinds via the module's internal state indirectly (through
  // a prior listModels call would need an async fetch; here we only need to
  // prove invalidateList(kind) is scoped, so seed via listModels is done in
  // the async test above for kind-a/kind-c/kind-d -- this test just re-checks
  // kind-a specifically, which the first async test already populated).
  assert.equal(hasFile("kind-a", "a.safetensors"), true);
  invalidateList("kind-a");
  assert.equal(hasFile("kind-a", "a.safetensors"), null); // back to "unknown"
  // A sibling kind populated earlier must be untouched.
  assert.equal(hasFile("kind-c", "keep-me.safetensors"), true);
});

test("invalidateList: with no kind argument clears every kind's cache", () => {
  invalidateList();
  assert.equal(hasFile("kind-c", "keep-me.safetensors"), null);
  assert.equal(hasFile("kind-d", "still-here.safetensors"), null);
});

// =========================================================================
// cachedList -- the sync, no-network counterpart to listModels
// =========================================================================

test("cachedList: [] for a kind that has never resolved, or a missing kind", () => {
  assert.deepEqual(cachedList("kind-never-fetched-cl"), []);
  assert.deepEqual(cachedList(null), []);
  assert.deepEqual(cachedList(""), []);
});

await asyncTest("cachedList: the SAME array listModels already cached, with no fetch of its own", async () => {
  const kind = "kind-cl";
  let calls = 0;
  stubFetch(async () => {
    calls += 1;
    return jsonResponse({ reason: "ok", models: [{ name: "a.safetensors" }] });
  });
  try {
    const fetched = await listModels(kind);
    assert.equal(calls, 1);
    assert.equal(cachedList(kind), fetched); // same reference
    assert.equal(calls, 1); // cachedList triggered NO fetch
  } finally {
    restoreFetch();
  }
});

// =========================================================================
// isListCached -- "has this kind's list ever resolved", distinct from
// cachedList's own [] (which can't tell "never fetched" apart from "fetched,
// empty" -- both return []).
// =========================================================================

test("isListCached: false for a kind that has never resolved, or a missing kind, never throws", () => {
  assert.equal(isListCached("kind-never-fetched-ilc"), false);
  assert.equal(isListCached(null), false);
  assert.equal(isListCached(""), false);
  assert.equal(isListCached(undefined), false);
});

await asyncTest("isListCached: true the instant listModels resolves, even for a genuinely empty (but real) list", async () => {
  const kind = "kind-ilc-empty";
  stubFetch(async () => jsonResponse({ reason: "ok", models: [] }));
  try {
    assert.equal(isListCached(kind), false, "not yet fetched");
    await listModels(kind);
    assert.equal(isListCached(kind), true, "resolved to a real (if empty) list -- no longer unknown");
    assert.deepEqual(cachedList(kind), [], "distinguishing this from 'never fetched' is the whole point -- both cachedList() calls return []");
  } finally {
    restoreFetch();
  }
});

await asyncTest("isListCached: false again after invalidateList", async () => {
  const kind = "kind-ilc-invalidate";
  stubFetch(async () => jsonResponse({ reason: "ok", models: [{ name: "a.safetensors" }] }));
  try {
    await listModels(kind);
    assert.equal(isListCached(kind), true);
    invalidateList(kind);
    assert.equal(isListCached(kind), false);
  } finally {
    restoreFetch();
  }
});

// =========================================================================
// invalidateInfo -- a real, callable seam.
// =========================================================================

test("invalidateInfo: never throws, even for a name that was never cached", () => {
  invalidateInfo("loras", "never-cached.safetensors");
  invalidateInfo(null, null);
});

// =========================================================================
// lookupInfo / forgetInfo / cachedInfo / cachedCategoryTag -- the remote
// Civitai lookup (docs/lora-loader-design.md §2b/§7e) + its client-side,
// no-network-of-its-own read seam.
// =========================================================================

test("lookupInfo: never even calls fetch for a missing kind/name -- degrades to offline/missing_file", async () => {
  let calls = 0;
  stubFetch(async () => {
    calls += 1;
    return jsonResponse({ reason: "found" });
  });
  try {
    const r1 = await lookupInfo(null, "a.safetensors");
    const r2 = await lookupInfo("loras", null);
    assert.equal(r1.reason, "offline");
    assert.equal(r1.offline_reason, "missing_file");
    assert.equal(r2.reason, "offline");
    assert.equal(calls, 0);
  } finally {
    restoreFetch();
  }
});

await asyncTest("lookupInfo: posts {kind, name, force_refresh} and caches a 'found' response", async () => {
  const kind = "loras";
  const name = "info-a.safetensors";
  let lastBody = null;
  stubFetch(async (url, opts) => {
    lastBody = JSON.parse(opts.body);
    return jsonResponse({
      reason: "found",
      offline_reason: null,
      message: "",
      data: { name: "Skin Detail XL", base_model: "SDXL", triggers: ["detailed skin"], tags: ["character", "style"] },
      source: "civitai",
    });
  });
  try {
    const result = await lookupInfo(kind, name);
    assert.equal(lastBody.kind, kind);
    assert.equal(lastBody.name, name);
    assert.equal(lastBody.force_refresh, false);
    assert.equal(lastBody.cached_only, false, "cached_only defaults to false when not requested");
    assert.equal(result.reason, "found");
    assert.equal(cachedInfo(kind, name), result); // written to the client cache
    assert.equal(cachedCategoryTag(kind, name), "character"); // first tag
  } finally {
    restoreFetch();
  }
});

await asyncTest("lookupInfo: cachedOnly=true posts cached_only:true (docs/lora-loader-design.md §7d/decision 20)", async () => {
  const kind = "loras";
  const name = "info-cached-only.safetensors";
  let lastBody = null;
  stubFetch(async (url, opts) => {
    lastBody = JSON.parse(opts.body);
    return jsonResponse({ reason: "offline", offline_reason: "civitai_disabled", message: "", data: null });
  });
  try {
    const result = await lookupInfo(kind, name, { cachedOnly: true });
    assert.equal(lastBody.cached_only, true);
    assert.equal(result.reason, "offline");
    assert.equal(result.offline_reason, "civitai_disabled");
  } finally {
    restoreFetch();
  }
});

await asyncTest("lookupInfo: force=true sets force_refresh AND bypasses the concurrent-call dedupe", async () => {
  const kind = "loras";
  const name = "info-b.safetensors";
  let calls = 0;
  stubFetch(async (url, opts) => {
    calls += 1;
    const body = JSON.parse(opts.body);
    return jsonResponse({ reason: "notfound", offline_reason: null, message: "", data: null, _forced: body.force_refresh });
  });
  try {
    const p1 = lookupInfo(kind, name);
    const p2 = lookupInfo(kind, name, { force: true }); // must NOT reuse p1's in-flight slot
    const [r1, r2] = await Promise.all([p1, p2]);
    assert.equal(calls, 2);
    assert.equal(r1.reason, "notfound");
    assert.equal(r2._forced, true);
  } finally {
    restoreFetch();
  }
});

await asyncTest("lookupInfo: concurrent NON-forced calls for the same (kind, name) de-dupe to one fetch", async () => {
  const kind = "loras";
  const name = "info-c.safetensors";
  let calls = 0;
  stubFetch(async () => {
    calls += 1;
    return jsonResponse({ reason: "found", offline_reason: null, message: "", data: {} });
  });
  try {
    const [r1, r2] = await Promise.all([lookupInfo(kind, name), lookupInfo(kind, name)]);
    assert.equal(calls, 1);
    assert.deepEqual(r1, r2);
  } finally {
    restoreFetch();
  }
});

await asyncTest("lookupInfo: a thrown fetch degrades to a well-shaped offline response, never rejects", async () => {
  stubFetch(async () => {
    throw new Error("network is down");
  });
  try {
    const r = await lookupInfo("loras", "info-d.safetensors");
    assert.equal(r.reason, "offline");
    assert.equal(r.offline_reason, "unknown");
    assert.ok(typeof r.message === "string" && r.message.length > 0);
  } finally {
    restoreFetch();
  }
});

await asyncTest("lookupInfo: a response with no usable 'reason' string also degrades to offline", async () => {
  stubFetch(async () => jsonResponse({ nonsense: true }));
  try {
    const r = await lookupInfo("loras", "info-e.safetensors");
    assert.equal(r.reason, "offline");
    assert.equal(r.offline_reason, "unreadable");
  } finally {
    restoreFetch();
  }
});

await asyncTest("forgetInfo: posts {kind, name}, invalidates the client cache, and returns the route's reply", async () => {
  const kind = "loras";
  const name = "info-forget.safetensors";
  stubFetch(async () => jsonResponse({ reason: "found", offline_reason: null, message: "", data: {} }));
  try {
    await lookupInfo(kind, name);
    assert.ok(cachedInfo(kind, name));
  } finally {
    restoreFetch();
  }

  let lastBody = null;
  stubFetch(async (url, opts) => {
    lastBody = JSON.parse(opts.body);
    return jsonResponse({ reason: "ok", deleted: true });
  });
  try {
    const result = await forgetInfo(kind, name);
    assert.equal(lastBody.kind, kind);
    assert.equal(lastBody.name, name);
    assert.equal(result.deleted, true);
    assert.equal(cachedInfo(kind, name), null); // the cache is gone too
  } finally {
    restoreFetch();
  }
});

await asyncTest("forgetInfo: a missing kind/name never calls fetch", async () => {
  let calls = 0;
  stubFetch(async () => {
    calls += 1;
    return jsonResponse({ reason: "ok", deleted: false });
  });
  try {
    const r = await forgetInfo(null, "x.safetensors");
    assert.equal(r.reason, "invalid_kind");
    assert.equal(calls, 0);
  } finally {
    restoreFetch();
  }
});

test("cachedInfo/cachedCategoryTag: null for anything never looked up -- and NEVER trigger a fetch themselves", () => {
  let calls = 0;
  stubFetch(async () => {
    calls += 1;
    return jsonResponse({ reason: "found", data: {} });
  });
  try {
    assert.equal(cachedInfo("loras", "never-looked-up.safetensors"), null);
    assert.equal(cachedCategoryTag("loras", "never-looked-up.safetensors"), null);
    assert.equal(calls, 0);
  } finally {
    restoreFetch();
  }
});

await asyncTest("cachedCategoryTag: null when the cached result isn't a 'found' one, or carries no usable tags", async () => {
  const kind = "loras";
  stubFetch(async () => jsonResponse({ reason: "notfound", offline_reason: null, message: "", data: null }));
  try {
    await lookupInfo(kind, "no-tags-a.safetensors");
    assert.equal(cachedCategoryTag(kind, "no-tags-a.safetensors"), null);
  } finally {
    restoreFetch();
  }

  stubFetch(async () => jsonResponse({ reason: "found", offline_reason: null, message: "", data: { tags: ["", "  ", 42] } }));
  try {
    await lookupInfo(kind, "no-tags-b.safetensors");
    assert.equal(cachedCategoryTag(kind, "no-tags-b.safetensors"), null); // no USABLE string tag
  } finally {
    restoreFetch();
  }
});

// =========================================================================
// thumbUrl
// =========================================================================

test("thumbUrl: builds the query string with both params encoded", () => {
  assert.equal(
    thumbUrl("loras", "detail/skin xl.safetensors"),
    "/wtn/model_browser/thumb?kind=loras&name=detail%2Fskin%20xl.safetensors",
  );
});

test("thumbUrl: null for a missing kind or name", () => {
  assert.equal(thumbUrl(null, "a.safetensors"), null);
  assert.equal(thumbUrl("loras", null), null);
  assert.equal(thumbUrl("", ""), null);
});

// =========================================================================
// searchModels -- §7c-iv replaced the boolean `nsfw` request parameter with
// the numeric `level` (Civitai's own bitmask value).
// =========================================================================

await asyncTest("searchModels: sends `level` (not `nsfw`) as a plain numeric string, always -- never conditionally", async () => {
  let capturedUrl = null;
  stubFetch(async (url) => {
    capturedUrl = String(url);
    return jsonResponse({ reason: "ok", message: "", results: [], next_cursor: null, public_only: false });
  });
  try {
    await searchModels("loras", { level: 8 });
    const params = new URL(capturedUrl, "http://x").searchParams;
    assert.equal(params.get("level"), "8");
    assert.equal(params.get("nsfw"), null, "the old boolean parameter must never be sent");
  } finally {
    restoreFetch();
  }
});

await asyncTest("searchModels: defaults to level=1 (PG) when omitted, and degrades a garbage level to 1 rather than sending NaN", async () => {
  const captured = [];
  stubFetch(async (url) => {
    captured.push(String(url));
    return jsonResponse({ reason: "ok", message: "", results: [], next_cursor: null, public_only: false });
  });
  try {
    await searchModels("loras", {});
    await searchModels("loras", { level: NaN });
    await searchModels("loras", { level: "not-a-number" });
    for (const url of captured) {
      assert.equal(new URL(url, "http://x").searchParams.get("level"), "1");
    }
  } finally {
    restoreFetch();
  }
});

// =========================================================================
// searchUnscoped -- M2b's toolbar modal (no `kind` lock, multi-value
// `baseModels`/`modelTypes`).
// =========================================================================

await asyncTest("searchUnscoped: never sends a `kind` param at all -- its absence is the 'search every type' signal", async () => {
  let capturedUrl = null;
  stubFetch(async (url) => {
    capturedUrl = String(url);
    return jsonResponse({ reason: "ok", message: "", results: [], next_cursor: null, public_only: false });
  });
  try {
    await searchUnscoped({ query: "skin" });
    const params = new URL(capturedUrl, "http://x").searchParams;
    assert.equal(params.get("kind"), null);
    assert.equal(params.get("query"), "skin");
    assert.equal(params.get("level"), "1", "defaults to PG like searchModels");
  } finally {
    restoreFetch();
  }
});

await asyncTest("searchUnscoped: sends baseModels/modelTypes as REPEATED base_model/types params -- never comma-joined, never an invented plural key", async () => {
  // Pins the ACTUAL encoded query string, not just a parsed `.get()` read --
  // a comma-joined single value would ALSO satisfy a `.get()`-based
  // assertion for a one-element list, which is exactly how the M2b
  // wire-contract bug (2026-07-31) got through: each side was tested
  // against its own idea of the wire format, never the real one.
  const captured = [];
  stubFetch(async (url) => {
    captured.push(String(url));
    return jsonResponse({ reason: "ok", message: "", results: [], next_cursor: null, public_only: false });
  });
  try {
    await searchUnscoped({ baseModels: ["SDXL 1.0", "Pony"], modelTypes: ["LORA", "Checkpoint"] });
    const rawQuery0 = captured[0].split("?")[1];
    // The exact encoded pairs `api.py`'s `_search_query_to_payload` reads
    // with `getall` -- one repeated `base_model=`/`types=` pair per value.
    assert.ok(
      rawQuery0.includes("base_model=SDXL+1.0&base_model=Pony"),
      `expected repeated base_model= pairs in the raw query string, got: ${rawQuery0}`,
    );
    assert.ok(
      rawQuery0.includes("types=LORA&types=Checkpoint"),
      `expected repeated types= pairs in the raw query string, got: ${rawQuery0}`,
    );
    const p0 = new URL(captured[0], "http://x").searchParams;
    assert.deepEqual(p0.getAll("base_model"), ["SDXL 1.0", "Pony"], "the SAME singular key searchModels sends for its own single value -- never an invented `base_models` plural");
    assert.deepEqual(p0.getAll("types"), ["LORA", "Checkpoint"]);
    assert.equal(p0.get("base_models"), null, "the old comma-joined plural key must never be sent");

    await searchUnscoped({});
    const p1 = new URL(captured[1], "http://x").searchParams;
    assert.deepEqual(p1.getAll("base_model"), [], "an empty filter is omitted, never sent as an empty string");
    assert.deepEqual(p1.getAll("types"), []);
  } finally {
    restoreFetch();
  }
});

await asyncTest("searchUnscoped: a transport failure degrades to a well-shaped offline response, never rejects", async () => {
  stubFetch(async () => {
    throw new Error("network down");
  });
  try {
    const r = await searchUnscoped({ query: "x" });
    assert.equal(r.reason, "offline");
    assert.deepEqual(r.results, []);
    assert.equal(r.next_cursor, null);
    assert.equal(r.public_only, true);
  } finally {
    restoreFetch();
  }
});

await asyncTest("searchUnscoped: an unreadable reply also degrades to offline rather than throwing", async () => {
  stubFetch(async () => jsonResponse({ garbage: true }));
  try {
    const r = await searchUnscoped({});
    assert.equal(r.reason, "offline");
  } finally {
    restoreFetch();
  }
});

// =========================================================================
// startDownload -- the sidecar-seeding fields (task brief: "the whole
// sidecar feature is dead code today", `civitai_meta`/`preview_url`).
// =========================================================================

await asyncTest("startDownload: sends civitai_meta and preview_url on the wire when both are supplied", async () => {
  let capturedBody = null;
  stubFetch(async (url, opts) => {
    capturedBody = JSON.parse(opts.body);
    return jsonResponse({ reason: "started", message: "", job_id: "abc" });
  });
  try {
    const civitaiMeta = { model_id: 1, version_id: 2, name: "N", type: "LORA", base_model: "SDXL", tags: ["character"], triggers: ["tw"] };
    await startDownload({
      kind: "loras", subfolder: "", filename: "a.safetensors", downloadUrl: "https://civitai.com/api/download/models/2", sizeKb: 100,
      civitaiMeta, previewUrl: "https://image.civitai.com/pg.jpg",
    });
    assert.deepEqual(capturedBody.civitai_meta, civitaiMeta);
    assert.equal(capturedBody.preview_url, "https://image.civitai.com/pg.jpg");
  } finally {
    restoreFetch();
  }
});

await asyncTest("startDownload: omits civitai_meta/preview_url entirely when not supplied -- never sends a null/undefined placeholder", async () => {
  let capturedBody = null;
  stubFetch(async (url, opts) => {
    capturedBody = JSON.parse(opts.body);
    return jsonResponse({ reason: "started", message: "", job_id: "abc" });
  });
  try {
    await startDownload({ kind: "loras", subfolder: "", filename: "a.safetensors", downloadUrl: "https://civitai.com/api/download/models/2", sizeKb: 100 });
    assert.equal("civitai_meta" in capturedBody, false, "must OMIT the key, not send civitai_meta: null");
    assert.equal("preview_url" in capturedBody, false, "must OMIT the key when nothing passed the level -- the backend then saves no preview (specified behaviour, not a failure)");
  } finally {
    restoreFetch();
  }
});

await asyncTest("startDownload: a garbage civitaiMeta/previewUrl is dropped rather than sent as-is", async () => {
  let capturedBody = null;
  stubFetch(async (url, opts) => {
    capturedBody = JSON.parse(opts.body);
    return jsonResponse({ reason: "started", message: "", job_id: "abc" });
  });
  try {
    await startDownload({
      kind: "loras", subfolder: "", filename: "a.safetensors", downloadUrl: "https://civitai.com/api/download/models/2", sizeKb: 100,
      civitaiMeta: "not-an-object", previewUrl: "",
    });
    assert.equal("civitai_meta" in capturedBody, false);
    assert.equal("preview_url" in capturedBody, false);
  } finally {
    restoreFetch();
  }
});

// =========================================================================
// deleteModel -- POST /wtn/model_browser/delete ("Remove an installed
// model", docs/TODO.md).
// =========================================================================

await asyncTest("deleteModel: posts {kind, name}, returns the route's own {reason, message, removed}", async () => {
  let capturedUrl = null;
  let capturedBody = null;
  stubFetch(async (url, opts) => {
    capturedUrl = String(url);
    capturedBody = JSON.parse(opts.body);
    return jsonResponse({ reason: "ok", message: "", removed: ["model", "sidecar"] });
  });
  try {
    const resp = await deleteModel("loras", "gone.safetensors");
    assert.equal(capturedUrl, "/wtn/model_browser/delete");
    assert.deepEqual(capturedBody, { kind: "loras", name: "gone.safetensors" });
    assert.equal(resp.reason, "ok");
    assert.deepEqual(resp.removed, ["model", "sidecar"]);
  } finally {
    restoreFetch();
  }
});

await asyncTest("deleteModel: a missing kind/name never reaches the network -- resolves to invalid_kind locally", async () => {
  let fetchCalls = 0;
  stubFetch(async () => {
    fetchCalls += 1;
    return jsonResponse({ reason: "ok", removed: [] });
  });
  try {
    const resp1 = await deleteModel("", "a.safetensors");
    const resp2 = await deleteModel("loras", "");
    assert.equal(resp1.reason, "invalid_kind");
    assert.equal(resp2.reason, "invalid_kind");
    assert.equal(fetchCalls, 0);
  } finally {
    restoreFetch();
  }
});

await asyncTest("deleteModel: a transport failure degrades to reason 'offline', never throws", async () => {
  stubFetch(async () => {
    throw new Error("network down");
  });
  try {
    const resp = await deleteModel("loras", "a.safetensors");
    assert.equal(resp.reason, "offline");
    assert.match(resp.message, /network down/);
    assert.deepEqual(resp.removed, []);
  } finally {
    restoreFetch();
  }
});

await asyncTest("deleteModel: an unreadable reply (no usable 'reason') degrades to 'offline' rather than throwing", async () => {
  stubFetch(async () => ({ json: async () => ({ garbage: true }) }));
  try {
    const resp = await deleteModel("loras", "a.safetensors");
    assert.equal(resp.reason, "offline");
  } finally {
    restoreFetch();
  }
});

await asyncTest("deleteModel: surfaces write_error/not_found unchanged", async () => {
  stubFetch(async () => jsonResponse({ reason: "write_error", message: "permission denied", removed: [] }));
  try {
    const resp = await deleteModel("loras", "a.safetensors");
    assert.equal(resp.reason, "write_error");
    assert.match(resp.message, /permission denied/);
  } finally {
    restoreFetch();
  }
});

// =========================================================================
// savePreview -- POST /wtn/model_browser/save_preview (the ⓘ backfill's own
// missing half, docs/lora-loader-design.md §7c-iv).
// =========================================================================

await asyncTest("savePreview: posts {kind, name, preview_url}, returns the route's own {reason, saved, detail, path}", async () => {
  let capturedUrl = null;
  let capturedBody = null;
  stubFetch(async (url, opts) => {
    capturedUrl = String(url);
    capturedBody = JSON.parse(opts.body);
    return jsonResponse({ reason: "ok", message: "", saved: true, detail: null, path: "/models/loras/a.preview.jpeg" });
  });
  try {
    const resp = await savePreview("loras", "a.safetensors", "https://image.civitai.com/pg.jpg");
    assert.equal(capturedUrl, "/wtn/model_browser/save_preview");
    assert.deepEqual(capturedBody, { kind: "loras", name: "a.safetensors", preview_url: "https://image.civitai.com/pg.jpg" });
    assert.equal(resp.reason, "ok");
    assert.equal(resp.saved, true);
  } finally {
    restoreFetch();
  }
});

await asyncTest("savePreview: a no-op ('already_present'/'no_url'/'fetch_failed') is reason 'ok', saved: false -- never surfaced as an error", async () => {
  stubFetch(async () => jsonResponse({ reason: "ok", message: "", saved: false, detail: "already_present", path: null }));
  try {
    const resp = await savePreview("loras", "a.safetensors", "https://image.civitai.com/pg.jpg");
    assert.equal(resp.reason, "ok");
    assert.equal(resp.saved, false);
    assert.equal(resp.detail, "already_present");
  } finally {
    restoreFetch();
  }
});

await asyncTest("savePreview: a missing kind/name never reaches the network", async () => {
  let fetchCalls = 0;
  stubFetch(async () => {
    fetchCalls += 1;
    return jsonResponse({ reason: "ok", saved: false });
  });
  try {
    const resp = await savePreview("", "a.safetensors", "https://x/y.jpg");
    assert.equal(resp.reason, "invalid_kind");
    assert.equal(fetchCalls, 0);
  } finally {
    restoreFetch();
  }
});

await asyncTest("savePreview: a transport failure degrades to reason 'offline', never throws, and a failure must never disturb the caller", async () => {
  stubFetch(async () => {
    throw new Error("dns failure");
  });
  try {
    const resp = await savePreview("loras", "a.safetensors", "https://x/y.jpg");
    assert.equal(resp.reason, "offline");
    assert.equal(resp.saved, false);
  } finally {
    restoreFetch();
  }
});


test("clampDownloadConcurrency: whole numbers in 1..4; garbage falls back to 1 (the queue)", () => {
  assert.equal(DOWNLOAD_CONCURRENCY_MIN, 1);
  assert.equal(DOWNLOAD_CONCURRENCY_MAX, 4);
  assert.equal(clampDownloadConcurrency(3), 3);
  assert.equal(clampDownloadConcurrency("2"), 2);
  assert.equal(clampDownloadConcurrency(2.6), 3);
  assert.equal(clampDownloadConcurrency(0), 1);
  assert.equal(clampDownloadConcurrency(-5), 1);
  assert.equal(clampDownloadConcurrency(99), 4);
  for (const g of [null, undefined, "x", NaN, {}, Infinity]) {
    assert.equal(clampDownloadConcurrency(g), 1, String(g));
  }
});

await asyncTest("listDownloadJobs: returns the jobs array; a garbage or failed reply degrades to offline + []", async () => {
  try {
    stubFetch(async () => ({ json: async () => ({ jobs: [{ job_id: "a" }] }) }));
    assert.deepEqual(await listDownloadJobs(), { reason: "ok", jobs: [{ job_id: "a" }] });
    stubFetch(async () => ({ json: async () => ({ jobs: "nope" }) }));
    assert.deepEqual(await listDownloadJobs(), { reason: "offline", jobs: [] });
    stubFetch(async () => ({ json: async () => null }));
    assert.deepEqual(await listDownloadJobs(), { reason: "offline", jobs: [] });
    stubFetch(async () => { throw new Error("down"); });
    assert.deepEqual(await listDownloadJobs(), { reason: "offline", jobs: [] });
  } finally {
    restoreFetch();
  }
});

await asyncTest("setDownloadConcurrency / clearFinishedDownloads: POST the right route+body, never throw", async () => {
  const seen = [];
  try {
    stubFetch(async (url, opts) => {
      seen.push([String(url), opts && opts.method, opts && opts.body]);
      return { json: async () => (String(url).includes("concurrency") ? { max_concurrent: 2 } : { cleared: 3 }) };
    });
    assert.deepEqual(await setDownloadConcurrency(9), { max_concurrent: 2 });
    assert.deepEqual(JSON.parse(seen[0][2]), { n: 4 }, "clamped client-side before sending");
    assert.equal(seen[0][0], "/wtn/model_browser/download/concurrency");
    assert.equal(seen[0][1], "POST");
    assert.deepEqual(await clearFinishedDownloads(), { cleared: 3 });
    assert.equal(seen[1][0], "/wtn/model_browser/download/clear");
    stubFetch(async () => { throw new Error("down"); });
    assert.deepEqual(await setDownloadConcurrency(3), { max_concurrent: 3 });
    assert.deepEqual(await clearFinishedDownloads(), { cleared: 0 });
  } finally {
    restoreFetch();
  }
});

await asyncTest("startDownload: sends `name` only when given", async () => {
  const bodies = [];
  try {
    stubFetch(async (url, opts) => {
      bodies.push(JSON.parse(opts.body));
      return { json: async () => ({ reason: "queued", message: "", job_id: "q" }) };
    });
    const base = { kind: "loras", filename: "a.safetensors", downloadUrl: "https://civitai.com/x" };
    const r = await startDownload({ ...base, name: "Pretty" });
    assert.equal(r.reason, "queued");
    assert.equal(bodies[0].name, "Pretty");
    await startDownload(base);
    assert.ok(!("name" in bodies[1]));
  } finally {
    restoreFetch();
  }
});

await asyncTest("startDownload: rootIndex goes out as root_index (0 included), and is omitted when unset or not an integer", async () => {
  const bodies = [];
  stubFetch(async (url, opts) => {
    bodies.push(JSON.parse(opts.body));
    return jsonResponse({ reason: "started", message: "", job_id: "j" });
  });
  try {
    const base = { kind: "unet", filename: "a.safetensors", downloadUrl: "https://civitai.com/x" };
    await startDownload({ ...base, rootIndex: 1 });
    await startDownload({ ...base, rootIndex: 0 });
    await startDownload(base);
    await startDownload({ ...base, rootIndex: "1" });
    assert.equal(bodies[0].root_index, 1);
    assert.equal(bodies[1].root_index, 0);
    assert.ok(!("root_index" in bodies[2]));
    assert.ok(!("root_index" in bodies[3]));
  } finally {
    restoreFetch();
  }
});

await asyncTest("fetchDestinations: returns the map on success, null on a transport failure or unreadable reply", async () => {
  try {
    stubFetch(async () => jsonResponse({ destinations: { unet: [{ index: 0, path: "/m/unet", label: "unet" }] } }));
    assert.equal((await fetchDestinations()).unet[0].path, "/m/unet");
    stubFetch(async () => jsonResponse({ nope: 1 }));
    assert.equal(await fetchDestinations(), null);
    stubFetch(async () => { throw new Error("down"); });
    assert.equal(await fetchDestinations(), null);
  } finally {
    restoreFetch();
  }
});

await asyncTest("retryDownload: POSTs the job id to /download/retry and returns the server's reply; never throws", async () => {
  const calls = [];
  try {
    stubFetch(async (url, opts) => {
      calls.push({ url: String(url), method: opts.method, body: JSON.parse(opts.body) });
      return jsonResponse({ reason: "queued", message: "", job_id: "j9" });
    });
    const r = await retryDownload("j9");
    assert.deepEqual(r, { reason: "queued", message: "", job_id: "j9" });
    assert.deepEqual(calls, [{ url: "/wtn/model_browser/download/retry", method: "POST", body: { job_id: "j9" } }]);
    assert.equal((await retryDownload("")).reason, "unknown_job");
    assert.equal(calls.length, 1, "no fetch for a missing id");
    stubFetch(async () => { throw new Error("down"); });
    const down = await retryDownload("j9");
    assert.equal(down.reason, "offline");
    assert.equal(down.job_id, null);
    stubFetch(async () => jsonResponse(null));
    assert.equal((await retryDownload("j9")).reason, "offline");
  } finally {
    restoreFetch();
  }
});

await asyncTest("startDownload: sends sha256 only when given", async () => {
  const bodies = [];
  try {
    stubFetch(async (url, opts) => {
      bodies.push(JSON.parse(opts.body));
      return jsonResponse({ reason: "started", message: "", job_id: "j" });
    });
    const base = { kind: "loras", filename: "a.safetensors", downloadUrl: "https://civitai.com/x" };
    await startDownload({ ...base, sha256: "ab".repeat(32) });
    await startDownload(base);
    assert.equal(bodies[0].sha256, "ab".repeat(32));
    assert.ok(!("sha256" in bodies[1]));
  } finally {
    restoreFetch();
  }
});

console.log(`\n${count - failures}/${count} passed`);
if (failures > 0) {
  process.exitCode = 1;
}

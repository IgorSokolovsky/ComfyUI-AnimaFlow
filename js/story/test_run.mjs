/** Tests for run.mjs. Run: node js/story/test_run.mjs */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import {
  Studio, buttonStates, captureCanvas, convertUi, detectFormat, ensureProjectId, historyResult,
  freeText, isOwnEvent, missingNodeTypes, pickPicture, progressText, queueErrorText,
} from "./run.mjs";

const tests = [];
const test = (name, fn) => tests.push([name, fn]);
const tick = () => new Promise((r) => setTimeout(r, 0));
const until = async (check) => {
  for (let i = 0; i < 500; i += 1) {
    if (check()) return;
    await tick();
  }
  throw new Error("timed out");
};

test("format detection", () => {
  assert.equal(detectFormat({ nodes: [] }), "ui");
  assert.equal(detectFormat({ 1: { class_type: "A", inputs: {} } }), "api");
  for (const bad of [null, [], {}, { a: 1 }, { 1: { class_type: "A" }, 2: {} }]) assert.equal(detectFormat(bad), null);
});

test("missing node types: subgraphs, inner nodes and muted nodes", () => {
  const data = {
    nodes: [{ type: "sg-1" }, { type: "Gone", mode: 4 }, { type: "Known" }],
    definitions: { subgraphs: [{ id: "sg-1", nodes: [{ type: "Inner" }, { type: "Known" }] }] },
  };
  assert.deepEqual(missingNodeTypes(data, { Known: 1 }), ["Inner"]);
});

const idle = { hasPictureWorkflow: true, hasVideoWorkflow: true, hasPicture: false, takes: [], running: false };
const summary = (s) => ({
  enabled: Object.keys(s).filter((k) => s[k].enabled),
  primary: Object.keys(s).filter((k) => s[k].primary),
});

test("buttons in each state", () => {
  const states = (extra) => summary(buttonStates({ ...idle, ...extra }));
  assert.deepEqual(states({ hasPictureWorkflow: false, hasVideoWorkflow: false }), { enabled: ["free"], primary: [] });
  assert.deepEqual(states({}), { enabled: ["picture", "free"], primary: ["picture"] });
  assert.deepEqual(states({ freeing: true }), { enabled: ["picture"], primary: ["picture"] });
  assert.deepEqual(states({ hasPicture: true }), { enabled: ["picture", "clip", "free"], primary: ["clip"] });
  assert.deepEqual(states({ hasPicture: true, takes: [{ clip: 1 }] }),
    { enabled: ["picture", "again", "next", "free"], primary: ["next"] });
  assert.deepEqual(states({ hasPicture: true, takes: [{ clip: 1 }, { clip: 2 }] }),
    { enabled: ["picture", "again", "next", "free"], primary: [] });
  assert.deepEqual(states({ takes: [{ clip: 1 }] }), { enabled: ["picture", "free"], primary: ["picture"] });
  assert.deepEqual(states({ hasPicture: true, running: true }), { enabled: ["stop"], primary: [] });
});

test("events are filtered by prompt id", () => {
  assert.ok(isOwnEvent({ prompt_id: "a" }, "a"));
  for (const [detail, id] of [[{ prompt_id: "b" }, "a"], ["5", "a"], [null, "a"], [{}, null]]) {
    assert.ok(!isOwnEvent(detail, id));
  }
});

test("progress and error texts", () => {
  assert.equal(progressText({ value: 3, max: 8 }), "step 3 of 8");
  assert.equal(progressText(null), "");
  const text = queueErrorText({ response: { error: { message: "Bad" }, node_errors: {
    4: { class_type: "UNETLoader", errors: [{ message: "Value not in list", details: "x" }] },
  } } });
  assert.equal(text, "Bad\nUNETLoader: Value not in list (x)");
  assert.equal(queueErrorText(new Error("offline")), "offline");
});

test("history results", () => {
  assert.equal(historyResult(undefined), null);
  assert.equal(historyResult({ status: { status_str: "success" }, outputs: {} }).state, "success");
  assert.equal(historyResult({ status: { status_str: "error", messages: [["execution_interrupted", {}]] } }).state, "interrupted");
  const failed = historyResult({ status: { status_str: "error",
    messages: [["execution_error", { node_type: "KSampler", exception_message: "out of memory" }]] } });
  assert.equal(failed.error, "KSampler: out of memory");
  const images = [{ type: "temp", subfolder: "" }, { type: "output", subfolder: "StoryStudio", filename: "a.png" }];
  assert.equal(pickPicture(images).filename, "a.png");
});

test("a copied node gets a new project id", () => {
  let n = 0;
  const hex = () => String(++n).padStart(8, "0");
  const original = { id: 3, properties: {} };
  assert.equal(ensureProjectId(original, [original], hex), "test-00000001");
  assert.equal(ensureProjectId(original, [original], hex), "test-00000001");
  const copy = { id: 9, properties: { ...original.properties } };
  assert.equal(ensureProjectId(copy, [original, copy], hex), "test-00000002");
  assert.equal(ensureProjectId(original, [original, copy], hex), "test-00000001");
  const elsewhere = { id: 4, properties: { ...original.properties } };
  assert.equal(ensureProjectId(elsewhere, [elsewhere], hex), "test-00000003");
  const early = { id: -1, properties: { story_project: "../bad" } };
  assert.equal(ensureProjectId(early, [], hex), "test-00000004");
  assert.equal(early.properties.story_owner, undefined);
});

function fakeGraphClass(log) {
  return class {
    constructor() { this.id = "new"; this._nodes = []; }
    configure(data) { this.id = data.id; log.configured = data; }
    clear() { log.cleared = true; }
  };
}

test("conversion uses a graph of its own with a fresh id", async () => {
  const log = {};
  const Graph = fakeGraphClass(log);
  const app = {
    createRootGraph: () => new Graph(),
    graphToPrompt: async (g) => ({ output: { 1: { class_type: "A" } }, workflow: { id: g.id } }),
  };
  const data = { id: "open-canvas", nodes: [{ type: "A" }] };
  const result = await convertUi(data, { app, LiteGraph: { registered_node_types: { A: 1 } } });
  assert.ok(result.output[1]);
  assert.notEqual(log.configured.id, "open-canvas");
  assert.equal(data.id, "open-canvas");
  assert.ok(log.cleared);
});

test("conversion failures give the real reason", async () => {
  const log = {};
  const Graph = fakeGraphClass(log);
  const LiteGraph = { registered_node_types: { A: 1 } };
  const make = (graphToPrompt) => ({ createRootGraph: () => new Graph(), graphToPrompt });
  await assert.rejects(convertUi({ nodes: [{ type: "Nope" }] }, { app: make(), LiteGraph }), /not installed: Nope/);
  await assert.rejects(convertUi({ nodes: [] }, { app: make(async () => { throw new Error("boom"); }), LiteGraph }), /boom/);
  assert.ok(log.cleared);
  const wrongGraph = make(async () => ({ output: { 1: { class_type: "A" } }, workflow: { id: "other" } }));
  await assert.rejects(convertUi({ nodes: [] }, { app: wrongGraph, LiteGraph }), /open canvas/);
  const empty = make(async () => ({ output: {}, workflow: {} }));
  await assert.rejects(convertUi({ nodes: [] }, { app: empty, LiteGraph }), /could not be converted/);
});

const reply = (body, status = 200) => ({ ok: status < 400, status, json: async () => body });

function fakeComfy() {
  const listeners = new Map();
  const set = (name) => listeners.get(name) || listeners.set(name, new Set()).get(name);
  const comfy = {
    free: async () => reply({ state: "done", vram_freed: 0, ram_freed: 0 }),
    calls: [], takes: [], history: {}, queue: { queue_running: [], queue_pending: [] }, interrupted: [],
    addEventListener: (name, fn) => set(name).add(fn),
    removeEventListener: (name, fn) => set(name).delete(fn),
    emit: (name, detail) => set(name).forEach((fn) => fn({ detail })),
    listeners,
    async fetchApi(path, options = {}) {
      comfy.calls.push([path, options]);
      if (path === "/wtn/story/free") return comfy.free();
      if (path === "/wtn/story/takes") return reply({ takes: comfy.takes });
      if (path === "/wtn/story/fill") return reply({ prompt: { 1: {} }, notes: ["ok"] });
      if (path === "/wtn/story/picture") return reply({ name: "storystudio-test-1.png" });
      if (path === "/queue") return reply(options.method === "POST" ? {} : comfy.queue);
      if (path.startsWith("/history/")) return reply(comfy.history);
      return reply({}, 404);
    },
    async queuePrompt() { return { prompt_id: "p1" }; },
    async interrupt(id) { comfy.interrupted.push(id); },
  };
  return comfy;
}

async function makeStudio(comfy, properties = {}) {
  const node = { id: 1, properties };
  const studio = new Studio(node, { api: comfy, app: {}, LiteGraph: () => ({}), siblings: () => [node],
    wait: () => new Promise((r) => setTimeout(r, 5)), pollMs: 5 });
  await studio.choose("picture", "file", "p.json", async () => ({ 1: { class_type: "A", inputs: {} } }));
  return studio;
}

const queued = (studio) => until(() => studio.run?.promptId);

test("a picture run ignores other prompts and ends on its own success", async () => {
  const comfy = fakeComfy();
  const studio = await makeStudio(comfy);
  studio.makePicture();
  await queued(studio);
  comfy.queue.queue_running = [[0, "p1"]];
  comfy.emit("progress", { prompt_id: "other", value: 1, max: 2 });
  comfy.emit("execution_error", { prompt_id: "other", node_type: "X" });
  assert.equal(studio.run.progress, null);
  comfy.emit("progress", { prompt_id: "p1", value: 1, max: 8 });
  assert.equal(studio.run.progress.value, 1);
  comfy.history = { p1: { status: { status_str: "success" }, outputs: { 9: { images: [
    { type: "output", subfolder: "StoryStudio", filename: "test_1.png" }] } } } };
  comfy.emit("execution_success", { prompt_id: "p1" });
  await until(() => !studio.run);
  assert.equal(studio.error, "");
  assert.equal(studio.picture.name, "storystudio-test-1.png");
  const post = comfy.calls.find(([p]) => p === "/wtn/story/fill")[1];
  assert.equal(post.headers["X-Story-Studio"], "1");
  studio.destroy();
  // Only the page-wide last-run listener stays.
  assert.equal([...comfy.listeners.values()].reduce((n, set) => n + set.size, 0), 1);
});

test("a missed event is found in the history", async () => {
  const comfy = fakeComfy();
  const studio = await makeStudio(comfy);
  comfy.history = { p1: { status: { status_str: "error",
    messages: [["execution_error", { node_type: "VAEDecode", exception_message: "bad" }]] } } };
  await studio.makePicture();
  await until(() => !studio.run);
  assert.equal(studio.error, "VAEDecode: bad");
  studio.destroy();
});

test("a run that disappears from the queue does not stay running", async () => {
  const comfy = fakeComfy();
  const studio = await makeStudio(comfy);
  await studio.makePicture();
  await until(() => !studio.run);
  assert.match(studio.error, /no longer has this run/);
  studio.destroy();
});

test("stop removes a waiting run and never interrupts another one", async () => {
  const comfy = fakeComfy();
  const studio = await makeStudio(comfy);
  comfy.queue = { queue_running: [[0, "someone-else"]], queue_pending: [[1, "p1"]] };
  studio.makePicture();
  await queued(studio);
  comfy.queue = { queue_running: [[0, "someone-else"]], queue_pending: [] };
  await studio.stop();
  assert.equal(studio.run, null);
  assert.equal(studio.status, "Stopped.");
  assert.deepEqual(comfy.interrupted, []);
  comfy.queue = { queue_running: [[0, "p1"]], queue_pending: [] };
  studio.makePicture();
  await queued(studio);
  await studio.stop();
  assert.deepEqual(comfy.interrupted, ["p1"]);
  comfy.emit("execution_interrupted", { prompt_id: "p1" });
  assert.equal(studio.run, null);
  studio.destroy();
});

test("after a reload the takes show and nothing is running", async () => {
  const comfy = fakeComfy();
  comfy.takes = [{ clip: 1, take: 2, filename: "clip_1_take_2.mp4", subfolder: "story_studio/x" }];
  const studio = await makeStudio(comfy, { story_video_workflow: { source: "file", name: "v.json" } });
  await until(() => studio.takes.length);
  assert.equal(studio.run, null);
  assert.match(studio.workflowLabel("video"), /choose again/);
  studio.destroy();
});

test("a canvas capture applies to nodes, and a later choice wins", async () => {
  const comfy = fakeComfy();
  const studio = await makeStudio(comfy);
  await captureCanvas("video", { graphToPrompt: async () => ({ output: { 1: {} }, workflow: {} }) }, "My video");
  assert.equal(studio.ref("video").source, "canvas");
  assert.equal((await studio.resolve("video")).how, "open canvas");
  await studio.chooseSaved("video", "a.json");
  studio.adoptCapture();
  assert.equal(studio.ref("video").source, "saved");
  studio.destroy();
});

test("a canvas capture clears the earlier error", async () => {
  const comfy = fakeComfy();
  const studio = await makeStudio(comfy);
  await studio.choose("video", "file", "v.json", async () => ({ nope: 1 }));
  assert.match(studio.error, /not a ComfyUI workflow/);
  await captureCanvas("video", { graphToPrompt: async () => ({ output: { 1: {} }, workflow: {} }) }, "My video");
  assert.equal(studio.error, "");
  assert.equal(studio.workflowLabel("video"), "My video");
  assert.ok(studio.hasWorkflow("video"));
  studio.destroy();
});

test("a failed choice cannot be run, but a failure at run time can be retried", async () => {
  const comfy = fakeComfy();
  const studio = await makeStudio(comfy);
  await studio.choose("picture", "file", "bad.json", async () => { throw new Error("unreadable"); });
  assert.equal(studio.hasWorkflow("picture"), false);
  assert.equal(studio.workflowLabel("picture"), "bad.json (cannot be used)");
  assert.equal(studio.buttons().picture.enabled, false);
  assert.equal(studio.buttons().picture.primary, false);

  comfy.getUserData = async () => ({ status: 200, json: async () => ({ 1: { class_type: "A", inputs: {} } }) });
  await studio.chooseSaved("picture", "a.json");
  assert.equal(studio.buttons().picture.enabled, true);

  comfy.getUserData = async () => ({ status: 500 });
  await studio.makePicture();
  assert.match(studio.error, /could not be read/);
  assert.equal(studio.hasWorkflow("picture"), true);
  assert.equal(studio.workflowLabel("picture"), "a.json");
  assert.equal(studio.buttons().picture.enabled, true);
  studio.destroy();
});

const DONE = { p: { status: { status_str: "success" }, outputs: {} } };

/** A studio with two saved workflows whose runs finish by themselves. */
async function makeRunner(comfy) {
  let next = 0;
  comfy.getUserData = async () => ({ status: 200, json: async () => ({ 1: { class_type: "A", inputs: {} } }) });
  comfy.queuePrompt = async () => ({ prompt_id: `q${++next}` });
  const studio = await makeStudio(comfy, { story_picture: { name: "a.png", filename: "a.png", subfolder: "" } });
  await studio.chooseSaved("picture", "p.json");
  await studio.chooseSaved("video", "v.json");
  return studio;
}

async function runOnce(comfy, studio, make) {
  const before = comfy.calls.filter(([p]) => p === "/wtn/story/free").length;
  await make();
  if (studio.run) {
    comfy.emit("execution_start", { prompt_id: studio.run.promptId });
    comfy.emit("execution_interrupted", { prompt_id: studio.run.promptId });
  }
  return comfy.calls.filter(([p]) => p === "/wtn/story/free").length - before;
}

test("memory is freed only when another workflow ran last", async () => {
  const comfy = fakeComfy();
  const studio = await makeRunner(comfy);
  assert.equal(await runOnce(comfy, studio, () => studio.makePicture()), 1);
  assert.equal(await runOnce(comfy, studio, () => studio.makeClip(1)), 1);
  assert.equal(await runOnce(comfy, studio, () => studio.makeClip(1)), 0);
  comfy.emit("execution_start", { prompt_id: "from-the-canvas" });
  assert.equal(await runOnce(comfy, studio, () => studio.makeClip(1)), 1);
  studio.destroy();
});

test("our own early start event does not count as another run", async () => {
  const comfy = fakeComfy();
  const studio = await makeRunner(comfy);
  let id = 0;
  comfy.queuePrompt = async () => {
    id += 1;
    comfy.emit("execution_start", { prompt_id: `e${id}` });
    return { prompt_id: `e${id}` };
  };
  assert.equal(await runOnce(comfy, studio, () => studio.makeClip(1)), 1);
  assert.equal(await runOnce(comfy, studio, () => studio.makeClip(1)), 0);
  comfy.queuePrompt = async () => {
    comfy.emit("execution_start", { prompt_id: "someone-else" });
    return { prompt_id: "mine" };
  };
  await runOnce(comfy, studio, () => studio.makeClip(1));
  assert.equal(studio.tracker.key, null);
  studio.destroy();
});

test("a run still starts when freeing fails or times out", async () => {
  for (const free of [async () => reply({ error: "broken" }, 400), async () => reply({ state: "timeout" })]) {
    const comfy = fakeComfy();
    const studio = await makeRunner(comfy);
    comfy.free = free;
    await studio.makePicture();
    assert.ok(studio.run.promptId);
    assert.match(studio.lines.join("\n"), /Could not free memory: broken|timed out/);
    studio.destroy();
  }
});

test("stop during freeing cancels the run", async () => {
  const comfy = fakeComfy();
  const studio = await makeRunner(comfy);
  let release;
  comfy.free = () => new Promise((r) => { release = r; });
  let queuedCount = 0;
  comfy.queuePrompt = async () => ({ prompt_id: `s${++queuedCount}` });
  const running = studio.makePicture();
  await until(() => release);
  assert.equal(studio.status, "Freeing memory...");
  await studio.stop();
  release(reply({ state: "done", vram_freed: 0, ram_freed: 0 }));
  await running;
  assert.equal(queuedCount, 0);
  assert.equal(studio.run, null);
  assert.equal(studio.status, "Stopped.");
  studio.destroy();
});

test("the Free memory button and its texts", async () => {
  const GB = 1024 ** 3;
  assert.equal(freeText({ state: "done", vram_freed: 13.2 * GB, ram_freed: 9.8 * GB }),
    "Freed 13.2 GB of GPU memory and 9.8 GB of RAM.");
  assert.equal(freeText({ state: "done", vram_freed: 1000, ram_freed: 0 }), "Memory was already free.");
  assert.equal(freeText({ state: "after_run" }), "Memory will be freed when the current run ends.");
  const comfy = fakeComfy();
  const studio = await makeRunner(comfy);
  studio.tracker.key = "something";
  const freeing = studio.freeMemory();
  assert.equal(studio.buttons().free.enabled, false);
  await freeing;
  assert.equal(studio.status, "Memory was already free.");
  assert.equal(studio.tracker.key, null);
  assert.equal(studio.buttons().free.enabled, true);
  assert.equal(comfy.calls.at(-1)[1].body, "{}");
  studio.destroy();
});

test("index.js stays small and loads the rest only when needed", () => {
  const source = readFileSync(new URL("./index.js", import.meta.url), "utf8");
  assert.ok(Buffer.byteLength(source) < 3072);
  assert.deepEqual(source.match(/^import .*$/gm), ['import { app } from "/scripts/app.js";']);
});

let failed = 0;
for (const [name, fn] of tests) {
  try {
    await fn();
    console.log(`ok - ${name}`);
  } catch (error) {
    failed += 1;
    console.error(`FAIL - ${name}\n${error.stack}`);
  }
}
console.log(`\n${tests.length - failed}/${tests.length} tests passed`);
process.exit(failed ? 1 : 0);

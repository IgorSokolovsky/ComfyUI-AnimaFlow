/** The finished film: next step, counts, the upscale graph, the join's life, uploads and silencing. */
import assert from "node:assert/strict";

const fired = {};
const target = (more = {}) => ({ ...more, addEventListener: (name, fn) => (fired[name] ||= []).push(fn), removeEventListener() {} });
const node = () => ({ hidden: false, contains: () => false, focus() {}, querySelector: () => node(), querySelectorAll: () => [] });
const stored = new Map();
globalThis.window = target();
globalThis.document = target({ activeElement: null, hidden: false });
globalThis.sessionStorage = { getItem: (k) => stored.get(k) ?? null, setItem: (k, v) => stored.set(k, v), removeItem: (k) => stored.delete(k) };

const { connect } = await import("./api.mjs");
const { connectComfy } = await import("./runner.mjs");
const { J, forgetJoin, openJoin, startJoin, stopJoin } = await import("./join.mjs");
const { M, enqueue, stopAll } = await import("./make.mjs");
const { NEEDS, defaults, upscaleGraph } = await import("./upscale.mjs");
const { counts, leftOutText, srtName } = await import("./finish.mjs");
const { joinStep } = await import("./bar.mjs");
const { upload } = await import("./music.mjs");
const { finishOf, newClip } = await import("./film.mjs");
const { S, close } = await import("./store.mjs");
const { host, hushers } = await import("./host.mjs");
const app = await import("./app.mjs");

// ---- next step, counts and the sentence about what is left out ----
assert.equal(joinStep({ total: 3, approved: 3 }), "Join the film");
for (const no of [{ total: 3, approved: 2 }, { total: 0, approved: 0 }, { total: 1, approved: 1, joined: true }, { total: 1, approved: 1, joining: true }, { total: 1, approved: 1, open: true }]) assert.equal(joinStep(no), "");
{
  const clip = (id, approved) => ({ ...newClip(), id, approved });
  const film = { scenes: [{ episode: "a", clips: [clip("1", "t1"), clip("2", "")] }, { episode: "b", clips: [clip("3", "t3")] }] };
  const list = [{ id: "t1", clip: "1", n: 1 }, { id: "t3", clip: "3", n: 1 }];
  assert.deepEqual(counts(film, "", list), { total: 3, approved: 2, first: "2" });
  assert.deepEqual(counts(film, "b", list), { total: 1, approved: 1, first: null });
  assert.equal(leftOutText(counts(film, "", list)), "2 of 3 clips are approved. The other 1 is left out.");
  assert.equal(leftOutText({ total: 14, approved: 12 }), "12 of 14 clips are approved. The other 2 are left out.");
  assert.equal(leftOutText({ total: 2, approved: 2 }), "All 2 clips are approved.");
  assert.equal(leftOutText({ total: 2, approved: 0 }), "No clip is approved yet.");
}
assert.equal(finishOf({}).volume, 50);
assert.equal(finishOf({ finish: { volume: 0 } }).volume, 0);
assert.equal(srtName({ name: "a_1.mp4", srt: true }), "a_1.srt");
assert.equal(srtName({ name: "a_1.mp4", srt: "a_1.srt" }), "a_1.srt");
assert.equal(srtName({ name: "a_1.mp4", srt: false }), "");

// ---- the upscale graph ----
const info = {
  LoadVideo: { input: { required: { file: [["x.mp4"], {}] } } },
  "easy rtxVideoSuperResolution": { input: { required: {
    video: ["VIDEO", {}],
    resize_type: ["COMFY_DYNAMICCOMBO_V3", { options: [
      { key: "scale by multiplier", inputs: { required: { scale: ["FLOAT", { default: 2 }] } } },
      { key: "target dimensions", inputs: { required: { width: ["INT", { default: 1920 }] } } }] }],
    quality: ["COMBO", { options: ["LOW", "ULTRA"], default: "ULTRA" }],
    codec: [["h264", "hevc"]], preset: ["COMBO", { options: ["P1", "P7"], default: "P7" }],
    preserve_audio: ["BOOLEAN", { default: true }] }, optional: { newer: ["STRING", {}], image: ["IMAGE", {}] } } },
  SaveVideo: { input: { required: { video: ["VIDEO"], filename_prefix: ["STRING", { default: "video/ComfyUI" }], format: [["auto", "mp4"], { default: "auto" }] } } },
};
{
  const graph = upscaleGraph(info, { name: "Film_1.mp4", subfolder: "story_studio/f/film" }, "f");
  assert.deepEqual(graph[1], { class_type: "LoadVideo", inputs: { file: "story_studio/f/film/Film_1.mp4 [output]" } });
  assert.deepEqual(graph[2].inputs, { video: ["1", 0], resize_type: "scale by multiplier", "resize_type.scale": 2, quality: "ULTRA", codec: "h264", preset: "P7", preserve_audio: true, newer: "" });
  assert.deepEqual(graph[3].inputs, { video: ["2", 0], filename_prefix: "story_studio/f/film/Film_1_2x", format: "auto" });
  assert.deepEqual(defaults({ required: { n: ["INT", {}], mode: ["COMFY_DYNAMICCOMBO_V3", { default: "b", options: [{ key: "a", inputs: {} }, { key: "b", inputs: { optional: { x: [["1", "2"]] } } }] }] } }), { mode: "b", "mode.x": "1" });
  assert.throws(() => upscaleGraph({ ...info, "easy rtxVideoSuperResolution": undefined }, { name: "a.mp4", subfolder: "s" }, "f"), { message: NEEDS });
}

// ---- the server and ComfyUI ----
let log, answers, listeners = {};
const reply = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const file = { name: "Film_1.mp4", subfolder: "story_studio/f/film", srt: false, seconds: 12, size: 5, width: 10, height: 10, at: 1, upscaled: false };
connect({ apiURL: (p) => p, fetchApi: async (path, init) => {
  const at = path.replace("/wtn/story/kit/", "");
  log.push(init.method + " " + at);
  if (at === "projects/f/films") return reply({ files: [] });
  if (at === "projects/f/film") return reply(answers.start());
  if (at === "projects/f/film/r1" && init.method === "DELETE") { answers.poll = () => ({ state: "stopped" }); return reply({}); }
  if (at === "projects/f/film/r1") { const answer = answers.poll(); return answer.http ? reply(answer.http, 404) : reply(answer); }
  return reply({ revision: 2, checks: {} });
} });
let upload_answer = () => reply({ name: "song.mp3", subfolder: "", type: "input" });
connectComfy({ app: {}, LiteGraph: () => ({}), pollMs: 10, wait: () => new Promise((done) => { setTimeout(done, 5); }), api: {
  apiURL: (p) => p,
  addEventListener: (name, fn) => (listeners[name] ||= new Set()).add(fn), removeEventListener: (name, fn) => listeners[name]?.delete(fn),
  interrupt: async () => {},
  queuePrompt: async (number, data) => {
    log.push("queue " + data.output[3].class_type);
    setTimeout(() => { for (const fn of [...(listeners.execution_success || [])]) fn({ detail: { prompt_id: "u" } }); }, 2);
    return { prompt_id: "u" };
  },
  fetchApi: async (path) => {
    if (path === "/upload/image") return upload_answer();
    if (path.startsWith("/object_info/")) { const type = decodeURIComponent(path.slice(13)); return reply(answers.missing === type ? {} : { [type]: info[type] }); }
    if (path === "/wtn/story/free") { log.push("free"); return reply({ state: "done", vram_freed: 0, ram_freed: 0 }); }
    return reply({});
  },
} });

const until = async (check, what) => {
  for (let i = 0; i < 400; i += 1) {
    if (check()) return;
    await new Promise((done) => { setTimeout(done, 5); });
  }
  throw new Error("timed out: " + what);
};
function reset() {
  stopAll();
  forgetJoin();
  stored.clear();
  log = [];
  answers = { start: () => ({ run: "r1", clips: 2, left_out: 1 }), poll: () => ({ state: "done", file, notes: ["A note."] }) };
  Object.assign(S, { id: "f", readOnly: false, film: { episodes: [], scenes: [], characters: [], places: [], objects: [] } });
}

// A join from start to end, and the upscale after it.
reset();
S.film.finish = { upscale: true };
openJoin("f");
await startJoin();
await until(() => !M.jobs.length && M.upscaled, "upscaled");
assert.equal(J.text, "Joined 2 clips, 1 left out.");
assert.deepEqual(J.notes, ["A note."]);
assert.ok(log.includes("queue SaveVideo") && log.indexOf("free") < log.indexOf("queue SaveVideo"));
assert.equal(M.result, "The film is upscaled.");
assert.equal(stored.size, 0);

// A missing node is said plainly and nothing is queued.
reset();
answers.missing = "easy rtxVideoSuperResolution";
enqueue([{ film: "f", kind: "upscale", id: "Film_1.mp4", name: "the finished film", file }]);
await until(() => !M.jobs.length, "upscale fails");
assert.equal(M.failed.get("f:Film_1.mp4:upscale").reason, NEEDS);
assert.ok(!log.some((line) => line.startsWith("queue")));

// A running join is found again after a reload.
reset();
let state = { state: "working", done: 0.4, text: "Joining clip 1 of 2" };
answers.poll = () => state;
openJoin("f");
startJoin();
await until(() => J.text === "Joining clip 1 of 2", "working");
forgetJoin();
assert.equal(stored.size, 1);
Object.assign(J, { state: "", run: "", text: "" });
openJoin("f");
assert.equal(J.state, "working");
await until(() => J.done === 0.4, "found again");
state = { state: "done", file, notes: [] };
await until(() => !J.state, "done");
assert.equal(J.text, "Joined 2 clips, 1 left out.");

// The server was restarted: the run is gone, and it is not asked about again.
for (const gone of [{ http: { error: "The join was lost. Join again.", code: "run_lost" } }, { state: "failed", code: "run_lost", error: "The join was lost. Join again." }]) {
  reset();
  answers.poll = () => gone;
  openJoin("f");
  await startJoin();
  assert.equal(J.error, "The join was lost. Join again.");
  assert.equal(J.state, "");
  assert.equal(stored.size, 0);
}

// Stop, also before the server has answered with the run.
for (const early of [false, true]) {
  reset();
  answers.poll = () => ({ state: "working", done: 0.1, text: "Working" });
  openJoin("f");
  const joining = startJoin();
  if (early) stopJoin();
  else {
    await until(() => J.state === "working", "working");
    await stopJoin();
  }
  await joining;
  assert.ok(log.includes("DELETE projects/f/film/r1"), "early " + early);
  assert.match(J.text, /^Stopped/);
}

// Blocked by Rule 1: nothing is followed.
reset();
answers.start = () => ({ blocked: { reason: "r", step: "fixed", passages: [] } });
openJoin("f");
await startJoin();
assert.equal(J.blocked.reason, "r");
assert.equal(stored.size, 0);

// A read only film starts nothing.
reset();
S.readOnly = true;
openJoin("f");
await startJoin();
assert.ok(!log.includes("POST projects/f/film"));

// ---- uploads ----
const song = new File(["x"], "song.mp3");
assert.equal(await upload(song), "song.mp3");
await assert.rejects(upload(new File(["x"], "notes.txt")), /audio file/);
for (const answer of [reply({}, 500), reply({}), reply({ name: "a.mp3", subfolder: "sub" })]) {
  upload_answer = () => answer;
  await assert.rejects(upload(song), /ComfyUI/);
}

// ---- nothing keeps sounding: another film, the node removed, the tab hidden ----
let stops = 0;
hushers.add(() => { stops += 1; });
close();
assert.equal(stops, 1, "another film");
host.root = node();
app.startEditor(() => {});
document.hidden = true;
for (const fn of fired.visibilitychange) fn();
assert.equal(stops, 2, "hidden tab");
app.pauseEditor();
assert.equal(stops, 3, "node removed");

console.log("test_finish: ok");
process.exit(0);

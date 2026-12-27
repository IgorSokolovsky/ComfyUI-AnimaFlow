/** Clips and takes: the chosen take, warnings, next step, approving, and a clip job from start to take. */
import assert from "node:assert/strict";

globalThis.document = { activeElement: null };
globalThis.sessionStorage = { getItem: () => "tok", setItem: () => {} };

const { connect } = await import("./api.mjs");
const { connectComfy, projectVideo } = await import("./runner.mjs");
const { M, enqueue, keyOf, statusLine, stopAll } = await import("./make.mjs");
const { W } = await import("./workflows.mjs");
const { S, undoLast, forgetUndo } = await import("./store.mjs");
const { T, approve, approvedCount, carriedOn, chosenTake, clipSpec, clipStep, sceneSpecs, warnings } = await import("./takes.mjs");
const { mark, newClip, timeline } = await import("./film.mjs");
const { createVideos } = await import("./video.mjs");

const clip = (id, more = {}) => ({ ...newClip(), id, prompt: { text: "p " + id, format: "six_section", basis: "", refs: [] }, ...more });
const take = (id, clipId, n, more = {}) => ({ id, clip: clipId, n, seconds: 6, parent: "", at: n, prompt_basis: "b", continuable: true, url_filename: clipId + n + ".mp4", url_subfolder: "story_studio/f", ...more });
const newFilm = () => ({ music: "", characters: [], places: [], objects: [], episodes: [{ id: "e" }], scenes: [
  { id: "s1", clips: [clip("aaaa"), clip("bbbb", { continues: true }), clip("cccc", { continues: true }), clip("dddd")] },
  { id: "s2", clips: [clip("eeee")] }] });

// ---- which take counts, what to warn about, and the next step ----
{
  const film = newFilm();
  const [a, b] = film.scenes[0].clips;
  const list = [take("t2", "aaaa", 2), take("t1", "aaaa", 1)];
  assert.equal(chosenTake(a, list).id, "t2", "else the newest");
  a.approved = "t1";
  assert.equal(chosenTake(a, list).id, "t1", "the approved one");
  a.approved = "gone";
  assert.equal(chosenTake(a, list).id, "t2");
  assert.equal(chosenTake(b, list), null);
  assert.deepEqual(carriedOn(film, "aaaa"), ["bbbb", "cccc"]);
  assert.deepEqual(carriedOn(film, "cccc"), []);

  const all = timeline(film);
  const second = take("u1", "bbbb", 1, { parent: "t2" });
  assert.deepEqual(warnings(all[1], second, { bbbb: { basis: "b" } }, list), []);
  assert.match(warnings(all[1], second, { bbbb: { basis: "other" } }, list)[0], /changed after this take/);
  assert.deepEqual(warnings(all[1], second, { bbbb: { basis: "other", bases: ["other", "b"] } }, list), [], "made with or without the own track");
  assert.match(warnings(all[1], second, { bbbb: { basis: "b", bases: ["x", "y"] } }, list)[0], /changed after this take/);
  assert.deepEqual(warnings(all[1], { ...second, prompt_mark: mark("p bbbb") }, {}, list), []);
  assert.match(warnings(all[1], { ...second, prompt_mark: mark("older text") }, {}, list)[0], /changed after this take was made/);
  assert.match(warnings(all[1], { ...second, parent: "t1" }, {}, list)[0], /no longer the chosen one/);
  assert.match(warnings(all[0], { ...list[0], continuable: false }, {}, list)[0], /can no longer be carried on from/);
  assert.deepEqual(warnings(all[3], take("x", "dddd", 1, { continuable: false }), {}, list), [], "nothing carries on from it");

  assert.deepEqual(sceneSpecs(film, "f", "s1", list).map((spec) => spec.name), ["scene 1, clip 2", "scene 1, clip 3", "scene 1, clip 4"]);
  a.approved = "";
  assert.deepEqual(clipStep(film, {}, list), { label: "Choose your video workflow", action: "setup" });
  assert.equal(clipStep(film, { video: 1 }, list).label, "Make scene 1");
  const every = ["aaaa", "bbbb", "cccc", "dddd", "eeee"].map((id) => take("k" + id, id, 1));
  assert.deepEqual(clipStep(film, { video: 1 }, every), { label: "Approve 5 clips", action: "jump", clip: "aaaa" });
  for (const row of film.scenes.flatMap((scene) => scene.clips)) row.approved = "k" + row.id;
  assert.equal(clipStep(film, { video: 1 }, every), null);
  assert.equal(approvedCount(film, every), 5);
}

// ---- approving moves on, and undo takes it back ----
{
  Object.assign(S, { id: "f", film: newFilm(), readOnly: false, clip: "aaaa" });
  forgetUndo();
  Object.assign(T, { film: "f", loaded: true, list: [take("a1", "aaaa", 1), take("c1", "cccc", 1)] });
  approve("aaaa", "a1");
  assert.equal(S.film.scenes[0].clips[0].approved, "a1");
  assert.equal(S.clip, "cccc", "the next one that waits");
  undoLast();
  assert.equal(S.film.scenes[0].clips[0].approved, "");
  S.readOnly = true;
  approve("aaaa", "a1");
  assert.equal(S.film.scenes[0].clips[0].approved, "");
}

// ---- the server, EasyMedia and ComfyUI ----
let log, listeners = {}, hooks, holdRun, queued, collects;
const reply = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
const hook = async (name) => { await hooks[name]?.(); };
connect({ apiURL: (p) => p, fetchApi: async (path, init) => {
  const at = path.replace("/wtn/story/kit/", "");
  const body = init.body ? JSON.parse(init.body) : null;
  if (at === "projects/f/clips/make") {
    log.push("make " + body.clip);
    await hook("make");
    return hooks.refuse?.(body) ?? reply({ prompt: { 1: {} }, notes: [], run: "run-" + body.clip,
      activate: { project_name: "story-f-a", segment_index: 0, file_path: "easy_media/projects/story-f-a/video_0_2.mp4" },
      remove: [{ project_name: "story-f-a", segment_index: 1, file_path: "easy_media/projects/story-f-a/video_1_1.mp4" }] });
  }
  if (at === "writer/video") { log.push("write"); await hook("write"); return reply({ job: "w" }); }
  if (at === "jobs/w") return reply({ state: "done", result: { prompt: { text: "written", format: "six_section", basis: "", refs: [] }, end: "", layout: "", music: "" } });
  if (at === "projects/f/takes/collect") {
    await hook("collect");
    collects += 1;
    return collects < (hooks.ready ?? 3) ? reply({ error: "Not finished.", code: "not_ready" }, 409) : reply({ take: take("new-" + body.run, body.run.slice(4), 1) });
  }
  if (at === "projects/f/takes") return reply({ takes: T.list });
  return reply({ revision: 2, checks: {} });
} });
const emit = (name, detail) => { for (const fn of [...(listeners[name] || [])]) fn({ detail }); };
const comfyApi = {
  addEventListener: (name, fn) => (listeners[name] ||= new Set()).add(fn),
  removeEventListener: (name, fn) => listeners[name]?.delete(fn),
  interrupt: async (id) => { log.push("interrupt " + id); emit("execution_interrupted", { prompt_id: id }); },
  queuePrompt: async () => {
    const id = "r" + (queued += 1);
    log.push("queue");
    await hook("queue");
    if (!holdRun) setTimeout(() => emit("execution_success", { prompt_id: id }), 1);
    return { prompt_id: id };
  },
  fetchApi: async (path, init) => {
    if (path === "/easy-media/project/video") {
      log.push(init.method);
      await hook(init.method);
      return hooks.easy?.(init.method) ?? reply({});
    }
    if (path === "/wtn/story/free") { log.push("free"); await hook("free"); return reply({ state: "done", vram_freed: 0, ram_freed: 0 }); }
    if (path === "/queue" && init?.method === "POST") { log.push("delete run"); return reply({}); }
    if (path === "/queue") return reply({ queue_running: holdRun ? [[0, "r" + queued]] : [], queue_pending: [] });
    return reply({});
  },
};
connectComfy({ app: {}, LiteGraph: () => ({}), pollMs: 20, wait: (ms) => new Promise((done) => { setTimeout(done, Math.min(ms, 10)); }), api: comfyApi });

let stamp = 0;
function reset() {
  stopAll();
  log = []; hooks = {}; holdRun = false; queued = queued || 0; collects = 0;
  M.failed.clear();
  Object.assign(M, { result: "", made: 0, clips: 0, failures: [] });
  Object.assign(S, { id: "f", film: newFilm(), readOnly: false, clip: "aaaa" });
  Object.assign(T, { film: "f", loaded: true, list: [], shown: {} });
  W.chosen = { video: { source: "stored", name: "video", at: (stamp += 1) } };
}
const until = async (check, what) => {
  for (let i = 0; i < 800; i += 1) {
    if (check()) return;
    await new Promise((done) => { setTimeout(done, 5); });
  }
  throw new Error("timed out: " + what);
};
const idle = () => until(() => !M.jobs.length, "the list empties");
const spec = (id) => clipSpec("f", timeline(S.film).find((entry) => entry.clip.id === id));

// DELETE, PATCH, then the queue; the take is shown but not approved.
reset();
enqueue([spec("aaaa")]);
assert.equal(statusLine(), "Preparing scene 1, clip 1.");
await idle();
assert.deepEqual(log, ["make aaaa", "free", "DELETE", "PATCH", "queue"]);
assert.equal(T.shown.aaaa, "new-run-aaaa");
assert.equal(S.film.scenes[0].clips[0].approved, "");
assert.equal(M.result, "1 clip made.");
assert.equal(collects, 3, "not_ready is tried again");

// An unknown or expired run is not asked about for ever.
reset();
hooks.ready = Infinity;
enqueue([spec("aaaa")]);
await idle();
assert.equal(collects, 30);
assert.match(M.failed.get("f:aaaa:clip").reason, /take was not found/);

// The next clips/make waits until a stopped run is really over.
reset();
holdRun = true;
enqueue([spec("aaaa")]);
await until(() => log.includes("queue"), "queued");
await new Promise((done) => { setTimeout(done, 10); });
const realInterrupt = comfyApi.interrupt;
let finishOld = null;
comfyApi.interrupt = async (id) => { finishOld = () => emit("execution_interrupted", { prompt_id: id }); };
stopAll();
await until(() => finishOld, "interrupt asked");
log.length = 0;
enqueue([spec("dddd")]);
await new Promise((done) => { setTimeout(done, 80); });
assert.ok(!log.includes("make dddd"), "waits for the stopped run");
holdRun = false;
finishOld();
await idle();
assert.ok(log.includes("make dddd"));
comfyApi.interrupt = realInterrupt;

// A clip without a video prompt gets one first.
reset();
S.film.scenes[0].clips[0].prompt = { text: "", format: "six_section", basis: "", refs: [] };
enqueue([spec("aaaa")]);
await idle();
assert.equal(S.film.scenes[0].clips[0].prompt.text, "written");
assert.ok(log.indexOf("write") < log.indexOf("make aaaa"));

// EasyMedia refuses: the clip fails and nothing is queued.
for (const [method, status] of [["DELETE", 404], ["PATCH", 500]]) {
  reset();
  hooks.easy = (asked) => asked === method ? reply({}, status) : undefined;
  enqueue([spec("aaaa")]);
  await idle();
  assert.ok(!log.includes("queue"));
  assert.match(M.failed.get("f:aaaa:clip").reason, /EasyMedia could not .*Nothing was queued\./);
}
await assert.rejects(projectVideo("DELETE", { project_name: "mine", file_path: "x" }), /not made by Story Studio/);

// A failed clip drops the later ones that carry on from it, and no others.
reset();
hooks.refuse = (body) => body.clip === "aaaa" ? reply({ error: "No picture.", code: "missing_pictures" }, 400) : undefined;
enqueue(["aaaa", "bbbb", "cccc", "dddd"].map(spec));
await idle();
assert.deepEqual(log.filter((line) => line.startsWith("make")), ["make aaaa", "make dddd"]);
assert.equal(M.result, "1 clip made. 1 failed: scene 1, clip 1, No picture.");

// No workflow: the clips stop.
reset();
hooks.refuse = () => reply({ error: "Unfit.", code: "bad_workflow" }, 400);
enqueue(["aaaa", "dddd"].map(spec));
await idle();
assert.equal(log.filter((line) => line.startsWith("make")).length, 1);
assert.equal(M.result, "Stopped: Unfit.");

// Stop in every phase.
for (const phase of ["write", "make", "free", "DELETE", "PATCH", "queue", "running", "collect"]) {
  reset();
  if (phase === "write") S.film.scenes[0].clips[0].prompt.text = "";
  if (phase === "running") holdRun = true;
  else hooks[phase] = () => stopAll();
  enqueue([spec("aaaa"), spec("dddd")]);
  if (phase === "running") {
    await until(() => log.includes("queue"), "queued");
    await new Promise((done) => { setTimeout(done, 10); });
    stopAll();
  }
  await until(() => M.result === "Stopped." && !M.jobs.length, phase);
  await new Promise((done) => { setTimeout(done, phase === "write" ? 1100 : 60); });
  const after = { write: "make aaaa", make: "free", free: "DELETE", DELETE: "PATCH", PATCH: "queue" }[phase];
  if (after) assert.ok(!log.includes(after), phase + ": nothing after it, got " + log);
  if (phase === "queue" || phase === "running") assert.ok(log.includes("delete run"), phase);
  assert.ok(!log.includes("make dddd"), phase);
  assert.deepEqual(T.shown, {}, phase);
}

// The clip was deleted meanwhile.
for (const when of ["make", "queue"]) {
  reset();
  hooks[when] = () => S.film.scenes[0].clips.shift();
  enqueue([spec("aaaa")]);
  await idle();
  assert.match(M.failed.get("f:aaaa:clip").reason, /no longer in the film/);
  assert.equal(log.includes("queue"), when === "queue");
}

// A read only film makes nothing.
reset();
S.readOnly = true;
enqueue([spec("aaaa")]);
await idle();
assert.deepEqual(log, []);
assert.equal(keyOf(spec("aaaa")), "f:aaaa:clip");

// ---- the player's two videos ----
{
  const fake = () => ({ dataset: {}, classList: { add() {}, remove() {} }, currentTime: 0, duration: 6, paused: true, src: "", play() { this.paused = false; return Promise.resolve(); }, pause() { this.paused = true; } });
  const videos = createVideos(fake);
  videos.show("a", 2, false);
  const first = videos.front();
  assert.deepEqual([first.src, first.currentTime, first.paused], ["a", 2, true]);
  videos.show("a", 2.1, true);
  assert.deepEqual([first.currentTime, first.paused], [2, false], "a little drift is left alone");
  videos.preload("b");
  videos.show("b", 0, true);
  assert.notEqual(videos.front(), first, "the ready one takes over");
  assert.equal(first.paused, true);
  videos.front().pause();
  videos.show("b", 6.2, true);
  assert.equal(videos.front().paused, true, "a short take holds its last picture");
  videos.show("b", 1, true);
  videos.hush();
  assert.ok(videos.elements.every((video) => video.paused));
}

console.log("test_clips: ok");
process.exit(0);

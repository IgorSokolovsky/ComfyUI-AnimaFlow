/** Making pictures: order, the waiting list, stopping, failures, the film switch, memory and results. */
import assert from "node:assert/strict";

globalThis.document = { activeElement: null };
globalThis.sessionStorage = { getItem: () => "tok", setItem: () => {} };

const { connect } = await import("./api.mjs");
const { connectComfy } = await import("./runner.mjs");
const { M, enqueue, hexId, keyOf, library, missingJobs, pickOutput, statusLine, stopAll, stopFilm, stopPerson } = await import("./make.mjs");
const { W, resolve } = await import("./workflows.mjs");
const { S } = await import("./store.mjs");
const { pictureStep } = await import("./bar.mjs");
const { makeLabel } = await import("./job.mjs");

const person = (id, more = {}) => ({ id, name: id, age: "30", look: "tall", voice: "", minor: false, pictures: [], picture: "", sheet: "", prompts: { main: { text: "p " + id, basis: "b" }, sheet: { text: "s " + id, basis: "b" }, fit: { text: "f " + id, basis: "b" } }, ...more });
const origin = { pictures: [{ id: "o1", kind: "origin", basis: "" }] };
const newFilm = () => ({ style: "", synopsis: "", characters: [person("Emma"), person("Ben", origin)], places: [{ id: "deck", name: "Deck", look: "x", pictures: [], picture: "", prompts: { main: { text: "deck", basis: "b" } } }], objects: [], scenes: [] });

// ---- the server and ComfyUI ----
let log, made, answers, queued, listeners, people, freed, holdRuns;
const reply = (data, status = 200) => ({ ok: status < 400, status, json: async () => data });
connect({ apiURL: (p) => p, fetchApi: async (path, init) => {
  const at = path.replace("/wtn/story/kit/", "");
  const body = init.body ? JSON.parse(init.body) : null;
  log.push(init.method + " " + at);
  if (at === "make") { made.push(body); return answers.make?.(body) ?? reply({ prompt: { 1: {} }, notes: [], job: "j" }); }
  if (at === "writer/picture") return reply({ job: "w" });
  if (at === "jobs/w") return reply({ state: "done", result: answers.writer() });
  if (at.endsWith("/pictures")) { answers.added.push(body); return reply({ id: "new" + answers.added.length }); }
  if (at === "characters") return reply({ characters: people });
  if (at.startsWith("characters/") && init.method === "PUT") { answers.put = body; return reply({ revision: 2 }); }
  return reply({});
} });
const emit = (name, detail) => { for (const fn of [...(listeners[name] || [])]) fn({ detail }); };
const succeed = (id) => emit("execution_success", { prompt_id: id });
const comfyApi = {
  addEventListener: (name, fn) => (listeners[name] ||= new Set()).add(fn),
  removeEventListener: (name, fn) => listeners[name]?.delete(fn),
  interrupt: async (id) => { log.push("interrupt " + id); emit("execution_interrupted", { prompt_id: id }); },
  queuePrompt: async (number, data) => {
    const id = "r" + (queued.push(data) );
    if (!holdRuns) setTimeout(() => succeed(id), 1);
    return { prompt_id: id };
  },
  fetchApi: async (path, init) => {
    if (path === "/wtn/story/free") { freed += 1; return reply({ state: "done", vram_freed: 0, ram_freed: 0 }); }
    if (path === "/queue" && init?.method === "POST") { log.push("delete " + JSON.parse(init.body).delete); return reply({}); }
    if (path === "/queue") return reply({ queue_running: holdRuns ? [[0, "r" + queued.length]] : [], queue_pending: [] });
    const id = path.slice("/history/".length);
    if (holdRuns) return reply({});
    return reply({ [id]: { outputs: { 9: { images: [{ type: "temp", subfolder: "", filename: "no.png" }, { type: "output", subfolder: "StoryStudio/x", filename: "Zoë 1.png" }] } } } });
  },
};

function reset() {
  stopAll();
  log = []; made = []; queued = []; listeners = listeners || {}; freed = 0; holdRuns = false;
  answers = { added: [], writer: () => ({ prompt: "written" }) };
  Object.assign(M, { made: 0, failures: [], result: "" });
  M.failed.clear();
  Object.assign(S, { id: "f", film: newFilm(), readOnly: false });
  const at = 100 + Math.random();
  W.chosen = { picture: { source: "stored", name: "new", at }, edit: { source: "stored", name: "edit", at }, sheet: { source: "stored", name: "sheet", at } };
}
connectComfy({ api: comfyApi, app: {}, LiteGraph: () => ({}), pollMs: 20, wait: (ms) => new Promise((done) => { setTimeout(done, Math.min(ms, 20)); }) });
const until = async (check, what) => {
  for (let i = 0; i < 600; i += 1) {
    if (check()) return;
    await new Promise((done) => { setTimeout(done, 5); });
  }
  throw new Error("timed out: " + what);
};
const idle = () => until(() => !M.jobs.length, "the list empties");
const all = () => missingJobs(S.film, "f");

// ---- order, next step and labels ----
reset();
assert.deepEqual(all().map((job) => [job.id, job.needs]), [["Emma", "picture"], ["deck", "picture"], ["Ben", "edit"], ["Emma", "sheet"], ["Ben", "sheet"]]);
assert.equal(pictureStep(S.film, "f", W.chosen).label, "Make 5 missing pictures");
assert.equal(pictureStep(S.film, "f", { picture: W.chosen.picture }).label, "Choose your picture workflows");
assert.equal(pictureStep({ characters: [], places: [], objects: [] }, "f", {}), null);
assert.equal(makeLabel(person("a"), "main"), "Make the picture");
assert.equal(makeLabel(person("a"), "fit"), "Fit into the film");
assert.equal(makeLabel(person("a"), "face"), "Make with this face");
assert.equal(makeLabel(person("a", { picture: "x" }), "sheet"), "Make the character sheet");
assert.equal(makeLabel(person("a", { picture: "x" }), "main"), "Make another");
assert.equal(makeLabel(person("a", { sheet: "x" }), "sheet"), "Make another");

// ---- hex ids and results ----
assert.equal(hexId("StoryStudio/Zoë.png"), Buffer.from("StoryStudio/Zoë.png", "utf8").toString("hex"));
assert.equal(pickOutput([{ type: "temp", subfolder: "StoryStudio" }, { type: "output", subfolder: "other" }]), null);
assert.equal(pickOutput([{ type: "output", subfolder: "StoryStudio/a", filename: "b" }]).filename, "b");

// ---- all of them, one at a time, without doubles; memory is freed only for another workflow ----
reset();
enqueue([...all(), ...all()]);
assert.equal(M.jobs.length, 5);
enqueue(all());
assert.equal(M.jobs.length, 5);
await idle();
assert.deepEqual(made.map((body) => body.want), ["main", "main", "fit", "sheet", "sheet"]);
assert.equal(freed, 3);
assert.equal(M.result, "5 pictures made.");
assert.equal(S.film.characters[0].picture, "new1");
assert.equal(S.film.characters[0].sheet, "new4");
assert.deepEqual(made[3].image, { owner: "projects", id: "f", picture: "new1" });
assert.equal(made[0].image, undefined);
assert.equal(made[2].image.picture, "o1");
assert.equal(made[0].prompt, undefined, "a stored workflow is already on the server");
assert.equal(answers.added[0].gallery, hexId("StoryStudio/x/Zoë 1.png"));
assert.equal(answers.added[0].token, "tok");

// ---- a missing prompt is written first ----
reset();
S.film.places[0].prompts = {};
answers.writer = () => ({ prompt: "fresh words" });
enqueue([all().find((job) => job.id === "deck")]);
await idle();
assert.equal(S.film.places[0].prompts.main.text, "fresh words");
assert.equal(made[0].text, "fresh words");
assert.ok(log.indexOf("POST writer/picture") < log.indexOf("POST make"));

// ---- a failure continues with the next; a portrait's sheet goes with it ----
reset();
answers.make = (body) => body.id === "Emma" ? reply({ error: "That workflow broke." }, 400) : undefined;
enqueue(all());
await idle();
assert.deepEqual(made.map((body) => body.id), ["Emma", "deck", "Ben", "Ben"]);
assert.equal(M.result, "3 pictures made. 1 failed: Emma, That workflow broke.");
assert.equal(M.failed.get(keyOf({ film: "f", id: "Emma", sheet: false })).reason, "That workflow broke.");

// ---- a refused start picture fails that item only ----
for (const code of ["minor_picture", "wrong_picture"]) {
  reset();
  answers.make = (body) => body.id === "Ben" && body.want === "fit" ? reply({ error: "Not this picture.", code }, 400) : undefined;
  enqueue(all());
  await idle();
  assert.equal(made.length, 4);
  assert.equal(M.failed.get("f:Ben:picture").reason, "Not this picture.");
  assert.equal(M.result, "3 pictures made. 1 failed: Ben, Not this picture.");
}

// ---- reasons that would repeat stop everything ----
for (const make of [() => reply({ error: "No key.", code: "no_key" }, 400), () => reply({ blocked: { step: "fixed", reason: "r", passages: [] } })]) {
  reset();
  answers.make = make;
  enqueue(all());
  await idle();
  assert.equal(made.length, 1);
  assert.match(M.result, /^Stopped: /);
}

// ---- a block on one picture only continues ----
reset();
answers.make = (body) => body.id === "deck" ? reply({ blocked: { step: "llm", reason: "r", passages: [] } }) : undefined;
enqueue(all());
await idle();
assert.equal(made.length, 5);
assert.equal(M.failed.get("f:deck:picture").blocked.reason, "r");
assert.match(M.result, /Deck, blocked by Rule 1/);

// ---- no workflow ----
reset();
W.chosen = {};
enqueue(all());
await idle();
assert.equal(made.length, 0);
assert.match(M.result, /Stopped: No workflow/);

// ---- stop: ours is removed and interrupted, the list is cleared, nothing is added ----
reset();
holdRuns = true;
enqueue(all());
await until(() => queued.length === 1, "queued");
assert.match(statusLine(), /^Making Emma's portrait\. 4 more waiting\.$/);
emit("progress", { prompt_id: "r1", value: 5, max: 8 });
assert.match(statusLine(), /step 5 of 8/);
stopAll();
await until(() => log.includes("interrupt r1"), "interrupted");
assert.ok(log.includes("delete r1"));
assert.equal(M.jobs.length, 0);
assert.equal(M.result, "Stopped.");
assert.equal(answers.added.length, 0);

// ---- another film: its jobs go, My characters' job stays ----
reset();
holdRuns = true;
people = [person("Mine", { revision: 1 })];
enqueue([...all(), { film: null, kind: "characters", id: "Mine", name: "Mine", sheet: false }]);
await until(() => queued.length === 1, "queued");
holdRuns = false;
stopFilm("f");
S.id = "g";
await idle();
assert.ok(log.includes("delete r1"));
assert.deepEqual(made.map((body) => body.film === null), [false, true]);
assert.equal(answers.added.length, 1);
assert.equal(made[1].person.name, "Mine");

// ---- My characters: the person is sent, and the library is saved ----
assert.equal(answers.put.revision, 1);
assert.equal(answers.put.character.picture, "new1");
assert.equal(answers.added[0].token, "");
assert.ok(log.includes("POST characters/Mine/pictures"));

// ---- while its window is open, the window holds the person ----
reset();
const held = person("Mine");
let commits = 0;
library.view = () => ({ row: () => held, commit: async (apply) => { apply(held); commits += 1; } });
enqueue([{ film: null, kind: "characters", id: "Mine", name: "Mine", sheet: false }]);
await idle();
library.view = null;
assert.equal(held.picture, "new1");
assert.equal(commits, 1);

// ---- someone deleted from My characters: their running and waiting jobs go, the others carry on ----
reset();
holdRuns = true;
people = [person("Mine", { revision: 1 }), person("Other", { revision: 1 })];
const mine = (id, sheet) => ({ film: null, kind: "characters", id, name: id, sheet });
enqueue([mine("Mine", false), mine("Mine", true), mine("Other", false)]);
await until(() => queued.length === 1, "queued");
holdRuns = false;
M.failed.set("mine:Mine:picture", { reason: "old" });
stopPerson("Mine");
await idle();
assert.ok(log.includes("delete r1"));
assert.deepEqual(made.map((body) => body.person.name), ["Mine", "Other"]);
assert.equal(answers.added.length, 1);
assert.equal(M.failed.size, 0);
assert.deepEqual(M.failures, []);
reset();
holdRuns = true;
enqueue([mine("Mine", false)]);
await until(() => queued.length === 1, "queued");
stopPerson("Mine");
assert.equal(M.jobs.length, 0);
assert.equal(M.result, "Stopped.");

// ---- a row removed meanwhile ----
reset();
answers.make = () => { S.film.places = []; return undefined; };
enqueue([all().find((job) => job.id === "deck")]);
await idle();
assert.match(M.result, /no longer in the film/);

await assert.rejects(resolve("nothing"), { code: "no_workflow" });
console.log("test_make: ok");
process.exit(0);

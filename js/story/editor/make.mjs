// Making pictures: one job at a time, with a waiting list. A job belongs to its film.
import { api } from "./api.mjs";
import { addVersion, basis, byId, jobFor, making, promptOf, reference, setPrompt } from "./film.mjs";
import { tokenFor } from "./lock.mjs";
import { listCharacters, personUrl, shared } from "./library.mjs";
import { launch, outputs, release, tracker } from "./runner.mjs";
import { S, draw, edit, save } from "./store.mjs";
import { runStep } from "./writer.mjs";
import { resolve } from "./workflows.mjs";
import { runClip } from "./clipjob.mjs";
import { runUpscale } from "./upscale.mjs";
import { carriedOn } from "./takes.mjs";
import { progressText, randomSeed } from "../run.mjs";

export const M = { jobs: [], failed: new Map(), made: 0, clips: 0, upscaled: 0, failures: [], result: "", tick: () => {} };
export const watchers = new Set();
export const library = { view: null }; // set by the My characters window while it is open

// Failures that every later job would meet too.
const REPEATS = ["no_key", "no_model"];
const isClip = (job) => job.kind === "clip";

export const keyOf = ({ film, kind, id, sheet }) => (film || "mine") + ":" + id + ":" + (kind === "clip" || kind === "upscale" ? kind : sheet ? "sheet" : "picture");
const tally = (job) => isClip(job) ? "clips" : job.kind === "upscale" ? "upscaled" : "made";
export const busy = () => M.jobs.length > 0;
export const filmBusy = (film) => M.jobs.some((job) => job.film === film);

export function stateOf(key) {
  const at = M.jobs.findIndex((job) => keyOf(job) === key);
  if (at < 0) return null;
  const job = M.jobs[at];
  return at ? { waiting: true, text: "Waiting", value: 0, max: 0 } : { waiting: false, text: job.text + (progressText(job.progress) ? ", " + progressText(job.progress) : ""), value: job.progress?.value || 0, max: job.progress?.max || 0 };
}

export function labelOf({ kind, name, sheet }) {
  if (kind === "clip" || kind === "upscale") return name;
  if (sheet) return name + "'s character sheet";
  return kind === "characters" ? name + "'s portrait" : "the picture of " + name;
}

export function statusLine() {
  if (!M.jobs.length) return M.result;
  const [job] = M.jobs;
  const step = progressText(job.progress);
  const more = M.jobs.length - 1;
  return (job.phase || "Making") + " " + labelOf(job) + (step ? ", " + step : "") + "." + (more ? " " + more + " more waiting." : "");
}

// Every picture the film still needs: new pictures, then edits, then sheets, so workflows change rarely.
export function missingJobs(film, filmId) {
  const found = [];
  for (const kind of ["characters", "places", "objects"]) {
    for (const row of film[kind]) {
      const job = { film: filmId, kind, id: row.id, name: row.name || "No name yet" };
      if (!row.picture) found.push({ ...job, sheet: false, needs: jobFor(making(row)) });
      if (kind === "characters" && !row.sheet) found.push({ ...job, sheet: true, needs: "sheet" });
    }
  }
  const order = { picture: 0, edit: 1, sheet: 2 };
  return found.sort((a, b) => order[a.needs] - order[b.needs]);
}

function changed() {
  draw();
  for (const fn of watchers) fn();
}

const count = (number, what) => number + " " + what + (number === 1 ? "" : "s") + " made.";
const summary = () => [M.made || !(M.clips || M.upscaled || M.failures.length) ? count(M.made, "picture") : "", M.clips ? count(M.clips, "clip") : "",
  M.upscaled ? "The film is upscaled." : "",
  M.failures.length ? M.failures.length + " failed: " + M.failures.map(({ name, reason }) => name + ", " + reason).join("; ") : ""].filter(Boolean).join(" ");

let loop = null;

async function pump() {
  if (loop) return;
  const mine = loop = {};
  while (loop === mine && M.jobs.length) {
    const job = M.jobs[0];
    changed();
    try {
      if (await run(job) && loop === mine) M[tally(job)] += 1;
    } catch (error) {
      if (loop !== mine) return;
      fail(job, error);
    }
    if (loop !== mine) return;
    M.jobs = M.jobs.filter((other) => other !== job);
  }
  if (loop !== mine) return;
  loop = null;
  M.result ||= summary();
  changed();
}

function fail(job, error) {
  const reason = error.blocked ? "blocked by Rule 1" : error.message;
  M.failed.set(keyOf(job), { reason: error.message, blocked: error.blocked || null });
  M.failures.push({ name: job.name, reason });
  // A sheet cannot be made without its portrait.
  if (tally(job) === "made" && !job.sheet && job.film === S.id && !byId(S.film?.[job.kind] || [], job.id)?.picture) M.jobs = M.jobs.filter((other) => !(other !== job && other.sheet && other.id === job.id && other.film === job.film));
  // Clips that carry on from a failed one have nothing to start from.
  if (isClip(job) && job.film === S.id) {
    const after = new Set(carriedOn(S.film, job.id));
    M.jobs = M.jobs.filter((other) => !(isClip(other) && other.film === job.film && after.has(other.id)));
  }
  // A fixed block on a film job comes from text that every job of the film sends.
  const all = REPEATS.includes(error.code) || (job.film && error.blocked?.step === "fixed");
  // A missing or unfit workflow stops only the jobs that would use it.
  const workflow = error.code === "no_workflow" || (isClip(job) && error.code === "bad_workflow");
  if (!all && !workflow) return;
  M.jobs = M.jobs.filter((other) => other === job || (!all && tally(other) !== tally(job)));
  if (M.jobs.length === 1) M.result = "Stopped: " + reason + before();
}

const before = () => M.made + M.clips ? " " + (M.made + M.clips) + " made before that." : "";

export function enqueue(specs) {
  const fresh = specs.filter((spec, at) => !M.jobs.some((job) => keyOf(job) === keyOf(spec)) && specs.findIndex((other) => keyOf(other) === keyOf(spec)) === at);
  if (!fresh.length) return;
  if (!M.jobs.length) Object.assign(M, { made: 0, clips: 0, upscaled: 0, failures: [] });
  M.result = "";
  for (const spec of fresh) M.failed.delete(keyOf(spec));
  M.jobs.push(...fresh.map((spec) => ({ ...spec, cancel: false, progress: null, text: "Preparing", phase: "Preparing", run: null })));
  pump();
  changed();
}

function drop(job) {
  job.cancel = true;
  job.run?.cancel();
}

export function stopAll(line = "Stopped.") {
  if (!M.jobs.length) return;
  loop = null;
  for (const job of M.jobs) drop(job);
  M.jobs = [];
  M.result = line + before();
  changed();
}

// Takes the matching jobs off the list. True when the running one was among them.
function dropWhere(match) {
  const [first] = M.jobs;
  const running = Boolean(first && match(first));
  if (running) {
    loop = null;
    drop(first);
  }
  for (const job of M.jobs) if (match(job)) job.cancel = true;
  M.jobs = M.jobs.filter((job) => !match(job));
  return running;
}

// Someone is deleted from My characters: their jobs go, the others carry on.
export function stopPerson(id) {
  const theirs = (job) => !job.film && job.id === id;
  for (const key of M.failed.keys()) if (key.startsWith("mine:" + id + ":")) M.failed.delete(key);
  if (!M.jobs.some(theirs)) return;
  const running = dropWhere(theirs);
  if (!M.jobs.length) {
    loop = null;
    M.result = "Stopped." + before();
  } else if (running) pump();
  changed();
}

// Another film is being opened: its jobs go, the ones for My characters stay.
export function stopFilm(film) {
  const running = dropWhere((job) => job.film === film);
  M.failed.clear();
  M.result = "";
  if (running) pump();
  changed();
}

const gone = (job) => new Error(job.name + " is no longer " + (job.film ? "in the film" : "in My characters") + ". A picture already made stays in ComfyUI's output folder.");

// Where the picture goes: the row of the open film, or someone in My characters.
async function targetOf(job) {
  if (job.film) {
    const row = () => S.id === job.film ? byId(S.film[job.kind], job.id) : null;
    if (!row()) throw gone(job);
    return { film: () => S.film, row, commit: async (apply) => {
      if (!edit((film) => apply(byId(film[job.kind], job.id)))) throw new Error("This film is read only here, so nothing was added.");
    } };
  }
  const open = library.view?.(job.id);
  if (open) return { film: () => null, ...open };
  const person = (await listCharacters()).find((other) => other.id === job.id);
  if (!person) throw gone(job);
  return { film: () => null, row: () => person, commit: async (apply) => {
    apply(person);
    const { pictures, picture, sheet, prompts } = person;
    await api("PUT", personUrl(person.id), { revision: person.revision, character: { ...shared(person), pictures, picture, sheet, prompts } });
  } };
}

function phase(job, name, text = name) {
  Object.assign(job, { phase: name, text, progress: null });
  changed();
}

const blocked = (answer) => Object.assign(new Error("Blocked by Rule 1."), { blocked: answer });
const personOf = ({ name, age, look, voice, minor }) => ({ name, age, look, voice, minor: Boolean(minor) });
export const hexId = (path) => Array.from(new TextEncoder().encode(path), (byte) => byte.toString(16).padStart(2, "0")).join("");
export const pickOutput = (images) => images.find((image) => image.type === "output" && image.subfolder.startsWith("StoryStudio")) || null;

async function writePrompt(job, target, want) {
  phase(job, "Writing the prompt for", "Writing the prompt");
  const row = target.row();
  const look = row.look;
  const film = target.film();
  const args = { want, request: "", current: "" };
  const result = await runStep("picture", film, film ? { ...args, kind: job.kind, id: job.id } : { ...args, person: personOf(row) });
  if (job.cancel) return;
  if (result.blocked) throw blocked(result.blocked);
  const now = await targetOf(job);
  if (promptOf(now.row(), want).text) return; // written by hand meanwhile
  if (now.row().look !== look) throw new Error("The description changed while the prompt was written. Make it again.");
  await now.commit((own) => {
    if (result.look) own.look = result.look;
    setPrompt(own, want, result.prompt, basis(now.film(), own, want));
  });
}

// True when a picture was added. A cancelled job just ends.
async function run(job) {
  const stopped = () => job.cancel || Boolean(job.film && S.id !== job.film);
  const progress = (value, max) => {
    Object.assign(job, { phase: "Making", text: "Making", progress: { value, max } });
    M.tick();
  };
  if (job.kind === "upscale") return runUpscale(job, { phase: (name, text) => phase(job, name, text), stopped, progress });
  if (isClip(job)) return runClip(job, { phase: (name, text) => phase(job, name, text), stopped, progress, blocked });
  let target = await targetOf(job);
  const want = job.sheet ? "sheet" : job.film ? making(target.row()) : "main";
  const kind = jobFor(want);
  if (want === "sheet" && !target.row().picture) throw new Error("The portrait comes first.");
  if (!promptOf(target.row(), want).text) await writePrompt(job, target, want);
  if (stopped()) return false;

  phase(job, "Preparing", "Preparing");
  const graph = await resolve(kind);
  if (stopped()) return false;
  target = await targetOf(job);
  const row = target.row();
  const { text, basis: written } = promptOf(row, want);
  const madeFrom = written || basis(target.film(), row, want);
  const source = reference(row, want);
  const made = await api("POST", "api/make", { film: target.film(), kind: job.kind, id: job.id, person: job.film ? null : personOf(row), want, text, seed: randomSeed(),
    ...(graph.prompt ? { prompt: graph.prompt } : {}), ...(source ? { image: { owner: job.film ? "projects" : "characters", id: job.film || job.id, picture: source } } : {}) });
  if (stopped()) return false;
  if (made.blocked) throw blocked(made.blocked);

  // The same workflow again keeps its models loaded.
  if (tracker().key !== graph.key) {
    phase(job, "Freeing memory before", "Freeing memory");
    await release();
    if (stopped()) return false;
  }
  phase(job, "Making", "Waiting for ComfyUI");
  job.run = await launch(graph.key, made.prompt, graph.workflow, progress);
  if (stopped()) {
    job.run.cancel();
    return false;
  }
  const result = await job.run.done;
  if (stopped()) return false;
  if (result.state !== "success") throw new Error(result.error || "It was stopped in ComfyUI.");

  phase(job, "Saving", "Saving the picture");
  const image = await outputs(job.run.id, pickOutput);
  if (stopped()) return false;
  if (!image) throw new Error("The run finished but no picture was found in the StoryStudio folder.");
  const url = job.film ? "api/projects/" + job.film : personUrl(job.id);
  const { id } = await api("POST", url + "/pictures", { token: job.film ? tokenFor(job.film) : "", gallery: hexId(image.subfolder + "/" + image.filename) });
  if (stopped()) return false;
  target = await targetOf(job);
  await target.commit((own) => addVersion(own, { id, kind: job.sheet ? "sheet" : "main", prompt: text, basis: madeFrom }));
  if (job.film) await save();
  return true;
}

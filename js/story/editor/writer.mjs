// Talks to the writer. Each step is a job on the server; its result is merged into the film here.
import { api } from "./api.mjs";
import { host } from "./host.mjs";
import { byId, hasPrompt, missing, rename } from "./film.mjs";
import { S, draw, edit, forgetUndo, save, selected } from "./store.mjs";

const POLL_MS = 1000;
// The same content gives the same text, whatever order the fields are in.
const stable = (value) => JSON.stringify(value, (key, part) => part && typeof part === "object" && !Array.isArray(part) ? Object.fromEntries(Object.entries(part).sort(([a], [b]) => a < b ? -1 : 1)) : part);
const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

// Runs one step to its end. A short disconnect only delays the answer.
export async function runStep(step, film, args) {
  const epoch = host.epoch;
  const { job } = await api("POST", "api/writer/" + step, { film, args });
  for (let failures = 0; ;) {
    await wait(POLL_MS);
    if (epoch !== host.epoch) throw new Error("Story Studio was closed, so I stopped waiting.");
    try {
      const answer = await api("GET", "api/jobs/" + job);
      failures = 0;
      if (answer.state === "done") return answer.result;
      if (answer.state === "failed") throw Object.assign(new Error(answer.error), { code: answer.code });
    } catch (error) {
      failures += 1;
      if (error.code !== "offline" || failures > 20) throw error;
    }
  }
}

export function failure(error) {
  return { text: error.message, bad: true, settings: ["no_key", "no_model", "openrouter", "bad_reply"].includes(error.code) };
}

async function working(text, task) {
  if (S.work || S.readOnly || !S.film) return;
  const id = S.id;
  const work = { text, stop: false };
  S.work = work;
  S.said = null;
  draw();
  try {
    await task(work, () => S.id === id && S.work === work);
  } catch (error) {
    if (S.id === id) S.said = failure(error);
  } finally {
    if (S.id === id && S.work === work) {
      S.work = null;
      draw();
    }
  }
}

function merge(step, args, result) {
  edit((film) => {
    if (step === "outline") Object.assign(film, result);
    if (step === "scenes" && !film.scenes.some((scene) => scene.episode === args.episode)) film.scenes.push(...result.scenes);
    if (step === "clips") {
      const scene = byId(film.scenes, args.scene);
      if (scene && !scene.clips.length) Object.assign(scene, { clips: result.clips, layout: scene.layout || result.layout });
    }
  }, { undoable: false });
}

const PROGRESS = {
  outline: () => "Writing the story and the cast…",
  scenes: (next) => "Planning the scenes of episode " + (next.episode + 1) + "…",
  clips: (next) => "Writing scene " + next.scene + " of " + next.scenes + "…",
};

// Writes everything that is missing in the first unfinished episode, saving after each part.
export function writeFilm() {
  return working("Starting…", async (work, current) => {
    let next = missing(S.film);
    const episode = next ? next.episode : 0;
    while (next && next.episode === episode && !work.stop) {
      work.text = PROGRESS[next.step](next);
      draw(["left", "right", "time", "player"]);
      const result = await runStep(next.step, S.film, next.args);
      if (!current()) return;
      if (result.blocked) {
        S.said = { blocked: result.blocked };
        return;
      }
      const done = JSON.stringify(next);
      merge(next.step, next.args, result);
      forgetUndo();
      await save();
      if (!current()) return;
      next = missing(S.film);
      if (JSON.stringify(next) === done) throw new Error("The new part could not be added to the film, so I stopped.");
    }
    S.said = { text: work.stop ? "Stopped. What is written is saved, and you can continue later."
      : next ? "Episode " + (episode + 1) + " is ready to watch. Tell me what to change, or let me write the next one."
        : "Your film is ready to watch. Tell me what to change." };
  });
}

// A change in the user's own words, to the selected character, place, object, or clip.
export function requestChange(request) {
  const target = S.item ? { kind: S.item.kind, id: S.item.id } : { kind: "clip", id: selected().clip.id };
  const find = () => target.kind === "clip" ? S.film.scenes.find((scene) => scene.clips.some((clip) => clip.id === target.id))
    : byId(S.film[target.kind], target.id);
  const before = stable(find());
  return working("Working on it…", async (work, current) => {
    const result = await runStep("change", S.film, { ...target, request });
    if (!current()) return;
    if (result.blocked) {
      S.said = { blocked: result.blocked };
      return;
    }
    if (stable(find()) !== before) {
      S.said = { text: "This part changed while I was working, so I left it as it is. Send your request again.", bad: true };
      return;
    }
    const after = result.scene || result.item;
    if (stable(after) === before) {
      S.said = { text: result.say };
      return;
    }
    edit((film) => {
      const rows = result.scene ? film.scenes : film[target.kind];
      const index = rows.findIndex((row) => row.id === after.id);
      if (result.item) rename(film, rows[index].name, after.name);
      rows[index] = after;
    });
    S.said = { text: result.say, undo: true };
  });
}

export function applyVideoPrompt(film, id, result) {
  const scene = film.scenes.find((candidate) => candidate.clips.some((clip) => clip.id === id));
  if (!scene) return;
  const clip = byId(scene.clips, id);
  clip.prompt = result.prompt;
  clip.end = clip.end || result.end;
  scene.layout = scene.layout || result.layout;
  film.music = film.music || result.music;
}

// Writes the video prompts of these clips in order, because each one starts where the last one ends.
export function writePrompts(ids, request = "") {
  const find = (film, id) => film.scenes.flatMap((scene) => scene.clips.map((clip) => ({ scene, clip }))).find(({ clip }) => clip.id === id);
  const batch = "prompts" + Date.now();
  return working("Writing the video prompt…", async (work, current) => {
    work.many = ids.length > 1;
    for (const [index, id] of ids.entries()) {
      if (work.stop || !find(S.film, id)) break;
      if (work.many) work.text = "Writing video prompt " + (index + 1) + " of " + ids.length + "…";
      draw(["left", "right", "time", "player"]);
      const before = (find(S.film, id).clip.prompt || { text: "" }).text;
      const result = await runStep("video", S.film, { id, request, current: request ? before : "" });
      if (!current()) return;
      if (result.blocked) {
        S.said = { blocked: result.blocked };
        return;
      }
      const now = find(S.film, id);
      if (!now) continue;
      if ((now.clip.prompt || { text: "" }).text !== before) {
        S.said = { text: "The prompt changed while I was working, so I left it as it is.", bad: true };
        return;
      }
      edit((film) => applyVideoPrompt(film, id, result), { together: batch });
      await save();
      if (!current()) return;
    }
    S.said = { text: work.stop ? "Stopped. The prompts that are written are saved." : work.many ? "The video prompts are written. Copy them one by one, or select a clip to change its prompt." : "The video prompt is " + (request ? "changed." : "written."), undo: true };
  });
}

// Clips of a scene without a prompt, or with one that no longer fits the clip.
export const unwritten = (scene) => scene.clips.filter((clip) => !hasPrompt(clip) || (S.checks[clip.id] || { notes: [] }).notes.some((note) => ["changed", "numbers"].includes(note.about)));

export function stopWriting() {
  if (!S.work) return;
  S.work.stop = true;
  S.work.text = "Finishing this part, then stopping…";
  draw(["left", "right", "time", "player"]);
}

// The takes of the open film: which one counts for a clip, what to warn about, and the next step.
import { api } from "./api.mjs";
import { byId, mark, timeline } from "./film.mjs";
import { comfy } from "./runner.mjs";
import { S, draw, edit, select } from "./store.mjs";

export const T = { film: null, list: [], loaded: false, error: "", shown: {} }; // shown: {clip id: take id being looked at}

export async function loadTakes(film = S.id) {
  if (T.film !== film) Object.assign(T, { film, list: [], loaded: false, error: "", shown: {} });
  if (!film) return;
  try {
    const { takes } = await api("GET", "api/projects/" + film + "/takes");
    if (T.film !== film) return;
    Object.assign(T, { list: takes || [], loaded: true, error: "" });
  } catch (error) {
    if (T.film !== film) return;
    T.error = "The takes could not be listed: " + error.message;
  }
  draw();
}

export function keepTake(take) {
  T.list = [...T.list.filter((other) => other.id !== take.id), take];
  T.shown[take.clip] = take.id;
}

export const takesOf = (clipId, list = T.list) => list.filter((take) => take.clip === clipId).sort((a, b) => a.n - b.n);
export const approvedTake = (clip, list = T.list) => takesOf(clip.id, list).find((take) => take.id === clip.approved) || null;
// The take that counts: the approved one, else the newest.
export const chosenTake = (clip, list = T.list) => approvedTake(clip, list) || takesOf(clip.id, list).at(-1) || null;
export const shownTake = (clip) => takesOf(clip.id).find((take) => take.id === T.shown[clip.id]) || chosenTake(clip);

export const videoUrl = (take) => comfy.api.apiURL("/view?" + new URLSearchParams({ filename: take.url_filename, subfolder: take.url_subfolder, type: "output" }));

export function warnings({ scene, clip, index }, take, checks = {}, list = T.list) {
  if (!take) return [];
  const found = [];
  const before = index ? scene.clips[index - 1] : null;
  const next = scene.clips[index + 1];
  // Two bases, with and without an own music track, so that choosing one marks nothing as changed.
  const { basis, bases } = checks[clip.id] || {};
  const known = bases || (basis ? [basis] : []);
  const edited = take.prompt_mark && take.prompt_mark !== mark(clip.prompt?.text || "");
  if (edited || (take.prompt_basis && known.length && !known.includes(take.prompt_basis))) found.push("The clip or its prompt changed after this take was made.");
  if (take.parent && before && chosenTake(before, list)?.id !== take.parent) found.push("It carries on from a take that is no longer the chosen one of the clip before. Make it again to match.");
  if (next?.continues && take.continuable === false) found.push("The next clip carries on from this one, but this take can no longer be carried on from. Make it again.");
  return found;
}

// Ids of the later clips of a scene that carry on from this one, directly or through each other.
export function carriedOn(film, clipId) {
  const scene = film.scenes.find((candidate) => candidate.clips.some((clip) => clip.id === clipId));
  const found = [];
  if (!scene) return found;
  for (const clip of scene.clips.slice(scene.clips.findIndex((other) => other.id === clipId) + 1)) {
    if (!clip.continues) break;
    found.push(clip.id);
  }
  return found;
}

export const clipSpec = (filmId, { clip, number, index }) => ({ film: filmId, kind: "clip", id: clip.id, name: "scene " + number + ", clip " + (index + 1) });
// The clips of a scene without a take, in order.
export const sceneSpecs = (film, filmId, sceneId, list = T.list) => timeline(film).filter((entry) => entry.scene.id === sceneId && !takesOf(entry.clip.id, list).length).map((entry) => clipSpec(filmId, entry));

const undecided = (film, list) => timeline(film).filter(({ clip }) => takesOf(clip.id, list).length && !approvedTake(clip, list));

// After the pictures and prompts: make the scenes, then approve what was made.
export function clipStep(film, chosen, list = T.list) {
  const all = timeline(film);
  const missing = all.find(({ clip }) => !takesOf(clip.id, list).length);
  if (missing) return chosen.video ? { label: "Make scene " + missing.number, action: "scene", scene: missing.scene.id } : { label: "Choose your video workflow", action: "setup" };
  const waiting = undecided(film, list);
  return waiting.length ? { label: "Approve " + waiting.length + (waiting.length === 1 ? " clip" : " clips"), action: "jump", clip: waiting[0].clip.id } : null;
}

export const approvedCount = (film, list = T.list) => timeline(film).filter(({ clip }) => approvedTake(clip, list)).length;

// Approves a take and moves on to the next clip that waits for a decision.
export function approve(clipId, takeId) {
  const done = edit((film) => {
    for (const scene of film.scenes) {
      const clip = byId(scene.clips, clipId);
      if (clip) clip.approved = takeId;
    }
  });
  if (!done) return;
  delete T.shown[clipId];
  const all = timeline(S.film);
  const at = all.findIndex(({ clip }) => clip.id === clipId);
  const waiting = undecided(S.film, T.list);
  const next = waiting.find((entry) => all.findIndex(({ clip }) => clip.id === entry.clip.id) > at) || waiting[0];
  if (next) select(next.clip.id);
}

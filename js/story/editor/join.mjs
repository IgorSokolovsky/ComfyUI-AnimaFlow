// Joining the approved clips into one film, and the finished files. The server does the work.
import { api } from "./api.mjs";
import { host } from "./host.mjs";
import { enqueue } from "./make.mjs";
import { comfy } from "./runner.mjs";
import { S, draw } from "./store.mjs";

const IDLE = { run: "", state: "", done: 0, text: "", notes: [], error: "", blocked: null };
export const J = { film: null, files: [], loaded: false, filesError: "", episode: "", stopAsked: false, ...IDLE, tick: () => {} };
const MAX_MISSES = 30;

const slot = (film) => "wtn-story-join-" + film;
function remembered(film) {
  try { return JSON.parse(sessionStorage.getItem(slot(film))); } catch { return null; }
}
function remember(film, value) {
  try {
    if (value) sessionStorage.setItem(slot(film), JSON.stringify(value));
    else sessionStorage.removeItem(slot(film));
  } catch { /* the run is then only known until reload */ }
}

export async function loadFiles(film = S.id) {
  try {
    const { files } = await api("GET", "api/projects/" + film + "/films");
    if (J.film !== film) return;
    Object.assign(J, { files: files || [], loaded: true, filesError: "" });
  } catch (error) {
    if (J.film !== film) return;
    J.filesError = "The finished films could not be listed: " + error.message;
  }
  draw();
}

// Called when another film is shown: its files are listed and a running join is found again.
export function openJoin(film = S.id) {
  Object.assign(J, { film, files: [], loaded: false, filesError: "", episode: "", stopAsked: false, ...IDLE });
  if (!film) return;
  loadFiles(film);
  const found = remembered(film);
  if (!found) return;
  Object.assign(J, { run: found.run, state: "working", text: "Joining the film…" });
  follow(film, found);
}

export const forgetJoin = () => { J.film = null; };

export function queueUpscale(file, film = S.id) {
  enqueue([{ film, kind: "upscale", id: file.name, name: "the finished film", file }]);
}

function end(film, changes) {
  remember(film, null);
  Object.assign(J, { ...IDLE, ...changes, stopAsked: false });
  draw();
}

const lost = (error) => error.code === "run_lost" ? error.message || "The join was lost because ComfyUI restarted. Join the film again." : error.message;

async function follow(film, saved) {
  const epoch = host.epoch;
  const mine = () => J.film === film && S.id === film && J.run === saved.run && host.epoch === epoch;
  for (let misses = 0; mine();) {
    let answer;
    try {
      answer = await api("GET", "api/projects/" + film + "/film/" + saved.run);
      misses = 0;
    } catch (error) {
      if (!mine()) return;
      if (error.code === "offline" && ++misses < MAX_MISSES) {
        await comfy.wait(1000);
        continue;
      }
      if (error.code === "offline") return void Object.assign(J, { state: "", run: "", error: error.message }); // found again later
      return end(film, { error: lost(error) });
    }
    if (!mine()) return;
    if (answer.state === "working") {
      Object.assign(J, { done: answer.done, text: answer.text });
      J.tick();
      await comfy.wait(1000);
      continue;
    }
    if (answer.state === "stopped") return end(film, { text: "Stopped. Nothing was saved." });
    if (answer.state === "failed") return end(film, { error: lost({ code: answer.code, message: answer.error }) });
    end(film, { text: saved.text || "The film is ready.", notes: answer.notes || [] });
    await loadFiles(film);
    if (saved.upscale && answer.file && J.film === film && !S.readOnly) queueUpscale(answer.file, film);
    return;
  }
}

export async function startJoin() {
  if (J.state || S.readOnly || !S.film) return;
  const film = S.id;
  const upscale = Boolean(S.film.finish?.upscale);
  Object.assign(J, { ...IDLE, state: "starting", text: "Checking the film…", stopAsked: false });
  draw();
  try {
    const answer = await api("POST", "api/projects/" + film + "/film", { film: S.film, episode: J.episode });
    if (answer.blocked) {
      if (J.film === film) end(film, { blocked: answer.blocked });
      return;
    }
    const left = answer.left_out ? ", " + answer.left_out + " left out" : "";
    const saved = { run: answer.run, upscale, text: "Joined " + answer.clips + (answer.clips === 1 ? " clip" : " clips") + left + "." };
    remember(film, saved); // also when another film is open by now
    if (J.film !== film) return;
    Object.assign(J, { run: answer.run, state: "working", text: "Joining the film…" });
    draw();
    if (J.stopAsked) stopJoin();
    await follow(film, saved);
  } catch (error) {
    if (J.film === film) end(film, { error: error.message });
  }
}

export async function stopJoin() {
  if (!J.run) {
    J.stopAsked = true;
    return;
  }
  try {
    await api("DELETE", "api/projects/" + J.film + "/film/" + J.run);
  } catch (error) {
    J.error = "Could not stop: " + error.message;
    draw();
  }
}

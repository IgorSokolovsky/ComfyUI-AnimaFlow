// The open film: selection, undo, autosave, and what happens when the edit lock is lost.
import { api } from "./api.mjs";
import { clipAt, restingTime, timeline, total } from "./film.mjs";
import { ProjectLock, tokenFor } from "./lock.mjs";
import { dialogs, focusInside, host, hush, listen } from "./host.mjs";

const AUTOSAVE_MS = 2000;
const UNDO_LIMIT = 50;

export const S = {
  id: null, film: null, revision: 0,
  clip: null,            // id of the selected clip
  item: null,            // {kind, id} when a character, place or object is selected instead
  time: 0, playing: false, scale: 12, tab: "script",
  right: "clip",         // or "finish"
  readOnly: false, saveText: "", problem: null, // problem: {text, action: "takeover" | "reload"}
  said: null,            // the writer's last message: {text, blocked, undo, settings}
  work: null,            // {text, stop} while the writer is busy
  keyProblem: "",
  checks: {},            // from the server after each save: {clip id: {basis, notes: [{about, text}]}}
};

let lock = null;
let edits = 0;
let saved = 0;
let saving = null;
let stale = false;
let timer = null;
let undo = [];
let group = null;
let later = null;
const LONG = 120; // clips
const painters = [];

export const onDraw = (name, paint) => painters.push([name, paint]);
export function draw(except = []) {
  const focused = focusInside();
  for (const [name, paint] of painters) if (!except.includes(name)) paint();
  // A redraw that removes the focused control must not hand the keyboard to the canvas.
  if (focused && !focusInside()) ([...dialogs].at(-1) || host.root).focus({ preventScroll: true });
}

// Leaving a text box by clicking something redraws the page between press and release, and the click
// would be lost. So this kind of redraw waits until the click is over.
let pressed = false;
function drawAfterClick(except) {
  if (pressed) setTimeout(() => drawAfterClick(except), 20);
  else draw(except);
}

const COPIED = ["title", "type", "idea", "style", "shape", "minutes", "cast_size", "synopsis", "music", "characters", "places", "objects", "episodes", "scenes", "finish"];
const filmOf = (data) => Object.fromEntries(COPIED.map((name) => [name, data[name]]));

export const clips = () => S.film ? timeline(S.film) : [];
export const selected = () => { const all = clips(); return all.find((entry) => entry.clip.id === S.clip) || clipAt(all, S.time); };
export const dirty = () => Boolean(S.film) && edits !== saved;
export const canUndo = () => undo.length > 0 && !S.readOnly;

// Where the open film keeps its pictures, and the token that allows adding one.
export const filmUrl = () => "api/projects/" + S.id;
export const filmToken = () => tokenFor(S.id);

export function select(id, { keepTime = false } = {}) {
  const entry = clips().find((candidate) => candidate.clip.id === id);
  if (!entry) return;
  S.clip = id;
  S.item = null;
  S.said = null;
  if (!keepTime) S.right = "clip";
  if (!keepTime) S.time = S.playing ? entry.at : restingTime(entry);
  draw();
}

function settle() { // after a change the selected clip or the time may no longer exist
  const all = clips();
  const entry = all.find((candidate) => candidate.clip.id === S.clip) || clipAt(all, S.time);
  S.clip = entry ? entry.clip.id : null;
  if (entry && !S.playing && (S.time < entry.at || S.time >= entry.at + entry.clip.seconds)) S.time = restingTime(entry);
  S.time = Math.min(S.time, Math.max(0, total(all) - 0.01));
  if (S.item && !S.film[S.item.kind].some((row) => row.id === S.item.id)) S.item = null;
}

function touched(except, afterClick = false) {
  edits += 1;
  settle();
  clearTimeout(timer);
  if (!stale) {
    S.saveText = "Not saved yet";
    timer = setTimeout(save, AUTOSAVE_MS);
  }
  if (afterClick) drawAfterClick(except);
  else if (group && clips().length > LONG) {
    // Typing in a long film: the script and the timeline follow when the typing pauses.
    draw([...except, "left", "time"]);
    clearTimeout(later);
    later = setTimeout(() => draw(painters.map(([name]) => name).filter((name) => name !== "left" && name !== "time")), 250);
  } else draw(except);
}

// change(film) edits it in place. Edits with the same group (typing in one box) are undone together.
export function edit(change, { except = [], together = null, undoable = true, afterClick = false } = {}) {
  if (S.readOnly || !S.film) return false;
  if (undoable && (!together || together !== group)) {
    undo.push(JSON.stringify(S.film));
    if (undo.length > UNDO_LIMIT) undo.shift();
  }
  group = together;
  change(S.film);
  touched(except, afterClick);
  return true;
}

export function undoLast() {
  if (!canUndo()) return;
  S.film = JSON.parse(undo.pop());
  group = null;
  S.said = { text: "Undone." };
  touched([]);
}

export function forgetUndo() {
  undo = [];
  group = null;
}

export function save() {
  if (saving) return saving.then(() => dirty() && !stale && !S.readOnly ? save() : undefined);
  saving = write().finally(() => { saving = null; });
  return saving;
}

async function write() {
  clearTimeout(timer);
  const mine = lock;
  const count = edits;
  let news = false;
  if (!S.film || !mine || !mine.held || stale || !dirty()) return;
  S.saveText = "Saving…";
  draw(["left", "right", "ask", "time", "player", "item"]);
  try {
    const result = await api("PUT", "api/projects/" + S.id, { token: mine.token, revision: S.revision, fields: S.film });
    if (mine !== lock) return;
    S.revision = result.revision;
    news = JSON.stringify(result.checks) !== JSON.stringify(S.checks);
    S.checks = result.checks;
    saved = count;
    S.saveText = dirty() ? "Not saved yet" : "Saved";
    if (dirty()) timer = setTimeout(save, AUTOSAVE_MS);
  } catch (error) {
    if (mine !== lock) return;
    S.saveText = "Not saved";
    if (error.code === "lock_lost") return void mine.lost();
    if (error.code === "stale_revision") {
      stale = true;
      S.readOnly = true;
      S.problem = { text: error.message, action: "reload" };
      return void draw();
    }
    S.problem = { text: "Not saved: " + error.message, action: "" };
    timer = setTimeout(save, AUTOSAVE_MS * 4);
  }
  if (S.saveText === "Saved" && S.problem && !S.problem.action) S.problem = null;
  draw(["left", "right", "ask", news ? "" : "time", "player", "item"]);
}

function lockLost() {
  clearTimeout(timer);
  S.readOnly = true;
  S.playing = false;
  S.saveText = dirty() ? "Not saved" : "Read only";
  S.problem = { text: "This film was opened somewhere else, so changes here are not saved.", action: "takeover" };
  draw();
}

export function close() {
  hush(); // nothing may keep sounding while another film loads
  clearTimeout(timer);
  clearTimeout(later);
  const released = lock ? lock.release() : Promise.resolve();
  lock = null;
  Object.assign(S, { id: null, film: null, clip: null, item: null, time: 0, playing: false, right: "clip", readOnly: false, saveText: "", problem: null, said: null, work: null, checks: {} });
  edits = saved = 0;
  stale = false;
  forgetUndo();
  return released;
}

export async function load(id) {
  close();
  const next = new ProjectLock(id, lockLost);
  let held;
  let data;
  try {
    held = await next.acquire();
    data = await api("GET", "api/projects/" + id);
  } catch (error) {
    next.release();
    throw error;
  }
  if (lock) lock.release(); // another film was opened while this one loaded
  lock = next;
  Object.assign(S, { id, film: filmOf(data), checks: data.checks, revision: data.revision, readOnly: !held, saveText: held ? "Saved" : "Read only",
    problem: held ? null : { text: "This film is open in another tab. You can look, but changes here are not saved.", action: "takeover" } });
  settle();
}

export async function takeOver() {
  const unsaved = dirty();
  await lock.acquire(true);
  const data = await api("GET", "api/projects/" + S.id);
  if (data.revision !== S.revision && unsaved) {
    stale = true;
    S.problem = { text: "The other tab saved newer changes. Copy any text you want to keep, then load the saved version.", action: "reload" };
    return draw();
  }
  if (data.revision !== S.revision) {
    S.film = filmOf(data);
    S.checks = data.checks;
    S.revision = data.revision;
    forgetUndo();
  }
  Object.assign(S, { readOnly: false, problem: null, saveText: unsaved ? "Not saved yet" : "Saved" });
  settle();
  draw();
  await save();
}

// Installed while the editor is on the page.
export function watchPage() {
  listen(window, "pointerdown", () => { pressed = true; }, true);
  for (const name of ["pointerup", "pointercancel"]) listen(window, name, () => { setTimeout(() => { pressed = false; }); }, true);
  listen(window, "beforeunload", (event) => { if (dirty()) event.preventDefault(); });
  listen(window, "pagehide", () => { if (lock && !dirty()) lock.discard(); });
  listen(window, "pageshow", (event) => {
    // Restored from the back-forward cache: the lock was released on the way out.
    if (event.persisted && lock && !lock.held) lock.acquire().then((held) => { if (!held) lockLost(); }).catch(() => lockLost());
  });
}

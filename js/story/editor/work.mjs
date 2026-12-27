// Under the player: the takes of the selected clip and what can be done with them.
import { $, button, el, show } from "./dom.mjs";
import { M, busy, enqueue, keyOf, stateOf } from "./make.mjs";
import { openSetup } from "./setup.mjs";
import { S, draw, onDraw, selected } from "./store.mjs";
import { T, approve, approvedTake, clipSpec, loadTakes, sceneSpecs, shownTake, takesOf, videoUrl, warnings } from "./takes.mjs";
import { W } from "./workflows.mjs";
import { blockedText } from "./blocked.mjs";

const thumbs = new Map(); // take id to its still, so a redraw does not load it again
let painted = "";

function thumb(take) {
  if (!thumbs.has(take.id)) thumbs.set(take.id, el("video", { muted: true, preload: "metadata", tabIndex: -1, src: videoUrl(take) + "#t=0.5", attrs: { "aria-hidden": "true" } }));
  return thumbs.get(take.id);
}

// The selected clip has a take and none is approved yet: then Approve is the filled button.
export function waitingHere() {
  const entry = S.film && !S.readOnly && !busy() && !S.work ? selected() : null;
  return Boolean(entry && takesOf(entry.clip.id).length && !approvedTake(entry.clip));
}

// The progress of a running clip is over the player, so the strip only names what is going on.
function strip(clip, takes, shown, state) {
  const note = (text) => el("span", { className: "take empty", textContent: text });
  const group = (...content) => el("div", { className: "takes", attrs: { role: "group", "aria-label": "Takes of this clip" } }, ...content);
  if (!takes.length) return group(note(!state ? "No takes yet. The player shows a sketch." : state.waiting ? "Waiting" : "The first take is being made"));
  return group(takes.map((take) =>
    el("button", { type: "button", className: "take", attrs: { "aria-pressed": String(take === shown), "data-take": take.id }, on: { click: () => { T.shown[clip.id] = take.id; draw(); } } },
      thumb(take), el("small", {}, "Take " + take.n, take.id === clip.approved ? el("span", { className: "fine", textContent: " Approved" }) : null))), state?.waiting ? note("Waiting") : null);
}

function actions(entry, takes, shown, state) {
  const { clip, scene, number } = entry;
  if (S.readOnly) return [];
  const approved = shown && shown.id === clip.approved;
  const missing = sceneSpecs(S.film, S.id, scene.id);
  const open = missing.some((spec) => !stateOf(keyOf(spec))); // not all of them queued yet
  return [shown ? button(approved ? "Approved" : "Approve take " + shown.n, () => approve(clip.id, shown.id), waitingHere() ? "go" : "", { disabled: approved }) : null,
    state ? null : button(takes.length ? "Make another" : "Make this clip", () => enqueue([clipSpec(S.id, entry)])),
    missing.length > 1 && open ? button("Make scene " + number, () => enqueue(missing), "bare") : null];
}

function paint() {
  const box = $("work");
  const ready = Boolean(S.film && S.film.episodes.length);
  const entry = ready ? selected() : null;
  show(box, Boolean(entry));
  if (T.film !== S.id) loadTakes();
  if (!entry) return;
  const { clip } = entry;
  const takes = takesOf(clip.id);
  const shown = shownTake(clip);
  const key = keyOf(clipSpec(S.id, entry));
  const state = stateOf(key);
  const failed = !state && M.failed.get(key);
  const notes = warnings(entry, shown, S.checks);
  const next = JSON.stringify([clip.id, clip.approved, takes.map((take) => take.id), shown?.id, state?.waiting ?? null, failed, notes, S.readOnly, waitingHere(), Boolean(W.chosen.video), T.error, sceneSpecs(S.film, S.id, entry.scene.id).map((spec) => Boolean(stateOf(keyOf(spec)))), entry.number, entry.index]);
  if (next === painted && box.firstChild) return;
  painted = next;
  const focused = box.contains(document.activeElement) ? document.activeElement.textContent : null;
  box.replaceChildren(el("div", { className: "row apart nowrap" }, strip(clip, takes, shown, state), el("div", { className: "row nowrap" }, actions(entry, takes, shown, state))));
  box.append(...[
    failed ? failed.blocked ? blockedText(failed.blocked) : el("p", { className: "look small", attrs: { role: "alert" }, textContent: "Not made: " + failed.reason }) : null,
    ...notes.map((note) => el("p", { className: "look small", textContent: note })),
    T.error ? el("p", { className: "look small", textContent: T.error }) : null,
    !W.chosen.video && !S.readOnly ? el("div", { className: "row" }, el("span", { className: "soft small", textContent: "Choose a video workflow in Setup to make clips here." }), button("Open Setup", openSetup, "bare")) : null,
  ].filter(Boolean));
  if (focused !== null) Array.from(box.querySelectorAll("button")).find((node) => node.textContent === focused)?.focus({ preventScroll: true });
}

export function initWork() {
  painted = "";
  onDraw("work", paint);
}

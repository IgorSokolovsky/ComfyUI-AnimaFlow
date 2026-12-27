// Builds the editor once, opens and leaves films, and starts and stops it as its node comes and goes.
import { $, ask, el, icon, notice } from "./dom.mjs";
import { S, close, dirty, draw, load, onDraw, save, undoLast, watchPage } from "./store.mjs";
import { paintBar, paintProblem, paintSteps } from "./bar.mjs";
import { initAskBox } from "./askbox.mjs";
import { initDetails } from "./details.mjs";
import { initItem } from "./item.mjs";
import { initPlayer, setPlaying, step } from "./player.mjs";
import { initPrompt } from "./prompt.mjs";
import { initScript } from "./script.mjs";
import { initStart, showFilms } from "./start.mjs";
import { initTimeline, stopTrim } from "./timeline.mjs";
import { openFilms } from "./films.mjs";
import { aim, endGuide, guideOpen, hideGuide, startGuide, watchGuide } from "./guide.mjs";
import { leaveFull } from "./full.mjs";
import { closeDialogs, dialogs, host, hush, listen, unlisten } from "./host.mjs";
import { isolate, keyAction, targetState } from "./events.mjs";
import { loadSettings } from "./settings.mjs";
import { watchTimelineWheel } from "./wheel.mjs";
import { filmBusy, stopAll, stopFilm } from "./make.mjs";
import { watchSetup } from "./setup.mjs";
import { closeMenu, menuShown } from "./menu.mjs";
import { J, forgetJoin, openJoin } from "./join.mjs";
import { chooseWorkflow, loadWorkflows } from "./workflows.mjs";
import { onCapture } from "../run.mjs";
import { T } from "./takes.mjs";
import { initWork } from "./work.mjs";

let opening = 0;
let guideSeen = true;
let remember = () => {}; // keeps the open film's id in the node
let unwatch = [];

async function leave() {
  if (S.work && !await ask("The writer is still working. Leave and lose the part it is writing now?", "Leave")) return false;
  if (filmBusy(S.id) && !await ask("Something is still being made. Leave and stop it?", "Stop and leave")) return false;
  if (dirty() && !S.readOnly) await save();
  if (dirty() && !await ask("This film has unsaved changes. Leave and lose them?", "Leave without saving")) return false;
  if (S.id) stopFilm(S.id);
  return true;
}

async function showHome() {
  draw();
  try {
    await showFilms();
  } catch (error) {
    notice(error.message);
  }
}

// To the start form. The node forgets the film.
async function home() {
  if (!await leave()) return;
  opening += 1;
  close();
  remember(null);
  notice("");
  await showHome();
}

async function openFilm(id, { quiet = false } = {}) {
  if (!quiet && !await leave()) return;
  const mine = ++opening;
  notice("");
  try {
    await load(id);
  } catch (error) {
    if (quiet) throw error;
    notice(error.message);
    await showHome();
    return;
  }
  if (mine !== opening) return;
  draw();
}

const films = () => openFilms({
  open: openFilm,
  create: home,
  removing: async (id) => { stopFilm(id); if (id === S.id) { opening += 1; await close(); remember(null); await showHome(); } },
});

function offerGuide() { // once, when the first film is ready to look at
  if (guideSeen || S.work || !S.film || !S.film.scenes.some((scene) => scene.clips.length) || dialogs.size || !host.root.isConnected) return;
  guideSeen = true;
  startGuide();
}

function onKey(event) {
  const action = keyAction(event, { ...targetState(event.target), dialogOpen: dialogs.size > 0, guideOpen: guideOpen(), full: host.full });
  if (!action) return;
  event.preventDefault();
  if (action === "close-guide") return endGuide();
  if (action === "leave-full") {
    if (S.playing) setPlaying(false);
    if (menuShown()) return; // Escape closed the menu
    leaveFull();
    return draw();
  }
  if (!S.film) return;
  if (action === "save") return save();
  if (action === "undo") return undoLast();
  if (!S.film.episodes.length) return;
  if (action === "play") return setPlaying(!S.playing);
  step(action === "next" ? 1 : -1);
}

const part = (tag, id, className = "", properties = {}, ...children) => el(tag, { id, className, ...properties }, ...children);
const area = (tag, id, className, label, ...children) => part(tag, id, className, { attrs: { "aria-label": label } }, ...children);

function page() {
  const play = el("button", { type: "button", id: "play", className: "play", attrs: { "aria-label": "Play" } });
  const stage = part("div", "stage", "stage", {},
    el("div", { className: "frame" }, part("div", "screen", "screen", { hidden: true }), part("div", "videos", "videos", { hidden: true }), part("div", "tag", "tag", { hidden: true }),
      part("div", "caption", "caption", { hidden: true }), part("div", "making", "overlay", { hidden: true })),
    part("div", "begin", "start", { hidden: true }));
  const transport = part("div", "transport", "transport", { hidden: true }, part("div", "keys", "keys", {}, play),
    el("span", { className: "clock" }, part("b", "now", "", { textContent: "0:00" }), part("span", "length")),
    el("input", { type: "range", id: "scrub", min: 0, step: 0.1, attrs: { "aria-label": "Position in the film" } }),
    part("div", "mode", "seg", { attrs: { role: "group", "aria-label": "What the player shows" } }));
  return el("div", { className: "wtn wtn-studio editor", attrs: { tabindex: "-1" } },
    part("header", "bar", "bar"),
    el("div", { className: "messages" }, part("div", "notice", "message", { hidden: true, attrs: { role: "alert" } }), part("div", "problem", "message", { hidden: true, attrs: { role: "status" } })),
    el("div", { className: "desk" }, area("section", "left", "side", "Script and cast"),
      el("div", { className: "centre" }, stage, transport, area("section", "work", "work", "Takes"), area("section", "ask", "ask", "Talk to the writer")),
      area("section", "right", "side", "Clip")),
    area("section", "time", "time", "Timeline"),
    part("div", "steps", "steps"),
    part("div", "ring", "guide-ring", { hidden: true }),
    part("div", "guide", "guide", { hidden: true, attrs: { role: "dialog", "aria-label": "Guide" } }));
}

export function buildEditor() {
  if (host.root) return host.root;
  host.root = page();
  host.keys = onKey;
  isolate(host.root, onKey);
  $("play").append(icon("play"));
  onDraw("remember", () => { if (S.id) remember(S.id); });
  onDraw("join", () => { if (J.film !== S.id) openJoin(S.id); }); // before the bar, which reads it
  onDraw("bar", () => paintBar({ films }));
  onDraw("problem", () => paintProblem(() => openFilm(S.id, { quiet: true }).catch((error) => notice(error.message))));
  onDraw("steps", paintSteps);
  initStart(openFilm);
  initPlayer();
  initWork();
  initAskBox();
  initScript();
  initDetails();
  initPrompt();
  initItem();
  initTimeline();
  onDraw("offer", offerGuide);
  return host.root;
}

// The editor is now on the page.
export function startEditor(keep) {
  remember = keep;
  unlisten();
  watchPage();
  watchGuide();
  watchTimelineWheel(host.root);
  listen(document, "fullscreenchange", () => {
    if (host.full && document.fullscreenElement !== host.root) {
      if (S.playing) setPlaying(false);
      leaveFull();
      draw();
    }
    aim();
  });
  listen(document, "visibilitychange", () => {
    if (!document.hidden) return;
    if (S.playing) setPlaying(false);
    hush();
  });
  unwatch = [watchSetup(), onCapture((kind, found) => chooseWorkflow(kind, { source: "stored", name: found.name, ready: found.output }))];
}

export async function openWanted(id) {
  loadWorkflows().catch((error) => notice(error.message));
  try {
    const settings = await loadSettings();
    guideSeen = Boolean(settings.values.guide_seen);
  } catch (error) {
    notice(error.message);
  }
  if (S.film && (S.id === id || dirty())) { // kept because it could not be saved
    draw();
    if (S.id !== id) notice("This film has unsaved changes. Open the node's own film from the film list once it is saved.");
    return;
  }
  if (!id) return showHome();
  try {
    await openFilm(id, { quiet: true });
  } catch (error) {
    if (error.code === "not_found") remember(null);
    await showHome();
    notice(error.message);
  }
}

// What must happen at once when the editor leaves the page.
export function pauseEditor() {
  remember = () => {};
  host.epoch += 1;
  opening += 1;
  for (const stop of unwatch.splice(0)) stop();
  closeMenu();
  stopAll();
  stopTrim();
  if (S.playing) setPlaying(false);
  hush();
  T.film = null; // the takes and finished films are listed again when the editor comes back
  forgetJoin();
  S.work = null;
  S.item = null;
  hideGuide();
  closeDialogs();
  leaveFull();
}

// Saves and lets the film go. A film that cannot be saved stays in memory.
export async function stopEditor() {
  if (dirty() && !S.readOnly) await save();
  const unsaved = dirty() && !S.readOnly;
  unlisten();
  if (unsaved) watchPage();
  else await close();
}


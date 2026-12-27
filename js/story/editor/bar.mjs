// The top bar with the next step, the message strip, and the steps line under the timeline.
import { $, ask, button, el, iconButton, notice, show } from "./dom.mjs";
import { S, canUndo, draw, edit, select, takeOver, undoLast } from "./store.mjs";
import { hasPrompt, missing, timeline } from "./film.mjs";
import { T, approvedCount, approvedTake, clipStep, sceneSpecs } from "./takes.mjs";
import { waitingHere } from "./work.mjs";
import { J } from "./join.mjs";
import { busy, enqueue, missingJobs, statusLine, stopAll } from "./make.mjs";
import { openSetup } from "./setup.mjs";
import { W } from "./workflows.mjs";
import { enterFull, leaveFull } from "./full.mjs";
import { startGuide } from "./guide.mjs";
import { setPlaying } from "./player.mjs";
import { host } from "./host.mjs";
import { setOpen } from "./sections.mjs";
import { openSettings } from "./settings.mjs";
import { openMyCharacters } from "./mine.mjs";
import { stepsModel } from "./summaries.mjs";
import { writeFilm, writePrompts } from "./writer.mjs";

function nextStep() {
  if (busy()) return button("Stop", () => stopAll(), "stop");
  const next = S.film.episodes.length && !S.readOnly && !S.work ? missing(S.film) : null;
  if (!next) return nextPicture();
  const many = S.film.episodes.length > 1;
  const begun = S.film.scenes.some((scene) => scene.episode === S.film.episodes[next.episode].id);
  return button(begun || next.episode === 0 ? "Continue writing" : "Write episode " + (next.episode + 1) + (many ? " of " + S.film.episodes.length : ""), writeFilm, "go");
}

// Once the film is written, the next step is its missing pictures.
export function pictureStep(film, filmId, chosen) {
  const jobs = missingJobs(film, filmId);
  if (!jobs.length) return null;
  if (jobs.some((job) => !chosen[job.needs])) return { label: "Choose your picture workflows", jobs: null };
  return { label: "Make " + jobs.length + " missing picture" + (jobs.length === 1 ? "" : "s"), jobs };
}

function nextPicture() {
  if (S.readOnly || S.work || !S.film.scenes.length) return null;
  const step = pictureStep(S.film, S.id, W.chosen);
  if (!step) return nextPrompts() || nextClips();
  return button(step.label, () => step.jobs ? enqueue(step.jobs) : openSetup(), "go");
}

// With the pictures chosen, the video prompts are written scene by scene.
function nextPrompts() {
  const index = S.film.scenes.findIndex((scene) => scene.clips.some((clip) => !hasPrompt(clip)));
  if (index < 0) return null;
  const ids = S.film.scenes[index].clips.filter((clip) => !hasPrompt(clip)).map((clip) => clip.id);
  return button("Write the prompts of scene " + (index + 1), () => {
    setOpen("prompt", true);
    S.item = null;
    S.clip = ids[0];
    writePrompts(ids);
  }, "go");
}

function nextClips() {
  const step = T.loaded ? clipStep(S.film, W.chosen) : null;
  if (!step) return join();
  const run = { setup: openSetup, scene: () => enqueue(sceneSpecs(S.film, S.id, step.scene)), jump: () => select(step.clip) }[step.action];
  return button(step.label, run, "go");
}

// With every clip approved the film can be joined. The Finish panel holds the button that starts it.
export function joinStep({ total, approved, joined, joining, open }) {
  return total > 0 && approved === total && !joined && !joining && !open ? "Join the film" : "";
}

const showFinish = () => {
  S.item = null;
  S.right = "finish";
  draw();
};

function join() {
  if (!T.loaded || !J.loaded) return null;
  const label = joinStep({ total: timeline(S.film).length, approved: approvedCount(S.film), joined: J.files.length > 0, joining: Boolean(J.state), open: S.right === "finish" });
  return label ? button(label, showFinish, "go") : null;
}

// While the selected take waits for a decision, the filled button is under the player.
const topStep = () => waitingHere() ? el("span", { className: "soft small", textContent: "Approve this take, or make it again" }) : nextStep();

// does: {films()} opens the list of films.
export function paintBar(does) {
  const bar = $("bar");
  const written = Boolean(S.film && S.film.episodes.length);
  const label = document.activeElement && bar.contains(document.activeElement) ? document.activeElement.getAttribute("aria-label") || document.activeElement.textContent : null;
  const full = host.full ? "Back to the canvas" : "Full screen";
  bar.replaceChildren(button((S.film ? S.film.title || "Film without a title" : "Your films") + " ▾", does.films, "bare film", { title: "Your films" }),
    el("span", { id: "save-text", className: "soft small", textContent: S.saveText }),
    el("div", { className: "row end nowrap" }, button("My characters", () => { openMyCharacters(); }, "bare", { id: "my-characters" }),
      written ? iconButton("undo", "Undo", undoLast, { disabled: !canUndo() }) : null,
      written ? iconButton("guide", "Guide", startGuide) : null, iconButton("settings", "Settings", openSettings),
      iconButton("full", full, () => { if (S.playing) setPlaying(false); (host.full ? leaveFull : enterFull)(); draw(); }), written ? topStep() : busy() ? button("Stop", () => stopAll(), "stop") : null));
  if (label) Array.from(bar.querySelectorAll("button")).find((node) => (node.getAttribute("aria-label") || node.textContent) === label)?.focus({ preventScroll: true });
}

export function paintProblem(reload) {
  const box = $("problem");
  const parts = [];
  if (S.problem) {
    parts.push(el("span", { textContent: S.problem.text }));
    if (S.problem.action === "takeover") parts.push(button("Edit here instead", () => takeOver().catch((error) => notice(error.message))));
    if (S.problem.action === "reload") {
      parts.push(button("Load the saved version", async () => {
        if (await ask("Load the saved version? Changes on this screen that are not saved will be lost.", "Load it")) await reload();
      }));
    }
  } else if (S.keyProblem) {
    parts.push(el("span", { textContent: S.keyProblem }), button("Open Settings", openSettings));
  }
  box.replaceChildren(...parts);
  show(box, parts.length > 0);
}

function showClips() {
  const all = timeline(S.film);
  const found = all.find(({ clip }) => !approvedTake(clip));
  if (found) select(found.clip.id);
}

function showPrompts() {
  const clips = S.film.scenes.flatMap((scene) => scene.clips);
  const first = clips.find((clip) => !hasPrompt(clip));
  setOpen("prompt", true);
  S.item = null;
  if (first) S.clip = first.id;
  draw();
  $("right").querySelector("[data-sec=prompt]")?.scrollIntoView({ block: "nearest" });
}

const tab = (name) => () => { S.tab = name; draw(); };

export function paintSteps() {
  const box = $("steps");
  if (!S.film || !S.film.episodes.length) return box.replaceChildren();
  const model = stepsModel(S.film);
  const place = Array.from(box.querySelectorAll("button")).indexOf(document.activeElement);
  const one = (name, { text, done }, go) => el("button", { type: "button", on: { click: go } }, el("b", { textContent: name }), el("span", { className: done ? "fine" : "soft", textContent: text }));
  const total = timeline(S.film).length;
  const approved = approvedCount(S.film);
  box.replaceChildren(one("Story", model.story, tab("script")), one("Pictures", model.pictures, tab("library")), one("Prompts", model.prompts, showPrompts),
    one("Clips", { text: approved + " of " + total, done: total > 0 && approved === total }, showClips),
    one("Film", { text: J.state ? "Joining" : J.files.length ? "Joined" : "Not joined", done: !J.state && J.files.length > 0 }, showFinish),
    el("p", { className: "soft small", attrs: { role: "status", "data-id": "making-line" }, textContent: busy() ? statusLine() : S.work ? S.work.text : statusLine() || "The writer is not busy." }));
  if (place >= 0) box.querySelectorAll("button")[place].focus({ preventScroll: true });
}

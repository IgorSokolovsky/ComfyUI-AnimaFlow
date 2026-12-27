// The timeline: scenes, clips and speech in order, with the playhead.
import { $, button, el, iconButton } from "./dom.mjs";
import { byId, finishOf, hasPrompt, hue, pictureUrl, setLength, shots, total, uses, voiceColour } from "./film.mjs";
import { S, clips, edit, filmUrl, onDraw, select } from "./store.mjs";
import { landed, seek } from "./player.mjs";
import { keyOf, stateOf } from "./make.mjs";
import { bar } from "./makeview.mjs";
import { approvedTake, chosenTake, clipSpec, warnings } from "./takes.mjs";
import { address } from "./api.mjs";
import { host } from "./host.mjs";
import { localX, scaleOf } from "./geometry.mjs";

const WAITING = 6; // seconds of width for a scene that has no clips yet
const px = (seconds) => seconds * S.scale + "px";
let reel = null;
let head = null;
let trimming = null; // {stop} while the end of a clip is dragged

export function follow() {
  if (!head) return;
  const x = S.time * S.scale;
  head.style.left = x + "px";
  if (S.playing && (x < reel.scrollLeft || x > reel.scrollLeft + reel.clientWidth - 60)) reel.scrollLeft = x - 60;
}

function clipBlock(entry) {
  const { scene, clip, number, index } = entry;
  const dim = S.item && !uses(entry, S.item.kind, S.item.id);
  const place = byId(S.film.places, scene.place);
  const view = place && place.picture ? { "--view": "url(\"" + address(pictureUrl(filmUrl(), place.picture)) + "\")" } : {};
  const notes = [...notesOf(clip).map((note) => note.text), ...warnings(entry, chosenTake(clip), S.checks)];
  const state = stateText(clip);
  const key = keyOf(clipSpec(S.id, entry));
  const job = stateOf(key);
  return el("button", { type: "button", className: "clip " + scene.light + " " + state.name + (notes.length ? " warned" : "") + (dim ? " away" : "") + (view["--view"] ? " pictured" : ""), title: notes.join("\n"),
    style: { left: px(entry.at), width: "calc(" + px(clip.seconds) + " - 2px)", "--hue": hue(S.film, scene), ...view },
    attrs: { "aria-pressed": String(!S.item && clip.id === S.clip), "aria-label": "Scene " + number + ", clip " + (index + 1) + ": " + clip.what + (state.label ? ". " + state.label : "") + (notes.length ? ". Has a warning" : ""), "data-clip": clip.id },
    on: { click: () => select(clip.id) } }, job ? null : clip.what, clip.cuts.map((cut) => el("i", { className: "cut", style: { left: px(cut.at) } })),
  job ? [bar(key, job), el("span", { className: "queued", textContent: job.waiting ? "Queued" : "Making" })] : null);
}

function stateText(clip) {
  if (approvedTake(clip)) return { name: "approved", label: "Approved" };
  if (chosenTake(clip)) return { name: "made", label: "Made" };
  return hasPrompt(clip) ? { name: "written", label: "Prompt written" } : { name: "sketch", label: "" };
}

const notesOf = (clip) => (S.checks[clip.id] || { notes: [] }).notes;

// The end of the selected clip can be dragged. The film follows when it is let go, as one change.
function trimHandle(entry) {
  const { clip, at } = entry;
  const label = el("span");
  const handle = el("div", { className: "trim", title: "Drag to change the length", attrs: { "aria-hidden": "true" }, style: { left: px(at + clip.seconds) }, on: { pointerdown: (event) => {
    if (event.button) return;
    event.preventDefault();
    const block = reel.querySelector("[data-clip=\"" + clip.id + "\"]");
    const [from, scrolled, scale] = [event.clientX, reel.scrollLeft, scaleOf(reel)];
    let seconds = clip.seconds;
    const move = (now) => {
      seconds = Math.min(15, Math.max(4, Math.round(clip.seconds + ((now.clientX - from) / scale + reel.scrollLeft - scrolled) / S.scale)));
      block.style.width = "calc(" + px(seconds) + " - 2px)";
      handle.style.left = px(at + seconds);
      label.textContent = seconds + " s";
    };
    const stop = (keep) => {
      for (const [name, action] of Object.entries(actions)) removeEventListener(name, action, true);
      trimming = null;
      if (keep && seconds !== clip.seconds && edit((film) => {
        for (const scene of film.scenes) {
          const own = byId(scene.clips, clip.id);
          if (own) setLength(own, seconds);
        }
      })) return;
      paint();
    };
    const actions = { pointermove: move, pointerup: () => stop(true), pointercancel: () => stop(false),
      keydown: (key) => { if (key.key === "Escape") { key.stopPropagation(); stop(false); } } };
    trimming = { stop };
    handle.classList.add("held");
    move(event);
    for (const [name, action] of Object.entries(actions)) addEventListener(name, action, true);
  } } }, label);
  return handle;
}

function speechBlock(entry) {
  return shots(entry.clip).filter(({ shot }) => shot.line && shot.line.text.trim()).map(({ shot: { line }, at, seconds }) => {
    const person = byId(S.film.characters, line.who);
    return el("div", { className: "say", textContent: line.text, title: (person ? person.name + ": " : "") + line.text,
      style: { "--who": voiceColour(S.film, line.who), left: px(entry.at + at + seconds * 0.08), width: px(seconds * 0.86) } });
  });
}

function sceneBlocks(all) {
  let end = 0;
  return S.film.scenes.map((scene, index) => {
    const own = all.filter((entry) => entry.scene.id === scene.id);
    const start = own.length ? own[0].at : end;
    const width = own.length ? own.reduce((sum, entry) => sum + entry.clip.seconds, 0) : WAITING;
    end = start + width;
    return { scene, start, width, written: own.length > 0, name: index + 1 + ". " + scene.name };
  });
}

function zoom(factor) {
  const length = total(clips());
  S.scale = factor === "fit" && length ? Math.max(0.5, (reel.clientWidth - 16) / length) : Math.min(40, Math.max(0.5, S.scale * factor));
  paint();
  reel.scrollLeft = S.time * S.scale - reel.clientWidth / 2;
}

function scrub(event) {
  if (event.button) return;
  event.preventDefault();
  host.root.focus({ preventScroll: true });
  const move = (at) => seek((localX(at.clientX, reel.getBoundingClientRect().left, scaleOf(reel)) + reel.scrollLeft) / S.scale);
  const end = () => {
    removeEventListener("pointermove", move, true);
    removeEventListener("pointerup", end, true);
    removeEventListener("pointercancel", end, true);
    if (!S.playing) landed();
  };
  move(event);
  addEventListener("pointermove", move, true);
  addEventListener("pointerup", end, true);
  addEventListener("pointercancel", end, true);
}

function summary(all) {
  const written = all.filter(({ clip }) => hasPrompt(clip)).length;
  const look = all.filter((entry) => notesOf(entry.clip).length || warnings(entry, chosenTake(entry.clip), S.checks).length).length;
  return all.length + (all.length === 1 ? " clip" : " clips") + (written ? ", " + (written === all.length ? "all" : written) + " with a prompt" : ", all sketches") + (look ? ", " + look + " to check" : "");
}

function paint() {
  if (trimming) return; // drawn when the clip is let go
  const box = $("time");
  const all = clips();
  box.classList.toggle("empty", !S.film || !S.film.scenes.length);
  if (!S.film || !S.film.scenes.length) {
    reel = head = null;
    box.replaceChildren(el("p", { className: "soft", textContent: "Your scenes land here, in order." }));
    return;
  }
  const left = reel ? reel.scrollLeft : 0;
  const focused = document.activeElement && document.activeElement.dataset.clip;
  const scenes = sceneBlocks(all);
  // Scenes without clips are drawn after the written ones, so times on the timeline stay true.
  let extra = total(all);
  for (const block of scenes) if (!block.written) { block.start = extra; extra += WAITING; }
  head = el("div", { className: "head" });
  const tune = finishOf(S.film).track || S.film.music;
  reel = el("div", { className: "reel" }, el("div", { className: "track", style: { width: px(extra) } },
    el("div", { className: "lane scenes", on: { pointerdown: scrub } }, scenes.map((block) =>
      el("div", { className: "scene", textContent: block.name, title: block.name, style: { left: px(block.start), width: "calc(" + px(block.width) + " - 2px)" } }))),
    el("div", { className: "lane pictures" }, all.map(clipBlock), all.filter(({ clip }) => clip.id === S.clip && !S.item && !S.readOnly && !S.playing).map(trimHandle), scenes.filter((block) => !block.written).map((block) =>
      el("div", { className: "clip unwritten", textContent: "Not written yet", style: { left: px(block.start), width: "calc(" + px(block.width) + " - 2px)" } }))),
    el("div", { className: "lane speech" }, all.map(speechBlock)),
    el("div", { className: "lane music" }, tune ? el("div", { className: "tune", textContent: tune, title: tune, style: { width: px(total(all)) } }) : null), head));
  box.replaceChildren(
    el("div", { className: "timebar" }, el("div", { className: "legend soft small" }, [["plan", "Sketch"], ["written", "Prompt written"], ["made", "Made"], ["approved", "Approved"], ["warned", "Has a warning"]].map(([name, text]) => el("span", {}, el("i", { className: name }), text))),
      el("span", { className: "soft small", textContent: summary(all) }),
      el("div", { className: "row" }, button("Fit", () => zoom("fit"), "bare small"), iconButton("minus", "Zoom out", () => zoom(0.74)), iconButton("plus", "Zoom in", () => zoom(1.35)))),
    el("div", { className: "names" }, el("div", { className: "scenes" }), el("div", { className: "pictures", textContent: "Clips" }), el("div", { className: "speech", textContent: "Speech" }), el("div", { className: "music", textContent: "Music" })), reel);
  reel.scrollLeft = left;
  follow();
  const pressed = reel.querySelector("[aria-pressed=true]");
  if (focused && pressed) pressed.focus({ preventScroll: true });
  if (pressed && !S.playing) {
    const start = pressed.offsetLeft;
    if (start < reel.scrollLeft || start + 60 > reel.scrollLeft + reel.clientWidth) reel.scrollLeft = start - 80;
  }
}

export function stopTrim() {
  trimming?.stop(false);
}

export function initTimeline() {
  onDraw("time", paint);
}

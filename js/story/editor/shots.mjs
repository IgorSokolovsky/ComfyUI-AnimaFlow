// The fields of one shot, and the edits every part of the clip details uses.
import { $, button, el, field, select as choose } from "./dom.mjs";
import { CAMERAS, FRAMINGS, WORDS_PER_SECOND, byId, shots, words } from "./film.mjs";
import { S, edit } from "./store.mjs";

export const SMALL = ["right"]; // while typing, only this side must not be drawn again
const MAX_CUTS = 8;

export function area(value, change, limit = 4000, placeholder = "") {
  return el("textarea", { value, maxLength: limit, placeholder, on: { input: (event) => change(event.target.value) } });
}

export function segments(label, options, value, change) {
  return el("div", { attrs: { role: "group", "aria-label": label } }, el("span", { className: "label", textContent: label }),
    el("div", { className: "seg" }, options.map(([id, name]) => el("button", { type: "button", textContent: name, attrs: { "aria-pressed": String(id === value) }, on: { click: () => change(id) } }))));
}

export function onClip(id, change, options) {
  edit((film) => {
    for (const scene of film.scenes) {
      const clip = byId(scene.clips, id);
      if (clip) change(clip, scene);
    }
  }, options);
}

export const typing = (name, id) => ({ except: SMALL, together: name + id });
const current = (id) => byId(S.film.scenes.flatMap((scene) => scene.clips), id);

function room({ shot, seconds }) {
  const count = shot.line ? words(shot.line.text) : 0;
  const fits = Math.round(seconds * WORDS_PER_SECOND);
  return count > fits ? { className: "note look", textContent: "Too long: " + count + " words, and about " + fits + " fit in " + Math.round(seconds * 10) / 10 + " seconds." }
    : { className: "note soft", textContent: count + " of about " + fits + " words" };
}

// The fields of one shot. index 0 is the clip's own first shot, the others are cuts.
export function shotFields(clip, { index, shot }, people, notes) {
  const onShot = (change, options) => onClip(clip.id, (own) => change(index ? own.cuts[index - 1] : own, own), options);
  const key = clip.id + "-" + index;
  const speaker = choose([["", "Nobody"], ...people, ...(shot.line && !shot.line.who ? [["?", "Unknown voice"]] : [])], shot.line ? shot.line.who || "?" : "", (who) => {
    onShot((own, whole) => {
      own.line = who ? { who: who === "?" ? "" : who, text: own.line ? own.line.text : "" } : null;
      if (byId(S.film.characters, who) && !whole.who.includes(who)) whole.who.push(who);
    });
    const line = $("right").querySelector("[data-id=\"line-" + key + "\"]");
    if (who && line) line.focus();
  });
  let line = null;
  if (shot.line) {
    const note = el("p", room(shots(clip)[index]));
    notes.push(() => Object.assign(note, room(shots(current(clip.id))[index])));
    const said = area(shot.line.text, (value) => {
      onShot((own) => { own.line.text = value; }, typing("line", key));
      Object.assign(note, room(shots(current(clip.id))[index]));
    });
    said.dataset.id = "line-" + key;
    line = field("Dialogue", said, note);
  }
  const change = (name) => (value) => onShot((own) => { own[name] = value; });
  return [field("What happens", area(shot.what, (value) => onShot((own) => { own.what = value; }, typing("what", key)))), field("Who speaks", speaker), line,
    segments("Framing", FRAMINGS, shot.framing, change("framing")), field("Camera", choose(CAMERAS, shot.camera, change("camera")))];
}

export function cutGroup(clip, entry, people, notes) {
  const { index, at } = entry;
  const every = shots(clip);
  const start = el("input", { type: "number", value: at, min: 0.5, max: clip.seconds - 0.5, step: 0.5, className: "short" });
  start.addEventListener("change", () => {
    const [low, high] = [every[index - 1].at + 0.5, (every[index + 1] ? every[index + 1].at : clip.seconds) - 0.5];
    const value = Math.min(high, Math.max(low, Math.round(Number(start.value) * 10) / 10 || low));
    onClip(clip.id, (own) => { own.cuts[index - 1].at = Math.max(value, 0.1); }, { afterClick: true });
  });
  return el("div", { className: "group" }, el("div", { className: "row apart" }, el("h3", { textContent: "Shot " + (index + 1) }),
    button("Remove", () => onClip(clip.id, (own) => own.cuts.splice(index - 1, 1)), "bare")), field("Starts at second", start), shotFields(clip, entry, people, notes));
}

export function addShot(clip) {
  const last = shots(clip).at(-1);
  const add = () => {
    onClip(clip.id, (own) => own.cuts.push({ at: Math.round(last.at + last.seconds / 2), what: "", line: null, framing: own.framing === "close" ? "medium" : "close", camera: "still" }));
    const boxes = $("right").querySelectorAll("[data-shots] > .group");
    boxes[boxes.length - 1].querySelector("textarea").focus();
  };
  return el("div", {}, button("Add a shot", add, "", { disabled: last.seconds < 2 || clip.cuts.length >= MAX_CUTS }), el("p", { className: "note soft", textContent: "A hard cut to another view, inside this clip." }));
}

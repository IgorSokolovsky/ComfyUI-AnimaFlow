// The left side: the script, or the cast, places and objects.
import { $, button, el, image } from "./dom.mjs";
import { byId, clipAt, newId, pictureUrl, shots, voiceColour } from "./film.mjs";
import { S, clips, draw, edit, filmUrl, onDraw, select } from "./store.mjs";
import { addCharacter } from "./people.mjs";
import { scaleOf } from "./geometry.mjs";
import { itemNote } from "./summaries.mjs";
import { keyOf, stateOf } from "./make.mjs";
import { bar as jobBar } from "./makeview.mjs";
import { setupPanel } from "./setup.mjs";

let marked = "";

// Marks the line that is playing, and keeps it in view.
export function markLine() {
  const entry = S.item ? null : clipAt(clips(), S.time);
  const id = entry ? entry.clip.id : "";
  if (id === marked) return;
  marked = id;
  const side = $("left");
  for (const row of side.querySelectorAll("[data-line]")) {
    const now = row.dataset.line === id;
    row.classList.toggle("now", now);
    if (!now) continue;
    const top = (row.getBoundingClientRect().top - side.getBoundingClientRect().top) / scaleOf(side);
    if (top < 0 || top + row.offsetHeight > side.clientHeight) side.scrollTop += top - 80;
  }
}

function clipRow({ clip }) {
  return el("button", { type: "button", attrs: { "data-line": clip.id }, on: { click: () => select(clip.id) } },
    shots(clip).map(({ shot: { what, line } }) => {
      const speaker = line && byId(S.film.characters, line.who);
      return [el("span", { className: "what", textContent: what || "Nothing described yet" }),
        line && line.text.trim() ? el("q", { style: { "--who": voiceColour(S.film, line.who) } }, speaker ? el("b", { textContent: speaker.name }) : null, line.text) : null];
    }));
}

function script() {
  const all = clips();
  const parts = [];
  if (S.film.synopsis) parts.push(el("details", {}, el("summary", { textContent: "Story in short" }), el("p", { textContent: S.film.synopsis })));
  S.film.episodes.forEach((episode, index) => {
    const scenes = S.film.scenes.filter((scene) => scene.episode === episode.id);
    if (S.film.episodes.length > 1) {
      parts.push(el("div", { className: "episode" }, el("h2", { textContent: "Episode " + (index + 1) + ": " + episode.title }),
        scenes.length ? null : el("p", { className: "soft small", textContent: episode.summary })));
    }
    parts.push(el("ol", { className: "script" }, scenes.map((scene) => el("li", {},
      el("h3", { textContent: S.film.scenes.indexOf(scene) + 1 + ". " + scene.name }),
      scene.clips.length ? all.filter((entry) => entry.scene.id === scene.id).map(clipRow) : el("p", { className: "soft small", textContent: scene.summary })))));
  });
  return parts;
}

const KINDS = [["characters", "People", "Add a character"], ["places", "Places", "Add a place"], ["objects", "Objects", "Add an object"]];

export function openItem(kind, id) {
  S.tab = "library";
  S.item = { kind, id };
  S.playing = false;
  S.said = null;
  draw();
}

function addThing(kind) {
  const row = { id: newId(), name: "", look: "" };
  edit((film) => film[kind].push(row));
  openItem(kind, row.id);
}

function tile(kind, row) {
  const person = kind === "characters";
  const note = itemNote(kind, row);
  const name = (row.name || "No name yet") + (row.age && row.age.trim() ? ", " + row.age : "");
  const jobs = [false, true].map((sheet) => keyOf({ film: S.id, id: row.id, sheet })).map((key) => [key, stateOf(key)]).filter(([, state]) => state);
  const [key, state] = jobs.find(([, found]) => !found.waiting) || jobs[0] || [];
  return el("li", {}, el("button", { type: "button", className: "tile", title: row.look, on: { click: () => openItem(kind, row.id) } },
    el("span", { className: "pic" + (person ? " tall" : "") + (row.picture ? "" : " need") }, row.picture ? image(pictureUrl(filmUrl(), row.picture)) : null),
    state ? jobBar(key, state) : null,
    el("b", { textContent: name }), state ? el("small", { className: "fine", textContent: state.waiting ? "Waiting" : "Making" })
      : note ? el("small", { className: note.look ? "look" : "soft", textContent: note.text }) : null));
}

function library() {
  return KINDS.map(([kind, title, add]) => el("section", { className: "kind" }, el("h3", { textContent: title }),
    el("ul", { className: "lib" + (kind === "characters" ? "" : " two") }, S.film[kind].map((row) => tile(kind, row))),
    S.readOnly ? null : button(add, () => kind === "characters" ? addCharacter((id) => openItem("characters", id)) : addThing(kind))));
}

function paint() {
  const side = $("left");
  if (!S.film || !S.film.episodes.length) return; // the start screen fills this side
  const top = side.dataset.tab === S.tab ? side.scrollTop : 0;
  side.dataset.tab = S.tab;
  const tab = (id, name) => el("button", { type: "button", textContent: name, attrs: { "aria-pressed": String(S.tab === id) }, on: { click: () => { S.tab = id; draw(); } } });
  const focused = document.activeElement && side.contains(document.activeElement) ? document.activeElement.textContent : null;
  const content = S.tab === "setup" ? [setupPanel()] : S.tab === "script" ? script() : library();
  side.replaceChildren(el("div", { className: "tabs" }, tab("script", "Script"), tab("library", "Cast & places"), tab("setup", "Setup")), ...content);
  side.scrollTop = top;
  if (focused !== null) {
    const same = Array.from(side.querySelectorAll("button, summary")).find((node) => node.textContent === focused);
    if (same) same.focus({ preventScroll: true });
  }
  marked = "";
  markLine();
}

export function initScript() {
  onDraw("left", paint);
}

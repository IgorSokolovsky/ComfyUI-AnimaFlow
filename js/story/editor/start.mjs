// The start screen: the idea for a film, who plays in it, and the films made before.
import { api } from "./api.mjs";
import { blockedText } from "./blocked.mjs";
import { $, button, el, field, notice, select, show } from "./dom.mjs";
import { filmList } from "./films.mjs";
import { LENGTHS, SHAPES, TYPES, lengthName } from "./film.mjs";
import { S, draw, edit, onDraw, save } from "./store.mjs";
import { listCharacters } from "./library.mjs";
import { filmCopy } from "./people.mjs";
import { openSettings } from "./settings.mjs";
import { writeFilm } from "./writer.mjs";

const EXAMPLE = "A widowed ferry captain learns the harbour will close her line in the morning. She has one night, one crossing and a letter she never opened.";
let openFilm = async () => {};
let library = [];
let starting = false;
let shownFor = null; // the project whose form is on screen; "" is a new film
let draft = null;

const blank = () => ({ idea: "", type: "short_drama", minutes: 4, cast_size: 4, shape: "wide", style: "", picks: [] });

function castOptions(least) {
  const numbers = Array.from({ length: 12 }, (_, index) => index + 1).filter((count) => count >= least);
  return [["0", "as many characters as it needs"], ...numbers.map((count) => [String(count), count === 1 ? "1 character" : count + " characters"])];
}

async function start() {
  if (starting || S.work) return;
  if (!draft.idea.trim()) return $("idea").focus();
  starting = true;
  draw();
  try {
    if (!S.film) {
      const project = await api("POST", "api/projects", { title: "" });
      const kept = draft;
      await openFilm(project.id, { quiet: true });
      draft = kept;
      shownFor = S.id;
      $("begin").replaceChildren(); // drawn again, with the draft
    }
    const picked = [];
    for (const id of draft.picks) {
      const person = library.find((row) => row.id === id);
      if (person) picked.push(await filmCopy(person));
    }
    edit((film) => {
      Object.assign(film, { idea: draft.idea, type: draft.type, minutes: draft.minutes, cast_size: draft.cast_size, shape: draft.shape, style: draft.style });
      film.characters.push(...picked);
      draft.picks = [];
    }, { undoable: false });
    await save();
    starting = false;
    await writeFilm();
  } catch (error) {
    notice(error.message);
  } finally {
    starting = false;
    draw();
  }
}

function faces() {
  const own = S.film ? S.film.characters : [];
  const free = library.filter((person) => !person.problem && !own.some((other) => other.source === person.id));
  if (!own.length && !free.length) return null;
  return el("div", {}, el("p", { className: "label", textContent: "Who must be in it? The writer creates the rest." }), el("div", { className: "row chips" },
    own.map((person) => el("span", { className: "chip fixed", textContent: person.name || "No name yet" })),
    free.map((person) => el("button", { type: "button", className: "chip", textContent: person.name + (person.age.trim() ? ", " + person.age : ""), attrs: { "aria-pressed": String(draft.picks.includes(person.id)) },
      on: { click: (event) => {
        draft.picks = draft.picks.includes(person.id) ? draft.picks.filter((id) => id !== person.id) : [...draft.picks, person.id];
        const least = own.length + draft.picks.length;
        if (draft.cast_size && draft.cast_size < least) draft.cast_size = Math.min(12, least);
        event.target.setAttribute("aria-pressed", String(draft.picks.includes(person.id)));
        $("cast-size").replaceChildren(...castOptions(least).map(([id, name]) => el("option", { value: id, textContent: name })));
        $("cast-size").value = String(draft.cast_size);
      } } }))));
}

function form() {
  const idea = el("textarea", { id: "idea", value: draft.idea, maxLength: 200000, placeholder: "One or two sentences are enough.", attrs: { "aria-label": "Your idea" }, on: { input: () => { draft.idea = idea.value; } } });
  const pick = (label, options, name, number) => {
    const node = select(options, draft[name], (value) => { draft[name] = number ? Number(value) : value; });
    node.setAttribute("aria-label", label);
    return node;
  };
  const cast = pick("Characters", castOptions(S.film ? S.film.characters.length : 0), "cast_size", true);
  cast.dataset.id = "cast-size";
  const style = el("input", { value: draft.style, maxLength: 2000, placeholder: "Muted 35mm film, soft sea light", on: { input: () => { draft.style = style.value; } } });
  const node = el("form", { className: "begin" }, el("h1", { textContent: "What is your film about?" }), idea,
    el("p", { className: "mad" }, "A ", pick("Kind of video", TYPES, "type"), " of ", pick("Length", LENGTHS.map((minutes) => [minutes, lengthName(minutes)]), "minutes", true), " with ", cast),
    faces(), el("details", {}, el("summary", { textContent: "Visual style and picture shape" }), el("div", { className: "stack" }, field("Visual style", style), field("Picture shape", pick("Picture shape", SHAPES, "shape")))),
    el("div", { className: "row" }, el("button", { className: "btn go", id: "write-film", textContent: "Write my film" }),
      button("Use an example", () => { idea.value = draft.idea = EXAMPLE; idea.focus(); })), el("div", { id: "begin-said", attrs: { role: "status" } }));
  node.addEventListener("submit", (event) => { event.preventDefault(); start(); });
  return node;
}

function paint() {
  const ready = Boolean(S.film && S.film.episodes.length);
  show($("begin"), !ready);
  if (ready) {
    shownFor = null;
    return;
  }
  const id = S.id || "";
  if (shownFor !== id || !$("begin").firstChild) {
    if (shownFor !== id || !draft) {
      draft = S.film ? { ...blank(), ...Object.fromEntries(["idea", "type", "minutes", "cast_size", "shape", "style"].map((name) => [name, S.film[name]])) } : blank();
      if (draft.cast_size && S.film) draft.cast_size = Math.min(12, Math.max(draft.cast_size, S.film.characters.length));
    }
    shownFor = id;
    $("begin").replaceChildren(form());
    $("right").replaceChildren(el("div", { className: "stack how" }, el("h2", { textContent: "How it works" }), el("ol", { className: "stack" },
      el("li", { textContent: "Write your idea. The writer creates the story, the people and every clip." }),
      el("li", { textContent: "Watch it as a sketch and say what should change." }),
      el("li", { textContent: "Make the pictures of the people and places in ComfyUI, and choose them here." }),
      el("li", { textContent: "Get a video prompt for every clip, ready to paste into ComfyUI." }))));
    delete $("right").dataset.key;
  }
  const busy = starting || Boolean(S.work);
  for (const control of $("begin").querySelectorAll("textarea, input, select, button")) control.disabled = busy || S.readOnly;
  const said = $("begin-said");
  said.replaceChildren(...(busy ? [el("span", { className: "busy", textContent: S.work ? S.work.text : "Starting…" })]
    : !S.said ? [] : S.said.blocked ? [blockedText(S.said.blocked)]
      : [el("div", { className: "row" }, el("span", { className: S.said.bad ? "look" : "", textContent: S.said.text }), S.said.settings ? button("Open Settings", openSettings, "bare") : null)]));
}

// Fills the left side of the start screen. Also refreshes My characters for the form.
export async function showFilms() {
  const side = $("left");
  delete side.dataset.tab;
  if (!side.querySelector(".films")) side.replaceChildren(el("p", { className: "soft", textContent: "Loading your films…" }));
  const [films, people] = await Promise.all([api("GET", "api/projects"), listCharacters()]);
  library = people;
  if (S.film && S.film.episodes.length) return;
  side.replaceChildren(el("h2", { textContent: "Your films" }), filmList(films.projects, { open: openFilm, removed: showFilms }));
  $("begin").replaceChildren();
  paint();
}

export function initStart(open) {
  openFilm = open;
  onDraw("start", paint);
}

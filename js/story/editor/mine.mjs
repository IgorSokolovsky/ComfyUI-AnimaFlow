// My characters: a window like the editor. People on the left, the picture in the middle, details on the right.
import { api } from "./api.mjs";
import { ask, button, dialog, el, field, iconButton, image } from "./dom.mjs";
import { pictureUrl } from "./film.mjs";
import { listCharacters, personUrl, shared } from "./library.mjs";
import { library, stopPerson, watchers } from "./make.mjs";
import { describe } from "./people.mjs";
import { pictureStage } from "./pictures.mjs";

const TABS = [["main", "Portrait"], ["sheet", "Character sheet"]];
const BLANK = { name: "New character", age: "", look: "", voice: "", minor: false };

export async function openMyCharacters() {
  let people = [];
  let open = null; // the person on screen; null is the form for a new one
  let now = { want: "main" };
  let timer = null;
  let saving = Promise.resolve();
  const state = el("span", { className: "soft small", attrs: { role: "status" } });
  const [left, centre, right] = [el("div", { className: "side" }), el("div", { className: "middle" }), el("div", { className: "side" })];
  const box = dialog("My characters", el("div", { className: "columns" }, left, centre, right));
  box.classList.add("studio");
  box.querySelector("h2").after(state);

  const say = (text, bad = false) => { state.className = bad ? "look small" : "soft small"; state.textContent = text; };

  function save(person) {
    clearTimeout(timer);
    timer = null;
    say("Saving…");
    saving = saving.then(async () => {
      const { pictures, picture, sheet, prompts } = person;
      const saved = await api("PUT", personUrl(person.id), { revision: person.revision, character: { ...shared(person), pictures, picture, sheet, prompts } });
      Object.assign(person, { revision: saved.revision, minor: saved.minor });
      say("Saved");
    }).catch((error) => say("Not saved: " + error.message, true));
  }

  // Typing in a prompt is saved after a pause. Going somewhere else saves it at once.
  const settle = () => { if (timer) save(open); };

  function paintList() {
    left.replaceChildren(...[button("New character", () => show(null), "", { disabled: !open }), people.length ? el("ul", {}, people.map((person) => el("li", { className: "entry" },
      el("button", { type: "button", className: "thing", disabled: Boolean(person.problem), attrs: { "aria-pressed": String(person === open) }, on: { click: () => { if (person !== open) show(person); } } },
        person.picture ? image(pictureUrl(personUrl(person.id), person.picture), "", "face") : el("i", { className: "face", textContent: (person.name.trim()[0] || "?").toUpperCase(), attrs: { "aria-hidden": "true" } }),
        el("span", {}, el("b", { textContent: person.problem ? "Damaged file" : person.name + (person.age.trim() ? ", " + person.age : "") }), el("small", { className: "soft", textContent: person.problem || person.look }))),
      iconButton("trash", "Delete " + (person.problem ? "damaged file" : person.name), () => remove(person))))) : null].filter(Boolean));
  }

  function turn(next) {
    now = next;
    paintCentre();
  }

  function paintCentre() {
    const person = open;
    if (!person) return;
    const controls = () => Array.from(centre.querySelectorAll("button, input, textarea"));
    const focused = controls().indexOf(document.activeElement);
    const change = (apply, typing) => {
      const before = person.picture + person.sheet;
      apply(person);
      clearTimeout(timer);
      if (typing) { timer = setTimeout(() => save(person), 800); return; }
      if (person.picture + person.sheet !== before) now = { want: now.want };
      save(person);
      paintList();
      paintCentre();
    };
    const owner = { id: person.id, kind: "characters", url: personUrl(person.id), token: "", film: () => null, row: () => person, redraw: paintCentre, alive: () => box.isConnected && open === person, change };
    centre.replaceChildren(el("div", { className: "seg", attrs: { role: "group", "aria-label": "Which picture" } }, TABS.map(([want, label]) =>
      el("button", { type: "button", textContent: label, attrs: { "aria-pressed": String(want === now.want) }, on: { click: () => turn({ want }) } }))), pictureStage(owner, now, turn));
    if (focused >= 0) (controls()[focused] || controls()[0]).focus({ preventScroll: true });
  }

  function paintDetails() {
    const person = open;
    const input = (name, tag, properties) => el(tag, { value: person[name], ...properties, on: { change: (event) => {
      if (name === "name" && !event.target.value.trim()) { event.target.value = person.name; return; }
      person[name] = event.target.value;
      save(person);
      // Not at once: the click that ended the typing must still reach its button.
      setTimeout(() => { if (open === person) { paintList(); paintCentre(); } }, 250);
    } } });
    right.replaceChildren(el("div", { className: "stack" }, field("Name", input("name", "input", { maxLength: 100 })),
      field("Age", input("age", "input", { maxLength: 40, inputMode: "numeric", className: "short" }), el("p", { className: "note soft", textContent: person.minor ? "Counts as under 18 in every film." : "A missing or unclear age counts as under 18." })),
      field("Look", input("look", "textarea", { maxLength: 4000 })), field("Voice", input("voice", "textarea", { maxLength: 1000 }))),
    el("div", { className: "group" }, el("p", { className: "soft small", textContent: "Films that already use this character keep their own copy, so changes here do not touch them." }),
      button("Delete character", () => remove(person), "stop")));
  }

  function show(person) {
    settle();
    open = person;
    now = { want: person && person.picture && !person.sheet ? "sheet" : "main" };
    say("");
    paintList();
    centre.scrollTop = right.scrollTop = 0;
    box.classList.toggle("new", !person);
    if (person) {
      paintCentre();
      paintDetails();
    } else {
      right.replaceChildren();
      centre.replaceChildren(el("div", { className: "stack alone" }, el("h3", { textContent: people.length ? "Who is next?" : "Make people once, use them in any film" }), describe(null, "Create", create)));
      centre.querySelector("textarea").focus();
    }
  }

  async function create(described) {
    const byHand = !described.name;
    try {
      const person = await api("POST", "api/characters", { character: shared(byHand ? BLANK : described) });
      people = [...people, person].sort((a, b) => a.name.localeCompare(b.name));
      if (!box.isConnected) return;
      show(person);
      if (byHand) right.querySelector("input").select();
    } catch (error) {
      say(error.message, true);
    }
  }

  async function remove(person) {
    const question = person.problem ? "Delete this damaged character file?" : "Delete " + person.name + "? Films that already use this character keep their own copy.";
    if (!await ask(question, "Delete character") || !people.includes(person)) return;
    stopPerson(person.id);
    // Typing for someone else stays as it is.
    if (person === open) settle();
    await saving;
    try {
      await api("DELETE", personUrl(person.id));
      people = people.filter((other) => other !== person);
      if (person === open) {
        clearTimeout(timer);
        timer = null;
        show(people.find((other) => !other.problem) || null);
      } else paintList();
      if (box.isConnected && !box.contains(document.activeElement)) box.focus({ preventScroll: true });
    } catch (error) {
      say(error.message, true);
    }
  }

  // Jobs keep running when this window closes; while it is open they go through what it holds.
  const repaint = () => { if (box.isConnected && open) paintCentre(); };
  const view = (id) => {
    const person = people.find((other) => other.id === id);
    if (!person) return null;
    return { row: () => person, commit: async (apply) => {
      apply(person);
      save(person);
      paintList();
      repaint();
      await saving;
    } };
  };
  library.view = view;
  watchers.add(repaint);
  box.addEventListener("close", () => {
    settle();
    watchers.delete(repaint);
    if (library.view === view) library.view = null;
  });
  centre.replaceChildren(el("p", { className: "soft alone", textContent: "Loading…" }));
  try {
    people = await listCharacters();
    if (box.isConnected) show(people.find((person) => !person.problem) || null);
  } catch (error) {
    centre.replaceChildren(el("p", { className: "look alone", textContent: error.message }));
  }
}

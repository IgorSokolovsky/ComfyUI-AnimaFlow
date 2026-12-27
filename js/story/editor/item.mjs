// One character, place or object in its own window: pictures on the left, its fields on the right.
import { said } from "./askbox.mjs";
import { refill } from "./details.mjs";
import { ask, button, dialog, el, field } from "./dom.mjs";
import { byId, isAdult, rename, shots, uses } from "./film.mjs";
import { S, clips, draw, edit, filmToken, filmUrl, onDraw } from "./store.mjs";
import { saveToLibrary } from "./people.mjs";
import { faceButtons, pictureStage } from "./pictures.mjs";
import { requestChange } from "./writer.mjs";

const SMALL = ["item"]; // while typing, only this window must not be drawn again
const TABS = [["main", "Portrait"], ["sheet", "Character sheet"]];
let box = null;
let shown = "";
let now = { want: "main" };
let wish = "";

// What the picture steps need to know about someone or something in the open film.
function pictureOwner(kind, id) {
  const film = S.id;
  return { id, kind, url: filmUrl(), token: filmToken(), film: () => S.film, row: () => S.film && byId(S.film[kind], id), redraw: () => draw(),
    alive: () => S.id === film && !S.readOnly && Boolean(byId(S.film[kind], id)),
    change: (apply, typing) => edit((open) => apply(byId(open[kind], id)), typing ? { except: SMALL, together: typing + id } : {}) };
}

function turn(next) {
  now = next;
  draw();
}

function pictures(kind, row) {
  const owner = pictureOwner(kind, row.id);
  const tabs = kind === "characters" ? el("div", { className: "seg", attrs: { role: "group", "aria-label": "Which picture" } }, TABS.map(([want, label]) =>
    el("button", { type: "button", textContent: label, attrs: { "aria-pressed": String(want === now.want) }, on: { click: () => turn({ want }) } }))) : null;
  return el("div", { className: "stack picside" }, tabs, pictureStage(owner, now, turn), now.want === "main" ? faceButtons(owner) : null);
}

const EXAMPLES = { characters: "Older and more tired", places: "Older, with peeling paint", objects: "Smaller, more worn" };

function writerForm(kind) {
  const input = el("input", { value: wish, maxLength: 4000, placeholder: EXAMPLES[kind], disabled: Boolean(S.work), on: { input: () => { wish = input.value; } } });
  const form = el("form", { className: "row nowrap" }, input, el("button", { className: "btn", textContent: "Send", disabled: Boolean(S.work) }));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const request = input.value.trim();
    if (!request || S.work) return;
    wish = "";
    requestChange(request).then(() => { if (S.said && (S.said.blocked || S.said.bad)) { wish = request; draw(); } });
  });
  input.setAttribute("aria-label", "Tell the writer what to change");
  return [el("div", {}, el("span", { className: "label", textContent: "Tell the writer what to change" }), form), el("div", { attrs: { role: "status" } }, said())];
}

function fields(kind, row) {
  const person = kind === "characters";
  const count = clips().filter((entry) => uses(entry, kind, row.id)).length;
  const change = (name) => (event) => edit((film) => { byId(film[kind], row.id)[name] = event.target.value; }, { except: SMALL, together: name + row.id });
  const name = el("input", { value: row.name, maxLength: 100 });
  // The new name is put into the texts once it is complete, not letter by letter.
  name.addEventListener("change", () => edit((film) => {
    const own = byId(film[kind], row.id);
    rename(film, own.name, name.value);
    own.name = name.value;
  }, { afterClick: true }));
  const ageNote = el("p", { className: "note soft" });
  const explain = (value) => {
    ageNote.textContent = row.minor ? "Counts as under 18 in every film." : !value.trim() ? "Without an age, this character counts as under 18."
      : isAdult(value) ? "" : "Not a clear adult age, so the full Rule 1 check always runs.";
  };
  explain(row.age || "");
  const age = person ? el("input", { value: row.age, maxLength: 40, inputMode: "numeric", className: "short", on: { input: (event) => { change("age")(event); explain(age.value); } } }) : null;
  const remove = async () => {
    const label = row.name || "this " + { characters: "character", places: "place", objects: "object" }[kind];
    if (count && !await ask("Remove " + label + " from the film? It is used in " + count + (count === 1 ? " clip." : " clips."), "Remove")) return;
    S.item = null;
    edit((film) => {
      film[kind] = film[kind].filter((other) => other.id !== row.id);
      film.scenes.forEach((scene) => {
        if (scene.place === row.id) scene.place = "";
        scene.clips.forEach((clip) => {
          clip.who = clip.who.filter((id) => id !== row.id);
          clip.objects = clip.objects.filter((id) => id !== row.id);
          shots(clip).forEach(({ shot }) => { if (shot.line && shot.line.who === row.id) shot.line.who = ""; });
        });
      });
    });
  };
  return el("div", { className: "stack" },
    el("p", { className: "soft small", textContent: count ? "In " + count + (count === 1 ? " clip." : " clips.") : "Not in a clip yet." }),
    field("Name", name), person ? field("Age", age, ageNote) : null,
    field(person ? "Look" : "Description", el("textarea", { value: row.look, maxLength: 4000, on: { input: change("look") } })),
    person ? field("Voice", el("textarea", { value: row.voice, maxLength: 1000, on: { input: change("voice") } })) : null,
    ...writerForm(kind),
    el("div", { className: "row" }, person && !row.source ? button("Save to My characters", () => saveToLibrary(row.id)) : null, button("Remove", remove, "bare")));
}

function open() {
  const mine = dialog("Details", el("div", { className: "two" }));
  mine.classList.add("wide");
  mine.addEventListener("close", () => {
    if (box !== mine) return; // closed by the code below
    box = null;
    S.item = null;
    S.said = null;
    draw();
  });
  return mine;
}

function paint() {
  const row = S.item && S.film && byId(S.film[S.item.kind], S.item.id);
  if (!row) {
    const old = box;
    box = null;
    shown = "";
    old?.close();
    return;
  }
  const kind = S.item.kind;
  box ||= open();
  const key = kind + row.id;
  if (key !== shown) {
    shown = key;
    wish = "";
    now = { want: kind === "characters" && row.picture && !row.sheet ? "sheet" : "main" };
  }
  const title = (row.name || "No name yet") + (row.age && row.age.trim() ? ", " + row.age : "");
  box.querySelector("h2").textContent = title;
  box.setAttribute("aria-label", title);
  refill(box.querySelector(".two"), key, el("fieldset", { className: "both", disabled: S.readOnly }, pictures(kind, row), fields(kind, row)), box);
}

export function initItem() {
  box = null;
  onDraw("item", paint);
}

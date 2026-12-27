// Everything about the selected clip, in sections: its shots, pictures, prompt, length, scene and film.
import { $, button, el, field, image, select as choose } from "./dom.mjs";
import { LIGHTS, SHAPES, byId, newClip, pictureUrl, references, restingTime, setLength, shots } from "./film.mjs";
import { S, clips, draw, edit, filmUrl } from "./store.mjs";
import { promptPanel } from "./prompt.mjs";
import { section } from "./sections.mjs";
import { SMALL, addShot, area, cutGroup, onClip, segments, shotFields, typing } from "./shots.mjs";
import { sectionSummaries } from "./summaries.mjs";

function chips(label, rows, used, toggle) {
  return rows.length ? el("div", { attrs: { role: "group", "aria-label": label } }, el("span", { className: "label", textContent: label }), el("div", { className: "row chips" }, rows.map((row) =>
    el("button", { type: "button", className: "chip", textContent: row.name || "No name yet", attrs: { "aria-pressed": String(used.includes(row.id)) }, on: { click: () => toggle(row.id) } })))) : null;
}

function arrange({ scene, clip, index }) {
  const move = (by) => onClip(clip.id, (own, within) => {
    within.clips.splice(index, 1);
    within.clips.splice(index + by, 0, own);
  });
  return el("details", {}, el("summary", { textContent: "Move, add or delete" }), el("div", { className: "row" },
    button("Earlier", () => move(-1), "", { disabled: index === 0 }), button("Later", () => move(1), "", { disabled: index === scene.clips.length - 1 }),
    button("Add a clip after", () => {
      const added = newClip();
      onClip(clip.id, (own, within) => within.clips.splice(index + 1, 0, added));
      S.clip = added.id;
      S.time = restingTime(clips().find((entry) => entry.clip.id === added.id));
      draw();
      $("right").querySelector("[data-shots] textarea").focus();
    }),
    button("Delete clip", () => onClip(clip.id, (own, within) => within.clips.splice(index, 1)), "", { disabled: scene.clips.length < 2 })));
}

function pictures({ scene, clip }) {
  const film = S.film;
  const flip = (name) => (id) => onClip(clip.id, (own) => { own[name] = own[name].includes(id) ? own[name].filter((other) => other !== id) : [...own[name], id]; });
  const rows = references(film, scene, clip);
  const without = rows.filter((row) => !row.picture).map((row) => row.name || "No name yet");
  return [rows.length ? el("ol", { className: "refs" }, rows.map((row, at) => el("li", {},
    el("span", { className: "pic" + (row.picture ? "" : " need") }, row.picture ? image(pictureUrl(filmUrl(), row.sheet || row.picture)) : null),
    el("span", { textContent: at + 1 + ". " + (row.name || "No name yet") })))) : null,
    without.length ? el("p", { className: "note soft", textContent: "No picture yet: " + without.join(", ") + "." }) : null,
    chips("Who is visible", film.characters, clip.who, flip("who")), chips("Objects that are seen", film.objects, clip.objects, flip("objects"))];
}

function startAndEnd({ scene, clip, index }) {
  const before = index ? scene.clips[index - 1].end : "";
  return [index ? el("div", {}, segments("How it starts", [[false, "New view"], [true, "Carries on"]], clip.continues, (value) => onClip(clip.id, (own) => { own.continues = value; })),
    el("p", { className: "note soft", textContent: (clip.continues ? "The same view as the last frame of the clip before. " : "") + (before ? "The clip before ends like this: " + before : "") }))
    : el("p", { className: "soft", textContent: "The first clip of a scene always starts with a new view." }),
    field("How it ends", area(clip.end, (value) => onClip(clip.id, (own) => { own.end = value; }, typing("end", clip.id)), 4000, "Who is where, and what they hold"))];
}

function lengthControl({ clip }, notes) {
  const seconds = el("span", { textContent: clip.seconds + " seconds" });
  const length = el("input", { type: "range", min: 4, max: 15, value: clip.seconds });
  const from = { seconds: clip.seconds, cuts: clip.cuts.map((cut) => ({ at: cut.at })) };
  length.addEventListener("input", () => {
    onClip(clip.id, (own) => setLength(own, Number(length.value), from), typing("seconds", clip.id));
    seconds.textContent = length.value + " seconds";
    notes.forEach((refresh) => refresh());
  });
  length.addEventListener("change", () => draw()); // the shots may have moved
  return el("label", {}, el("span", { className: "row apart" }, "Length", seconds), length);
}

function wholeScene({ scene, clip }) {
  const inScene = (name, options) => (value) => onClip(clip.id, (own, within) => { within[name] = value; }, options);
  return [
    field("Place", choose([["", "No place"], ...S.film.places.map((place) => [place.id, place.name || "No name yet"])], scene.place, inScene("place"))),
    segments("Light", LIGHTS, scene.light, inScene("light")),
    field("Weather and mood", el("input", { value: scene.mood, maxLength: 1000, on: { input: (event) => inScene("mood", typing("mood", scene.id))(event.target.value) } })),
    field("Who is where", area(scene.layout, inScene("layout", typing("layout", scene.id)), 4000, "Who is on the left, who on the right, where the door is"),
      el("p", { className: "note soft", textContent: "The same in every clip of this scene." }))];
}

function wholeFilm() {
  const inFilm = (name) => (value) => edit((film) => { film[name] = value; }, typing(name, ""));
  const title = el("input", { value: S.film.title, maxLength: 200, placeholder: "Film without a title" });
  title.addEventListener("change", () => edit((film) => { film.title = title.value; }, { afterClick: true }));
  return [field("Title", title), field("Visual style", area(S.film.style, inFilm("style"), 2000)),
    field("Music", area(S.film.music, inFilm("music"), 2000, "Low cello and a slow two-note piano")),
    field("Picture shape", choose(SHAPES.map(([id, name]) => [id, name[0].toUpperCase() + name.slice(1)]), S.film.shape, (value) => edit((film) => { film.shape = value; })))];
}

export function clipDetails(entry) {
  const { scene, clip, number, index } = entry;
  const people = S.film.characters.map((person) => [person.id, person.name || "No name yet"]);
  const notes = []; // each one brings a word count up to date
  const [first, ...cuts] = shots(clip);
  const summary = sectionSummaries(S.film, entry, (S.checks[clip.id] || { notes: [] }).notes);
  return [
    el("div", { className: "heading" }, el("p", { className: "soft small", textContent: "Scene " + number + ", " + scene.name }), el("h2", { textContent: "Clip " + (index + 1) })),
    section("shot", cuts.length ? "Shots" : "Shot", summary.shot,
      el("div", { attrs: { "data-shots": "" } }, el("div", { className: "group" }, cuts.length ? el("h3", { textContent: "Shot 1" }) : null, shotFields(clip, first, people, notes)),
        cuts.map((cut) => cutGroup(clip, cut, people, notes)), addShot(clip))),
    section("refs", "Pictures it uses", summary.refs, pictures(entry)),
    section("start", "How it starts and ends", summary.start, startAndEnd(entry)),
    section("prompt", "Video prompt", summary.prompt, promptPanel(entry)),
    section("length", "Length", summary.length, lengthControl(entry, notes)),
    section("scene", "Whole scene", summary.scene, wholeScene(entry)),
    section("film", "Whole film", summary.film, wholeFilm()),
    arrange(entry),
  ];
}

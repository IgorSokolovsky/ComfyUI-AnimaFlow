// The short texts shown about a clip, about the film's progress, and about one character, place or object.
import { CAMERAS, FRAMINGS, byId, hasPrompt, isAdult, needs, references, shots } from "./film.mjs";

const nameIn = (options, id) => (options.find(([key]) => key === id) || ["", ""])[1];

export function sectionSummaries(film, { scene, clip, index }, notes = []) {
  const count = shots(clip).length;
  const place = byId(film.places, scene.place);
  return {
    shot: count > 1 ? count + " shots" : nameIn(FRAMINGS, clip.framing) + ", " + nameIn(CAMERAS, clip.camera).toLowerCase(),
    refs: references(film, scene, clip).length + " of 9",
    start: index && clip.continues ? "Carries on" : "New view",
    prompt: !hasPrompt(clip) ? "Not written" : notes.length ? "Check it" : "Ready",
    length: clip.seconds + " s",
    scene: [place ? place.name || "No name yet" : "No place", scene.light === "night" ? "night" : "day"].join(", "),
    film: film.style.trim() || "No style yet",
  };
}

export function stepsModel(film) {
  const rows = ["characters", "places", "objects"].flatMap((kind) => film[kind].map((row) => needs(kind, row)));
  const list = film.scenes.flatMap((scene) => scene.clips);
  const ready = rows.filter((want) => !want).length;
  const written = list.filter(hasPrompt).length;
  return {
    story: { text: film.scenes.length + (film.scenes.length === 1 ? " scene" : " scenes"), done: list.length > 0 && film.scenes.every((scene) => scene.clips.length) },
    pictures: { text: ready + " of " + rows.length, done: rows.length > 0 && ready === rows.length },
    prompts: { text: written + " of " + list.length, done: list.length > 0 && written === list.length },
  };
}

// The line under a name in Cast & places: {text, look} where look marks something to do.
export function itemNote(kind, row) {
  const person = kind === "characters";
  if (person && !row.age.trim()) return { text: "Needs an age", look: true };
  if (needs(kind, row)) return { text: row.picture ? "Needs a sheet" : "Needs a picture", look: true };
  if (person && (row.minor || !isAdult(row.age))) return { text: row.minor && isAdult(row.age) ? "Counts as under 18" : "Under 18", look: false };
  return null;
}

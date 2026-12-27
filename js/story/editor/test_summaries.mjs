/** Section summaries, the steps line and the notes in Cast & places. */
import assert from "node:assert/strict";
import { newClip } from "./film.mjs";
import { itemNote, sectionSummaries, stepsModel } from "./summaries.mjs";

const person = { id: "a", name: "Ann", age: "41", pictures: [], picture: "", sheet: "" };
const place = { id: "p", name: "Deck", pictures: [], picture: "x" };
const first = { ...newClip(), who: ["a"], seconds: 9, framing: "close", camera: "push_in" };
const second = { ...newClip(), continues: true, cuts: [{ at: 3 }], prompt: { text: "written" } };
const scene = { place: "p", light: "night", clips: [first, second] };
const film = { style: "", characters: [person], places: [place], objects: [], scenes: [scene] };

assert.deepEqual(sectionSummaries(film, { scene, clip: first, index: 0 }), {
  shot: "Close, push in", refs: "2 of 9", start: "New view", prompt: "Not written", length: "9 s", scene: "Deck, night", film: "No style yet" });
const next = sectionSummaries(film, { scene, clip: second, index: 1 }, [{ about: "changed" }]);
assert.deepEqual([next.shot, next.start, next.prompt], ["2 shots", "Carries on", "Check it"]);

assert.deepEqual(stepsModel(film), { story: { text: "1 scene", done: true }, pictures: { text: "1 of 2", done: false }, prompts: { text: "1 of 2", done: false } });

assert.deepEqual(itemNote("characters", { ...person, age: " " }), { text: "Needs an age", look: true });
assert.deepEqual(itemNote("characters", person), { text: "Needs a picture", look: true });
assert.deepEqual(itemNote("characters", { ...person, picture: "x" }), { text: "Needs a sheet", look: true });
assert.deepEqual(itemNote("characters", { ...person, picture: "x", sheet: "y", age: "8" }), { text: "Under 18", look: false });
assert.equal(itemNote("places", place), null);

console.log("test_summaries: ok");

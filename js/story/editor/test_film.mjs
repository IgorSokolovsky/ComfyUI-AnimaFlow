/** The film questions ported from StoryKit: shots, lengths, references, needs, rename, basis. */
import assert from "node:assert/strict";
import { basis, clipAt, missing, missingPicture, needs, newClip, references, rename, setLength, shots, timeline, total } from "./film.mjs";

const row = (id, more = {}) => ({ id, name: id, look: "", pictures: [], picture: "", ...more });
const clip = (more) => ({ ...newClip(), ...more });

{
  const own = clip({ seconds: 10, cuts: [{ at: 4, what: "b" }, { at: 7, what: "c" }] });
  assert.deepEqual(shots(own).map(({ at, seconds }) => [at, seconds]), [[0, 4], [4, 3], [7, 3]]);
  const from = { seconds: 10, cuts: [{ at: 4 }, { at: 7 }] };
  setLength(own, 8, from);
  assert.deepEqual(own.cuts.map((cut) => cut.at), [4, 7], "cuts stay while the last shot is long enough");
  setLength(own, 5, from);
  assert.deepEqual(own.cuts.map((cut) => cut.at), [2, 3.5], "cuts shrink with the clip");
  assert.equal(own.cuts[1].what, "c");
  setLength(own, 10, from);
  assert.deepEqual(own.cuts.map((cut) => cut.at), [4, 7], "dragging back loses nothing");
}

{
  const film = { characters: [row("a"), row("b")], places: [row("p")], objects: [row("o")] };
  const found = references(film, { place: "p" }, clip({ who: ["b", "a"], objects: ["o"] }));
  assert.deepEqual(found.map((r) => r.id), ["a", "b", "p", "o"], "the film's order, not the clip's");
}

{
  assert.equal(needs("characters", row("a")), "main");
  assert.equal(needs("characters", row("a", { picture: "x" })), "sheet");
  assert.equal(needs("characters", row("a", { picture: "x", sheet: "y" })), "");
  assert.equal(needs("places", row("p", { picture: "x" })), "");
  assert.equal(needs("characters", row("a", { pictures: [{ id: "o", kind: "origin", basis: "" }] })), "fit");
  assert.equal(needs("characters", row("a", { pictures: [{ id: "o", kind: "origin", basis: "face" }] })), "face");
  const film = { characters: [row("a", { picture: "x" })], places: [row("p")], objects: [] };
  assert.equal(missingPicture(film).row.id, "p", "pictures come before sheets");
  film.places[0].picture = "y";
  assert.equal(missingPicture(film).want, "sheet");
}

{
  const film = { episodes: [], scenes: [] };
  assert.equal(missing(film).step, "outline");
  film.episodes = [{ id: "e" }];
  assert.equal(missing(film).step, "scenes");
  film.scenes = [{ id: "s", episode: "e", clips: [] }];
  assert.equal(missing(film).step, "clips");
  film.scenes[0].clips = [clip({ seconds: 6 }), clip({ seconds: 9 })];
  assert.equal(missing(film), null);
  const all = timeline(film);
  assert.deepEqual(all.map((e) => [e.number, e.index, e.at]), [[1, 0, 0], [1, 1, 6]]);
  assert.equal(total(all), 15);
  assert.equal(clipAt(all, 6).index, 1);
  assert.equal(clipAt(all, 99).index, 1);
}

{
  const film = { synopsis: "Ann and Anna.", places: [row("p", { look: "Ann's room" })], objects: [], episodes: [],
    scenes: [{ name: "Ann", summary: "", layout: "Ann left", clips: [clip({ what: "Ann waits", end: "Ann sits", line: { who: "a", text: "Ann!" } })] }] };
  rename(film, "Ann", "Eve");
  assert.equal(film.synopsis, "Eve and Anna.");
  assert.equal(film.scenes[0].clips[0].line.text, "Eve!");
  assert.equal(film.places[0].look, "Eve's room");
}

// The values StoryKit's film.js gives, so saved marks stay valid.
assert.equal(basis({ style: "35mm" }, { age: "41", look: "tired eyes" }, "main"), "5e1e805e");
assert.equal(basis({ style: "35mm" }, { age: "41", look: "tired eyes", picture: "abc" }, "sheet"), "644783cc");
assert.equal(basis(null, { look: "Nöra 🌊" }, "main"), "9afc48ce");

console.log("test_film: ok");

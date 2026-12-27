/** Which keys act, and which events are kept from the canvas. */
import assert from "node:assert/strict";
import { isolate, keyAction } from "./events.mjs";

const free = { typing: false, onControl: false, dialogOpen: false, guideOpen: false, full: false };
const key = (name, more = {}) => ({ key: name, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...more });
const act = (event, more = {}) => keyAction(event, { ...free, ...more });

assert.equal(act(key(" ")), "play");
assert.equal(act(key("ArrowRight")), "next");
assert.equal(act(key("ArrowLeft")), "previous");
assert.equal(act(key("Delete")), null);
assert.equal(act(key(" "), { typing: true, onControl: true }), null);
assert.equal(act(key(" "), { onControl: true }), null, "space presses the focused button");
assert.equal(act(key(" "), { dialogOpen: true }), null);
assert.equal(act(key("z", { ctrlKey: true })), "undo");
assert.equal(act(key("z", { metaKey: true }), { typing: true, onControl: true }), null, "the text box undoes its own typing");
assert.equal(act(key("Z", { ctrlKey: true, shiftKey: true })), null);
assert.equal(act(key("s", { ctrlKey: true }), { typing: true }), "save");
assert.equal(act(key("Enter", { ctrlKey: true })), null);
assert.equal(act(key("Escape"), { full: true }), "leave-full");
assert.equal(act(key("Escape"), { full: true, dialogOpen: true }), null, "Escape closes the window first");
assert.equal(act(key("Escape"), { guideOpen: true }), "close-guide");
assert.equal(act(key("Escape")), null);

{
  const listeners = {};
  const seen = [];
  isolate({ addEventListener: (name, fn) => (listeners[name] ||= []).push(fn) }, (event) => seen.push(event.key));
  const fire = (name, more = {}) => {
    const event = { stopped: false, prevented: false, stopPropagation() { this.stopped = true; }, preventDefault() { this.prevented = true; }, ...more };
    for (const fn of listeners[name] || []) fn(event);
    return event;
  };
  assert.equal(fire("pointerup").stopped, false, "a canvas drag can end over the editor");
  for (const name of ["pointerdown", "mousedown", "dblclick", "contextmenu", "copy", "cut", "paste", "keyup"]) assert.equal(fire(name).stopped, true, name);
  assert.equal(fire("pointerup").stopped, true);
  const down = fire("keydown", { key: "Delete" });
  assert.equal(down.stopped, true);
  assert.equal(down.prevented, false, "typing keeps working");
  assert.deepEqual(seen, ["Delete"]);
  assert.equal(fire("paste").prevented, false);
  assert.equal(fire("drop", { dataTransfer: { types: ["Files"] } }).prevented, true);
  assert.equal(fire("drop", { dataTransfer: { types: ["text/plain"] } }).prevented, false);
}

console.log("test_events: ok");

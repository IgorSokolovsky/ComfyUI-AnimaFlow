/** Tests for keepWheelInScrollRegions. Run: node js/shared/test_keep_wheel.mjs */
import assert from "node:assert/strict";

import { keepWheelInScrollRegions } from "./canvas_zoom.mjs";

function setup() {
  const listeners = [];
  const win = {
    addEventListener: (type, fn, options) => listeners.push({ type, fn, options }),
    removeEventListener: (type, fn) => listeners.splice(listeners.findIndex((l) => l.fn === fn), 1),
  };
  const root = { nodeType: 1, style: {}, parentElement: null };
  const list = { nodeType: 1, style: { overflowY: "auto" }, parentElement: root, scrollTop: 0, scrollHeight: 300, clientHeight: 100 };
  root.contains = (n) => n === root || n === list;
  let time = 0;
  const uninstall = keepWheelInScrollRegions(root, { win, now: () => time, lockMs: 100 });
  const wheel = (extra = {}) => {
    const event = { target: list, deltaX: 0, deltaY: 50, stopped: false, prevented: false,
      stopPropagation() { event.stopped = true; }, preventDefault() { event.prevented = true; }, ...extra };
    listeners.forEach((l) => l.fn(event));
    return [event.stopped, event.prevented];
  };
  return { listeners, list, root, wheel, uninstall, at: (t) => { time = t; } };
}

const KEPT = [true, false];
const LEFT = [false, false];
const SWALLOWED = [true, true];

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("it listens in capture on the window and uninstalls", () => {
  const { listeners, uninstall } = setup();
  assert.deepEqual([listeners[0].type, listeners[0].options.capture, listeners[0].options.passive], ["wheel", true, false]);
  uninstall();
  assert.equal(listeners.length, 0);
});

test("kept when a region wants it, left alone when none does", () => {
  const { wheel, root } = setup();
  assert.deepEqual(wheel({ deltaY: -50 }), LEFT);
  assert.deepEqual(wheel({ target: root }), LEFT);
  assert.deepEqual(wheel(), KEPT);
});

test("the end of a scroll does not zoom until the lock is over", () => {
  const { wheel, list, at } = setup();
  assert.deepEqual(wheel(), KEPT);
  list.scrollTop = 200;
  at(50);
  assert.deepEqual(wheel(), SWALLOWED);
  at(100);
  assert.deepEqual(wheel(), LEFT);
});

test("zoom keys and events outside the root are left alone", () => {
  const { wheel } = setup();
  assert.deepEqual(wheel({ ctrlKey: true }), LEFT);
  assert.deepEqual(wheel({ metaKey: true }), LEFT);
  wheel();
  assert.deepEqual(wheel({ target: {} }), LEFT);
});

test("nothing happens under Nodes 2.0", () => {
  const { wheel } = setup();
  globalThis.window = { LiteGraph: { vueNodesMode: true } };
  try {
    assert.deepEqual(wheel(), LEFT);
  } finally {
    delete globalThis.window;
  }
});

let failed = 0;
for (const [name, fn] of tests) {
  try {
    fn();
    console.log(`ok - ${name}`);
  } catch (error) {
    failed += 1;
    console.error(`FAIL - ${name}\n${error.stack}`);
  }
}
console.log(`\n${tests.length - failed}/${tests.length} tests passed`);
process.exit(failed ? 1 : 0);

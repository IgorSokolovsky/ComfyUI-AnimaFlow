/** Tests for search_menu.mjs. Run: node js/shared/test_search_menu.mjs */
import assert from "node:assert/strict";

import { filterItems, groupItems, openSearchMenu } from "./search_menu.mjs";

function makeElement(tag) {
  const e = {
    tagName: tag, style: {}, children: [], parentNode: null, listeners: {}, className: "", textContent: "", value: "",
    get parentElement() { return e.parentNode; },
    addEventListener(type, fn) { (e.listeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { e.listeners[type] = (e.listeners[type] || []).filter((f) => f !== fn); },
    appendChild(child) { e.children.push(child); child.parentNode = e; return child; },
    removeChild(child) { e.children = e.children.filter((c) => c !== child); child.parentNode = null; },
    replaceChildren(...next) { e.children = []; next.forEach((c) => e.appendChild(c)); },
    contains(node) { for (let n = node; n; n = n.parentNode) if (n === e) return true; return false; },
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 40, bottom: 20, width: 40, height: 20 }),
    focus() { e.focused = true; },
    fire(type) { (e.listeners[type] || []).forEach((fn) => fn({ target: e, stopPropagation() {} })); },
  };
  return e;
}

function makeDoc() {
  const win = { innerWidth: 1200, innerHeight: 800, addEventListener() {}, removeEventListener() {}, setTimeout: (fn) => fn() };
  return { createElement: makeElement, head: makeElement("head"), body: makeElement("body"), defaultView: win };
}

const all = (e, found = []) => {
  found.push(e);
  e.children.forEach((c) => all(c, found));
  return found;
};
const byClass = (root, name) => all(root).filter((e) => e.className.split(" ").includes(name));
const texts = (root, name) => byClass(root, name).map((e) => e.textContent);
const tick = () => new Promise((r) => setTimeout(r, 0));

const ITEMS = [
  { id: "video/b.json", label: "b", group: "video" },
  { id: "a.json", label: "a", group: "" },
  { id: "picture/c.json", label: "c", group: "picture" },
];

const tests = [];
const test = (name, fn) => tests.push([name, fn]);

test("grouping and filtering", () => {
  assert.deepEqual(groupItems(ITEMS).map((g) => g.group), ["All", "picture", "video"]);
  assert.deepEqual(filterItems(ITEMS, " VIDEO ").map((i) => i.label), ["b"]);
  assert.equal(filterItems(ITEMS, "").length, 3);
});

function open(doc, extra = {}) {
  const anchor = makeElement("button");
  const options = { ctx: { doc, getCanvasEl: () => null }, anchorEl: anchor, ownerKey: "k",
    items: Promise.resolve(ITEMS), ...extra };
  return { handle: openSearchMenu(options), options };
}

test("loading, groups, the current choice, the fixed row and flat search", async () => {
  const doc = makeDoc();
  let picked = null;
  let extraPicked = false;
  const { handle } = open(doc, {
    currentId: "picture/c.json",
    onPick: (id) => { picked = id; },
    extra: [{ label: "From a file...", onPick: () => { extraPicked = true; } }],
  });
  assert.deepEqual(texts(doc.body, "wtn-sm-empty"), ["Loading..."]);
  await tick();
  assert.deepEqual(texts(doc.body, "wtn-sm-group"), ["All", "picture", "video"]);
  assert.deepEqual(texts(doc.body, "wtn-sm-current"), ["c"]);
  assert.equal(byClass(doc.body, "wtn-sm-current")[0].title, "picture/c.json");
  const search = byClass(doc.body, "wtn-sm-search")[0];
  assert.ok(search.focused);
  const panel = byClass(doc.body, "wtn-sm-panel")[0];
  assert.deepEqual(panel.children.map((c) => c.className.split(" ").at(-1)), ["wtn-sm-search", "wtn-sm-extra", "wtn-sm-list"]);

  search.value = "b";
  search.fire("input");
  assert.deepEqual(texts(doc.body, "wtn-sm-group"), []);
  assert.deepEqual(texts(doc.body, "wtn-sm-row"), ["From a file...", "video/b"]);
  search.value = "zzz";
  search.fire("input");
  assert.deepEqual(texts(doc.body, "wtn-sm-empty"), ["No matches."]);
  search.value = "";
  search.fire("input");

  byClass(doc.body, "wtn-sm-row").find((r) => r.textContent === "a").fire("click");
  assert.equal(picked, "a.json");
  assert.equal(doc.body.children.length, 0);
  assert.ok(handle);

  open(doc, { extra: [{ label: "From a file...", onPick: () => { extraPicked = true; } }] });
  byClass(doc.body, "wtn-sm-extra")[0].fire("click");
  assert.ok(extraPicked);
  assert.equal(doc.body.children.length, 0);
});

test("a second open of the same menu closes it", () => {
  const doc = makeDoc();
  let closed = 0;
  const first = open(doc, { onClose: () => { closed += 1; } });
  assert.ok(first.handle);
  assert.equal(openSearchMenu(first.options), null);
  assert.equal(doc.body.children.length, 0);
  assert.equal(closed, 1);
});

test("empty and failed lists", async () => {
  for (const [load, message] of [[async () => [], "No saved workflows."],
    [async () => { throw new Error("x"); }, "The list could not be loaded."]]) {
    const doc = makeDoc();
    const { handle } = open(doc, { items: load() });
    await tick();
    assert.deepEqual(texts(doc.body, "wtn-sm-empty"), [message]);
    handle.close();
  }
});

let failed = 0;
for (const [name, fn] of tests) {
  try {
    await fn();
    console.log(`ok - ${name}`);
  } catch (error) {
    failed += 1;
    console.error(`FAIL - ${name}\n${error.stack}`);
  }
}
console.log(`\n${tests.length - failed}/${tests.length} tests passed`);
process.exit(failed ? 1 : 0);

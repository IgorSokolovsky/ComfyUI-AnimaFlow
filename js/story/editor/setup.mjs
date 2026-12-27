// The Setup tab: the picture workflows and ComfyUI's memory.
import { button, dialog, el } from "./dom.mjs";
import { closeDialogs, host } from "./host.mjs";
import { isolate } from "./events.mjs";
import { busy, watchers } from "./make.mjs";
import { comfy, release } from "./runner.mjs";
import { section } from "./sections.mjs";
import { S, draw } from "./store.mjs";
import { KINDS, W, chooseWorkflow, clearWorkflow, watchWorkflows } from "./workflows.mjs";
import { captured, listWorkflows, readWorkflow } from "../run.mjs";
import { activeOverlayRef, closeOverlayIfOwnedBy } from "../../shared/overlay.mjs";
import { openSearchMenu } from "../../shared/search_menu.mjs";

let memory = { line: "", freeing: false };
let layer = null;
let menuOpen = false;

export const menuShown = () => menuOpen;
export function closeMenu() {
  for (const [kind] of KINDS) closeOverlayIfOwnedBy(menuKey(kind));
}

const menuKey = (kind) => "wtn-story-workflow:" + kind;

// The menu has to sit inside the editor while it is full screen, or it would not be seen.
function menuDocument() {
  if (!layer) {
    layer = document.createElement("div");
    isolate(layer);
    document.body.append(layer);
  }
  return { createElement: (tag) => document.createElement(tag), getElementById: (id) => document.querySelector("#" + id),
    head: document.head, body: host.full ? host.root : layer, defaultView: window };
}

const menuItem = (path) => {
  const slash = path.lastIndexOf("/");
  return { id: path, label: path.slice(slash + 1).replace(/\.json$/i, ""), group: path.slice(0, Math.max(0, slash)) };
};

function fromFile(kind) {
  const input = el("input", { type: "file", accept: ".json,application/json" });
  input.addEventListener("change", () => {
    const file = input.files[0];
    if (!file) return;
    chooseWorkflow(kind, { source: "stored", name: file.name, read: async () => {
      try {
        return JSON.parse(await file.text());
      } catch {
        throw new Error("This file is not valid JSON.");
      }
    } });
  });
  input.click();
}

function openMenu(kind, anchorEl) {
  const chosen = W.chosen[kind];
  const canvas = captured(kind);
  const handle = openSearchMenu({
    ctx: { doc: menuDocument(), getCanvasEl: () => comfy.app.canvas?.canvas },
    anchorEl,
    ownerKey: menuKey(kind),
    items: listWorkflows(comfy.api).then((paths) => paths.filter((path) => path.endsWith(".json")).map(menuItem)), // the server takes no other
    currentId: chosen?.source === "saved" ? chosen.path : null,
    extra: [...(canvas ? [{ label: "Use the open canvas", onPick: () => chooseWorkflow(kind, { source: "stored", name: canvas.name, ready: canvas.output }) }] : []),
      { label: "From a file...", onPick: () => fromFile(kind) }],
    onPick: (path) => chooseWorkflow(kind, { source: "saved", name: path, path, read: () => readWorkflow(comfy.api, path) }),
    // Later, so the Escape that closed the menu does not also leave full screen.
    onClose: () => setTimeout(() => { menuOpen = Boolean(activeOverlayRef.current); }),
  });
  menuOpen = Boolean(handle);
}

export const shortName = (name) => name.replace(/\.json$/i, "");
const technical = (note) => note.startsWith("Kept "); // counts of what was filled in

function workflowRow([kind, title, what, need]) {
  const chosen = W.chosen[kind];
  const state = W.state[kind] || {};
  const choose = button("Choose", () => openMenu(kind, choose), "", { disabled: Boolean(state.busy) });
  const notes = state.notes || [];
  const row = section("setup-" + kind, title, chosen ? shortName(chosen.name) : "Not chosen",
    el("p", { className: "soft small", textContent: what + " " + need }),
    el("div", { className: "row" }, choose, chosen ? button("Clear", () => clearWorkflow(kind), "bare") : null),
    state.busy ? el("p", { className: "busy", textContent: state.busy }) : null,
    state.error ? el("p", { className: "look small", attrs: { role: "alert" }, textContent: state.error }) : null,
    state.problem ? el("p", { className: "look small", textContent: state.problem }) : null,
    chosen && !state.busy && !state.error ? el("p", { className: "fine small", textContent: "Ready" }) : null,
    notes.filter((note) => !technical(note)).map((note) => el("p", { className: "soft small", textContent: note })));
  if (chosen) row.querySelector("summary span").title = [chosen.path || chosen.name, ...notes.filter(technical)].join("\n");
  return row;
}

async function freeMemory() {
  memory = { line: "Freeing memory…", freeing: true };
  repaint();
  memory = { line: await release(), freeing: false };
  repaint();
}

export function setupPanel() {
  return el("div", { className: "stack setup" }, W.problem ? el("p", { className: "look small", textContent: W.problem }) : null, KINDS.map(workflowRow),
    el("div", { className: "row" }, button("Free memory", freeMemory, "", { disabled: memory.freeing || busy() })),
    memory.line ? el("p", { className: "small", attrs: { role: "status" }, textContent: memory.line }) : null,
    el("p", { className: "soft small", textContent: "Memory is freed by itself when another workflow runs." }));
}

const written = () => Boolean(S.film && S.film.episodes.length);

function repaint() {
  draw();
  for (const fn of watchers) fn();
}

export function openSetup() {
  closeDialogs();
  if (written()) {
    S.item = null;
    S.tab = "setup";
    return draw();
  }
  // Without a written film there is no left column to hold it.
  const body = el("div", {}, setupPanel());
  const box = dialog("Setup", body);
  const paint = () => body.replaceChildren(setupPanel());
  watchers.add(paint);
  box.addEventListener("close", () => watchers.delete(paint));
}

export const watchSetup = () => watchWorkflows(repaint);

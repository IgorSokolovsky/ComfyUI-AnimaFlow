// The Setup tab: the picture workflows and ComfyUI's memory.
import { button, dialog, el } from "./dom.mjs";
import { dialogs, host } from "./host.mjs";
import { openMenu } from "./menu.mjs";
import { busy, watchers } from "./make.mjs";
import { comfy, release } from "./runner.mjs";
import { section } from "./sections.mjs";
import { S, draw } from "./store.mjs";
import { KINDS, W, chooseWorkflow, clearWorkflow, watchWorkflows } from "./workflows.mjs";
import { captured, listWorkflows, readWorkflow } from "../run.mjs";

let memory = { line: "", freeing: false };

const menuKey = (kind) => "wtn-story-workflow:" + kind;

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

function chooseFrom(kind, anchorEl) {
  const chosen = W.chosen[kind];
  const canvas = captured(kind);
  openMenu(menuKey(kind), anchorEl, {
    items: listWorkflows(comfy.api).then((paths) => paths.filter((path) => path.endsWith(".json")).map(menuItem)), // the server takes no other
    currentId: chosen?.source === "saved" ? chosen.path : null,
    extra: [...(canvas ? [{ label: "Use the open canvas", onPick: () => chooseWorkflow(kind, { source: "stored", name: canvas.name, ready: canvas.output }) }] : []),
      { label: "From a file...", onPick: () => fromFile(kind) }],
    onPick: (path) => chooseWorkflow(kind, { source: "saved", name: path, path, read: () => readWorkflow(comfy.api, path) }),
  });
}

export const shortName = (name) => name.replace(/\.json$/i, "");
const technical = (note) => note.startsWith("Kept "); // counts of what was filled in

function workflowRow([kind, title, what, need]) {
  const chosen = W.chosen[kind];
  const state = W.state[kind] || {};
  const choose = button("Choose", () => chooseFrom(kind, choose), "", { disabled: Boolean(state.busy) });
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

let box = null; // the Setup dialog, while one is open

// The opener may have been drawn again meanwhile, so it is found by its text.
function refocus(opener) {
  if (opener?.tagName !== "BUTTON") return;
  const home = opener.closest("dialog") || host.root;
  const name = (node) => node.getAttribute("aria-label") || node.textContent;
  const label = name(opener);
  return () => {
    const same = opener.isConnected ? opener : Array.from(home.querySelectorAll("button")).find((node) => name(node) === label);
    same?.focus({ preventScroll: true });
  };
}

export function openSetup(event) {
  if (box) return;
  if (!dialogs.size && written()) {
    S.item = null;
    S.tab = "setup";
    return draw();
  }
  // Over another window, or without a left column to hold it (no written film yet).
  const back = refocus(event?.currentTarget || document.activeElement);
  const body = el("div", {}, setupPanel());
  const mine = box = dialog("Setup", body);
  const paint = () => {
    body.replaceChildren(setupPanel());
    // Keys must not fall through to ComfyUI when the focused control is replaced.
    if (document.activeElement === document.body) mine.focus({ preventScroll: true });
  };
  watchers.add(paint);
  mine.addEventListener("close", () => {
    watchers.delete(paint);
    box = null;
    back?.();
  });
}

export const watchSetup = () => watchWorkflows(repaint);

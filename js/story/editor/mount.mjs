// The node's side of the editor: its DOM widget, its size, and which node shows the one editor.
import { app } from "/scripts/app.js";
import { api } from "/scripts/api.js";
import { injectTheme } from "../../shared/theme.mjs";
import { applyNodeChrome } from "../../shared/node_chrome.mjs";
import { isGraphLoading } from "../../shared/graph_loading.mjs";
import { installCanvasZoomPassthrough, keepWheelInScrollRegions } from "../../shared/canvas_zoom.mjs";
import { isSizeLike } from "../../shared/size.mjs";
import { connect } from "./api.mjs";
import { buildEditor, openWanted, pauseEditor, startEditor, stopEditor } from "./app.mjs";
import { host } from "./host.mjs";
import { createOwnership } from "./ownership.mjs";
import { S, draw } from "./store.mjs";
import { connectComfy } from "./runner.mjs";
import { clampSize, DEFAULT_H, DEFAULT_W, MIN_H } from "./sizing.mjs";

const SHEETS = ["base", "layout", "parts", "timeline", "overlays"];
const ownership = createOwnership();
let queue = Promise.resolve();
let releaseWheel = () => {};

connect(api);
connectComfy({ api, app, LiteGraph: () => window.LiteGraph });
const chain = (work) => { queue = queue.then(work).catch((error) => console.error("[AnimaFlow Story]", error)); };
const tick = () => new Promise((resolve) => { setTimeout(resolve); });
const wanted = (node) => String(node.properties?.story_film || "");

function injectStyles() {
  injectTheme();
  for (const name of SHEETS) {
    const id = "wtn-story-editor-" + name;
    if (document.querySelector("#" + id)) continue;
    const link = document.createElement("link");
    Object.assign(link, { id, rel: "stylesheet", href: new URL("./css/" + name + ".css", import.meta.url).href });
    document.head.appendChild(link);
  }
}

function keeper(node) {
  return (id) => {
    const properties = node.properties || (node.properties = {});
    if (id) properties.story_film = id;
    else delete properties.story_film;
  };
}

function activate(node) {
  chain(async () => {
    await tick(); // the node's saved properties are in place by now
    if (ownership.owner !== node || !node._storyView) return;
    const root = buildEditor();
    node._storyView.replaceChildren(root);
    startEditor(keeper(node));
    const release = keepWheelInScrollRegions(root);
    const passthrough = installCanvasZoomPassthrough(root, () => host.full ? null : app.canvas?.canvas);
    releaseWheel = () => { release(); passthrough(); };
    await openWanted(wanted(node));
  });
}

function deactivate() {
  if (!host.root) return;
  pauseEditor();
  releaseWheel();
  releaseWheel = () => {};
  host.root.remove();
  chain(stopEditor);
}

function elsewhere(node) {
  if (!node._storyView) return;
  const note = document.createElement("p");
  note.textContent = "Story Studio is already open in another node on this page.";
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn";
  button.textContent = "Use it here";
  button.addEventListener("click", () => {
    const before = ownership.take(node);
    if (before && before !== node) {
      deactivate();
      elsewhere(before);
    }
    node._storyView.replaceChildren();
    activate(node);
  });
  const box = document.createElement("div");
  box.className = "elsewhere";
  box.append(note, button);
  box.addEventListener("pointerdown", (event) => event.stopPropagation());
  node._storyView.replaceChildren(box);
}

// A graph made only to read a workflow must not take the editor.
function inBackground(node) {
  const graph = node.graph?.rootGraph || node.graph;
  const shown = app.rootGraph || app.graph;
  return Boolean(graph && shown && graph !== shown);
}

function fit(node) {
  const computeSize = node.computeSize;
  node.computeSize = function (...args) {
    const size = computeSize.apply(this, args);
    clampSize(size);
    return size;
  };
  const onResize = node.onResize;
  node.onResize = function (size) {
    clampSize(size);
    return onResize?.apply(this, arguments);
  };
}

export function mount(node) {
  if (node._storyView || node._storyRemoved || inBackground(node)) return;
  injectStyles();
  const configured = Boolean(node._storyConfigured) || isGraphLoading();
  const saved = isSizeLike(node.size) ? [node.size[0], node.size[1]] : null;
  const view = document.createElement("div");
  view.className = "wtn wtn-studio holder";
  const widget = node.addDOMWidget("story_studio", "story_studio", view, { serialize: false, getMinHeight: () => MIN_H - 60 });
  widget.serialize = false;
  widget.computeLayoutSize = () => ({ minHeight: MIN_H - 60, minWidth: 1 });
  fit(node);
  if (configured) {
    if (saved && isSizeLike(node.size)) {
      node.size[0] = saved[0];
      node.size[1] = saved[1];
    }
  } else {
    applyNodeChrome(node);
    node.setSize([Math.max(node.size[0], DEFAULT_W), Math.max(node.size[1], DEFAULT_H)]);
  }
  node._storyView = view;
  if (ownership.add(node)) activate(node);
  else elsewhere(node);
  node.setDirtyCanvas?.(true, true);
}

export function restore(node) {
  if (node._storyRemoved) return;
  if (!node._storyView) return mount(node);
  chain(async () => {
    await tick();
    if (ownership.owner !== node || !host.root) return;
    if (wanted(node) && wanted(node) !== S.id) await openWanted(wanted(node));
    else draw();
  });
}

export function destroy(node) {
  node._storyView = null;
  if (!ownership.remove(node)) return;
  deactivate();
  // Later, so that when the whole graph is cleared no other node picks it up on the way out.
  setTimeout(() => {
    const next = ownership.promote();
    if (next?._storyView) {
      next._storyView.replaceChildren();
      activate(next);
    }
  });
}

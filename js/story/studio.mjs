/** Story Studio node body: DOM and sizing. The work itself is in run.mjs. */

import { app } from "/scripts/app.js";
import { api } from "/scripts/api.js";
import { injectTheme } from "../shared/theme.mjs";
import { applyNodeChrome } from "../shared/node_chrome.mjs";
import { isGraphLoading } from "../shared/graph_loading.mjs";
import { installCanvasZoomPassthrough, keepWheelInScrollRegions } from "../shared/canvas_zoom.mjs";
import { openSearchMenu } from "../shared/search_menu.mjs";
import { closeOverlayIfOwnedBy } from "../shared/overlay.mjs";
import { copyToClipboard } from "../shared/clipboard.mjs";
import { isSizeLike } from "../shared/size.mjs";
import { NODE_CLASS, Studio, captureCanvas, progressText } from "./run.mjs";

const MIN_W = 460;
const MIN_H = 360;
const DEFAULT_W = 520;
const DEFAULT_H = 720;

const CSS = `
.wtn-story { color-scheme: dark; display: flex; flex-direction: column; height: 100%; box-sizing: border-box; overflow: hidden;
  color: var(--wtn-ink, #e7ecf3); font: 13px/1.4 var(--wtn-font-ui, sans-serif);
  background: var(--wtn-surface, #151a21); border: 1px solid var(--wtn-line, #28303b); border-radius: 8px; }
.wtn-story * { box-sizing: border-box; }
.wtn-story-body { flex: 1 1 0; min-height: 0; overflow-y: auto; padding: 10px; display: flex; flex-direction: column; gap: 8px; }
.wtn-story-body > * { flex: 0 0 auto; }
.wtn-story-row { display: flex; align-items: center; gap: 8px; }
.wtn-story-row .wtn-label { flex: 0 0 120px; }
.wtn-story-name { flex: 1 1 0; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wtn-story-buttons { display: flex; flex-wrap: wrap; gap: 6px; }
.wtn-story .wtn-btn:disabled { opacity: .4; cursor: default; }
.wtn-story-bar { height: 4px; background: var(--wtn-console, #0a0d12); border-radius: 2px; overflow: hidden; }
.wtn-story-bar div { height: 100%; background: var(--wtn-accent, #2dd4bf); }
.wtn-story-error { color: var(--wtn-bad, #f87171); white-space: pre-wrap; word-break: break-word; }
.wtn-story img { max-width: 100%; max-height: 260px; align-self: center; border-radius: 7px; }
.wtn-story-takes { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 8px; }
.wtn-story video { width: 100%; border-radius: 7px; background: #000; }
.wtn-story .wtn-log { max-height: 160px; overflow: auto; user-select: text; }
.wtn-story [hidden] { display: none !important; }
`;

function injectStyles() {
  injectTheme();
  if (document.getElementById("wtn-story-style")) return;
  const style = document.createElement("style");
  style.id = "wtn-story-style";
  style.textContent = CSS;
  document.head.appendChild(style);
}

function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text != null) e.textContent = text;
  return e;
}

function button(text, onClick) {
  const b = el("button", "wtn-btn", text);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}

const viewUrl = (file) =>
  api.apiURL(`/view?${new URLSearchParams({ filename: file.filename, subfolder: file.subfolder, type: "output" })}`);

function buildBody(getStudio) {
  const root = el("div", "wtn wtn-story");
  const body = el("div", "wtn-story-body");
  root.appendChild(body);
  for (const type of ["pointerdown", "mousedown", "dblclick"]) root.addEventListener(type, (e) => e.stopPropagation());

  const fileInput = el("input");
  fileInput.type = "file";
  fileInput.accept = ".json,application/json";
  fileInput.hidden = true;
  let fileSlot = null;
  fileInput.addEventListener("change", () => {
    const file = fileInput.files?.[0];
    if (file) getStudio()?.chooseFile(fileSlot, file);
    fileInput.value = "";
  });

  let menuKey = null;
  const closeMenu = () => {
    if (menuKey) closeOverlayIfOwnedBy(menuKey);
    menuKey = null;
  };
  function openMenu(slot, anchorEl) {
    const studio = getStudio();
    if (!studio) return;
    const key = `story-menu:${studio.node.id}:${slot}`;
    const ref = studio.ref(slot);
    openSearchMenu({
      ctx: { doc: document, getCanvasEl: () => app.canvas?.canvas },
      anchorEl,
      ownerKey: key,
      items: studio.listSaved().then((paths) => paths.map(menuItem)),
      currentId: ref?.source === "saved" ? ref.path : null,
      extra: [{
        label: "From a file...",
        onPick: () => {
          fileSlot = slot;
          fileInput.click();
        },
      }],
      onPick: (path) => getStudio()?.chooseSaved(slot, path),
    });
    menuKey = key;
  }

  const names = {};
  const chooseButtons = [];
  for (const [slot, label] of [["picture", "Picture workflow"], ["video", "Video workflow"]]) {
    const row = el("div", "wtn-story-row");
    names[slot] = el("span", "wtn-story-name");
    const choose = button("Choose", () => openMenu(slot, choose));
    chooseButtons.push(choose);
    row.append(el("span", "wtn-label", label), names[slot], choose);
    body.appendChild(row);
  }
  body.append(fileInput);

  const actions = el("div", "wtn-story-buttons");
  const buttons = {
    picture: button("Make a picture", () => getStudio()?.makePicture()),
    clip: button("Make a clip", () => getStudio()?.makeClip(1)),
    again: button("Make the clip again", () => getStudio()?.makeClip(1)),
    next: button("Make the next clip", () => getStudio()?.makeClip(2)),
    stop: button("Stop", () => getStudio()?.stop()),
    free: button("Free memory", () => getStudio()?.freeMemory()),
  };
  actions.append(...Object.values(buttons));

  const status = el("div");
  const bar = el("div", "wtn-story-bar");
  const fill = el("div");
  bar.appendChild(fill);
  const error = el("div", "wtn-story-error");
  const image = el("img");
  image.alt = "Test picture";
  const takes = el("div", "wtn-story-takes");

  const details = el("details", "wtn-collapse");
  const inner = el("div", "wtn-collapse__bd");
  const log = el("div", "wtn-log");
  const copy = button("Copy", async () => {
    const result = await copyToClipboard(log.textContent, document);
    copy.textContent = result.ok ? "Copied" : "Copy failed";
    setTimeout(() => { copy.textContent = "Copy"; }, 1500);
  });
  inner.append(copy, log);
  details.append(el("summary", null, "Details"), inner);
  body.append(actions, status, bar, error, image, takes, details);

  let takesKey = "";
  let imageKey = "";
  function paint(studio) {
    for (const slot of ["picture", "video"]) {
      names[slot].textContent = studio.workflowLabel(slot);
      names[slot].title = names[slot].textContent;
    }
    for (const choose of chooseButtons) choose.disabled = !!studio.run;
    if (studio.run) closeMenu();
    for (const [name, state] of Object.entries(studio.buttons())) {
      buttons[name].disabled = !state.enabled;
      buttons[name].classList.toggle("wtn-btn--primary", state.primary);
    }
    const progress = studio.run?.progress;
    status.textContent = [studio.status, progressText(progress)].filter(Boolean).join(" ");
    bar.hidden = !progressText(progress);
    fill.style.width = progress?.max > 0 ? `${Math.min(100, (100 * progress.value) / progress.max)}%` : "0";
    error.textContent = studio.error;
    error.hidden = !studio.error;

    const picture = studio.picture;
    image.hidden = !picture;
    if (picture && picture.name !== imageKey) {
      imageKey = picture.name;
      image.src = viewUrl(picture);
    }

    // Rebuild the videos only when the list changes, so playback is not reset.
    const key = studio.takes.map((t) => `${t.subfolder}/${t.filename}`).join("|");
    if (key !== takesKey) {
      takesKey = key;
      takes.replaceChildren(
        ...studio.takes.map((t) => {
          const card = el("div");
          const video = el("video");
          video.controls = true;
          video.preload = "metadata";
          video.src = viewUrl(t);
          card.append(el("div", "wtn-label", `Clip ${t.clip}, take ${t.take}`), video);
          return card;
        }),
      );
    }
    log.textContent = studio.lines.join("\n");
  }
  return { root, paint, closeMenu };
}

function menuItem(path) {
  const slash = path.lastIndexOf("/");
  return { id: path, label: path.slice(slash + 1).replace(/\.json$/i, ""), group: path.slice(0, Math.max(0, slash)) };
}

function clampWidth(size) {
  if (isSizeLike(size, 1) && size[0] < MIN_W) size[0] = MIN_W;
}

export function mount(node) {
  if (node._storyStudio || node._storyRemoved) return;
  injectStyles();
  const configured = !!node._storyConfigured || isGraphLoading();
  const saved = isSizeLike(node.size) ? [node.size[0], node.size[1]] : null;

  const view = buildBody(() => node._storyStudio);
  const widget = node.addDOMWidget("story_studio", "story_studio", view.root, {
    serialize: false,
    getMinHeight: () => MIN_H,
  });
  widget.serialize = false;
  widget.computeLayoutSize = () => ({ minHeight: MIN_H, minWidth: 1 });
  installCanvasZoomPassthrough(view.root, () => app.canvas?.canvas);
  const releaseWheel = keepWheelInScrollRegions(view.root);
  node._storyCleanup = () => {
    releaseWheel();
    view.closeMenu();
  };

  const computeSize = node.computeSize;
  node.computeSize = function (...args) {
    const size = computeSize.apply(this, args);
    clampWidth(size);
    return size;
  };
  const onResize = node.onResize;
  node.onResize = function (size) {
    clampWidth(size);
    return onResize?.apply(this, arguments);
  };

  if (configured) {
    if (saved && isSizeLike(node.size)) {
      node.size[0] = saved[0];
      node.size[1] = saved[1];
    }
  } else {
    applyNodeChrome(node);
    node.setSize([Math.max(node.size[0], DEFAULT_W), Math.max(node.size[1], DEFAULT_H)]);
  }

  node._storyStudio = new Studio(node, {
    app,
    api,
    LiteGraph: () => window.LiteGraph,
    siblings: () => (node.graph?._nodes || []).filter((n) => (n.comfyClass || n.type) === NODE_CLASS),
    onChange: () => {
      if (node._storyStudio) view.paint(node._storyStudio);
      node.setDirtyCanvas?.(true, false);
    },
  });
  view.paint(node._storyStudio);
}

export function restore(node) {
  if (node._storyRemoved) return;
  if (!node._storyStudio) mount(node);
  else node._storyStudio.restore();
}

export function destroy(node) {
  node._storyCleanup?.();
  node._storyCleanup = null;
  node._storyStudio?.destroy();
  node._storyStudio = null;
}

export async function useCanvas(slot) {
  const name = app.extensionManager?.workflow?.activeWorkflow?.filename || "Open workflow";
  try {
    await captureCanvas(slot, app, name);
  } catch (error) {
    console.error("[AnimaFlow Story] could not read the open workflow:", error);
    alert(`Story Studio could not read the open workflow: ${error?.message || error}`);
  }
}

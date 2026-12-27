// The shared search menu, placed so that it is also seen while the editor is full screen.
import { host } from "./host.mjs";
import { isolate } from "./events.mjs";
import { comfy } from "./runner.mjs";
import { activeOverlayRef, closeOverlayIfOwnedBy } from "../../shared/overlay.mjs";
import { openSearchMenu } from "../../shared/search_menu.mjs";

const keys = new Set();
let layer = null;
let open = false;

export const menuShown = () => open;
export function closeMenu() {
  for (const key of keys) closeOverlayIfOwnedBy(key);
}

function menuDocument() {
  if (!layer) {
    layer = document.createElement("div");
    isolate(layer);
    document.body.append(layer);
  }
  return { createElement: (tag) => document.createElement(tag), getElementById: (id) => document.querySelector("#" + id),
    head: document.head, body: host.full ? host.root : layer, defaultView: window };
}

export function openMenu(key, anchorEl, options) {
  keys.add(key);
  const handle = openSearchMenu({
    ctx: { doc: menuDocument(), getCanvasEl: () => comfy.app.canvas?.canvas }, anchorEl, ownerKey: key, ...options,
    // Later, so the Escape that closed the menu does not also leave full screen.
    onClose: () => setTimeout(() => { open = Boolean(activeOverlayRef.current); }),
  });
  open = Boolean(handle);
}

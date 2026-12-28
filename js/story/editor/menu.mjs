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

function menuDocument(dialog) {
  if (!layer) {
    layer = document.createElement("div");
    isolate(layer);
    document.body.append(layer);
  }
  return { createElement: (tag) => document.createElement(tag), getElementById: (id) => document.querySelector("#" + id),
    head: document.head, body: dialog || (host.full ? host.root : layer), defaultView: window };
}

export function openMenu(key, anchorEl, options) {
  keys.add(key);
  // A modal dialog is on the top layer and makes the rest of the page inert, so the menu goes inside it.
  const dialog = anchorEl.closest("dialog");
  const keepDialog = (event) => { if (event.key === "Escape") event.preventDefault(); };
  const shut = () => closeOverlayIfOwnedBy(key);
  const handle = openSearchMenu({
    ctx: { doc: menuDocument(dialog), getCanvasEl: () => comfy.app.canvas?.canvas }, anchorEl, ownerKey: key, ...options,
    onClose: () => {
      if (dialog) {
        window.removeEventListener("keydown", keepDialog, true);
        dialog.removeEventListener("close", shut);
      }
      // Later, so the Escape that closed the menu does not also leave full screen.
      setTimeout(() => {
        open = Boolean(activeOverlayRef.current);
        if (dialog?.isConnected && document.activeElement === document.body) (anchorEl.isConnected ? anchorEl : dialog).focus({ preventScroll: true });
      });
    },
  });
  open = Boolean(handle);
  if (handle && dialog) {
    window.addEventListener("keydown", keepDialog, true);
    dialog.addEventListener("close", shut);
  }
}

/** A floating menu with a search box and a list grouped by folder, anchored to a button. */

import {
  openOverlayWithZoom,
  closeOverlayIfOwnedBy,
  closeOverlaysNotAncestorOf,
  activeOverlayRef,
} from "./overlay.mjs";
import { injectTheme } from "./theme.mjs";

const STYLE_ID = "wtn-sm-style";
const MIN_LIST_HEIGHT_PX = 40;

const CSS = `
.wtn-sm-panel { color-scheme: dark; width: 316px; max-height: 62vh; display: flex; flex-direction: column; gap: 6px;
  padding: 9px 9px 8px; box-sizing: border-box; border-radius: 10px;
  background: var(--wtn-surface-2, #1b212a); border: 1px solid var(--wtn-line, #28303b);
  box-shadow: var(--wtn-shadow, 0 20px 46px rgba(0,0,0,.66));
  font: 12px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: var(--wtn-ink, #e7ecf3); }
.wtn-sm-search { flex: none; width: 100%; box-sizing: border-box; background: var(--wtn-console, #0a0d12);
  border: 1px solid var(--wtn-accent-deep, #14b8a6); color: var(--wtn-ink, #e7ecf3);
  padding: 6px 8px; border-radius: 6px; font-size: 12px; }
.wtn-sm-list { flex: 1 1 auto; min-height: ${MIN_LIST_HEIGHT_PX}px; overflow-y: auto;
  display: flex; flex-direction: column; gap: 2px; }
.wtn-sm-group { font-family: var(--wtn-font-mono, monospace); font-size: 10px; letter-spacing: .09em;
  text-transform: uppercase; color: var(--wtn-ink-faint, #5f6c7d); margin: 8px 2px 3px; }
.wtn-sm-group:first-child { margin-top: 2px; }
.wtn-sm-empty { padding: 14px 6px; color: var(--wtn-ink-dim, #93a0b1); text-align: center; }
.wtn-sm-row { flex: none; width: 100%; box-sizing: border-box; padding: 6px 7px; border-radius: 7px; cursor: pointer;
  border: 1px solid transparent; background: transparent; color: var(--wtn-ink, #e7ecf3); font-size: 12px;
  text-align: left; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.wtn-sm-row:hover { border-color: var(--wtn-accent-deep, #14b8a6); }
.wtn-sm-row.wtn-sm-current { border-color: var(--wtn-accent-deep, #14b8a6); color: var(--wtn-accent-strong, #34e5d2); }
.wtn-sm-extra { border-color: var(--wtn-line, #28303b); }
`;

function el(doc, tag, className, text) {
  const e = doc.createElement(tag);
  if (className) e.className = className;
  if (text != null) e.textContent = text;
  return e;
}

function injectStyles(doc) {
  if (typeof document !== "undefined") injectTheme();
  if (doc.getElementById?.(STYLE_ID)) return;
  const style = el(doc, "style");
  style.id = STYLE_ID;
  style.textContent = CSS;
  (doc.head || doc.body).appendChild(style);
}

export function filterItems(items, term) {
  const q = String(term || "").trim().toLowerCase();
  if (!q) return items.slice();
  return items.filter((i) => `${i.id}\n${i.label}`.toLowerCase().includes(q));
}

/** Items without a group come first under "All", then the folders by name. */
export function groupItems(items) {
  const groups = new Map();
  for (const item of items) {
    const name = item.group || "";
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(item);
  }
  return [...groups.keys()]
    .sort((a, b) => a.localeCompare(b))
    .map((name) => ({ group: name || "All", items: groups.get(name) }));
}

/**
 * items: a promise of [{id, label, group}]; extra: fixed rows [{label, onPick}].
 * Returns the overlay handle, or null when this call closed the same menu.
 */
export function openSearchMenu({ ctx, anchorEl, ownerKey, items, currentId, extra = [], onPick, onClose }) {
  const loaded = Promise.resolve(items);
  loaded.catch(() => {});
  if (closeOverlayIfOwnedBy(ownerKey)) return null;
  closeOverlaysNotAncestorOf(anchorEl);

  const { doc } = ctx;
  injectStyles(doc);

  const panel = el(doc, "div", "wtn-sm-panel wtn");
  const search = el(doc, "input", "wtn-sm-search");
  search.type = "text";
  search.placeholder = "Search...";
  search.spellcheck = false;
  panel.appendChild(search);

  let handle = null;
  const row = (className, label, title, pick) => {
    const button = el(doc, "button", className, label);
    button.type = "button";
    button.title = title;
    button.addEventListener("click", (e) => {
      e.stopPropagation();
      handle.close();
      pick();
    });
    return button;
  };
  for (const item of extra) panel.appendChild(row("wtn-sm-row wtn-sm-extra", item.label, item.label, () => item.onPick()));

  const list = el(doc, "div", "wtn-sm-list");
  panel.appendChild(list);

  let all = null;
  let problem = "";
  const addItem = (item, label) => {
    const current = item.id === currentId ? " wtn-sm-current" : "";
    list.appendChild(row(`wtn-sm-row${current}`, label, item.id, () => onPick?.(item.id)));
  };
  function render() {
    list.replaceChildren();
    const message = (text) => list.appendChild(el(doc, "div", "wtn-sm-empty", text));
    if (problem) return message(problem);
    if (!all) return message("Loading...");
    const found = filterItems(all, search.value);
    if (!found.length) return message(all.length ? "No matches." : "No saved workflows.");
    if (search.value.trim()) {
      for (const item of found) addItem(item, item.group ? `${item.group}/${item.label}` : item.label);
      return;
    }
    for (const group of groupItems(found)) {
      list.appendChild(el(doc, "div", "wtn-sm-group", group.group));
      for (const item of group.items) addItem(item, item.label);
    }
  }
  search.addEventListener("input", render);
  render();

  handle = openOverlayWithZoom(ctx.getCanvasEl, doc, anchorEl, panel, "below", () => {
    if (activeOverlayRef.current === handle) activeOverlayRef.current = null;
    onClose?.();
  }, "wtn-sm-overlay wtn");
  handle.ownerKey = ownerKey;
  activeOverlayRef.current = handle;
  handle.reposition?.({ minHeight: (search.getBoundingClientRect?.().height || 0) + MIN_LIST_HEIGHT_PX });
  search.focus?.();

  loaded.then(
    (result) => {
      all = result;
      render();
    },
    () => {
      problem = "The list could not be loaded.";
      render();
    },
  );
  return handle;
}

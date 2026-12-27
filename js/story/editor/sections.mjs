// A foldable section of the right column. Which ones are open is remembered in this browser.
import { el } from "./dom.mjs";

const KEY = "wtn-story-sections";
let open = null;

function read() {
  if (open) return open;
  try { open = new Set(JSON.parse(localStorage.getItem(KEY))); } catch { open = null; }
  if (!open || !open.size) open = new Set(["shot", "prompt", "join"]);
  return open;
}

export function setOpen(id, on) {
  read()[on ? "add" : "delete"](id);
  try { localStorage.setItem(KEY, JSON.stringify([...open])); } catch { /* remembered until reload */ }
}

export function section(id, title, summary, ...body) {
  const node = el("details", { className: "sec", open: read().has(id), attrs: { "data-sec": id } },
    el("summary", {}, title, el("span", { textContent: summary, title: summary })), el("div", { className: "bd stack" }, ...body));
  node.addEventListener("toggle", () => { if (node.isConnected) setOpen(id, node.open); });
  return node;
}

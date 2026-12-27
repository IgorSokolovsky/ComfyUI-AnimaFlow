// The right side: the selected clip.
import { clipDetails } from "./clip.mjs";
import { $, el } from "./dom.mjs";
import { S, draw, onDraw, selected } from "./store.mjs";
import { finishPanel } from "./finish.mjs";

const CONTROLS = "button, input, textarea, select, summary";

// Draws new content and leaves the focus and the scroll position where they were.
export function refill(box, key, content, scroller = box) {
  const same = box.dataset.key === key;
  const top = same ? scroller.scrollTop : 0;
  const active = document.activeElement;
  const place = same ? Array.from(box.querySelectorAll(CONTROLS)).indexOf(active) : -1;
  const caret = place >= 0 && typeof active.selectionStart === "number" ? [active.selectionStart, active.selectionEnd] : null;
  box.dataset.key = key;
  box.replaceChildren(content);
  scroller.scrollTop = top;
  const next = place >= 0 ? box.querySelectorAll(CONTROLS)[place] : null;
  next?.focus({ preventScroll: true });
  // A redraw can come while someone types, for example when a picture is finished.
  if (caret) next?.setSelectionRange?.(...caret);
}

function paint() {
  if (!S.film || !S.film.episodes.length) return; // the start screen fills this side
  const entry = selected();
  const finishing = S.right === "finish";
  const tab = (id, name) => el("button", { type: "button", textContent: name, attrs: { "aria-pressed": String(S.right === id) }, on: { click: () => { S.right = id; draw(); } } });
  const content = finishing ? finishPanel() : entry ? clipDetails(entry) : [el("p", { className: "soft", textContent: "Select a clip to see its details." })];
  // The Finish panel disables only what changes something, so finished films stay playable.
  refill($("right"), finishing ? "finish" : entry ? entry.clip.id : "", el("div", {}, el("div", { className: "tabs" }, tab("clip", "Clip"), tab("finish", "Finish")),
    finishing ? el("div", { className: "stack" }, content) : el("fieldset", { disabled: S.readOnly }, content)));
}

export function initDetails() {
  onDraw("right", paint);
}

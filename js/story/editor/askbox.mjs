// The box under the player: talk to the writer, see what it did, and undo it.
import { $, button, el, iconButton, show } from "./dom.mjs";
import { blockedText } from "./blocked.mjs";
import { byId, missing } from "./film.mjs";
import { S, canUndo, onDraw, selected, undoLast } from "./store.mjs";
import { requestChange, stopWriting } from "./writer.mjs";
import { openSettings } from "./settings.mjs";
import { host } from "./host.mjs";

let film = null;
let wish, send, form, answer;

function submit() {
  const typing = document.activeElement === wish;
  const request = wish.value.trim();
  if (!request || S.work || S.readOnly || (!S.item && !selected())) return;
  wish.value = "";
  requestChange(request).then(() => {
    // Nothing changed: give the words back, so they can be improved.
    if (S.said && (S.said.blocked || S.said.bad) && !wish.value) wish.value = request;
    if (typing && document.activeElement === host.root) wish.focus();
  });
}

function ideas(entry) {
  const list = [entry.scene.light === "night" ? "Make it daytime" : "Make it night", "Make it rain", "Make the dialogue shorter", "Add a clip after this"];
  return el("div", { className: "row ideas" }, list.map((idea) => button(idea, () => { wish.value = idea; submit(); }, "", { disabled: S.readOnly })));
}

export function said() {
  if (S.work) return el("div", { className: "row" }, el("span", { className: "busy", textContent: S.work.text }), S.work.stop || !(S.work.many || missing(S.film)) ? null : button("Stop", stopWriting, "bare"));
  if (!S.said) return null;
  if (S.said.blocked) return blockedText(S.said.blocked);
  return el("div", { className: "row" }, el("span", { className: S.said.bad ? "look" : "", textContent: S.said.text }),
    S.said.undo && canUndo() ? button("Undo", undoLast, "bare") : null, S.said.settings ? button("Open Settings", openSettings, "bare") : null);
}

function paint() {
  if (film !== S.id) { // a request belongs to the film it was typed in
    film = S.id;
    wish.value = "";
  }
  const ready = Boolean(S.film && S.film.episodes.length);
  show($("ask"), ready);
  if (!ready) return;
  const entry = selected();
  const target = S.item ? "about " + (byId(S.film[S.item.kind], S.item.id).name || "this") : "in this clip";
  wish.placeholder = "Tell the writer what to change " + target;
  wish.setAttribute("aria-label", wish.placeholder);
  wish.disabled = send.disabled = S.readOnly || Boolean(S.work) || (!S.item && !entry);
  answer.replaceChildren(...[said(), entry && !S.work && !S.item && !(S.said && S.said.blocked) ? ideas(entry) : null].filter(Boolean));
}

export function initAskBox() {
  wish = el("textarea", { id: "wish", maxLength: 4000, rows: 1 });
  send = iconButton("send", "Send to the writer", null);
  form = el("form", { className: "composer" }, wish, send);
  answer = el("div", { className: "said", attrs: { role: "status" } });
  $("ask").append(form, answer);
  form.addEventListener("submit", (event) => { event.preventDefault(); submit(); });
  wish.addEventListener("keydown", (event) => {
    // Enter sends, Shift+Enter makes a new line. isComposing: an unfinished word in some languages.
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    }
  });
  onDraw("ask", paint);
}

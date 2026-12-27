// The tour for first-time use. It points at each area; the real controls keep working.
import { api } from "./api.mjs";
import { $, button, el, show } from "./dom.mjs";
import { guideBox, localRect } from "./geometry.mjs";
import { host, listen } from "./host.mjs";
import { S } from "./store.mjs";

const TOUR = [
  ["bar", "Welcome to your film", "The teal button on the right shows the next step whenever there is one, such as making all missing pictures with one click. Your work is saved by itself, and the film's name opens your other films."],
  ["stage", "Watch your film", "Clips with a take play their video here, the others a sketch of what happens, with the dialogue as subtitles.", "Close this guide any time and press Play."],
  ["work", "Takes of the selected clip", "Make the clip, watch each take and approve the one you like. A clip that carries on starts from the approved take of the clip before."],
  ["ask", "Tell the writer what to change", "Write it in your own words, for example “let them argue”. Undo takes any change back."],
  ["left", "Script, cast and places", "Click a line to go to that moment. Cast & places holds everyone and everything in the film. Setup holds your picture and video workflows."],
  ["right", "The selected clip, and Finish", "Shots, pictures, length and the scene, in sections you can fold. Under Finish you join the approved clips, with music and subtitles."],
  ["time", "The timeline", "Every clip in order. Click one to select it, then drag its right edge to change its length. Drag along the scene names to move through the film."],
  ["steps", "How far you are", "Story, pictures, prompts, approved clips and the joined film. Click one to go there. On the right is what is being made."],
  ["my-characters", "My characters", "Make people once and use them in any film. You can also save someone from a film there."]];
let step = -1;
let before = null;

export const guideOpen = () => step >= 0;

export function aim() {
  if (step < 0) return;
  const node = $(TOUR[step][0]);
  if (!node || !host.root.offsetWidth) return;
  const card = $("guide");
  const box = guideBox(localRect(node, host.root), { width: card.offsetWidth, height: card.offsetHeight },
    { width: host.root.offsetWidth, height: host.root.offsetHeight });
  for (const [element, place] of [[$("ring"), box.ring], [card, box.card]]) {
    for (const [name, value] of Object.entries(place)) element.style[name] = value + "px";
  }
}

export function hideGuide() {
  step = -1;
  show($("ring"), false);
  show($("guide"), false);
}

export function endGuide() {
  hideGuide();
  api("PUT", "api/settings", { guide_seen: "yes" }).catch(() => {}); // it is only offered again
  if (before && before.isConnected) before.focus({ preventScroll: true });
}

function go(to) {
  if (step < 0) before = document.activeElement;
  if (to < 0 || to >= TOUR.length) return endGuide();
  step = to;
  show($("ring"), true);
  show($("guide"), true);
  const [, title, text, tip] = TOUR[to];
  const next = button(to === TOUR.length - 1 ? "Done" : "Next", () => go(to + 1), "go");
  $("guide").replaceChildren(el("h2", { textContent: title }), el("p", { textContent: text }), ...(tip ? [el("p", { className: "try", textContent: tip })] : []),
    el("div", { className: "row apart" }, el("span", { textContent: to + 1 + " of " + TOUR.length }), el("div", { className: "row" }, to ? button("Back", () => go(to - 1)) : button("Skip", () => go(-1), "bare"), next)));
  aim();
  next.focus({ preventScroll: true });
}

export const startGuide = () => { if (S.film && S.film.episodes.length) go(0); };

export const watchGuide = () => listen(window, "resize", aim);

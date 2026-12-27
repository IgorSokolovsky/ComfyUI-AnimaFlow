// The steps for one picture: one click with a chosen workflow, else copy the prompt and choose the result.
import { blockedText } from "./blocked.mjs";
import { button, el, field, image } from "./dom.mjs";
import { basis, jobFor, making, origin, pictureUrl, promptOf, reference, setPrompt } from "./film.mjs";
import { M, enqueue, keyOf, stateOf as jobState } from "./make.mjs";
import { progressBlock } from "./makeview.mjs";
import { choosePicture, copyPrompt, download, keepOriginal, stateOf, writePrompt } from "./pictures.mjs";
import { openSetup } from "./setup.mjs";
import { S } from "./store.mjs";
import { W } from "./workflows.mjs";

const TEXTS = {
  main: ["Make a picture", "The writer writes the prompt and you run it in ComfyUI.", "Write the prompt", "Make the picture", "Made from the description, with your picture workflow."],
  fit: ["Fit into this film", "The face stays the same. An image edit changes only the clothes and small details, and the look is updated for this film.", "Write the edit prompt", "Fit into the film"],
  face: ["Use this face", "An image edit keeps this face. Age, hair and clothes follow the description below.", "Write the edit prompt", "Make with this face"],
  sheet: ["Character sheet", "The same person from the front and from behind, with a large portrait, so they look the same in every clip.", "Write the sheet prompt", "Make the character sheet"],
};

function howToRun(state, want) {
  if (want === "main") return "Copied. Paste it into your image workflow and press Run. Save the picture you like, then choose it here.";
  return "Copied. In your image edit workflow, load " + (state.file || "the picture") + (state.file ? " (press R in ComfyUI if it is not in the list yet)" : "") + ", paste the prompt and press Run. Save the picture you like, then choose it here.";
}

export const specOf = (owner, want) => ({ film: owner.film() ? S.id : null, kind: owner.kind, id: owner.id, sheet: want === "sheet", name: owner.row().name || "No name yet" });

// What the button says with a chosen workflow.
export const makeLabel = (row, want) => (want === "sheet" ? row.sheet : row.picture) ? "Make another" : TEXTS[want][3];

// first: this is the main thing to do on screen, so it may take the filled button.
export function job(owner, want, first) {
  const row = owner.row();
  const state = stateOf(owner, want);
  const prompt = promptOf(row, want);
  const [title, text, write, , oneClick] = TEXTS[want];
  const ready = Boolean(W.chosen[jobFor(want)]);
  const spec = specOf(owner, want);
  const running = jobState(keyOf(spec));
  const busy = Boolean(state.busy || running);
  const off = { disabled: busy };
  const version = Boolean(want === "sheet" ? row.sheet : row.picture);
  const parts = [el("h3", { textContent: title })];
  const about = ready && oneClick ? oneClick : text;
  if (want === "face") parts.push(el("div", { className: "row nowrap from" }, image(pictureUrl(owner.url, origin(row).id), "The face to keep"), el("p", { className: "soft", textContent: text })));
  else if (!prompt.text) parts.push(el("p", { className: "soft", textContent: about }));
  const choose = (label, className = "") => button(label, () => choosePicture(owner, want), className, off);
  const original = want === "fit" ? button("Keep the original look", () => keepOriginal(owner, want), "", off)
    : want === "sheet" && row.source && making(row) === "fit" && row.picture === origin(row).id ? button("Use the one from My characters", () => keepOriginal(owner, want), "", off) : null;
  const make = () => button(makeLabel(row, want), () => enqueue([spec]), first && !version ? "go" : "", off);
  const copied = prompt.text && state.copied === prompt.text;

  if (prompt.text) {
    const box = el("textarea", { value: prompt.text, maxLength: 8000, ...off, on: { input: () => owner.change((own) => setPrompt(own, want, box.value, basis(owner.film(), own, want)), "prompt" + want) } });
    const wish = el("input", { value: state.wish, maxLength: 4000, placeholder: "What should change? Softer light", ...off, on: { input: () => { state.wish = wish.value; } } });
    const form = el("form", { className: "row nowrap" }, wish, el("button", { className: "btn", textContent: "Change", ...off }));
    wish.setAttribute("aria-label", "What should change in the prompt");
    form.addEventListener("submit", (event) => { event.preventDefault(); if (wish.value.trim()) writePrompt(owner, want, wish.value); else wish.focus(); });
    parts.push(field("Prompt", box),
      prompt.basis !== basis(owner.film(), row, want) ? el("p", { className: "note look", textContent: (want === "sheet" ? "The description, the style or the portrait" : "The description or the style") + " changed after this prompt was written." }) : null,
      form, copied ? el("p", { textContent: howToRun(state, want) }) : null);
  }

  if (running) parts.push(progressBlock(keyOf(spec), running));
  else if (ready) {
    parts.push(el("div", { className: "row" }, make(), original,
      prompt.text ? [button(copied ? "Copy again" : "Copy prompt", () => copyPrompt(owner, want), "bare", off), button("Write a new one", () => writePrompt(owner, want, ""), "bare", off)]
        : button(write, () => writePrompt(owner, want, ""), "bare", off),
      choose("Choose a picture", "bare")));
  } else {
    const go = first ? "go" : "";
    parts.push(el("div", { className: "row" }, !prompt.text
      ? [button(write, () => writePrompt(owner, want, ""), go, off), original, want === "fit" ? null : choose("I have a picture", want === "main" ? "" : "bare")]
      : [copied ? [choose("Choose the picture", go), button("Copy again", () => copyPrompt(owner, want), "", off)]
        : [button("Copy prompt", () => copyPrompt(owner, want), go, off), choose("Choose the picture")],
      button("Write a new one", () => writePrompt(owner, want, ""), "bare", off)]),
    el("div", { className: "row" }, el("span", { className: "soft small", textContent: "Choose a workflow in Setup to make it here." }), button("Open Setup", openSetup, "bare")));
  }
  if (copied && !state.file && reference(row, want)) parts.push(download(owner, reference(row, want), "Download the picture to edit"));
  if (state.busy) parts.push(el("p", { className: "busy", textContent: state.busy }));
  if (state.said) parts.push(state.said.blocked ? blockedText(state.said.blocked) : el("p", { className: state.said.bad ? "look" : "", attrs: { role: "status" }, textContent: state.said.text }));
  const failed = !running && M.failed.get(keyOf(spec));
  if (failed) parts.push(failed.blocked ? blockedText(failed.blocked) : el("p", { className: "look", attrs: { role: "alert" }, textContent: "Not made: " + failed.reason }));
  return el("div", { className: "stack job" }, parts.filter(Boolean));
}

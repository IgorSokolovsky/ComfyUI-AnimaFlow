// The video prompt of one clip: write it, change it, copy it with its pictures, and what to check.
import { api } from "./api.mjs";
import { blockedText } from "./blocked.mjs";
import { ask, button, dialog, el, field, toClipboard } from "./dom.mjs";
import { byId, hasPrompt, missing, missingPicture, references } from "./film.mjs";
import { S, draw, edit, filmUrl, onDraw, save } from "./store.mjs";
import { failure, unwritten, writePrompts } from "./writer.mjs";
import { host } from "./host.mjs";

const states = new Map(); // for one clip; it survives a redraw, not a reload
function stateOf(id) {
  if (!states.has(id)) states.set(id, { busy: "", said: null, wish: "", copied: "", files: [] });
  return states.get(id);
}

function onPrompt(id, change, options) {
  edit((film) => film.scenes.forEach((scene) => {
    const clip = byId(scene.clips, id);
    if (clip) clip.prompt = { ...clip.prompt, ...change };
  }), options);
}

const pictureOf = (row) => row.sheet || row.picture;

// Rule 1 is checked again on the exact text. Then the clip's pictures go to ComfyUI, in their order.
async function copyPrompt(entry) {
  const { scene, clip } = entry;
  const state = stateOf(clip.id);
  const { text } = clip.prompt;
  const film = S.id;
  Object.assign(state, { busy: "Checking the prompt…", said: null, copied: "", files: [] });
  draw();
  try {
    const answer = await api("POST", "api/assistant/copy", { film: S.film, id: film, text, clip: clip.id, person: null });
    if (S.id !== film) return;
    if (answer.blocked) state.said = { blocked: answer.blocked };
    else {
      let problem = "";
      state.files = await Promise.all(references(S.film, scene, clip).map(async (row) => {
        const name = row.name || "No name yet";
        if (!pictureOf(row)) return { name, file: "", note: "no picture yet" };
        try {
          return { name, file: (await api("POST", filmUrl() + "/pictures/" + pictureOf(row) + "/send", { name: row.name })).file };
        } catch (error) {
          problem = error.message;
          return { name, file: "", note: "not copied to ComfyUI" };
        }
      }));
      state.copied = answer.text;
      const done = await toClipboard(answer.text);
      if (!done || problem) state.said = { text: (done ? "" : "The browser did not allow copying. Select the prompt and copy it yourself. ") + problem, bad: true };
    }
  } catch (error) {
    state.said = failure(error);
  } finally {
    state.busy = "";
    if (S.id === film) draw();
  }
}

function notes(id) {
  const listed = (S.checks[id] || { notes: [] }).notes.filter((note) => note.about !== "dialogue"); // that one is shown at the dialogue
  const outdated = listed.some((note) => ["changed", "numbers"].includes(note.about));
  const off = { disabled: Boolean(S.work) };
  return [...listed.map((note) => el("p", { className: "note look", textContent: note.text })),
    outdated ? el("div", { className: "row" }, button("Write it again", () => writePrompts([id]), "", off),
      listed.some((note) => note.about === "changed") ? button("It still fits", async () => {
        await save();
        onPrompt(id, { basis: S.checks[id].basis });
        save();
      }, "bare", off) : null) : null].filter(Boolean);
}

// The checks arrive after a save, while someone may be typing, so only this box is drawn again.
function paintNotes() {
  for (const box of host.root.querySelectorAll("[data-notes]")) {
    const now = notes(box.dataset.notes);
    if (now.map((node) => node.textContent).join() !== Array.from(box.children, (node) => node.textContent).join()) box.replaceChildren(...now);
  }
}

function textBox(id, text, large) {
  const box = el("textarea", { value: text, maxLength: 20000, className: large ? "tall" : "", disabled: Boolean(S.work) });
  box.addEventListener("input", () => onPrompt(id, { text: box.value }, { except: ["right"], together: "video" + id }));
  return box;
}

function showLarge({ clip, number, index }) {
  const box = dialog("Video prompt, scene " + number + ", clip " + (index + 1), textBox(clip.id, clip.prompt.text, true));
  box.classList.add("large");
  box.addEventListener("close", () => draw());
}

async function writeScene(scene) {
  await save(); // the checks say which prompts no longer fit
  const list = unwritten(byId(S.film.scenes, scene.id));
  const again = list.filter(hasPrompt).length;
  if (again && !await ask("Write " + (again === 1 ? "1 prompt" : again + " prompts") + " again, because the clip changed? The old text is replaced. Undo brings it back.", "Write them")) return;
  writePrompts(list.map((clip) => clip.id));
}

export function promptPanel(entry) {
  const { scene, clip, number } = entry;
  const state = stateOf(clip.id);
  const off = { disabled: Boolean(state.busy || S.work) };
  const count = unwritten(scene).length;
  const whole = count > 1 ? button("Write " + (count === scene.clips.length ? "all" : count) + " of scene " + number, () => writeScene(scene), "bare", off) : null;
  const warnings = el("div", { className: "stack tight", attrs: { "data-notes": clip.id } }, notes(clip.id));
  const parts = [];
  if (!hasPrompt(clip)) {
    parts.push(el("p", { className: "soft", textContent: "Written from this clip, its people and places, and how the clip before it ends." }), warnings,
      el("div", { className: "row" }, button("Write the prompt", () => writePrompts([clip.id]), "", off), whole));
  } else {
    // The top bar has the filled button as long as there is a next step.
    const last = !missing(S.film) && !missingPicture(S.film) && S.film.scenes.every((other) => other.clips.every(hasPrompt));
    const copied = state.copied === clip.prompt.text;
    const wish = el("input", { value: state.wish, maxLength: 4000, placeholder: "What should change? Slower camera", attrs: { "aria-label": "What should change in the video prompt" }, ...off, on: { input: () => { state.wish = wish.value; } } });
    const form = el("form", { className: "row nowrap" }, wish, el("button", { className: "btn", textContent: "Change", ...off }));
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (!wish.value.trim()) return wish.focus();
      const request = wish.value;
      state.wish = "";
      writePrompts([clip.id], request).then(() => { // blocked or failed: give the words back
        if (S.said && (S.said.blocked || S.said.bad)) { state.wish = request; draw(); }
      });
    });
    parts.push(field("Video prompt" + (clip.prompt.format === "official" ? ", official format" : ""), textBox(clip.id, clip.prompt.text)), warnings,
      copied ? el("div", { className: "stack tight" }, el("p", { textContent: "Copied. In EasyMedia, make a segment of " + clip.seconds + " seconds set to " + (clip.continues && entry.index ? "context" : "shot") + ", and paste the prompt." + (state.files.length ? " Add these pictures in this order:" : "") }),
        el("ol", { className: "files" }, state.files.map(({ name, file, note }) => el("li", {}, el("b", { textContent: name }), el("span", { className: file ? "soft" : "look", textContent: file || note }))))) : null,
      el("div", { className: "row" }, button(copied ? "Copy again" : "Copy prompt", () => copyPrompt(entry), last && !copied ? "go" : "", off), button("Show it large", () => showLarge(entry), "bare"), whole), form);
  }
  if (state.busy) parts.push(el("p", { className: "busy", textContent: state.busy }));
  if (state.said) parts.push(state.said.blocked ? blockedText(state.said.blocked) : el("p", { className: "look", attrs: { role: "status" }, textContent: state.said.text }));
  return parts;
}

export function initPrompt() {
  onDraw("checks", paintNotes);
}

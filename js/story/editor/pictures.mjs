// The picture panel of one person, place or object: get the prompt, run it in ComfyUI, choose the result.
//
// owner: {id, kind, url, token, film(), row(), change(apply, typing), redraw(), alive()}. It is someone or
// something in the open film, or a person in My characters (film() is then null).
import { address, api } from "./api.mjs";
import { blockedText } from "./blocked.mjs";
import { button, dialog, el, field, image, toClipboard } from "./dom.mjs";
import { basis, byId, isStale, making, origin, originSheet, pictureUrl, picturesOf, usePicture } from "./film.mjs";
import { openGallery } from "./gallery.mjs";
import { chooseFace, copyIn, listCharacters, underage } from "./library.mjs";
import { failure, runStep } from "./writer.mjs";

const states = new Map(); // what is going on for one prompt; it survives a redraw, not a reload
function stateOf(owner, want) {
  const key = owner.url + owner.id + want;
  if (!states.has(key)) states.set(key, { busy: "", said: null, wish: "", copied: "", file: "", open: false });
  return states.get(key);
}

const promptOf = (row, want) => (row.prompts || {})[want] || { text: "", basis: "" };
const reference = (row, want) => want === "sheet" ? row.picture : want === "fit" || want === "face" ? origin(row).id : "";
const nameOf = (row) => row.name || "this";

function setPrompt(row, want, text, made) {
  row.prompts = { ...row.prompts, [want]: { text, basis: made } };
}

async function writePrompt(owner, want, request) {
  const state = stateOf(owner, want);
  const row = owner.row();
  const [look, before] = [row.look, promptOf(row, want).text];
  Object.assign(state, { busy: before ? "Changing the prompt…" : "Writing the prompt…", said: null });
  owner.redraw();
  try {
    const film = owner.film();
    const args = { want, request, current: request ? before : "" };
    const result = await runStep("picture", film, film ? { ...args, kind: owner.kind, id: owner.id }
      : { ...args, person: { name: row.name, age: row.age, look: row.look, voice: row.voice, minor: Boolean(row.minor) } });
    state.busy = "";
    if (!owner.alive()) return;
    if (result.blocked) state.said = { blocked: result.blocked };
    else if (owner.row().look !== look || promptOf(owner.row(), want).text !== before) state.said = { text: "The text changed while I was working, so I left it as it is. Try again.", bad: true };
    else {
      Object.assign(state, { wish: "", copied: "" });
      owner.change((own) => {
        if (result.look) own.look = result.look;
        setPrompt(own, want, result.prompt, basis(owner.film(), own, want));
      });
      return;
    }
  } catch (error) {
    state.said = failure(error);
  } finally {
    state.busy = "";
  }
  if (owner.alive()) owner.redraw();
}

// Rule 1 is checked again on the exact text, then the picture to edit goes to ComfyUI.
async function copyPrompt(owner, want) {
  const state = stateOf(owner, want);
  const row = owner.row();
  const { text } = promptOf(row, want);
  Object.assign(state, { busy: "Checking the prompt…", said: null, file: "" });
  owner.redraw();
  try {
    const { name, age, look, voice, minor } = row;
    const answer = await api("POST", "api/assistant/copy", { film: owner.film(), text, person: owner.kind === "characters" ? { name, age, look, voice, minor: Boolean(minor) } : null });
    if (!owner.alive()) return;
    if (answer.blocked) state.said = { blocked: answer.blocked };
    else {
      const from = reference(row, want);
      let problem = "";
      if (from) {
        try {
          state.file = (await api("POST", owner.url + "/pictures/" + from + "/send", { name: row.name })).file;
        } catch (error) {
          problem = " " + error.message + " Or download the picture and load it yourself.";
        }
      }
      state.copied = answer.text;
      if (!await toClipboard(answer.text)) state.said = { text: "The browser did not allow copying. Select the prompt and copy it yourself." + problem, bad: true };
      else if (problem) state.said = { text: "Prompt copied." + problem, bad: true };
    }
  } catch (error) {
    state.said = failure(error);
  } finally {
    state.busy = "";
    if (owner.alive()) owner.redraw();
  }
}

function choosePicture(owner, want) {
  const kind = want === "sheet" ? "sheet" : "main";
  openGallery(want === "sheet" ? "Choose the character sheet of " + nameOf(owner.row()) : "Choose the picture of " + nameOf(owner.row()), async (source) => {
    const { id } = source instanceof File ? await api("POST", owner.url + "/pictures/upload", source, { token: owner.token })
      : await api("POST", owner.url + "/pictures", { token: owner.token, ...source });
    if (!owner.alive()) throw new Error("This is no longer open, so the picture was not added.");
    const prompt = promptOf(owner.row(), want);
    stateOf(owner, want).copied = "";
    owner.change((row) => {
      row.pictures = [...(row.pictures || []), { id, kind, prompt: prompt.text, basis: prompt.basis || basis(owner.film(), row, want) }];
      if (want === "sheet") row.sheet = id;
      else usePicture(row, id);
    });
  });
}

// The sheet of someone from My characters. Returns the version to add, or null when there is none.
async function librarySheet(owner) {
  const person = (await listCharacters()).find((other) => other.id === owner.row().source);
  if (!person || !person.sheet) return null;
  return { id: await copyIn(owner.url, owner.token, person.id, person.sheet), kind: "sheet", prompt: "", basis: "origin" };
}

// Uses the portrait and the sheet from My characters as they are.
async function keepOriginal(owner, want) {
  const state = stateOf(owner, want);
  const sheets = stateOf(owner, "sheet");
  Object.assign(state, { busy: "Getting the pictures from My characters…", said: null });
  sheets.said = null;
  owner.redraw();
  let sheet = null;
  try {
    if (!originSheet(owner.row())) {
      sheet = await librarySheet(owner);
      if (!sheet && want === "sheet") sheets.said = { text: nameOf(owner.row()) + " has no character sheet in My characters.", bad: true };
    }
  } catch (error) {
    sheets.said = { text: "The character sheet was not copied: " + error.message, bad: true };
  }
  state.busy = "";
  if (!owner.alive()) return;
  owner.change((row) => {
    if (sheet) row.pictures = [...row.pictures, sheet];
    usePicture(row, origin(row).id);
  });
}

const isFace = (picture) => picture.kind === "origin" && picture.basis === "face";

// Only the face of someone in My characters. The film's name, age, look and voice stay.
function takeFace(owner) {
  chooseFace(owner.row(), async (person) => {
    const { age, minor } = owner.row();
    const id = await copyIn(owner.url, owner.token, person.id, person.picture, { face_for: { age, minor: Boolean(minor) } });
    if (!owner.alive()) throw new Error("This is no longer open, so the face was not added.");
    Object.assign(stateOf(owner, "face"), { copied: "", said: null, open: true });
    owner.change((row) => {
      row.pictures = [{ id, kind: "origin", prompt: "", basis: "face" }, ...(row.pictures || []).filter((picture) => !isFace(picture) || picture.id === row.picture)];
      if (underage(person)) row.minor = true;
    });
  });
}

export function faceButtons(owner) {
  if (!owner.film() || owner.kind !== "characters" || making(owner.row()) === "fit") return null;
  const used = making(owner.row()) === "face";
  return el("div", { className: "row" }, button(used ? "Choose another face" : "Use a face from My characters", () => takeFace(owner), used ? "bare" : ""),
    used ? button("Do not use this face", () => owner.change((row) => {
      row.pictures = row.pictures.filter((picture) => !isFace(picture));
      if (!byId(row.pictures, row.picture)) row.picture = "";
    }), "bare") : null);
}

const TEXTS = {
  main: ["Make a picture", "The writer writes the prompt and you run it in ComfyUI.", "Write the prompt"],
  fit: ["Fit into this film", "The face stays the same. An image edit changes only the clothes and small details, and the look is updated for this film.", "Write the edit prompt"],
  face: ["Use this face", "An image edit keeps this face. Age, hair and clothes follow the description below.", "Write the edit prompt"],
  sheet: ["Character sheet", "The same person from the front and from behind, with a large portrait, so they look the same in every clip.", "Write the sheet prompt"],
};

function howToRun(state, want) {
  if (want === "main") return "Copied. Paste it into your image workflow and press Run. Save the picture you like, then choose it here.";
  return "Copied. In your image edit workflow, load " + (state.file || "the picture") + (state.file ? " (press R in ComfyUI if it is not in the list yet)" : "") + ", paste the prompt and press Run. Save the picture you like, then choose it here.";
}

// The steps for one picture. Only the main job on screen has a filled button.
function job(owner, want, first) {
  const row = owner.row();
  const state = stateOf(owner, want);
  const prompt = promptOf(row, want);
  const [title, text, write] = TEXTS[want];
  const go = first ? "go" : "";
  const busy = Boolean(state.busy);
  const off = { disabled: busy };
  const parts = [el("h3", { textContent: title })];
  if (want === "face") parts.push(el("div", { className: "row nowrap from" }, image(pictureUrl(owner.url, origin(row).id), "The face to keep"), el("p", { className: "soft", textContent: text })));
  const choose = (label, className = "") => button(label, () => choosePicture(owner, want), className, off);
  if (!prompt.text) {
    if (want !== "face") parts.push(el("p", { className: "soft", textContent: text }));
    parts.push(el("div", { className: "row" }, button(write, () => writePrompt(owner, want, ""), go, off),
      want === "fit" ? button("Keep the original look", () => keepOriginal(owner, want), "", off) : choose("I have a picture", want === "main" ? "" : "bare"),
      want === "sheet" && row.source && making(row) === "fit" && row.picture === origin(row).id ? button("Use the one from My characters", () => keepOriginal(owner, want), "", off) : null));
  } else {
    const copied = state.copied === prompt.text;
    const box = el("textarea", { value: prompt.text, maxLength: 8000, disabled: busy, on: { input: () => owner.change((own) => setPrompt(own, want, box.value, basis(owner.film(), own, want)), "prompt" + want) } });
    const wish = el("input", { value: state.wish, maxLength: 4000, placeholder: "What should change? Older, with a scar", disabled: busy, on: { input: () => { state.wish = wish.value; } } });
    const form = el("form", { className: "row nowrap" }, wish, el("button", { className: "btn", textContent: "Change", disabled: busy }));
    wish.setAttribute("aria-label", "What should change in the prompt");
    form.addEventListener("submit", (event) => { event.preventDefault(); if (wish.value.trim()) writePrompt(owner, want, wish.value); else wish.focus(); });
    parts.push(field("Prompt", box),
      prompt.basis !== basis(owner.film(), row, want) ? el("p", { className: "note look", textContent: (want === "sheet" ? "The description, the style or the portrait" : "The description or the style") + " changed after this prompt was written." }) : null,
      copied ? el("p", { textContent: howToRun(state, want) }) : null,
      el("div", { className: "row" }, copied ? [choose("Choose the picture", go), button("Copy again", () => copyPrompt(owner, want), "", off)]
        : [button("Copy prompt", () => copyPrompt(owner, want), go, off), choose("Choose the picture")],
      button("Write a new one", () => writePrompt(owner, want, ""), "bare", off)), form);
    if (copied && !state.file && reference(row, want)) parts.push(download(owner, reference(row, want), "Download the picture to edit"));
  }
  if (state.busy) parts.push(el("p", { className: "busy", textContent: state.busy }));
  if (state.said) parts.push(state.said.blocked ? blockedText(state.said.blocked) : el("p", { className: state.said.bad ? "look" : "", attrs: { role: "status" }, textContent: state.said.text }));
  return el("div", { className: "stack" }, parts);
}

function download(owner, id, label) {
  return el("a", { className: "btn", href: address(pictureUrl(owner.url, id, false)), download: "", textContent: label });
}

function view(owner, picture, name) {
  const row = owner.row();
  const used = row[name] === picture.id;
  const box = dialog(nameOf(row), el("div", { className: "full" }, image(pictureUrl(owner.url, picture.id, false), nameOf(row))),
    picture.prompt ? el("details", {}, el("summary", { textContent: "The prompt it was made with" }), el("p", { textContent: picture.prompt })) : null,
    el("div", { className: "row" }, download(owner, picture.id, "Download"), button("Remove", () => {
      owner.change((own) => {
        own.pictures = own.pictures.filter((other) => other.id !== picture.id);
        if (own[name] === picture.id) own[name] = "";
        if (name === "picture" && own.sheet && originSheet(own) && !own.picture) usePicture(own, "");
      });
      box.close();
    }, "bare"), used ? el("span", { className: "soft small", textContent: "In use" }) : null));
  box.classList.add("large");
}

// The picture in use and the earlier ones to go back to. large is for a wide window.
function chosen(owner, name, kinds, large = false) {
  const row = owner.row();
  const all = picturesOf(row, kinds).filter((picture) => !isFace(picture) || picture.id === row[name]); // a face is only a source
  const current = all.find((picture) => picture.id === row[name]);
  const old = current && isStale(owner.film(), row, name, current);
  const small = current && pictureUrl(owner.url, current.id);
  return [current ? el("button", { type: "button", className: "shown", attrs: { "aria-label": "Show it large" }, style: large ? { "background-image": "url(\"" + address(small) + "\")" } : {}, on: { click: () => view(owner, current, name) } },
    image(large ? pictureUrl(owner.url, current.id, false) : small)) : null,
    all.length > (current ? 1 : 0) ? el("div", { className: "versions", attrs: { role: "group", "aria-label": "Versions" } }, all.map((picture, index) => el("button", { type: "button",
      attrs: { "aria-pressed": String(picture === current), "aria-label": picture.kind === "origin" || picture.basis === "origin" ? "Use the original from My characters" : "Use version " + (index + 1) },
      on: { click: () => { if (picture !== current) owner.change((own) => { if (name === "sheet") own.sheet = picture.id; else usePicture(own, picture.id); }); } } }, image(pictureUrl(owner.url, picture.id))))) : null,
    old ? el("p", { className: "note look", textContent: (name === "sheet" ? "The description, the style or the portrait" : "The description or the style") + " changed after this picture was made." }) : null];
}

// One picture at a time, for a wide window. view: {want: "main" or "sheet", making}; turn(view) changes it.
export function pictureStage(owner, now, turn) {
  const row = owner.row();
  const sheet = now.want === "sheet";
  // Someone from My characters is made by an edit of their portrait.
  const want = !sheet && owner.film() ? making(row) : now.want;
  if (sheet && !row.picture) {
    return el("div", { className: "stack alone" }, el("h3", { textContent: "The portrait comes first" }), el("p", { className: "soft", textContent: "The character sheet is made from it." }),
      button("Go to the portrait", () => turn({ want: "main" }), "go"));
  }
  const [shown, versions, old] = chosen(owner, sheet ? "sheet" : "picture", sheet ? ["sheet"] : ["main", "origin"], true);
  if (!shown) return el("div", { className: "alone stack" }, job(owner, want, true), versions);
  const next = !sheet && !row.sheet;
  return el("div", { className: "easel" }, el("div", { className: "canvas" }, versions, shown), old,
    now.making ? job(owner, want, true) : null,
    el("div", { className: "row" }, now.making ? button("Cancel", () => turn({ want: now.want }), "bare") : [
      next ? button("Make the character sheet", () => turn({ want: "sheet" }), "go") : null,
      button(sheet ? "Make a new sheet" : "Make a new portrait", () => turn({ want: now.want, making: true }))]));
}

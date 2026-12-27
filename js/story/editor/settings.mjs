// The settings: key, models, prompt format and folders.
import { api } from "./api.mjs";
import { button, dialog, el, field, select } from "./dom.mjs";
import { S, draw } from "./store.mjs";

const SHOWN = 200;
const SOURCES = { typed: "typed here", environment: "from the environment variable" };
const KEY_HELP = "Set the environment variable OPENROUTER_API_KEY before ComfyUI starts, or type the key here. A typed key is kept until ComfyUI restarts and never saved.";
const MODELS = [["story_model", "Writer", "Writes the story, the clips and your changes."],
  ["prompt_model", "Prompts", "Writes the picture and video prompts. Without one, the writer does it."],
  ["check_model", "Rule 1 check", "Use a careful general model. An \"uncensored\" one judges badly."]];

export function keyProblem(key) {
  return key.set ? "" : "No OpenRouter key is set, so the writer cannot answer. Add one in Settings.";
}

export async function loadSettings() {
  const data = await api("GET", "api/settings");
  const { values, key } = data;
  S.keyProblem = keyProblem(key) || (values.story_model ? "" : "Choose a model for the writer in Settings before you start.");
  return data;
}

function modelPicker(label, current, choose, back) {
  const search = el("input", { type: "search", placeholder: "Search by name" });
  const list = el("ul", { className: "models" });
  const state = el("p", { className: "soft small", textContent: "Loading the list…", attrs: { role: "status" } });
  let models = [];
  const filter = () => {
    const parts = search.value.toLowerCase().split(/\s+/).filter(Boolean);
    const found = models.filter((model) => parts.every((part) => (model.id + " " + model.name).toLowerCase().includes(part)));
    list.replaceChildren(...found.slice(0, SHOWN).map((model) => el("li", {}, el("button", { type: "button", className: "thing", attrs: { "aria-pressed": String(model.id === current) }, on: { click: () => choose(model.id) } },
      el("span", {}, el("b", { textContent: model.name }), el("small", { className: "soft", textContent: model.id }))))));
    state.textContent = found.length > SHOWN ? "Showing " + SHOWN + " of " + found.length + ". Type to narrow the list." : found.length + " models";
  };
  search.addEventListener("input", filter);
  api("GET", "api/models").then((answer) => { models = answer.models; filter(); }).catch((error) => { state.textContent = error.message; });
  return el("div", { className: "stack" }, field("Model for: " + label, search), state, list, button("Back", back, "bare"));
}

export async function openSettings() {
  const body = el("div", { className: "stack" }, el("p", { className: "soft", textContent: "Loading…" }));
  const box = dialog("Settings", body);
  box.addEventListener("close", () => loadSettings().then(() => {
    if (S.said && S.said.settings) S.said = null;
    draw();
  }).catch(() => {}));
  const state = el("p", { attrs: { role: "status" } });
  const attempt = async (work, message) => {
    try {
      await work();
      state.className = "fine";
      state.textContent = message;
    } catch (error) {
      state.className = "look";
      state.textContent = error.message;
    }
  };
  async function paint() {
    const { key, values, problem } = await loadSettings();
    const typed = el("input", { type: "password", autocomplete: "off", spellcheck: false });
    const keyForm = el("form", { className: "stack" }, el("p", { className: "status " + (key.set ? "good" : "act"), textContent: key.set ? "Set, " + SOURCES[key.source] : keyProblem(key) }),
      field("OpenRouter key", typed, el("p", { className: "note soft", textContent: KEY_HELP })),
      el("div", { className: "row" }, el("button", { className: "btn", textContent: "Use this key" }), key.source === "typed" ? button("Forget it", () => attempt(async () => { await api("DELETE", "api/key"); await paint(); }, "Key forgotten"), "bare") : null));
    keyForm.addEventListener("submit", (event) => {
      event.preventDefault();
      const value = typed.value;
      typed.value = "";
      attempt(async () => { await api("PUT", "api/key", { key: value }); await paint(); }, "Key set");
    });
    const put = (name, value) => attempt(async () => { await api("PUT", "api/settings", { [name]: value }); await paint(); }, "Saved");
    const folder = (name, label) => field(label, el("input", { value: values[name], spellcheck: false, autocomplete: "off", on: { change: (event) => put(name, event.target.value) } }));
    body.replaceChildren(problem ? el("p", { className: "look", textContent: problem }) : "", keyForm,
      el("div", { className: "group" }, el("h3", { textContent: "Models" }), MODELS.map(([name, label, hint]) => el("div", { className: "row apart nowrap" },
        el("div", {}, el("b", { textContent: label }), el("p", { textContent: values[name] || "Not chosen", className: values[name] ? "" : name === "story_model" ? "look" : "soft" }), el("p", { className: "note soft", textContent: hint })),
        button("Change", () => body.replaceChildren(modelPicker(label, values[name], (id) => put(name, id), paint)))))),
      el("details", {}, el("summary", { textContent: "Video prompt format and ComfyUI folders" }), el("div", { className: "stack" },
        field("Format of new video prompts", select([["six_section", "Six sections"], ["official", "Official MiniMax"]], values.prompt_format, (value) => put("prompt_format", value))),
        folder("input_dir", "ComfyUI input folder"), folder("output_dir", "ComfyUI output folder"), el("p", { className: "note soft", textContent: "New pictures are found in the output folder. Pictures to edit are put in the input folder." }))), state);
  }
  await attempt(paint, "");
  if (!body.contains(state)) body.replaceChildren(state);
}

// The three picture workflows: which are chosen, choosing one, and reading it again for a run.
import { api } from "./api.mjs";
import { convert, convertSaved } from "./runner.mjs";

export const KINDS = [
  ["picture", "New picture", "Makes a portrait, a place or an object from its description.", "It needs a positive prompt and saves an image.", "new pictures"],
  ["edit", "Edit a picture", "Fits someone from My characters into a film, or uses their face.", "It needs an active Load Image node, a prompt and saves an image.", "editing pictures"],
  ["sheet", "Character sheet", "Shows a person from the front and from behind, with a large portrait.", "It needs an active Load Image node, a prompt and saves an image.", "character sheets"],
  ["video", "Video clip", "Makes the clips, with sound.", "It needs one EasyMedia multi-track editor linked to one EasyMedia project node.", "video"],
];

export const W = { chosen: {}, state: {}, problem: "" }; // state[kind]: {busy, notes, problem, error}
const watchers = new Set();
export const watchWorkflows = (fn) => {
  watchers.add(fn);
  return () => watchers.delete(fn);
};
const changed = () => { for (const fn of watchers) fn(); };

const apply = (workflows) => { W.chosen = workflows || {}; };

export async function loadWorkflows() {
  const data = await api("GET", "api/workflows");
  apply(data.workflows);
  W.problem = data.problem || ""; // the file of chosen workflows is damaged
  changed();
}

const hint = (kind) => " You can also open the workflow on the canvas, right-click the canvas and pick \"Story Studio: use this workflow for " + KINDS.find(([id]) => id === kind)[4] + "\".";

// read() returns the workflow as it is saved; ready skips the conversion (the open canvas).
export async function chooseWorkflow(kind, { source, name, path, read, ready }) {
  const state = W.state[kind] = { busy: "Reading the workflow…" };
  changed();
  try {
    const prompt = ready || (await convert(await read())).output;
    const answer = await api("PUT", "api/workflows/" + kind, { source, name, ...(path ? { path } : {}), prompt });
    if (W.state[kind] !== state) return; // a newer choice replaced this one
    apply(answer.workflows);
    W.state[kind] = { notes: answer.notes || [], problem: answer.problem || "" };
  } catch (error) {
    if (W.state[kind] !== state) return;
    W.state[kind] = { error: error.message + (error.code === "offline" ? "" : hint(kind)) };
  }
  changed();
}

export async function clearWorkflow(kind) {
  try {
    const answer = await api("DELETE", "api/workflows/" + kind);
    apply(answer.workflows || { ...W.chosen, [kind]: null });
    W.state[kind] = {};
  } catch (error) {
    W.state[kind] = { error: error.message };
  }
  changed();
}

// What a run needs: {prompt (saved files only), workflow, key}. The same key keeps the models loaded.
export async function resolve(kind) {
  const chosen = W.chosen[kind];
  if (!chosen) throw Object.assign(new Error("No workflow is chosen for this. Choose one in Setup."), { code: "no_workflow" });
  if (chosen.source !== "saved") return { workflow: null, key: "stored:" + chosen.name + ":" + chosen.at };
  const graph = await convertSaved(chosen.path);
  return { prompt: graph.output, workflow: graph.workflow, key: "saved:" + chosen.path };
}

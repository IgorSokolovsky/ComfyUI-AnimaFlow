// The ComfyUI side of making a picture: converting, freeing memory, queueing and watching.
import { StudioError, convertUi, detectFormat, executionErrorText, freeText, historyResult, isOwnEvent, lastRun, queueErrorText, readWorkflow } from "../run.mjs";

const EVENTS = ["execution_start", "progress", "execution_success", "execution_error", "execution_interrupted"];

export const comfy = { api: null, app: null, LiteGraph: null, pollMs: 3000, wait: (ms) => new Promise((resolve) => { setTimeout(resolve, ms); }) };
export const connectComfy = (parts) => Object.assign(comfy, parts);
export const tracker = () => lastRun(comfy.api);

export async function convert(data) {
  const format = detectFormat(data);
  if (format === "api") return { output: data, workflow: null };
  if (format !== "ui") throw new StudioError("This file is not a ComfyUI workflow.");
  return convertUi(data, { app: comfy.app, LiteGraph: comfy.LiteGraph() });
}

export const convertSaved = async (path) => convert(await readWorkflow(comfy.api, path));

async function getJson(path) {
  const response = await comfy.api.fetchApi(path);
  if (!response.ok) throw new Error(path + ": " + response.status);
  return response.json();
}

const post = (path, body, headers = {}) => comfy.api.fetchApi(path, { method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body) });

// Frees ComfyUI's memory and returns the line that says what happened.
export async function release() {
  tracker().key = null;
  try {
    const response = await post("/wtn/story/free", {}, { "X-Story-Studio": "1" });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "The server answered " + response.status + ".");
    return freeText(data);
  } catch (error) {
    return "Could not free memory: " + error.message;
  }
}

// Removes or activates one take in EasyMedia's project. Only the projects Story Studio makes are touched.
export async function projectVideo(method, target) {
  const action = method === "DELETE" ? "remove an old take" : "select the take to carry on from";
  const fail = (why) => new StudioError("EasyMedia could not " + action + ": " + why + " Nothing was queued.");
  if (!String(target.project_name).startsWith("story-")) throw fail("that project was not made by Story Studio.");
  let response;
  try {
    response = await comfy.api.fetchApi("/easy-media/project/video", { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(target) });
  } catch {
    throw fail("it did not answer.");
  }
  if (response.ok) return;
  const data = await response.json().catch(() => ({}));
  throw fail(data.error || data.message || "it answered " + response.status + ". Check that ComfyUI-Easy-Media is installed and up to date.");
}

// Queues one run. Returns {id, done, cancel}; done resolves to {state: "success" | "error" | "interrupted", error}.
export async function launch(key, output, workflow, onProgress) {
  const { api } = comfy;
  const early = [];
  let id = null;
  let ran = false;
  let over = false;
  let settle;
  const done = new Promise((resolve) => { settle = resolve; });
  const finish = (result) => {
    if (over) return;
    over = true;
    for (const [name, listener] of listeners) api.removeEventListener(name, listener);
    // A run that may never have started loaded nothing, so what is loaded is unknown.
    if (!ran && result.state !== "success") tracker().key = null;
    settle(result);
  };
  const handle = (name, detail) => {
    if (!id) return early.push([name, detail]);
    if (!isOwnEvent(detail, id)) return;
    if (name === "execution_start" || name === "progress") ran = true;
    if (name === "progress") onProgress(detail.value, detail.max);
    if (name === "execution_success") finish({ state: "success" });
    if (name === "execution_error") finish({ state: "error", error: executionErrorText(detail) });
    if (name === "execution_interrupted") finish({ state: "interrupted" });
  };
  const listeners = EVENTS.map((name) => [name, (event) => handle(name, event.detail)]);
  for (const [name, listener] of listeners) api.addEventListener(name, listener);
  try {
    id = (await tracker().queue(key, () => api.queuePrompt(0, { output, workflow: workflow || { nodes: [], links: [] } }))).prompt_id;
  } catch (error) {
    finish({ state: "error" });
    throw new StudioError(queueErrorText(error));
  }
  for (const [name, detail] of early.splice(0)) handle(name, detail);

  // Catches a finished or vanished run whose events were missed.
  (async () => {
    let gone = 0;
    while (!over) {
      await comfy.wait(comfy.pollMs);
      if (over) return;
      try {
        const queue = await getJson("/queue");
        const listed = [...(queue.queue_running || []), ...(queue.queue_pending || [])].some((row) => row[1] === id);
        const result = historyResult((await getJson("/history/" + id))[id]);
        if (result) return finish(result);
        gone = listed ? 0 : gone + 1;
        if (gone >= 2) return finish({ state: "error", error: "ComfyUI no longer has this run." });
      } catch {
        // The server may be busy or restarting; try again.
      }
    }
  })();

  // Removes our waiting run; interrupts only when it is ours that is running.
  const cancel = async () => {
    try {
      await post("/queue", { delete: [id] });
      const queue = await getJson("/queue");
      if ((queue.queue_running || []).some((row) => row[1] === id)) await api.interrupt(id);
      else if (!(await getJson("/history/" + id))[id]) finish({ state: "interrupted" });
    } catch (error) {
      console.error("[AnimaFlow Story] could not stop the run:", error);
    }
  };
  return { id, done, cancel };
}

// The images of a finished run. The history can be written a moment after the success event.
export async function outputs(id, pick) {
  for (let attempt = 0; attempt < 20; attempt += 1) {
    if (attempt) await comfy.wait(500);
    const found = pick(historyResult((await getJson("/history/" + id))[id])?.images || []);
    if (found) return found;
  }
  return null;
}

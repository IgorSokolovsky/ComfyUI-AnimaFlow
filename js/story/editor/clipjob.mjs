// One clip, from its video prompt to a take. The queue in make.mjs runs it.
import { api } from "./api.mjs";
import { byId, hasPrompt, timeline } from "./film.mjs";
import { comfy, launch, projectVideo, release, tracker } from "./runner.mjs";
import { S, edit, save } from "./store.mjs";
import { keepTake, loadTakes } from "./takes.mjs";
import { applyVideoPrompt, runStep } from "./writer.mjs";
import { resolve } from "./workflows.mjs";
import { randomSeed } from "../run.mjs";

const COLLECT_TRIES = 30; // a second apart
let previous = Promise.resolve(); // ends with the last queued clip run, also a stopped one

// steps: {phase(name, text), stopped(), progress(value, max), blocked(answer)}. True when a take was made.
export async function runClip(job, { phase, stopped, progress, blocked }) {
  const removed = () => new Error(job.name + " is no longer in the film.");
  const entry = () => {
    const found = S.id === job.film && timeline(S.film).find(({ clip }) => clip.id === job.id);
    if (!found) throw removed();
    return found;
  };
  if (S.readOnly) throw new Error("This film is read only here, so nothing was made.");

  if (!hasPrompt(entry().clip)) {
    phase("Writing the prompt for", "Writing the video prompt");
    const result = await runStep("video", S.film, { id: job.id, request: "", current: "" });
    if (stopped()) return false;
    if (result.blocked) throw blocked(result.blocked);
    if (!hasPrompt(entry().clip)) {
      edit((film) => applyVideoPrompt(film, job.id, result));
      await save();
    }
  }
  if (stopped()) return false;

  phase("Preparing", "Preparing");
  const graph = await resolve("video");
  if (stopped()) return false;
  // Which old takes to remove is worked out by clips/make, so the run before has to be over.
  await previous;
  if (stopped()) return false;
  entry();
  const made = await api("POST", "api/projects/" + job.film + "/clips/make", { film: S.film, clip: job.id, seed: randomSeed(), ...(graph.prompt ? { prompt: graph.prompt } : {}) });
  if (stopped()) return false;
  if (made.blocked) throw blocked(made.blocked);

  if (tracker().key !== graph.key) {
    phase("Freeing memory before", "Freeing memory");
    await release();
    if (stopped()) return false;
  }
  entry();
  // EasyMedia is set up right before queueing, one change after another.
  phase("Preparing", "Preparing the takes in EasyMedia");
  const changes = [...(made.remove || []).map((target) => ["DELETE", target]), ...(made.activate ? [["PATCH", made.activate]] : [])];
  for (const [method, target] of changes) {
    await projectVideo(method, target);
    if (stopped()) return false;
  }
  entry();
  phase("Making", "Waiting for ComfyUI");
  const launching = launch(graph.key, made.prompt, graph.workflow, progress);
  previous = launching.then((run) => run.done, () => {});
  job.run = await launching;
  if (stopped()) {
    job.run.cancel();
    return false;
  }
  const result = await job.run.done;
  if (stopped()) return false;
  if (result.state !== "success") throw new Error(result.error || "It was stopped in ComfyUI.");

  phase("Saving", "Saving the take");
  const take = await collect(job, made.run, stopped);
  if (!take || stopped()) return false;
  keepTake(take);
  await loadTakes(job.film); // older takes may have changed
  if (stopped()) return false;
  if (!byId(S.film.scenes.flatMap((scene) => scene.clips), job.id)) throw new Error(job.name + " is no longer in the film. The take stays in ComfyUI's output folder.");
  return true;
}

async function collect(job, run, stopped) {
  for (let attempt = 1; ; attempt += 1) {
    try {
      return (await api("POST", "api/projects/" + job.film + "/takes/collect", { run })).take;
    } catch (error) {
      if (error.code !== "not_ready") throw error;
      if (attempt >= COLLECT_TRIES) throw new Error("The run finished but its take was not found. Check ComfyUI's console; a take that appears later is listed when the film is opened again.");
    }
    await comfy.wait(1000);
    if (stopped()) return null;
  }
}

// The 2x upscale of a finished film: a small graph built from what ComfyUI says its nodes take.
import { loadFiles } from "./join.mjs";
import { comfy, launch, release, tracker } from "./runner.mjs";

export const NEEDS = "Upscaling needs ComfyUI-Easy-Media and an NVIDIA GPU.";
const RTX = "easy rtxVideoSuperResolution";
const BY = "scale by multiplier";
const WIDGETS = ["COMBO", "INT", "FLOAT", "STRING", "BOOLEAN", "COMFY_DYNAMICCOMBO_V3"];

// Every widget's default, also the children of a dynamic choice as "<name>.<child>".
export function defaults(inputs, chosen = {}, prefix = "") {
  const found = {};
  for (const [name, [type, options = {}]] of Object.entries({ ...inputs?.required, ...inputs?.optional })) {
    if (!Array.isArray(type) && !WIDGETS.includes(type)) continue;
    const key = prefix + name;
    if (type === "COMFY_DYNAMICCOMBO_V3") {
      const option = options.options.find((one) => one.key === (chosen[key] ?? options.default)) || options.options[0];
      if (!option) continue;
      found[key] = option.key;
      Object.assign(found, defaults(option.inputs, chosen, key + "."));
      continue;
    }
    const choices = Array.isArray(type) ? type : options.options;
    const value = options.default ?? choices?.[0] ?? (type === "STRING" ? "" : undefined);
    if (value !== undefined) found[key] = value;
  }
  return found;
}

// info: {class: its object_info entry}. file: {name, subfolder} in the output folder.
export function upscaleGraph(info, file, filmId) {
  const node = (type, chosen) => {
    if (!info[type]?.input) throw new Error(NEEDS);
    return { class_type: type, inputs: { ...defaults(info[type].input, chosen), ...chosen } };
  };
  return {
    1: node("LoadVideo", { file: file.subfolder + "/" + file.name + " [output]" }),
    2: node(RTX, { video: ["1", 0], resize_type: BY, "resize_type.scale": 2, preserve_audio: true }),
    3: node("SaveVideo", { video: ["2", 0], filename_prefix: "story_studio/" + filmId + "/film/" + file.name.replace(/\.mp4$/i, "") + "_2x" }),
  };
}

async function objectInfo(type) {
  const response = await comfy.api.fetchApi("/object_info/" + encodeURIComponent(type));
  if (!response.ok) throw new Error(NEEDS);
  return (await response.json())[type];
}

export async function runUpscale(job, { phase, stopped, progress }) {
  phase("Preparing", "Preparing");
  const types = ["LoadVideo", RTX, "SaveVideo"];
  const info = Object.fromEntries(await Promise.all(types.map(async (type) => [type, await objectInfo(type)])));
  if (stopped()) return false;
  const graph = upscaleGraph(info, job.file, job.film);
  if (tracker().key !== "upscale") {
    phase("Freeing memory before", "Freeing memory");
    await release();
    if (stopped()) return false;
  }
  phase("Upscaling", "Waiting for ComfyUI");
  job.run = await launch("upscale", graph, null, progress);
  if (stopped()) {
    job.run.cancel();
    return false;
  }
  const result = await job.run.done;
  if (stopped()) return false;
  if (result.state !== "success") throw new Error(result.error || "It was stopped in ComfyUI.");
  await loadFiles(job.film);
  return true;
}

/** Story Studio logic: workflow conversion, queueing and events. No DOM and no /scripts imports. */

export const NODE_CLASS = "AnimaStoryTest";
export const SLOTS = ["picture", "video"];
const PROJECT_RE = /^test-[0-9a-f]{8}$/;
const VIRTUAL_MUTED = [2, 4];
const EVENTS = ["execution_start", "progress", "execution_success", "execution_error", "execution_interrupted"];

export class StudioError extends Error {}

function randomBytes(n) {
  return globalThis.crypto.getRandomValues(new Uint8Array(n));
}

const hex = (bytes) => Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");

export function randomSeed() {
  return parseInt(hex(randomBytes(6)), 16);
}

/** randomUUID is missing on plain-http pages, so build one. */
export function randomUuid() {
  const b = randomBytes(16);
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = hex(b);
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

/** Gives the node its own project id. A copy (other node id, same properties) gets a new one. */
export function ensureProjectId(node, siblings = [], makeHex = () => hex(randomBytes(4))) {
  const props = node.properties || (node.properties = {});
  const added = node.id != null && node.id !== -1;
  const valid = PROJECT_RE.test(props.story_project || "");
  const copied = added && props.story_owner != null && props.story_owner !== node.id;
  const clash = siblings.some(
    (other) => other !== node && other.properties?.story_project === props.story_project && props.story_owner !== node.id,
  );
  if (!valid || copied || clash) {
    props.story_project = `test-${makeHex()}`;
    delete props.story_owner;
  }
  if (added) props.story_owner = node.id;
  return props.story_project;
}

export function detectFormat(data) {
  if (!data || typeof data !== "object" || Array.isArray(data)) return null;
  if (Array.isArray(data.nodes)) return "ui";
  const values = Object.values(data);
  return values.length && values.every((v) => v && typeof v.class_type === "string") ? "api" : null;
}

export function missingNodeTypes(data, registered) {
  const subgraphs = data.definitions?.subgraphs || [];
  const own = new Set(subgraphs.map((s) => s.id));
  const nodes = [...(data.nodes || []), ...subgraphs.flatMap((s) => s.nodes || [])];
  const missing = nodes
    .filter((n) => !VIRTUAL_MUTED.includes(n.mode) && !own.has(n.type) && !registered[n.type])
    .map((n) => n.type);
  return [...new Set(missing)];
}

/**
 * Converts a saved UI workflow in a graph of its own. The graph gets a fresh id because
 * ComfyUI clears its widget and layout stores by graph id, which would hit the open canvas.
 */
export async function convertUi(data, { app, LiteGraph }) {
  const missing = missingNodeTypes(data, LiteGraph?.registered_node_types || {});
  if (missing.length) throw new StudioError(`These nodes are not installed: ${missing.join(", ")}`);

  let graph;
  if (typeof app.createRootGraph === "function") {
    graph = app.createRootGraph();
  } else {
    const LGraph = app.rootGraph?.constructor ?? app.graph.constructor;
    graph = new LGraph();
  }
  try {
    const copy = JSON.parse(JSON.stringify(data));
    copy.id = randomUuid();
    graph.configure(copy);
    const subgraphIds = new Set((data.definitions?.subgraphs || []).map((s) => s.id));
    if ((graph._nodes || []).some((n) => subgraphIds.has(n.type) && typeof n.getInnerNodes !== "function")) {
      throw new StudioError("This ComfyUI version cannot read the subgraphs in the background.");
    }
    const result = await app.graphToPrompt(graph);
    if (graph.id && result.workflow?.id && result.workflow.id !== graph.id) {
      throw new StudioError("An extension converted the open canvas instead of the chosen workflow.");
    }
    const output = result.output || {};
    if (!Object.keys(output).length || Object.values(output).some((n) => !n.class_type)) {
      throw new StudioError("The workflow could not be converted: some nodes did not load.");
    }
    return { output, workflow: result.workflow };
  } finally {
    graph.clear?.();
  }
}

const SMALL_BYTES = 100 * 1024 * 1024;
const gb = (bytes) => `${((bytes || 0) / 1024 ** 3).toFixed(1)} GB`;

export function freeText(result) {
  if (result?.state === "after_run") return "Memory will be freed when the current run ends.";
  if (result?.state !== "done") return "Freeing memory timed out.";
  if (result.vram_freed < SMALL_BYTES && result.ram_freed < SMALL_BYTES) return "Memory was already free.";
  return `Freed ${gb(result.vram_freed)} of GPU memory and ${gb(result.ram_freed)} of RAM.`;
}

const trackers = new WeakMap();

/**
 * What ran last in ComfyUI, shared by all Story nodes on the page. A null key means unknown.
 */
export function lastRun(api) {
  let tracker = trackers.get(api);
  if (tracker) return tracker;
  tracker = { key: null, ours: new Set(), pending: 0, early: [] };
  const judge = (id) => {
    if (!tracker.ours.has(id)) tracker.key = null;
  };
  // An event can arrive before queuePrompt has returned our id, so it is judged afterwards.
  tracker.queue = async (key, send) => {
    tracker.pending += 1;
    try {
      const queued = await send();
      tracker.ours.add(queued.prompt_id);
      tracker.key = key;
      return queued;
    } finally {
      tracker.pending -= 1;
      if (!tracker.pending) tracker.early.splice(0).forEach(judge);
    }
  };
  api.addEventListener("execution_start", (event) => {
    const id = event.detail?.prompt_id;
    if (tracker.pending) tracker.early.push(id);
    else judge(id);
  });
  trackers.set(api, tracker);
  return tracker;
}

export function buttonStates({ hasPictureWorkflow, hasVideoWorkflow, hasPicture, takes, running, freeing }) {
  const clip1 = takes.some((t) => t.clip === 1);
  const clip2 = takes.some((t) => t.clip === 2);
  const video = hasVideoWorkflow && hasPicture;
  const next = !hasPicture ? "picture" : !clip1 ? "clip" : !clip2 ? "next" : null;
  const state = (name, enabled) => ({ enabled: !running && !!enabled, primary: !running && !!enabled && next === name });
  return {
    picture: state("picture", hasPictureWorkflow),
    clip: state("clip", video && !clip1),
    again: state("again", video && clip1),
    next: state("next", video && clip1),
    stop: { enabled: !!running, primary: false },
    free: { enabled: !running && !freeing, primary: false },
  };
}

export function isOwnEvent(detail, promptId) {
  return !!promptId && !!detail && typeof detail === "object" && detail.prompt_id === promptId;
}

export function progressText(progress) {
  return progress && progress.max > 0 ? `step ${progress.value} of ${progress.max}` : "";
}

const short = (text) => String(text ?? "").trim().slice(0, 300);

export function queueErrorText(error) {
  const response = error?.response;
  const lines = [];
  if (typeof response?.error === "string") lines.push(response.error);
  else if (response?.error?.message) lines.push(response.error.message);
  for (const node of Object.values(response?.node_errors || {})) {
    for (const e of node.errors || []) {
      lines.push(`${node.class_type}: ${e.message}${e.details ? ` (${short(e.details)})` : ""}`);
    }
  }
  return lines.join("\n") || short(error?.message) || "ComfyUI refused the workflow.";
}

export function executionErrorText(detail) {
  return `${detail?.node_type || "A node"}: ${short(detail?.exception_message) || "failed"}`;
}

/** What a /history entry says about a finished run, or null when it says nothing yet. */
export function historyResult(entry) {
  if (!entry) return null;
  const images = Object.values(entry.outputs || {}).flatMap((o) => o.images || []);
  const messages = entry.status?.messages || [];
  if (messages.some(([name]) => name === "execution_interrupted")) return { state: "interrupted", images };
  if (entry.status?.status_str === "error") {
    const found = messages.find(([name]) => name === "execution_error");
    return { state: "error", images, error: executionErrorText(found?.[1]) };
  }
  return { state: "success", images };
}

export function pickPicture(images) {
  return images.find((i) => i.type === "output" && i.subfolder === "StoryStudio") || null;
}

const capture = { picture: null, edit: null, sheet: null, video: null };
const captureWatchers = new Set();
export const captured = (slot) => capture[slot];
/** Returns a function that stops watching. */
export function onCapture(fn) {
  captureWatchers.add(fn);
  return () => captureWatchers.delete(fn);
}
let lastStamp = 0;
/** Orders choices against captures, also after a node is re-created. */
const stamp = () => (lastStamp = Math.max(Date.now(), lastStamp + 1));
const studios = new Set();

/** Keeps the open canvas, converted by ComfyUI itself, for the nodes on the page. */
export async function captureCanvas(slot, app, name) {
  const result = await app.graphToPrompt();
  capture[slot] = { at: stamp(), name, output: result.output, workflow: result.workflow };
  for (const studio of studios) studio.adoptCapture();
  for (const fn of captureWatchers) fn(slot, capture[slot]);
}

export async function listWorkflows(api) {
  let items;
  if (typeof api.listUserDataFullInfo === "function") {
    items = await api.listUserDataFullInfo("workflows");
  } else {
    const response = await api.fetchApi("/userdata?dir=workflows&recurse=true");
    items = response.status === 404 ? [] : await response.json();
  }
  return items
    .map((i) => (typeof i === "string" ? i : i.path))
    .filter((p) => p && p.toLowerCase().endsWith(".json"))
    .sort();
}

export async function readWorkflow(api, path) {
  const response = await api.getUserData(`workflows/${path}`);
  if (response.status !== 200) throw new StudioError(`The saved workflow "${path}" could not be read.`);
  return response.json();
}

export class Studio {
  /**
   * deps: app, api, LiteGraph (getter), siblings(), onChange(); wait, pollMs are for tests.
   */
  constructor(node, deps) {
    this.node = node;
    this.deps = { wait: (ms) => new Promise((r) => setTimeout(r, ms)), pollMs: 3000, ...deps };
    this.run = null;
    this.status = "";
    this.error = "";
    this.takes = [];
    this.lines = [];
    this.files = {};
    this.failed = {};
    this.freeing = false;
    this.tracker = lastRun(this.deps.api);
    this.destroyed = false;
    this.listeners = EVENTS.map((name) => {
      const fn = (event) => this.handleEvent(name, event.detail);
      this.deps.api.addEventListener(name, fn);
      return [name, fn];
    });
    studios.add(this);
    this.restore();
  }

  destroy() {
    this.destroyed = true;
    for (const [name, fn] of this.listeners) this.deps.api.removeEventListener(name, fn);
    this.run = null;
    studios.delete(this);
  }

  get props() {
    return this.node.properties || (this.node.properties = {});
  }

  ref(slot) {
    return this.props[`story_${slot}_workflow`] || null;
  }

  get picture() {
    return this.props.story_picture || null;
  }

  project() {
    return ensureProjectId(this.node, this.deps.siblings());
  }

  changed() {
    if (!this.destroyed) this.deps.onChange?.();
  }

  log(text) {
    this.lines.push(`${new Date().toLocaleTimeString()}  ${text}`);
    if (this.lines.length > 200) this.lines.shift();
    this.changed();
  }

  fail(text) {
    this.error = text;
    this.status = "";
    this.log(`Error: ${text}`);
  }

  restore() {
    this.project();
    this.adoptCapture();
    this.refreshTakes();
    this.changed();
  }

  adoptCapture() {
    for (const slot of SLOTS) {
      const found = capture[slot];
      if (found && found.at > (this.ref(slot)?.at || 0)) {
        this.props[`story_${slot}_workflow`] = { source: "canvas", name: found.name, at: found.at };
        this.failed[slot] = false;
        this.error = "";
        this.log(`The ${slot} workflow is now the open canvas.`);
      }
    }
  }

  workflowLabel(slot) {
    const ref = this.ref(slot);
    if (!ref) return "Not chosen";
    if (this.failed[slot]) return `${ref.name} (cannot be used)`;
    const lost = (ref.source === "file" && !this.files[slot]) || (ref.source === "canvas" && !capture[slot]);
    return lost ? `${ref.name} (gone after reload, choose again)` : ref.name;
  }

  hasWorkflow(slot) {
    const ref = this.ref(slot);
    if (!ref || this.failed[slot]) return false;
    if (ref.source === "file") return !!this.files[slot];
    if (ref.source === "canvas") return !!capture[slot];
    return true;
  }

  listSaved() {
    return listWorkflows(this.deps.api);
  }

  loadSaved(path) {
    return readWorkflow(this.deps.api, path);
  }

  async convert(data) {
    const format = detectFormat(data);
    if (format === "api") return { output: data, workflow: null, how: "API format file" };
    if (format !== "ui") throw new StudioError("This file is not a ComfyUI workflow.");
    const { app } = this.deps;
    return { ...(await convertUi(data, { app, LiteGraph: this.deps.LiteGraph() })), how: "converted in the background" };
  }

  /** Remembers the choice and checks at once that it can be converted. */
  async choose(slot, source, name, read) {
    const at = stamp();
    this.error = "";
    this.files[slot] = null;
    this.failed[slot] = false;
    this.props[`story_${slot}_workflow`] = { source, name, at, ...(source === "saved" ? { path: name } : {}) };
    this.changed();
    try {
      const data = await read();
      if (source === "file") this.files[slot] = data;
      const { how } = await this.convert(data);
      this.log(`${slot} workflow "${name}": ${how}.`);
    } catch (error) {
      // A newer choice or capture may have replaced this one meanwhile.
      if (this.ref(slot)?.at !== at) return;
      this.failed[slot] = true;
      this.fail(this.conversionMessage(slot, error));
    }
  }

  conversionMessage(slot, error) {
    const use = slot === "picture" ? "new pictures" : "video";
    return `${short(error?.message ?? error)}\nYou can open the workflow on the canvas, right-click the canvas and pick "Story Studio: use this workflow for ${use}".`;
  }

  chooseSaved(slot, path) {
    return this.choose(slot, "saved", path, () => this.loadSaved(path));
  }

  chooseFile(slot, file) {
    return this.choose(slot, "file", file.name, async () => {
      try {
        return JSON.parse(await file.text());
      } catch {
        throw new StudioError("This file is not valid JSON.");
      }
    });
  }

  async resolve(slot) {
    const ref = this.ref(slot);
    if (!this.hasWorkflow(slot)) throw new StudioError(`Choose the ${slot} workflow first.`);
    if (ref.source === "canvas") return { ...capture[slot], how: "open canvas" };
    try {
      return await this.convert(ref.source === "file" ? this.files[slot] : await this.loadSaved(ref.path));
    } catch (error) {
      throw new StudioError(this.conversionMessage(slot, error));
    }
  }

  async post(path, body) {
    const response = await this.deps.api.fetchApi(`/wtn/story/${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Story-Studio": "1" },
      body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new StudioError(data.error || `The server answered ${response.status}.`);
    return data;
  }

  async getJson(path) {
    const response = await this.deps.api.fetchApi(path);
    if (!response.ok) throw new Error(`${path}: ${response.status}`);
    return response.json();
  }

  async refreshTakes() {
    try {
      const { takes } = await this.post("takes", { project: this.project() });
      this.takes = takes;
      this.changed();
    } catch (error) {
      this.log(`Could not list the takes: ${short(error.message)}`);
    }
  }

  buttons() {
    return buttonStates({
      hasPictureWorkflow: this.hasWorkflow("picture"),
      hasVideoWorkflow: this.hasWorkflow("video"),
      hasPicture: !!this.picture,
      takes: this.takes,
      running: !!this.run,
      freeing: this.freeing,
    });
  }

  runKey(slot) {
    const ref = this.ref(slot);
    return ref ? `${ref.source}:${ref.path || ref.name}:${ref.at}` : null;
  }

  /** Frees ComfyUI's memory and returns the line that says what happened. */
  async release() {
    this.tracker.key = null;
    try {
      const line = freeText(await this.post("free", {}));
      this.log(line);
      return line;
    } catch (error) {
      const line = `Could not free memory: ${short(error.message)}`;
      this.log(line);
      return line;
    }
  }

  async freeMemory() {
    if (this.run || this.freeing) return;
    this.freeing = true;
    this.error = "";
    this.status = "Freeing memory...";
    this.changed();
    const line = await this.release();
    this.freeing = false;
    // A run started meanwhile owns the status line.
    if (!this.run) this.status = line;
    this.changed();
  }

  makePicture() {
    return this.start("picture");
  }

  makeClip(segment) {
    return this.start("clip", segment);
  }

  alive(run) {
    return !this.destroyed && this.run === run;
  }

  async start(kind, segment) {
    if (this.run) return;
    const run = { kind, segment, promptId: null, early: [], cancel: false, progress: null, started: Date.now() };
    this.run = run;
    this.error = "";
    this.status = "Preparing...";
    this.changed();
    try {
      const project = this.project();
      const slot = kind === "picture" ? "picture" : "video";
      const key = this.runKey(slot);
      const graph = await this.resolve(slot);
      if (!this.alive(run)) return;
      const seed = randomSeed();
      const body = { kind, prompt: graph.output, seed };
      if (kind === "clip") Object.assign(body, { project, segment, image: this.picture.name });
      const filled = await this.post("fill", body);
      if (!this.alive(run)) return;
      this.log(`${kind === "clip" ? `Clip ${segment}` : "Picture"}: ${graph.how}, seed ${seed}. ${filled.notes.join(" ")}`);
      // The same workflow again keeps its models loaded.
      if (!run.cancel && this.tracker.key !== key) {
        this.status = "Freeing memory...";
        this.changed();
        await this.release();
        if (!this.alive(run)) return;
      }
      if (run.cancel) return this.finish(run, "Stopped.");
      this.status = "Sending to ComfyUI...";
      this.changed();
      let queued;
      try {
        queued = await this.tracker.queue(key, () =>
          this.deps.api.queuePrompt(0, {
            output: filled.prompt,
            workflow: graph.workflow || { nodes: [], links: [] },
          }),
        );
      } catch (error) {
        throw new StudioError(queueErrorText(error));
      }
      if (!this.alive(run)) return;
      run.promptId = queued.prompt_id;
      this.log(`Queued as ${run.promptId}.`);
      this.status = "Waiting in the queue...";
      for (const [name, detail] of run.early.splice(0)) this.handleEvent(name, detail);
      if (run.cancel) await this.cancelQueued(run);
      if (this.alive(run)) this.watch(run);
      this.changed();
    } catch (error) {
      if (this.alive(run)) this.finish(run, "", error?.message || "Failed.");
    }
  }

  handleEvent(name, detail) {
    const run = this.run;
    if (!run) return;
    if (!run.promptId) {
      run.early.push([name, detail]);
      return;
    }
    if (!isOwnEvent(detail, run.promptId) || run.settling) return;
    if (name === "execution_start") {
      run.ran = true;
      this.status = "Running...";
    } else if (name === "progress") {
      run.ran = true;
      run.progress = { value: detail.value, max: detail.max };
      this.status = "Running...";
    } else if (name === "execution_success") {
      this.succeed(run);
      return;
    } else if (name === "execution_error") {
      this.finish(run, "", executionErrorText(detail));
      return;
    } else if (name === "execution_interrupted") {
      this.finish(run, "Stopped.");
      return;
    }
    this.changed();
  }

  /** Catches a finished or vanished run when its events were missed. */
  async watch(run) {
    let gone = 0;
    while (this.alive(run) && !run.settling) {
      await this.deps.wait(this.deps.pollMs);
      if (!this.alive(run) || run.settling) return;
      try {
        const queue = await this.getJson("/queue");
        const listed = [...(queue.queue_running || []), ...(queue.queue_pending || [])].some((q) => q[1] === run.promptId);
        const history = await this.getJson(`/history/${run.promptId}`);
        const result = historyResult(history[run.promptId]);
        if (!this.alive(run) || run.settling) return;
        if (result?.state === "success") return this.succeed(run);
        if (result?.state === "error") return this.finish(run, "", result.error);
        if (result?.state === "interrupted") return this.finish(run, "Stopped.");
        gone = listed ? 0 : gone + 1;
        if (gone >= 2) return this.finish(run, "", "ComfyUI no longer has this run.");
      } catch {
        // The server may be busy or restarting; try again.
      }
    }
  }

  async succeed(run) {
    if (run.settling) return;
    run.settling = true;
    this.status = "Saving the result...";
    run.progress = null;
    this.changed();
    try {
      if (run.kind === "picture") {
        let found = null;
        // History can be written a moment after the success event.
        for (let i = 0; i < 20 && !found && this.alive(run); i += 1) {
          if (i) await this.deps.wait(500);
          const history = await this.getJson(`/history/${run.promptId}`);
          found = pickPicture(historyResult(history[run.promptId])?.images || []);
        }
        if (!this.alive(run)) return;
        if (!found) throw new StudioError("The run finished but no picture was found.");
        const { filename, subfolder } = found;
        const { name } = await this.post("picture", { filename, subfolder });
        if (!this.alive(run)) return;
        this.props.story_picture = { name, filename, subfolder };
      } else {
        const before = this.takes.filter((t) => t.clip === run.segment).length;
        const { takes } = await this.post("takes", { project: this.project() });
        if (!this.alive(run)) return;
        this.takes = takes;
        if (takes.filter((t) => t.clip === run.segment).length <= before) {
          throw new StudioError("The run finished but no new clip was found.");
        }
      }
      this.finish(run, "Done.");
    } catch (error) {
      if (this.alive(run)) this.finish(run, "", error.message);
    }
  }

  finish(run, status, error = "") {
    if (!this.alive(run)) return;
    this.run = null;
    // A run that may never have started loaded nothing, so what is loaded is unknown.
    if (run.promptId && !run.ran && status !== "Done.") this.tracker.key = null;
    const seconds = Math.round((Date.now() - run.started) / 1000);
    if (error) this.fail(error);
    else this.status = status;
    this.log(`${error ? "Failed" : status || "Ended"} after ${seconds} s.`);
  }

  /** Removes a waiting run; interrupts only when it is our run that is running. */
  async cancelQueued(run) {
    const { api } = this.deps;
    try {
      await api.fetchApi("/queue", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ delete: [run.promptId] }),
      });
      const queue = await this.getJson("/queue");
      if ((queue.queue_running || []).some((q) => q[1] === run.promptId)) {
        await api.interrupt(run.promptId);
        return;
      }
      const history = await this.getJson(`/history/${run.promptId}`);
      if (!history[run.promptId]) this.finish(run, "Stopped.");
    } catch (error) {
      this.log(`Stop failed: ${short(error.message)}`);
      this.status = "Could not stop. Try again.";
      this.changed();
    }
  }

  async stop() {
    const run = this.run;
    if (!run || run.settling) return;
    run.cancel = true;
    this.status = "Stopping...";
    this.changed();
    if (run.promptId) await this.cancelQueued(run);
  }
}

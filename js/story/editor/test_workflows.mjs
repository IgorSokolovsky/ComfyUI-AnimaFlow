/** Choosing and clearing workflows, and the canvas captures. */
import assert from "node:assert/strict";
import { connect } from "./api.mjs";
import { W, chooseWorkflow, clearWorkflow, resolve } from "./workflows.mjs";
import { captureCanvas, captured, listWorkflows, onCapture } from "../run.mjs";

const calls = [];
let refuse = "";
connect({ apiURL: (p) => p, fetchApi: async (path, init) => {
  calls.push([init.method, path, init.body && JSON.parse(init.body)]);
  if (refuse) return { ok: false, status: 400, json: async () => ({ error: refuse }) };
  const chosen = init.method === "PUT" ? { source: "stored", name: "w", at: 5 } : null;
  return { ok: true, status: 200, json: async () => ({ workflows: { edit: chosen }, notes: ["note"], problem: "" }) };
} });

const prompt = { 1: { class_type: "A", inputs: {} } };
await chooseWorkflow("edit", { source: "stored", name: "w", read: async () => prompt });
assert.deepEqual(calls[0], ["PUT", "/wtn/story/kit/workflows/edit", { source: "stored", name: "w", prompt }]);
assert.equal(W.chosen.edit.name, "w");
assert.deepEqual(W.state.edit.notes, ["note"]);
assert.deepEqual(await resolve("edit"), { workflow: null, key: "stored:w:5" });

refuse = "It has no Load Image node.";
await chooseWorkflow("edit", { source: "stored", name: "bad", ready: prompt });
assert.match(W.state.edit.error, /^It has no Load Image node\. .*use this workflow for editing pictures/);
refuse = "";
await clearWorkflow("edit");
assert.equal(W.chosen.edit, null);
assert.equal(calls.at(-1)[0], "DELETE");

const seen = [];
const stop = onCapture((slot, found) => seen.push([slot, found.name]));
await captureCanvas("sheet", { graphToPrompt: async () => ({ output: prompt }) }, "canvas one");
stop();
await captureCanvas("edit", { graphToPrompt: async () => ({ output: prompt }) }, "canvas two");
assert.deepEqual(seen, [["sheet", "canvas one"]]);
assert.equal(captured("edit").name, "canvas two");

assert.deepEqual(await listWorkflows({ listUserDataFullInfo: async () => [{ path: "b.json" }, { path: "a/c.JSON" }, { path: "x.txt" }] }), ["a/c.JSON", "b.json"]);

console.log("test_workflows: ok");

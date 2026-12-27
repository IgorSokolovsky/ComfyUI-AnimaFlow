/** Addresses, headers and the mapping of errors. */
import assert from "node:assert/strict";
import { address, api, ApiError, connect, kitPath, request } from "./api.mjs";

assert.equal(kitPath("api/projects/a/lock"), "/wtn/story/kit/projects/a/lock");
connect({ apiURL: (path) => "/comfy/api" + path, fetchApi: null });
assert.equal(address("api/gallery/x/small"), "/comfy/api/wtn/story/kit/gallery/x/small");
assert.equal(address("blob:abc"), "blob:abc");

assert.deepEqual(request("GET").headers, { "X-Story-Studio": "1" });
{
  const json = request("PUT", { a: 1 });
  assert.equal(json.body, "{\"a\":1}");
  assert.equal(json.headers["Content-Type"], "application/json");
  const upload = request("POST", new Blob(["x"]), { token: "t" });
  assert.equal(upload.headers["X-Story-Studio-Token"], "t");
  assert.equal(upload.headers["Content-Type"], "application/octet-stream");
  assert.equal(upload.token, undefined);
  assert.equal(request("POST", {}, { keepalive: true }).keepalive, true);
}

const answer = (ok, status, data) => async () => ({ ok, status, json: async () => data });
const failing = async (fetchApi) => {
  connect({ apiURL: (p) => p, fetchApi });
  try {
    await api("GET", "api/projects");
  } catch (error) {
    assert.ok(error instanceof ApiError);
    return [error.code, error.status, error.message];
  }
  assert.fail("expected an error");
};
assert.deepEqual(await failing(answer(false, 409, { error: "Taken", code: "lock_lost" })), ["lock_lost", 409, "Taken"]);
assert.equal((await failing(async () => { throw new Error("x"); }))[0], "offline");
assert.equal((await failing(async () => ({ ok: true, status: 200, json: async () => { throw new Error("html"); } })))[0], "offline");
connect({ apiURL: (p) => p, fetchApi: answer(true, 200, { projects: [] }) });
assert.deepEqual(await api("GET", "api/projects"), { projects: [] });

console.log("test_api: ok");

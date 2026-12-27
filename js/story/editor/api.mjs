// Calls to Story Studio's routes on the ComfyUI server.
export const BASE = "/wtn/story/kit/";

export class ApiError extends Error {
  constructor(message, code, status) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

let comfy = { fetchApi: null, apiURL: (path) => path };
export const connect = (client) => { comfy = client; };

export const kitPath = (path) => BASE + path.replace(/^api\//, "");
// The address of a picture, for img, CSS and download links only: they must be loaded without an Origin header.
export const address = (url) => url.startsWith("api/") ? comfy.apiURL(kitPath(url)) : url;

export function request(method, body, options = {}) {
  const { token, ...more } = options;
  const init = { method, ...more, headers: { "X-Story-Studio": "1" } };
  if (body instanceof Blob) {
    init.headers["Content-Type"] = "application/octet-stream";
    init.headers["X-Story-Studio-Token"] = token || "";
    init.body = body;
  } else if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  return init;
}

export async function api(method, path, body, options) {
  let response;
  try {
    response = await comfy.fetchApi(kitPath(path), request(method, body, options));
  } catch {
    throw new ApiError("Cannot reach ComfyUI. Check that it is still running.", "offline", 0);
  }
  let data;
  try {
    data = await response.json();
  } catch {
    throw new ApiError("ComfyUI sent an unreadable answer. Reload the page.", "offline", response.status);
  }
  if (!response.ok) throw new ApiError(data.error || "Request failed.", data.code, response.status);
  return data;
}

// The film's own music track: from ComfyUI's input folder or uploaded there, with a small player.
import { api } from "./api.mjs";
import { el } from "./dom.mjs";
import { hushers } from "./host.mjs";
import { openMenu } from "./menu.mjs";
import { comfy } from "./runner.mjs";
import { S, draw, edit } from "./store.mjs";

export const AUDIO = /\.(mp3|wav|flac|m4a|ogg|opus|aac)$/i;
export const U = { busy: false, error: "" };
let player = null;

export const setTrack = (name) => edit((film) => { film.finish = { ...film.finish, track: name }; });

export function chooseTrack(anchorEl) {
  openMenu("wtn-story-track", anchorEl, {
    items: api("GET", "api/audio").then(({ files }) => files.map((name) => ({ id: name, label: name, group: "" }))),
    currentId: S.film.finish?.track || null,
    onPick: setTrack,
  });
}

// As ComfyUI's Load Audio node uploads. Returns the file's name in the input folder.
export async function upload(file) {
  if (!AUDIO.test(file.name)) throw new Error("Choose an audio file: mp3, wav, flac, m4a, ogg, opus or aac.");
  const form = new FormData();
  form.append("image", file);
  const response = await comfy.api.fetchApi("/upload/image", { method: "POST", body: form });
  if (!response.ok) throw new Error("ComfyUI did not take the file (" + response.status + ").");
  const data = await response.json().catch(() => ({}));
  if (!data.name || data.subfolder) throw new Error("ComfyUI did not say where it put the file.");
  return data.name;
}

export function uploadTrack() {
  const input = el("input", { type: "file", accept: "audio/*" });
  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (!file) return;
    const film = S.id;
    Object.assign(U, { busy: true, error: "" });
    draw();
    try {
      const name = await upload(file);
      if (S.id === film) setTrack(name);
    } catch (error) {
      U.error = error.message;
    }
    U.busy = false;
    draw();
  });
  input.click();
}

// One element, kept over redraws so that listening does not start again.
export function trackPlayer(name) {
  if (!player) {
    player = el("audio", { controls: true, preload: "none", attrs: { "aria-label": "Listen to the track" } });
    hushers.add(() => player.pause());
  }
  if (player.dataset.track !== name) {
    player.dataset.track = name;
    player.src = comfy.api.apiURL("/view?" + new URLSearchParams({ filename: name, type: "input" }));
  }
  return player;
}

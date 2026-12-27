// Choosing a picture: from ComfyUI's output folder, or a file from this computer.
import { api } from "./api.mjs";
import { button, dialog, el, image } from "./dom.mjs";

const LOOK_AGAIN_MS = 8000;
const KINDS = "image/png,image/jpeg,image/webp";

function ago(seconds) {
  if (seconds < 90) return "just now";
  if (seconds < 5400) return Math.round(seconds / 60) + " minutes ago";
  if (seconds < 129600) return Math.round(seconds / 3600) + " hours ago";
  return Math.round(seconds / 86400) + " days ago";
}

// use(source) adds the picture; source is {gallery: id} or a File. The window closes when it is in.
export function openGallery(title, use) {
  let shown = [];
  let chosen = null;
  let pages = 1;
  let timer = null;
  const state = el("p", { className: "soft", attrs: { role: "status" }, textContent: "Looking for pictures…" });
  const grid = el("div", { className: "picks" });
  const more = button("Show older pictures", () => { pages += 1; look(); }, "bare", { hidden: true });
  const take = button("Use this picture", () => finish({ gallery: chosen }), "go", { disabled: true });
  const file = el("input", { type: "file", accept: KINDS, hidden: true, on: { change: () => { if (file.files[0]) finish(file.files[0]); } } });
  const box = dialog(title, el("div", { className: "stack" }, state, grid, more),
    el("div", { className: "row foot" }, take, button("Use a file from this computer", () => file.click()), file, el("span", { className: "soft small", textContent: "Or drop a picture here." })));
  box.classList.add("large");

  async function finish(source) {
    for (const control of box.querySelectorAll(".foot button")) control.disabled = true;
    say("Adding the picture…");
    try {
      await use(source);
      box.close();
    } catch (error) {
      say(error.message, true);
      file.value = "";
      for (const control of box.querySelectorAll(".foot button")) control.disabled = control === take && !chosen;
    }
  }

  function say(text, bad = false) {
    state.className = bad ? "look" : "soft";
    state.textContent = text;
  }

  function tile(picture, now) {
    return el("button", { type: "button", attrs: { "aria-pressed": String(picture.id === chosen), "aria-label": picture.name + ", " + ago(now - picture.time) },
      on: { click: () => choose(picture.id), dblclick: () => finish({ gallery: picture.id }) } },
    Object.assign(image("api/gallery/" + picture.id + "/small"), { loading: "lazy" }), el("small", { className: "soft", textContent: ago(now - picture.time) }));
  }

  function choose(id) {
    chosen = id;
    take.disabled = false;
    grid.querySelectorAll("button").forEach((node, index) => node.setAttribute("aria-pressed", String(shown[index].id === id)));
  }

  async function look() {
    clearTimeout(timer);
    try {
      const answers = await Promise.all(Array.from({ length: pages }, (_, page) => api("GET", "api/gallery/page/" + page)));
      const found = answers.flatMap((answer) => answer.pictures);
      const signature = (list) => list.map((picture) => picture.id + picture.time).join();
      if (signature(found) !== signature(shown) || !found.length) {
        shown = found;
        const focused = Array.from(grid.children).indexOf(document.activeElement) >= 0 ? document.activeElement.getAttribute("aria-label") : null;
        grid.replaceChildren(...found.map((picture) => tile(picture, answers[0].now)));
        if (focused) grid.querySelector("[aria-pressed=true]")?.focus();
        say(found.length ? "Newest first. Pictures appear here a moment after you save them in ComfyUI." : "No pictures yet. Run your workflow in ComfyUI and save the one you like. It appears here by itself.");
      }
      more.hidden = !answers.at(-1).more;
    } catch (error) {
      say(error.message, true);
      if (error.code === "no_folder") return;
    }
    if (box.isConnected) timer = setTimeout(look, LOOK_AGAIN_MS);
  }

  box.addEventListener("dragover", (event) => event.preventDefault());
  box.addEventListener("drop", (event) => {
    event.preventDefault();
    const dropped = event.dataTransfer.files[0];
    if (dropped) finish(dropped);
  });
  box.addEventListener("close", () => clearTimeout(timer));
  look();
}

// Small DOM helpers. Data only ever goes in as text, never as markup.
import { address } from "./api.mjs";
import { dialogHome, dialogs, focusInside, host } from "./host.mjs";
import { isolate } from "./events.mjs";
import { menuShown } from "./menu.mjs";
export const $ = (id) => host.root.querySelector("[data-id=\"" + id + "\"]");
let fields = 0;

// el("p", {className, style: {"--x": 1}, attrs: {"aria-label": ".."}, on: {click}}, ...children)
export function el(tag, properties = {}, ...children) {
  const node = document.createElement(tag);
  const { style = {}, attrs = {}, on = {}, id, ...rest } = properties;
  Object.assign(node, rest);
  if (id) node.dataset.id = id;
  for (const [name, value] of Object.entries(style)) node.style.setProperty(name, value);
  for (const [name, value] of Object.entries(attrs)) if (value !== null) node.setAttribute(name, value);
  for (const [name, handler] of Object.entries(on)) node.addEventListener(name, handler);
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}

export function button(label, action, className = "", properties = {}) {
  return el("button", { type: "button", className: "btn " + className, textContent: label, on: { click: action }, ...properties });
}

const ICONS = {
  trash: "M5 7H19M10 7V4H14V7M7 7L8 20H16L17 7M10.5 11V16M13.5 11V16",
  undo: "M9 14L4 9L9 4M4 9H14A6 6 0 0 1 14 21H11", close: "M6 6L18 18M18 6L6 18", send: "M12 19V5M6 11L12 5L18 11",
  guide: "M12 21A9 9 0 1 0 12 3A9 9 0 0 0 12 21ZM9.5 9.5A2.5 2.5 0 1 1 12 12.5V14M12 17V17.01",
  settings: "M4 7H13M19 7H20M4 17H5M11 17H20M16 4.5V9.5M8 14.5V19.5", minus: "M6 12H18", full: "M4 9V4H9M15 4H20V9M20 15V20H15M9 20H4V15", plus: "M6 12H18M12 6V18",
  previous: "M18 6L9 12L18 18ZM6 6V18", next: "M6 6L15 12L6 18ZM18 6V18", play: "M8 5L19 12L8 19Z", pause: "M7 5H10V19H7ZM14 5H17V19H14Z",
};

export function icon(name) {
  const space = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(space, "svg");
  const path = document.createElementNS(space, "path");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  path.setAttribute("d", ICONS[name]);
  svg.append(path);
  return svg;
}

export function iconButton(name, label, action, properties = {}) {
  return el("button", { type: action ? "button" : "submit", className: "icon", title: label, attrs: { "aria-label": label },
    on: action ? { click: action } : {}, ...properties }, icon(name));
}

export function field(label, control, ...after) {
  control.id = control.id || "wtn-story-f" + (fields += 1);
  return el("div", {}, el("label", { htmlFor: control.id, textContent: label }), control, ...after);
}

export function select(options, value, change) {
  const node = el("select", {}, options.map(([id, name]) => el("option", { value: id, textContent: name })));
  node.value = String(value);
  if (change) node.addEventListener("change", () => change(node.value));
  return node;
}

export function show(node, visible = true) {
  node.hidden = !visible;
}

export function dialog(title, ...content) {
  const box = el("dialog", { className: "wtn wtn-studio dlg", attrs: { "aria-label": title, tabindex: "-1" } },
    el("div", { className: "row apart" }, el("h2", { textContent: title }), iconButton("close", "Close", () => box.close())), ...content);
  box.addEventListener("close", () => {
    dialogs.delete(box);
    box.remove();
    // Keys must not fall through to ComfyUI once the window is gone.
    if (!focusInside() && document.activeElement === document.body) ([...dialogs].at(-1) || host.root).focus({ preventScroll: true });
  });
  isolate(box, (event) => host.keys?.(event));
  // A click on the backdrop closes it, but not a drag that started inside a text box.
  let outside = false;
  const beyond = (event) => {
    const area = box.getBoundingClientRect();
    return event.target === box && (event.clientX < area.left || event.clientX > area.right || event.clientY < area.top || event.clientY > area.bottom);
  };
  // With a menu open, the click outside closes only the menu.
  box.addEventListener("pointerdown", (event) => { outside = beyond(event) && !menuShown(); });
  box.addEventListener("click", (event) => { if (outside && beyond(event)) box.close(); });
  dialogs.add(box);
  dialogHome().append(box);
  box.showModal();
  return box;
}

// A picture that is missing or damaged leaves its place empty instead of a broken-image sign.
export function image(url, label = "", className = "") {
  return el("img", { src: address(url), alt: label, className, decoding: "async", on: { error: (event) => { event.target.style.visibility = "hidden"; } } });
}

export async function toClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch { /* blocked, for example on a plain http page */ }
  const box = el("textarea", { value: text, className: "offscreen" });
  ([...dialogs].at(-1) || host.root).append(box);
  box.select();
  let done = false;
  try { done = document.execCommand("copy"); } catch { /* not allowed either */ }
  box.remove();
  return done;
}

// An in-page question, so that it looks and behaves like the rest of the editor.
export function ask(question, yesLabel) {
  return new Promise((resolve) => {
    let answer = false;
    const box = dialog("Please confirm", el("p", { textContent: question }), el("div", { className: "row" },
      button(yesLabel, () => { answer = true; box.close(); }, "go"), button("Cancel", () => box.close())));
    box.addEventListener("close", () => resolve(answer));
  });
}

export function notice(message) {
  const box = $("notice");
  box.replaceChildren(...(message ? [el("span", { textContent: message }), iconButton("close", "Close this message", () => notice(""))] : []));
  show(box, Boolean(message));
}

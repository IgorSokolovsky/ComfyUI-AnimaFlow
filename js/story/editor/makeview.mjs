// The progress line and bar of a job, and keeping them up to date without redrawing the page.
import { button, el } from "./dom.mjs";
import { dialogs, host } from "./host.mjs";
import { J } from "./join.mjs";
import { M, stateOf, statusLine, stopAll } from "./make.mjs";

const share = ({ value, max }) => max > 0 ? Math.min(100, 100 * value / max) + "%" : "0%";

export function bar(key, state) {
  return el("span", { className: "bar-track", attrs: { "data-job": key } }, el("i", { style: { width: share(state) } }));
}

export function progressBlock(key, state) {
  return el("div", { className: "making", attrs: { role: "status" } }, el("span", { attrs: { "data-job-text": key }, textContent: state.text }), bar(key, state),
    el("div", { className: "row" }, button("Stop", () => stopAll())));
}

function update() {
  for (const scope of [host.root, ...dialogs]) {
    if (!scope) continue;
    for (const node of scope.querySelectorAll("[data-job-text]")) {
      const state = stateOf(node.dataset.jobText);
      if (state) node.textContent = state.text;
    }
    for (const node of scope.querySelectorAll("[data-job]")) {
      const state = stateOf(node.dataset.job);
      if (state) node.firstChild.style.width = share(state);
    }
  }
  const line = host.root?.querySelector("[data-id=\"making-line\"]");
  if (line) line.textContent = statusLine();
}

M.tick = update;

J.tick = () => {
  const text = host.root?.querySelector("[data-join-text]");
  const fill = host.root?.querySelector("[data-join-bar]");
  if (text) text.textContent = J.text;
  if (fill) fill.firstChild.style.width = Math.round(100 * (J.done || 0)) + "%";
};

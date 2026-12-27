/** Entry point for the Story nodes. Everything else is loaded when it is first needed. */
import { app } from "/scripts/app.js";

const NODES = {
  AnimaStoryStudio: () => import("./editor/mount.mjs"),
  AnimaStoryTest: () => import("./studio.mjs"),
};
const loaded = {};
const load = (name) =>
  (loaded[name] ||= NODES[name]().catch((error) => {
    delete loaded[name];
    throw error;
  }));

const run = (name, fn) => load(name).then(fn).catch((error) => console.error("[AnimaFlow Story]", error));

app.registerExtension({
  name: "webtoon.story",

  beforeRegisterNodeDef(nodeType, nodeData) {
    const name = nodeData.name;
    if (!Object.hasOwn(NODES, name) || nodeType.prototype._wtnStoryPatched) return;
    nodeType.prototype._wtnStoryPatched = true;
    const { onNodeCreated, onConfigure, onRemoved } = nodeType.prototype;

    nodeType.prototype.onNodeCreated = function (...args) {
      const result = onNodeCreated?.apply(this, args);
      run(name, (m) => m.mount(this));
      return result;
    };
    nodeType.prototype.onConfigure = function (...args) {
      this._storyConfigured = true;
      const result = onConfigure?.apply(this, args);
      run(name, (m) => m.restore(this));
      return result;
    };
    nodeType.prototype.onRemoved = function (...args) {
      this._storyRemoved = true;
      if (loaded[name]) run(name, (m) => m.destroy(this));
      return onRemoved?.apply(this, args);
    };
  },

  getCanvasMenuItems() {
    const use = (slot) => () => run("AnimaStoryTest", (m) => m.useCanvas(slot));
    return [
      null,
      { content: "Story Studio: use this workflow for new pictures", callback: use("picture") },
      { content: "Story Studio: use this workflow for editing pictures", callback: use("edit") },
      { content: "Story Studio: use this workflow for character sheets", callback: use("sheet") },
      { content: "Story Studio: use this workflow for video", callback: use("video") },
    ];
  },
});

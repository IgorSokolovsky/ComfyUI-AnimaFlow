/** Entry point for Story Studio. Everything else is loaded when it is first needed. */
import { app } from "/scripts/app.js";

let modules = null;
const load = () =>
  (modules ||= import("./studio.mjs").catch((error) => {
    modules = null;
    throw error;
  }));

const run = (fn) => load().then(fn).catch((error) => console.error("[AnimaFlow Story]", error));

app.registerExtension({
  name: "webtoon.story",

  beforeRegisterNodeDef(nodeType, nodeData) {
    if (nodeData.name !== "AnimaStoryStudio" || nodeType.prototype._wtnStoryPatched) return;
    nodeType.prototype._wtnStoryPatched = true;
    const { onNodeCreated, onConfigure, onRemoved } = nodeType.prototype;

    nodeType.prototype.onNodeCreated = function (...args) {
      const result = onNodeCreated?.apply(this, args);
      run((m) => m.mount(this));
      return result;
    };
    nodeType.prototype.onConfigure = function (...args) {
      this._storyConfigured = true;
      const result = onConfigure?.apply(this, args);
      run((m) => m.restore(this));
      return result;
    };
    nodeType.prototype.onRemoved = function (...args) {
      this._storyRemoved = true;
      if (modules) run((m) => m.destroy(this));
      return onRemoved?.apply(this, args);
    };
  },

  getCanvasMenuItems() {
    return [
      null,
      { content: "Story Studio: use this workflow for pictures", callback: () => run((m) => m.useCanvas("picture")) },
      { content: "Story Studio: use this workflow for video", callback: () => run((m) => m.useCanvas("video")) },
    ];
  },
});

// Keeps the editor's mouse, keyboard and clipboard events away from the canvas and ComfyUI's shortcuts.

// state: {typing, onControl, dialogOpen, guideOpen, full}
export function keyAction(event, state) {
  const { key, ctrlKey, metaKey, altKey, shiftKey } = event;
  if (key === "Escape") return state.guideOpen ? "close-guide" : !state.dialogOpen && state.full ? "leave-full" : null;
  if (ctrlKey || metaKey) {
    const letter = key.toLowerCase();
    if (letter === "s") return "save";
    return letter === "z" && !shiftKey && !state.typing ? "undo" : null;
  }
  if (altKey || state.typing || state.onControl || state.dialogOpen || state.guideOpen) return null;
  return { " ": "play", ArrowRight: "next", ArrowLeft: "previous" }[key] || null;
}

export const targetState = (target) => ({
  typing: Boolean(target.closest?.("input:not([type=range]), textarea, [contenteditable=true]")),
  onControl: Boolean(target.closest?.("input, textarea, select, button, summary, a, audio, video")),
});

const PRESSES = ["pointerdown", "mousedown", "click", "dblclick", "auxclick", "contextmenu"];
// Stopped only when the press began here, so a drag that started on the canvas can still end.
const FOLLOWS = ["pointermove", "pointerup", "mousemove", "mouseup"];
const ALWAYS = ["keyup", "keypress", "copy", "cut", "paste"];
const DRAGS = ["dragenter", "dragover", "drop"];

export function isolate(element, keys) {
  let pressed = false;
  const stop = (event) => event.stopPropagation();
  for (const name of PRESSES) element.addEventListener(name, stop);
  element.addEventListener("pointerdown", () => { pressed = true; });
  for (const name of FOLLOWS) {
    element.addEventListener(name, (event) => {
      if (!pressed) return;
      event.stopPropagation();
      if (name === "pointerup") setTimeout(() => { pressed = false; });
    });
  }
  for (const name of ALWAYS) element.addEventListener(name, stop);
  for (const name of DRAGS) {
    element.addEventListener(name, (event) => {
      event.stopPropagation();
      // Without this the browser would open a dropped file in place of ComfyUI.
      if (Array.from(event.dataTransfer?.types || []).includes("Files")) event.preventDefault();
    });
  }
  element.addEventListener("keydown", (event) => {
    event.stopPropagation();
    keys?.(event);
  });
}

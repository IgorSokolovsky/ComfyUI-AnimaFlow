// Full screen: the editor moves to the page body, out of the scaled node, and back.
import { dialogs, host } from "./host.mjs";

let holder = null;

export function enterFull() {
  if (host.full) return;
  holder = host.root.parentNode;
  host.full = true;
  // Moved first: ComfyUI may hide the node's widget, and that would hide a full screen element inside it.
  document.body.append(host.root);
  host.root.classList.add("full");
  host.root.requestFullscreen?.()?.catch?.(() => {}); // refused: the fixed overlay fills the window
  host.root.focus({ preventScroll: true });
}

export function leaveFull() {
  if (!host.full) return;
  host.full = false;
  if (document.fullscreenElement === host.root) document.exitFullscreen?.()?.catch?.(() => {});
  host.root.classList.remove("full");
  holder?.append(host.root);
  holder = null;
  // A dialog left inside the node would vanish when the node is hidden.
  for (const box of dialogs) {
    if (!host.root.contains(box)) continue;
    box.removeAttribute("open");
    document.body.append(box);
    box.showModal();
  }
}

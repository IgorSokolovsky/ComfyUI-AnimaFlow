// What the editor's modules share about their place in ComfyUI's page.
export const host = { root: null, full: false, epoch: 0 };
export const dialogs = new Set();
export const hushers = new Set(); // each one stops a player
export const hush = () => { for (const stop of hushers) stop(); };

const installed = [];

// A listener outside the editor's own elements, removed again when the editor stops.
export function listen(target, name, handler, options) {
  target.addEventListener(name, handler, options);
  installed.push([target, name, handler, options]);
}

export function unlisten() {
  for (const [target, name, handler, options] of installed.splice(0)) target.removeEventListener(name, handler, options);
}

export const dialogHome = () => host.full && host.root ? host.root : document.body;

export function focusInside() {
  const active = document.activeElement;
  return Boolean(active && (host.root?.contains(active) || [...dialogs].some((box) => box.contains(active))));
}

export function closeDialogs() {
  for (const box of [...dialogs]) box.close();
}

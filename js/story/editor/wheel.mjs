// A vertical wheel moves the timeline sideways while it has room.
import { listen } from "./host.mjs";

export function sidewaysStep({ scrollLeft, scrollWidth, clientWidth }, deltaX, deltaY) {
  if (Math.abs(deltaX) > Math.abs(deltaY) || scrollWidth <= clientWidth + 1) return 0;
  if ((deltaY < 0 && scrollLeft <= 0) || (deltaY > 0 && scrollLeft >= scrollWidth - clientWidth - 1)) return 0;
  return deltaY;
}

export function watchTimelineWheel(root) {
  // On the window and in the capture phase, so it runs before ComfyUI forwards the wheel to the canvas.
  listen(window, "wheel", (event) => {
    if (event.ctrlKey || event.metaKey) return;
    const reel = event.target.closest?.(".reel");
    if (!reel || !root.contains(reel)) return;
    const by = sidewaysStep(reel, event.deltaX, event.deltaY);
    if (!by) return;
    reel.scrollLeft += by;
    event.preventDefault();
    event.stopPropagation();
  }, { capture: true, passive: false });
}

// The player's takes. Two <video> elements, so the next clip can be ready before this one ends.
import { el } from "./dom.mjs";

// Out of the tab order and deaf to the mouse, so a video never takes the keys from the editor.
const silentVideo = () => el("video", { preload: "auto", playsInline: true, tabIndex: -1, attrs: { "aria-hidden": "true" } });

export function createVideos(make = silentVideo) {
  let front = make();
  let back = make();
  const both = [front, back];
  const load = (video, url) => { video.dataset.url = url; video.src = url; };
  const hush = () => { for (const video of both) video.pause(); };
  return {
    elements: both,
    hush,
    // at is the time inside the clip; the timeline leads and the video follows.
    show(url, at, playing) {
      if (front.dataset.url !== url) {
        front.pause();
        if (back.dataset.url === url) [front, back] = [back, front];
        else load(front, url);
      }
      front.classList.add("front");
      back.classList.remove("front");
      back.pause();
      if (!playing) {
        front.pause();
        if (Math.abs(front.currentTime - at) > 0.05) front.currentTime = at;
        return;
      }
      if (at >= front.duration) return; // a take a few frames short holds its last picture
      if (Math.abs(front.currentTime - at) > 0.3) front.currentTime = at;
      if (front.paused) front.play()?.catch(() => {});
    },
    preload(url) {
      if (url && front.dataset.url !== url && back.dataset.url !== url) load(back, url);
    },
    front: () => front,
  };
}

// The node's sizes. Freely resizable above the minimum.
import { isSizeLike } from "../../shared/size.mjs";

export const MIN_W = 1180;
export const MIN_H = 760;
export const DEFAULT_W = 1680;
export const DEFAULT_H = 1080;

// Raised in place: node.size is a view that must not be replaced.
export function clampSize(size) {
  if (!isSizeLike(size)) return;
  if (size[0] < MIN_W) size[0] = MIN_W;
  if (size[1] < MIN_H) size[1] = MIN_H;
}

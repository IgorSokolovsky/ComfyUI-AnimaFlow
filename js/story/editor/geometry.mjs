// The canvas draws the node scaled, so screen pixels and the editor's pixels differ.
export const scaleFrom = (rectWidth, offsetWidth) => rectWidth > 0 && offsetWidth > 0 ? rectWidth / offsetWidth : 1;
export const scaleOf = (node) => scaleFrom(node.getBoundingClientRect().width, node.offsetWidth);
export const localX = (clientX, rectLeft, scale) => (clientX - rectLeft) / scale;

export function localRect(node, within) {
  const [rect, outer, scale] = [node.getBoundingClientRect(), within.getBoundingClientRect(), scaleOf(within)];
  const [left, top] = [(rect.left - outer.left) / scale, (rect.top - outer.top) / scale];
  const [width, height] = [rect.width / scale, rect.height / scale];
  return { left, top, width, height, right: left + width, bottom: top + height };
}

// Where the guide's ring and card go, in the editor's own pixels.
export function guideBox(target, card, area, gap = 16) {
  const [left, top] = [Math.max(2, target.left - 3), Math.max(2, target.top - 3)];
  const ring = { left, top, width: Math.min(area.width - 4 - left, target.right + 3 - left), height: Math.min(area.height - 4 - top, target.bottom + 3 - top) };
  const tall = target.height > area.height * 0.4;
  let [x, y] = [target.right - card.width, target.bottom + gap];
  if (tall && target.right + gap + card.width < area.width) [x, y] = [target.right + gap, target.top + 60];
  else if (tall && target.left - gap - card.width > 0) [x, y] = [target.left - gap - card.width, target.top + 60];
  else if (y + card.height > area.height - gap) [x, y] = [target.left + 24, target.top - gap - card.height];
  const within = (value, size, room) => Math.max(gap, Math.min(room - size - gap, value));
  return { ring, card: { left: within(x, card.width, area.width), top: within(y, card.height, area.height) } };
}

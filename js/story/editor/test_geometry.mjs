/** Scale maths, the guide's placing, the timeline's wheel and the node's size floor. */
import assert from "node:assert/strict";
import { guideBox, localRect, localX, scaleFrom, scaleOf } from "./geometry.mjs";
import { sidewaysStep } from "./wheel.mjs";
import { clampSize, MIN_H, MIN_W } from "./sizing.mjs";

assert.equal(scaleFrom(840, 1680), 0.5);
assert.equal(scaleFrom(0, 1680), 1);
assert.equal(scaleFrom(100, 0), 1);
assert.equal(localX(150, 100, 0.5), 100);

const element = (left, top, width, height, offsetWidth = width) => ({ offsetWidth, getBoundingClientRect: () => ({ left, top, width, height }) });
assert.equal(scaleOf(element(0, 0, 500, 300, 1000)), 0.5);
assert.deepEqual(localRect(element(60, 40, 50, 20), element(10, 20, 500, 300, 1000)), { left: 100, top: 40, width: 100, height: 40, right: 200, bottom: 80 });

{
  const area = { width: 1000, height: 800 };
  const card = { width: 300, height: 200 };
  const below = guideBox({ left: 600, top: 0, width: 400, height: 56, right: 1000, bottom: 56 }, card, area);
  assert.deepEqual(below.card, { left: 684, top: 72 });
  assert.equal(below.ring.width, 399);
  const beside = guideBox({ left: 0, top: 56, width: 300, height: 500, right: 300, bottom: 556 }, card, area);
  assert.deepEqual(beside.card, { left: 316, top: 116 });
}

{
  const reel = { scrollLeft: 0, scrollWidth: 2000, clientWidth: 800 };
  assert.equal(sidewaysStep(reel, 0, 40), 40);
  assert.equal(sidewaysStep(reel, 0, -40), 0, "no room to the left");
  assert.equal(sidewaysStep({ ...reel, scrollLeft: 1200 }, 0, 40), 0, "no room to the right");
  assert.equal(sidewaysStep(reel, 40, 5), 0, "a sideways gesture is left alone");
  assert.equal(sidewaysStep({ ...reel, scrollWidth: 800 }, 0, 40), 0);
}

{
  const size = new Float64Array([400, 300]); // node.size is not an Array
  clampSize(size);
  assert.deepEqual([...size], [MIN_W, MIN_H]);
  const big = new Float64Array([2000, 1200]);
  clampSize(big);
  assert.deepEqual([...big], [2000, 1200]);
}

console.log("test_geometry: ok");

/** One editor per page. */
import assert from "node:assert/strict";
import { createOwnership } from "./ownership.mjs";

const [a, b, c] = [{ id: "a" }, { id: "b" }, { id: "c" }];
const owned = createOwnership();
assert.equal(owned.add(a), true);
assert.equal(owned.add(b), false);
assert.equal(owned.add(a), true);
assert.equal(owned.take(b), a);
assert.equal(owned.owner, b);
assert.deepEqual(owned.others(), [a]);
assert.equal(owned.remove(a), false, "a waiting node leaving changes nothing");
owned.add(c);
assert.equal(owned.remove(b), true);
assert.equal(owned.owner, null);
assert.equal(owned.promote(), c);
assert.equal(owned.promote(), null, "there is an editor node already");
assert.equal(owned.remove(c), true);
assert.equal(owned.promote(), null);

console.log("test_ownership: ok");

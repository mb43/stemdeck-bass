// The neck's close-up (static/js/neckWindow.js). Run: node tests/js/neck-window.test.mjs
import assert from "node:assert/strict";
import { CLOSE_FRETS, planWindows, windowAt } from "../../static/js/neckWindow.js";

const line = (frets) => frets.map((fret, i) => ({ t: i, fret }));

// A phrase that fits does not move the neck, and open strings never do.
assert.deepEqual(planWindows(line([1, 3, 0, 5, 2])).map((s) => s.from), [0]);
assert.deepEqual(planWindows([]), []);
assert.equal(windowAt([], 3), 0);

// Every fretted note is in view when it is struck, whatever the line.
let seed = 5;
const rnd = (n) => (seed = (seed * 48271) % 2147483647) % n;
for (let r = 0; r < 200; r++) {
  const notes = line(Array.from({ length: 60 }, () => rnd(23)));
  const stops = planWindows(notes);
  for (const n of notes) {
    if (!n.fret) continue;
    const from = windowAt(stops, n.t);
    assert.ok(n.fret > from && n.fret <= from + CLOSE_FRETS, `fret ${n.fret} at ${from}`);
  }
}
// It moves just before the note that needs it, and not earlier.
{
  const stops = planWindows(line([2, 3, 12]));
  assert.equal(windowAt(stops, 1.5), 0);
  const mid = windowAt(stops, 1.85);
  assert.ok(mid > 0 && mid < windowAt(stops, 2));
}
console.log("neck-window: ok");

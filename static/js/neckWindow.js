/* Which frets the neck shows in its close-up, and when it moves.
 *
 * The whole neck at once makes every dot tiny as soon as one phrase goes high.
 * The close-up shows a few frets and follows the hand. It stays still for as
 * long as the notes fit, because a neck that shifts under a phrase makes the
 * same note look like a different one, and it moves just before the first note
 * that does not. The position is worked out from the time alone, so a seek
 * lands where playing there would have.
 *
 * No DOM: tests/js/neck-window.test.mjs runs it in node.
 */

export const CLOSE_FRETS = 6;
/** Lying down across the whole view there is room for a full octave. */
export const WIDE_FRETS = 12;
const SLIDE_SEC = 0.3;

/** The stops of the close-up: [{ t, end, from }], showing frets from+1 to
 *  from+rows until the next stop. Open strings are always in view. */
export function planWindows(notes, rows = CLOSE_FRETS) {
  const strokes = [];
  for (const n of notes || []) {
    if (!n.fret) continue;
    const last = strokes[strokes.length - 1];
    if (last && last.t === n.t) {
      last.low = Math.min(last.low, n.fret);
      last.high = Math.max(last.high, n.fret);
    } else {
      strokes.push({ t: n.t, low: n.fret, high: n.fret });
    }
  }
  const stops = [];
  for (let i = 0; i < strokes.length;) {
    // Take strokes for as long as one window holds them all.
    let { low, high } = strokes[i];
    let k = i + 1;
    while (k < strokes.length) {
      const lo = Math.min(low, strokes[k].low);
      const hi = Math.max(high, strokes[k].high);
      if (hi - lo + 1 > rows) break;
      low = lo;
      high = hi;
      k++;
    }
    // In the middle of the window, or up against the nut when that fits.
    const spare = Math.max(0, rows - (high - low + 1));
    const from = high <= rows ? 0 : Math.max(0, low - 1 - Math.floor(spare / 2));
    const last = stops[stops.length - 1];
    if (last && last.from === from) last.end = strokes[k - 1].t;
    else stops.push({ t: strokes[i].t, end: strokes[k - 1].t, from });
    i = k;
  }
  return stops;
}

/** The first fret line in view at time `t`: a fraction while it slides. */
export function windowAt(stops, t) {
  if (!stops?.length) return 0;
  let lo = 0;
  let hi = stops.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (stops[mid].t <= t) lo = mid;
    else hi = mid - 1;
  }
  const here = stops[lo];
  const next = stops[lo + 1];
  if (!next) return here.from;
  // Never before the last note of the old place has been struck.
  const start = Math.max(here.end, next.t - SLIDE_SEC);
  if (t <= start) return here.from;
  const u = Math.min(1, (t - start) / Math.max(1e-6, next.t - start));
  return here.from + (next.from - here.from) * u * u * (3 - 2 * u);
}

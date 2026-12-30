// The transcription store behind the tab and the neck (static/js/tabData.js).
// Run: node tests/js/tab-data.test.mjs
import assert from "node:assert/strict";

const store = new Map();
globalThis.window = globalThis;
globalThis.localStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) };
const asked = [];
globalThis.fetch = (url) => new Promise((resolve) => {
  asked.push({ url, answer: (data) => resolve({ ok: true, json: async () => data }) });
});
const settle = () => new Promise((r) => setTimeout(r, 5));
const tab = await import("../../static/js/tabData.js");

// One note at a time, as on a bass: the next three notes.
{
  const at = tab.makeCursor([0, 1, 2, 3, 4].map((t) => ({ t, d: 0.5, string: 0 })));
  const now = at(1.2);
  assert.equal(now.current.t, 1);
  assert.deepEqual(now.sounding.map((n) => n.t), [1]);
  assert.deepEqual(now.upcoming.map((n) => [n.t, n.ahead]), [[2, 0], [3, 1], [4, 2]]);
  assert.equal(at(1.7).current, null);
  assert.equal(at(0.1).current.t, 0);
}
// Chords whole, and a bass note still ringing under a later one.
{
  const at = tab.makeCursor([
    { t: 0, d: 3, string: 5 }, { t: 1, d: 0.5, string: 1 }, { t: 1, d: 0.5, string: 0 },
    { t: 2, d: 0.5, string: 1 }, { t: 2, d: 0.5, string: 0 },
  ]);
  const now = at(1.1);
  assert.deepEqual(now.sounding.map((n) => n.string).sort(), [0, 1, 5]);
  assert.deepEqual(now.upcoming.map((n) => n.ahead), [0, 0]);
}
// Bass and guitar of one song are two transcriptions.
{
  const bass = tab.load("song");
  assert.equal(tab.load("song"), bass, "asked twice, fetched once");
  tab.setInstrument("guitar");
  const guitar = tab.load("song");
  await settle();
  assert.deepEqual(asked.map((a) => a.url), ["/api/jobs/song/bass-tab.json", "/api/jobs/song/guitar-tab.json?tuning=standard&capo=0&style=picked"]);
  asked[0].answer("the bass");
  asked[1].answer("the guitar");
  assert.equal(await bass, "the bass");
  assert.equal(await guitar, "the guitar");
  assert.equal(tab.peek("song"), "the guitar");
}
// A tuning changed while the old one was on its way: only the new one is kept.
{
  asked.length = 0;
  tab.setOptions("song", { capo: 1 });
  const first = tab.load("song");
  await settle();
  tab.setOptions("song", { tuning: "dropd" });
  asked[0].answer("old");
  await settle();
  assert.equal(asked[1].url, "/api/jobs/song/guitar-tab.json?tuning=dropd&capo=1&style=picked");
  asked[1].answer("new");
  assert.equal(await first, "new");
  assert.equal(tab.peek("song"), "new");
  assert.equal(JSON.parse(store.get("stemdeck.guitartab.options")).song.tuning, "dropd");
}
console.log("tab-data: ok");

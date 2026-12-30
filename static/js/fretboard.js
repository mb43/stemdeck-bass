/* The neck, lit by the transcription, in the sidebar's dead space.
 *
 * The TAB lane says which note and when. This says *where* — and where is the
 * thing a player actually has to solve. A number on a line still has to be
 * translated into a position on the neck; a lit dot is the position.
 *
 * Drawn nut-at-the-top, strings E A D G left to right: the standard chord-box
 * orientation, and the one that matches looking down at your own bass. Frets
 * run down the panel because the space it fills is taller than it is wide.
 */

import * as state from "./state.js";
import * as tabData from "./tabData.js";
import { CLOSE_FRETS, WIDE_FRETS, planWindows, windowAt } from "./neckWindow.js";
import { storeGet, storeSet } from "./utils.js";

const panel = document.getElementById("fretboard");
const canvas = document.getElementById("fretboard-canvas");
const readout = document.getElementById("fretboard-readout");
const prompt = document.getElementById("fretboard-prompt");
const promptBtn = document.getElementById("fretboard-load");

// Left to right on the diagram. The notes index strings from the highest (0 =
// the G of a bass, as tab is written), so the two orders are mirror images: the
// low E is the leftmost column here. The names come with the transcription;
// these stand in until there is one.
const DEFAULT_NAMES = { bass: ["E", "A", "D", "G"], guitar: ["E", "A", "D", "G", "B", "e"] };
const stringNames = () => (data?.tuning ? [...data.tuning].reverse() : DEFAULT_NAMES[tabData.getInstrument()]);
const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
const SINGLE_DOTS = [3, 5, 7, 9, 15, 17, 19, 21];
const DOUBLE_DOTS = [12, 24];
// How far ahead a note is still worth showing. Longer than this and the ghost
// is noise rather than preparation.
const LOOKAHEAD_SEC = 2.5;
// A plucked string keeps moving after the attack. Real bass strings run at
// 41-100 Hz, which at 60 frames a second aliases into a mess -- so the motion
// is drawn at a legible fraction of it and read as vibration rather than
// measured. It decays like the real thing, which is the part the eye believes.
const RING_SEC = 0.55;
const RING_DECAY = 0.22;
const RING_AMPLITUDE = 3.6;

let data = null;
let shown = null;     // which job's which instrument: tabData.keyOf
let cursor = null;
let frets = 12;
let raf = null;
let dpr = 1;
// Last painted state. The loop runs at the display's refresh rate whether or
// not anything moved, and this machine also has six WAV stems to decode: an
// idle repaint 120 times a second is main-thread time taken from the audio.
let lastT = null;
let lastData = null;
let lastSize = "";
let dirty = true;
// column -> {attack, fret}: which strings are still sounding, and from which
// fret, since the vibrating length runs from the fretted point to the bridge.
const ringing = new Map();
let stalled = 0;
// 0 is nut-at-the-top. The neck is drawn in its own upright coordinate space
// and the whole thing is turned by the canvas transform, so every measurement
// below stays in one orientation no matter which way it ends up facing.
//
// Each instrument keeps its own. The guitar starts lying down with the nut on
// the left and the thin string on top, the way the tab under it reads.
const ROTATION_KEYS = { bass: "stemdeck.fretboard.rotation", guitar: "stemdeck.fretboard.rotation.guitar" };
const rotations = { bass: 0, guitar: 270 };
for (const [name, key] of Object.entries(ROTATION_KEYS)) {
  storeGet(key, null).then((r) => {
    if (r !== null) rotations[name] = Number(r) % 360 || 0;
    dirty = true;
    replan();
    announce();
  });
}

/** Whether the neck lies across the full width of the view, over the tab. */
export const isWide = () => tabData.getInstrument() === "guitar" && rotations.guitar % 180 !== 0;

/** The turn being drawn. In the sidebar, narrow and tall, a guitar neck stands. */
function rotationNow() {
  const name = tabData.getInstrument();
  return name === "guitar" && !panel.closest(".bassview") ? 0 : rotations[name];
}

/** Turn the neck a quarter turn. Exported so the bass view's button can call it. */
export function rotate(by = 90) {
  const name = tabData.getInstrument();
  rotations[name] = (((rotations[name] + by) % 360) + 360) % 360;
  storeSet(ROTATION_KEYS[name], rotations[name]);
  dirty = true;
  replan();
  announce();
  draw();
}

// The close-up (neckWindow.js), remembered for each instrument. A bass line
// sits in one place and reads well on the whole neck, so only the guitar
// starts with it.
const CLOSE_KEY = "stemdeck.fretboard.closeup";
let closeUp = { bass: false, guitar: true };
let stops = [];
const closeRows = () => (isWide() && rotationNow() ? WIDE_FRETS : CLOSE_FRETS);
let planned = 0;
function replan() {
  planned = closeRows();
  stops = planWindows(data?.notes, planned);
}
storeGet(CLOSE_KEY, null).then((v) => {
  closeUp = { ...closeUp, ...v };
  dirty = true;
  announce();
});
export const isCloseUp = () => closeUp[tabData.getInstrument()];
function announce() {
  window.dispatchEvent(new CustomEvent("stemdeck:neck-changed"));
}

export function toggleCloseUp() {
  closeUp = { ...closeUp, [tabData.getInstrument()]: !isCloseUp() };
  storeSet(CLOSE_KEY, closeUp);
  dirty = true;
  announce();
  draw();
}

const css = getComputedStyle(document.documentElement);
const colour = (name, fallback) => (css.getPropertyValue(name) || "").trim() || fallback;
const PALETTE = {
  bg: colour("--panel", "#131a1f"),
  neck: colour("--bg-2", "#0f1418"),
  // Three weights, so nothing is mistaken for anything else: strings are the
  // brightest and fattest, fretwire is a thinner cool line across them, and
  // the inlays sit back in the wood.
  string: colour("--fg-2", "#c2c9d1"),
  // Bone, not theme white: the nut is a piece of material, and reading as one
  // is what separates it from every other line on the neck.
  nut: "#ded6c2",
  fret: colour("--muted", "#8a939c"),
  inlay: colour("--muted-2", "#5d666e"),
  wire: colour("--border-strong", "#2e3942"),
  faint: colour("--border", "#232c34"),
  text: colour("--fg", "#e8ecf0"),
  dim: colour("--muted", "#8a939c"),
  accent: colour("--accent", "#f4b740"),
  bass: colour("--bass", "#eab308"),
};

const noteName = (midi) => `${NOTE_NAMES[((midi % 12) + 12) % 12]}${Math.floor(midi / 12) - 1}`;
// The tab counts strings from the highest; the diagram counts from the lowest.
const column = (tabString) => stringNames().length - 1 - tabString;

function currentTime() {
  const src = state.audioEngine ?? state.multitrack;
  const t = src?.getCurrentTime?.();
  return Number.isFinite(t) ? t : 0;
}

// ── data ─────────────────────────────────────────────────────────────────────

function adopt(payload) {
  data = payload;
  cursor = tabData.makeCursor(payload?.notes || []);
  // Size the neck to the song, once, rather than per frame: a range that
  // rescales mid-phrase makes the same note appear to move.
  const highest = (payload?.notes || []).reduce((m, n) => Math.max(m, n.fret), 0);
  frets = Math.max(7, Math.min(tabData.getInstrument() === "guitar" ? 22 : 20, highest + 1));
  ringing.clear();
  replan();
  showPrompt(false);
  dirty = true;
  draw();
}

const working = () => `Transcribing the ${tabData.getInstrument()} stem — about a minute, once per track…`;

function showPrompt(on, text) {
  if (!prompt) return;
  if (promptBtn) promptBtn.textContent = `Transcribe the ${tabData.getInstrument()}`;
  prompt.hidden = !on;
  if (text) prompt.querySelector(".fretboard-prompt-text").textContent = text;
}

function sync() {
  const id = state.currentJobId;
  const key = tabData.keyOf(id);
  if (key === shown) return;
  shown = key;
  ringing.clear();
  data = null;
  cursor = null;
  if (readout) readout.textContent = "";
  const have = tabData.peek(id);
  if (have) adopt(have);
  else {
    showPrompt(true, tabData.isLoading(id) ? "Transcribing…" : `Show this ${tabData.getInstrument()} line on the neck`);
    draw();
  }
}

promptBtn?.addEventListener("click", async () => {
  const id = state.currentJobId;
  if (!id) return;
  showPrompt(true, working());
  try {
    await tabData.load(id);
  } catch (err) {
    showPrompt(true, `Could not transcribe: ${err.message}`);
  }
});

tabData.subscribe(({ jobId: id, instrument, status, data: payload }) => {
  if (id !== state.currentJobId || instrument !== tabData.getInstrument()) return;
  if (status === "ready") adopt(payload);
  else if (status === "loading") showPrompt(true, working());
});

window.addEventListener("stemdeck:job-loaded", () => {
  shown = null;
  sync();
});

// ── drawing ──────────────────────────────────────────────────────────────────

function resize() {
  const rect = canvas.getBoundingClientRect();
  dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.max(1, Math.round(rect.width * dpr));
  const h = Math.max(1, Math.round(rect.height * dpr));
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
}

function geometry(w, h, from, rows, wide) {
  const left = wide ? 24 : 38;     // gutter for fret numbers
  const right = w - (wide ? 11 : 18);   // room for a dot on the outer string
  const top = 38;                  // the string names, then the open-string row
  const bottom = h - 8;
  // The outer strings ARE the edges of the neck. Spacing them a half-column in
  // from the board left the E and the G floating in the middle of the wood,
  // which is not what a neck looks like -- the low E sits at the edge and your
  // thumb knows it.
  const colW = (right - left) / (stringNames().length - 1);
  const EDGE = 5;                  // the sliver of fingerboard outside them
  const nutH = 5;
  return {
    left,
    right,
    top,
    bottom,
    colW,
    nutH,
    boardLeft: left - EDGE,
    boardRight: right + EDGE,
    // Where the speaking length of the string begins: the front edge of the
    // nut, not the top of the board.
    stringTop: top + nutH,
    rowH: (bottom - top) / rows,
    x: (col) => left + colW * col,
    // Frets are drawn as bands; a note sits in the middle of its band, and an
    // open string sits above the nut entirely.
    y: (fret) => (fret === 0 ? top - 13 : top + (bottom - top) * ((fret - 0.5 - from) / rows)),
    fretLineY: (fret) => top + (bottom - top) * ((fret - from) / rows),
    inView: (fret) => fret === 0 || (fret > from + 0.4 && fret < from + rows + 0.6),
  };
}

function draw() {
  // offsetParent is null while the sidebar is collapsed or no track is
  // loaded: there is nothing to paint on, and this runs every frame.
  if (!canvas || !panel || panel.hidden || panel.offsetParent === null) return;
  resize();
  const w = canvas.width / dpr;
  const h = canvas.height / dpr;
  const t = currentTime();
  const rotation = rotationNow();
  const size = `${w}x${h}|${rotation}`;
  if (!dirty && t === lastT && data === lastData && size === lastSize) return;
  dirty = false;
  lastT = t;
  lastData = data;
  lastSize = size;

  const ctx = canvas.getContext("2d");
  // A quarter turn swaps which dimension is the neck's length; everything
  // after this works in that upright space and never has to know.
  const turned = rotation === 90 || rotation === 270;
  const lw = turned ? h : w;
  const lh = turned ? w : h;
  const close = isCloseUp();
  if (close && planned !== closeRows()) replan();
  const from = close ? windowAt(stops, t) : 0;
  const rows = close ? planned : frets;
  const g = geometry(lw, lh, from, rows, isWide() && turned);
  const firstFret = Math.floor(from) + 1;
  const lastFret = Math.ceil(from + rows);
  const names = stringNames();
  const count = names.length;

  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = PALETTE.bg;
  ctx.fillRect(0, 0, w, h);
  if (rotation) {
    ctx.translate(w / 2, h / 2);
    ctx.rotate((rotation * Math.PI) / 180);
    ctx.translate(-lw / 2, -lh / 2);
  }
  const h_ = lh;

  // Fingerboard
  ctx.fillStyle = PALETTE.neck;
  ctx.fillRect(g.boardLeft, g.top, g.boardRight - g.boardLeft, g.bottom - g.top);

  // Inlays, under the strings so they read as part of the wood.
  ctx.fillStyle = PALETTE.inlay;
  for (let f = firstFret; f <= lastFret; f++) {
    const cy = g.y(f);
    if (cy < g.top || cy > g.bottom) continue;
    if (DOUBLE_DOTS.includes(f)) {
      for (const c of [0.5, count - 1.5]) {
        ctx.beginPath();
        ctx.arc(g.x(c), cy, 4.5, 0, Math.PI * 2);
        ctx.fill();
      }
    } else if (SINGLE_DOTS.includes(f)) {
      ctx.beginPath();
      ctx.arc((g.boardLeft + g.boardRight) / 2, cy, 4.5, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  // Frets, and their numbers down the gutter. Only the positions a player
  // navigates by are labelled -- numbering all twenty turns the gutter into a
  // column of digits nobody reads, and the inlays already say where you are.
  const numberSize = Math.max(10, Math.min(13, g.rowH * 0.55));
  ctx.font = `600 ${numberSize}px ui-monospace, SFMono-Regular, Menlo, monospace`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (let f = firstFret; f <= lastFret; f++) {
    const fy = Math.round(g.fretLineY(f)) + 0.5;
    if (fy > g.bottom + 1) continue;
    ctx.strokeStyle = PALETTE.fret;
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    ctx.moveTo(g.boardLeft, fy);
    ctx.lineTo(g.boardRight, fy);
    ctx.stroke();
    if (close || f === 1 || SINGLE_DOTS.includes(f) || DOUBLE_DOTS.includes(f)) {
      ctx.fillStyle = PALETTE.dim;
      write(ctx, String(f), g.boardLeft - (turned ? 9 : 5 + numberSize * 0.6), g.y(f));
    }
  }

  const { sounding, upcoming } = cursor ? cursor(t) : { sounding: [], upcoming: [] };
  for (const n of sounding) ringing.set(column(n.string), { attack: n.t, fret: n.fret });
  for (const [col, ring] of ringing) {
    const age = t - ring.attack;
    if (age < 0 || age > RING_SEC) ringing.delete(col);
  }

  // Strings, thickest on the left. Drawn before the nut so the nut can sit on
  // top of them and the slots can be cut back in over it.
  const gauge = (c) => (count === 4 ? 4.4 - c * 0.75 : Math.max(0.9, 3.6 - c * 0.5));
  for (let c = 0; c < count; c++) {
    const x = Math.round(g.x(c)) + 0.5;
    ctx.strokeStyle = PALETTE.string;
    ctx.lineWidth = gauge(c);
    ctx.lineJoin = "round";
    const ring = ringing.get(c);
    if (ring) pluck(ctx, g, x, t - ring.attack, ring.fret, c);
    else {
      ctx.beginPath();
      ctx.moveTo(x, g.stringTop);
      ctx.lineTo(x, g.bottom);
      ctx.stroke();
    }
  }

  // The nut: a bar of bone the strings are seated in, with a shadow under its
  // front edge. A line the same shape as a fret was never going to read as the
  // end of the neck.
  // Up the neck the view starts at a fret instead, and the nut is out of it.
  const atNut = from < 0.05;
  if (atNut) {
    ctx.fillStyle = PALETTE.nut;
    ctx.fillRect(g.boardLeft, g.top, g.boardRight - g.boardLeft, g.nutH);
    ctx.fillStyle = "rgba(0, 0, 0, 0.42)";
    ctx.fillRect(g.boardLeft, g.top + g.nutH, g.boardRight - g.boardLeft, 1.2);
  }

  // Each string carries on a fraction past the nut and sits in its own slot.
  ctx.textAlign = "center";
  for (let c = 0; c < count; c++) {
    const x = Math.round(g.x(c)) + 0.5;
    const width = gauge(c);
    ctx.strokeStyle = PALETTE.string;
    ctx.lineWidth = width;
    ctx.beginPath();
    ctx.moveTo(x, g.top - 7);
    ctx.lineTo(x, g.top);
    ctx.stroke();

    if (atNut) {
      ctx.strokeStyle = "rgba(24, 26, 28, 0.55)";   // the groove
      ctx.lineWidth = width;
      ctx.beginPath();
      ctx.moveTo(x, g.top);
      ctx.lineTo(x, g.top + g.nutH);
      ctx.stroke();
    }
    ctx.strokeStyle = PALETTE.string;             // the string down inside it
    ctx.lineWidth = Math.max(1, width * 0.55);
    ctx.beginPath();
    ctx.moveTo(x, g.top);
    ctx.lineTo(x, g.top + g.nutH);
    ctx.stroke();

    ctx.fillStyle = PALETTE.dim;
    ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, monospace";
    write(ctx, names[c], x, 7);
  }

  // What is coming, faintest first, so the eye reads the order.
  upcoming.forEach((n) => {
    const wait = n.t - t;
    if (wait > LOOKAHEAD_SEC) return;
    const alpha = Math.max(0.12, (1 - n.ahead * 0.28) * (1 - wait / LOOKAHEAD_SEC) * 0.55);
    marker(ctx, g, n, { fill: false, alpha });
  });

  for (const n of sounding) marker(ctx, g, n, { fill: true, alpha: 1 });

  ctx.restore();

  if (readout && data) {
    const [only] = sounding;
    readout.textContent = sounding.length > 1
      ? [...sounding].sort((a, b) => a.midi - b.midi).map((n) => noteName(n.midi)).join(" ")
      : only
        ? `${noteName(only.midi)} · ${names[column(only.string)]} string · ${only.fret === 0 ? "open" : "fret " + only.fret}`
        : "";
  }
}

/** A struck string, drawn in its fundamental mode.
 *
 * The moving part runs from the fretted point to the bridge -- above the
 * finger the string is dead, which is why the wobble starts at the fret rather
 * than at the nut. Amplitude follows sin(pi*u) along that length, so the ends
 * stay pinned and the belly does the moving, and decays exponentially from the
 * attack.
 */
function pluck(ctx, g, x, age, fret, col) {
  const yTop = fret === 0 ? g.stringTop : Math.min(g.bottom, Math.max(g.stringTop, g.fretLineY(fret)));
  const yBottom = g.bottom;
  const amp = RING_AMPLITUDE * Math.exp(-age / RING_DECAY);
  const swing = Math.sin(age * (9 + col * 1.6) * Math.PI * 2);

  ctx.beginPath();
  ctx.moveTo(x, g.top);
  ctx.lineTo(x, yTop);
  const steps = 20;
  for (let i = 0; i <= steps; i++) {
    const u = i / steps;
    ctx.lineTo(x + amp * Math.sin(Math.PI * u) * swing, yTop + (yBottom - yTop) * u);
  }
  ctx.stroke();
}

/** Text the right way up, whichever way the neck is turned. */
function write(ctx, text, x, y) {
  const turn = rotationNow();
  if (!turn) {
    ctx.fillText(text, x, y);
    return;
  }
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate((-turn * Math.PI) / 180);
  ctx.fillText(text, 0, 0);
  ctx.restore();
}

function marker(ctx, g, note, { fill, alpha }) {
  if (!g.inView(note.fret)) return;
  const x = g.x(column(note.string));
  const y = g.y(note.fret);
  // Never under a readable size: a part that reaches the 15th fret makes the
  // rows shorter than the dot, and a dot over a fretwire still reads.
  // An open string's dot has the row between the names and the nut to itself.
  const r = Math.max(8, Math.min(note.fret ? 13 : 10, g.colW * 0.42, g.rowH * 0.42));

  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.beginPath();
  ctx.arc(x, y, r, 0, Math.PI * 2);
  if (fill) {
    ctx.fillStyle = PALETTE.accent;
    ctx.fill();
  } else {
    ctx.strokeStyle = PALETTE.accent;
    ctx.lineWidth = 1.6;
    ctx.stroke();
  }
  ctx.fillStyle = fill ? "#0b0f12" : PALETTE.accent;
  ctx.font = `600 ${Math.round(r * 0.95)}px ui-monospace, SFMono-Regular, Menlo, monospace`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  write(ctx, String(note.fret), x, y + 0.5);
  ctx.restore();
}

// ── loop ─────────────────────────────────────────────────────────────────────

let complained = false;
function safely(fn) {
  try {
    fn();
  } catch (err) {
    if (!complained) {
      complained = true;
      console.error("[fretboard] render failed", err);
    }
  }
}

function tick() {
  sync();
  // draw() only paints when the clock has moved, so a pause freezes whatever
  // was on screen -- including a string caught mid-swing. Let the strings
  // settle once the transport has clearly stopped.
  if (currentTime() === lastT && ringing.size && ++stalled > 3) {
    ringing.clear();
    dirty = true;
  } else if (currentTime() !== lastT) {
    stalled = 0;
  }
  safely(draw);
  raf = requestAnimationFrame(tick);
}

if (panel && canvas) {
  window.addEventListener("resize", () => { dirty = true; draw(); });
  raf = requestAnimationFrame(tick);
}

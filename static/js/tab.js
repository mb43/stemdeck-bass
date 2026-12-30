/* The TAB lane, for the bass or the guitar.
 *
 * The transcription comes from the server (one pass, cached per job); this
 * module is the notation. It draws to a canvas rather than laying out monospace
 * text because the lane has to move with the audio: a character grid can only
 * put a note at a whole character, which at any readable font size is tens of
 * milliseconds of drift, and drift is exactly what makes a scrolling tab
 * useless to play along with.
 *
 * The playhead is fixed and the music moves past it, the way a player reads.
 */

import * as state from "./state.js";
import * as tabData from "./tabData.js";
import { isCloseUp, isWide, rotate as rotateFretboard, toggleCloseUp } from "./fretboard.js";
import { storeGet, storeSet } from "./utils.js";

const panel = document.getElementById("bass-view");
const canvas = document.getElementById("tab-canvas");
const statusEl = document.getElementById("tab-status");
const titleEl = panel?.querySelector(".bassview-title");
const guitarOnly = document.getElementById("tab-guitar-options");
const tuningSel = document.getElementById("tab-tuning");
const customInput = document.getElementById("tab-tuning-custom");
const styleSel = document.getElementById("tab-style");
const capoSel = document.getElementById("tab-capo");
// The toggles live on the Bass and Guitar lanes in the mixer, not in the
// chrome: a tab belongs to its stem, so its switch belongs on that stem's row.
const chips = new Map();   // instrument -> button
const closeBtn = document.getElementById("tab-close");
const rotateBtn = document.getElementById("tab-rotate");
const closeUpBtn = document.getElementById("tab-closeup");
const followBtn = document.getElementById("tab-follow");
const grip = document.getElementById("bassview-grip");
const fretSlot = document.getElementById("bassview-fret");
const HEIGHT_KEY = "stemdeck.bassview.height";
const exportBtn = document.getElementById("tab-export");
const redoBtn = document.getElementById("tab-redo");
const zoomInBtn = document.getElementById("tab-zoom-in");
const zoomOutBtn = document.getElementById("tab-zoom-out");

const GUTTER = 30;            // left column holding the string letters
const PLAYHEAD_FRAC = 0.28;   // where "now" sits across the lane
const MIN_PPS = 30;
const MAX_PPS = 420;
// The bass waveform keeps its place above the notation, on the same time axis,
// so the shape you can hear and the notes you have to play are one picture.
const WAVE_FRAC = 0.34;

let data = null;      // the transcription for `loadedKey`
let loadedKey = null; // tabData.keyOf: which job, which instrument
let loading = false;
let open = false;
let raf = null;
let pps = 120;        // pixels per second
let dpr = 1;
let peaks = null;      // [min, max] buckets for the stem being shown
let peaksKey = null;
// Seconds of scroll away from the playhead. Zero means the view follows the
// music; dragging pushes it off and the Follow button brings it back.
let pan = 0;
// Paint only when the picture would differ — see fretboard.js for why an
// idle redraw every frame is not free on a machine decoding six stems.
let lastKey = "";

const css = getComputedStyle(document.documentElement);
const colour = (name, fallback) => (css.getPropertyValue(name) || "").trim() || fallback;

const PALETTE = {
  bg: colour("--panel", "#131a1f"),
  line: colour("--border-strong", "#2e3942"),
  string: colour("--muted-2", "#5d666e"),
  faint: colour("--border", "#232c34"),
  text: colour("--fg", "#e8ecf0"),
  dim: colour("--muted", "#8a939c"),
  accent: colour("--accent", "#f4b740"),
  bass: colour("--bass", "#eab308"),
  guitar: colour("--guitar", "#22c55e"),
};

const strings = () => data?.tuning?.length ?? (tabData.getInstrument() === "guitar" ? 6 : 4);

function setStatus(text) {
  if (statusEl) statusEl.textContent = text || "";
}

function currentTime() {
  const src = state.audioEngine ?? state.multitrack;
  const t = src?.getCurrentTime?.();
  return Number.isFinite(t) ? t : 0;
}

// ── data ─────────────────────────────────────────────────────────────────────

async function load(jobId, { refresh = false } = {}) {
  if (!jobId || loading) return;
  loading = true;
  data = null;
  const key = tabData.keyOf(jobId);
  loadedKey = key;
  const name = tabData.getInstrument();
  setStatus(
    tabData.peek(jobId) || refresh
      ? refresh ? "Transcribing again…" : `Reading the ${name} line…`
      : `Transcribing the ${name} stem — first time only, this takes a minute…`,
  );
  draw();
  try {
    const payload = await tabData.load(jobId, { refresh });
    // The studio may have moved on while pYIN was running.
    if (tabData.keyOf(state.currentJobId) !== key) return;
    data = payload;
    setStatus(describe(data));
    syncOptions();
  } catch (err) {
    if (tabData.keyOf(state.currentJobId) !== key) return;
    data = null;
    setStatus(`Could not transcribe this track: ${err.message}`);
  } finally {
    loading = false;
    draw();
  }
}

/** One line on what was found, and on what was left out. */
function describe(d) {
  const name = tabData.getInstrument();
  const n = d.notes?.length ?? 0;
  const low = d.tooLow
    ? `${d.tooLow} notes are below the lowest string, try a lower tuning`
    : "";
  if (!n) return low || `No ${name} line found in this stem`;
  return [
    `${n} notes`,
    name === "bass" ? "standard tuning" : "",
    low,
    d.unplayable ? `${d.unplayable} left out as unplayable` : "",
    Math.abs(d.cents ?? 0) >= 15 ? `recording is ${Math.abs(d.cents)} cents ${d.cents > 0 ? "sharp" : "flat"}, retune to play along` : "",
    d.barsGuessed ? "beat 1 guessed from the chords" : "",
    "machine transcription, trust your ears",
  ].filter(Boolean).join(" · ");
}

// A typed tuning is kept as "custom:D G D G B D" (guitar_tab.py tuning_for).
const CUSTOM = "custom:";

/** "dgdgbd", "D-G-D-G-B-D" or "Eb Ab Db Gb Bb Eb" as six spaced note names, or
 *  null. Run together, every b is the note B: flats need the spaces. */
function readTuning(text) {
  const parts = text.trim().split(/[\s,\-]+/).filter(Boolean);
  const names = parts.length === 1 ? parts[0].toUpperCase().match(/[A-G]#?/g) ?? [] : parts;
  const clean = names.map((n) => n[0].toUpperCase() + n.slice(1).toLowerCase());
  const whole = parts.length !== 1 || clean.join("").toUpperCase() === parts[0].toUpperCase();
  return whole && clean.length === 6 && clean.every((n) => /^[A-G][#b]?$/.test(n)) ? clean.join(" ") : null;
}

/** The tuning and capo of the song being shown; the bass has neither yet. */
function syncOptions() {
  const guitar = tabData.getInstrument() === "guitar";
  if (!tuningSel || !capoSel) return;
  if (data?.tunings && !tuningSel.options.length) {
    tuningSel.replaceChildren(...data.tunings.map((x) => new Option(x.name, x.id)), new Option("Custom…", CUSTOM));
    capoSel.replaceChildren(...Array.from({ length: data.maxCapo + 1 }, (_, i) => new Option(i ? `Capo ${i}` : "No capo", String(i))));
  }
  if (guitarOnly) guitarOnly.hidden = !guitar || !tuningSel.options.length;
  if (!guitar) return;
  const now = tabData.optionsFor(state.currentJobId);
  const custom = now.tuning.startsWith(CUSTOM);
  tuningSel.value = custom ? CUSTOM : now.tuning;
  if (customInput) {
    customInput.hidden = !custom;
    customInput.value = custom ? now.tuning.slice(CUSTOM.length) : "";
  }
  capoSel.value = String(now.capo);
  if (styleSel) styleSel.value = now.style;
}

function retune(change) {
  const jobId = state.currentJobId;
  if (!jobId) return;
  tabData.setOptions(jobId, change);
  loadedKey = null;   // the next frame loads it, now or after a load under way
}
tuningSel?.addEventListener("change", () => {
  if (tuningSel.value !== CUSTOM) {
    retune({ tuning: tuningSel.value });
    return;
  }
  // Nothing changes until the notes are typed.
  customInput.hidden = false;
  customInput.focus();
  setStatus("Type the six strings, lowest first, then press Enter");
});
customInput?.addEventListener("change", () => {
  const notes = readTuning(customInput.value);
  if (notes) retune({ tuning: CUSTOM + notes });
  else setStatus("A tuning is six notes, lowest string first, such as D G D G B D");
});
customInput?.addEventListener("keydown", (e) => {
  e.stopPropagation();   // the studio's shortcuts are single letters
  if (e.key === "Enter") customInput.blur();
});
styleSel?.addEventListener("change", () => retune({ style: styleSel.value }));
capoSel?.addEventListener("change", () => retune({ capo: Number(capoSel.value) }));

async function ensurePeaks(jobId) {
  const key = tabData.keyOf(jobId);
  if (!jobId || key === peaksKey) return;
  const name = tabData.getInstrument();
  peaksKey = key;
  peaks = null;
  try {
    const all = await fetch(`/api/jobs/${encodeURIComponent(jobId)}/stems/peaks.json`).then((r) =>
      r.ok ? r.json() : null,
    );
    if (key === peaksKey) peaks = all?.[name] ?? null;
  } catch {
    peaks = null;   // the strip is a nicety; the tab does not depend on it
  }
  lastKey = "";
}

function ensureLoaded() {
  const jobId = state.currentJobId;
  if (!jobId) {
    data = null;
    loadedKey = null;
    setStatus("Open a track first");
    draw();
    return;
  }
  ensurePeaks(jobId);
  if (tabData.keyOf(jobId) !== loadedKey || (!data && !loading)) load(jobId);
}

// ── drawing ──────────────────────────────────────────────────────────────────

/** The fretboard lives in the sidebar until the bass view wants it.
 *
 * Moved rather than duplicated: two canvases drawing the same neck on every
 * frame is twice the work for a picture that can only be looked at once.
 */
function homeFretboard(intoView) {
  const fret = document.getElementById("fretboard");
  if (!fret || !fretSlot) return;
  const wanted = intoView ? fretSlot : document.querySelector(".sidebar-body");
  if (wanted && fret.parentElement !== wanted) wanted.appendChild(fret);
}

function resize(canvas) {
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = Math.max(1, Math.round(rect.width * dpr));
  const h = Math.max(1, Math.round(rect.height * dpr));
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
}

// Margins scale with the lane: the same drawing has to read at a 72px
// waveform row and at the full-height panel it falls back to.
function bounds(h) {
  const top = Math.max(9, Math.min(26, h * 0.2));
  const bottom = h - Math.max(7, Math.min(18, h * 0.14));
  return { top, bottom, gap: (bottom - top) / (strings() - 1) };
}

function stringY(i, h) {
  const { top, gap } = bounds(h);
  return top + gap * i;
}

function draw() {
  if (!open || !canvas) return;
  resize(canvas);
  const w = canvas.width / dpr;
  let h = canvas.height / dpr;
  const t0 = currentTime();
  const key = `${t0}|${pps}|${pan}|${w}x${h}|${data ? data.notes?.length : -1}|${loading}|${!!peaks}`;
  if (key === lastKey) return;
  lastKey = key;
  const ctx = canvas.getContext("2d");

  ctx.save();
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = PALETTE.bg;
  ctx.fillRect(0, 0, w, h);

  const t = t0;
  const playX = GUTTER + (w - GUTTER) * PLAYHEAD_FRAC;
  const centre = t + pan;                       // the time sitting at playX
  const timeAt = (x) => centre + (x - playX) / pps;
  const xAt = (time) => playX + (time - centre) * pps;
  const tStart = timeAt(GUTTER);
  const tEnd = timeAt(w);

  // ── the stem's waveform, on the same axis as the notes below it ──
  const waveH = Math.max(18, Math.round(h * (isWide() ? 0.2 : WAVE_FRAC)));
  if (peaks?.length && data?.duration) {
    const mid = waveH / 2;
    const scale = waveH * 0.46;
    ctx.strokeStyle = PALETTE[tabData.getInstrument()];
    ctx.globalAlpha = 0.72;
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = GUTTER; x < w; x++) {
      const time = timeAt(x);
      if (time < 0 || time > data.duration) continue;
      const b = peaks[Math.min(peaks.length - 1, Math.floor((time / data.duration) * peaks.length))];
      if (!b) continue;
      const cx = x + 0.5;
      ctx.moveTo(cx, mid - b[1] * scale);
      ctx.lineTo(cx, mid - b[0] * scale);
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
  }
  ctx.strokeStyle = PALETTE.faint;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(GUTTER, waveH + 0.5);
  ctx.lineTo(w, waveH + 0.5);
  ctx.stroke();

  // Everything below is the tab, drawn into what is left.
  ctx.save();
  ctx.translate(0, waveH);
  h = h - waveH;

  const count = strings();
  const names = data?.tuning ?? [];
  const { gap } = bounds(h);
  const small = Math.max(7, Math.min(10, gap * 0.5));
  const noteSize = Math.max(8, Math.min(12, gap * 0.62));

  // Bars and beats first, so the notes sit on top of the grid.
  ctx.font = `${small}px ui-monospace, SFMono-Regular, Menlo, monospace`;
  if (data) {
    ctx.strokeStyle = PALETTE.faint;
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (const beat of data.beats ?? []) {
      if (beat < tStart || beat > tEnd) continue;
      const x = Math.round(xAt(beat)) + 0.5;
      ctx.moveTo(x, stringY(0, h) - 6);
      ctx.lineTo(x, stringY(count - 1, h) + 6);
    }
    ctx.stroke();

    ctx.strokeStyle = PALETTE.line;
    ctx.fillStyle = PALETTE.dim;
    ctx.textAlign = "left";
    (data.bars ?? []).forEach((bar, i) => {
      if (bar.t < tStart || bar.t > tEnd) return;
      const x = Math.round(xAt(bar.t)) + 0.5;
      ctx.beginPath();
      ctx.moveTo(x, stringY(0, h) - 10);
      ctx.lineTo(x, stringY(count - 1, h) + 10);
      ctx.stroke();
      ctx.fillText(String(i + 1), x + 3, Math.max(9, stringY(0, h) - small - 3));
    });
  }

  // String lines, gauged like the real thing: the low E is the heaviest line on
  // the staff and the G the lightest. Drawn one at a time rather than as one
  // batched path, which is what forced them all to the same weight -- and at
  // that weight they read as a faint grid rather than as strings.
  for (let i = 0; i < count; i++) {
    const y = Math.round(stringY(i, h)) + 0.5;
    ctx.strokeStyle = PALETTE.string;
    ctx.lineWidth = 1 + (i * 1.5) / (count - 1);
    ctx.beginPath();
    ctx.moveTo(GUTTER, y);
    ctx.lineTo(w, y);
    ctx.stroke();
  }

  ctx.fillStyle = PALETTE.bg;
  ctx.fillRect(0, 0, GUTTER, h);
  ctx.fillStyle = PALETTE.dim;
  ctx.font = `600 ${small}px ui-monospace, monospace`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (let i = 0; i < count; i++) ctx.fillText(names[i] ?? "", GUTTER / 2, stringY(i, h));

  // Notes.
  if (data?.notes?.length) {
    ctx.font = `600 ${noteSize}px ui-monospace, monospace`;
    for (const n of data.notes) {
      const end = n.t + n.d;
      if (end < tStart || n.t > tEnd) continue;
      const x = xAt(n.t);
      const y = stringY(n.string, h);
      const label = String(n.fret);
      const wLabel = ctx.measureText(label).width;
      const boxW = wLabel + 6;
      const sounding = t >= n.t && t < end;

      // A held note draws a tail, so a whole note and a sixteenth do not look
      // identical on the page.
      if (n.d > 0.18) {
        ctx.strokeStyle = sounding ? PALETTE.accent : PALETTE.faint;
        ctx.lineWidth = sounding ? 2 : 1.5;
        ctx.beginPath();
        ctx.moveTo(x + boxW / 2, y);
        ctx.lineTo(Math.max(x + boxW / 2, xAt(end)), y);
        ctx.stroke();
      }

      ctx.fillStyle = PALETTE.bg;
      ctx.fillRect(x - boxW / 2, y - noteSize * 0.68, boxW, noteSize * 1.36);
      ctx.fillStyle = sounding ? PALETTE.accent : PALETTE.text;
      ctx.fillText(label, x, y);
    }
  } else if (!loading) {
    ctx.fillStyle = PALETTE.dim;
    ctx.font = `${Math.max(10, small + 1)}px system-ui, -apple-system, sans-serif`;
    ctx.textAlign = "center";
    ctx.fillText(data ? `No ${tabData.getInstrument()} line detected in this stem` : "Loading…", (w + GUTTER) / 2, h / 2);
  }

  ctx.restore();   // back out of the tab's half

  // Playhead last, over both halves: it is the one thing that must never be
  // occluded. It sits where the music is, which is not the middle of the view
  // once you have scrolled away from it.
  const px = Math.round(xAt(t)) + 0.5;
  if (px >= GUTTER && px <= w) {
    ctx.strokeStyle = PALETTE.accent;
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(px, 2);
    ctx.lineTo(px, h + waveH - 3);
    ctx.stroke();
  }

  ctx.restore();
}

// A throw inside draw() used to end the animation loop for good, because the
// call that schedules the next frame comes after it: one bad frame and the
// view is dead until reload, silently, with the rest of the app still running.
// Report it once and keep the loop alive.
let complained = false;
function safely(fn) {
  try {
    fn();
  } catch (err) {
    if (!complained) {
      complained = true;
      console.error("[bass view] render failed", err);
    }
  }
}

function tick() {
  if (!open) return;
  if (state.currentJobId && tabData.keyOf(state.currentJobId) !== loadedKey && !loading) ensureLoaded();
  safely(draw);
  raf = requestAnimationFrame(tick);
}

// ── controls ─────────────────────────────────────────────────────────────────

function setOpen(next, instrument = tabData.getInstrument()) {
  tabData.setInstrument(instrument);
  open = next;
  lastKey = "";
  if (panel) {
    panel.hidden = !next;
    panel.dataset.instrument = instrument;
    panel.setAttribute("aria-label", `${instrument === "guitar" ? "Guitar" : "Bass"} view`);
  }
  if (titleEl) titleEl.textContent = instrument === "guitar" ? "Guitar" : "Bass";
  syncOptions();
  syncCloseUp();
  homeFretboard(next);
  syncLayout();
  syncChip();
  if (next) {
    ensureLoaded();
    if (!raf) raf = requestAnimationFrame(tick);
  } else if (raf) {
    cancelAnimationFrame(raf);
    raf = null;
  }
}

function syncChip() {
  for (const [name, chip] of chips) {
    const on = open && name === tabData.getInstrument();
    chip.setAttribute("aria-pressed", String(on));
    chip.classList.toggle("on", on);
  }
}

/** Put a TAB switch under the Bass and Guitar lanes' names, and keep it there.
 *
 * The mixer rebuilds its rows whenever the track or the stem selection
 * changes, which throws the button away with them -- hence the observer
 * rather than a one-time insert. */
function mountChips() {
  for (const name of tabData.INSTRUMENTS) mountChip(name);
}

function mountChip(name) {
  const row = document.querySelector(`.lane-header[data-stem="${name}"]`);
  if (!row) return;
  let chip = chips.get(name);
  const host = row.querySelector(".lane-name-vu") || row;
  if (chip && host.contains(chip)) {
    return;
  }
  chip = document.createElement("button");
  chip.type = "button";
  chip.className = "tab-chip";
  chip.dataset.instrument = name;
  chip.textContent = "TAB";
  chip.title = `Show this ${name} line as scrolling tablature`;
  chip.setAttribute("aria-controls", "bass-view");
  chip.addEventListener("click", (event) => {
    event.stopPropagation();   // the lane row has its own click handling
    setOpen(!(open && tabData.getInstrument() === name), name);
  });
  chips.set(name, chip);
  host.appendChild(chip);
  syncChip();
}

const mixerHost = document.querySelector(".mixer-column") || document.getElementById("mixer");
if (mixerHost) new MutationObserver(mountChips).observe(mixerHost, { childList: true, subtree: true });
mountChips();
closeBtn?.addEventListener("click", () => setOpen(false));
redoBtn?.addEventListener("click", () => state.currentJobId && load(state.currentJobId, { refresh: true }));
exportBtn?.addEventListener("click", () => {
  if (!state.currentJobId) return;
  // window.open() here was silently swallowed as a popup, which is why the
  // file never arrived. The endpoint already sends Content-Disposition, so a
  // plain anchor click is both simpler and not blockable.
  const a = document.createElement("a");
  a.href = tabData.urlFor(state.currentJobId, "txt");
  a.download = "";
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
});

rotateBtn?.addEventListener("click", () => rotateFretboard());
closeUpBtn?.addEventListener("click", () => toggleCloseUp());
function syncCloseUp() {
  closeUpBtn?.setAttribute("aria-pressed", String(isCloseUp()));
  closeUpBtn?.classList.toggle("on", isCloseUp());
}
/** The neck beside the tab, or lying across the view above it. */
function syncLayout() {
  if (!panel) return;
  panel.dataset.neck = layout();
  lastKey = "";
  reclampHeight();
}
window.addEventListener("stemdeck:neck-changed", () => {
  syncCloseUp();
  syncLayout();
});
zoomInBtn?.addEventListener("click", () => { pps = Math.min(MAX_PPS, pps * 1.35); draw(); });
zoomOutBtn?.addEventListener("click", () => { pps = Math.max(MIN_PPS, pps / 1.35); draw(); });

function setFollowing(on) {
  pan = on ? 0 : pan;
  followBtn?.setAttribute("aria-pressed", String(on));
  followBtn?.classList.toggle("on", on);
  lastKey = "";
  draw();
}

followBtn?.classList.add("on");
followBtn?.addEventListener("click", () => setFollowing(pan !== 0));

// Wheel: across to scrub through the song, ctrl/cmd to zoom. Trackpads send
// horizontal deltas of their own, so both gestures land here.
canvas?.addEventListener("wheel", (e) => {
  e.preventDefault();
  if (e.ctrlKey || e.metaKey) {
    pps = Math.max(MIN_PPS, Math.min(MAX_PPS, pps * (e.deltaY < 0 ? 1.12 : 1 / 1.12)));
  } else {
    const dx = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
    pan += dx / pps;
    followBtn?.setAttribute("aria-pressed", "false");
    followBtn?.classList.remove("on");
  }
  lastKey = "";
  draw();
}, { passive: false });

// Drag left and right to move through the song. Dragging is a deliberate look
// somewhere else, so it stops the view chasing the playhead until Follow is
// pressed again.
canvas?.addEventListener("pointerdown", (e) => {
  if (e.button !== 0) return;
  canvas.setPointerCapture(e.pointerId);
  canvas.classList.add("dragging");
  const startX = e.clientX;
  const startPan = pan;
  const move = (ev) => {
    pan = startPan - (ev.clientX - startX) / pps;
    followBtn?.setAttribute("aria-pressed", "false");
    followBtn?.classList.remove("on");
    lastKey = "";
    draw();
  };
  const up = () => {
    canvas.releasePointerCapture(e.pointerId);
    canvas.classList.remove("dragging");
    canvas.removeEventListener("pointermove", move);
    canvas.removeEventListener("pointerup", up);
  };
  canvas.addEventListener("pointermove", move);
  canvas.addEventListener("pointerup", up);
});

window.addEventListener("resize", () => { lastKey = ""; draw(); });

const MIN_H = 150;
const MAX_H = 620;
// The mixer must not be squeezed out of existence by the two panels below it.
const MIXER_FLOOR = 96;

/**
 * The tallest this panel can actually be *right now*.
 *
 * The bass view, the FX rack and the mixer share one flex column. Clamping the
 * drag to a fixed 620px meant that with the rack open the panel could be told
 * to be taller than the window, and the column simply overflowed: the number
 * went up, the neck did not, and the bottom of the tab went off the screen.
 * Asking the column how much room is left makes the drag stop where the screen
 * does.
 */
function availableHeight() {
  const column = panel?.parentElement;
  if (!column) return MAX_H;
  let others = 0;
  for (const child of column.children) {
    if (child === panel || child.hidden || !child.offsetParent) continue;
    // The mixer is the column's flexible child: it takes whatever is left, so
    // its *current* height is a consequence of this calculation rather than an
    // input to it. Counting the measured value would feed back -- shrink the
    // panel, the mixer grows, the sum grows, shrink again. Count the floor it
    // must keep and nothing else.
    others += child.classList.contains("daw-content")
      ? MIXER_FLOOR
      : child.getBoundingClientRect().height;
  }
  return Math.max(MIN_H, Math.round(column.getBoundingClientRect().height - others));
}

function setHeight(px, persist) {
  const h = Math.round(Math.max(MIN_H, Math.min(MAX_H, availableHeight(), px)));
  panel?.style.setProperty("--bassview-h", `${h}px`);
  lastKey = "";
  if (persist) storeSet(HEIGHT_KEYS[layout()], h);
}

/**
 * What the panel is asked to be, before clamping -- the height the user last
 * chose, not the height it was squeezed to. Without this the panel ratchets:
 * open the rack once and it never grows back, because the only record of what
 * it wanted was its own current size.
 *
 * Starts at tab.css's own default so a panel that has never been dragged still
 * has something to grow back to.
 */
// The neck lying over the tab needs more height than beside it, so each layout
// keeps its own.
const DEFAULT_H = { side: 320, wide: 440 };
const HEIGHT_KEYS = { side: HEIGHT_KEY, wide: `${HEIGHT_KEY}.wide` };
const wanted = { ...DEFAULT_H };
const layout = () => (isWide() ? "wide" : "side");
for (const [name, key] of Object.entries(HEIGHT_KEYS)) {
  storeGet(key, null).then((h) => { if (h) { wanted[name] = h; reclampHeight(); } });
}

// The rack opening, collapsing or closing changes how much room there is, and
// so does the window. Re-apply the height that was actually asked for, so the
// panel grows back when the room returns rather than staying at whatever it was
// squeezed to.
//
// Driven by an explicit event rather than a ResizeObserver: the column's own
// box never changes when the rack opens -- only its children rearrange inside
// it -- so an observer on the column never fires, which is exactly the bug this
// replaced.
function reclampHeight() {
  if (!panel || panel.hidden) return;
  setHeight(wanted[layout()], false);
}
window.addEventListener("stemdeck:layout", reclampHeight);
window.addEventListener("resize", reclampHeight);

grip?.addEventListener("pointerdown", (e) => {
  if (!panel) return;
  e.preventDefault();
  const startY = e.clientY;
  const startH = panel.getBoundingClientRect().height;
  grip.setPointerCapture(e.pointerId);
  panel.classList.add("resizing");
  const move = (ev) => { wanted[layout()] = startH + (startY - ev.clientY); setHeight(wanted[layout()], false); };
  const up = (ev) => {
    grip.releasePointerCapture(e.pointerId);
    panel.classList.remove("resizing");
    grip.removeEventListener("pointermove", move);
    grip.removeEventListener("pointerup", up);
    wanted[layout()] = startH + (startY - ev.clientY);
    setHeight(wanted[layout()], true);
  };
  grip.addEventListener("pointermove", move);
  grip.addEventListener("pointerup", up);
});

// Keyboard, for anyone who cannot drag a 9px strip.
grip?.addEventListener("keydown", (e) => {
  if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
  e.preventDefault();
  const h = panel?.getBoundingClientRect().height ?? 320;
  setHeight(h + (e.key === "ArrowUp" ? 24 : -24), true);
});

// A new track invalidates the transcription; reload it only if anyone is looking.
window.addEventListener("stemdeck:job-loaded", () => {
  data = null;
  loadedKey = null;
  pan = 0;
  // The next song may have no guitar; the neck in the sidebar goes back to bass.
  if (!open) tabData.setInstrument("bass");
  followBtn?.setAttribute("aria-pressed", "true");
  followBtn?.classList.add("on");
  if (open) ensureLoaded();
});

// The fretboard can trigger the same analysis. Pick it up rather than asking
// for it again -- the store dedupes the request, but not the render.
tabData.subscribe(({ jobId, instrument, status, data: payload }) => {
  const key = tabData.keyOf(jobId, instrument);
  if (status !== "ready" || key !== tabData.keyOf(state.currentJobId) || key === loadedKey) return;
  data = payload;
  loadedKey = key;
  setStatus(describe(payload));
  syncOptions();
  draw();
});

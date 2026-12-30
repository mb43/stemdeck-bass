/* One transcription, shared by everything that draws it.
 *
 * The TAB lane and the fretboard are two views of the same notes, and the
 * first request for a track costs tens of seconds of pYIN. Letting each view
 * own its own fetch would mean two spinners, two copies that can disagree
 * after a re-analyse, and -- on a cold track -- two runs of the same
 * expensive analysis racing each other.
 *
 * So the fetch lives here, keyed by job, with in-flight requests shared. A
 * view asks for the notes; whoever asks second gets the same promise.
 *
 * It also holds which instrument is being shown, bass or guitar, so the neck
 * and the tab can never be looking at different ones.
 */

import { storeGet, storeSet } from "./utils.js";

const cache = new Map();     // instrument|jobId -> transcription
const inflight = new Map();  // instrument|jobId -> Promise
const listeners = new Set();

export const INSTRUMENTS = ["bass", "guitar"];
let instrument = "bass";
export const getInstrument = () => instrument;
export function setInstrument(name) {
  if (INSTRUMENTS.includes(name)) instrument = name;
}

/** What identifies the transcription being shown for a job. */
export const keyOf = (jobId, name = instrument) => (jobId ? `${name}|${jobId}` : null);

// The guitar's tuning, capo and playing style, per song: they belong to the
// recording.
const OPTIONS_KEY = "stemdeck.guitartab.options";
const OPTIONS_KEPT = 300;
const DEFAULT_OPTIONS = { tuning: "standard", capo: 0, style: "picked" };
let options = {};
const optionsRead = storeGet(OPTIONS_KEY, {}).then((v) => { options = { ...v, ...options }; });

export const optionsFor = (jobId) => ({ ...DEFAULT_OPTIONS, ...options[jobId] });

/** Change the tuning or the capo and work the fingering out again. The notes
 *  themselves are cached on the server, so this is quick. */
export function setOptions(jobId, change) {
  const { [jobId]: _old, ...rest } = options;
  options = Object.fromEntries([...Object.entries(rest), [jobId, { ...optionsFor(jobId), ...change }]].slice(-OPTIONS_KEPT));
  storeSet(OPTIONS_KEY, options);
  const key = keyOf(jobId, "guitar");
  cache.delete(key);
  inflight.delete(key);
}

/** The address of a job's tab, as "json" or "txt". */
export function urlFor(jobId, format, { refresh = false, name = instrument } = {}) {
  const query = new URLSearchParams(name === "guitar" ? optionsFor(jobId) : {});
  if (refresh) query.set("refresh", "true");
  const q = query.toString();
  return `/api/jobs/${encodeURIComponent(jobId)}/${name}-tab.${format}${q ? `?${q}` : ""}`;
}

/** The notes for a job if we already have them, without asking for them. */
export function peek(jobId) {
  return (jobId && cache.get(keyOf(jobId))) || null;
}

export function isLoading(jobId) {
  return !!jobId && inflight.has(keyOf(jobId));
}

/** Notified as {jobId, instrument, status: "loading"|"ready"|"error", data, error}. */
export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function emit(event) {
  for (const fn of [...listeners]) {
    try {
      fn(event);
    } catch {
      // A broken listener must not take the others down with it.
    }
  }
}

/** Fetch (or reuse) the transcription. Rejects; callers handle their own UI. */
export function load(jobId, { refresh = false, name = instrument } = {}) {
  if (!jobId) return Promise.resolve(null);
  const key = keyOf(jobId, name);
  if (!refresh) {
    const have = cache.get(key);
    if (have) return Promise.resolve(have);
    const pending = inflight.get(key);
    if (pending) return pending;
  }

  // The tuning changed, or a fresh analysis was asked for, while this was on
  // its way: its answer is not the one to keep.
  const superseded = () => inflight.get(key) !== request;
  const request = (async () => {
    // Also lets `request` be assigned before anything below reads it.
    await optionsRead;
    emit({ jobId, instrument: name, status: "loading" });
    try {
      const res = await fetch(urlFor(jobId, "json", { refresh, name }));
      if (!res.ok) {
        const detail = await res.json().catch(() => null);
        throw new Error(detail?.detail || `HTTP ${res.status}`);
      }
      const data = await res.json();
      if (superseded()) return load(jobId, { name });
      cache.set(key, data);
      emit({ jobId, instrument: name, status: "ready", data });
      return data;
    } catch (error) {
      if (superseded()) return load(jobId, { name });
      emit({ jobId, instrument: name, status: "error", error });
      throw error;
    } finally {
      if (!superseded()) inflight.delete(key);
    }
  })();

  inflight.set(key, request);
  return request;
}

export function invalidate(jobId) {
  if (jobId) {
    for (const name of INSTRUMENTS) {
      cache.delete(keyOf(jobId, name));
      inflight.delete(keyOf(jobId, name));
    }
  } else {
    cache.clear();
    inflight.clear();
  }
}

/** The notes sounding at time `t`, and the ones coming next.
 *
 * `current` is the latest note struck, which on a bass is the only one.
 * `sounding` is all of them, for a chord; `upcoming` is the next three strokes,
 * chords whole, each note with its `ahead`: 0 for the next stroke.
 *
 * Shared because "what is playing right now" is the question both views ask
 * every frame, and answering it by scanning the whole track each time is the
 * obvious thing that quietly costs a busy song thousands of comparisons per
 * second. The cursor only ever moves forward unless the playhead jumps back.
 */
export function makeCursor(notes) {
  let i = 0;
  return function at(t) {
    const list = notes || [];
    if (!list.length) return { current: null, sounding: [], upcoming: [] };
    if (i >= list.length || list[i].t > t) i = 0;      // seek backwards: restart
    while (i + 1 < list.length && list[i + 1].t <= t) i++;
    const here = list[i];
    const current = here && t >= here.t && t < here.t + here.d ? here : null;
    const from = current ? i + 1 : here && here.t > t ? i : i + 1;
    const sounding = [];
    // Far enough back to hold every string of a chord left ringing under others.
    for (let k = i; k >= 0 && k > i - 24; k--) {
      if (list[k].t <= t && t < list[k].t + list[k].d) sounding.push(list[k]);
    }
    const upcoming = [];
    for (let k = from, ahead = -1, at = null; k < list.length; k++) {
      if (list[k].t !== at) {
        if (++ahead > 2) break;
        at = list[k].t;
      }
      upcoming.push({ ...list[k], ahead });
    }
    return { current, sounding, upcoming };
  };
}

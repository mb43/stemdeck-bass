"""Bass-stem transcription: audio -> notes -> tablature.

The bass stem is monophonic almost by definition, which is what makes this
tractable at all: one pitch track (pYIN), segmented into notes, then a
fingering chosen for the whole phrase rather than note by note.

Two consumers, one source of truth: the studio's scrolling TAB lane reads the
raw note times so the notation lines up with what is coming out of the
speakers, and the Logic/MIDI export reads the same notes placed on the beat
grid. Quantising once here -- rather than in each consumer -- is what keeps the
printed tab and the exported MIDI describing the same performance.

The result is cached next to the stems (bass-tab.json). pYIN on a four-minute
stem is tens of seconds of CPU; nobody should pay that twice for the same take.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

log = logging.getLogger("stemdeck.basstab")

# Bumped whenever the analysis changes shape or quality, so a stale cache from
# an older build is recomputed instead of silently served.
CACHE_VERSION = 1
CACHE_NAME = "bass-tab.json"

# Standard 4-string bass, thickest string last. Index 0 is the G string, which
# is how tab is written (highest string on the top line).
STRING_NAMES = ("G", "D", "A", "E")
STRING_MIDI = (43, 38, 33, 28)
MAX_FRET = 22

# A note has to survive this long to be a note rather than a pitch-tracker
# hiccup; two notes of the same pitch closer than the merge gap are one note
# that the tracker dropped a frame in the middle of.
MIN_NOTE_SEC = 0.055
MERGE_GAP_SEC = 0.06
# Frames the tracker may lose inside a held note without ending it.
MAX_UNVOICED_FRAMES = 3

SR = 22050
HOP = 256
FRAME = 2048
# pYIN's voiced probability runs low on a separated bass stem -- the stem is
# clean but it is also a residue, and the model was not trained on residues.
# Its own voiced/unvoiced decision is the real gate; this only drops the
# frames it was close to unsure about.
VOICED_PROB_MIN = 0.12
# Relative to the loudest frame: below this the "pitch" is bleed and room tone.
SILENCE_DB = -50.0

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(key: str) -> threading.Lock:
    """One lock per job: two tabs opening the same song must not both run pYIN."""
    with _locks_guard:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = threading.Lock()
        return lock


# ── pitch tracking ───────────────────────────────────────────────────────────


def _pitch_track(path: Path):
    import librosa
    import numpy as np

    y, sr = librosa.load(str(path), sr=SR, mono=True)
    if y.size == 0:
        empty = np.zeros(0)
        return empty, empty, np.zeros(0, dtype=bool), 0.0, []

    # fmin sits a little under a 4-string's low E so a flat tuning still tracks;
    # fmax at C4 covers the dusty end of the G string without inviting the
    # octave errors a wider range brings.
    fmin = librosa.note_to_hz("D1")
    fmax = librosa.note_to_hz("C4")
    f0, voiced, probs = librosa.pyin(
        y, fmin=fmin, fmax=fmax, sr=sr, frame_length=FRAME, hop_length=HOP
    )
    times = librosa.times_like(f0, sr=sr, hop_length=HOP)

    midi = np.full(f0.shape, np.nan)
    ok = np.isfinite(f0) & (f0 > 0)
    midi[ok] = 69.0 + 12.0 * np.log2(f0[ok] / 440.0)

    # Median-filter the *continuous* pitch before rounding. Rounding first turns
    # a single vibrato-width wobble into a run of alternating semitones.
    midi = _median_filter_nan(midi, 5)

    # A pitch in a silent passage is bleed from another stem, not a note.
    rms = librosa.feature.rms(y=y, frame_length=FRAME, hop_length=HOP)[0]
    db = librosa.amplitude_to_db(rms, ref=np.max)
    loud = np.zeros(f0.shape, dtype=bool)
    n = min(len(db), len(loud))
    loud[:n] = db[:n] > SILENCE_DB

    voiced_mask = voiced & ok & (probs > VOICED_PROB_MIN) & loud

    # Onsets catch what a pitch track structurally cannot: a note played twice
    # is one continuous pitch, so without these every repeated root becomes a
    # single held note and the tab loses the rhythm that makes it a bass line.
    onsets = librosa.onset.onset_detect(y=y, sr=sr, hop_length=HOP, units="time", backtrack=True)
    return midi, times, voiced_mask, float(len(y) / sr), [float(t) for t in onsets]


def _median_filter_nan(a, k: int):
    import numpy as np

    if k < 3:
        return a
    pad = k // 2
    padded = np.pad(a, pad, mode="edge")
    out = np.empty_like(a)
    for i in range(a.size):
        w = padded[i : i + k]
        w = w[np.isfinite(w)]
        out[i] = np.median(w) if w.size else np.nan
    return out


# ── segmentation ─────────────────────────────────────────────────────────────


def _segment(midi, times, voiced, onsets: list[float] | None = None) -> list[dict]:
    import numpy as np

    notes: list[dict] = []
    cur_pitch: int | None = None
    cur_start = 0.0
    cur_end = 0.0
    unvoiced_run = 0

    for i in range(len(times)):
        t = float(times[i])
        v = bool(voiced[i]) and np.isfinite(midi[i])
        if not v:
            unvoiced_run += 1
            if cur_pitch is not None and unvoiced_run > MAX_UNVOICED_FRAMES:
                notes.append({"midi": cur_pitch, "t": cur_start, "end": cur_end})
                cur_pitch = None
            continue

        unvoiced_run = 0
        p = int(round(float(midi[i])))
        if cur_pitch is None:
            cur_pitch, cur_start, cur_end = p, t, t
        elif p == cur_pitch:
            cur_end = t
        else:
            notes.append({"midi": cur_pitch, "t": cur_start, "end": cur_end})
            cur_pitch, cur_start, cur_end = p, t, t

    if cur_pitch is not None:
        notes.append({"midi": cur_pitch, "t": cur_start, "end": cur_end})

    return _split_at_onsets(_clean(notes), onsets or [])


def _split_at_onsets(notes: list[dict], onsets: list[float]) -> list[dict]:
    """Cut held notes where the stem is re-attacked.

    Runs after cleaning, not before: merging would immediately glue the halves
    back together, since a re-attack is the same pitch with no gap.
    """
    if not onsets or not notes:
        return notes
    out: list[dict] = []
    oi = 0
    for n in notes:
        while oi < len(onsets) and onsets[oi] <= n["t"] + MIN_NOTE_SEC:
            oi += 1
        start = n["t"]
        j = oi
        while j < len(onsets) and onsets[j] < n["end"] - MIN_NOTE_SEC:
            if onsets[j] - start >= MIN_NOTE_SEC:
                out.append({"midi": n["midi"], "t": start, "end": onsets[j]})
                start = onsets[j]
            j += 1
        out.append({"midi": n["midi"], "t": start, "end": n["end"]})
    return out


def _clean(notes: list[dict]) -> list[dict]:
    """Drop tracker debris, then repair the one error pYIN reliably makes."""
    kept = [n for n in notes if (n["end"] - n["t"]) >= MIN_NOTE_SEC]

    merged: list[dict] = []
    for n in kept:
        if (
            merged
            and merged[-1]["midi"] == n["midi"]
            and (n["t"] - merged[-1]["end"]) < MERGE_GAP_SEC
        ):
            merged[-1]["end"] = n["end"]
        else:
            merged.append(dict(n))

    # A short note exactly an octave off both neighbours is a halving/doubling
    # error, not a player leaping an octave and straight back.
    for i in range(1, len(merged) - 1):
        prev, cur, nxt = merged[i - 1], merged[i], merged[i + 1]
        if (cur["end"] - cur["t"]) > 0.25:
            continue
        d_prev = cur["midi"] - prev["midi"]
        d_next = cur["midi"] - nxt["midi"]
        if d_prev == d_next == 12:
            cur["midi"] -= 12
        elif d_prev == d_next == -12:
            cur["midi"] += 12

    lo, hi = STRING_MIDI[-1] - 2, STRING_MIDI[0] + MAX_FRET
    for n in merged:
        n["midi"] = max(lo, min(hi, n["midi"]))
    return merged


# ── fingering ────────────────────────────────────────────────────────────────


def _candidates(midi: int) -> list[tuple[int, int]]:
    out = []
    for si, base in enumerate(STRING_MIDI):
        fret = midi - base
        if 0 <= fret <= MAX_FRET:
            out.append((si, fret))
    return out


def _fingering(notes: list[dict]) -> None:
    """Choose string/fret for the whole line at once (Viterbi), not note by note.

    Picking the lowest available string per note in isolation produces tab that
    leaps across the neck between consecutive notes; what a player actually does
    is stay in position, so the cost model charges for hand movement and only
    mildly prefers low frets.

    Each state carries the hand position it leaves behind, which is not the same
    as the fret played: an open string is played with no hand at all, so it
    neither costs a move nor moves the hand for the note after it.
    """
    # state: (cost, string, fret, backpointer, hand position)
    prev_states: list[tuple[float, int, int, int, int]] = []
    table: list[list[tuple[float, int, int, int, int]]] = []

    for idx, n in enumerate(notes):
        cands = _candidates(n["midi"])
        if not cands:
            cands = [(len(STRING_MIDI) - 1, max(0, n["midi"] - STRING_MIDI[-1]))]

        # A long rest is a free hand reposition.
        gap = n["t"] - notes[idx - 1]["end"] if idx else 0.0
        free_move = idx == 0 or gap > 1.2

        states = []
        for si, fret in cands:
            base = 0.16 * fret + (-0.15 if fret == 0 else 0.0)
            if free_move or not prev_states:
                states.append((base, si, fret, -1, fret))
                continue
            best = None
            for bi, (pcost, psi, _pfret, _, phand) in enumerate(prev_states):
                move = 1.4 * abs(fret - phand) if fret else 0.0
                move += 0.7 * abs(si - psi)
                total = pcost + base + move
                if best is None or total < best[0]:
                    best = (total, bi, phand)
            hand = fret if fret else best[2]
            states.append((best[0], si, fret, best[1], hand))
        table.append(states)
        prev_states = states

    if not table:
        return

    # Walk the cheapest path back.
    idx = min(range(len(table[-1])), key=lambda i: table[-1][i][0])
    for i in range(len(table) - 1, -1, -1):
        _cost, si, fret, back, _hand = table[i][idx]
        notes[i]["string"] = si
        notes[i]["fret"] = fret
        idx = back if back >= 0 else 0


# ── beat grid ────────────────────────────────────────────────────────────────


def load_beat_grid(job_dir: Path) -> tuple[list[float], list[dict]]:
    """Prefer the user's corrected grid over the detected one, like /beats does."""
    for name in ("beats.user.json", "beats.json"):
        for p in (job_dir / name, job_dir / "stems" / name):
            if p.is_file():
                try:
                    d = json.loads(p.read_text())
                except (ValueError, OSError):
                    continue
                beats = [float(b) for b in (d.get("beats") or [])]
                if beats:
                    return beats, list(d.get("bars") or [])
    return [], []


def bar_lines(beats: list[float], bars: list[dict]) -> list[dict]:
    """Bar start times, so the tab can be barred and the MIDI can carry meter."""
    if not beats:
        return []
    changes = sorted(
        ({"beat": int(b.get("beat", 0)), "n": int(b.get("beats_per_bar", 4) or 4)} for b in bars),
        key=lambda b: b["beat"],
    )
    if not changes or changes[0]["beat"] > 0:
        changes.insert(0, {"beat": 0, "n": changes[0]["n"] if changes else 4})

    out: list[dict] = []
    i = 0
    ci = 0
    while i < len(beats):
        while ci + 1 < len(changes) and changes[ci + 1]["beat"] <= i:
            ci += 1
        n = max(1, changes[ci]["n"])
        # A mark is where a bar starts, so the bar before it stops there: a
        # song that begins on beat four has a bar of one beat first.
        if ci + 1 < len(changes):
            n = min(n, changes[ci + 1]["beat"] - i)
        out.append({"t": beats[i], "beat": i, "beats": n})
        i += n
    return out


def _beat_of(t: float, beats: list[float]) -> float:
    """Time -> fractional beat index, extrapolating past both ends of the grid."""
    if not beats:
        return 0.0
    if len(beats) == 1:
        return 0.0
    if t <= beats[0]:
        step = beats[1] - beats[0]
        return (t - beats[0]) / step if step > 0 else 0.0
    if t >= beats[-1]:
        step = beats[-1] - beats[-2]
        return (len(beats) - 1) + ((t - beats[-1]) / step if step > 0 else 0.0)
    lo, hi = 0, len(beats) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if beats[mid] <= t:
            lo = mid
        else:
            hi = mid
    step = beats[hi] - beats[lo]
    return lo + ((t - beats[lo]) / step if step > 0 else 0.0)


# ── entry point ──────────────────────────────────────────────────────────────


def _analyse(job_dir: Path, job_id: str) -> dict:
    bass = job_dir / "stems" / "bass.wav"
    if not bass.is_file():
        raise FileNotFoundError(bass)

    midi, times, voiced, duration, onsets = _pitch_track(bass)
    notes = _segment(midi, times, voiced, onsets) if len(times) else []
    _fingering(notes)

    beats, bars = load_beat_grid(job_dir)
    barlines = bar_lines(beats, bars)

    out_notes = []
    for n in notes:
        out_notes.append(
            {
                "t": round(n["t"], 4),
                "d": round(max(MIN_NOTE_SEC, n["end"] - n["t"]), 4),
                "midi": int(n["midi"]),
                "string": int(n.get("string", 3)),
                "fret": int(n.get("fret", 0)),
                "beat": round(_beat_of(n["t"], beats), 4),
            }
        )

    log.info(
        "bass-tab[%s]: %d notes over %.1fs (%d bar lines)",
        job_id,
        len(out_notes),
        duration,
        len(barlines),
    )
    return {
        "version": CACHE_VERSION,
        "duration": round(duration, 3),
        "tuning": list(STRING_NAMES),
        "tuningMidi": list(STRING_MIDI),
        "maxFret": MAX_FRET,
        "beats": [round(b, 4) for b in beats],
        "bars": [{"t": round(b["t"], 4), "beat": b["beat"], "beats": b["beats"]} for b in barlines],
        "notes": out_notes,
    }


def bass_tab(job_dir: Path, job_id: str = "", *, refresh: bool = False) -> dict:
    """Transcribed bass line for a job, from cache when we already have it."""
    cache = job_dir / "stems" / CACHE_NAME
    if not refresh and cache.is_file():
        try:
            data = json.loads(cache.read_text())
            if data.get("version") == CACHE_VERSION:
                return data
        except (ValueError, OSError):
            pass

    with _lock_for(job_id or str(job_dir)):
        # Another request may have finished the work while we waited.
        if not refresh and cache.is_file():
            try:
                data = json.loads(cache.read_text())
                if data.get("version") == CACHE_VERSION:
                    return data
            except (ValueError, OSError):
                pass
        data = _analyse(job_dir, job_id or job_dir.name)
        try:
            cache.write_text(json.dumps(data))
        except OSError as exc:  # a read-only library is not a reason to fail
            log.warning("bass-tab: could not cache %s (%s)", cache, exc)
    return data


# ── plain-text tab ───────────────────────────────────────────────────────────


def _mmss(t: float) -> str:
    t = max(0, int(round(t)))
    return f"{t // 60}:{t % 60:02d}"


def _section_at(t: float, sections: list[dict] | None) -> str:
    """The name of the section a bar falls in, or "" when the song has none."""
    for s in sections or []:
        try:
            if float(s.get("start", 0)) <= t < float(s.get("end", 0)):
                return str(s.get("name") or s.get("kind") or "").strip()
        except (TypeError, ValueError):
            continue
    return ""


def tab_text(
    data: dict,
    title: str = "",
    width: int = 76,
    *,
    sections: list[dict] | None = None,
    bpm: float | None = None,
    key: str | None = None,
) -> str:
    """ASCII tab, barred off the beat grid and labelled so you can find your place.

    Laid out bar by bar rather than by wall-clock characters: a fixed
    pixels-per-second mapping produces a valid-looking wall of dashes that no
    player can read, because nothing lines up with where the beats are.

    Bar numbers and timestamps sit above each staff, and a new section always
    starts a new staff line, because the complaint about a page of tab is never
    that the notes are wrong -- it is not knowing where you are in the song.
    """
    notes = data.get("notes") or []
    bars = data.get("bars") or []
    names = data.get("tuning") or list(STRING_NAMES)
    # guitar_tab's payload names itself; this module's own is the bass.
    stem = data.get("instrument") or "bass"

    head: list[str] = []
    if title:
        head.append(title)
    facts = []
    if bpm:
        facts.append(f"{int(round(float(bpm)))} BPM")
    if key:
        facts.append(str(key))
    facts.append(data.get("label") or "4-string bass, standard tuning (E A D G)")
    if data.get("duration"):
        facts.append(_mmss(float(data["duration"])))
    head.append(" | ".join(facts))
    head.append(f"Transcribed from the separated {stem} stem by StemDeck.")
    head.append("Machine transcription -- check it by ear before you learn it.")
    head.append("")

    if not notes:
        return "\n".join(head + [f"(no {stem} line detected in this stem)", ""])

    if not bars:
        bars = [{"t": 0.0, "beat": 0, "beats": 4}]

    # 16th-note cells per bar, which is enough resolution for most bass lines
    # without turning every bar into a page. Every cell is two characters wide
    # so a 12th-fret note cannot be misread as a 1 followed by a 2.
    SUB = 4
    # The guitar lives above the 9th fret often enough that its cells get a dash
    # after a two-figure fret as well.
    CELL = 3 if stem == "guitar" and any(n["fret"] > 9 for n in notes) else 2
    WIDE = max(len(name) for name in names)
    LABEL = WIDE + 1  # "G|"
    end_of_song = data.get("duration") or (notes[-1]["t"] + notes[-1]["d"])

    blocks = []
    # A downbeat heard a few milliseconds early belongs to the bar it starts,
    # so a bar takes notes from half a cell before its line to half a cell
    # before the next one.
    take_from = None
    for i, b in enumerate(bars):
        start_t = b["t"]
        end_t = bars[i + 1]["t"] if i + 1 < len(bars) else end_of_song
        cells = max(1, int(b.get("beats", 4))) * SUB
        span = max(1e-6, end_t - start_t)
        half = span / cells / 2
        if take_from is None:
            take_from = start_t - half
        take_to = end_t - half if i + 1 < len(bars) else end_t
        grid = [["-" * CELL] * cells for _ in names]
        for n in notes:
            if not (take_from <= n["t"] < take_to):
                continue
            cell = max(0, min(cells - 1, int(round((n["t"] - start_t) / span * cells))))
            grid[n["string"]][cell] = str(n["fret"]).ljust(CELL, "-")[:CELL]
        take_from = take_to
        blocks.append(
            {
                "rows": ["".join(row) for row in grid],
                "number": i + 1,
                "t": start_t,
                "section": _section_at(start_t, sections),
            }
        )

    lines: list[str] = []
    row: list[dict] = []
    row_width = 0

    def flush():
        nonlocal row, row_width
        if not row:
            return
        # Bar numbers, each sitting over the bar it belongs to.
        marks = " " * LABEL
        for bar in row:
            marks += str(bar["number"]).ljust(len(bar["rows"][0]) + 1)
        lines.append(f"{marks.rstrip()}".ljust(LABEL + row_width) + f"  [{_mmss(row[0]['t'])}]")
        for si, name in enumerate(names):
            lines.append(f"{name.ljust(WIDE)}|" + "|".join(bar["rows"][si] for bar in row) + "|")
        lines.append("")
        row, row_width = [], 0

    current_section = None
    for block in blocks:
        if block["section"] != current_section:
            current_section = block["section"]
            flush()
            if current_section:
                banner = f"== {current_section.upper()} "
                lines.append(banner + "=" * max(0, width - len(banner)))
                lines.append("")
        w = len(block["rows"][0]) + 1
        if row_width and LABEL + row_width + w > width:
            flush()
        row.append(block)
        row_width += w
    flush()

    lines.append("Each bar is split into 16th notes; 0 is an open string.")
    return "\n".join(head + lines)

"""Guitar-stem transcription: audio -> notes -> tablature.

The bass line's sibling (app.pipeline.bass_tab), and it answers in the same
shape so the same view draws both. Two things differ, because a guitar plays
chords:

- the notes come from a polyphonic model (app.pipeline.guitar_worker), not pYIN;
- the fingering solver places whole chords, one note a string, within the reach
  of one hand.

Only the notes are cached. The fingering is quick, and depends on the tuning
and the capo, and the bars on a beat grid the user may have corrected since.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import threading
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

from app.pipeline.bass_tab import _beat_of, bar_lines, load_beat_grid

log = logging.getLogger("stemdeck.guitartab")

CACHE_VERSION = 3
CACHE_NAME = "guitar-notes.json"
TIMEOUT_SEC = 30 * 60

MAX_FRET = 22
MAX_CAPO = 9

# id: (name, open strings as MIDI pitches, highest string first like the bass's)
TUNINGS: dict[str, tuple[str, tuple[int, ...]]] = {
    "standard": ("Standard (E A D G B E)", (64, 59, 55, 50, 45, 40)),
    "eb": ("Half step down (Eb)", (63, 58, 54, 49, 44, 39)),
    "d": ("Whole step down (D)", (62, 57, 53, 48, 43, 38)),
    "dropd": ("Drop D (D A D G B E)", (64, 59, 55, 50, 45, 38)),
    "dropcs": ("Drop C# (C# G# C# F# A# D#)", (63, 58, 54, 49, 44, 37)),
    "dropc": ("Drop C (C G C F A D)", (62, 57, 53, 48, 43, 36)),
    "dadgad": ("DADGAD", (62, 57, 55, 50, 45, 38)),
    "openg": ("Open G (D G D G B D)", (62, 59, 55, 50, 43, 38)),
    "opend": ("Open D (D A D F# A D)", (62, 57, 54, 50, 45, 38)),
    "opene": ("Open E (E B E G# B E)", (64, 59, 56, 52, 47, 40)),
    "opena": ("Open A (E A E A C# E)", (64, 61, 57, 52, 45, 40)),
    "openc": ("Open C (C G C G C E)", (64, 60, 55, 48, 43, 36)),
    "dropdd": ("Double drop D (D A D G B D)", (62, 59, 55, 50, 45, 38)),
    "seven": ("7-string (B E A D G B E)", (64, 59, 55, 50, 45, 40, 35)),
}

# A tuning typed in by the user: "custom:D G D G B D", lowest string first.
CUSTOM = "custom:"
_LETTERS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}

# Onsets this close together are one strum.
STRUM_SEC = 0.05
MIN_NOTE_SEC = 0.045
# A quiet note this far above a louder one struck with it is that note's
# overtone, not a finger.
OVERTONES = (12, 19, 24)
# Strummed, a string an octave up is usually a finger too, and often quieter.
OVERTONE_RATIO = {"picked": 0.6, "strummed": 0.4}
STYLES = tuple(OVERTONE_RATIO)

FINGERS = 4
# Letting an open string ring under a hand high up the neck costs next to nothing.
OPEN_UP_THE_NECK = 0.05

_lock = threading.Lock()


class EngineUnavailable(RuntimeError):
    """The note engine cannot run on this machine."""


def tuning_for(tuning: str) -> tuple[str, tuple[int, ...]]:
    """(name, open strings, highest first) for a preset's id or a custom
    tuning. Raises ValueError, in words for the user, for anything else.

    A custom tuning is note names only. Each string is taken at the octave
    nearest to where it sits in standard tuning, which is where its gauge
    leaves it.
    """
    if tuning in TUNINGS:
        return TUNINGS[tuning]
    if not tuning.startswith(CUSTOM):
        raise ValueError("unknown tuning")
    names = re.findall(r"[A-G][#b]?", tuning[len(CUSTOM) :])
    if len(names) != 6 or "".join(names) != tuning[len(CUSTOM) :].replace(" ", ""):
        raise ValueError("a tuning is six notes, lowest string first, such as D G D G B D")
    pitches = []
    for name, usual in zip(names, reversed(TUNINGS["standard"][1]), strict=True):
        note = _LETTERS[name[0]] + {"#": 1, "b": -1}.get(name[1:], 0)
        # -6..+5 semitones from the string's usual pitch.
        pitches.append(usual + (note - usual + 6) % 12 - 6)
    if any(b <= a for a, b in pairwise(pitches)):
        raise ValueError("each string has to be higher than the one before it")
    return f"Custom ({' '.join(names)})", tuple(reversed(pitches))


# ── notes ────────────────────────────────────────────────────────────────────


def _transcribe(stem: Path) -> dict:
    from app.pipeline.guitar_worker import ENGINE_MISSING

    out = stem.with_name(f".{CACHE_NAME}.part")
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "app.pipeline.guitar_worker", str(stem), str(out)],
            capture_output=True,
            timeout=TIMEOUT_SEC,
            cwd=Path(__file__).resolve().parents[2],
        )
        if proc.returncode == ENGINE_MISSING:
            raise EngineUnavailable(proc.stderr.decode("utf-8", "replace")[-300:])
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", "replace")[-2000:])
        return json.loads(out.read_text())
    finally:
        out.unlink(missing_ok=True)


def _cached(cache: Path) -> dict | None:
    try:
        data = json.loads(cache.read_text())
        if data["version"] != CACHE_VERSION:
            return None
        return {key: data["notes"][key] for key in (*STYLES, "cents")}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _notes_for(job_dir: Path, refresh: bool) -> dict:
    """The notes of the stem in each of STYLES, and the recording's "cents"."""
    stem = job_dir / "stems" / "guitar.wav"
    cache = job_dir / "stems" / CACHE_NAME
    if not stem.is_file():
        raise FileNotFoundError(stem)
    notes = None if refresh else _cached(cache)
    if notes is not None:
        return notes
    # One at a time: a second request for the same song finds the cache.
    with _lock:
        notes = None if refresh else _cached(cache)
        if notes is None:
            notes = _transcribe(stem)
            try:
                cache.write_text(json.dumps({"version": CACHE_VERSION, "notes": notes}))
            except OSError as exc:  # a read-only library is not a reason to fail
                log.warning("guitar-tab: could not cache %s (%s)", cache, exc)
    return notes


def _strums(notes: list[list[float]], style: str = "picked") -> list[dict]:
    """Notes struck together, as one event: {"t", "notes"}, lowest pitch first."""
    events: list[dict] = []
    for n in sorted(notes, key=lambda n: n[0]):
        if n[1] - n[0] < MIN_NOTE_SEC:
            continue
        if not events or n[0] - events[-1]["t"] > STRUM_SEC:
            events.append({"t": n[0], "notes": []})
        events[-1]["notes"].append(n)
    for ev in events:
        by_pitch: dict[int, list[float]] = {}
        for n in ev["notes"]:
            if n[2] not in by_pitch or n[3] > by_pitch[n[2]][3]:
                by_pitch[n[2]] = n
        ev["notes"] = [
            n
            for p, n in sorted(by_pitch.items())
            if not any(
                p - up in by_pitch and n[3] < OVERTONE_RATIO[style] * by_pitch[p - up][3]
                for up in OVERTONES
            )
        ]
    return events


# ── fingering ────────────────────────────────────────────────────────────────
#
# Strings are counted from the lowest here (a chord is built from its bass note
# up) and turned round on the way out. A shape is ((string, fret), ...).

Shape = tuple[tuple[int, int], ...]


def _reach(pos: int) -> int:
    """Frets past the first finger the hand covers: the frets narrow up the neck."""
    return 4 if pos >= 7 else 3


def _fingers(shape: Shape) -> int:
    """Fingers a shape takes. Its lowest fret is one barre, unless an open
    string has to ring in the middle of it."""
    fretted = [s for s in shape if s[1]]
    if not fretted:
        return 0
    low = min(f for _, f in fretted)
    barre = [s for s, f in fretted if f == low]
    if any(f == 0 and min(barre) < s < max(barre) for s, f in shape):
        return len(fretted)
    return len(fretted) - len(barre) + 1


@lru_cache(maxsize=4096)
def _shapes(pitches: tuple[int, ...], strings: tuple[int, ...], frets: int) -> tuple[Shape, ...]:
    """Every way one hand can hold `pitches` (rising), one to a string.

    Fretted notes go up the strings as they go up in pitch. An open string can
    be out of that order: letting one ring above or below a note fretted high up
    the neck is what open tunings are for.
    """
    out: list[Shape] = []

    def crossed(shape: Shape, s: int) -> bool:
        return any(f and t > s for t, f in shape)

    def place(i: int, shape: Shape, used: int, low: int, high: int) -> None:
        if i == len(pitches):
            if high == 0 or (high - low <= _reach(low) and _fingers(shape) <= FINGERS):
                out.append(shape)
            return
        for s, opened in enumerate(strings):
            fret = pitches[i] - opened
            if used >> s & 1 or not 0 <= fret <= frets:
                continue
            if fret and crossed(shape, s):
                continue
            lo, hi = (min(low, fret), max(high, fret)) if fret else (low, high)
            if hi and hi - lo > 4:
                continue
            place(i + 1, (*shape, (s, fret)), used | 1 << s, lo, hi)

    place(0, (), 0, 99, 0)
    return tuple(out)


def _playable(notes: list, strings: list[int], frets: int) -> tuple[list, tuple[Shape, ...]]:
    """The notes of a chord one hand can hold. The quietest go first, the bass
    note last."""
    notes = list(notes)
    while notes:
        if len(notes) <= len(strings):
            shapes = _shapes(tuple(n[2] for n in notes), tuple(strings), frets)
            if shapes:
                return notes, shapes
        quiet = min(range(1, len(notes)), key=lambda i: notes[i][3]) if len(notes) > 1 else 0
        notes.pop(quiet)
    return [], ()


def _states(shapes: tuple[Shape, ...]) -> list[tuple[Shape, int | None, float]]:
    """(shape, where the hand is, its own cost) for each place the hand can be."""
    out: list[tuple[Shape, int | None, float]] = []
    for shape in shapes:
        fretted = [f for _, f in shape if f]
        if not fretted:
            out.append((shape, None, 0.0))
            continue
        low, high = min(fretted), max(fretted)
        opens = len(shape) - len(fretted)
        still = 0.25 * (high - low) + 0.15 * _fingers(shape)
        for pos in range(max(1, high - 4), low + 1):
            if high - pos <= _reach(pos):
                out.append(
                    (
                        shape,
                        pos,
                        still + 0.08 * pos + (OPEN_UP_THE_NECK * opens if pos > 5 else 0.0),
                    )
                )
    return out


def finger(events: list[dict], strings: list[int], frets: int) -> tuple[list[dict], int]:
    """Place the whole part at once (Viterbi): ([{"t", "notes", "shape"}], notes
    that could not be played).

    As for the bass, moving the hand is what costs, less across a rest. Playing
    over a string that is still ringing costs a little, which is what spreads an
    arpeggio over the strings of its chord.
    """
    dropped = 0
    steps = []
    for ev in events:
        notes, shapes = _playable(ev["notes"], strings, frets)
        dropped += len(ev["notes"]) - len(notes)
        if notes:
            steps.append((ev["t"], notes, _states(shapes)))
    if not steps:
        return [], dropped

    # Per state: (total cost, where the hand was left, back pointer).
    table = [[(own, pos, -1) for _shape, pos, own in steps[0][2]]]
    for (_, before, prev), (t, _, states) in pairwise(steps):
        ease = 0.4 if t - max(n[1] for n in before) > 0.8 else 1.0
        ringing = [
            {s: f for (s, f), n in zip(shape, before, strict=True) if n[1] >= t + 0.12}
            for shape, _pos, _own in prev
        ]
        was = table[-1]
        row = []
        for shape, pos, own in states:
            best = (float("inf"), pos, -1)
            for i, (total, hand, _) in enumerate(was):
                cost = total + own
                if cost >= best[0]:
                    continue
                if pos is not None and hand is not None and pos != hand:
                    cost += ease * (0.4 + abs(pos - hand))
                ring = ringing[i]
                if ring:
                    cost += 0.5 * sum(1 for s, f in shape if ring.get(s, f) != f)
                if cost < best[0]:
                    best = (cost, hand if pos is None else pos, i)
            row.append(best)
        table.append(row)

    out = []
    at = min(range(len(table[-1])), key=lambda i: table[-1][i][0])
    for (t, notes, states), row in zip(reversed(steps), reversed(table), strict=True):
        out.append({"t": t, "notes": notes, "shape": states[at][0]})
        at = row[at][2]
    out.reverse()
    return out, dropped


# ── beat one ──

# How much of the judgement is on the first half of each beat, and how far
# ahead of the next best a beat has to be. Below that nothing is said.
FIRST_HALF = 0.65
CLEAR_LEAD = 1.15
MIN_BEATS = 32


def first_downbeat(notes: list[list[float]], beats: list[float]) -> int | None:
    """Which of the first four beats starts a bar, or None when it is not clear.

    Chords change on beat one more than anywhere else, so this measures how much
    the harmony moves at each beat and takes the beat of four where it moves
    most. Many songs bring the chord in an eighth early, which makes the beat
    before look like the change: the first half of each beat, where that chord
    has not arrived yet, is weighed on its own for that. Assumes 4/4.
    """
    import numpy as np

    if len(beats) < MIN_BEATS or not notes:
        return None
    grid = np.asarray(beats, float)

    def movement(part: float):
        chroma = np.zeros((len(grid) - 1, 12))
        for start, end, pitch, strength in notes:
            first = max(0, int(np.searchsorted(grid, start + 0.03)) - 1)
            for i in range(first, min(len(chroma), int(np.searchsorted(grid, end)))):
                until = grid[i] + part * (grid[i + 1] - grid[i])
                chroma[i, int(pitch) % 12] += strength * max(
                    0, min(end, until) - max(start, grid[i])
                )
        size = np.linalg.norm(chroma, axis=1)
        heard = (size[1:] > 0) & (size[:-1] > 0)
        same = (chroma[1:] * chroma[:-1]).sum(1) / np.maximum(1e-9, size[1:] * size[:-1])
        found = np.zeros(4)
        for q in range(4):
            here = heard & ((np.arange(1, len(grid) - 1)) % 4 == q)
            if here.sum() < MIN_BEATS // 8:
                return None
            found[q] = (1 - same[here]).mean()
        return found

    halves, whole = movement(0.45), movement(1.0)
    if halves is None or whole is None:
        return None
    score = FIRST_HALF * halves + (1 - FIRST_HALF) * whole
    best, second = np.argsort(-score)[:2]
    return int(best) if score[best] > CLEAR_LEAD * score[second] and score[best] > 0.02 else None


# ── entry point ──────────────────────────────────────────────────────────────

_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def string_names(tuning: tuple[int, ...]) -> list[str]:
    """Highest first; written lower case when the lowest string shares its name."""
    names = [_NAMES[p % 12] for p in tuning]
    if names[0] == names[-1]:
        names[0] = names[0].lower()
    return names


def arrange(
    raw: list[list[float]],
    beats: list[float],
    bars: list[dict],
    *,
    tuning: str = "standard",
    capo: int = 0,
    style: str = "picked",
) -> dict:
    """Detected notes -> the payload bass_tab() answers with, plus what the
    guitar view needs (tuning choices, and how many notes did not fit)."""
    name, opened = tuning_for(tuning)
    strings = [p + capo for p in reversed(opened)]
    frets = MAX_FRET - capo
    top = strings[-1] + frets
    fits = [n for n in raw if strings[0] <= n[2] <= top]
    placed, dropped = finger(_strums(fits, style), strings, frets)

    notes: list[dict] = []
    # A string stops ringing when it is played again.
    last: dict[int, dict] = {}
    for ev in placed:
        t = ev["t"]
        for (s, fret), n in zip(ev["shape"], ev["notes"], strict=True):
            before = last.get(s)
            if before and before["t"] + before["d"] > t:
                before["d"] = round(t - before["t"], 4)
            note = {
                "t": round(t, 4),
                "d": round(max(MIN_NOTE_SEC, n[1] - t), 4),
                "midi": int(n[2]),
                "string": len(strings) - 1 - s,
                "fret": fret,
                "beat": round(_beat_of(t, beats), 4),
            }
            last[s] = note
            notes.append(note)

    label = f"{len(strings)}-string guitar, {name}"
    if capo:
        label += f", capo {capo} (frets counted from the capo)"
    return {
        "version": CACHE_VERSION,
        "instrument": "guitar",
        "label": label,
        "duration": round(max((n[1] for n in raw), default=0.0), 3),
        "tuning": string_names(opened),
        "tuningMidi": [p + capo for p in opened],
        "tuningId": tuning,
        "tunings": [{"id": k, "name": v[0]} for k, v in TUNINGS.items()],
        "capo": capo,
        "style": style,
        "maxCapo": MAX_CAPO,
        "maxFret": frets,
        "tooLow": sum(1 for n in raw if n[2] < strings[0]),
        "unplayable": dropped,
        "beats": [round(b, 4) for b in beats],
        "bars": [{"t": round(b["t"], 4), "beat": b["beat"], "beats": b["beats"]} for b in bars],
        "notes": notes,
    }


def guitar_tab(
    job_dir: Path,
    *,
    refresh: bool = False,
    tuning: str = "standard",
    capo: int = 0,
    style: str = "picked",
) -> dict:
    """The guitar part of a job as tab, from cached notes when there are some."""
    import soundfile as sf

    both = _notes_for(job_dir, refresh)
    raw = both[style]
    beats, bars = load_beat_grid(job_dir)
    # Detection often finds the beats and not the bars. A grid with bars, found
    # or set by the user, is always taken as it is.
    guessed = None if bars else first_downbeat(both["picked"], beats)
    if guessed is not None:
        bars = [{"beat": guessed, "beats_per_bar": 4}]
    data = arrange(raw, beats, bar_lines(beats, bars), tuning=tuning, capo=capo, style=style)
    data["duration"] = round(sf.info(str(job_dir / "stems" / "guitar.wav")).duration, 3)
    data["barsGuessed"] = guessed is not None
    data["cents"] = both["cents"]
    return data

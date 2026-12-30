"""The parts of bass transcription that do not need audio: fingering, bars, tab."""

from __future__ import annotations

import json

import pytest

from app.pipeline import bass_tab


def _notes(*pitches: int) -> list[dict]:
    return [{"midi": p, "t": i * 0.5, "end": i * 0.5 + 0.4} for i, p in enumerate(pitches)]


def test_fingering_keeps_the_hand_in_one_place_across_a_phrase():
    # A rising line the hand can play without moving. Note-by-note "lowest
    # string wins" would send it to the 12th fret of the E string and back.
    notes = _notes(40, 42, 43, 45, 47, 45, 43, 42)
    bass_tab._fingering(notes)
    fretted = [n["fret"] for n in notes if n["fret"]]
    assert max(fretted) - min(fretted) <= 5, f"the hand wandered: {notes}"
    assert max(fretted) <= 9


def test_open_strings_are_preferred_when_the_hand_is_already_there():
    notes = _notes(28, 33, 38, 43)  # the four open strings
    bass_tab._fingering(notes)
    assert [n["fret"] for n in notes] == [0, 0, 0, 0]


def test_a_note_below_the_low_e_is_still_playable_somewhere():
    notes = _notes(20)
    bass_tab._fingering(notes)
    assert notes[0]["fret"] >= 0 and notes[0]["string"] in range(4)


def test_short_notes_and_tracker_gaps_are_cleaned_up():
    raw = [
        {"midi": 33, "t": 0.0, "end": 0.20},
        {"midi": 33, "t": 0.22, "end": 0.40},  # same pitch, tiny gap -> one note
        {"midi": 45, "t": 0.41, "end": 0.42},  # far too short to be a note
    ]
    out = bass_tab._clean(raw)
    assert len(out) == 1
    assert out[0]["end"] == pytest.approx(0.40)


def test_an_isolated_octave_jump_is_treated_as_a_tracker_error():
    raw = [
        {"midi": 33, "t": 0.0, "end": 0.3},
        {"midi": 45, "t": 0.3, "end": 0.4},  # an octave up and straight back
        {"midi": 33, "t": 0.4, "end": 0.7},
    ]
    out = bass_tab._clean(raw)
    assert [n["midi"] for n in out] == [33, 33, 33]


def test_onsets_split_a_repeated_note_the_pitch_track_heard_as_one():
    held = [{"midi": 33, "t": 0.0, "end": 1.0}]
    out = bass_tab._split_at_onsets(held, [0.0, 0.25, 0.5, 0.75])
    assert len(out) == 4
    assert [round(n["t"], 2) for n in out] == [0.0, 0.25, 0.5, 0.75]
    assert all(n["midi"] == 33 for n in out)


def test_bar_lines_follow_the_meter_changes_in_the_grid():
    beats = [i * 0.5 for i in range(12)]
    bars = [{"beat": 0, "beats_per_bar": 4}, {"beat": 8, "beats_per_bar": 2}]
    out = bass_tab.bar_lines(beats, bars)
    assert [b["beat"] for b in out] == [0, 4, 8, 10]
    assert [b["beats"] for b in out] == [4, 4, 2, 2]


def test_a_first_bar_that_starts_late_moves_every_bar_line():
    beats = [i * 0.5 for i in range(12)]
    out = bass_tab.bar_lines(beats, [{"beat": 1, "beats_per_bar": 4}])
    assert [(b["beat"], b["beats"]) for b in out] == [(0, 1), (1, 4), (5, 4), (9, 4)]


def test_the_grid_the_user_corrected_wins_over_the_detected_one(tmp_path):
    stems = tmp_path / "stems"
    stems.mkdir()
    (stems / "beats.json").write_text(json.dumps({"beats": [1.0, 2.0], "bars": []}))
    (tmp_path / "beats.user.json").write_text(json.dumps({"beats": [0.5, 1.0], "bars": []}))
    beats, _ = bass_tab.load_beat_grid(tmp_path)
    assert beats == [0.5, 1.0]


def test_ascii_tab_bars_the_line_and_keeps_every_cell_two_characters():
    data = {
        "duration": 4.0,
        "tuning": ["G", "D", "A", "E"],
        "bars": [{"t": 0.0, "beat": 0, "beats": 4}, {"t": 2.0, "beat": 4, "beats": 4}],
        "notes": [
            {"t": 0.0, "d": 0.4, "midi": 28, "string": 3, "fret": 0},
            {"t": 2.0, "d": 0.4, "midi": 55, "string": 0, "fret": 12},
        ],
    }
    text = bass_tab.tab_text(data, title="Test")
    staff = [ln for ln in text.split("\n") if ln.startswith(("G|", "D|", "A|", "E|"))]
    assert len(staff) == 4, text
    # 2 bars x 16 cells x 2 chars, plus the string letter and three bar pipes.
    assert len({len(ln) for ln in staff}) == 1
    assert "12" in staff[0]
    assert staff[3].startswith("E|0-")


def test_a_downbeat_heard_early_is_printed_in_the_bar_it_starts():
    data = {
        "duration": 4.0,
        "bars": [{"t": 0.0, "beat": 0, "beats": 4}, {"t": 2.0, "beat": 4, "beats": 4}],
        "notes": [{"t": 1.99, "d": 0.4, "midi": 31, "string": 3, "fret": 3}],
    }
    staff = [ln for ln in bass_tab.tab_text(data).split("\n") if ln.startswith("E|")]
    first, second = staff[0].split("|")[1:3]
    assert set(first) == {"-"}
    assert second.startswith("3-")


def test_a_stem_with_no_bass_line_says_so_rather_than_printing_empty_staves():
    text = bass_tab.tab_text({"notes": [], "bars": []}, title="Silence")
    assert "no bass line detected" in text

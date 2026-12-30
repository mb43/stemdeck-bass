"""The parts of guitar transcription that do not need audio: chords and fingering."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from app.pipeline import bass_tab, guitar_tab, guitar_worker

STANDARD = [40, 45, 50, 55, 59, 64]


def _chord(*pitches: int, t: float = 0.0) -> list[list[float]]:
    return [[t + i * 0.006, t + 0.4, p, 0.8] for i, p in enumerate(pitches)]


def _line(*pitches: int) -> list[list[float]]:
    return [[i * 0.25, i * 0.25 + 0.2, p, 0.8] for i, p in enumerate(pitches)]


def _diagram(pitches: tuple[int, ...]) -> str:
    placed, _ = guitar_tab.finger(guitar_tab._strums(_chord(*pitches)), STANDARD, 22)
    frets = dict(placed[0]["shape"])
    return " ".join(str(frets.get(s, "x")) for s in range(6))


@pytest.mark.parametrize(
    ("pitches", "want"),
    [
        ((40, 47, 52, 56, 59, 64), "0 2 2 1 0 0"),  # E
        ((45, 52, 57, 60, 64), "x 0 2 2 1 0"),  # Am
        ((48, 52, 55, 60, 64), "x 3 2 0 1 0"),  # C
        ((43, 47, 50, 55, 59, 67), "3 2 0 0 0 3"),  # G
        ((50, 57, 62, 66), "x x 0 2 3 2"),  # D
        ((41, 48, 53, 57, 60, 65), "1 3 3 2 1 1"),  # F, barred
        ((47, 54, 59, 62, 66), "x 2 4 4 3 2"),  # Bm, barred
    ],
)
def test_common_chords_come_out_as_the_shapes_players_use(pitches, want):
    assert _diagram(pitches) == want


def test_a_scale_stays_in_one_position():
    line = _line(57, 60, 62, 64, 67, 69, 72, 74, 76, 79, 81)
    placed, _ = guitar_tab.finger(guitar_tab._strums(line), STANDARD, 22)
    frets = [f for ev in placed for _, f in ev["shape"] if f]
    assert max(frets) - min(frets) <= 5


def test_every_fingering_sounds_the_right_notes_one_to_a_string():
    rng = random.Random(7)
    notes = [
        [i * 0.25, i * 0.25 + 0.2, rng.randint(40, 80), rng.uniform(0.3, 1)]
        for i in range(400)
        for _ in range(rng.randint(1, 6))
    ]
    events = guitar_tab._strums(notes)
    pitches = {ev["t"]: {n[2] for n in ev["notes"]} for ev in events}
    placed, dropped = guitar_tab.finger(events, STANDARD, 22)
    for ev in placed:
        assert len({s for s, _ in ev["shape"]}) == len(ev["shape"])
        for (s, fret), n in zip(ev["shape"], ev["notes"], strict=True):
            assert STANDARD[s] + fret == n[2] and n[2] in pitches[ev["t"]]
            assert 0 <= fret <= 22
    assert sum(len(ev["shape"]) for ev in placed) + dropped == sum(map(len, pitches.values()))


def test_an_impossible_chord_keeps_its_bass_note():
    placed, dropped = guitar_tab.finger(
        guitar_tab._strums(_chord(40, 41, 42, 43, 44)), STANDARD, 22
    )
    assert placed[0]["notes"][0][2] == 40
    assert dropped


def test_quiet_overtones_go_and_real_octaves_stay():
    quiet = [[0.0, 0.5, 40, 0.8], [0.0, 0.5, 52, 0.2]]
    real = [[0.0, 0.5, 40, 0.8], [0.0, 0.5, 52, 0.7]]
    assert len(guitar_tab._strums(quiet)[0]["notes"]) == 1
    assert len(guitar_tab._strums(real)[0]["notes"]) == 2


def test_the_payload_is_the_shape_the_bass_view_already_draws():
    beats = [i * 0.5 for i in range(9)]
    bars = bass_tab.bar_lines(beats, [])
    data = guitar_tab.arrange(_chord(40, 47, 52, 56, 59, 64), beats, bars)
    assert set(data["notes"][0]) == {"t", "d", "midi", "string", "fret", "beat"}
    assert data["tuning"] == ["e", "B", "G", "D", "A", "E"]
    for n in data["notes"]:
        assert data["tuningMidi"][n["string"]] + n["fret"] == n["midi"]


def test_capo_and_tuning_move_the_frets():
    fsharp = _chord(42, 49, 54, 58, 61, 66)
    capo = guitar_tab.arrange(fsharp, [], [], capo=2)
    assert sorted((n["string"], n["fret"]) for n in capo["notes"]) == [
        (0, 0), (1, 0), (2, 1), (3, 2), (4, 2), (5, 0),
    ]  # fmt: skip
    low = _line(38, 40)
    assert guitar_tab.arrange(low, [], [])["tooLow"] == 1
    assert guitar_tab.arrange(low, [], [], tuning="dropd")["tooLow"] == 0


def test_a_typed_tuning_lands_on_the_octaves_players_use():
    typed = {"openg": "D G D G B D", "openc": "C G C G C E", "opena": "E A E A C# E",
             "dadgad": "DADGAD", "eb": "Eb Ab Db Gb Bb Eb"}  # fmt: skip
    for preset, notes in typed.items():
        assert guitar_tab.tuning_for(f"custom:{notes}")[1] == guitar_tab.TUNINGS[preset][1]


@pytest.mark.parametrize("bad", ["nope", "custom:", "custom:D G D", "custom:H G D G B D"])
def test_a_tuning_that_is_not_one_is_refused(bad):
    with pytest.raises(ValueError):
        guitar_tab.tuning_for(bad)


def test_an_open_tuning_plays_its_chord_on_open_strings():
    data = guitar_tab.arrange(_chord(38, 43, 50, 55, 59, 62), [], [], tuning="custom:D G D G B D")
    assert [n["fret"] for n in data["notes"]] == [0] * 6
    assert "Custom (D G D G B D)" in data["label"]


def test_open_strings_ring_around_a_note_fretted_up_the_neck():
    # Open D: the ninth fret of the third string under two open ones, so the
    # fretted note is the highest sounding though its string is not.
    strings = list(reversed(guitar_tab.TUNINGS["opend"][1]))
    chord = _chord(*sorted((strings[2], strings[3] + 9, strings[4], strings[5])))
    placed, dropped = guitar_tab.finger(guitar_tab._strums(chord), strings, 22)
    assert dropped == 0
    assert dict(placed[0]["shape"]) == {2: 0, 3: 9, 4: 0, 5: 0}


def test_fretted_notes_never_cross():
    for shape in guitar_tab._shapes((52, 57, 64), tuple(STANDARD), 22):
        frets = [f for _, f in sorted(shape)]
        sounding = [STANDARD[s] + f for (s, _), f in zip(sorted(shape), frets, strict=True) if f]
        assert sounding == sorted(sounding)


def test_a_string_stops_ringing_when_it_is_played_again():
    data = guitar_tab.arrange([[0.0, 3.0, 40, 0.8], [1.0, 2.0, 41, 0.8]], [], [])
    assert data["notes"][0]["d"] == pytest.approx(1.0)


def test_text_tab_lines_up_with_six_strings_and_high_frets():
    beats = [i * 0.5 for i in range(9)]
    notes = _chord(40, 47, 52) + _chord(76, 81, t=1.0)
    data = guitar_tab.arrange(notes, beats, bass_tab.bar_lines(beats, []), tuning="eb")
    text = bass_tab.tab_text(data, title="Test")
    staff = [ln for ln in text.split("\n") if "|-" in ln or "|0" in ln or "|1" in ln]
    assert len({len(ln) for ln in staff}) == 1, text
    assert "6-string guitar" in text and "separated guitar stem" in text


def test_notes_are_transcribed_once_and_reused(tmp_path: Path, monkeypatch):
    stems = tmp_path / "stems"
    stems.mkdir()
    (stems / "guitar.wav").write_bytes(b"x")
    calls = []
    monkeypatch.setattr(
        guitar_tab,
        "_transcribe",
        lambda p: calls.append(p) or {"picked": _line(40, 43), "strummed": [], "cents": 0},
    )
    first = guitar_tab._notes_for(tmp_path, False)
    assert guitar_tab._notes_for(tmp_path, False) == json.loads(json.dumps(first))
    assert len(calls) == 1
    guitar_tab._notes_for(tmp_path, True)
    assert len(calls) == 2


def test_no_guitar_stem_is_said_as_such(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        guitar_tab._notes_for(tmp_path, False)


def test_the_engine_hears_a_chord_and_a_line(tmp_path: Path):
    """The one test that runs the model, on plucked tones: a few seconds."""
    pytest.importorskip("onnxruntime")
    import numpy as np
    import soundfile as sf

    rate = 22050
    played = [(0.5, p) for p in (45, 52, 57, 60, 64)] + [(1.5, 69), (2.0, 72), (2.5, 67)]
    audio = np.zeros(rate * 4)
    for start, pitch in played:
        t = np.arange(int(rate * 0.45)) / rate
        hz = 440 * 2 ** ((pitch - 69) / 12)
        tone = sum(np.sin(2 * np.pi * k * hz * t) / k**1.5 for k in range(1, 7))
        at = int(start * rate)
        audio[at : at + len(t)] += tone * np.exp(-4 * t) * np.minimum(1, t * 400)
    (tmp_path / "stems").mkdir()
    sf.write(tmp_path / "stems" / "guitar.wav", audio / np.abs(audio).max() * 0.7, rate)

    data = guitar_tab.guitar_tab(tmp_path)
    heard = {(round(n["t"] * 2) / 2, n["midi"]) for n in data["notes"]}
    assert len(heard & set(played)) >= len(played) - 1, heard
    assert data["duration"] == pytest.approx(4.0)


def _strummed_song(starts_on: int, early: float = 0.0) -> tuple[list, list]:
    """Eighths on four chords, a bar each, the chord arriving `early` beats early."""
    beats = [i * 0.5 for i in range(65)]
    chords = [(43, 47, 50, 55), (40, 47, 52, 55), (48, 52, 55, 60), (50, 57, 62, 66)]
    notes = []
    for eighth in range(128):
        bar = int((eighth / 2 - starts_on + early) // 4)
        t = eighth * 0.25
        notes += [[t, t + 0.22, p, 0.8] for p in chords[bar % 4]]
    return notes, beats


@pytest.mark.parametrize("starts_on", [0, 1, 2, 3])
@pytest.mark.parametrize("early", [0.0, 0.5])
def test_beat_one_is_where_the_chords_change(starts_on, early):
    assert guitar_tab.first_downbeat(*_strummed_song(starts_on, early)) == starts_on


def test_beat_one_is_not_guessed_without_a_chord_change():
    notes, beats = _strummed_song(0)
    one_chord = [[a, b, (43, 47, 50, 55)[i % 4], v] for i, (a, b, _, v) in enumerate(notes)]
    assert guitar_tab.first_downbeat(one_chord, beats) is None
    assert guitar_tab.first_downbeat(notes, beats[:16]) is None


def test_halfway_between_two_keys_goes_to_the_one_with_open_strings():
    in_d = [[0, 1, p, 0.8] for p in (50, 57, 62, 66, 55, 59, 45, 52)]
    in_e_flat = [[a, b, p + 1, v] for a, b, p, v in in_d]
    assert guitar_worker.nearer_key(in_d, -50) == 0
    assert guitar_worker.nearer_key(in_e_flat, 50) == -1
    assert guitar_worker.nearer_key(in_e_flat, 20) == 0


@pytest.mark.parametrize("cents", [0, 50, -30])
def test_a_recording_off_concert_pitch_is_still_heard(tmp_path: Path, cents):
    pytest.importorskip("onnxruntime")
    import numpy as np
    import soundfile as sf

    rate = 22050
    chords = [(50, 57, 62, 66), (43, 50, 55, 59), (45, 52, 57, 61), (50, 57, 62, 66)]
    audio = np.zeros(rate * 9)
    for i, chord in enumerate(chords):
        for k in range(4):
            t = np.arange(int(rate * 0.5)) / rate
            hit = np.exp(-3 * t) * np.minimum(1, t * 300)
            tone = sum(
                np.sin(2 * np.pi * h * 440 * 2 ** ((p - 69) / 12 + cents / 1200) * t) / h**1.5
                for p in chord
                for h in range(1, 7)
            )
            at = int((0.3 + i * 2 + k * 0.5) * rate)
            audio[at : at + len(t)] += tone * hit
    (tmp_path / "stems").mkdir()
    sf.write(tmp_path / "stems" / "guitar.wav", audio / np.abs(audio).max() * 0.7, rate)

    data = guitar_tab.guitar_tab(tmp_path)
    # The model hears about as well anywhere within a fifth of a semitone.
    assert abs(data["cents"] - cents) <= 20
    want = {(i, p) for i, chord in enumerate(chords) for p in chord}
    heard = {(int((n["t"] - 0.2) // 2), n["midi"]) for n in data["notes"]}
    assert len(want & heard) >= 14


def test_fast_strumming_is_heard_stroke_by_stroke(tmp_path: Path):
    """Runs the model, on sixteenths at 105 BPM over a chord left ringing."""
    pytest.importorskip("onnxruntime")
    import numpy as np
    import soundfile as sf

    rate = 22050
    audio = np.zeros(rate * 5)
    step = 60 / 105 / 4
    strokes = [0.4 + i * step for i in range(24)]
    for i, start in enumerate(strokes):
        for k, pitch in enumerate((43, 50, 55, 59, 62)):
            t = np.arange(int(rate * step)) / rate
            hz = 440 * 2 ** ((pitch + (5 if i >= 12 else 0) - 69) / 12)
            tone = sum(np.sin(2 * np.pi * h * hz * t) / h**1.5 for h in range(1, 7))
            at = int((start + k * 0.004) * rate)
            audio[at : at + len(t)] += tone * np.exp(-2 * t) * np.minimum(1, t * 300)
    (tmp_path / "stems").mkdir()
    sf.write(tmp_path / "stems" / "guitar.wav", audio / np.abs(audio).max() * 0.7, rate)

    data = guitar_tab.guitar_tab(tmp_path, tuning="openg", style="strummed")
    heard = sorted({n["t"] for n in data["notes"]})
    found = sum(any(abs(h - s) < 0.05 for h in heard) for s in strokes)
    assert found >= 21, heard
    assert len(data["notes"]) >= 3 * found

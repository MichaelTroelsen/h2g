"""Thundercats' pitch on the player's own frames: `set_step_exact`, and the
three phase keys that need the room and the laps.

Task `thundercats-pitch-travel-by-record`. The song's pitch travelled 1.56x the
original's over three minutes and 1.44x over ten, with no change missed or
extra: the values were wrong.

* Voice 1's drums (`81 30 10 00 02 40 C0 03 80 F0 80 F5 ...` at `$F620`): the
  step `$F0EF -> $F5EF` sounded `$EA33 -> $F820` on the note grid, and a third
  of the notes start on their frame's last call, where each fall was heard a
  frame late.
* Voice 0's bit-$10 records alternate two notes on a cell that runs on over the
  loop; the wavetable was full of the blocks of records no pattern names, so
  two of four phase clones found no room, and one lap was written.
"""
import math
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import late_start, wave_program          # noqa: E402
from h2g.goatwriter.skydive import GT_FREQ_TABLE             # noqa: E402
from h2g.goatwriter.vibrato_rows import _vw_waits            # noqa: E402
from h2g.pass_fill import filled_track                       # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Thundercats.sid"
KEYS = {"phase_split_over_passes": True, "pitch_tie_phase": True,
        "pass_fill": True, "set_step_exact": True}
SECONDS = 420                       # voice 0's second lap begins at 246 s
LAG = 5                             # our trace behind the original's, frames
SPAN = range(20, SECONDS * 50 - 20)
CALLS = 3                           # play calls a frame

needs_tools = pytest.mark.skipif(
    not (pathlib.Path(fidelity.SIDDUMP).exists()
         and pathlib.Path(fidelity.GT2RELOC).exists()),
    reason="needs siddump (tools/siddump-rt) and gt2reloc")


def _pitches(trace):
    return [fidelity.register_timeline(v.freq_events, SECONDS * 50)
            for v in trace]


@pytest.fixture(scope="module")
def original():
    """The original's pitches, None where no waveform sounds."""
    trace = fidelity.run_siddump(CORPUS / NAME, SECONDS, 0, fidelity.SIDDUMP)
    waves = [fidelity.register_timeline(v.wf_events, SECONDS * 50)
             for v in trace]
    return [[p if w & 0xF0 else None for p, w in zip(pitch, wave)]
            for pitch, wave in zip(_pitches(trace), waves)]


def _off(original, tmp_path, **over):
    """The frames of each voice more than 50 cents off the original."""
    doc = fidelity.json.loads((REPO_ROOT / "presets.json").read_text())
    opts = dict(fidelity._preset_opts(doc, NAME), **KEYS, vibrato_rows=False)
    opts.update(over)
    sng, _ = fidelity.legalise_restarts(bytes(convert(
        str(CORPUS / NAME), log=lambda _line: None, **opts)))
    packed = fidelity.pack_sid(sng, tmp_path, fidelity.GT2RELOC, CALLS,
                               original=CORPUS / NAME)
    ours = _pitches(fidelity.run_siddump(packed, SECONDS, 0, fidelity.SIDDUMP,
                                         calls=CALLS))
    return [sum(a[f] is not None and
                abs(math.log2(max(a[f], 1) / max(b[f + LAG], 1))) > 1 / 24
                for f in SPAN) for a, b in zip(original, ours)]


@needs_corpus
@needs_tools
def test_the_song_stands_on_the_players_pitches(original, tmp_path):
    # Sounding frames over 50 cents off in seven minutes, by voice. Without
    # the four keys 3792, 2899, 1030; these are 870, 1897, 978.
    v0, v1, v2 = _off(original, tmp_path)
    assert v0 < 1100
    assert v1 < 1915
    assert v2 < 1000


@needs_corpus
@needs_tools
def test_the_clones_need_the_dead_blocks_rows(original, tmp_path,
                                              monkeypatch):
    from h2g.goatwriter import dead_blocks
    monkeypatch.setattr(dead_blocks, "dead_records", lambda *a, **k: ())
    v0, _v1, v2 = _off(original, tmp_path)
    assert v0 > 1300 and v2 > 1300          # 1364 and 1380


@needs_corpus
@needs_tools
def test_the_drums_need_the_late_openings(original, tmp_path, monkeypatch):
    import h2g.convert as module
    monkeypatch.setattr(module, "start_programs_late",
                        lambda blob, *a, **k: blob)
    assert _off(original, tmp_path)[1] > 1915               # 1931


def test_a_short_loop_fills_the_orderlist_only_where_every_lap_is_phased():
    track = [1, 2, 3, 0xFF, 0]
    assert filled_track(track, 11) == [1, 2, 3, 1, 2, 3, 0xFF, 3]
    assert filled_track(track, 11, laps=True) == (
        [1, 2, 3] * 3 + [0xFF, 6])


def test_a_set_and_its_neighbour_stand_on_the_players_pitches():
    # `80 F0 80 F5` on D#4, 1970 units of slides behind it: the player's
    # `$F0EF -> $F5EF`, the grid's `$EA33 -> $F820`.
    program = [("set", 0x80, 0xF0), ("set", 0x80, 0xF5), ("set", 0x80, 0x40)]
    speed = []
    note = wave_program._wave_set_note_byte(0xF0, {51: 1}, 0x5C0)
    rows = wave_program._set_pitch_rows(program, 0, note, {51: 1}, 0x5C0,
                                        speed, 3)
    assert GT_FREQ_TABLE[note - 0x80] == 0xEA33
    lo = (GT_FREQ_TABLE[51] - 0x5C0) & 0xFF
    assert rows == [(0xF1, 1), (0x80, 0x80)]
    assert speed == [divmod((0xF000 | lo) - 0xEA33, 256)]
    after = wave_program._wave_set_note_byte(0xF5, {51: 1}, 0x5C0)
    assert after != note
    assert wave_program._subsemitone_set_step(
        (0x80, 0xF0, note), 0x80, 0xF5, after, speed) is None
    assert wave_program._subsemitone_set_step(
        (0x80, 0xF0, note), 0x80, 0xF5, after, speed, True) == (0xF1, 2)
    assert speed[1] == (5, 0)
    # `80 F5 80 40` is no step under half a semitone.
    assert wave_program._set_pitch_rows(program, 1, after, {51: 1}, 0x5C0,
                                        speed, 3) is None


def test_one_call_a_frame_keeps_the_grid_note_and_the_players_step():
    # Pygmies_Revenge's drum at -S1: `$EA33`, then the player's own `$0500`.
    program = [("set", 0x80, 0xF0), ("set", 0x80, 0xF5), ("set", 0x80, 0x40)]
    note = wave_program._wave_set_note_byte(0xF0, {51: 1}, 0)
    speed = []
    assert wave_program._set_pitch_rows(program, 0, note, {51: 1}, 0,
                                        speed, 1) == [] and not speed
    after = wave_program._wave_set_note_byte(0xF5, {51: 1}, 0)
    assert wave_program._set_pitch_rows(program, 1, after, {51: 1}, 0,
                                        speed, 1) is None
    assert wave_program._subsemitone_set_step(
        (0x80, 0xF0, note), 0x80, 0xF5, after, speed, True) == (0xF1, 1)
    assert speed == [(5, 0)]


def test_a_slide_stands_on_its_pitch_from_its_first_call():
    speed = []
    byte, rows = wave_program._slide_pitch_rows({51: 7}, 0x200, speed)
    near = GT_FREQ_TABLE[byte - 0x80]
    (command, index), = rows
    left, right = speed[index - 1]
    step = (left << 8 | right) * (1 if command == 0xF1 else -1)
    assert near + step == GT_FREQ_TABLE[51] - 0x200
    # Two notes have two pitches, and one row says one.
    assert wave_program._slide_pitch_rows({51: 7, 49: 1}, 0x200, speed) is None


def test_the_late_opening_is_a_call_shorter_than_the_frame():
    # The first frame of `_first_frame_lead` at -S2, -S3 and -S5.
    for m, hold in (2, (0x11, 0x80)), (3, (0x01, 0x80)), (5, (0x03, 0x80)):
        rows = late_start.short_opening(
            [(0x11, 0), hold, (0x81, 0xC2), (0xFF, 0)], 1, m)
        assert rows[0] == (0x11, 0) and rows[-1] == (0xFF, 3)
        calls = 1 + sum(1 if left >= 0x10 else left + 1
                        for left, _r in rows[1:-1])
        assert calls == m - 1
    assert late_start.short_opening([(0x11, 0), (0x81, 0), (0xFF, 0)], 1,
                                    3) is None


def test_a_row_before_the_age_gate_keeps_its_command():
    # Rows of 8 calls at -S3, a gate that opens on frame 10 of the voice.
    waits = [_vw_waits(start, 8, 0, 3, 10) for start in range(0, 40, 8)]
    assert waits[0] is True and waits[-1] is None
    assert False in waits                   # the row the gate opens inside

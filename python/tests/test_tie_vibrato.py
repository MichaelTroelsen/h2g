"""A tied note's vibrato starts where the player's gate lets it
(`--tie-vibrato-delay`, h2g.goatwriter.tie_vibrato).

A tie (`CMD_TONEPORTA 00`) reloads the instrument's delay and holds the voice
off the instrument's vibrato until the first empty command behind the note, so
the count started a row late: 65 of 69 ties of Flash_Gordon swung 1 or 2 frames
after the original's, and Go_Go_Dash's on frame 7 where the original's gate had
been open since the note the tie continues.
"""
import inspect
import json
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fidelity  # noqa: E402
import presets  # noqa: E402
from corpus import CORPUS as SIDS, needs_corpus  # noqa: E402
from h2g.convert import _detect_tables, convert  # noqa: E402
from h2g.goatwriter import row_schedule as rs  # noqa: E402
from h2g.goatwriter import tie_vibrato as tv  # noqa: E402
from h2g.goatwriter.constants import (CMD_SETTEMPO,  # noqa: E402
                                      CMD_TONEPORTA, GT_FIRST_NOTE,
                                      GT_KEYOFF, GT_LAST_NOTE)
from h2g.instrument_drop import _RECORD_LEN  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402

_BUILT: dict = {}


def _build(name, **opts):
    """(blob, log, multiplier) under the shipped presets, the option stated."""
    key = (name, tuple(sorted(opts.items())))
    if key not in _BUILT:
        doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
        kw = dict(fidelity._preset_opts(doc, name), tie_vibrato_delay=False)
        kw.update(opts)
        lines: list = []
        blob = bytes(convert(str(SIDS / name), log=lines.append, **kw))
        _BUILT[key] = blob, lines, fidelity._preset_multiplier(doc, name)
    return _BUILT[key]


def _starts(blob, multiplier):
    """Each tie on a vibrating record over one pass of the start subtune:
    (the call its vibrato starts on, the first call it could, the record's
    speed index, calls since the last struck note, fetches since it), by a
    replay of gplay.c's delay count."""
    song = rs._RgSong(blob)
    recs = song.instr_at + 1
    vib = [tuple(blob[recs + k * _RECORD_LEN + rs._VIBRATO_AT:][:2])
           for k in range(blob[song.instr_at])]
    group = song.orders[:3]
    lap = max(rs._rg_lane(o, b, song.bodies, 1 << 16)[1] for o, b in group)
    lanes = [rs._rg_lane(o, b, song.bodies, lap)[0] for o, b in group]
    rows = [[song.bodies[p][r * 4:r * 4 + 4] for _e, p, r in lane]
            for lane in lanes]
    calls, tempo = [], 6 * multiplier
    for i in range(lap):
        for lane in rows:
            if lane[i][2] == CMD_SETTEMPO:
                assert 3 <= lane[i][3] < 0x80
                tempo = lane[i][3]
        calls.append(tempo)
    out = []
    for lane in rows:
        held, at, struck, fetches = 1, 0, None, 0
        for i, (note, ins, cmd, data) in enumerate(lane):
            held = ins or held
            is_note = GT_FIRST_NOTE <= note <= GT_LAST_NOTE
            fetches += is_note or note == GT_KEYOFF
            if is_note and cmd != CMD_TONEPORTA:
                struck, fetches = at, 0
            elif is_note and data == 0 and all(vib[held - 1]):
                got = _first_swing(lane, calls, i, vib[held - 1][1])
                if got and struck is not None:
                    out.append((*got, vib[held - 1][0], at - struck, fetches))
            at += calls[i]
    return out


def _first_swing(lane, calls, i, delay):
    at, first, instrument = calls[i], None, False
    for j in range(i + 1, len(lane)):
        note, _ins, cmd, _data = lane[j]
        if GT_FIRST_NOTE <= note <= GT_LAST_NOTE or note == GT_KEYOFF:
            return None
        instrument = instrument or cmd == 0     # tick 0 puts the voice on it
        for call in range(1, calls[j]):         # and runs no effect itself
            if instrument:
                first = first or at + call
                if delay <= 1:
                    return at + call, first
                delay -= 1
        at += calls[j]
    return None


def _tables(name):
    sid = load_sid(str(SIDS / name))
    return _detect_tables(sid, lambda _m: None, 0)


@needs_corpus
def test_the_count_starts_with_the_note_not_with_the_row_behind_it():
    # Flash_Gordon: the gate opens at a length, whatever its age, so the
    # update swings from frame 1 -- call 5 at -S4 -- and the row is 9 calls.
    off, _log, m = _build("Flash_Gordon.sid")
    on, log, _m = _build("Flash_Gordon.sid", tie_vibrato_delay=True)
    late = _starts(off, m)
    assert late and any(start > first for start, first, *_ in late)
    laid = _starts(on, m)
    assert len(laid) == len(late)
    assert all(start == max(first, m + 1) for start, first, *_ in laid)
    assert any("Tie vibrato delay" in line and " 0 kept" in line
               for line in log)


@needs_corpus
def test_a_tie_that_skips_the_start_keeps_the_age_and_the_records_delay():
    # Go_Go_Dash's start zeroes the age ($1391) and loads the record's delay;
    # a tie jumps past both, so what is left counts from the struck note.
    name = "Go_Go_Dash.sid"
    sid, det = _tables(name)
    assert det.vibrato_delay_offset is not None
    on, log, m = _build(name, tie_vibrato_delay=True)
    assert any("the gate counts on through a tie" in line for line in log)
    rows = _starts(on, m)
    gate = det.vibrato_gate.gate
    assert len({start - first for start, first, *_ in rows}) > 3
    for start, first, _speed, age, _fetches in rows:
        # Never before the gate opens, and never held back once every
        # delay a record of this player has is over.
        assert start >= max(first, gate * m + 1 - age)
        if age >= 0x40 * m:
            assert start == first


@needs_corpus
@pytest.mark.parametrize("name, keeps", [
    ("Go_Go_Dash.sid", True),           # BEQ +3 / JMP
    ("Pygmies_Revenge.sid", True),      # BNE
    ("ACE_II.sid", False),              # zeroed at the top of every fetch
    ("Pandora.sid", False),
    ("Flash_Gordon.sid", False),        # no counter: the note's length
])
def test_which_player_counts_on_through_a_tie(name, keeps):
    assert tv.tie_keeps_age(*_tables(name)) is keeps


@needs_corpus
def test_the_row_behind_a_tie_names_the_record_again():
    on, _log, _m = _build("Flash_Gordon.sid", tie_vibrato_delay=True)
    off, _log, _m = _build("Flash_Gordon.sid")
    a, b = rs._RgSong(off), rs._RgSong(on)
    records = off[a.instr_at]
    assert on[b.instr_at] > records
    clones = 0
    for x, y in zip(a.bodies, b.bodies):
        assert len(x) == len(y)
        for r in range(0, len(x), 4):
            assert x[r] == y[r] and x[r + 2:r + 4] == y[r + 2:r + 4]
            if y[r + 1] > records:
                assert y[r + 2:r + 4] == bytes((CMD_TONEPORTA, 0))
                assert 0 < y[r + 5] <= records
                clones += 1
    assert clones


@needs_corpus
def test_a_scheduled_song_keeps_its_bytes():
    # `row_schedule_gap` lays the delay itself (`row_schedule._tie_delays`).
    opts = dict(row_schedule=True, row_schedule_gap=True)
    assert (_build("ACE_II.sid", **opts)[0]
            == _build("ACE_II.sid", tie_vibrato_delay=True, **opts)[0])


def test_the_option_is_off_by_default_and_per_song():
    parameter = inspect.signature(convert).parameters["tie_vibrato_delay"]
    assert parameter.default is False
    assert "tie_vibrato_delay" in presets.EXCLUDED_FROM_ALWAYS

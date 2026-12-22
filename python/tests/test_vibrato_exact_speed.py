"""`vibrato_exact_speed`: the classic vibrato's step as an absolute speed per
pitch (task kentilla-held-rise-travel-surplus).

Kentilla's records 2 and 7 (byte $22: bound 4, shift 2; ADSR `$086A`, `$096F`)
move `u = semitone >> 2` on ten frames of every eleven. At -S10 that is u / 10
a call. A note-relative entry can only halve the semitone, so it gave u / 8,
and `CLASSIC_DEPTH_CMP_TRIM` bought the swing back from the period: at the note
whose semitone below is 375 the original swings 6489..6861 with 8.8 frames a
cycle, ours the same 372 with 7.3. The surplus was travel (46,000 of the
95,000 units outside voice 1's two held notes). Figures historical, v0.5.740 +
this change, -t 180 under presets: bend 1.16 -> 0.99, vib 1.04 -> 1.00; the
assertions are the mechanism.
"""
import inspect
import json
import pathlib
import sys

import pytest

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

import fidelity                                              # noqa: E402
import presets                                               # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter.rise_stair import _played_rows           # noqa: E402
from h2g.goatwriter.vibrato import _classic_vibrato_entry    # noqa: E402
from h2g.goatwriter.vibrato_speed import exact_speed         # noqa: E402

COMMANDO = PYTHON_ROOT.parent / "Commando.sid"
KENTILLA = CORPUS / "Kentilla.sid"
CMD_VIBRATO = 4
RECORDS = {(0x08, 0x6A), (0x09, 0x6F)}


def _calls():
    """Kentilla's `$22` half-period at -S10, O 10, 33-call rows."""
    entry = _classic_vibrato_entry(0x22, 10, 33, gate_skip=10)
    return (entry[0] & 0x7F) + 2


@pytest.mark.parametrize("interval", (187, 249, 375))
def test_the_speed_is_the_players_step_a_call(interval):
    calls = _calls()
    cmp_value, speed = exact_speed(interval, 0x22, calls, gate_skip=10)
    u = interval >> 2
    # the nearest integer to u / 10, tick 0 paid back
    assert abs(speed - u / 10 * 33 / 32) <= 0.6
    # the swing is the bound's four steps and the skipped frame's share
    assert abs((cmp_value + 2) * speed - 4.4 * u) <= speed / 2
    # and the period stays the original's to the integer's rounding
    assert abs((cmp_value + 2) / calls - 1) <= 0.5 / speed + 0.02


def test_a_step_below_one_or_a_bound_of_zero_has_no_entry():
    assert exact_speed(8, 0x22, 43) is None
    assert exact_speed(375, 0x02, 43) is None
    assert exact_speed(375, 0x22, 0) is None


def test_the_option_is_off_by_default_and_listed_per_song():
    assert inspect.signature(convert).parameters[
        "vibrato_exact_speed"].default is False
    assert "vibrato_exact_speed" in presets.EXCLUDED_FROM_ALWAYS


def test_commando_is_untouched():
    assert (convert(str(COMMANDO), log=lambda m: None,
                    vibrato_exact_speed=True)
            == convert(str(COMMANDO), log=lambda m: None))


def _kentilla(on):
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text())
    opts = dict(fidelity._preset_opts(doc, KENTILLA.name),
                vibrato_exact_speed=on)
    return songview.parse_sng(convert(str(KENTILLA), log=lambda m: None,
                                      **opts))


def _rows(song):
    """(voice, instrument, note row?, command, entry) of every row the vibrato
    records hold, while no other command sits on it."""
    out = []
    for voice, track in enumerate(song.tracks[:3]):
        named = current = 0
        for _v, _p, p, r, _t in _played_rows(track, len(song.patterns),
                                             song.patterns):
            note, instr, cmd, data = song.patterns[p][4 * r:4 * r + 4]
            named = instr or named
            is_note = 0x60 <= note <= 0xBC
            if is_note:
                current = named
            ins = song.instruments[current - 1] if current else None
            if ins and (ins.ad, ins.sr | 0xA if ins.ad == 8 else
                        ins.sr | 0xF) in RECORDS and cmd in (0, CMD_VIBRATO):
                out.append((voice, current, is_note, cmd, data))
    return out


@needs_corpus
def test_kentillas_vibrato_rows_carry_absolute_speeds():
    song = _kentilla(True)
    rows = _rows(song)
    table = song.tables["STBL"]
    set_ = [r for r in rows if r[3] == CMD_VIBRATO and r[4]]
    assert len(set_) > 0.95 * len(rows) > 500
    assert any(r[2] for r in set_), "no note row carries its speed"
    for row in set_:
        left, speed = table[row[4] - 1]
        assert left < 0x80 and speed, (row, left, speed)
    assert len({r[4] for r in set_}) > 3, "one speed for every pitch"


@needs_corpus
def test_off_no_row_carries_one():
    song = _kentilla(False)
    assert not [r for r in _rows(song) if r[3] == CMD_VIBRATO and r[4]]


@needs_corpus
def test_a_looping_program_keeps_its_rows():
    """An arpeggio that loops (`$0D5F`, instrument 1) is left to `vibdelay`:
    with the command it travelled 122,280 units on one held note where the
    original travels none."""
    song = _kentilla(True)
    for track in song.tracks[:3]:
        current = named = 0
        for _v, _p, p, r, _t in _played_rows(track, len(song.patterns),
                                             song.patterns):
            note, instr, cmd, data = song.patterns[p][4 * r:4 * r + 4]
            named = instr or named
            if 0x60 <= note <= 0xBC:
                current = named
            if current and song.instruments[current - 1].wave_ptr == 1:
                assert (cmd, bool(data)) != (CMD_VIBRATO, True), (p, r)

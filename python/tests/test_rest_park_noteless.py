"""A rest before the voice's first note keeps `CMD_SETWAVE $08`; it is not parked.

`rest_wave_silence` rewrites a rest on an instrument with a wavetable program to
`CMD_SETWAVEPTR <park>` (`goatwriter/rest_park.py`). A voice that has not been
given a note has no table running (gplay.c:62 clears `ptr[WTBL]`; a note row
loads it, gplay.c:367), so a rest in the first lap ahead of the voice's first
note has nothing to park, and `SETWAVEPTR` would start a table the original has
not started. The orderlist's restart re-enters those patterns holding the last
lap's note, so the park's row played in the loop under a (note, instrument) the
first pass never latched: with `rest_wave_silence`, `rest_envelope_silence` and
`rest_park_twin` on I_Ball, `test_past_table_loop_walk._loop_only_visits` named
patterns 0 and 28-30, row offset 4, `(116, 50, 15)` (116 = the instrument-15
twin; the plain park read the same). Found at v0.5.686
(`fix-i-ball-rest-park-twin-restart-latch`).
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# goatwriter first: importing h2g.patterns first trips a pre-existing circular
# import (patterns -> goatwriter -> counter_fall -> patterns).
from h2g.goatwriter import rest_park as RP  # noqa: E402
from h2g import patterns as P  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402

SETWAVE, SETWAVEPTR = P.CMD_SETWAVE, P.CMD_SETWAVEPTR
REST = (P.GT_KEYOFF, 0, SETWAVE, 0x08)
HOLD = (P.GT_NO_NOTE, 0, 0, 0x08)
NOTE = (0x60, 1, 0, 0)


def _pat(*rows):
    return [b for row in rows for b in row] + [0xFF, 0, 0, 0]


# instrument 1 has a program that stops: the park is the stop program
ENTRIES = [(0x41, 0x00), (0xFF, 0x00)]
STARTS = {1: 1}


def test_noteless_rows_are_the_rows_ahead_of_the_voices_first_note():
    pats = [_pat(REST, HOLD), _pat(HOLD, NOTE, REST)]
    assert RP.noteless_rows(pats, [[0, 1, 0xFF, 0]]) == {(0, 0), (0, 4), (1, 0)}


def test_a_row_another_voice_reaches_holding_a_note_is_exempt_too():
    # the loop walk keys a visit by (pattern, row): pattern 1 opens track 1
    # noteless and follows pattern 0's note on track 0, and is exempt
    pats = [_pat(NOTE, REST), _pat(REST, HOLD), _pat(HOLD)]
    tracks = [[0, 1, 0xFF, 0], [1, 2, 0xFF, 0]]
    assert RP.noteless_rows(pats, tracks) == {(1, 0), (1, 4), (2, 0)}


def test_repeats_and_transposes_do_not_end_the_noteless_stretch():
    pats = [_pat(REST), _pat(NOTE)]
    assert RP.noteless_rows(pats, [[0xF2, 0xD1, 0, 1, 0xFF, 0]]) == {(0, 0)}


def test_a_rest_ahead_of_the_first_note_keeps_its_setwave():
    pats = [_pat(REST, HOLD), _pat(NOTE, REST, HOLD)]
    tracks = [[0, 1, 0xFF, 0]]
    new, entries = RP.rest_park_plan(pats, tracks, ENTRIES, STARTS)
    assert new[0][2:4] == [SETWAVE, 0x08], "nothing is running to park"
    park = len(ENTRIES) + 1
    assert new[1][4 + 2:4 + 4] == [SETWAVEPTR, park], "after a note it parks"
    assert entries[park - 1:] == list(RP.REST_PARK_PROGRAM)


def test_a_pattern_the_loop_re_enters_holding_a_note_is_still_not_parked():
    # pattern 0 opens the list on a rest and holds the last lap's note when the
    # restart re-enters it; the first lap decides, as the loop-walk test does
    pats = [_pat(REST, HOLD), _pat(NOTE, HOLD)]
    new, _ = RP.rest_park_plan(pats, [[0, 1, 0xFF, 0]], ENTRIES, STARTS)
    assert new[0][2:4] == [SETWAVE, 0x08]


def test_the_program_stop_path_is_left_alone():
    pats = [_pat(REST, HOLD), _pat(NOTE, HOLD)]
    new, _ = RP.rest_park_plan(pats, [[0, 1, 0xFF, 0]], ENTRIES, STARTS,
                               only=frozenset({1}))
    assert new[0][2:4] == [SETWAVEPTR, len(ENTRIES) + 1]


@needs_corpus
def test_i_ball_with_the_rest_options_has_no_loop_only_visit():
    import json
    import fidelity
    import test_past_table_loop_walk as L
    from h2g import convert as C
    from h2g.goatwriter.appending import _parse_song
    doc = json.loads((Path(__file__).resolve().parents[2]
                      / "presets.json").read_text(encoding="utf-8"))
    kw = fidelity._preset_opts(doc, "I_Ball.sid")
    kw.update(rest_wave_silence=True, rest_envelope_silence=True,
              rest_park_twin=True)
    seen = []
    real = C.pin_past_table_wave_notes

    def spy(blob, sid, det, log=None):
        after = real(blob, sid, det, log)
        if L.W.SPLIT_MIXED:
            seen.append((bytes(blob), bytes(after), det))
        return after

    C.pin_past_table_wave_notes = spy
    try:
        out = C.convert(str(CORPUS / "I_Ball.sid"), log=lambda m: None, **kw)
    finally:
        C.pin_past_table_wave_notes = real
    assert seen
    # the options are in the file: it parks rests (later laps) and differs
    base = fidelity._preset_opts(doc, "I_Ball.sid")
    # shipped since v0.5.687: the preset IS this build; the off arm is explicit
    assert all(base.get(k) for k in ("rest_wave_silence", "rest_envelope_silence", "rest_park_twin"))
    base.update(rest_wave_silence=False, rest_envelope_silence=False,
                rest_park_twin=False)
    assert out != C.convert(str(CORPUS / "I_Ball.sid"), log=lambda m: None,
                            **base)
    for before, after, det in seen:
        for blob in (before, after):
            assert L._loop_only_visits(_parse_song(blob), L._top(det)) == []

"""The classic vibrato's free-running phase on Delta (h2g.vibrato_phase): the
duration-gated update at TWO calls a frame (`-S2`), on all 13 subtunes, with a
note fetch that is not a note.

What is pinned, with where it was read (C:/t/aud-gap-delta-13-r2; a full 6502
run of the PSID init at each subtune and 9000 play calls, the counter cells
`$BDDB..` read every call, v0.5.736, historical):

* a frame of two calls is the loop's step and a null step (`_loop_wait`): the
  early classes were refused under `-S3`, where a delay row needs three calls;
* Delta's fetch tests `status & $60 == $60` before the rest test: a `$6x/$7x`
  byte is a fetch frame, on which the update steps no counter, and the converted
  pattern holds it as a hold row. Subtune 12 voice 0 has one at frames 1142,
  1382, 1622, 2042, 2282 and 2522 (the original's counter reads `3 2 2 1 0` over
  frames 1139-1143, the second 2 the stall); a model that steps through them
  agreed with 1761 of the subtune's 3595 steps, and with them 3595 of 3595;
* the model agrees with the original on 11745 of 11745 steps of the 429
  vibrating notes of the 11 subtunes that have one;
* 16 classes of the 62 records left the three clones `prev_class_firstwave`
  makes afterwards no room: voice 1's note starts wrote the wrong waveform and
  `wave` fell 100% -> 98%.
"""
import json
import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.patterns import GT_END_PATTERN                      # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DELTA = CORPUS / "Delta.sid"


def _pattern(notes):
    rows = []
    for n in notes:
        rows += [n, 0, 0, 0]
    return rows + [GT_END_PATTERN, 0, 0, 0]


def test_a_two_call_frame_is_the_step_and_a_null_step():
    rows = vp.early_loop(2, 2, 1)
    assert rows == [(vp._SYM_UP, 1), (vp._SYM_NULL, 0),
                    (vp._SYM_UP, 1), (vp._SYM_NULL, 0),
                    (vp._SYM_DOWN, 1), (vp._SYM_NULL, 0),
                    (vp._SYM_DOWN, 1), (vp._SYM_NULL, 0),
                    (vp.GT_WAVE_JUMP, 1)]
    assert vp.early_frame_rows(2) == 2
    # Three calls and more keep the delay row.
    assert vp.early_frame_rows(3) == 2


def test_without_the_null_step_a_two_call_frame_is_unsupported(monkeypatch):
    """The negative control: the loop's one-call gap as `_wait` lays it."""
    monkeypatch.setattr(vp, "_loop_wait",
                        lambda rows, gap: vp._wait(rows, [None], gap))
    with pytest.raises(vp._Unsupported):
        vp.early_loop(2, 2, 1)


def test_continue_stalls_name_the_events_that_write_no_note():
    note, hold = vp.GT_FIRST_NOTE + 12, 0xBD
    pats = [_pattern([note, hold, hold, hold, hold, hold]),
            _pattern([note, hold, hold, hold])]
    # Pattern 0: events on rows 0 and 3 (row 3 a `$6x` continue), pattern 1
    # one event on row 0.
    events = {0: frozenset({0, 3}), 1: frozenset({0})}
    track = [0, 0xD1, 1, 0xFF, 0]               # 0 once, `$D1` repeat 2 of 1
    got = vp.continue_stalls([track], pats, events)
    rows0 = 6
    assert got == {0: (rows0 + 2 * 4, frozenset({3}))}
    # A pattern whose event starts are unknown leaves its track out.
    assert vp.continue_stalls([track], pats, {0: frozenset({0, 3})}) == {}


@pytest.fixture(scope="module")
def seam():
    """`(blob, sid, det, multiplier, [log lines], phased blob)` where the pass
    is called, on the shipped Delta options plus `vibrato_phase`."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, DELTA.name)
    opts["vibrato_phase"] = True
    caught, lines = [], []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        out = real(blob, sid, det, multiplier, log)
        caught.append((bytes(blob), sid, det, multiplier, bytes(out)))
        return out

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(DELTA), log=lines.append, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    blob, sid, det, m, out = caught[0]
    return blob, sid, det, m, lines, out


@needs_corpus
def test_the_fetches_that_write_no_note_are_read_off_the_orderlists(seam):
    _blob, _sid, det, _m, _lines, _out = seam
    rows, stalls = det.continue_stalls[36]
    assert rows == 1536
    assert sorted(stalls)[:6] == [456, 552, 648, 816, 912, 1008]
    # Every other track of the subtune has none.
    assert not det.continue_stalls[37][1] and not det.continue_stalls[38][1]


@needs_corpus
def test_subtune_12_counter_stalls_on_the_continue_fetch(seam):
    blob, sid, det, _m, _lines, _out = seam
    notes = vp.note_phases(blob, sid, det)
    note = next(n for n in notes if n["place"] == (36, 6, 0, 48))
    # The original's counter v0 over frames 1136-1148 (6502, `$BDDB`): the
    # repeated 2 is the stall on frame 1142; the note's fetch was frame 1082.
    original = [1, 2, 3, 4, 3, 2, 2, 1, 0, 1, 2, 3, 4]
    got = [note["offsets"][1136 - note["frame"] + k] + (note["bound"] >> 1)
           for k in range(len(original))]
    assert got == original


@needs_corpus
def test_without_the_stalls_the_subtunes_with_a_continue_decline(seam):
    blob, sid, det, _m, _lines, _out = seam
    real = det.continue_stalls
    try:
        det.continue_stalls = {}
        assert vp.note_phases(blob, sid, det) == []
    finally:
        det.continue_stalls = real


@needs_corpus
def test_every_subtune_the_model_reads_is_phased(seam):
    blob, sid, det, _m, _lines, _out = seam
    notes = vp.note_phases(blob, sid, det)
    tracks = {n["place"][0] // 3 for n in notes}
    assert tracks == {1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12}
    assert len(notes) == 429
    # The negative control: only the subtune the header starts.
    saved = vp.ALL_SUBTUNES_VERIFIED
    vp.ALL_SUBTUNES_VERIFIED = frozenset()
    try:
        only = vp.note_phases(blob, sid, det)
    finally:
        vp.ALL_SUBTUNES_VERIFIED = saved
    assert {n["place"][0] // 3 for n in only} == {11}
    assert len(only) == 207


@needs_corpus
def test_the_pass_declines_below_the_minimum_multiplier(seam, monkeypatch):
    blob, sid, det, m, _lines, out = seam
    assert m == 2 and out != blob
    monkeypatch.setattr(vp, "EARLY_MIN_MULTIPLIER", 3)
    assert vp.phase_classic_vibrato(blob, sid, det, m) == blob


@needs_corpus
def test_the_phase_classes_leave_the_previous_class_clones_their_records(seam):
    blob, sid, det, m, lines, out = seam
    assert det.record_reserve == 3
    prev = [re.search(r"Previous-class firstwave: (\d+) clone", l)
            for l in lines]
    assert [int(p.group(1)) for p in prev if p] == [3]
    assert vp.record_count(out) <= 59
    # The negative control: no room set aside, and the table is full.
    det.record_reserve = 0
    try:
        full = vp.phase_classic_vibrato(blob, sid, det, m)
    finally:
        det.record_reserve = 3
    assert vp.record_count(full) > 59

"""A ring written over a restated slide row, and the slide carried through the rest.

Battle_of_Britain's voices 0 and 1 end a sliding note tied (`bb 84 24`: status
bit 5, slide operand `$84`) and then play a chain of bit-5 rests. The player
keeps the slide in `$841A,X` and only a note event clears it (`$807C`, past
the `BVS $80C0` a rest takes), so the pitch goes on rising at 4 per frame
while the release rings: voice 0 reads `0990` at frame 192 and `1074` at 640
(siddump -v1). The decoder writes `CMD_PORTAUP` on every hold row of the
sliding event, which left the row before the rest's KEYOFF occupied, so the
ring (`CMD_SETSR` = the record's release) was refused and the voice was
silent for the whole chain where the original rings at R=$F; the rest rows
then stopped the slide and the KEYOFF's `CMD_TONEPORTA 00` landed the voice
on its note.
"""
import pytest

from h2g.goatwriter import rest_ring
from h2g.goatwriter.rest_ring import _carry_slide, _ring_slot, rest_ring_pass
from h2g.patterns import (CMD_SETSR, CMD_TONEPORTA, GT_KEYOFF, GT_NO_NOTE)

REST, KEYOFF, END = GT_NO_NOTE, GT_KEYOFF, 0xFF
NOTE = 0x70
UP = (rest_ring.CMD_PORTAUP, 5)
RING = {1: (0x00, 0xFF)}
CUT = {1: (0x00, 0xF0)}


def _flat(rows):
    return [v for r in rows for v in r]


def _rows(flat):
    return [tuple(flat[k:k + 4]) for k in range(0, len(flat), 4)]


def _slid(n=3):
    """A tied sliding note: the note row, then hold rows restating the slide."""
    return ([(NOTE, 1, CMD_TONEPORTA, 0)]
            + [(REST, 0) + UP for _ in range(n)])


def _pass(patterns, tracks):
    out, trk = rest_ring_pass([_flat(p) for p in patterns], RING, CUT, tracks)
    return [_rows(p) for p in out], trk


def test_slot_accepts_a_free_row():
    rows = _flat([(REST, 0, 0, 0), (KEYOFF, 0, 0, 0)])
    assert _ring_slot(rows, 1)


def test_slot_accepts_a_restated_slide_row():
    rows = _flat([(REST, 0) + UP, (REST, 0) + UP, (KEYOFF, 0, 3, 0)])
    assert _ring_slot(rows, 2)


@pytest.mark.parametrize("above", [(REST, 0, 0, 0),
                                   (REST, 0, rest_ring.CMD_PORTAUP, 6),
                                   (REST, 0, rest_ring.CMD_PORTADOWN, 5)])
def test_slot_refuses_a_slide_the_row_above_did_not_issue(above):
    """Replacing the first row of a slide would drop the slide itself."""
    rows = _flat([above, (REST, 0) + UP, (KEYOFF, 0, 3, 0)])
    assert not _ring_slot(rows, 2)


def test_slot_refuses_other_commands_and_the_first_row():
    rows = _flat([(REST, 0, 9, 4), (REST, 0, 9, 4), (KEYOFF, 0, 3, 0)])
    assert not _ring_slot(rows, 2)
    assert not _ring_slot(_flat([(KEYOFF, 0, 3, 0)]), 0)
    # a restated slide on a row that names an instrument is a new note
    rows = _flat([(REST, 0) + UP, (REST, 2) + UP, (KEYOFF, 0, 3, 0)])
    assert not _ring_slot(rows, 2)


def test_the_carry_replaces_the_tie_mark_and_skips_a_marker_row():
    rows = _flat([(KEYOFF, 0, CMD_TONEPORTA, 0), (REST, 0, 0, 0),
                  (KEYOFF, 0, 0, 0), (REST, 0, CMD_SETSR, 0), (NOTE, 1, 0, 0),
                  (END, 0, 0, 0)])
    restated, mine = {}, set()
    wrote, whole = _carry_slide(rows, 0, UP, restated, 7, mine)
    got = _rows(rows)
    assert got[:3] == [(KEYOFF, 0) + UP, (REST, 0) + UP, (KEYOFF, 0) + UP]
    assert got[3] == (REST, 0, CMD_SETSR, 0), "the cut is the marker's"
    assert wrote == 3 and not whole, "a note ends the carry"
    assert restated[(7, 0)] == (CMD_TONEPORTA, 0) and (7, 2) in mine


def test_the_carry_reaches_the_end_of_an_all_rest_pattern():
    rows = _flat([(REST, 0, 0, 0), (KEYOFF, 0, 0, 0), (END, 0, 0, 0)])
    wrote, whole = _carry_slide(rows, 0, UP, {}, 0, set(), head=False)
    assert (wrote, whole) == (2, True)


def test_the_carry_stops_at_a_row_that_is_not_free():
    rows = _flat([(KEYOFF, 0, 0, 0), (REST, 0, 9, 3), (REST, 0, 0, 0),
                  (END, 0, 0, 0)])
    wrote, whole = _carry_slide(rows, 0, UP, {}, 0, set(), head=False)
    assert (wrote, whole) == (1, False)
    assert _rows(rows)[2] == (REST, 0, 0, 0)


# A tied slide, a KEYOFF chain that runs off the pattern, and the rest pattern
# the orderlist plays next (two voices share it).
OPENER = _slid() + [(KEYOFF, 0, CMD_TONEPORTA, 0), (REST, 0, 0, 0),
                    (END, 0, 0, 0)]
TAIL = [(KEYOFF, 0, 0, 0), (REST, 0, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]


def test_the_ring_goes_on_the_restated_row_and_the_slide_runs_through():
    (a, b), _ = _pass([OPENER, TAIL], [[0, 1, 0xFF, 0]])
    assert a[3] == (REST, 0, CMD_SETSR, 0xFF), "the ring, over the restatement"
    assert a[2] == (REST, 0) + UP, "the slide already running is untouched"
    assert a[4] == (KEYOFF, 0) + UP, "the tie's mark gives way to the slide"
    assert a[5] == (REST, 0) + UP
    assert b[:3] == [(KEYOFF, 0) + UP, (REST, 0) + UP, (REST, 0) + UP]


def test_a_rest_pattern_another_voice_reaches_without_the_slide_is_left_alone():
    """The pattern is shared: a slide written into it would move a voice that
    stands still in the original. The position that follows the slide gets a
    copy that carries it (`test_rest_ring_slide_rate`); the shared pattern and
    the position that follows a plain note keep what they were."""
    plain = [(NOTE, 1, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]
    (a, b, c, d), trk = _pass([OPENER, TAIL, plain],
                              [[0, 1, 0xFF, 0], [2, 1, 0xFF, 0]])
    assert a[3] == (REST, 0, CMD_SETSR, 0xFF), "the ring still stands"
    assert all(r[2:] == (0, 0) for r in b), b
    assert trk[1] == [2, 1, 0xFF, 0], "the voice that stands still keeps it"
    assert trk[0] == [0, 3, 0xFF, 0], "the voice that slides takes the copy"
    assert d[:3] == [(KEYOFF, 0) + UP, (REST, 0) + UP, (REST, 0) + UP]


def test_a_slide_the_row_above_did_not_issue_keeps_the_ring_off():
    flat = [(NOTE, 1, CMD_TONEPORTA, 0), (REST, 0, 9, 4), (REST, 0, 9, 4),
            (KEYOFF, 0, CMD_TONEPORTA, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]
    (a,), _ = _pass([flat], [[0, 0xFF, 0]])
    assert all(r[2] != CMD_SETSR for r in a), a


@pytest.mark.parametrize("name,rung", [("Battle_of_Britain", 9)])
def test_the_corpus_chains_that_ring_over_a_restated_slide(name, rung):
    """Battle_of_Britain rang 4 of its 9 uncut chains before the ring could
    take a restated slide row; the other 5 (voices 0 and 1's first chains
    among them) read 'occupied' and stayed silent at release 0."""
    import re
    from corpus import CORPUS
    from test_note_rise import _converted
    if not (CORPUS / f"{name}.sid").exists():
        pytest.skip("no corpus on this machine")
    # pulse_dwell off: with no phase copies the runs are counted on fewer
    # patterns, the frequencies played being the same.
    _sng, lines, _ = _converted(name, pulse_dwell=False)
    line = next(m for m in lines if m.startswith("Rest ring-out"))
    got = int(re.search(r"(\d+) tied rest chain\(s\) ring uncut", line).group(1))
    assert got == rung, line


def test_the_ring_slot_is_the_behaviour(monkeypatch):
    """Short-circuited to 'free rows only' the ring is refused again."""
    monkeypatch.setattr(rest_ring, "_ring_slot",
                        lambda rows, a: a >= 1 and rest_ring._ring_free(rows, a - 1))
    (a, b), _ = _pass([OPENER, TAIL], [[0, 1, 0xFF, 0]])
    assert all(r[2] != CMD_SETSR for r in a), a

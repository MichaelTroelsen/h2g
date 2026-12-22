"""A rest's held instrument is settled by the SR half alone, and the pair
comes back at the rest after a cut (task arm-bob-fable).

Battle_of_Britain's opening slides run through a chain of rests: six bit-5
rests that never cut, then a `$5F` (no bit 5), whose last tick zeroes the
pair ($8117-$8133: `AND #$20 / BNE`, counter `BNE`, then gate off and
`STA $D405,Y / STA $D406,Y` = 0). siddump -m1, voice 1: `0000` on frames
510-511, and the record's `00FF` again from 512 -- the next rest's fetch
falls through the shared tail that re-writes AD/SR ($80EB-$80F4) on a gate
the rest shut, so the envelope the cut ran to zero stays there.

The pattern that holds the `$5F` is entered on records `00FF`, `00FF` and
`0FFF`. `rest_ring_pass` wanted ONE envelope pair, called the instrument
unsettled and took the cut marker out, so the chain rang at release F to the
next note: 128 frames past the cut on voice 1 and again on voice 0, where
the original is silent. Only the SR half is read here (`CMD_SETSR`), and
that half agrees.
"""
import json
from pathlib import Path

from corpus import CORPUS, needs_corpus
from h2g.goatwriter import rest_ring
from h2g.goatwriter.rest_ring import rest_ring_pass
from h2g.patterns import (CMD_SETSR, CMD_SETTEMPO, CMD_TONEPORTA, GT_KEYOFF,
                          GT_NO_NOTE)

REST, KEYOFF, END, NOTE = GT_NO_NOTE, GT_KEYOFF, 0xFF, 0x70
# Two records that differ in AD only, as Battle_of_Britain's 15 and 19 do.
RING = {1: (0x00, 0xFF), 2: (0x0F, 0xFF), 3: (0x0F, 0x5F)}
CUT = {1: (0x00, 0xF0), 2: (0x0F, 0xF0), 3: (0x0F, 0x50)}

ON_ONE = [(NOTE, 1, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]
ON_TWO = [(NOTE, 2, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]
ON_THREE = [(NOTE, 3, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]
# A rest that rings and is cut on its last hold row, entered mid-event.
RESTS = [(REST, 0, 0, 0), (KEYOFF, 0, 0, 0), (REST, 0, 0, 0),
         (REST, 0, CMD_SETSR, 0), (NOTE, 0, 0, 0), (END, 0, 0, 0)]


def _rows(flat):
    return [tuple(flat[k:k + 4]) for k in range(0, len(flat), 4)]


def _flat(rows):
    return [v for r in rows for v in r]


def _pass(patterns, tracks, **kw):
    out, new_tracks = rest_ring_pass([_flat(p) for p in patterns], RING, CUT,
                                     tracks, **kw)
    return [_rows(p) for p in out], new_tracks


def test_two_records_with_one_sr_settle_the_rest():
    out, _ = _pass([ON_ONE, ON_TWO, RESTS],
                   [[0, 2, 0xFF, 0], [1, 2, 0xFF, 0]])
    assert out[2][0] == (REST, 0, CMD_SETSR, 0xFF), "the ring"
    assert out[2][3] == (REST, 0, CMD_SETSR, 0x00), "and the cut"


def test_short_circuited_the_cut_is_taken_out(monkeypatch):
    monkeypatch.setattr(rest_ring, "SHARED_SR", False)
    out, _ = _pass([ON_ONE, ON_TWO, RESTS],
                   [[0, 2, 0xFF, 0], [1, 2, 0xFF, 0]])
    assert all(r[2] != CMD_SETSR for r in out[2]), out[2]


def test_two_records_with_two_srs_stay_unsettled():
    out, _ = _pass([ON_ONE, ON_THREE, RESTS],
                   [[0, 2, 0xFF, 0], [1, 2, 0xFF, 0]])
    assert all(r[2] != CMD_SETSR for r in out[2]), out[2]


# A pattern that ends on the cut, and the rest that follows it in the next.
ENDS_CUT = [(NOTE, 1, 0, 0), (REST, 0, 0, 0), (KEYOFF, 0, 0, 0),
            (REST, 0, 0, 0), (REST, 0, CMD_SETSR, 0), (END, 0, 0, 0)]
NEXT_REST = [(KEYOFF, 0, 0, 0), (REST, 0, 0, 0), (NOTE, 1, 0, 0),
             (END, 0, 0, 0)]


def test_the_pair_comes_back_at_the_rest_after_the_cut():
    (a, b), _ = _pass([ENDS_CUT, NEXT_REST], [[0, 1, 0xFF, 0]])
    assert a[1] == (REST, 0, CMD_SETSR, 0xFF), "the ring"
    assert a[4] == (REST, 0, CMD_SETSR, 0x00), "the cut, on the last tick"
    assert b[0] == (KEYOFF, 0, CMD_SETSR, 0xFF), "the next fetch's re-write"


def test_short_circuited_the_pair_stays_zero(monkeypatch):
    monkeypatch.setattr(rest_ring, "RESTORE_AFTER_CUT", False)
    (a, b), _ = _pass([ENDS_CUT, NEXT_REST], [[0, 1, 0xFF, 0]])
    assert a[4] == (REST, 0, CMD_SETSR, 0x00)
    assert all(r[2] != CMD_SETSR for r in b), b


def test_a_taken_first_row_passes_the_write_to_the_next():
    """Battle_of_Britain's rest opens on the clock's `CMD_SETTEMPO` row."""
    nxt = [(KEYOFF, 0, CMD_SETTEMPO, 4), (REST, 0, 0, 0), (NOTE, 1, 0, 0),
           (END, 0, 0, 0)]
    (a, b), _ = _pass([ENDS_CUT, nxt], [[0, 1, 0xFF, 0]])
    assert b[0] == (KEYOFF, 0, CMD_SETTEMPO, 4)
    assert b[1] == (REST, 0, CMD_SETSR, 0xFF)


def test_a_rest_also_reached_from_no_cut_is_left_alone():
    """There the envelope may still be sounding, and an SR write would
    change its release."""
    plain = [(NOTE, 1, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]
    out, _ = _pass([ENDS_CUT, NEXT_REST, plain],
                   [[0, 1, 0xFF, 0], [2, 1, 0xFF, 0]])
    assert all(r[2] != CMD_SETSR for r in out[1]), out[1]


def test_a_next_pattern_that_opens_on_a_note_needs_nothing():
    nxt = [(NOTE, 1, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]
    (a, b), _ = _pass([ENDS_CUT, nxt], [[0, 1, 0xFF, 0]])
    assert all(r[2] != CMD_SETSR for r in b), b


@needs_corpus
def test_battle_of_britain_chain_is_cut_where_the_player_cuts_it():
    import fidelity
    from h2g.convert import convert
    name = "Battle_of_Britain.sid"
    presets = Path(__file__).resolve().parents[2] / "presets.json"
    opts = fidelity._preset_opts(json.loads(presets.read_text("utf-8")), name)
    log = []
    convert(str(CORPUS / name), log=log.append, **opts)
    line = next(l for l in log if str(l).startswith("Rest ring-out"))
    assert "2 rest(s) ring at the held instrument's release" in line, line
    assert "1 pair(s) put back at the rest after a cut" in line, line
    assert "could not be settled" not in line, line

"""Mega_Apocalypse's gate-off firstwave arm and the note a click leads into.

`gate_off_firstwave_instruments` writes the record's own waveform (gate clear)
on the note-init frame, the frame BEFORE the note's pitch. On Mega_Apocalypse
that takes `hold` 10% -> 90%, `gate` 81% -> 99% and `wave` 90% -> 97%, and cost
`onset` 100% -> 90% -- on ONE instrument, the click clone (ADSR `$0000`): the
click's 4-frame window ends on the init frame of the note the click leads into
(the original's next note is 4 frames after its click, ours is too, but ours
starts a frame early), and that frame now selects a pulse waveform
(`noi -- -- pul` against the original's `noi -- -- --`).

`sfx_rest_click` therefore names, for that one note, a clone of the drum record
whose firstwave is the test bit again (`successor_of`), and names the drum back
on the next note row so the clone plays one note only. Inert unless a drum's
firstwave is gate-off, so the shipped Mega output does not move.
"""
import json
import os

import pytest

from h2g.goatwriter import sfx_rest_click as S
from h2g.goatwriter.constants import (CMD_TONEPORTA, FIRSTWAVE_TESTBIT,
                                      GT_KEYOFF, GT_REST)
from h2g.goatwriter.sfx_rest_click import click_rests

CORPUS = r"C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob"
PRESETS = os.path.join(os.path.dirname(__file__), "..", "..", "presets.json")

D2, E2, F2 = 0x60 + 27, 0x60 + 28, 0x60 + 30
DRUM, CLONE, SUCC, OTHER = 1, 16, 17, 2


def _row(note, ins=0, cmd=0, data=0):
    return [note, ins, cmd, data]


def _pattern(*rows):
    return [b for r in rows for b in r] + [0xFF, 0, 0, 0]


def _clicked(*after):
    """A drum note, one rest row, the bare key-off (the envelope kind's
    even-row rule: 2 rows after the note), the rest, then the successor note
    and whatever `after` adds."""
    return _pattern(_row(D2, DRUM), _row(GT_REST), _row(GT_KEYOFF),
                    _row(GT_REST), _row(E2), *after)


def _run(pat, **kw):
    used: set = set()
    (new,), placed, _ = click_rests([pat], {0: {DRUM}}, {DRUM: CLONE},
                                    envelope_kind=True, successors_used=used,
                                    **kw)
    return new, placed, used


def test_the_note_a_click_leads_into_takes_the_successor_clone():
    pat = _clicked(_row(GT_REST), _row(F2))
    new, placed, used = _run(pat, successor_of={DRUM: SUCC})
    assert placed == 1 and used == {DRUM}
    assert new[4 * 2 + 1] == CLONE, "the click is still on the clone"
    assert new[4 * 4 + 1] == SUCC, "the note after it names the successor"
    assert new[4 * 6 + 1] == DRUM, "and the next note row names the drum back"


def test_a_later_row_that_names_an_instrument_is_left_alone():
    pat = _clicked(_row(F2, OTHER))
    new, placed, used = _run(pat, successor_of={DRUM: SUCC})
    assert used == {DRUM}
    assert new[4 * 4 + 1] == SUCC and new[4 * 5 + 1] == OTHER


@pytest.mark.parametrize("after", [
    (),                                           # the pattern ends first
    (_row(GT_REST), _row(GT_REST)),               # ... after only rests
    (_row(F2, 0, CMD_TONEPORTA, 8),),             # a toneportamento would keep it
])
def test_no_restore_row_keeps_the_plain_drum(after):
    """The clone would play on into the next note, or the next pattern."""
    pat = _clicked(*after)
    new, placed, used = _run(pat, successor_of={DRUM: SUCC})
    assert placed == 1 and used == set()
    assert new[4 * 4 + 1] == DRUM


def test_without_a_successor_the_rewrite_is_what_it_was():
    pat = _clicked(_row(GT_REST), _row(F2))
    new, placed, used = _run(pat)
    assert placed == 1 and used == set()
    assert new[4 * 4 + 1] == DRUM and new[4 * 6 + 1] == 0
    new2, _, used2 = _run(pat, successor_of={})
    assert new2 == new and used2 == set()


def test_a_rest_with_no_note_after_it_is_still_not_a_click():
    pat = _pattern(_row(D2, DRUM), _row(GT_REST), _row(GT_KEYOFF),
                   _row(GT_REST))
    new, placed, used = _run(pat, successor_of={DRUM: SUCC})
    assert placed == 0 and new is pat and used == set()


def test_only_a_gate_off_firstwave_asks_for_a_successor():
    def rec(fw):
        r = bytearray(25)
        r[8] = fw
        return bytes([1]) + bytes(r)
    out = bytearray(rec(FIRSTWAVE_TESTBIT))
    assert not S._gate_off_firstwave(out, 0, 1)
    assert S._gate_off_firstwave(bytearray(rec(0x40)), 0, 1)
    assert S._gate_off_firstwave(bytearray(rec(0x80)), 0, 1)
    assert not S._gate_off_firstwave(bytearray(rec(0x41)), 0, 1)   # gate on
    assert not S._gate_off_firstwave(bytearray(rec(0x00)), 0, 1)   # none


_HAVE = (os.path.exists(os.path.join(CORPUS, "Mega_Apocalypse.sid"))
         and os.path.exists(PRESETS))


def _mega(**extra):
    import songview
    from fidelity import _preset_opts
    from h2g.convert import convert
    doc = json.load(open(PRESETS))
    opts = _preset_opts(doc, "Mega_Apocalypse.sid")
    opts.update(extra)
    return songview.parse_sng(convert(
        os.path.join(CORPUS, "Mega_Apocalypse.sid"), log=lambda m: None,
        **opts))


def _successors(song):
    """Records that are a copy of another record with the test bit firstwave:
    same wavetable pointer and name, firstwave `$09`, a gate-off twin."""
    by_ptr = {}
    for i in song.instruments:
        by_ptr.setdefault((i.wave_ptr, i.name), []).append(i)
    return [i for twins in by_ptr.values() for i in twins
            if i.firstwave == FIRSTWAVE_TESTBIT
            and any(t.firstwave & 0xF0 and not t.firstwave & 1
                    and t.firstwave != FIRSTWAVE_TESTBIT and t.ad == i.ad
                    for t in twins)]


@pytest.mark.skipif(not _HAVE, reason="corpus or presets.json absent")
def test_mega_with_every_firstwave_gate_off_names_the_successor_clone():
    song = _mega(gate_off_firstwave_instruments=tuple(range(1, 63)))
    succ = _successors(song)
    assert succ, "a test-bit twin of the drum record"
    drum = [i for i in song.instruments
            if i.name.startswith("02:") and i.name.endswith("-80")
            and i.firstwave & 0xF0 and not i.firstwave & 1][0]
    assert all(s.wave_ptr == drum.wave_ptr for s in succ)
    named = {s.number for s in succ}
    uses = sum(1 for p in song.patterns for k in range(1, len(p), 4)
               if p[k] in named)
    assert uses >= 1, "a pattern names it"


@pytest.mark.skipif(not _HAVE, reason="corpus or presets.json absent")
def test_the_unarmed_mega_gets_no_successor_clone():
    """Without the gate-off arm its drum's firstwave is the test bit: nothing
    to repair, same bytes. Shipped Mega carries the arm since v0.5.704 (user,
    2026-12-07), so the shipped build gets the clone."""
    assert not _successors(_mega(gate_off_firstwave_instruments=()))
    assert _successors(_mega())

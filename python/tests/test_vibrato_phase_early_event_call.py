"""An early class's record row on frame `first` keeps its own call
(h2g.vibrato_phase.early_rows).

Knucklebusters' record 19 writes WF `$43` (pulse + sync + gate) on call 3, the
first call of frame 1, and the class's swing move (`$F1`) is also due there.
Both cannot share a call, and the class used to move the ROW one call after the
move. At -S3 a note's first call is the first, second or last call of its
sample group (its fetch lands on call `8 r + 1` of a clock whose groups are
three calls), so for one note in three the `$43` of call 4 sat in the group
AFTER the original's: five notes of the 18 in the class (voice 0 frames 4487 and
4851, voice 1 frames 8690, 8850, 8869 of the packed `-a1 -m3` trace) wrote the
sync a frame late, `sync` .9750 -> .9716 and `ctrl` .9867 -> .9860 under forced
`vibrato_phase` (`-t 180 --presets --sound`; historical, C:/t/knucklebusters-
phased-clone-sync-frame-late). The move goes after the row instead: the row
keeps the call the record's own program gave it, and the move takes the first
call of the frame the record leaves free.
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.goatwriter.constants import (GT_WAVE_JUMP,          # noqa: E402
                                      GT_WAVE_LAST_DELAY)

CALLS = 3
FIRST = 1
UP = (vp._SYM_UP, 1)
WF = 0x43


def _calls(rows):
    """call -> row of a program, delay rows holding `d + 1` calls."""
    out, t = {}, 0
    for row in rows:
        if row[0] == GT_WAVE_JUMP:
            break
        out[t] = row
        t += row[0] + 1 if row[0] <= GT_WAVE_LAST_DELAY else 1
    return out


def _rows(kept, move=UP):
    return vp.early_rows(kept, max(kept), 4, 0, CALLS, FIRST, move)


KNUCKLEBUSTERS_19 = {0: (0x41, 0), 3: (WF, 0x80), 18: (0x41, 0x80)}


def test_the_record_row_on_frame_one_keeps_its_call():
    at = _calls(_rows(KNUCKLEBUSTERS_19))
    assert at[3] == (WF, 0x80), at


def test_the_move_takes_the_next_free_call_of_the_frame():
    at = _calls(_rows(KNUCKLEBUSTERS_19))
    assert at[4] == UP, at


def test_a_free_first_call_still_holds_the_move():
    at = _calls(_rows({0: (0x41, 0), 4: (WF, 0x80), 18: (0x41, 0x80)}))
    assert at[3] == UP and at[4] == (WF, 0x80), at


def test_a_row_that_rewrites_the_byte_in_force_yields_to_the_move():
    # Zoolook's, Chain_Reaction's and Thanatos' `41, no note` on frame 1 after
    # the attack's `41` writes nothing: it is the row a one-call gap becomes
    # (`_lay_out`), so it has no time of its own and the move keeps call 3.
    at = _calls(_rows({0: (0x41, 0), 3: (0x41, 0x80), 18: (0x41, 0x80)}))
    assert at[3] == UP and at[4] == (0x41, 0x80), at


def test_a_frame_with_no_free_call_is_unsupported():
    full = {0: (0x41, 0), 3: (0x21, 0x80), 4: (WF, 0x80), 5: (0x41, 0x80),
            18: (0x41, 0x80)}
    with pytest.raises(vp._Unsupported):
        _rows(full)


def test_without_a_move_the_row_is_where_it_was():
    at = _calls(_rows(KNUCKLEBUSTERS_19, move=None))
    assert at[3] == (WF, 0x80), at

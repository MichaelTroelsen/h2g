"""The orderlist's `$FD a b` rewrites the row clock, and the counter model follows.

Knucklebusters' orderlists carry `$FD a b` (`detect.track_fd_tempo`): the
handler at `$04B7` stores `a` into the speed gate's reload AND its counter and
`b` into the outer gate's `LDA #skip` operand AND its counter. The first one
the opening lap meets is voice 2's, at the row its pattern at position 41
starts (row 3584, call 8364): the skip goes 6 -> 4. A model that carries the
subtune's one skip fetched every later row a call early, so 315 of 5793
counter values were off (36 notes of voice 1, 8 tie rows of voice 0 -- one
cause, not two). `fd_clock_patches` reads the commands off the orderlists (the
walk `wave_eor.gate_restart_rows` makes for Rasputin's `$FE nn`) and
`fetch_frames` applies each on the call that fetches its row.

The oracle is the original's own counter cells, WATCHED with siddump-rt `-w`
at `-m1`, compared by value on every step of every vibrating note of the first
lap: 5800 of 5800 over 180 s, 6580 of 6580 over 400 s (v0.5.690 + this change,
historical; C:/t/knucklebusters-mid-song-skip-patch).
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402
from test_vibrato_phase_multisubtune import (                # noqa: E402,F401
    KNUCKLE, TEMPO_CALL, _counter_misses, _seam, knuckle, needs_siddump)

DELTA = CORPUS / "Delta.sid"


def test_a_patch_reloads_both_gates_on_the_call_that_fetches_its_row():
    cells = (3, 0, 2, 6)                    # Knucklebusters' opening clock
    plain = vp.fetch_frames(cells, 8)
    assert plain == [1, 4, 6, 8, 11, 13, 15, 18]
    assert plain == vp.fetch_frames(cells, 8, patches={})
    # Row 3 is fetched on call 8 either way; the patch leaves THAT call alone
    # and rewrites the clock the rows after it run on: speed reload 1 -> 3
    # (four working calls a row) and skip 6 -> 2, both counters restarted.
    patched = vp.fetch_frames(cells, 8, patches={3: (3, 2)})
    assert patched == [1, 4, 6, 8, 14, 20, 26, 32]
    # The same patch on a later row leaves every earlier fetch where it was.
    later = vp.fetch_frames(cells, 8, patches={6: (3, 2)})
    assert later[:7] == plain[:7] and later[7] != plain[7]


def test_the_rows_after_a_skip_patch_run_the_new_skip():
    """Skip 6 -> 4 with the gates restarted (`a` = 1, `b` = 4, the command
    Knucklebusters meets at call 8364): the rows after it are 2 and 3 calls
    apart (four working calls and a skipped one for two rows), where the old
    skip made 2, 2, 3 (six working calls and one skipped for three)."""
    cells = (3, 0, 2, 6)
    base = vp.fetch_frames(cells, 400)
    row = next(i for i, c in enumerate(base) if c >= 800)
    f = vp.fetch_frames(cells, row + 8, patches={row: (1, 4)})
    assert f[:row + 1] == base[:row + 1]
    gaps = [b - a for a, b in zip(f[row:], f[row + 1:])]
    assert gaps[:5] == [2, 3, 2, 3, 2]
    old = [b - a for a, b in zip(base[row:], base[row + 1:row + 8])]
    assert old[:5] == [2, 2, 3, 2, 2]


@needs_corpus
def test_only_a_handler_that_stores_into_the_clock_is_read():
    assert vp._fd_handler(load_sid(str(KNUCKLE)))
    assert not vp._fd_handler(load_sid(str(DELTA)))


@needs_corpus
def test_the_patches_are_read_off_the_orderlists(knuckle):
    blob, sid, det, _m = knuckle
    cp = det.clock_patches
    assert cp["groups"] == blob[vp.HEADER_LEN] == 3
    # Voice 2 of subtune 1 (track 5): the clock the first lap runs.
    assert cp["patches"][5] == {3584: (1, 4), 3840: (1, 2), 4096: (1, 1)}
    cells = vp._clock_cells(sid, 1)
    assert vp.row_frames(cells, 3584)[3584] == TEMPO_CALL
    assert vp.row_frames(cells, 3584, cp["patches"][5])[3584] == TEMPO_CALL
    plain = vp.row_frames(cells, 3590)
    patched = vp.row_frames(cells, 3590, cp["patches"][5])
    # The rows go on as before for a few calls (the outer counter was at 4
    # either way) and then run the new skip's period: 8374 where one skip says 8373.
    first = next(i for i in range(3584, 3591) if patched[i] != plain[i])
    assert (first, patched[first], plain[first]) == (3588, 8374, 8373)


@needs_corpus
def test_patches_read_for_other_subtunes_than_the_blob_holds_are_not_applied(
        knuckle):
    blob, sid, det, _m = knuckle
    saved = det.clock_patches
    frames = [n["frame"] for n in vp.note_phases(blob, sid, det)]
    det.clock_patches = dict(saved, groups=4)
    try:
        # Numbering that no longer lines up is not applied: the unpatched
        # clock, as before the commands were read.
        unpatched = [n["frame"] for n in vp.note_phases(blob, sid, det)]
    finally:
        det.clock_patches = saved
    assert len(unpatched) == len(frames) and unpatched != frames
    assert [a for a, b in zip(unpatched, frames) if a != b][0] > TEMPO_CALL


@needs_corpus
@needs_siddump
def test_knucklebusters_counter_is_the_originals_on_every_step(knuckle):
    """5800 of 5800 counter values over 180 s; with the commands short-
    circuited (`det.clock_patches = None`) 315 of 5793 are off from call 8364."""
    blob, sid, det, _m = knuckle
    assert "Knucklebusters" in vp.EARLY_VERIFIED
    notes = vp.note_phases(blob, sid, det)
    assert len(notes) == 329
    steps, bad, _first = _counter_misses(KNUCKLE, sid, det, notes, 1, 180)
    assert steps == 5800 and bad == 0
    saved = det.clock_patches
    det.clock_patches = None
    try:
        short = vp.note_phases(blob, sid, det)
        steps, bad, first = _counter_misses(KNUCKLE, sid, det, short, 1, 180)
        assert steps == 5793 and bad > 0 and first >= TEMPO_CALL
    finally:
        det.clock_patches = saved

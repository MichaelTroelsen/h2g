"""The sfx drum's exact filter program for as many hits as the table holds.

`_sfx_bandpass_exact_block` writes the drum's band-pass frame and the sweep
frame for frame, but unrolled over the accumulator's whole cycle
(`256 / gcd(256, period * step)` hits, five rows each). Trans-Atlantic's -8 a
frame over a 6-frame period is 16 hits and 80 rows against the 58 its table
has left; Nineteen's two records are 32 and 128 hits, I_Ball's 128. They kept
`_sfx_bandpass_block`'s spread loop, which steps every call by the average:
Trans-Atlantic with `sfx_drum_bandpass` forced read `cutoff_frame` .867 ->
.661 (band-pass frames .848 -> .998), so the option was refused there.

`_sfx_bandpass_prefix_block` writes the first hits exactly (every note reaches
them, the player's drum counts from the strike) and then a loop that is
relative throughout, so it needs no cycle: params blip, params passband, one
step of three, the rest of the period's steps, jump. The passband is the
player's on every call; the cutoff is its on every call but the hit's and the
restore's.
"""
import pathlib
import sys

import pytest

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import (FILT_SET_CUTOFF, FILT_SET_PARAMS,  # noqa: E402
                            FILT_STOP, GT_MAX_FILT)
from h2g.goatwriter import filters as _filters               # noqa: E402
from songview import parse_sng                               # noqa: E402
from test_sfx_drum_bandpass import (BP, LP, RES, _opts,      # noqa: E402
                                    needs_presets, run_filter)

BLIP = 0x50


def prefix(step=0xF8, period=6, first_hit=1, cutoff=0x40, at=1, limit=GT_MAX_FILT):
    return _filters._sfx_bandpass_prefix_block(
        LP, BP, RES, cutoff, step, period, first_hit, at, BLIP, limit)


def player(step, period, first_hit, cutoff, calls):
    """(passband, cutoff, is_hit_or_restore) of call n = 1..calls: the
    accumulator steps every call from call 2, the drum overwrites the hit's
    call with its own blip (the model of test_sfx_bandpass_exact)."""
    signed = step - 256 if step >= 0x80 else step
    out = []
    for n in range(1, calls + 1):
        since = n - first_hit - 1
        hit = since >= 0 and since % period == 0
        restore = since >= 1 and (since - 1) % period == 0
        if hit:
            out.append((BP, BLIP, True))
        else:
            out.append((LP, (cutoff + (n - 1) * signed) & 0xFF, restore))
    return out


def hits_in(rows):
    return [i for i, r in enumerate(rows) if r == (FILT_SET_PARAMS | BP, RES)]


SHAPES = [(0xF8, 6, 1), (0xF8, 6, 2), (0xFC, 8, 1), (0xED, 6, 1),
          (0xFC, 6, 3), (0x04, 8, 1), (0xF8, 4, 1)]


@pytest.mark.parametrize("step,period,first_hit", SHAPES)
def test_the_unrolled_hits_are_the_players_frame_for_frame(step, period, first_hit):
    """SABOTAGE TARGET: the unrolled hit (blip row, restore value). Every call
    the unrolled hits cover, from call 2 on, equals the player's."""
    rows = prefix(step, period, first_hit, limit=1 + 5 * 3 + 5 + (first_hit > 1) * 8)
    assert rows is not None
    unrolled = len([i for i, r in enumerate(rows)
                    if r == (FILT_SET_CUTOFF, BLIP)])
    assert unrolled >= 3
    covered = first_hit + unrolled * period
    got = [(t, c) for t, c, _ in run_filter(rows, 1, covered)]
    want = [(t, c) for t, c, _ in player(step, period, first_hit, 0x40, covered)]
    assert got[1:] == want[1:]


@pytest.mark.parametrize("step,period,first_hit", SHAPES)
def test_the_loop_keeps_the_passband_and_every_other_cutoff(step, period, first_hit):
    """SABOTAGE TARGET: the loop's first modulation (`3 * step`) and the jump.
    Past the unrolled hits, over many periods: the passband is the player's on
    EVERY call, the cutoff is the player's on every call but the hit's and the
    restore's, and the period ends where the player's does."""
    rows = prefix(step, period, first_hit, limit=1 + 5 * 2 + 5 + (first_hit > 1) * 8)
    assert rows is not None
    calls = first_hit + 40 * period
    run = run_filter(rows, 1, calls)
    want = player(step, period, first_hit, 0x40, calls)
    start = first_hit + 2 * period                 # the unrolled hits end here
    assert [t for t, _, _ in run][1:] == [t for t, _, _ in want][1:]
    wrong = [n for n in range(start, calls)
             if run[n][1] != want[n][1] and not want[n][2]]
    assert not wrong, wrong[:5]
    # and the held calls really are held, not silently the player's value
    assert any(run[n][1] != want[n][1] for n in range(start, calls) if want[n][2])
    assert all(c == RES for _, _, c in run)


def test_the_loop_is_four_rows_and_a_jump():
    rows = prefix(0xF8, 6, 1, limit=11)
    assert len(rows) == 11
    assert hits_in(rows) == [1, 6]                 # one unrolled hit, then the loop's
    assert rows[-1] == (FILT_STOP, 7)                # table steps are 1-based
    assert rows[7] == (FILT_SET_PARAMS | LP, RES)
    assert rows[8] == (1, (3 * 0xF8) & 0xFF)
    assert rows[9] == (3, 0xF8)


def test_as_many_hits_as_the_limit_holds():
    """SABOTAGE TARGET: the budget. Five rows a hit, five for the loop, one
    for the head."""
    for limit in range(11, 60):
        rows = prefix(0xF8, 6, 1, limit=limit)
        assert rows is not None and len(rows) <= limit
        assert len(hits_in(rows)) - 1 == (limit - 6) // 5
    assert prefix(0xF8, 6, 1, limit=10) is None      # no room for even one hit


def test_a_period_under_three_has_no_restore_run():
    assert prefix(0xF8, 2) is None


def test_period_three_is_blip_restore_step():
    rows = prefix(0xF8, 3, 1, limit=20)
    assert rows is not None
    assert rows[-2] == (1, (3 * 0xF8) & 0xFF)


@needs_corpus
@needs_presets
def test_trans_atlantics_drum_carries_the_blip_and_leaves_the_other_record(monkeypatch):
    """SABOTAGE TARGET: `_sfx_bandpass_prefix_block`'s hook and the rows
    `_plain_rows_after` leaves. Forced on, Trans-Atlantic's drum program holds
    the drum's `$50` on many hits and closes in a loop; the table is full but
    holds the second record's whole sweep after it."""
    opts = {**_opts("Trans-Atlantic_Balloon_Challenge"), "sfx_drum_bandpass": True}
    rows = parse_sng(convert(str(CORPUS / "Trans-Atlantic_Balloon_Challenge.sid"),
                             log=lambda m: None, **opts)).tables["FTBL"]
    blips = [i for i, r in enumerate(rows) if r == (FILT_SET_PARAMS | BP, RES)]
    assert len(blips) >= 8, len(blips)
    assert sum(1 for i in blips if rows[i + 1] == (FILT_SET_CUTOFF, BLIP)) >= 8
    assert len(rows) <= GT_MAX_FILT
    # the other record's sweep ([params][params][set $5C][mod 7F][mod 1C]...) is whole
    assert (FILT_SET_CUTOFF, 0x5C) in rows
    assert rows.count((0xFF, 0x00)) >= 1            # its stop
    loops = [r for r in rows if r[0] == FILT_STOP and r[1] and r[1] - 1 in blips]
    assert loops, "the drum loop closes on a blip row"


@needs_corpus
@needs_presets
def test_without_the_prefix_the_option_costs_the_cutoff(monkeypatch):
    """The refusal this block removes: with the prefix short-circuited the
    forced option writes the spread loop, which carries no `$50`."""
    monkeypatch.setattr(_filters, "_sfx_bandpass_prefix_block",
                        lambda *a, **k: None)
    opts = {**_opts("Trans-Atlantic_Balloon_Challenge"), "sfx_drum_bandpass": True}
    rows = parse_sng(convert(str(CORPUS / "Trans-Atlantic_Balloon_Challenge.sid"),
                             log=lambda m: None, **opts)).tables["FTBL"]
    assert (FILT_SET_CUTOFF, BLIP) not in rows


@needs_corpus
@needs_presets
def test_nineteens_two_drum_records_both_keep_a_blip():
    """SABOTAGE TARGET: the reserve. The first record must leave the second
    the rows its own blip block needs, or the second keeps the plain sweep and
    Nineteen's band-pass frames fall (`passband_agree` .988 -> .84)."""
    opts = {**_opts("Nineteen"), "sfx_drum_bandpass": True}
    rows = parse_sng(convert(str(CORPUS / "Nineteen.sid"), log=lambda m: None,
                             **opts)).tables["FTBL"]
    assert len(rows) <= GT_MAX_FILT
    jumps = [r for r in rows if r[0] == FILT_STOP and r[1]]
    assert len(jumps) >= 2, jumps
    for _, target in jumps:
        assert rows[target - 1][0] & 0x80, "a jump lands on a params row"

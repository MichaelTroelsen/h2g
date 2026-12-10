"""`filter_strike_lag`: a classic filter record's $D417 reaches the chip a frame after the strike.

Task aud-gap-saboteur-ii. Saboteur_II $F433 `STA $D417` sits in the effects
section that a note's fetch call jumps over (`$F097` .. `JMP $F480`), exactly
as the cutoff accumulator's write does (`test_classic_sweep_block.py`). The
original's routing byte therefore changes on the call AFTER the strike's
frame: traced with siddump on the original (12585 frames), all 400 routing
edges stand one frame after the filtered voice's gate-on edge, 300 of 300 on
each side checked. Ours wrote the params row on the strike call, so the filter
circuit opened and closed a frame early on every note (`passband_agree` .882,
800 of 6800 frames; replay hybrid: swapping our $D417 into the original's
registers costs .0034 of `aud`).

The head is `m` held calls and then the params row, so the params land on the
first call of the next frame whichever of the `m` calls the strike fell on, and
the cutoff keeps the timing it had (the params row is combined with the
set-cutoff row on the same call, as before).
"""
from __future__ import annotations

import json
import pathlib

import pytest

from h2g import goatwriter as G
from h2g.goatwriter import (FILT_SET_CUTOFF, FILT_SET_PARAMS, FILT_STOP,
                            _classic_sweep_block)
from test_filter_absent_four import gt_filter_calls

from corpus import CORPUS, needs_corpus

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def params_call(entries, start=1, calls=40):
    """The 0-based play call on which a `FILT_SET_PARAMS` row executes first,
    from the same transcription of player.s `mt_filtstep` that
    `gt_filter_calls` is. None if no call reaches one."""
    left = [a for a, _ in entries] + [0]
    right = [b for _, b in entries] + [0]
    step, time = start, 0

    def next_step(k):
        return right[k] if left[k] == FILT_STOP else k + 1

    for call in range(calls):
        if not step:
            continue
        if time:
            time -= 1
            if not time:
                step = next_step(step)
        else:
            lf = left[step - 1]
            if lf == FILT_SET_CUTOFF:
                step = next_step(step)
            elif lf < 0x80:
                time = lf - 1
                if not time:
                    step = next_step(step)
            else:
                return call
    return None


def _block(m, lag, per_call=4, calls=40):
    return _classic_sweep_block(0x10, 0xF4, 0x20, per_call, m, calls,
                                lag=lag)


@pytest.mark.parametrize("m", [1, 2, 3, 4])
def test_the_params_row_waits_out_the_strike_frame(m):
    """SABOTAGE TARGET: `_strike_lag_head` returning the old `m + 1` params
    rows puts the params on call 0 again."""
    assert params_call(_block(m, False)) == 0
    assert params_call(_block(m, True)) == m


@pytest.mark.parametrize("m", [1, 2, 3, 4])
def test_the_cutoff_keeps_its_timing(m):
    """The held head spends the same `m + 1` calls the params rows did, so the
    first stepped value lands on the call it always did."""
    old = gt_filter_calls(_block(m, False), 1, 6 * m, cutoff=0x77)
    new = gt_filter_calls(_block(m, True), 1, 6 * m, cutoff=0x77)
    assert new == old


@pytest.mark.parametrize("m", [2, 3])
def test_the_head_is_a_hold_then_one_params_row(m):
    head = _block(m, True)[:2]
    assert head == [(m, 0x00), (FILT_SET_PARAMS | 0x10, 0xF4)]
    assert _block(m, False)[:m + 1] == [(FILT_SET_PARAMS | 0x10, 0xF4)] * (m + 1)


def _saboteur(**extra):
    import fidelity as F
    from h2g.convert import convert
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = F._preset_opts(doc, "Saboteur_II.sid")
    opts.pop("filter_strike_lag", None)
    opts.update(extra)
    import songview
    return songview.parse_sng(
        convert(str(CORPUS / "Saboteur_II.sid"), log=lambda m: None, **opts))


@needs_corpus
def test_saboteur_ii_filter_programs_open_with_the_held_strike_frame():
    """Every program of the filter table (the three sweeps and the clearing
    record) starts on a held strike frame (`m` = 3) and its params row is the
    old one, only later."""
    off = _saboteur(filter_strike_lag=False).tables["FTBL"]
    on = _saboteur(filter_strike_lag=True).tables["FTBL"]
    assert off != on
    assert on.count((3, 0x00)) >= 2, on
    # every params row of the old table survives, once
    old_params = [r for r in off if r[0] >= FILT_SET_PARAMS and r[0] != FILT_STOP]
    new_params = [r for r in on if r[0] >= FILT_SET_PARAMS and r[0] != FILT_STOP]
    assert sorted(set(old_params)) == sorted(set(new_params))
    assert len(new_params) < len(old_params)         # 1 a program, not m + 1


def test_the_option_is_off_by_default_and_never_an_always_key():
    import inspect
    from h2g.convert import convert
    assert inspect.signature(convert).parameters[
        "filter_strike_lag"].default is False
    import presets
    assert "filter_strike_lag" in presets.EXCLUDED_FROM_ALWAYS

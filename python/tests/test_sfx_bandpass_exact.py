"""The sfx drum's filter program written frame for frame at -S1.

Pandora `$F81E`: the drum's fire block writes `$60 -> $D416` and `$2F -> $D418`
for ONE frame every `period` frames while the filter accumulator keeps stepping
underneath. `_sfx_bandpass_block` (the spread loop) leaves two defects where
the sweep is the classic accumulator, measured on Pandora with `siddump`
against the original, `-t 180`, shipped preset plus `sfx_drum_bandpass`:

* it opens `[params][set start cutoff]`, so the note's START cutoff reaches the
  chip a frame early (ours `0 64 64 64 58 52`, the original `0 0 96 56 52 48`),
* and spreading the period's travel over the calls the params rows leave free
  steps `-6` where the player steps `-4`, so the sweep runs behind it,
* and it never writes the drum's `$60`, so the hit frame carries the sweep.

`_sfx_bandpass_exact_block` writes the program as the player computes it. The
drum's blip is `[params blip][set $D416 immediate]` (ONE call, gplay.c:265-275),
the restore `[params passband][set cutoff + n * step]`, the rest modulation, and
the hits are unrolled over the accumulator's cycle, closed by a `$FF` jump.
"""
import json
import pathlib
import sys
from math import gcd

import pytest

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import _detect_tables, convert              # noqa: E402
from h2g.detect import find_sfx_drum_bandpass                # noqa: E402
from h2g.goatwriter import (FILT_SET_CUTOFF, FILT_SET_PARAMS,  # noqa: E402
                            FILT_STOP, GT_MAX_FILT, _filter_entries)
from h2g.goatwriter import filters as _filters               # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402
from songview import parse_sng                               # noqa: E402
from test_sfx_drum_bandpass import (BP, LP, RES, _opts, _trace,   # noqa: E402
                                    needs_gt2reloc, needs_presets,
                                    needs_siddump, run_filter)

BLIP = 0x60


def exact(step=0xFC, period=8, first_hit=1, cutoff=0x40, at=1, limit=GT_MAX_FILT):
    return _filters._sfx_bandpass_exact_block(
        LP, BP, RES, cutoff, step, period, first_hit, at, BLIP, limit)


def player(step, period, first_hit, cutoff, calls):
    """(passband, cutoff) of call n, n = 1..calls, as the player writes it:
    the accumulator steps every call from call 2 (call 1 holds the strike),
    and the drum overwrites the hit's call with its own blip."""
    signed = step - 256 if step >= 0x80 else step
    out = []
    for n in range(1, calls + 1):
        hit = n >= first_hit + 1 and (n - first_hit - 1) % period == 0
        if hit:
            out.append((BP, BLIP))
        else:
            out.append((LP, (cutoff + (n - 1) * signed) & 0xFF))
    return out


SHAPES = [(0xFC, 8, 1), (0xFC, 8, 2), (0xFC, 8, 4), (0xFE, 8, 1),
          (0xFC, 6, 1), (0xFD, 8, 1), (0x04, 8, 3), (0x00, 6, 1)]


@pytest.mark.parametrize("step,period,first_hit", SHAPES)
def test_the_program_is_the_players_frame_for_frame(step, period, first_hit):
    """SABOTAGE TARGET: the restore value (`cutoff + call * signed`), the hit's
    set-cutoff row, the head's hold. Every call from 2 on, over several
    cycles of the accumulator, equals the model."""
    rows = exact(step, period, first_hit, limit=10 ** 6)
    assert rows is not None
    calls = 5 * len(rows) * period
    run = run_filter(rows, 1, calls)
    want = player(step, period, first_hit, 0x40, calls)
    got = [(t, c) for t, c, _ in run]
    # Call 1 holds whatever the previous program left (`run_filter` starts at
    # zero), so the comparison starts at call 2.
    assert got[1:] == want[1:], next(
        (n + 2, g, w) for n, (g, w) in enumerate(zip(got[1:], want[1:]))
        if g != w)
    assert all(c == RES for _, _, c in run)


def test_the_hit_frame_carries_the_drums_own_cutoff():
    """SABOTAGE TARGET: dropping the `$D416` row. The old block never wrote it."""
    rows = exact()
    at = rows.index((FILT_SET_PARAMS | BP, RES))
    assert rows[at + 1] == (FILT_SET_CUTOFF, BLIP)


def test_the_start_cutoff_is_not_written_on_the_strike_call():
    """SABOTAGE TARGET: the head. The player never writes a note's start
    cutoff (`_classic_sweep_block`): the first row is a params row alone."""
    rows = exact()
    assert rows[0] == (FILT_SET_PARAMS | LP, RES)
    assert rows[1][0] == FILT_SET_PARAMS | BP
    assert (FILT_SET_CUTOFF, 0x40) not in rows


def test_the_cycle_is_the_accumulators_and_the_jump_closes_it():
    """Pandora's -4 a frame over an 8-frame period is -32 a hit: back where it
    started after 8 hits, four rows and a modulation row each."""
    rows = exact(0xFC, 8)
    hits = [i for i, r in enumerate(rows) if r == (FILT_SET_PARAMS | BP, RES)]
    assert len(hits) == 8
    assert rows[-1] == (FILT_STOP, 2)
    # a travel of 0 mod 256 is a one-hit loop
    assert len([r for r in exact(0x00, 6) if r == (FILT_SET_PARAMS | BP, RES)]) == 1
    # an odd travel needs the whole 256
    cycle = 256 // gcd(256, (8 * 3) & 0xFF)
    assert len([r for r in exact(0x03, 8, limit=10 ** 6)
                if r == (FILT_SET_PARAMS | BP, RES)]) == cycle


def test_a_cycle_that_does_not_fit_returns_none():
    """SABOTAGE TARGET: the budget. The caller then keeps the spread loop."""
    full = exact(0xFC, 8)
    assert exact(0xFC, 8, limit=len(full)) is not None
    assert exact(0xFC, 8, limit=len(full) - 1) is None
    assert exact(0x03, 8) is None                    # 32 hits: ~160 rows


def test_a_period_under_three_has_no_restore_run():
    assert exact(0xFC, 2) is None


def _read(stem):
    return _detect_tables(load_sid(str(CORPUS / f"{stem}.sid")), lambda m: None)


@needs_corpus
@needs_presets
def test_pandoras_drum_programs_are_the_exact_ones():
    """The drum records Pandora filters share ONE exact program (the same
    blip, first hit, resonance and step), not three spread loops: eight
    `[params BP][set $60]` pairs, one per hit of the accumulator's cycle, and
    no `$40` start cutoff."""
    opts = {**_opts("Pandora"), "sfx_drum_bandpass": True}
    rows = parse_sng(convert(str(CORPUS / "Pandora.sid"), log=lambda m: None,
                             **opts)).tables["FTBL"]
    blips = [i for i, r in enumerate(rows) if r == (FILT_SET_PARAMS | BP, 0xF4)]
    assert len(blips) == 8, len(blips)
    assert all(rows[i + 1] == (FILT_SET_CUTOFF, BLIP) for i in blips)
    assert (FILT_SET_CUTOFF, 0x40) not in rows
    assert len(rows) <= GT_MAX_FILT


@needs_corpus
@needs_presets
def test_a_table_too_small_for_the_cycle_keeps_the_spread_loop(monkeypatch):
    """SABOTAGE TARGET: the fallback in `_filter_entries_once`. Where the cycle
    does not fit, the old block is written, and the old block carries no `$60`."""
    sid, det = _read("Pandora")
    plain, ptrs = _filter_entries(sid, det, det.instr_used, 1, 1, set())
    plan = {i: (BP, 1) for i in ptrs
            if sid.data[det.instr_start + i * det.instr_stride + 7] & 0x80}
    assert plan
    rows, _ = _filter_entries(sid, det, det.instr_used, 1, 1, set(),
                              sfx_blips=plan)
    assert (FILT_SET_CUTOFF, BLIP) in rows
    old = _filters._sfx_bandpass_exact_block
    monkeypatch.setattr(_filters, "_sfx_bandpass_exact_block",
                        lambda *a, **k: None)
    # the prefix block (test_sfx_bandpass_prefix.py) is the next fallback
    monkeypatch.setattr(_filters, "_sfx_bandpass_prefix_block",
                        lambda *a, **k: None)
    rows_old, _ = _filter_entries(sid, det, det.instr_used, 1, 1, set(),
                                  sfx_blips=plan)
    assert (FILT_SET_CUTOFF, BLIP) not in rows_old
    assert rows_old != rows
    assert old is not None


@needs_corpus
@needs_presets
@needs_siddump
@needs_gt2reloc
def test_pandoras_hit_frame_cutoff_is_the_drums_in_the_trace(tmp_path):
    """Against the real player: on every BP frame of ours the chip's cutoff
    high byte is `$60`, the drum's own write, as in the original."""
    orig, on = _trace("Pandora", True, tmp_path)
    frames = 2000
    band_o = fidelity.register_timeline(orig.filter.passband_events, frames)
    band_u = fidelity.register_timeline(on.filter.passband_events, frames)
    cut_o = fidelity.register_timeline(orig.filter.cutoff_events, frames)
    cut_u = fidelity.register_timeline(on.filter.cutoff_events, frames)
    bp_o = [i for i, b in enumerate(band_o) if b == 2]
    bp_u = [i for i, b in enumerate(band_u) if b == 2]
    assert len(bp_o) > 100 and len(bp_u) > 100
    assert sum(1 for i in bp_o if cut_o[i] >> 8 == BLIP) >= 0.95 * len(bp_o)
    assert sum(1 for i in bp_u if cut_u[i] >> 8 == BLIP) >= 0.95 * len(bp_u)

"""`pulse_lo_phase` for the FOLDED accumulate pulse engine (goatwriter.lo_fold_phase).

The folded player (Chimera `$C412 LDA $C662,Y / ADC $C646 / ORA #$40 /
STA $C662,Y`; Crazy_Comets, Human_Race, ...) keeps the pulse low byte IN THE
INSTRUMENT RECORD and a note fetch only copies it out, so a note opens on the
width the record's sweep had reached. `pulse._pulse_lo_fold_program` restarts
the sweep at the record's own width at every note.

MEASURED (aud-gap-crazy-comets, fidelity.py -t 180 --presets <copy with
`pulse_lo_phase` on Crazy_Comets> --sound --baseline build/fidelity.json):
Crazy_Comets aud .9278 -> .9336, poff 96% -> 98%, pul 8263 -> 8258 (original
7717), wave 99.926% -> 99.930%; no printed column falls. The replay floor gap
(the original's own registers through the same renderer) was +.0134, of which
the voice-2 pulse width is worth +.0067 and voice-0 frequency (the closed note
rise / vibrato work) +.0048.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pulse_phase import (_corpus_and_presets,  # noqa: E402
                              _play_pulse_table)

from h2g.goatwriter import (PulseLoFoldSim, is_lo_fold_record,  # noqa: E402
                            lo_fold_params, lo_fold_phase_block)
from h2g.goatwriter import _run  # noqa: E402


# --------------------------------------------------------------------------
# The model and the table, with no corpus
# --------------------------------------------------------------------------

def _widths(width: int, rate: int, fold: int, ticks: int) -> list:
    out, lo = [], width & 0xFF
    for _ in range(ticks):
        out.append((width & 0xF00) | lo)
        lo = ((lo + rate) & 0xFF) | fold
    return out


def test_the_sim_adds_the_rate_then_ors_the_fold_into_the_low_byte():
    sim = PulseLoFoldSim(0x178, 8, 0x40)
    sim.advance(1)
    assert sim.width == 0x1C0            # $78 + 8 = $80, | $40 = $C0
    sim.advance(5)
    assert sim.width == 0x1E8
    sim.advance(2, skip_first=True)      # the fetch tick does not step it
    assert sim.width == 0x1F0
    sim.advance(2)                       # $F8, then $100 | $40 -> $40, hi kept
    assert sim.width == 0x140
    assert sim.clone().width == 0x140 and sim.phase() == (0x140, +1)


@pytest.mark.parametrize("rate,seed", [(8, 0x140), (2, 0x1C0), (5, 0x2F3),
                                        (0x18, 0x155)])
def test_every_phase_entry_plays_the_players_widths_a_call_a_tick(rate, seed):
    """Each entry the block indexes plays, from its own width and over 400
    ticks (folds and wraps included), the width the player's accumulator
    holds -- the table never leaves the high byte the note set."""
    fold = 0x40
    want = {((seed & 0xF00) | lo, +1) for lo in range(0x40, 0x100, 7)}
    want.add((seed, +1))
    rows, index = lo_fold_phase_block(0, 1, want, seed, rate, fold)
    ticks = 400
    for (num, w, d), at in index.items():
        got = _play_pulse_table(rows, at, ticks)
        assert got == _widths(w, rate, fold, ticks), (hex(w), rate)


def test_a_phase_that_is_a_jump_state_shares_its_segment_and_the_rest_are_heads():
    rate, fold = 8, 0x40
    n, nxt = _run(0x78, rate, fold)
    assert (n, nxt) == (0, 0xC0)         # $78 + 8 folds at once
    rows, index = lo_fold_phase_block(5, 1, {(0x1C0, +1), (0x150, +1)},
                                      0x140, rate, fold)
    # $1C0 is where a fold lands: one segment, entered by name and by jump
    assert index[(1, 0x1C0, +1)] > 5
    jumps = [r for r in rows if r[0] == 0xFF]
    assert jumps and all(5 < j[1] <= 5 + len(rows) for j in jumps)


def test_the_phase_table_is_thinned_to_the_laid_entries_not_dropped():
    want = {(0x140 + 8 * k, +1) for k in range(8)}
    full, fidx = lo_fold_phase_block(0, 1, want, 0x140, 8, 0x40)
    thin, tidx = lo_fold_phase_block(0, 1, want, 0x140, 8, 0x40, laid=2)
    assert len(thin) <= len(full)
    assert set(tidx) == set(fidx)        # every phase still names an entry
    assert len({v for v in tidx.values()}) <= 2 * 2 + 2


# --------------------------------------------------------------------------
# The reading, on the corpus
# --------------------------------------------------------------------------

def _load(name):
    corpus, doc = _corpus_and_presets()
    path = corpus / name
    if not path.exists():
        pytest.skip(f"{name} not in the corpus here")
    from h2g import detect, sidfile
    sid = sidfile.load_sid(str(path))
    return path, doc, sid, detect.detect(sid, lambda *_: None)


def test_only_the_zero_vibrato_record_is_read_as_exact_on_crazy_comets():
    """Crazy_Comets records 3, 5, 6 carry the folded engine; record 3's
    vibrato byte (+5) is 0 and the carry the `ADC rate` meets is clear, 5 and 6
    carry a vibrato byte of 2 (a carry the walk does not model: the plan opened
    7 of 78 notes on the player's width, record 3's 657 of 657)."""
    _, _, sid, det = _load("Crazy_Comets.sid")
    assert det.pulse_lo_fold == 0x40 and det.triangle_vibrato == 5
    folded = [i for i in range(det.instr_used) if is_lo_fold_record(sid, det, i)]
    assert folded == [2]                 # instrument 3 (compact numbering)
    assert lo_fold_params(sid, det, 2, 1) == (0x170, 8, 0x40)
    assert lo_fold_params(sid, det, 4, 1) is None       # +5 = 2
    assert lo_fold_params(sid, det, 5, 1) is None       # +5 = 2
    # -S2: 4 a call, laid in ramped chunks (tests/test_lo_fold_ramp.py)
    assert lo_fold_params(sid, det, 2, 2) == (0x170, 8, 0x40)


def test_a_player_with_an_outer_gate_is_declined():
    for name in ("Game_Killer.sid", "Ninja.sid"):
        _, _, sid, det = _load(name)
        assert det.pulse_lo_fold
        assert all(lo_fold_params(sid, det, i, 1) is None
                   for i in range(det.instr_used)), name


def test_the_plain_accumulate_reading_still_declines_the_folded_player():
    from h2g.goatwriter import lo_params
    _, _, sid, det = _load("Crazy_Comets.sid")
    assert all(lo_params(sid, det, i, 1) is None for i in range(det.instr_used))


def _convert(name, doc, log=None, **kw):
    import fidelity
    from h2g.convert import convert
    opts = fidelity._preset_opts(doc, name)
    opts.update(kw)
    return convert(str(_corpus_and_presets()[0] / name),
                   log=log or (lambda m: None), **opts)


def test_the_option_needs_pulse_phase_and_is_off_by_default():
    _, doc, _, _ = _load("Crazy_Comets.sid")
    base = _convert("Crazy_Comets.sid", doc, pulse_lo_phase=False)
    # adopted on Crazy_Comets in presets.json (v0.5.725): the shipped build is the option's
    assert _convert("Crazy_Comets.sid", doc) == \
        _convert("Crazy_Comets.sid", doc, pulse_lo_phase=True)
    assert _convert("Crazy_Comets.sid", doc, pulse_phase=False,
                    pulse_lo_phase=True) == \
        _convert("Crazy_Comets.sid", doc, pulse_phase=False)
    assert _convert("Crazy_Comets.sid", doc, pulse_lo_phase=True) != base


def test_the_option_lays_the_phases_of_instrument_three_inside_the_table():
    _, doc, _, _ = _load("Crazy_Comets.sid")
    logs: list = []
    _convert("Crazy_Comets.sid", doc, log=logs.append, pulse_lo_phase=True)
    assert any("instrument 3: the folded engine's 16 phases laid as" in m
               for m in logs), logs
    assert not any("PULSE TABLE FULL" in m or "NEEDS MORE TABLE ROWS" in m
                   for m in logs), logs


def test_a_plain_accumulate_player_has_no_folded_sims():
    """Master_of_Magic ships `pulse_lo_phase` for the PLAIN accumulate engine
    (`goatwriter.lo_phase`); the folded reading plans none of its records."""
    from h2g.goatwriter import lo_fold_sims
    _, _, sid, det = _load("Master_of_Magic.sid")
    assert det.pulse_lo_base >= 0 and not det.pulse_lo_fold
    assert lo_fold_sims(sid, det, 0, 1) == {}
    assert not any(is_lo_fold_record(sid, det, i) for i in range(det.instr_used))


def test_the_plan_opens_on_the_originals_width_paired_by_note():
    """Crazy_Comets record 3 (instrument 3), voice 2, paired by note name
    against the original's siddump: every paired note opens on the plan's
    width. A change to the sim's step or fold, its fetch tick or the walk's
    clock moves it."""
    from test_pulse_lo_phase import _exact_lo
    assert _exact_lo("Crazy_Comets.sid", 180, 0, {3}) == {2: (657, 657)}

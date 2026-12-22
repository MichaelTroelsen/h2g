"""`pulse_lo_phase` for an accumulate record whose rate one modulation row
cannot carry in a call (Hunter_Patrol's records 14 and 15, rates $99 and $91).

A pulse-table modulation row moves the width by a SIGNED byte a call, so at
one play call a tick a rate above $7F was declined (`lo_params`) and the two
records, sounded together by voices 0 and 1 for 1327 frames of the first 180 s,
kept the ordinary sweep (`$180 -> $1FF -> $27E`, hi nibble 1-2) where the
player sweeps the low byte alone through $100..$1FF in strides of +145 and
-111. Their legs are now SPELLED, a set-width row per call as
`pulse._ramp_rows` spells a triangle step, and the rescue grid is the finest
power of two at which every spelled record fits together, each cell shown by
its centre (the map from a cell's floor falls into the cell at 0 and stays).

MEASURED (aud-gap-hunter-patrol-r2, fidelity.py -t 180 --presets --sound
--baseline build/fidelity.json; figures historical): Hunter_Patrol aud .9514
-> .9527, loud .9829 -> .9834, poff 89% -> 91%; mean |pw error| over the
frames each record sounds, voice 0 record 14 105.5 -> 38.3, voice 1 record 15
148.1 -> 62.1.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pulse_phase import (_corpus_and_presets,  # noqa: E402
                              _play_pulse_table)

from h2g.goatwriter import lo_phase, lo_phase_block  # noqa: E402


@pytest.mark.parametrize("rate, multiplier, want", [
    (0x99, 1, True), (0x91, 1, True), (0x7F, 1, False), (0x80, 1, True),
    (0x99, 2, False), (0x7F, 2, False)])
def test_spelled_is_a_step_one_call_cannot_carry(rate, multiplier, want):
    assert lo_phase.spelled(rate, multiplier) is want


def test_a_spelled_leg_is_a_set_row_a_tick_and_no_wrap_before_the_last():
    # lo $32 + $91 = $C3 shows on the tick after, and $C3 + $91 wraps
    assert lo_phase._lo_leg_rows(0x32, 0x91, 1, 2, 0x100) == [(0x81, 0xC3)]
    # lo $C8 wraps at once: one tick, nothing between
    assert lo_phase._lo_leg_rows(0xC8, 0x91, 1, 1, 0x100) == []


@pytest.mark.parametrize("rate", [0x91, 0x99])
@pytest.mark.parametrize("grid", [32, 64])
def test_a_spelled_block_plays_the_players_ticks_and_lands_on_cell_centres(
        rate, grid):
    seed = 0x180
    want = {(0x100 | lo, +1) for lo in range(0, 256, 5)} | {(seed, +1)}
    rows, index = lo_phase_block(0, 1, want, seed, rate, 1, grid)
    ticks = 80
    for (_n, w, _d), at in index.items():
        got = _play_pulse_table(rows, at, ticks)
        assert all(x >> 8 == 1 for x in got)          # the high nibble stays
        lo = (w & 0xFF) // grid * grid + grid // 2    # the cell's centre
        assert got[0] == 0x100 | lo
        for a, b in zip(got, got[1:]):
            step = (b & 0xFF) - (a & 0xFF)
            if step > 0:
                assert step == rate                   # no wrap: the player's
            else:                                     # wrap: lands in a cell
                true = ((a & 0xFF) + rate) & 0xFF
                assert abs((b & 0xFF) - true) <= grid


def test_a_record_whose_rate_a_row_carries_keeps_its_floor_cells():
    want = {(0x100 | lo, +1) for lo in range(0, 256, 3)}
    rows, index = lo_phase_block(0, 1, want, 0x110, 7, 1, 7)
    for (_n, w, _d), at in index.items():
        assert _play_pulse_table(rows, at, 1)[0] == (w & 0xF00) | (
            (w & 0xFF) // 7 * 7)


def _logs(name: str, **force) -> list:
    import fidelity
    from h2g.convert import convert
    corpus, doc = _corpus_and_presets()
    path = corpus / name
    if not path.exists():
        pytest.skip(f"{name} not in the corpus here")
    logs: list = []
    opts = fidelity._preset_opts(doc, name)
    convert(str(path), log=logs.append, **{**opts, **force})
    return logs


def test_hunter_patrol_lays_records_14_and_15_on_a_shared_grid():
    logs = _logs("Hunter_Patrol.sid")
    hit = {}
    for m in logs:
        r = re.search(r"instrument (14|15): the accumulate engine's \d+ "
                      r"phase\(s\) laid as \d+ table row\(s\), one segment "
                      r"per (\d+) low-byte values", m)
        if r:
            hit[r.group(1)] = int(r.group(2))
    assert set(hit) == {"14", "15"}, logs
    assert hit["14"] == hit["15"]


def test_lo_params_reads_the_two_records():
    from h2g import sidfile, detect
    corpus, _doc = _corpus_and_presets()
    path = corpus / "Hunter_Patrol.sid"
    if not path.exists():
        pytest.skip("Hunter_Patrol not in the corpus here")
    sid = sidfile.load_sid(str(path))
    det = detect.detect(sid, lambda *a: None)
    assert lo_phase.lo_params(sid, det, 13, 1) == (0x200, 0x99)
    assert lo_phase.lo_params(sid, det, 14, 1) == (0x180, 0x91)

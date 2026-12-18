"""`pulse_lo_phase` on a player whose triangle engine has no record, and the
coarse grid for a record whose exact phases do not fit the table.

Hunter_Patrol's player has the triangle engine (`det.pulse_tri_hi` 14) but not
one record that sweeps it: every record that moves its width is an accumulate
one (effect bit $08). `convert` gated the accumulate walk on the triangle walk
having a record (`sims and not bounds_sims`), so `pulse_lo_phase` was inert on
it, and `build_pulse_phase_table` returned None for a plan that was all
accumulate records. Record 2 (rate $07, +5 byte zero) opens 552 notes of voice
2 on 199 of the 256 low bytes -- 594 rows exact against the 184 the table had
left -- so the block is laid one segment per rate step (`lo_phase_block`'s
`grid`), the width at most one tick's movement under the player's.

MEASURED (aud-gap-hunter-patrol, fidelity.py -t 180 --presets <copy with
`pulse_phase` and `pulse_lo_phase` on Hunter_Patrol> --sound --baseline
build/fidelity.json): Hunter_Patrol aud .9411 -> .9485, pspan .97 -> 1.00, wave
and every other printed column unchanged; Zoids (ships `pulse_lo_phase`, its
instrument 3 asks 866 rows exact) aud .9431 -> .9450, pspan .95 -> .98.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pulse_phase import (_corpus_and_presets,  # noqa: E402
                              _play_pulse_table)

from h2g.goatwriter import lo_phase_block  # noqa: E402


def _widths(width: int, rate: int, ticks: int) -> list:
    out, lo = [], width & 0xFF
    for _ in range(ticks):
        out.append((width & 0xF00) | lo)
        lo = (lo + rate) & 0xFF
    return out


@pytest.mark.parametrize("multiplier", [1, 2])
def test_a_grid_block_opens_each_phase_on_the_segment_at_or_below_it(multiplier):
    rate, seed = 7, 0x180
    want = {(0x100 | lo, +1) for lo in range(0, 256, 3)} | {(seed, +1)}
    exact, _ = lo_phase_block(0, 1, want, seed, rate, multiplier)
    rows, index = lo_phase_block(0, 1, want, seed, rate, multiplier, rate)
    assert len(rows) < len(exact)
    ticks = 120
    for (num, w, d), at in index.items():
        snapped = (w & 0xFF) // rate * rate
        assert 0 <= (w & 0xFF) - snapped < rate
        got = _play_pulse_table(rows, at, ticks * multiplier)
        assert got[::multiplier] == _widths((w & 0xF00) | snapped, rate, ticks)
        assert all(x >> 8 == w >> 8 for x in got)


def test_grid_one_is_the_exact_block():
    want = {(0x100 | lo, +1) for lo in range(0, 256, 5)}
    assert lo_phase_block(4, 1, want, 0x110, 0x10, 2) == \
        lo_phase_block(4, 1, want, 0x110, 0x10, 2, 1)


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


def test_hunter_patrol_lays_its_accumulate_record_on_the_rate_grid():
    logs = _logs("Hunter_Patrol.sid", pulse_phase=True, pulse_lo_phase=True)
    hit = [m for m in logs if re.search(
        r"instrument 3: the accumulate engine's \d+ phase\(s\) laid as "
        r"\d+ table row\(s\), one segment per 7 low-byte values", m)]
    assert hit, logs
    assert any("CMD_SETPULSEPTR on" in m for m in logs)


def test_hunter_patrol_without_the_option_is_untouched():
    logs = _logs("Hunter_Patrol.sid", pulse_phase=True, pulse_lo_phase=False)
    assert not any("accumulate engine" in m for m in logs)


def test_a_record_that_fits_exact_keeps_its_rows_over_one_that_fits_only_coarsely():
    """Zoids: instrument 3 asks 866 rows exact, instrument 6 asks 81. The
    exact one is laid first; the coarse one takes what is left."""
    logs = _logs("Zoids.sid")
    assert any("instrument 6: the accumulate engine's 32 phase(s) laid as 81 "
               "table row(s)" in m and "one segment" not in m
               for m in logs), logs
    assert any("instrument 3:" in m and "one segment per" in m
               for m in logs), logs

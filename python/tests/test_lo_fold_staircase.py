"""`pulse_lo_phase` for the folded accumulate on a clock of several calls a
tick (`goatwriter.lo_fold_phase.lo_fold_grid`).

Game_Killer packs at -S9 over an outer gate that skips one frame in ten, so an
original tick is 10 of our calls, and its records 3 and 9 add 1 to a pulse low
byte kept in the record (`$0A31 LDY $0C7E / LDA $0C8D,Y / ADC $0C6F / ORA #$40
/ STA $0C8D,Y`). No modulation row spells 0.1 a call, so the loop is laid as a
staircase every chunk of which is an entry point.

MEASURED (aud-gap-game-killer, fidelity.py -t 180 --presets <copy with
`pulse_lo_phase` on Game_Killer> --sound against build/fidelity.json): aud
.9363 -> .9423, loud .9828 -> .9831, loudness ratio .987 -> .996, pulse offset
.869 -> .915, pulse span .950 -> .955, pulse changes 16948 -> 12481 (original
14278); no printed column falls.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pulse_phase import (_corpus_and_presets,  # noqa: E402
                              _play_pulse_table)

from h2g.goatwriter.lo_fold_phase import (_orbit_runs,  # noqa: E402
                                          lo_fold_grid)


def _widths(lo: int, rate: int, ticks: int, hi: int = 0x100) -> list:
    out = []
    for _ in range(ticks):
        out.append(hi | lo)
        lo = ((lo + rate) & 0xFF) | 0x40
    return out


def test_the_loop_is_cut_where_a_tick_is_not_a_plain_step():
    assert sorted(_orbit_runs(0x7A, 1, 0x40)) == [list(range(0x40, 0x80)),
                                                  list(range(0xC0, 0x100))]
    assert _orbit_runs(0x00, 1, 0x40) is None      # never comes round again


@pytest.mark.parametrize("room,grain", [(257, 1), (129, 2), (65, 4)])
def test_the_staircase_takes_the_finest_grain_that_fits(room, grain):
    """Two records on one loop share the rows; from every planned phase the
    table holds, on every tick of two laps at 10 calls a tick, a width the
    player's sweep held or holds within two grains of that tick (the entry's
    place in its chunk, plus the chunk showing its middle)."""
    want = {(0x100 | lo, +1) for lo in (0x40, 0x4B, 0x7A, 0x7F, 0xC0, 0xFF)}
    records = {0: (3, want, (0x17A, 1, 0x40)), 1: (9, want, (0x168, 1, 0x40))}
    rows, index, got_grain = lo_fold_grid(20, records, room, 10)
    assert got_grain == grain and len(rows) <= room
    assert {(9, w, d): at for (_n, w, d), at in index[0].items()} == index[1]
    table = [(0, 0)] * 20 + rows
    ticks = 260
    for (_num, w, _d), at in index[0].items():
        got = _play_pulse_table(table, at, ticks * 10)[::10]
        theirs = _widths(w & 0xFF, 1, ticks + grain)
        theirs = [theirs[0]] * (2 * grain) + theirs
        for tick, mine in enumerate(got):
            assert mine in theirs[tick:tick + 3 * grain + 1] or (
                tick < 2 * grain and abs(mine - theirs[0]) <= grain), \
                (hex(w), tick, hex(mine))


def test_no_room_for_one_chunk_a_run_declines():
    want = {(0x17A, +1)}
    assert lo_fold_grid(0, {0: (3, want, (0x17A, 1, 0x40))}, 3, 10) is None


# --------------------------------------------------------------------------
# The reading, on the corpus
# --------------------------------------------------------------------------

def _game_killer():
    corpus, doc = _corpus_and_presets()
    path = corpus / "Game_Killer.sid"
    if not path.exists():
        pytest.skip("Game_Killer.sid not in the corpus here")
    return path, doc


def test_game_killers_slow_folded_records_are_read_at_ten_calls_a_tick():
    path, _ = _game_killer()
    from h2g import detect, sidfile
    from h2g.goatwriter import lo_fold_params
    from h2g.goatwriter.lo_fold_phase import calls_per_tick
    sid = sidfile.load_sid(str(path))
    det = detect.detect(sid, lambda *_: None)
    assert calls_per_tick(sid, 9) == 10
    assert calls_per_tick(sid, 1) is None          # 10/9: not whole
    assert lo_fold_params(sid, det, 3, 9) == (0x17A, 1, 0x40)
    assert lo_fold_params(sid, det, 9, 9) == (0x168, 1, 0x40)
    assert lo_fold_params(sid, det, 6, 9) is None  # rate $99: a row can't
    assert lo_fold_params(sid, det, 3, 1) is None


def test_the_shipped_table_sweeps_record_three_with_the_originals_fold():
    """End to end: record 3's instrument opens on a block that walks the
    player's `lo = (lo + 1) | $40` at a step every 10 calls, and its notes
    enter it at many phases."""
    path, doc = _game_killer()
    import fidelity
    from h2g.convert import convert
    from songview import parse_sng
    opts = fidelity._preset_opts(doc, path.name)
    opts["pulse_lo_phase"] = True
    logs: list = []
    song = parse_sng(convert(str(path), log=logs.append, **opts))
    assert any("folded engine at 10 calls a tick: 2 record(s) laid as "
               "staircases of 2 tick(s)" in m for m in logs), logs
    instr = next(i for i in song.instruments
                 if i.name.endswith(":00-01-08") and i.ad == 0x0A)
    table = [tuple(row) for row in song.tables["PTBL"]]
    got = _play_pulse_table(table, instr.pulse_ptr, 2000)[::10]
    want = _widths(0x7A, 1, 200)
    near = sum(abs(a - b) <= 1 for a, b in zip(got, want))
    assert near >= 196, (near, got[:12], want[:12])
    assert max(got) >= 0x1C0 and min(got) >= 0x140     # folded, never $00-$3F
    entries = {pat[k + 3] for pat in song.patterns
               for k in range(0, len(pat) - 3, 4)
               if pat[k + 2] == 9}                     # CMD_SETPULSEPTR
    lo, hi = instr.pulse_ptr - 64, instr.pulse_ptr + 64
    assert len({e for e in entries if lo <= e <= hi}) > 16

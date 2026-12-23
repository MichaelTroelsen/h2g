"""`pulse_lo_phase` for a folded accumulate whose rate is a whole number of
units a call (`goatwriter.lo_fold_phase.lo_fold_grid`).

Last_V8 and its C128 build pack at -S2 with no outer gate, and record 2 adds 8
a frame to a pulse low byte kept in the record (`$823D LDA $8533 / AND #$08`,
`$8247 LDA $85A1,Y / ADC $851A / ORA #$40 / STA $85A1,Y / STA $D402,Y`): 4 a
call. The loop's 16 states want 33 table rows at an entry each, and the shipped
tables leave 11 or 12, so the loop is cut into as many chunks as fit, each a
set row and a modulation at 4 a call: the motion inside a chunk is the
player's, only the phase a note enters on is rounded.

MEASURED (last-v8-pulse-staircase-exact-rate, fidelity.py -t 180 --presets
<copy with `pulse_lo_phase`> --sound against the same tree without it): aud
Last_V8 .9440 -> .9465, C128 .9427 -> .9469; pulse offset .949 -> .952 and
.936 -> .950.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pulse_phase import (_corpus_and_presets,  # noqa: E402
                              _play_pulse_table)

from h2g.goatwriter.lo_fold_phase import lo_fold_grid  # noqa: E402

PHASES = [0x100 | lo for lo in list(range(0x40, 0x80, 8))
          + list(range(0xC0, 0x100, 8))]


def _theirs(width: int, ticks: int) -> list:
    out, lo = [], width & 0xFF
    for _ in range(ticks):
        out.append((width & 0xF00) | lo)
        lo = ((lo + 8) & 0xFF) | 0x40
    return out


def _lay(room: int):
    want = {(w, +1) for w in PHASES}
    got = lo_fold_grid(20, {0: (3, want, (0x160, 8, 0x40))}, room, 2)
    assert got is not None
    rows, index, grain = got
    assert len(rows) <= room
    return [(0, 0)] * 20 + rows, index[0], grain


def _frames(table: list, at: int, ticks: int) -> list:
    """The width at the end of each tick of two play calls."""
    return _play_pulse_table(table, at, ticks * 2)[1::2]


def test_an_entry_a_state_plays_the_players_sweep_exactly():
    table, index, grain = _lay(33)
    assert grain == 1
    for (_num, w, _d), at in index.items():
        assert _frames(table, at, 40) == _theirs(w, 40), hex(w)


@pytest.mark.parametrize("room,entries", [(11, 5), (12, 5), (13, 6), (9, 4)])
def test_the_chunks_fill_the_room_and_move_at_the_players_rate(room, entries):
    table, index, grain = _lay(room)
    assert len(set(index.values())) == entries
    assert grain == {4: 4, 5: 4, 6: 3}[entries]
    for (_num, w, _d), at in index.items():
        got = _frames(table, at, 32)
        # Rounded on entry by at most half a chunk of steps...
        step = _theirs(0x100 | 0x40, 16)
        off = (step.index(got[0]) - step.index(w)) % 16
        assert min(off, 16 - off) <= grain // 2, (hex(w), hex(got[0]))
        # ...and from there the player's 8 a tick, never held, the only other
        # moves being a set row crossing the fold.
        moves = [b - a for a, b in zip(got, got[1:])]
        assert 0 not in moves, (hex(w), moves)
        assert sum(m == 8 for m in moves) >= 24, (hex(w), moves)


def test_last_v8s_record_two_is_laid_in_ramped_chunks():
    corpus, doc = _corpus_and_presets()
    path = corpus / "Last_V8.sid"
    if not path.exists():
        pytest.skip("Last_V8.sid not in the corpus here")
    import fidelity
    from h2g import detect, sidfile
    from h2g.convert import convert
    from h2g.goatwriter import lo_fold_params
    sid = sidfile.load_sid(str(path))
    det = detect.detect(sid, lambda *_: None)
    assert lo_fold_params(sid, det, 2, 2) == (0x160, 8, 0x40)
    opts = fidelity._preset_opts(doc, path.name)
    opts["pulse_lo_phase"] = True
    logs: list = []
    convert(str(path), log=logs.append, **opts)
    assert any("folded engine at 2 calls a tick: 1 record(s) laid as ramped "
               "chunks" in m for m in logs), logs

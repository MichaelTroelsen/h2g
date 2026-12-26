"""`regrid_phase` above 1x, and with `regrid_park`: every long row where the
original's skip counter puts it, for every pass.

Star_Paws (-S2) runs two-frame rows under `DEC $B712 / BPL / LDA #$7F`, so one
frame in 128 is skipped and the rows lasting 3 frames repeat every 127 rows. Its
voice 2 loops one 64-row pattern, so its orderlist can hold 127 loops, one clone
per set of long rows, and come round exactly. Measured at -t 600 before this:
6 frames late by 600 s (rows-counted debt plus the `first_rows` clone replayed
every pass); with it every one of 9294 attacks sits at the 6-frame startup lag.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.goatwriter import CMD_SETTEMPO, step_durations      # noqa: E402
from h2g.patterns import GT_END_PATTERN, regrid_phase_tempos  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pattern(rows):
    return [0x30, 1, 0, 0] * rows + [GT_END_PATTERN, 0, 0, 0]


def _tempos(patterns, track):
    """(tempo argument or None) for every row one pass of `track` plays."""
    out, times, i = [], 1, 0
    while i < len(track) and track[i] != 0xFF:
        entry = track[i]
        i += 1
        if 0xD0 <= entry < 0xE0:
            times = entry - 0xD0 + 1
        elif entry < 0xD0:
            p = patterns[entry]
            rows = []
            for r in range(len(p) // 4):
                if p[r * 4] == GT_END_PATTERN:
                    break
                rows.append(p[r * 4 + 3] if p[r * 4 + 2] == CMD_SETTEMPO
                            else None)
            out += rows * times
            times = 1
    return out


def test_above_1x_a_long_row_is_the_schedules_frames_in_calls():
    patterns = [_pattern(8)]
    tracks = [[0, 0xFF, 0], [0xFF, 0], [0xFF, 0]]
    sched = [2, 2, 2, 3, 2, 2, 2, 2]
    written, done = regrid_phase_tempos(patterns, tracks, [4],
                                        lambda k, rows: sched, multiplier=2)
    assert (written, done) == (1, [0])
    got = _tempos(patterns, tracks[0])
    assert got[3] == 6 and got[4] == 4


def test_a_base_that_is_not_the_steady_row_is_left_alone():
    patterns = [_pattern(8)]
    tracks = [[0, 0xFF, 0], [0xFF, 0], [0xFF, 0]]
    written, done = regrid_phase_tempos(patterns, tracks, [6],
                                        lambda k, rows: [2] * 8, multiplier=2)
    assert (written, done) == (0, [])
    assert len(patterns) == 1


def test_a_looping_voice_carries_a_whole_period_of_the_schedule():
    # A 16-row loop against a 24-row schedule: 3 loops come round.
    patterns = [_pattern(32), _pattern(16)]
    tracks = [[0, 0xFF, 0], [0xF0, 1, 0xFF, 0], [0xFF, 0]]
    sched = ([2] * 5 + [3] + [2] * 18) * 40
    written, done = regrid_phase_tempos(patterns, tracks, [4],
                                        lambda k, rows: sched[:rows],
                                        multiplier=2, park=True)
    assert done == [0]
    assert tracks[0] == [0, 0xFF, 0]                  # voice 1 is untouched
    assert tracks[1][0] == 0xF0 and tracks[1][-2:] == [0xFF, 1]
    got = _tempos(patterns, tracks[1])
    assert len(got) == 48
    assert [r for r, t in enumerate(got) if t == 6] == [5, 29]
    assert written == 2


@needs_corpus
def test_star_paws_long_rows_are_the_originals():
    import fidelity
    from h2g.convert import convert
    from h2g.sidfile import load_sid
    from songview import parse_sng

    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Star_Paws.sid")
    opts.update(regrid=True, regrid_park=True, regrid_phase=True)
    path = CORPUS / "Star_Paws.sid"
    song = parse_sng(convert(str(path), log=lambda m: None, **opts))

    loop = _tempos(song.patterns, song.tracks[1])
    want = [r for r, f in enumerate(step_durations(load_sid(str(path)),
                                                   len(loop))[:len(loop)])
            if f > 2]
    got = [r for r, t in enumerate(loop) if t == 6]
    assert len(loop) % 127 == 0 and len(got) == len(want) == 2 * len(loop) // 127
    # A row at a loop's edge moves one row (row 0 is the clock's, the restore
    # must stay inside the pattern); every other one is exact.
    assert all(abs(g - w) <= 1 for g, w in zip(got, want))
    assert sum(g == w for g, w in zip(got, want)) >= len(want) * 0.9
    # `first_rows`' clone heads voice 1's orderlist and would add the power-on
    # row again on every pass.
    assert opts["first_rows"] and 6 not in _tempos(song.patterns,
                                                   song.tracks[0])

"""`regrid_phase_passes`: the loop's long rows where the original's counter is.

Task `pandora-late-loss`. Pandora's row is 4 frames plus one the outer skip
counter adds every 28 rows, and its loop is 1856 rows: 8 past a whole number
of schedules, so every pass takes its long rows 8 rows further on.
`regrid_phase` stops at the restart marker and each later pass replayed the
first pass's places. The option writes voice 0's loop out once a pass.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import regrid_passes                                # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import CMD_SETTEMPO, step_durations      # noqa: E402
from h2g.patterns import (GT_END_PATTERN, GT_ORDER_RESTART, GT_REPEAT,  # noqa: E402
                          GT_TRANSPOSE_DOWN, MAX_PATTERNS)
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE, LONG, LOOP, LAPS = 4, 5, 1856, 6


def _pattern(*cells):
    rows = [[0xBD, 0, c, d] for c, d in cells]
    return [b for row in rows for b in row] + [GT_END_PATTERN, 0, 0, 0]


def test_pairs_come_out_as_they_went_in():
    plain = _pattern(*[(0, 0)] * 8)
    paired, left = regrid_passes._with_pairs(plain, [3], BASE, LONG)
    assert left == []
    assert paired[4 * 3 + 2:4 * 3 + 4] == [CMD_SETTEMPO, LONG]
    assert regrid_passes._without_pairs(paired, BASE, LONG) == (plain, 1)


def test_a_pair_inside_a_slide_gives_the_slide_back():
    slide = _pattern(*[(1, 7)] * 8)
    paired, left = regrid_passes._with_pairs(slide, [3], BASE, LONG)
    assert left == [] and paired != slide
    assert regrid_passes._without_pairs(paired, BASE, LONG) == (slide, 1)


def test_the_first_pass_debt_is_what_it_is_due_less_what_it_has():
    paired, _ = regrid_passes._with_pairs(_pattern(*[(0, 0)] * 8), [3],
                                          BASE, LONG)
    track = [0, GT_ORDER_RESTART, 0]
    sched = [LONG if r in (3, 7) else BASE for r in range(8)]
    assert regrid_passes._unplaced(track, [paired], sched, 0, 8, BASE, 1) == 1


def test_a_loop_with_no_note_is_left_alone():
    silent = _pattern((0, 0), (0, 0))
    assert not regrid_passes._sounds([silent], [bytes([0, 0xFF, 0])])
    noisy = [0x70, 0, 0, 0] + silent
    assert regrid_passes._sounds([noisy], [bytes([0, 0xFF, 0])])


def _convert(name, **force):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name + ".sid")
    opts.update(force)
    logs = []
    sng = bytes(convert(str(CORPUS / (name + ".sid")), log=logs.append,
                        **opts))
    return songview.parse_sng(sng), [str(x) for x in logs], sng


def _lap(song, voice, start=0):
    """The rows of one pass of `voice`'s orderlist from entry `start`."""
    rows, times = [], 1
    for entry in song.tracks[voice][start:]:
        if entry == GT_ORDER_RESTART:
            return rows
        if GT_REPEAT <= entry < GT_TRANSPOSE_DOWN:
            times = entry - GT_REPEAT + 1
        elif entry < MAX_PATTERNS:
            body = song.patterns[entry]
            play = []
            for at in range(0, len(body), 4):
                if body[at] == GT_END_PATTERN:
                    break
                play.append(list(body[at:at + 4]))
            rows += play * times
            times = 1
    raise AssertionError("no restart")


def _starts(rows):
    """Each row's start, in calls, as voice 0's tempo commands time it."""
    tempo, at, out = BASE, 0, []
    for _, _, cmd, data in rows:
        if cmd == CMD_SETTEMPO:
            tempo = data
        out.append(at)
        at += tempo
    return out


def _off_the_originals_frame(rows):
    """Per pass, the share of rows starting other than on the original's."""
    frames = step_durations(load_sid(str(CORPUS / "Pandora.sid")),
                            LOOP * LAPS)
    want = [sum(frames[:r]) for r in range(LOOP * LAPS)]
    got = _starts(rows[:LOOP * LAPS])
    return [sum(abs(a - b) > 0 for a, b in zip(got[k * LOOP:(k + 1) * LOOP],
                                               want[k * LOOP:(k + 1) * LOOP]))
            / LOOP for k in range(LAPS)]


@needs_corpus
def test_pandora_later_passes_take_the_originals_long_rows():
    # With the passes written last: `regrid_passes_first` puts them before
    # `vibrato_phase`, which then changes the records and the other voices.
    off, _, _ = _convert("Pandora", regrid_phase_passes=False,
                         regrid_passes_first=False)
    on, logs, _ = _convert("Pandora", regrid_phase_passes=True,
                           regrid_passes_first=False)
    assert any(f"loop written {LAPS} time(s), {LOOP} rows each" in x
               for x in logs)
    # The first pass, the other voices and every table are the same song.
    first = _lap(off, 0)
    assert _lap(on, 0)[:len(first)] == first
    assert on.tracks[1:3] == off.tracks[1:3]
    assert on.instruments == off.instruments
    assert on.tables == off.tables
    # Replaying pass 1 (off) leaves a share of each later pass a frame out.
    replayed = _off_the_originals_frame(first[:-LOOP] + first[-LOOP:] * LAPS)
    written = _off_the_originals_frame(_lap(on, 0))
    # Measured 2026-12-27: replayed .022 .290 .566 .842 .988 .993,
    # written .022 .037 .030 .030 .034 .029.
    assert min(replayed[1:]) > 0.25
    assert max(written[1:]) < 0.05


@needs_corpus
def test_a_silent_park_is_declined():
    assert (_convert("Sanxion", regrid_phase_passes=True)[2]
            == _convert("Sanxion", regrid_phase_passes=False)[2])

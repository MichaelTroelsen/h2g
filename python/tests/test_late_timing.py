"""Three clock/gate faults that only show late in a tune.

* `regrid_phase_tempos` dropped a tempo pair whose pattern had no free command
  column, and the subtune ran one frame early for good (Trans-Atlantic Balloon
  Challenge: five pairs, frames 9380-11190, and five more each lap). The pair is
  now asked of the next play.
* Knucklebusters' `$FD a b` stores into both gate counters, so the segment it
  closes is `fd_gate_frames` long and not `rows * average`: the re-sent
  `$FD 01 03` (frame 27050) after 640 rows cost two calls at -S3.
* A command-table note after a legato one (note byte bit 7) with no rest between
  strikes nothing: Chicken Song `$1182 LDA $1593,X / BMI` skips the gate-off.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import CMD_SETTEMPO, fd_gate_frames      # noqa: E402
from h2g.patterns import (CMD_TONEPORTA, GT_END_PATTERN,     # noqa: E402
                          GT_NO_NOTE,
                          _build_raw_pattern_cmdtable,
                          _compensate_fractional_rows, regrid_phase_tempos)

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASE = 3


def _pattern(rows, full=False):
    p = []
    for r in range(rows):
        p += [0x60 + r, 1, 1 if full else 0, 0x20 if full else 0]
    return p + [GT_END_PATTERN, 0, 0, 0]


def _pairs(patterns, track):
    n = 0
    for e in track:
        if e == 0xFF:
            return n
        n += sum(1 for r in range(len(patterns[e]) // 4)
                 if patterns[e][r * 4 + 2:r * 4 + 4] == [CMD_SETTEMPO, BASE + 1])
    return n


def test_a_pair_no_row_can_carry_is_asked_of_the_next_play():
    patterns = [_pattern(8, full=True), _pattern(8)]
    tracks = [[0, 1, 0xFF, 0], [0xFF, 0], [0xFF, 0]]
    sched = [BASE + 1 if r == 3 else BASE for r in range(16)]
    log = []
    regrid_phase_tempos(patterns, tracks, [BASE], lambda *a: sched, log.append)
    assert _pairs(patterns, tracks[0]) == 1, log
    assert any("1 asked of the next play" in m for m in log), log


@pytest.mark.parametrize("work,reload_,rows,frames", [
    (2, 3, 3, 8), (2, 3, 6, 16),        # 2, 3, 3 a cycle
    (2, 3, 640, 1706)])                 # 640 = 213 cycles and one 2-frame row
def test_fd_gate_frames(work, reload_, rows, frames):
    assert fd_gate_frames(work, reload_, rows) == frames


def _clock_errors(restarts):
    """Ours minus the player's, in calls, 192 rows (64 whole cycles) into each
    of two 640-row `$FD 01 03` segments of 64-row patterns."""
    mult, rows = 3, 64
    patterns = [[0x60, 1, 0, 0] + [GT_NO_NOTE, 0, 0, 0] * (rows - 1)
                + [GT_END_PATTERN, 0, 0, 0] for _ in range(20)]
    for head in (0, 10):            # what the tempo change writes there
        patterns[head][2:4] = [CMD_SETTEMPO, 8]
    track = list(range(20)) + [0xFF, 0]
    _compensate_fractional_rows(track, {0: 0, 10: 10}, {0: 8.0, 10: 8.0},
                                patterns, {}, restarts=restarts)
    at, t = [], 0
    for e in track[:20]:
        at.append(t)
        tempo = 8
        for r in range(rows):
            cmd, val = patterns[e][r * 4 + 2:r * 4 + 4]
            if cmd == CMD_SETTEMPO:
                tempo = val & 0x7F
            t += tempo
    inside = mult * fd_gate_frames(2, 3, 192)
    return (at[3] - inside,
            at[13] - mult * fd_gate_frames(2, 3, 640) - inside)


def test_a_resent_fd_owes_the_cycle_it_cut_short():
    """640 rows are 1706 frames (5118 calls) and not 5120 calls."""
    assert _clock_errors(None) == (0, 2)                    # two calls late
    first, second = _clock_errors({0: (2, 3, 3), 10: (2, 3, 3)})
    assert first == second and abs(first) <= 1


def _legato(*, tie, rest=False):
    data = bytearray(0x100)
    data[0x10:0x12] = bytes([3, 6])
    body = [0x00, 0x80 | 0x30] + ([0x41] if rest else []) + [0x00, 0x32, 0xFF]
    data[0x40:0x40 + len(body)] = bytes(body)
    return _build_raw_pattern_cmdtable(bytes(data), 0x40, 0x10, [0] * 16, 0, 3,
                                       tie=tie)


def test_a_note_after_a_legato_one_is_tied():
    second = lambda ev: [ev[i + 2:i + 4] for i in range(0, len(ev), 4)
                         if ev[i] == 0x60 + 0x32]
    assert second(_legato(tie=True)) == [[CMD_TONEPORTA, 0]]
    assert second(_legato(tie=False)) == [[0, 0]]
    assert second(_legato(tie=True, rest=True)) == [[0, 0]]


@needs_corpus
def test_trans_atlantic_drops_no_pair():
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf8"))
    name, log = "Trans-Atlantic_Balloon_Challenge.sid", []
    convert(str(CORPUS / name), log=log.append,
            **fidelity._preset_opts(doc, name))
    lines = [m for m in log if m.startswith("Re-grid (phase)")]
    assert any("5 asked of the next play" in m for m in lines), lines
    assert not any("skipped" in m for m in lines), lines

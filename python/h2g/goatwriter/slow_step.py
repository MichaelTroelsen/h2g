"""A triangle step slower than one pulse unit a call, taken as the player takes
it.

International_Karate's record 6 has rate $14: 16 units every 5 ticks, which at
-S10 behind the outer gate is 16 in 55 calls. `pulse._tri_call_speed` gives a
modulation row whole units a call and at least 1, so its sweep ran 3.4 times
too fast ($D3B where the original stands on $A50, 118 frames into a note).

The player does not glide: it holds the width and moves it `step` at once. That
is two rows, `(1, step)` and a hold, looped. The loop has no turns, so a note
that outlasts the first ascent keeps the program with the turns it had, on a
copy of its instrument.

On the finished song: the notes' lengths and the free instruments are known
there. Only the player that keeps the sweep's cells per voice and clears them
at a note (`$AF6B LDA #$00 / STA $B2E3,X / STA $B2E0,X`), whose first step is
the first tick after the fetch.
"""
from __future__ import annotations

import re
from fractions import Fraction
from typing import Dict, List, NamedTuple

from ..detect import Detection
from ..sidfile import SidFile
from . import constants as _gw_constants
from .constants import (CMD_SETTEMPO, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_MAX_PULSE_SPEED, GT_TEMPO_INSTRUMENT)
from .pulse import (_setrow, _split_ticks, _tri_call_speed_ratio,
                    _tri_exact_rate, _tri_step_delay, _tri_turns,
                    pattern_rows)
from .tempo import outer_gate_skip

_RECORD_PULSE = 3                  # an instrument record's pulse pointer

# The sweep's delay counter: `AND #$0F / DEC wait,X / BPL done / STA wait,X`.
_TRI_WAIT = re.compile(rb"\x29\x0F\xDE(..)\x10.\x9D(..)", re.DOTALL)


class SlowStep(NamedTuple):
    """One record's step: its width, the step, our calls between two steps and
    to the first, and the calls its first ascent lasts."""
    width: int
    step: int
    calls: int
    first: int
    ascent: int


def _note_zeroes_wait(sid: SidFile) -> bool:
    """Whether a note clears the sweep's delay counter, so that it steps on
    the first tick after the fetch."""
    m = _TRI_WAIT.search(sid.data)
    return m is not None and m[1] == m[2] and re.search(
        rb"\xA9\x00(?:\x9D..)?\x9D" + re.escape(m[1]), sid.data,
        re.DOTALL) is not None


def slow_steps(sid: SidFile, det: Detection, multiplier: int,
               lead: int) -> Dict[int, SlowStep]:
    """{instrument: its step} of the records that step under a unit a call."""
    if (det.pulse_tri_hi < 0 or not det.pulse_tri_per_voice
            or det.pulse_tri_first_step or det.track_fe_command
            or not _note_zeroes_wait(sid)):
        return {}
    d, gate = sid.data, outer_gate_skip(sid)
    tick = 1 / _tri_call_speed_ratio(multiplier, gate)
    out: Dict[int, SlowStep] = {}
    for i in range(det.instr_used):
        rec = det.instr_start + i * det.instr_stride
        if rec + 7 >= len(d):
            break
        if det.pulse_tri_gated and d[rec + 7] & 0x08:
            continue
        step, delay = _tri_step_delay(det, d[rec + 6])
        if not 0 < step <= GT_MAX_PULSE_SPEED or _tri_exact_rate(
                step, delay, multiplier, gate) >= 1:
            continue
        width = (d[rec + 1] & 0x0F) << 8 | d[rec]
        turns = _tri_turns(width, step, *det.tri_bounds(i))
        if turns is None:
            continue
        calls = round(delay * tick)
        up = (turns[0] - width) & 0xFFF
        out[i + 1 + lead] = SlowStep(
            width, step, calls, round(tick), int(Fraction(up * calls, step)))
    return out


def _step_loop(s: SlowStep, base: int) -> List[tuple]:
    """The rows, laid after `base`: the width held to the first tick, then the
    step in one call and a hold, forever."""
    front = [_setrow(s.width)] + [(t, 0) for t in _split_ticks(s.first - 1)]
    return front + [(1, s.step)] + [
        (t, 0) for t in _split_ticks(s.calls - 1)] + [
        (0xFF, base + len(front) + 1)]


class _Sung(NamedTuple):
    """A fresh note: its pattern and row, its instrument, its rows."""
    pattern: int
    row: int
    instr: int
    rows: int


def _sung(tracks, patterns) -> List[_Sung]:
    """Every fresh note of every orderlist's lap; the last is held on over the
    rows the loop comes back to."""
    from ..patterns import GT_ORDER_RESTART, MAX_PATTERNS, _expand_repeats
    size: Dict[int, list] = {}
    out: List[_Sung] = []
    for track in tracks:
        flat = _expand_repeats(list(track), fit=False)[0]
        end = flat.index(GT_ORDER_RESTART)
        back = flat[end + 1] if end + 1 < len(flat) else 0
        cells, live, begin = [], 0, 0
        for pos, b in enumerate(flat[:end]):
            if pos == back:
                begin = len(cells)
            if b >= MAX_PATTERNS:
                continue
            if b not in size:
                size[b] = pattern_rows(patterns[b])
            for r, (note, instr, command, _) in enumerate(size[b]):
                live = instr or live
                cells.append((b, r, live, GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                              and command != CMD_TONEPORTA))
        at = [k for k, c in enumerate(cells) if c[3]]
        for k, stop in zip(at, at[1:] + [len(cells)]):
            rows = stop - k
            if stop == len(cells):
                rows += next((n for n, c in enumerate(cells[begin:]) if c[3]),
                             len(cells))
            out.append(_Sung(*cells[k][:3], rows))
    return out


def lay_slow_steps(blob: bytes, sid: SidFile, det: Detection, multiplier: int,
                   lead: int, row_calls: int, log=None) -> bytes:
    """`blob` with every such record on its own step; unchanged where there is
    none, or no room."""
    from .pulse_resync import _rs_read
    steps = slow_steps(sid, det, multiplier, lead)
    song = _rs_read(blob) if steps else None
    if song is None:
        return blob
    table = song.tables[1]
    row_calls = max([row_calls] + [
        row[3] & 0x7F for p in song.patterns for row in pattern_rows(p)
        if row[2] == CMD_SETTEMPO])
    before = _sung(song.tracks, song.patterns)
    done, kept = [], 0
    for num, s in sorted(steps.items()):
        old = (song.records[num - 1][_RECORD_PULSE]
               if num <= len(song.records) else 0)
        if not 0 < old < len(table) or table[old - 1] != _setrow(
                s.width) or table[old][0] == 0xFF:
            continue                      # no sweep of its own in the table
        mine = {n for n, r in enumerate(song.records, 1)
                if r[_RECORD_PULSE] == old}
        notes = [n for n in before if n.instr in mine]
        if not notes:
            continue
        rows = _step_loop(s, len(table))
        if len(table) + len(rows) > _gw_constants.GT_MAX_TABLELEN:
            continue
        # A note longer than the ascent stays on the program that turns.
        long = {(n.pattern, n.row): n.instr for n in notes
                if n.rows * row_calls > s.ascent}
        copies: Dict[int, int] = {}
        records = [bytearray(r) for r in song.records]
        for n in sorted(set(long.values())):
            records.append(bytearray(records[n - 1]))
            copies[n] = len(records)
        if copies and len(records) >= GT_TEMPO_INSTRUMENT:
            continue
        patterns = [list(p) for p in song.patterns]
        for (b, r), n in long.items():
            patterns[b][4 * r + 1] = copies[n]
        for n in mine:
            records[n - 1][_RECORD_PULSE] = len(table) + 1
        # Nothing else may have changed hands: a note without a number sounds
        # the last one named.
        back = {c: n for n, c in copies.items()}
        after = _sung(song.tracks, patterns)
        if [n._replace(instr=back.get(n.instr, n.instr))
                for n in after] != before or any(
                (n.pattern, n.row) not in long and n.instr in back
                for n in after):
            continue
        table += rows
        song.records[:] = records
        song.patterns[:] = patterns
        before = after
        done.append(num)
        kept += len(long)
    if not done:
        return blob
    if log:
        log("Pulse slow step.........: instrument(s) "
            + ", ".join(map(str, done)) + " step as the player does"
            + (f"; {kept} note(s) longer than the ascent keep the turns"
               if kept else ""))
    return song.blob()

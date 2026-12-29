"""The bit-$01 drum's fall for as long as each note has it, ungated.

The block of `drum_tick_fall` (Crazy_Comets `$52EE`-`$5327`, byte for byte
Bump_Set_Spike's `$B34B`) in a player with no outer gate, whose tick is a
frame:

    LDA effect / AND #$01 / BEQ out
    LDA freqhi,X / BEQ out              ; the fall stops at zero
    LDA remaining,X / BEQ out           ; and in the note's last row
    LDA dur,X / AND #$1F / SEC / SBC #$01 / CMP remaining,X
    BCC noise                           ; the note's first row
    LDA freqhi,X / DEC freqhi,X / STA $D401,Y

The byte is stored BEFORE it is stepped down, so on rows of `R` frames a note
of `D + 1` rows sounds its own pitch on the first frame of its second row and
`$0100` less on each one after, up to the row before its last:
`R * (D - 1) - 1` steps, or as many as leave the high byte at 1.

A wavetable is per record. `_drum_entries` writes one depth, the MEDIAN note's
(`_drum_duration_steps`), so a record whose median note is two rows does not
fall at all and one of four rows (five steps) holds its pitch from there on in
every longer note: Crazy_Comets' `$1A69` falls 5 where its six-row notes fall
11, its eight-row ones 17 and a 32-row one 92 (156, 4 and 4 notes in ten
minutes), and its `$0807` 0 for 5.

What is emitted, on the finished rows and only on a note its own program
falls too short for: `CMD_SETWAVEPTR` on the second row into the rest of the
record's own first two rows and a loop of one step a frame, and one on the last
row that starts before the fall ends, into a run of the steps that are left
and a stop (the tail of a record's own chain where there is one, so that run
costs nothing). A loop is two rows however long the note, where `drum_long`
lays the longest fall out as a chain and takes the room other passes need
(Crazy_Comets: its past-table vibrato and seven of its note rise's values).

A row's tick 0 runs the pointer's first row, and the call that starts a note
runs none, so row `q` enters at call `q * row - 1` of the note's program.

Declined, and counted: a pointer row whose command column is taken, a row the
song's own plays ask different things of, a note tied or pointed already, one
that runs to the end of its orderlist. The note then keeps its record's fall.
A note whose record falls too FAR (two or three rows) is left: what it does
past the player's end it does with its envelope cut."""
from __future__ import annotations

from collections import Counter
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from .constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, EFFECT_PER_FRAME,
                        GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE,
                        GT_MAX_TABLELEN, GT_WAVE_FIRST_CMD, GT_WAVE_JUMP,
                        GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE,
                        PACKED_PATTERN_LIMIT, WAVECMD_PORTADOWN)

_FF_WAVE, _FF_NAME = 2, 9               # a record's wave pointer and its name
_FF_STEP = (0x01, 0x00)                 # `DEC freqhi`: a speed-table entry
_FF_SILENT = 0xE0


class FallPlan(NamedTuple):
    """Where a note's pointers stand and what they run. `end` is the last
    pointer's `(row, calls before its first step, steps)`; on row 1 it is the
    note's only one."""
    steps: int
    end: Tuple[int, int, int]


def fall_length(rows: int, frames: int, high: int) -> int:
    """Steps the player's block takes on a note of `rows` rows of `frames`
    frames whose frequency high byte is `high`."""
    return max(0, min(frames * (rows - 2) - 1, high - 1))


def fall_plan(rows: int, frames: int, high: int, m: int) -> Optional[FallPlan]:
    """The pointers of such a note at `m` calls a frame, or None for no fall."""
    steps, row = fall_length(rows, frames, high), frames * m
    if not steps:
        return None
    final = row + m * steps             # the call of the last step
    at = max(1, min(rows - 1, (final + 1) // row))
    done = max(0, -((row + m - (at * row - 1)) // m))
    first = row + m * (1 + done)
    return FallPlan(steps, (at, first - (at * row - 1), steps - done))


def own_calls(wave: List[tuple], start: int, calls: int
              ) -> Optional[Tuple[List[int], int]]:
    """(the waveform on each of the first `calls` calls of the straight program
    at 1-based row `start`, the `CMD_PORTADOWN`s it runs in all), or None for a
    program that is not a waveform, its noise and a fall."""
    held: List[int] = []
    falls, at, now = 0, start, None
    while 0 < at <= len(wave):
        left, right = wave[at - 1]
        if left == GT_WAVE_JUMP:
            if right or now is None:
                return None
            return (held + [now] * calls)[:calls], falls
        if left == WAVECMD_PORTADOWN:
            falls += 1
        elif left >= _FF_SILENT or right not in (0x00, GT_WAVE_NO_NOTE):
            return None
        elif left > GT_WAVE_LAST_DELAY:
            now = left
        elif now is None:
            return None
        held += [now] * (left + 1 if left <= GT_WAVE_LAST_DELAY else 1)
        at += 1
    return None


def _ff_hold(calls: int) -> List[tuple]:
    """`calls` calls that change nothing."""
    out = []
    while calls > 0:
        run = min(calls, GT_WAVE_LAST_DELAY + 1)
        out.append((run - 1, GT_WAVE_NO_NOTE))
        calls -= run
    return out


def _ff_head(waves: List[int]) -> List[tuple]:
    """The waveforms of the calls before the loop, one row a change."""
    out: List[tuple] = []
    k = 0
    while k < len(waves):
        n = next((i for i in range(k, len(waves)) if waves[i] != waves[k]),
                 len(waves)) - k
        out += [(waves[k], GT_WAVE_NO_NOTE)] + _ff_hold(n - 1)
        k += n
    return out


def drum_frame_falls(blob: bytes, sid, det, multiplier: int, log=None) -> bytes:
    """`blob` with every note of such a drum falling for its own length, in
    every subtune."""
    from .. import unison_vibrato as _uv
    from ..instrument_drop import _layout
    from ..vibrato_hold import effective_gate_skip
    from ..vibrato_phase import share_programs
    from . import tempo as _gw_tempo
    from .drum_pre_onset import drum_record_index
    from .drum_tick_fall import _TF_OTHERS, tick_fall_block
    from .pulse import packed_pattern_size, pattern_rows
    from .pulse_resync import _rs_read
    from .skydive import GT_FREQ_TABLE, _orig_freq, find_freq_table
    if (not det.effect_drum or not tick_fall_block(sid)
            or effective_gate_skip(sid)):
        return blob
    speeds, song = _gw_tempo.find_song_speeds(sid, det), _rs_read(blob)
    if speeds is None or song is None:
        return blob
    wave, speed, m = song.tables[0], song.tables[3], max(1, multiplier)
    table = find_freq_table(sid)
    shift = table.shift if table is not None else 0
    drums: Set[int] = set()
    for k, rec in enumerate(song.records, 1):
        name = bytes(rec[_FF_NAME:])
        index = drum_record_index(name)
        if index is None or index < 0 or _uv._vibrato_byte(name):
            continue
        at = det.instr_start + index * det.instr_stride + 7
        if (at < len(sid.data) and sid.data[at] & EFFECT_PER_FRAME
                and not sid.data[at] & _TF_OTHERS):
            drums.add(k)
    if not drums:
        return blob

    pats = _layout(blob)[3]
    # {(pattern, row): what each play of it asks for}; None is no pointer. A
    # note is the cells of its rows, and stands or falls whole.
    asks: Dict[tuple, Set[Optional[tuple]]] = {}
    notes: Dict[tuple, Dict[tuple, tuple]] = {}
    lost: Counter = Counter()
    for t, order in enumerate(song.tracks):
        frames = speeds.frames_for(t // 3)
        lane = [(p, r, moved, song.patterns[p][4 * r:4 * r + 4])
                for _i, p, repeat, moved, rows in _uv._rows(order, pats, blob)
                for _ in range(repeat) for r in range(len(rows))]
        fetch = [i for i, (_p, _r, _t, row) in enumerate(lane)
                 if GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE
                 or row[0] == GT_KEYOFF]
        live, ends = 0, dict(zip(fetch, fetch[1:]))
        due: Dict[int, tuple] = {}      # row of the lane -> its pointer
        for i, (p, r, moved, row) in enumerate(lane):
            live = row[1] or live
            if i not in ends or row[0] == GT_KEYOFF or live not in drums:
                if i in fetch and i not in ends and live in drums:
                    lost["runs to the orderlist's end"] += 1
                continue
            rows = ends[i] - i
            index = row[0] - GT_FIRST_NOTE + moved
            pitch = _orig_freq(sid, index - shift)
            if (frames and pitch is not None
                    and 0 <= index < len(GT_FREQ_TABLE)):
                own = own_calls(wave, song.records[live - 1][_FF_WAVE],
                                (frames + 1) * m)
                plan = fall_plan(rows, frames, min(
                    pitch, GT_FREQ_TABLE[index] + 0xFF) >> 8, m)
                if own is None or row[2] in (CMD_TONEPORTA, CMD_SETWAVEPTR):
                    lost["not on its record's own program"] += 1
                elif plan is not None and plan.steps * m > own[1]:
                    head = tuple(own[0][frames * m - 1:])
                    at, wait, left = plan.end
                    mine = ({i + 1: (head, left)} if at == 1 else
                            {i + 1: (head, None), i + at: (wait, left)})
                    due.update(mine)
                    notes.setdefault((p, r), {
                        lane[q][:2]: want for q, want in mine.items()})
        for i, cell in enumerate(lane):
            asks.setdefault(cell[:2], set()).add(due.get(i))
    dead: Set[tuple] = set()
    while True:
        # A note that loses a pointer loses both, and its row's other plays
        # with it: a loop with no end would fall through zero.
        fell = {at for at, mine in notes.items() if at not in dead and any(
            asks[cell] != {want} or song.patterns[cell[0]][4 * cell[1] + 2]
            for cell, want in mine.items())}
        if not fell:
            break
        for at in sorted(fell):
            for cell, want in notes[at].items():
                if asks[cell] == {want}:
                    lost["column in use"
                         if song.patterns[cell[0]][4 * cell[1] + 2]
                         else "loses its other pointer"] += 1
                else:
                    lost["plays differ"] += 1
                asks[cell].add(None)
        dead |= fell
    out = {cell: want for at, mine in notes.items() if at not in dead
           for cell, want in mine.items()}
    if not out:
        return blob

    if _FF_STEP not in speed:
        if len(speed) >= GT_MAX_TABLELEN:
            return blob
        speed.append(_FF_STEP)
    step = (WAVECMD_PORTADOWN, speed.index(_FF_STEP) + 1)
    laid: Dict[tuple, int] = {}
    was = len(wave)

    def lay(rows: List[tuple]) -> int:
        """The 1-based start of `rows`, where the table has them already if it
        does."""
        for i in range(len(wave) - len(rows) + 1):
            if wave[i:i + len(rows)] == rows:
                return i + 1
        wave.extend(rows)
        return len(wave) - len(rows) + 1

    def run(count: int) -> List[tuple]:
        rows: List[tuple] = []
        for i in range(count):
            rows += [step] + (_ff_hold(m - 1) if i < count - 1 else [])
        return rows + [(GT_WAVE_JUMP, 0)]

    loop = 0
    for want in sorted(set(out.values()), key=repr):
        head, left = want
        if not isinstance(head, tuple):
            laid[want] = lay(_ff_hold(head) + run(left))
        elif left is not None:
            laid[want] = lay(_ff_head(list(head)) + run(left))
        elif loop:
            laid[want] = lay(_ff_head(list(head)) + [(GT_WAVE_JUMP, loop)])
        else:
            rows = _ff_head(list(head))
            loop = len(wave) + len(rows) + 1
            laid[want] = lay(rows + [step] + _ff_hold(m - 1)
                             + [(GT_WAVE_JUMP, loop)])
    if len(wave) > GT_MAX_TABLELEN:
        # Only then: a table with the room keeps its rows where they are.
        packed = share_programs(blob, getattr(det, "drums_own", False))
        if packed != blob:
            return drum_frame_falls(packed, sid, det, multiplier, log)
        if log:
            log(f"Drum frame fall.........: wavetable full ({len(wave)} rows), "
                "not emitted")
        return blob
    for (p, r), want in out.items():
        song.patterns[p][4 * r + 2:4 * r + 4] = [CMD_SETWAVEPTR, laid[want]]
    if any(packed_pattern_size(pattern_rows(song.patterns[p]))
           > PACKED_PATTERN_LIMIT for p in {p for p, _r in out}):
        return blob
    if log:
        log(f"Drum frame fall.........: {len(notes) - len(dead)} note(s) fall "
            f"$0100 a frame to their last row on {len(laid)} program(s), "
            f"{len(wave) - was} new row(s); wavetable "
            f"{len(wave)}/{GT_MAX_TABLELEN}"
            + "".join(f"; {why}: {n}" for why, n in sorted(lost.items())))
    return song.blob()

"""Bit $02's every-frame FALL of the frequency high byte, stopped at zero.

`detect.FRAME_RISE_SHAPE` with the `INC savehi,X` turned into `DEC`: on every
effects frame the player stores the high byte, then steps it down, and does
neither once it has reached 0 (`LDA savehi,X / BEQ`). So a note of high byte
h0 reads h0 on its first two frames, then h0-1 .. 1, one a frame, and stops.
Devils_Galop $15B5, whose init writes the `DEC` over the `INC` ($18D5): its
records 10 and 12 (and 13, which no row of its tune plays).

A looped portamento would run past zero and wrap, and h0 is a fact about the
note, so the fall is a FINITE chain: one run of `CMD_PORTADOWN` entries ending
in a stop, entered as many steps before the stop as the note has left.

* Each record gets its own head -- the record's waveform for the two frames
  that sound h0 -- jumping into the chain for the fall of its SHALLOWEST note,
  which no note of the record can wrap on.
* A note with further to go re-enters the chain from a `CMD_SETWAVEPTR` on one
  of its own later rows, with what it has left at that row.
* A record with a vibrato has $D401 rewritten by it every frame, so once its
  high byte is 0 the note's own pitch is back: one more row points at an entry
  restoring the base note. Without one the last store, 1, is held.

The row arithmetic needs one row length, so a song whose tempo varies is left
alone, as is a record with a tied or slid note.

A record that plays a PAST-TABLE note is left alone too: h0 is then a byte the
player read from live variables and the note emitted for it is another pitch.
Devils_Galop's record 12 is one: the original falls from `$81` (a stored
waveform) over a vibrato around B-5/C-6, which is the note we carry, and on the
song's first note it does not fall at all (the fetch stored no `savehi`).
"""
from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from ..detect import Detection
from ..sidfile import SidFile, find_freq_table
from .constants import (CMD_FUNKTEMPO, CMD_SETTEMPO, CMD_SETWAVEPTR,
                        CMD_TONEPORTA, CMD_VIBRATO, FORMAT_GTS5,
                        GT_FIRST_NOTE, GT_LAST_NOTE, GT_MAX_TABLELEN,
                        GT_WAVE_JUMP, WAVE_MAX_DELAY, WAVECMD_PORTADOWN)
from .counter_fall import _visits
from .note_passes import _depth_mark
from .primitives import _note_freq
from .wavetable import _drum_speed, _drum_speed_index

GT_END_PATTERN = 0xFF
CMD_PORTAUP = 0x01
CMD_PORTADOWN = 0x02
# The waveform bytes a wavetable entry can hold, and the right column of the
# two entries a plain program is made of: relative note 0 and "no change".
FIRST_WAVE_BYTE = 0x10
PLAIN_RIGHT = (0x00, 0x80)


class FrameFallPlan:
    def __init__(self, patterns, entries, starts, placed, short):
        self.patterns = patterns
        self.entries = entries
        self.starts = starts        # {GT instrument: new wavetable row}
        self.placed = placed        # CMD_SETWAVEPTR rows written
        self.short = short          # notes left short of their fall


def frame_fall_records(sid: SidFile, det: Detection, records: int) -> Set[int]:
    """Records running the fall: bit $02 alone of the three effect bits (bit
    $01's drum steps the same byte, bit $04 rewrites the frequency after)."""
    out: Set[int] = set()
    for i in range(records):
        at = det.instr_start + i * det.instr_stride + 7
        if at >= len(sid.data):
            break
        if sid.data[at] & 0x07 == 0x02:
            out.add(i)
    return out


def past_table_instruments(patterns) -> Set[int]:
    """The instruments of the notes the decoder marked as past the table
    (`patterns.STORED_DEPTH_MARK`). Read BEFORE the vibrato command pass, which
    consumes the marks; 0 where a marked note's pattern names none."""
    mark = _depth_mark()
    out: Set[int] = set()
    for pat in patterns:
        named = 0
        for r in range(len(pat) // 4):
            note, ins, cmd, dat = pat[4 * r:4 * r + 4]
            if ins:
                named = ins
            if cmd == CMD_VIBRATO and dat >= mark:
                out.add(named)
    return out


def _plain_wave(entries: List[tuple], start: int) -> Optional[int]:
    """The one waveform a record's program holds before it stops, else None."""
    if start < 1:
        return None
    wave = None
    for left, right in entries[start - 1:]:
        if left == GT_WAVE_JUMP:
            return wave if right == 0 else None
        if right not in PLAIN_RIGHT:
            return None
        if left >= FIRST_WAVE_BYTE:
            if wave is None:
                wave = left
            elif left != wave:
                return None
        elif wave is None:
            return None
    return None


def _fall_high_byte(sid: SidFile, table, note: int) -> int:
    """h0: the high byte the note starts on, from the player's own table, never
    above Goattracker's for the same note (the chain is stepped on that)."""
    ours = _note_freq(note) >> 8
    if table is None:
        return ours
    i = note - table.shift
    if not 0 <= i < table.length:
        return ours
    at = sid.to_offset(table.addr + 2 * i + 1)
    if not 0 <= at < len(sid.data):
        return ours
    return min(ours, sid.data[at])


def frame_fall_plan(sid: SidFile, det: Detection, tracks, patterns, lead: int,
                    instr_used: int, fmt: str, multiplier: int,
                    gate_skip: Optional[int], speed_table: List[tuple],
                    wave_entries: List[tuple], wave_starts: List[int],
                    row_calls: int, subtune_row_calls: tuple = (),
                    past_table: Set[int] = frozenset(),
                    log=None) -> Optional[FrameFallPlan]:
    if fmt != FORMAT_GTS5 or row_calls < 1 or 0 in past_table:
        return None
    if any(t != row_calls for t in subtune_row_calls):
        return None
    m = max(1, multiplier)
    records = {i + lead + 1: i for i in frame_fall_records(
        sid, det, max(instr_used - lead, 0))}
    waves = {}
    for g in records:
        if 0 < g <= len(wave_starts) and g not in past_table:
            wave = _plain_wave(wave_entries, wave_starts[g - 1])
            if wave is not None:
                waves[g] = wave
    if not waves:
        return None

    # (pattern, row) -> {(instrument, transpose)} over every visit.
    notes: Dict[Tuple[int, int], Set[Tuple[int, int]]] = {}
    declined: Set[int] = set()
    for track in tracks:
        cur = 1
        visits = list(_visits(track, patterns))
        for _lap in range(2):
            for _pos, p, _k, trans in visits:
                pat = patterns[p]
                for r in range(len(pat) // 4):
                    note, ins, cmd, dat = pat[4 * r:4 * r + 4]
                    if note == GT_END_PATTERN:
                        break
                    if cmd == CMD_FUNKTEMPO or (cmd == CMD_SETTEMPO
                                                and dat & 0x7F != row_calls):
                        return None
                    if ins:
                        cur = ins
                    if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                        notes.setdefault((p, r), set()).add((cur, trans))
                        if cur in waves and cmd == CMD_TONEPORTA:
                            declined.add(cur)
                    if cur in waves and cmd in (CMD_PORTAUP, CMD_PORTADOWN):
                        declined.add(cur)

    index = _drum_speed_index(fmt, speed_table, multiplier, gate_skip)
    hi, lo = _drum_speed(multiplier, gate_skip)
    step = (hi << 8) | lo
    if not index or step <= 0:
        return None
    table = find_freq_table(sid)

    def fall(note: int) -> int:
        """Calls of portamento from the note's own pitch to high byte 1."""
        return max(0, _fall_high_byte(sid, table, note) - 1) * 0x100 // step

    # The shallowest and the deepest fall of each record's notes.
    least: Dict[int, int] = {}
    most: Dict[int, int] = {}
    for (p, r), seen in notes.items():
        for g, trans in seen:
            if g not in waves or g in declined:
                continue
            n = fall(patterns[p][4 * r] - GT_FIRST_NOTE + trans)
            least[g] = min(least.get(g, n), n)
            most[g] = max(most.get(g, n), n)
    least = {g: n for g, n in least.items() if n > 0}
    if not least:
        return None

    vib = det.vibrato_offset
    restores = {g for g in least if vib is not None and sid.data[
        det.instr_start + records[g] * det.instr_stride + vib]}
    hold = 2 * m - 1                       # calls after the head's first entry
    head_len = 3
    room = (GT_MAX_TABLELEN - len(wave_entries) - 1
            - head_len * len(least)
            - 2 * len({waves[g] for g in restores}))
    if room < 1:
        return None

    def plan(chain: int):
        """(rows, short, longest entry) with a chain of `chain` steps.
        `rows` is [(pattern, row, steps or None, instrument)], None for the
        base-note restore."""
        rows: List[Tuple[int, int, Optional[int], int]] = []
        pins: List[Tuple[int, int]] = []
        short = 0
        used: Dict[int, int] = {}
        for (p, r), seen in sorted(notes.items()):
            instruments = {g for g, _t in seen}
            g = next(iter(instruments))
            if len(instruments) != 1 or g not in least:
                continue
            pat = patterns[p]
            end = r + 1
            while (4 * end < len(pat) and pat[4 * end] != GT_END_PATTERN
                   and not GT_FIRST_NOTE <= pat[4 * end] <= GT_LAST_NOTE):
                end += 1
            # A rest's toneporta 0 rewrites the note's own pitch, which the
            # player's rest does not: the fall would jump back up.
            pinned = {j for j in range(1, end - r)
                      if (pat[4 * (r + j) + 2], pat[4 * (r + j) + 3])
                      == (CMD_TONEPORTA, 0)}
            pins += [(p, r + j) for j in sorted(pinned)]
            want = min(fall(pat[4 * r] - GT_FIRST_NOTE + t) for _g, t in seen)
            total = min(least[g], chain)
            used[g] = max(used.get(g, 0), total)
            last = 0                       # rows past the note's own

            def free(j: int) -> bool:
                cmd, dat = pat[4 * (r + j) + 2:4 * (r + j) + 4]
                return (j in pinned or (cmd, dat) == (0, 0)
                        or cmd == CMD_VIBRATO)

            while total < want:
                due = (total + 2 * m) // row_calls
                order = (list(range(min(due, end - r - 1), last, -1))
                         + list(range(max(due, last) + 1, end - r)))
                for j in order:
                    done = max(0, min(j * row_calls - 2 * m, total))
                    steps = min(want - done, chain)
                    if done + steps > total and free(j):
                        break
                else:
                    break
                rows.append((p, r + j, steps, g))
                used[g] = max(used.get(g, 0), steps)
                total = done + steps
                last = j
            if total < want:
                if (total + 2 * m) // row_calls < end - r:
                    short += 1             # the note outlasts what it was given
                continue
            if g in restores:
                first = max(last + 1,
                            (want + 2 * m + row_calls - 1) // row_calls)
                for j in range(first, end - r):
                    if free(j):
                        rows.append((p, r + j, None, g))
                        break
        return rows, pins, short, used

    used = plan(room)[3]
    # Sized on the records that fit the room whole; a deeper one re-enters.
    fitting = [used.get(g, 0) for g in least if least[g] <= room]
    chain = max(fitting) if fitting else room
    rows, pins, short, _used = plan(chain)

    entries: List[Tuple[int, int]] = []
    first = len(wave_entries) + 1
    entries += [(WAVECMD_PORTADOWN, index)] * chain
    stop = first + chain
    entries.append((GT_WAVE_JUMP, 0x00))
    restore_at: Dict[int, int] = {}
    for wave in sorted({waves[g] for g in restores}):
        restore_at[wave] = first + len(entries)
        entries += [(wave, 0x00), (GT_WAVE_JUMP, 0x00)]
    starts: Dict[int, int] = {}
    for g in sorted(least):
        starts[g] = first + len(entries)
        wave = waves[g]
        entries.append((wave, 0x00))
        entries.append((wave, 0x00) if hold == 1
                       else (min(hold - 1, WAVE_MAX_DELAY), 0x80))
        entries.append((GT_WAVE_JUMP, stop - min(least[g], chain)))

    out = [list(pat) for pat in patterns]
    for p, row in pins:
        out[p][4 * row + 2:4 * row + 4] = [0, 0]
    for p, row, steps, g in rows:
        out[p][4 * row + 2] = CMD_SETWAVEPTR
        out[p][4 * row + 3] = (restore_at[waves[g]] if steps is None
                               else stop - steps)
    if log:
        log(f"Frame fall..............: {len(starts)} record(s) fall "
            f"${step:04X} a call to high byte 1 on a {chain}-step chain, "
            f"{len(rows)} row(s) re-entering or restoring it"
            + (f", {short} note(s) left short" if short else ""))
    return FrameFallPlan(out, entries, starts, len(rows), short)

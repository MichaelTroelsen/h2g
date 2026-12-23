"""The gate-off nibble arpeggio's attack lasts one FRAME, not one call.

`arpeggio.gateoff_nibble_arp_entries` lays a `$41`-attack, `$40`-tail record
out as the attack at entry 0 and the tail at entry 1, so above `-S1` the gate
is up for one play call. The player raises it for one frame: Thrust's record
25 reads `41 80 80 40` a frame apart. A third of a frame's gate is visible
only where the call falls last in its frame, so from frame 16430 (its first
note, past the three minutes `FIDELITY.md` traces) voice 3 lost 52 of its
1391 attacks by ten minutes.

The repair is one delay row between the two, holding the attack for the rest
of the frame (`multiplier - 1` calls), with the first half's delay run cut by
the same, so each half keeps its length on the first pass and on the loop (the
jump returns to the inserted row):

    41, delay(m-1 calls), 40, delay(h-m) -> arp note, delay(h2) -> base, FF

The reserved budget of a full table has no room for that row, so it is spliced
into the FINISHED song where one row is free, and every row number after it
-- record pointers, jumps, `CMD_SETWAVEPTR` operands -- moves with it. Where no
row is free the song is left alone.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Tuple

from .arpeggio import _hold_run
from .constants import CMD_SETWAVEPTR, GT_MAX_TABLELEN, GT_WAVE_JUMP
from .dead_blocks import WAVE_SETPTR

# gplay.c: a left byte below this is a delay; its right side is read on the
# delay's last call, and `$80` keeps the note.
_DELAY_LIMIT = 0x10
_NO_NOTE = 0x80
_WAVE_LIMIT = 0xE0


def _row_call_count(left: int) -> int:
    return left + 1 if left < _DELAY_LIMIT else 1


def gateoff_block(entries: List[Tuple[int, int]], start: int
                  ) -> Optional[Tuple[int, int]]:
    """(rows of the first half's run, row of the closing jump) for the block
    at 1-based `start` if it is the gate-off nibble shape, else None."""
    size = len(entries)
    if not 0 < start <= size - 3:
        return None
    wave, note = entries[start - 1]
    if not (_DELAY_LIMIT <= wave < _WAVE_LIMIT and wave & 0x01 and not note):
        return None
    tail = wave & 0xFE
    if tuple(entries[start]) != (tail, 0x00):
        return None
    run = 0
    arp = False
    for row in range(start + 2, size + 1):
        left, right = entries[row - 1]
        if left == GT_WAVE_JUMP:
            return (run, row) if arp and right == start + 1 else None
        if left >= _DELAY_LIMIT and left != tail:
            return None
        if not arp:
            run += 1
            if right != _NO_NOTE:
                if not right:
                    return None
                arp = True
    return None


def hold_gateoff_attack(entries: List[Tuple[int, int]], start: int,
                        multiplier: int
                        ) -> Optional[Tuple[List[Tuple[int, int]],
                                            Dict[int, int]]]:
    """(entries, row_map) with the attack of the block at `start` held one
    frame, or None where the block is not the shape, the half is no longer
    than a frame, or the table is full."""
    if not 1 < multiplier <= _DELAY_LIMIT + 1:
        return None
    found = gateoff_block(entries, start)
    if found is None:
        return None
    n_run, jump = found
    old = entries[start + 1:start + 1 + n_run]
    tail = entries[start - 1][0] & 0xFE
    calls = sum(_row_call_count(left) for left, _ in old) - (multiplier - 1)
    if calls < 1:
        return None
    lefts = _hold_run(calls, tail)
    run = [(left, _NO_NOTE) for left in lefts[:-1]] + [(lefts[-1], old[-1][1])]
    size = len(entries)
    shift = len(run) - n_run
    if size + 1 + shift > GT_MAX_TABLELEN:
        return None
    # Rows inside the block other than its first are the loop's own; anything
    # else naming one would be moved onto a different row.
    inside = range(start + 1, start + 2 + n_run)
    for row, (left, right) in enumerate(entries, 1):
        if (left in (GT_WAVE_JUMP, WAVE_SETPTR) and right in inside
                and row != jump):
            return None
    row_map: Dict[int, int] = {}
    for row in range(1, size + 1):
        if row <= start:
            row_map[row] = row
        elif row == start + 1:
            row_map[row] = row + 1
        elif row < start + 2 + n_run:
            row_map[row] = start + 3 + min(row - start - 2, len(run) - 1)
        else:
            row_map[row] = row + 1 + shift
    moved = [(left, row_map.get(right, right)
              if left in (GT_WAVE_JUMP, WAVE_SETPTR) else right)
             for left, right in entries]
    # The loop returns to the delay row, which now sits where the tail did.
    moved[jump - 1] = (GT_WAVE_JUMP, start + 1)
    out = (moved[:start] + [(multiplier - 2, _NO_NOTE), moved[start]]
           + run + moved[start + 1 + n_run:])
    return out, row_map


def hold_gateoff_attacks(blob: bytes, multiplier: int = 1,
                         log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with the one-frame attack on every record whose program is the
    gate-off nibble shape, where the wavetable has room."""
    if multiplier <= 1:
        return bytes(blob)
    # Imported here: `prev_class_firstwave` imports this package.
    from ..prev_class_firstwave import _layout
    _tracks, instr_at, wtbl, tables_at, patt_at, patterns = _layout(blob)
    out = bytearray(blob)
    at = [instr_at + 1 + g * 25 + 2 for g in range(blob[instr_at])]
    entries = [tuple(e) for e in wtbl]
    operands = [start + 4 * r + 3 for start, rows in patterns
                for r in range(rows)
                if blob[start + 4 * r + 2] == CMD_SETWAVEPTR
                and blob[start + 4 * r + 3]]
    held = 0
    done: set = set()
    while True:
        for start in sorted({out[a] for a in at if out[a]} - done):
            got = hold_gateoff_attack(entries, start, multiplier)
            if got is None:
                continue
            grown, row_map = got
            if any(out[a] not in row_map for a in operands):
                continue
            for a in [*at, *operands]:
                if out[a]:
                    out[a] = row_map[out[a]]
            entries = grown
            done = {row_map[s] for s in done | {start}}
            held += 1
            break
        else:
            break
    if not held:
        return bytes(blob)
    end = tables_at + 1 + 2 * len(wtbl)
    table = (bytes([len(entries)]) + bytes(left for left, _ in entries)
             + bytes(right for _, right in entries))
    if log:
        log(f"Gate-off arpeggio attack: {held} block(s) hold the attack for "
            f"one frame ({multiplier} calls)")
    return bytes(out[:tables_at]) + table + bytes(out[end:])

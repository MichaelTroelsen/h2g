"""The player's rows as frames, not as an average.

A player with a counter above its speed gate (`_find_outer_gate`) reaches its
next row after a whole number of frames that varies: two work calls a row
under a skip of one call in four is 8/3 frames, played 3, 3, 2. A converted
row is `frames * multiplier` calls at one tempo, so the mean is right and every
event inside the three rows lands a third of a frame off.

`gate_rows` runs the player's own counters from the values its init leaves and
returns the frames each row lasts. `schedule_rows` writes them into the
finished song as CMD_SETTEMPO where the length changes, and puts the player's
gate-off where the player puts it: a KEYOFF on the last row of a note (the
tick on which the note's length counter reaches zero). A KEYOFF is fetched
`gatetimer` calls before its row (gplay.c, GETNEWNOTES), so the row ends a
released note and the gatetimer is only a lead on top of it: the records of a
scheduled subtune take the smallest the format has, one call, on a record of
their own where an unscheduled subtune plays them too.
"""
from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Tuple

from ..sidfile import SidFile
from .constants import (CMD_FUNKTEMPO, CMD_SETTEMPO, CMD_TONEPORTA,
                        GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE, GT_REST,
                        GT_TEMPO_INSTRUMENT, HEADER_LEN, OUTER_GATE,
                        OUTER_GATE_RTS, PACKED_PATTERN_LIMIT, SPEED_GATE,
                        _SONG_MAX_PATTERNS)
from .pulse import packed_pattern_size, pattern_rows
from .row_gatetimer import _rg_lane, _RgSong
from .tempo import SongSpeeds, outer_gate_match

# Rows longer than a CMD_SETTEMPO below the channel-only flag ($80) can say.
_ROW_MAX_CALLS = 0x7F
# gplay.c:494: a command value of 2 plays as 3 calls.
_ROW_MIN_CALLS = 3
# How many play calls the counters are run for before a schedule is refused.
_ROW_CALL_CAP = 1 << 20
# The gate lead beside a KEYOFF row: the least a gatetimer can say.
_ROW_GATETIMER = 1


def gate_rows(sid: SidFile, speeds: Optional[SongSpeeds], subtune: int,
              count: int) -> Optional[List[int]]:
    """Frames each of the first `count` rows lasts, or None where the player's
    two counters or its new-row test are not read.

    The counters, per play call (Kings_of_the_Beach `$90C6`):

        DEC outer / BPL work / LDA #O / STA outer / JMP voices   (or RTS)
        work: DEC count / BPL voices / LDA reload / STA count
        voices: LDA outer / BEQ effects / LDA count / CMP reload / BNE effects

    A row starts on the call the voices' test passes. Where the gate jumps
    past the counter the test needs both halves: the call that reloads the
    outer counter leaves `count` as it was, and the `BEQ` keeps the call
    before it from taking the row. Where the gate returns instead (`RTS`) a
    skipped call runs no voice and the test is `count == reload` alone.
    """
    from .arpeggio import _init_cells       # arpeggio imports tempo's readers
    if speeds is None or speeds.song_of or not speeds.skip_for(subtune):
        return None
    gate = outer_gate_match(sid)
    if gate is None or gate.re not in (OUTER_GATE, OUTER_GATE_RTS):
        return None
    inner = SPEED_GATE.match(sid.data, gate.end())
    if inner is None or inner.group(1) != inner.group(3):
        return None
    jumps = gate.re is OUTER_GATE
    outer, count_cell, reload_cell = (gate.group(1), inner.group(1),
                                      inner.group(2))
    new_row = re.escape(b"\xad" + count_cell + b"\xcd" + reload_cell + b"\xd0")
    if jumps:
        new_row = re.escape(b"\xad" + outer + b"\xf0") + b"." + new_row
    if re.search(new_row, sid.data, re.DOTALL) is None:
        return None
    ran = _init_cells(sid, subtune)
    if ran is None:
        return None
    _writes, read = ran

    def word(b: bytes) -> int:
        return b[0] | b[1] << 8

    try:
        o = read(word(outer))
        skip = read(sid.to_address(gate.start() + 6))
        c = read(word(count_cell))
        reload_ = read(word(reload_cell))
    except LookupError:
        return None
    # The counters this reading is of must be the ones the tempo was read from.
    if (skip != speeds.skip_for(subtune)
            or reload_ + 1 != speeds.frames_for(subtune)
            or skip > 0x7F or reload_ > 0x7F):
        return None
    starts: List[int] = []
    call = 0
    while len(starts) <= count and call < _ROW_CALL_CAP:
        call += 1
        o = (o - 1) & 0xFF
        if o & 0x80:
            o = skip
            if not jumps:
                continue
        else:
            c = (c - 1) & 0xFF
            if c & 0x80:
                c = reload_
        if c == reload_ and (not jumps or o):
            starts.append(call)
    if len(starts) <= count:
        return None
    return [b - a for a, b in zip(starts, starts[1:])]


def _sched_orders(blob: bytes) -> List[Tuple[int, bytes]]:
    pos = HEADER_LEN + 1
    out: List[Tuple[int, bytes]] = []
    for _ in range(blob[HEADER_LEN] * 3):
        n = blob[pos]
        out.append((pos + 1, bytes(blob[pos + 1:pos + n + 2])))
        pos += n + 2
    return out


def _sched_written_out(order: bytes) -> bytes:
    """An orderlist with each repeat written out, so that every play of a
    pattern is a position of its own; the restart follows."""
    end = order.index(0xFF) if 0xFF in order else len(order)
    restart = order[end + 1] if end + 1 < len(order) else 0
    new: List[int] = []
    moved: Dict[int, int] = {}
    repeat = 1
    for i, b in enumerate(order[:end]):
        moved[i] = len(new)
        if 0xD0 <= b < 0xE0:
            repeat = b - 0xD0 + 1
        elif b < 0xD0:
            new += [b] * repeat
            repeat = 1
        else:
            new.append(b)
    at = min(moved.get(restart, restart), 0xFE)
    return bytes(new) + bytes((0xFF, at))


def _expanded(order: bytes, offset: int, pieces_of: Dict[int, List[int]]
              ) -> Tuple[int, bytes]:
    """An unscheduled orderlist as it was written where none of its patterns
    was cut, else the unrolled one the cuts are keyed by."""
    plain = _sched_written_out(order)
    end = plain.index(0xFF)
    cut = any(len(pieces_of.get(offset + i, [0])) > 1 for i in range(end))
    kept = {pieces_of[offset + i][0] == b for i, b in enumerate(plain[:end])
            if offset + i in pieces_of}
    if cut or False in kept:
        return offset, plain
    return -(1 << 20), order


class _Declined(Exception):
    """A subtune this pass cannot schedule, and why."""


def _plan_subtune(bodies: List[bytes], group: List[Tuple[int, bytes]],
                  frames: Callable[[int], Optional[List[int]]],
                  multiplier: int, release: bool):
    """`({(order offset, row): tempo}, {(order offset, row)} KEYOFFs, calls)`
    for one subtune's first pass through its orderlists."""
    laps = [_rg_lane(o, b, bodies, 1 << 16)[1] for o, b in group]
    lanes = [_rg_lane(o, b, bodies, max(laps))[0] for o, b in group]

    def cell(at) -> bytes:
        entry, p, r = at
        return bodies[p][r * 4:r * 4 + 4]

    # The music ends at the last note: past it lies the silent park, which the
    # other subtunes share.
    end = 0
    for lane in lanes:
        for i, at in enumerate(lane):
            if GT_FIRST_NOTE <= cell(at)[0] <= GT_LAST_NOTE:
                end = max(end, i + 1)
    if not end:
        raise _Declined("no note")
    values = {tuple(cell(at)[2:]) for lane in lanes for at in lane[:end]
              if cell(at)[2] in (CMD_SETTEMPO, CMD_FUNKTEMPO)}
    if len(values) != 1 or next(iter(values))[0] != CMD_SETTEMPO:
        raise _Declined("not one tempo")
    base = next(iter(values))[1]
    lap = max(map(len, lanes))
    rows = frames(lap)
    if rows is None:
        raise _Declined("the player's counters are not read")
    calls = [f * multiplier for f in rows[:lap]]
    if len(set(calls)) < 2:
        raise _Declined("every row the same length")
    if min(calls) < _ROW_MIN_CALLS or max(calls) > _ROW_MAX_CALLS:
        raise _Declined("a row no tempo can say")
    if abs(sum(calls) / len(calls) - base) >= 1:
        raise _Declined(f"its rows are not the {base} calls the song is written at")

    # A cell can carry a tempo only where every visit of it wants that one: a
    # voice looping inside the pass plays its rows at other rows of the song.
    visits: Dict[Tuple[int, int], set] = {}
    for lane in lanes:
        for i, at in enumerate(lane):
            visits.setdefault((at[0], at[2]), set()).add(calls[i])
    tempos: Dict[Tuple[int, int], Optional[int]] = {}
    for lane in lanes:
        for at in lane:
            key = (at[0], at[2])
            if cell(at)[2] == CMD_SETTEMPO:
                # None: the standing command goes.
                tempos[key] = (next(iter(visits[key]))
                               if len(visits[key]) == 1 else None)
    current = None
    # Past the last note the park still keeps the player's time, as far as a
    # row has a cell to say it in.
    for i in range(lap):
        here = [lane[i] for lane in lanes if i < len(lane)]
        standing = None
        for at in here:                 # in voice order: the last one wins
            standing = tempos.get((at[0], at[2]), standing) or standing
        if standing is not None:
            current = standing
        if current != calls[i]:
            free = next((at for at in here
                         if (cell(at)[2:] == b"\0\0"
                             or cell(at)[2] == CMD_SETTEMPO)
                         and visits[at[0], at[2]] == {calls[i]}), None)
            if free is None:
                if i >= end:
                    continue
                raise _Declined(f"row {i} has no free command cell")
            tempos[free[0], free[2]] = calls[i]
            current = calls[i]

    keyoffs: Dict[Tuple[int, int], bool] = {}
    if release:
        for lane in lanes:
            # The whole first pass: the last note's last row lies past the
            # last note-on, where the silent park begins.
            for at, nxt in zip(lane, lane[1:]):
                note, named = cell(at)[:2]
                following, _ins, cmd, _data = cell(nxt)
                ends = (following == GT_KEYOFF
                        or (GT_FIRST_NOTE <= following <= GT_LAST_NOTE
                            and cmd != CMD_TONEPORTA))
                key = (at[0], at[2])
                want = bool(ends and note == GT_REST and not named)
                # Every visit of a row has to agree.
                keyoffs[key] = keyoffs.get(key, want) and want
    return tempos, {k for k, v in keyoffs.items() if v}, calls


def _with_tempos(body: bytes, edits: Dict[int, int], keys,
                 renamed: Dict[int, int]) -> bytes:
    out = bytearray(body)
    for r in range(len(out) // 4):
        out[r * 4 + 1] = renamed.get(out[r * 4 + 1], out[r * 4 + 1])
    for r, value in edits.items():
        out[r * 4 + 2:r * 4 + 4] = (bytes((CMD_SETTEMPO, value))
                                    if value else b"\0\0")
    for r in keys:
        out[r * 4] = GT_KEYOFF
    return bytes(out)


def _fits(body: bytes) -> bool:
    rows = next((r for r in range(len(body) // 4) if body[r * 4] == 0xFF),
                len(body) // 4)
    return packed_pattern_size(pattern_rows(list(body[:rows * 4]))) \
        <= PACKED_PATTERN_LIMIT


def _halves(body: bytes) -> List[bytes]:
    """`body` as pieces that each pack inside greloc.c's limit."""
    if _fits(body):
        return [body]
    rows = next((r for r in range(len(body) // 4) if body[r * 4] == 0xFF),
                len(body) // 4)
    if rows < 2:
        return [body]
    cut = rows // 2 * 4
    tail = bytes((0xFF, 0, 0, 0))
    return _halves(body[:cut] + tail) + _halves(body[cut:rows * 4] + tail)


def schedule_rows(blob: bytes, multiplier: int, speeds: Optional[SongSpeeds],
                  sid: SidFile, release: bool = True,
                  log: Optional[Callable[[str], None]] = None,
                  done: Optional[set] = None,
                  numbers: Optional[List[int]] = None) -> bytes:
    """`blob` with each subtune's rows at the lengths its player gives them.

    A subtune is left alone where its rows are all one length, its counters are
    not read, it changes tempo itself, or a row that needs a command has no
    free cell. A position whose pattern another position wants otherwise gets
    a copy; a pattern the commands take past 256 packed bytes is cut in two.
    `numbers` is the header's subtune behind each orderlist group (every one
    of them where absent); `done` receives the subtunes written."""
    if bytes(blob[:4]) != b"GTS5" or speeds is None:
        return bytes(blob)
    song = _RgSong(blob)
    bodies = song.bodies
    written = _sched_orders(blob)
    if numbers is None:
        numbers = list(range(max(sid.subtunes, 1)))
    if len(written) != 3 * len(numbers):
        return bytes(blob)          # a split subtune: whose counters is unknown
    # The plan reads each repeat written out; a subtune left alone keeps its
    # orderlists as they were. Offsets here are positions in the unrolled song.
    orders: List[Tuple[int, bytes]] = []
    at = 0
    for _offset, order in written:
        orders.append((at, _sched_written_out(order)))
        at += len(orders[-1][1])
    by_entry: Dict[int, Tuple[Dict[int, int], set]] = {}
    scheduled: Dict[int, int] = {}
    seen_calls: set = set()
    refused: Dict[str, List[int]] = {}
    for g in range(len(orders) // 3):
        try:
            tempo_at, keys, calls = _plan_subtune(
                bodies, orders[3 * g:3 * g + 3],
                lambda n, s=numbers[g]: gate_rows(sid, speeds, s, n),
                multiplier, release)
        except _Declined as why:
            refused.setdefault(str(why), []).append(numbers[g])
            continue
        scheduled[g] = len(calls)
        seen_calls.update(calls)
        for (entry, row), value in tempo_at.items():
            by_entry.setdefault(entry, ({}, set()))[0][row] = value
        for entry, row in keys:
            by_entry.setdefault(entry, ({}, set()))[1].add(row)
    if not scheduled:
        if log and refused:
            log("Row schedule............: none, " + "; ".join(
                f"subtune(s) {', '.join(map(str, v))}: {k}"
                for k, v in refused.items()))
        return bytes(blob)

    from ..instrument_drop import _GATETIMER_AT, _GATETIMER_MASK, _RECORD_LEN
    # The records a scheduled subtune names take the one-call gatetimer: in
    # place, or on a clone where another subtune names them too.
    inside: set = set()
    outside: set = set()
    scheduled_at: set = set()
    for i, (offset, order) in enumerate(orders):
        end = order.index(0xFF) if 0xFF in order else len(order)
        for j, p in enumerate(order[:end]):
            if p >= len(bodies):
                continue
            named = set(bodies[p][1::4]) - {0}
            if i // 3 in scheduled:
                inside |= named
                scheduled_at.add(offset + j)
            else:
                outside |= named
    count = blob[song.instr_at]
    recs = song.instr_at + 1
    records = [bytearray(blob[recs + k * _RECORD_LEN:
                              recs + (k + 1) * _RECORD_LEN])
               for k in range(count)]
    renamed: Dict[int, int] = {}
    for k in sorted(inside):
        if not release or not 0 < k <= count:
            continue
        short = bytearray(records[k - 1])
        short[_GATETIMER_AT] = (short[_GATETIMER_AT] & ~_GATETIMER_MASK & 0xFF
                                ) | _ROW_GATETIMER
        if short == records[k - 1]:
            continue
        if k not in outside:
            records[k - 1] = short
        elif len(records) < GT_TEMPO_INSTRUMENT - 1:
            records.append(short)
            renamed[k] = len(records)
        else:
            if log:
                log("Row schedule............: none, no instrument number "
                    "is left")
            return bytes(blob)

    wanted: Dict[int, bytes] = {}       # order offset -> the body it needs
    users: Dict[int, List[int]] = {}    # pattern -> order offsets
    for offset, order in orders:
        end = order.index(0xFF) if 0xFF in order else len(order)
        for i, p in enumerate(order[:end]):
            if p < len(bodies):
                users.setdefault(p, []).append(offset + i)
    for p, entries in users.items():
        for at in entries:
            edits, keys = by_entry.get(at, ({}, set()))
            wanted[at] = _with_tempos(
                bodies[p], edits, keys,
                renamed if at in scheduled_at else {})

    out_patterns = list(bodies)
    number: Dict[bytes, int] = {}
    pieces_of: Dict[int, List[int]] = {}
    for p in sorted(users):
        variants: Dict[bytes, List[int]] = {}
        for at in users[p]:
            variants.setdefault(wanted[at], []).append(at)
        # The number stays with the plays that keep the body, else with the
        # most played variant.
        keep = bodies[p] if bodies[p] in variants else max(
            variants, key=lambda b: (len(variants[b]), b))
        for body in sorted(variants, key=lambda b: (b != keep, b)):
            pieces = _halves(body)
            held = []               # the pattern numbers these plays name
            for i, piece in enumerate(pieces):
                if body == keep and i == 0:
                    out_patterns[p] = piece
                    held.append(p)
                elif piece in number:
                    held.append(number[piece])
                else:
                    number[piece] = len(out_patterns)
                    held.append(len(out_patterns))
                    out_patterns.append(piece)
            for at in variants[body]:
                pieces_of[at] = held
    if len(out_patterns) > _SONG_MAX_PATTERNS:
        if log:
            log("Row schedule............: none, no pattern number is left")
        return bytes(blob)

    if done is not None:
        done.update(numbers[g] for g in scheduled)
    res = bytearray(blob[:HEADER_LEN + 1])
    for n, (offset, order) in enumerate(orders):
        if n // 3 not in scheduled:
            # Its own orderlist, repeats and all; only a cut pattern grows it.
            offset, order = _expanded(written[n][1], offset, pieces_of)
        end = order.index(0xFF) if 0xFF in order else len(order)
        restart = order[end + 1] if end + 1 < len(order) else 0
        new: List[int] = []
        moved: Dict[int, int] = {}
        for i, b in enumerate(order[:end]):
            moved[i] = len(new)
            new += pieces_of.get(offset + i, [b]) if b < len(bodies) else [b]
        if len(new) > 254:
            if log:
                log("Row schedule............: none, an orderlist is full")
            return bytes(blob)
        res.append(len(new) + 1)
        res += bytes(new) + bytes((0xFF, moved.get(restart, restart)))
    res.append(len(records))
    for rec in records:
        res += rec
    res += blob[song.tables_at:song.patt_at]
    res.append(len(out_patterns))
    for body in out_patterns:
        res.append(len(body) // 4)
        res += body
    if log:
        log(f"Row schedule............: subtune(s) "
            f"{', '.join(str(numbers[g]) for g in sorted(scheduled))} play rows of "
            f"{'/'.join(map(str, sorted(seen_calls)))} calls on the player's "
            f"own counters; {sum(len(v[1]) for v in by_entry.values())} "
            f"KEYOFF(s) at a note's last row; "
            f"{len(out_patterns) - len(bodies)} pattern(s) added")
    return bytes(res)

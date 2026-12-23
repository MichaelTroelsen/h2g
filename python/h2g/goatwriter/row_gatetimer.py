"""Keep every gatetimer inside the row its record is held on.

The packed player fetches a voice's next row on the call whose counter equals
the gatetimer of the record in force (player.s `mt_gatetimer`), and the counter
of an N-call row starts at N - 1. Over a shorter row the two never meet: the
voice repeats the program of its last note until the rows grow again.

The writer bounds a gatetimer by the row its SUBTUNE opens on. A track that
sets the tempo mid-song (`$FD a b`, `$FE nn`) can go shorter. Knucklebusters'
subtune 0 opens on 18-call rows (gatetimer 17) and its voice 2 track reads
`$FD 01 02` after 3008 rows, 9 calls a row: voice 1 stopped on the next note,
18053 frames in, voice 0 at 20741 and voice 2 at 27099.

This reads the finished song in lockstep, takes the shortest row each
instrument column is held on, and moves the columns that would stall to a
record with the gatetimer the writer gives a row that short: one the song
already has, a clone, or, where every use needs it or no number is left, the
record itself. A pattern played on both kinds of row is copied first where a
pattern number is free, so that the long rows keep their gate-off
(`_rg_split_plays`). A song without such a row keeps its bytes.
"""
from __future__ import annotations

from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from .constants import (CMD_FUNKTEMPO, CMD_SETTEMPO, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_TEMPO_INSTRUMENT, HEADER_LEN)

# `(pattern, row)` of an instrument column; None is the record 1 a voice opens
# on without naming it.
_RgPlace = Optional[Tuple[int, int]]

# A tempo command from here up sets its own voice alone (gplay.c:498-505).
_RG_CHANNEL_TEMPO = 0x80
# gplay.c:496-505: operand 2 plays as 3 calls, 0 and 1 are the funk table's
# two states.
_RG_FIRST_CALLS = 3
_RG_FUNK_STATES = 2


class HeldColumn(NamedTuple):
    """One orderlist entry's use of an instrument column."""
    entry: int                  # the pattern number's offset in the song
    place: _RgPlace
    record: int


class _RgSong:
    """The parts of a finished song this pass reads."""

    def __init__(self, blob: bytes) -> None:
        from ..instrument_drop import _layout
        self.blob = bytes(blob)
        self.instr_at, self.tables_at, self.patt_at, self.patterns = _layout(
            blob)
        self.bodies = [self.blob[s:s + n * 4] for s, n in self.patterns]
        self.orders: List[Tuple[int, bytes]] = []       # (offset, bytes)
        pos = HEADER_LEN + 1
        for _ in range(blob[HEADER_LEN] * 3):
            n = blob[pos]
            self.orders.append((pos + 1, self.blob[pos + 1:pos + n + 2]))
            pos += n + 2

    def speeds(self) -> List[Tuple[int, int]]:
        """The speed table's rows; a GTS2 song has none."""
        pos, tables = self.tables_at, []
        while pos < self.patt_at:
            n = self.blob[pos]
            tables.append(self.blob[pos + 1:pos + 1 + 2 * n])
            pos += 1 + 2 * n
        if len(tables) < 4:
            return []
        half = len(tables[3]) // 2
        return list(zip(tables[3][:half], tables[3][half:]))


def _rg_lane(at0: int, order: bytes, bodies: List[bytes], limit: int
             ) -> Tuple[List[Tuple[int, int, int]], int]:
    """The `(entry, pattern, row)` a voice plays, `limit` rows at most, and how
    many it has played when it first reaches its restart."""
    from ..patterns import (GT_END_PATTERN, GT_ORDER_RESTART, GT_REPEAT,
                            GT_TRANSPOSE_DOWN)
    out: List[Tuple[int, int, int]] = []
    at, repeat, lap, before = 0, 1, 0, -1
    while at < len(order) and len(out) < limit:
        b = order[at]
        at += 1
        if b == GT_ORDER_RESTART:
            lap = lap or len(out)
            if at >= len(order) or len(out) == before:
                break
            at, before = order[at], len(out)
        elif b >= GT_TRANSPOSE_DOWN:
            continue
        elif b >= GT_REPEAT:
            repeat = b - GT_REPEAT + 1
        else:
            if b >= len(bodies):
                break
            body = bodies[b]
            rows = next((r for r in range(len(body) // 4)
                         if body[r * 4] == GT_END_PATTERN), len(body) // 4)
            out += [(at0 + at - 1, b, r) for r in range(rows)] * repeat
            repeat = 1
    return out, lap or len(out)


def _rg_calls(cmd: int, data: int, speeds: List[Tuple[int, int]],
              calls: int) -> int:
    """The shortest row the tempo command leaves, in calls."""
    if cmd == CMD_FUNKTEMPO and 0 < data <= len(speeds):
        return min(speeds[data - 1])
    if cmd == CMD_SETTEMPO and data >= _RG_FUNK_STATES:
        return max(data, _RG_FIRST_CALLS)
    return calls


def held_calls(blob: bytes, multiplier: int,
               idle: Optional[Dict[Tuple[int, int], bool]] = None
               ) -> Optional[Dict[HeldColumn, Tuple[int, int]]]:
    """`{column: (calls, notes)}`: the shortest row each instrument column is
    in force on, and the notes fetched from under it (each is one gate-off by
    its gatetimer), over two laps of every subtune. None where a voice has a
    tempo of its own (the voices then share no row).

    `idle`, when given, receives for each `(pattern, row)` with a tempo command
    whether every play of it found that tempo already set.
    """
    song = _RgSong(blob)
    bodies = song.bodies
    if any(body[r + 2] == CMD_SETTEMPO and body[r + 3] >= _RG_CHANNEL_TEMPO
           for body in bodies for r in range(0, len(body), 4)):
        return None
    speeds = song.speeds()
    held: Dict[HeldColumn, Tuple[int, int]] = {}
    for g in range(0, len(song.orders), 3):
        group = song.orders[g:g + 3]
        laps = [_rg_lane(o, b, bodies, 1 << 16)[1] for o, b in group]
        lanes = [_rg_lane(o, b, bodies, 2 * max(laps))[0] for o, b in group]
        # Row 0 runs under the packed player's DEFAULTTEMPO until its own
        # command; `add_startup_tempo` guards that one row.
        calls = 6 * max(1, multiplier)
        now = [HeldColumn(o, None, 1) for o, _b in group]
        for i in range(max(map(len, lanes), default=0)):
            here = [lane[i] if i < len(lane) else None for lane in lanes]
            for v, at in enumerate(here):
                if at is None:
                    continue
                entry, p, r = at
                note, ins, cmd, data = bodies[p][r * 4:r * 4 + 4]
                struck = GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                if struck and i:
                    short, notes = held[now[v]]
                    held[now[v]] = short, notes + 1
                if ins:
                    now[v] = HeldColumn(entry, (p, r), ins)
                if cmd in (CMD_FUNKTEMPO, CMD_SETTEMPO):
                    was, calls = calls, _rg_calls(cmd, data, speeds, calls)
                    if idle is not None:
                        idle[p, r] = (idle.get((p, r), True) and was == calls
                                      and cmd == CMD_SETTEMPO and struck)
            for v, at in enumerate(here):
                if at is not None:
                    short, notes = held.get(now[v], (calls, 0))
                    held[now[v]] = min(short, calls), notes
    return held


def _rg_ticks(blob: bytes) -> Dict[int, int]:
    """`{record: gatetimer}` of a finished song."""
    from ..instrument_drop import (_GATETIMER_AT, _GATETIMER_MASK, _RECORD_LEN,
                                   _layout)
    at = _layout(blob)[0]
    return {k: blob[at + 1 + (k - 1) * _RECORD_LEN + _GATETIMER_AT]
            & _GATETIMER_MASK for k in range(1, blob[at] + 1)}


def _rg_split_plays(blob: bytes, multiplier: int,
                    fit: Callable[[int], int]) -> Tuple[bytes, int, int]:
    """`blob` with a copy, for the plays that would stall, of each pattern the
    longer rows play too, while a pattern number is left; the copies made and
    the patterns merged for them.

    A pattern whose tempo commands only ever repeat the tempo in force is, but
    for those commands, the pattern it was cloned from: its plays go back to
    that one and its number is free. `$FD 01 04` after eight-call rows
    (Knucklebusters, row 9216) is such a clone.
    """
    from ..patterns import MAX_PATTERNS
    idle: Dict[Tuple[int, int], bool] = {}
    held = held_calls(blob, multiplier, idle)
    song, ticks = _RgSong(blob), _rg_ticks(blob)
    bad: Dict[int, Set[int]] = {}               # pattern -> entries that stall
    lowest: Dict[int, int] = {}
    for col, (short, _notes) in held.items():
        if ticks.get(col.record, 0) > short - 1:
            lowest[col.record] = min(lowest.get(col.record, short), short)
            if col.place is not None:
                bad.setdefault(col.place[0], set()).add(col.entry)
    # What the other plays lose without a copy, in calls of gate-off: the most
    # one note loses, then all of them. A note of Knucklebusters' pattern $01
    # would lose twelve calls, four frames; one of its pattern $3D a single
    # call, which is under a frame.
    loss: Dict[int, Tuple[int, int]] = {}
    stalls = {col.place for col, (short, _n) in held.items()
              if ticks.get(col.record, 0) > short - 1}
    for col, (_short, notes) in held.items():
        if col.place in stalls and col.place is not None:
            p = col.place[0]
            if col.entry not in bad[p] and notes:
                each = ticks[col.record] - fit(lowest[col.record])
                most, total = loss.get(p, (0, 0))
                loss[p] = max(most, each), total + notes * each
    wanting = sorted(loss, key=lambda p: (-loss[p][0], -loss[p][1], p))
    if not wanting:
        return bytes(blob), 0, 0
    out, bodies = bytearray(blob), list(song.bodies)
    entries: Dict[int, List[int]] = {}
    from ..funk_gatetimers import _pattern_entries
    for at, order in song.orders:
        for i, p in _pattern_entries(order):
            entries.setdefault(p, []).append(at + i)
    plain: Dict[bytes, int] = {}
    for p, body in enumerate(bodies):
        plain.setdefault(body, p)
    free: List[int] = []
    kept = set(wanting)
    for p in sorted({p for p, _r in idle}):
        body = bytearray(bodies[p])
        for (q, r), same in idle.items():
            if q == p and same:
                body[r * 4 + 2:r * 4 + 4] = b"\0\0"
        twin = plain.get(bytes(body), p)
        if twin != p and p not in kept and twin not in {*free, *wanting}:
            kept.add(twin)
            for at in entries.get(p, ()):
                out[at] = twin
            free.append(p)
    merged = len(free)
    free += range(len(bodies), MAX_PATTERNS)
    made = 0
    for p, n in zip(wanting, free):
        if n < len(bodies):
            bodies[n] = bodies[p]
        else:
            bodies.append(bodies[p])
        for at in bad[p]:
            out[at] = n
        made += 1
    if made < merged:
        # Numbers nobody took keep their pattern and its plays.
        for p in free[made:merged]:
            for at in entries.get(p, ()):
                out[at] = p
    res = bytearray(out[:song.patt_at])
    res.append(len(bodies))
    for body in bodies:
        res.append(len(body) // 4)
        res += body
    return bytes(res), made, min(made, merged)


def fit_row_gatetimers(blob: bytes, multiplier: int,
                       ticks_for: Callable[[int], int],
                       log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with no instrument column held on a row its gatetimer cannot
    reach. `ticks_for(calls)` is the gatetimer the writer gives a record whose
    shortest row is `calls` (`convert`)."""
    from ..instrument_drop import _GATETIMER_AT, _GATETIMER_MASK, _RECORD_LEN

    def fit(calls: int) -> int:
        return max(1, min(ticks_for(calls), calls - 1))

    try:
        held = held_calls(blob, multiplier)
    except ValueError:
        return bytes(blob)
    ticks = _rg_ticks(blob)
    if not any(ticks.get(col.record, 0) > short - 1
               for col, (short, _notes) in (held or {}).items()):
        return bytes(blob)
    blob, copies, merged = _rg_split_plays(blob, multiplier, fit)
    held = held_calls(blob, multiplier)
    song = _RgSong(blob)
    count, recs = blob[song.instr_at], song.instr_at + 1
    records = [bytearray(blob[recs + k * _RECORD_LEN:
                              recs + (k + 1) * _RECORD_LEN])
               for k in range(count)]
    stalled: Dict[int, Set[_RgPlace]] = {}
    shortest: Dict[int, int] = {}
    for col, (short, _notes) in held.items():
        k = col.record
        if ticks.get(k, 0) > short - 1:
            stalled.setdefault(k, set()).add(col.place)
            shortest[k] = min(shortest.get(k, short), short)

    def wanted(k: int) -> bytearray:
        rec = bytearray(records[k - 1])
        rec[_GATETIMER_AT] = (rec[_GATETIMER_AT] & ~_GATETIMER_MASK & 0xFF
                              ) | fit(shortest[k])
        return rec

    # What lowering the record itself takes from its other columns, in calls
    # of gate-off: the numbers left go where that is the most.
    loss: Dict[int, int] = {}
    for col, (_short, notes) in held.items():
        k = col.record
        if k in stalled and col.place not in stalled[k]:
            loss[k] = loss.get(k, 0) + notes * (ticks[k] - fit(shortest[k]))
    moved: Dict[int, int] = {}
    taken: List[int] = []
    cloned: List[int] = []
    lowered = [k for k in stalled if k not in loss or None in stalled[k]]
    for k in sorted(set(loss) - set(lowered), key=lambda k: (-loss[k], k)):
        rec = wanted(k)
        # A record of the song's own that is this one with the shorter
        # gatetimer, and is not itself about to change.
        twin = next((n for n, other in enumerate(records[:count], 1)
                     if n not in stalled and other[:_GATETIMER_AT + 2]
                     == rec[:_GATETIMER_AT + 2]), None)
        if twin is not None:
            moved[k] = twin
            taken.append(k)
        elif len(records) < GT_TEMPO_INSTRUMENT - 1:
            records.append(rec)
            moved[k] = len(records)
            cloned.append(k)
        else:
            lowered.append(k)
    for k in lowered:
        records[k - 1] = wanted(k)

    out = bytearray(blob)
    for k, to in moved.items():
        for p, r in stalled[k]:
            out[song.patterns[p][0] + r * 4 + 1] = to
    res = bytearray(out[:song.instr_at])
    res.append(len(records))
    for rec in records:
        res += rec
    res += out[song.tables_at:]
    if log:
        parts = [f"{len(ks)} {name} (" + ", ".join(
                     f"${k:02X}->${moved[k]:02X}" for k in ks) + ")"
                 for name, ks in (("moved to a record the song has", taken),
                                  ("cloned", cloned)) if ks]
        if lowered:
            parts.append(f"{len(lowered)} lowered in place ("
                         + ", ".join(f"${k:02X}" for k in sorted(lowered))
                         + ")")
        if copies:
            parts.append(f"{copies} pattern(s) copied for the short rows, "
                         f"{merged} number(s) from a clone whose tempo was "
                         "already set")
        log(f"Mid-song row gatetimers.: {len(stalled)} record(s) held on a "
            "row shorter than their gatetimer, "
            f"{sum(map(len, stalled.values()))} column(s): "
            + ", ".join(parts))
    return bytes(res)

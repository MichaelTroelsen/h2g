"""The laps `pulse_dwell_ticks` has no patterns left for, played by the ones it
has whose widths stand nearest.

The width runs free across the orderlist's end, so every lap opens on phases of
its own. `pulse_dwell_long` writes the laps out as far as 208 patterns go and
then the orderlist starts over, on the first pass's phases: Thing_on_a_Spring
goes to 454 s, and from there voice 2 is as far off as if nothing were planned.

But the patterns are what ran out, not the orderlist (182 entries of 254), and
a stored pattern does not have to stand for the lap it was made in. A command
that sets no width moves the pointer alone, so a pattern played after another
goes on from the width that one left; and the same rows are played several
times a lap, each on another phase. So each stretch of a later lap is played by
whichever stored pattern of the very same rows brings the voice's width nearest
the original's, the width carried from one to the next, as
`pulse_dwell_laps.carry_laps` does for a player of one tick a row. No pattern
is made and no table row: only orderlist entries, as many as a list holds. Its
end then goes back to the entry of the same place in the lap the width is least
off from.

What a pattern plays is read off the finished song: the pulse table's own rows
from the pointer a row commands, or a note's instrument names (`_TableRun`). The
distance is `pulse_dwell_ticks`': our width to the original's own register,
summed over the calls it sounds on. No scored column enters it.
"""
from typing import Dict, List, NamedTuple, Optional, Tuple

from .call_phase import ONSET_CALL
from .pulse_dwell_laps import OUTSIDE
from .constants import (CMD_SETPULSEPTR, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_LAST_NOTE)

TAIL_STATES = 4       # widths kept where two patterns meet
_RECORD_PULSE = 3                  # an instrument record's pulse pointer
_WIDTH_RANGE = 0x1000


class Piece(NamedTuple):
    """One orderlist entry as it stands: the row of the song it starts on, the
    pattern it plays, that pattern's rows, and its transposition."""
    row: int
    slot: int
    rows: Tuple[tuple, ...]
    shift: int


class TailVoice(NamedTuple):
    """A voice's song written out past its planned end. `plain` is every row
    before a pulse command took its column, `held` what the voice holds going
    into it ((instrument, effect in force)), `shift` its transposition and
    `width` the original's register {call: width}. `lap` rows a pass, of
    which the ones from `back` on come round. `stood` is what follows the
    `pieces` without a tail, and then over again from `stood_back`.
    `least` and `most` bound the original's widths."""
    ti: int
    calls: int
    lap: int
    back: int
    plain: List[tuple]
    held: List[tuple]
    shift: List[int]
    width: Dict[int, int]
    pieces: List[Piece]
    stood: List[Piece]
    stood_back: int
    least: int
    most: int


class State(NamedTuple):
    """The voice between two patterns: our width, the table row its pointer
    was last put on and the calls run since, and the instrument it holds."""
    width: int
    pointer: int
    ran: int
    instr: int


class _TableRun:
    """What a pulse table plays from each of its rows (player.s
    `mt_pulseexec`): the widths set and the speeds added, call by call."""

    def __init__(self, table):
        self.table = table
        self.known: Dict[int, tuple] = {}

    def _from(self, pointer: int) -> tuple:
        calls: List[tuple] = []
        seen: Dict[int, int] = {}
        at = pointer
        while 1 <= at <= len(self.table) and at not in seen:
            left, right = self.table[at - 1]
            if left == 0xFF:
                if not right:
                    break
                seen[at] = len(calls)
                at = right
                continue
            seen[at] = len(calls)
            if left >= 0x80:
                calls.append((True, (left & 0x0F) << 8 | right))
            else:
                calls += [(False, right - 0x100 if right & 0x80 else right)
                          ] * left
            at += 1
        return calls, seen.get(at, len(calls))

    def step(self, width: int, pointer: int, ran: int) -> int:
        got = self.known.get(pointer)
        if got is None:
            got = self.known[pointer] = self._from(pointer)
        calls, back = got
        if ran >= len(calls):
            if back >= len(calls):       # it stopped
                return width
            ran = back + (ran - back) % (len(calls) - back)
        sets, v = calls[ran]
        return v if sets else (width + v) % _WIDTH_RANGE


def _is_note(row) -> bool:
    return GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE and row[2] != CMD_TONEPORTA


def _tail_play(piece: Piece, at: int, v: TailVoice, state: State,
               sweep: _TableRun, records, first: int,
               outside: int = OUTSIDE) -> Tuple[int, State]:
    """(how far the width is off, the state it leaves) with `piece` played on
    the song's row `at`. A call on a width the original's voice never has
    counts `outside` more."""
    width, pointer, ran, instr = state
    total = 0
    theirs = v.width
    for k, row in enumerate(piece.rows):
        b = first - ONSET_CALL + v.calls * (at + k)
        instr = row[1] or instr
        note = _is_note(row)
        if row[2] == CMD_SETPULSEPTR:
            pointer, ran = row[3], 0
        elif note and 1 <= instr <= len(records) and (
                records[instr - 1][_RECORD_PULSE]):
            pointer, ran = records[instr - 1][_RECORD_PULSE], 0
        for c in range(b + note, b + v.calls):    # a note's init runs none
            width = sweep.step(width, pointer, ran)
            ran += 1
            want = theirs.get(c)
            if want is not None:
                off = abs(width - want)
                total += min(off, _WIDTH_RANGE - off)
                if not v.least <= width <= v.most:
                    total += outside
    return total, State(width, pointer, ran, instr)


def _stands(piece: Piece, plain: List[tuple], own: Tuple[int, tuple],
            v: TailVoice, at: int, state: State) -> bool:
    """Whether `piece`, whose rows are `plain` where it was made and which was
    entered holding `own`, plays the rows of `v` from `at`."""
    n = len(piece.rows)
    if v.plain[at:at + n] != plain:
        return False
    if any(s != v.shift[at] for s in v.shift[at:at + n]):
        return False
    head = piece.rows[0]
    if _is_note(head) and head[1]:
        return True
    return own == v.held[at] and (bool(head[1]) or state.instr == own[0])


def tail_orders(voices: List[TailVoice], rows: Dict[int, int], table, records,
                first: int, room: int, plain_shift: int
                ) -> Dict[int, Tuple[List[int], int, int, int, int, int]]:
    """{voice: (entries before the restart marker, the one it goes back to,
    the row the tail ends on, how far the width is off from the planned end to
    a lap past that, how far as the list stood, over how many calls)}, of the
    voices a tail brings nearer. `rows` is how far each is wanted; `room` the
    entries a list holds; `plain_shift` the transposition a list need not
    name."""
    sweep = _TableRun(table)
    stored: Dict[tuple, tuple] = {}      # one of each pattern, as made
    for v in voices:
        for p in v.pieces:
            made = tuple(v.plain[p.row:p.row + len(p.rows)])
            stored.setdefault((v.calls, p.slot, made, v.held[p.row]),
                              (p, list(made), v.held[p.row]))
    out: Dict[int, tuple] = {}
    for v in voices:
        moves = any(s != plain_shift for s in v.shift)
        round_ = v.lap - v.back
        state = State(0, 0, 0, 0)
        for p in v.pieces:
            _, state = _tail_play(p, p.row, v, state, sweep, records, first)
        start = v.pieces[-1].row + len(v.pieces[-1].rows)
        mine = [x for (calls, *_), x in stored.items() if calls == v.calls]

        def size(path: tuple) -> int:
            """Entries with `path` behind the pieces: a transposition is one,
            and the restart names its own again."""
            if not moves:
                return len(v.pieces) + len(path)
            shifts = [p.shift for p in v.pieces] + [s for _, s in path]
            return len(shifts) + 2 + sum(map(int.__ne__, shifts, shifts[1:]))

        def places(at: int, now: State) -> List[int]:
            """The pieces the list can go back to in the place of row `at`."""
            return [i for i, p in enumerate(v.pieces)
                    if p.row >= v.back and (at - p.row) % round_ == 0
                    and at + len(p.rows) <= len(v.plain)
                    and _stands(p, v.plain[p.row:p.row + len(p.rows)],
                                v.held[p.row], v, at, now)]

        def onward(order: List[Piece], k: int, i: int, at: int, now: State,
                   stop: int, outside: int = OUTSIDE) -> int:
            """How far off from row `at` to `stop`, `order` played from its
            piece `k` on and over again from piece `i`."""
            far = 0
            while at < stop:
                p = order[k]
                if at + len(p.rows) > len(v.plain):
                    break
                more, now = _tail_play(p, at, v, now, sweep, records, first,
                                       outside)
                far, at = far + more, at + len(p.rows)
                k = k + 1 if k + 1 < len(order) else i
            return far

        # {row: [(off, state, the pieces that led there)]}
        ways: Dict[int, list] = {start: [(0, state, ())]}
        ends: List[tuple] = []
        while ways:
            at = min(ways)
            kept: list = []
            for w in sorted(ways.pop(at), key=lambda w: (w[0], len(w[2]))):
                if len(kept) < TAIL_STATES and all(w[1] != o[1] for o in kept):
                    kept.append(w)
            ends += [(at,) + w for w in kept if places(at, w[1])]
            if at >= rows[v.ti]:
                continue
            for off, now, path in kept:
                for p, plain, own in mine:
                    if (at + len(p.rows) > len(v.plain) - round_
                            or not _stands(p, plain, own, v, at, now)):
                        continue
                    way = path + ((p, v.shift[at]),)
                    if size(way) > room:
                        continue
                    far, then = _tail_play(p, at, v, now, sweep, records, first)
                    ways.setdefault(at + len(p.rows), []).append(
                        (off + far, then, way))
        end = max((e[0] for e in ends), default=start)
        if end == start:
            continue
        off, _, i, path = min(
            ((e[1] + onward(v.pieces + [p for p, _ in e[3]], i, i, end, e[2],
                            end + round_), len(e[3]), i, e[3])
             for e in ends if e[0] == end for i in places(end, e[2])),
            key=lambda x: x[:3])
        stands = v.stood, 0, v.stood_back, start, state, end + round_
        if off >= onward(*stands):
            continue
        order = v.pieces + [p for p, _ in path]
        off = onward(order, len(v.pieces), i, start, state, end + round_, 0)
        was = onward(*stands, 0)
        track: List[int] = []
        back, shift = 0, None
        for n, (slot, s) in enumerate([(p.slot, p.shift) for p in v.pieces]
                                      + [(p.slot, s) for p, s in path]):
            if n == i:
                back, shift = len(track), None
            if moves and s != shift:
                track.append(s)
            shift = s
            track.append(slot)
        out[v.ti] = (track, back, end, off, was,
                     v.calls * (end + round_ - start))
    return out

"""The classic vibrato as a stair on Goattracker's own `vibtime`, and the
wavetable room it is laid in (`vibrato_phase`, a player whose entered gate is
followed by two play flags: Thrust).

**The stair.** Thrust's update steps its triangle once a passing call and holds
the pitch between: at `-S3` behind a gate of reload 9 a tick is 3, 3 and 4 of
our calls. `vibrato_phase.early_loop` writes that as one row and one delay a
tick for the whole triangle, `4 * bound + 1` rows a record, and only where the
cycle is a whole number of the grid's patterns. `$F4` (gplay.c `CMD_VIBRATO`)
walks the triangle by itself, one step each time it runs, so a loop of the
GRID's pattern holds any bound: `2 * period + 1` rows (`held_loop`, one more for
the resume below), 8 on Thrust.

The phase is then not a row of the loop but the state of `vibtime`, which a
note row clears. `$F4` with speed 0 moves `vibtime` and not the pitch, and what
it does to it depends on its compare value: `null_state` walks both kinds, the
record's own compare value (count on) and 0 (turn round), and `held_program`
takes the fewest rows that put a note on the original's offsets: a move on the
first tick, some steps written out, null steps on calls the ticks leave free,
and the jump into the loop.

**The rest.** The player's rest is a note fetch: the triangle stalls one tick and
runs on through the release. Every loop of one record is at the same row at a
pattern row's start whatever its phase, so one `CMD_SETWAVEPTR` on the rest row
to the loop's resume row (`held_loop`: a delay over the fetch tick) stalls it
too; `vibtime` is left alone.

**The room.** `fit_program` says a program in fewer rows without changing what it
plays: a waveform row that writes the waveform and the note already in force
goes into the delay beside it (`41 00 | 01 80 | 41 00 | 01 80` is `41 00 | 04
80`), a note on the waveform in force is said by the delay row in front of it
(`01 80 | 41 7B` is `02 7B`: gplay.c writes a delay row's note on its last
call), a loop no note stays long enough to go round is written out to the last
call a note reaches. `split_run` takes a long run of one command row apart:
the row on a jump to itself, ended by a second `CMD_SETWAVEPTR` on the pattern
row the run ends in, to as many of the rows as that row still wants (Thrust's
drum sweeps, 17 and 41 rows of `F2 07`: 49 rows of the table, then 11).
`merge_tails` jumps into another program's last rows where they are the same.
"""
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .constants import (GT_WAVE_FIRST_CMD, GT_WAVE_JUMP, GT_WAVE_LAST_DELAY,
                        GT_WAVE_NO_NOTE, VIBRATO_CMP_BIAS)

Row = Tuple[int, int]

# Symbolic rows (a first byte above $FF), written out by `vibrato_phase`:
# `$F4` of speed 0 on the record's compare value and on compare value 0, the
# held step, and a portamento of `right` depths.
SYM_NULL, SYM_STEP, SYM_TURN = 0x1F4, 0x1F5, 0x1F6
SYM_UP, SYM_DOWN = 0x1F1, 0x1F2
MAX_NULLS = 6
_NOTE_BELOW = 0x7F                 # a wavetable note one semitone down
_NO_LOOP_CALLS = 1 << 12           # a note as long as this has no known end


class NoRoom(Exception):
    """A gap no row can hold."""


def lay_out(events: Dict[int, Row], end: int, start: int = 0,
            wave: Optional[int] = None) -> List[Row]:
    """The rows that put `events` (call -> row) on their calls from call `start`
    to call `end`: delay rows between (a row `d` holds `d + 1` calls), and for a
    gap of one call the waveform in force (`wave` at `start`) with no note."""
    rows: List[Row] = []
    cur = start
    for t in sorted(events) + [end]:
        gap = t - cur
        if (0 < gap <= GT_WAVE_LAST_DELAY and t < end and events[t][0] == wave
                and events[t][1] != GT_WAVE_NO_NOTE):
            rows.append((gap, events[t][1]))
            cur = t + 1
            continue
        while gap > 0:
            if gap == 1:
                if wave is None:
                    raise NoRoom()
                rows.append((wave, GT_WAVE_NO_NOTE))
                break
            take = min(gap, GT_WAVE_LAST_DELAY + 1)
            take -= gap - take == 1
            rows.append((take - 1, GT_WAVE_NO_NOTE))
            gap -= take
        if t == end:
            break
        rows.append(events[t])
        if GT_WAVE_LAST_DELAY < events[t][0] < GT_WAVE_FIRST_CMD:
            wave = events[t][0]
        cur = t + 1
    return rows


# --- the room -----------------------------------------------------------------

def unwind(wtbl: Sequence[Row], start: int
           ) -> Optional[Tuple[List[Row], Optional[int]]]:
    """`(rows, back)`: the program at 1-based row `start` with the jumps on its
    way followed, `back` the index in `rows` its closing jump returns to (None
    where it stops). None where it runs off the table."""
    rows: List[Row] = []
    seen: Dict[int, int] = {}
    at = start
    while at not in seen:
        if not 1 <= at <= len(wtbl):
            return None
        left, right = wtbl[at - 1]
        if left == GT_WAVE_JUMP:
            if not right:
                return rows, None
            at = right
            if 1 <= at <= len(wtbl) and wtbl[at - 1][0] == GT_WAVE_JUMP:
                return None
            continue
        seen[at] = len(rows)
        rows.append((left, right))
        at += 1
    return rows, seen[at]


def _calls(row: Row) -> int:
    return row[0] + 1 if row[0] <= GT_WAVE_LAST_DELAY else 1


def _said(rows: Sequence[Row], back: Optional[int], calls: int, quiet: int
          ) -> Dict[int, Row]:
    """The rows of a program that say something on the first `calls` calls. A
    waveform row, or a delay row's note, that writes what is already in force
    before call `quiet` (the first a pattern command can move the pitch on)
    says nothing."""
    out: Dict[int, Row] = {}
    wave = note = None
    t, i = 0, 0
    while t < calls:
        if i == len(rows):
            if back is None:
                break
            i = back
        left, right = rows[i]
        at = t + _calls(rows[i]) - 1
        if left <= GT_WAVE_LAST_DELAY:
            if right != GT_WAVE_NO_NOTE and not (at < quiet and right == note):
                if wave is None:
                    raise NoRoom()
                out[at] = (wave, right)
                note = right
        elif left >= GT_WAVE_FIRST_CMD:
            out[at] = (left, right)
            note = None
        elif not (left == wave and (right == GT_WAVE_NO_NOTE
                                    or at < quiet and right == note)):
            out[at] = (left, right)
            wave = left
            note = note if right == GT_WAVE_NO_NOTE else right
        t = at + 1
        i += 1
    return {at: row for at, row in out.items() if at < calls}


def _wave_at(said: Dict[int, Row], call: int) -> Optional[int]:
    """The waveform in force when call `call` begins."""
    waves = [said[t][0] for t in sorted(said) if t < call
             and GT_WAVE_LAST_DELAY < said[t][0] < GT_WAVE_FIRST_CMD]
    return waves[-1] if waves else None


def fit_program(rows: List[Row], back: Optional[int], calls: Optional[int],
                quiet: int) -> Tuple[List[Row], Optional[int]]:
    """`(rows, back)` in the fewest rows that play the same on every call a note
    reaches: `calls` the longest note's (None: not known), `quiet` the first
    call on which a pattern command moves the pitch."""
    best = (rows, back)
    lead = sum(_calls(r) for r in rows[:back])
    if back is None:
        try:
            said = _said(rows, None, lead, quiet)
            front = lay_out(said, max(said) + 1 if said else 0)
            if front and len(front) < len(best[0]):
                best = (front, None)
        except NoRoom:
            pass
        return best
    turn = sum(_calls(r) for r in rows[back:])
    # Laps enough to pass the call a pattern command moves the pitch on, from
    # which the loop's every note row says something.
    moved = quiet if quiet < _NO_LOOP_CALLS else 0
    end = lead + (3 + (moved + turn - 1) // turn) * turn
    try:
        said = _said(rows, back, end, quiet)
    except NoRoom:
        return best
    for t in sorted(said):
        # The loop may begin after any row from which the program repeats.
        start, stop = t + 1, t + 1 + turn
        if stop + turn > end:
            break
        body = {c: row for c, row in said.items() if start <= c < stop}
        if any(said.get(c) != body.get(start + (c - start) % turn)
               for c in range(stop, end)):
            continue
        waves = [_wave_at(said, start), _wave_at(said, stop)]
        if waves[0] != waves[1]:
            continue
        try:
            front = lay_out({c: row for c, row in said.items() if c < start},
                            start)
            cand = (front + lay_out(body, stop, start, waves[0]), len(front))
        except NoRoom:
            continue
        if len(cand[0]) < len(best[0]):
            best = cand
    if calls is not None and calls < _NO_LOOP_CALLS:
        try:
            said = _said(rows, back, calls, quiet)
            out = lay_out(said, max(said) + 1)
            if len(out) < len(best[0]):
                best = (out, None)
        except NoRoom:
            pass
    return best


def notes_said(rows: Sequence[Row]) -> int:
    """The rows that write a note: a call that writes one runs no pattern
    effect, so it does not count against the vibrato's delay."""
    return sum(right != GT_WAVE_NO_NOTE for left, right in rows
               if left < GT_WAVE_FIRST_CMD)


def swing_call(rows: Sequence[Row], delay: int) -> int:
    """The call a record's own vibrato first moves the pitch on, `delay` its
    `vibdelay` (gplay.c: the delay counts the calls that write no note)."""
    t = 0
    for left, right in rows:
        for _ in range(_calls((left, right)) - (right != GT_WAVE_NO_NOTE)):
            if delay <= 1:
                return t
            delay -= 1
            t += 1
        t += right != GT_WAVE_NO_NOTE
    return t


def split_run(rows: List[Row], row_calls: int
              ) -> Optional[Tuple[List[Row], int, int, Row]]:
    """`(front, later, left_over, row)` of a program that stops after a run of
    one command row: the rows before the run, the pattern rows from the one
    that starts the program to the one the run ends in, and how many of `row`
    that one still plays. None where the run is short."""
    n = 0
    while n < len(rows) and rows[-1 - n] == rows[-1]:
        n += 1
    if not n or rows[-1][0] < GT_WAVE_FIRST_CMD:
        return None
    later, left_over = divmod(sum(_calls(r) for r in rows), row_calls)
    if not later or left_over + 2 >= n:
        return None
    front, lead = rows[:len(rows) - n], sum(_calls(r) for r in rows[:-n])
    try:
        front = lay_out(_said(front, None, lead, 0), lead)
    except NoRoom:
        pass
    return front, later, left_over, rows[-1]


def merge_tails(rows: List[Row], entered: Sequence[int]
                ) -> Tuple[List[Row], Dict[int, int]]:
    """`(rows, moved)`: the table with every program whose last rows, two or
    more, are another's sent there by a jump, `moved` old row -> new. The first
    row of a program stays: it cannot open on a jump."""
    while True:
        ends = [i for i, row in enumerate(rows) if row[0] == GT_WAVE_JUMP]
        starts = [0] + [i + 1 for i in ends[:-1]]
        pointed = set(entered) | {right for left, right in rows
                                  if left == GT_WAVE_JUMP and right}
        best = None
        for s, e in zip(starts, ends):
            for s2, e2 in zip(starts, ends):
                if e == e2 or rows[e] != rows[e2]:
                    continue
                n = 0
                while (e - n - 1 > s and e2 - n - 1 >= s2
                       and rows[e - n - 1] == rows[e2 - n - 1]
                       and e - n not in pointed):
                    n += 1
                if n and (best is None or n > best[0]):
                    best = (n, e, e2)
        if best is None:
            return rows, {i + 1: i + 1 for i in range(len(rows))}
        n, e, e2 = best
        gone = range(e - n, e)          # their jump then goes to the twin's
        new = {}
        for i in range(len(rows)):
            if i not in gone:
                new[i + 1] = len(new) + 1
        out = [row for i, row in enumerate(rows) if i not in gone]
        out = [(left, new[right] if left == GT_WAVE_JUMP and right else right)
               for left, right in out]
        out[new[e + 1] - 1] = (GT_WAVE_JUMP, new[e2 - n + 1])
        again, moved = merge_tails(out, [new[x] for x in entered])
        return again, {old: moved[at] for old, at in new.items()
                       if at in moved}


# --- the stair ----------------------------------------------------------------

def null_state(vibtime: int, compare: int) -> int:
    """`vibtime` after one `$F4` (gplay.c:795-797)."""
    if vibtime < 0x80 and vibtime > compare:
        vibtime ^= 0xFF
    return (vibtime + 2) & 0xFF


def directions(vibtime: int, compare: int, count: int) -> List[int]:
    """The sign of each of the next `count` `$F4` steps."""
    out = []
    for _ in range(count):
        vibtime = null_state(vibtime, compare)
        out.append(-1 if vibtime & 1 else 1)
    return out


def held_loop(at: Callable[[int], int], period: int, first_row: int
              ) -> List[Row]:
    """The loop of one pattern of the grid at 1-based row `first_row`: the
    resume row (the fetch tick of a rest and the call its pointer is taken on),
    then the held step and its delay for ticks 1 .. `period`."""
    rows: List[Row] = [(at(1), GT_WAVE_NO_NOTE)]
    for i in range(1, period + 1):
        rows.append((SYM_STEP, 0))
        rows.append((at(i + 1) - at(i) - 2, GT_WAVE_NO_NOTE))
    return rows + [(GT_WAVE_JUMP, first_row + 1)]


def loop_fits(at: Callable[[int], int], period: int) -> bool:
    """Whether every tick is a step and a delay row."""
    return (at(1) <= GT_WAVE_LAST_DELAY and all(
        3 <= at(i + 1) - at(i) <= GT_WAVE_LAST_DELAY + 2
        for i in range(period)))


def _turns(compare: int) -> Dict[int, Tuple[int, ...]]:
    """`vibtime` -> the shortest run of null steps that reaches it from 0."""
    out: Dict[int, Tuple[int, ...]] = {0: ()}
    front = [0]
    for _ in range(MAX_NULLS):
        nxt = []
        for v in front:
            for sym, cmp_value in ((SYM_NULL, compare), (SYM_TURN, 0)):
                w = null_state(v, cmp_value)
                if w not in out:
                    out[w] = out[v] + (sym,)
                    nxt.append(w)
        front = nxt
    return out


def _spread(count: int, room: List[int]) -> List[List[int]]:
    """Every way to put `count` null steps in gaps of `room` free calls."""
    if not room:
        return [[]] if not count else []
    return [[k] + rest for k in range(min(count, room[0]) + 1)
            for rest in _spread(count - k, room[1:])]


def held_program(said: Dict[int, Row], bound: int, shift: int,
                 offsets: Dict[int, int], at: Callable[[int], int],
                 period: int) -> Optional[Tuple[List[Row], int]]:
    """`(rows, entry)`: the program that puts a note on `offsets` (tick -> depths
    about the note, from tick 1) and the row of its `held_loop` it jumps to;
    None where none does. `said` is the record's own rows, all before tick 1."""
    if not said or max(said) >= at(1) or 0 not in said:
        return None
    compare = bound - VIBRATO_CMP_BIAS
    cycle = 2 * bound
    if any(j not in offsets for j in range(1, cycle + 2)):
        return None
    pos = dict(offsets)
    pos[0] = 0

    def way(j):
        """The step of tick `j`, by the period of the triangle."""
        k = (j - 2) % cycle + 2 if j > cycle + 1 else j
        return pos[k] - pos[k - 1]

    if any(way(j) not in (-1, 1) for j in range(2, cycle + 2)):
        return None
    wave = said[max(said)][0]
    turns = _turns(compare)
    best: Optional[Tuple[int, int, List[Row], int]] = None
    for t0 in range(1, cycle + 1):
        want = [way(j) for j in range(t0, t0 + cycle + 1)]
        if want[0] not in (-1, 1):
            continue
        written = dict(said)
        call = at(1)
        clear = 0                       # nothing before this call holds
        a = pos[1] if t0 > 1 else 0
        while a:
            sign = 1 if a > 0 else -1
            if not shift and a < 0 and call == at(1):
                # One depth is the semitone: the note below, which also makes
                # the later steps the gap BELOW the note, the player's own.
                written[call] = (wave, _NOTE_BELOW)
                clear, size = call + 1, 1
            else:
                size = 2 if abs(a) >= 2 and shift else 1
                written[call] = (SYM_UP if sign > 0 else SYM_DOWN, size)
            a -= sign * size
            call += 1
        if t0 > 1 and call > at(2):
            continue
        for j in range(2, t0):
            written[at(j)] = (SYM_UP if way(j) > 0 else SYM_DOWN, 1)
        starts = sorted(written)
        gaps = [(s + 1, e) for s, e in zip(starts, starts[1:] + [at(t0)])
                if e > s + 1 and s + 1 >= clear]
        for state, nulls in turns.items():
            if directions(state, compare, len(want)) != want:
                continue
            for put in _spread(len(nulls), [e - s for s, e in gaps]):
                tl = dict(written)
                todo = iter(nulls)
                for (s, _e), k in zip(gaps, put):
                    for c in range(s, s + k):
                        tl[c] = (next(todo), 0)
                # The wait before the loop's step is the loop's own delay row
                # where the last thing said was on the tick before.
                last = max(tl)
                entry = 1 + 2 * ((t0 - 1) % period)
                end = at(t0)
                if last == at(t0 - 1):
                    end = last + 1
                    entry = 2 + 2 * ((t0 - 2) % period)
                try:
                    rows = lay_out(tl, end)
                except NoRoom:
                    continue
                cand = (len(rows), t0, rows, entry)
                if best is None or cand[:2] < best[:2]:
                    best = cand
    return None if best is None else best[2:]

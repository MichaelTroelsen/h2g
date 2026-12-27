"""`pulse_dwell_cover`: every width of a dwelling sweep, from a table that has
room for it.

`pulse_dwell_ticks` names, on each row that needs a command, the entry that
stays right the LONGEST. That asks the fewest commands, and one entry of its
own for almost every place a turn can fall in a stretch: Devils_Galop's ten
minutes want 572 rows of the 235 the pulse table has left, `fit_table` then
gives 82 of its entries up, and every play that named one of those is off.

The rows are the scarce thing, not the commands. Nearly every row of a sweeping
note can take one (`_free_rows`), so an entry need only be right until the next
row that can, and from there another may go on. What the plays ask that way is
a small set of short strings of speeds (`Ask`), and any row of the table from
which one is said will serve -- in the middle of another's as well, and what
stands behind the string does not matter, so no jump is owed there.
`_StringTable` lays such strings: each goes in where it takes the fewest new
rows, as the beginning or the end of what is there, or behind a jump into it.
`name_rows` then names on each row the place that lasts longest. Those ten
minutes go in the 235 rows there are. No width is approximated: where the
table is still too small the caller keeps the plan it had.

**A row between two ties is free too** (`tie_rows`). A slide written as a note
a row -- `3 00` on one row, `4 00` on the next -- leaves no command column for
21 rows, and each stretch of them has to be written out call by call. The
`4 00` ends the tie. Left out, `3 00` runs on over that row and sets the
frequency its note has already (player.s `mt_effect_3_found`), and the next
`3 00` begins both again.
"""
from typing import Dict, List, NamedTuple, Optional, Tuple

from .call_phase import ONSET_CALL
from .constants import (CMD_TONEPORTA, CMD_VIBRATO, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_TEMPO_INSTRUMENT, GT_WAVE_FIRST_CMD,
                        GT_WAVE_JUMP, GT_WAVE_NO_NOTE)
from .pulse import _setrow
from .pulse_carry import MAX_RUN
from .pulse_dwell_ticks import (Lead, StepLoop, STILL, TickRow, Track,
                                _reach, loop_shape)


class Ask(NamedTuple):
    """What a row needs said: the width set first (None: the voice has it) and
    the speeds of the calls up to the next row that can say more."""
    width: Optional[int]
    speeds: Tuple[int, ...]


def _holds_note(record, wave: List[tuple]) -> bool:
    """Whether the record's wave program never writes another frequency than
    the voice's note."""
    at, seen = record[2], set()          # its wavetable pointer
    while at and at not in seen:
        if at > len(wave):
            return False
        seen.add(at)
        left, right = wave[at - 1]
        if left == GT_WAVE_JUMP:
            at = right
        elif left >= GT_WAVE_FIRST_CMD or right not in (0, GT_WAVE_NO_NOTE):
            return False
        else:
            at += 1
    return True


def tie_rows(rows: List[List[int]], records, wave: List[tuple]) -> List[int]:
    """The rows a voice plays, by number, whose `4 00` stands between two
    `3 00`: a command from 5 up may take its place. Only on a record whose
    wave program leaves the frequency to the note, so that the tie running on
    writes what stands there."""
    tie, ends = [CMD_TONEPORTA, 0], [CMD_VIBRATO, 0]
    out: List[int] = []
    live = 0
    for k, (note, instr, command, data) in enumerate(rows):
        live = instr or live
        if (0 < k < len(rows) - 1 and [command, data] == ends
                and not GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                and rows[k - 1][2:] == tie and rows[k + 1][2:] == tie
                and 1 <= live <= len(records)
                and _holds_note(records[live - 1], wave)):
            out.append(k)
    return out


def _asking_rows(rows: List[TickRow], t: Track, first: int, row_calls: int,
                 again: set):
    """(row, its first call, the end of the run, `Ask`) of each row that can
    say something, in play order: a free one with a command, a note without one
    with its instrument (`clone_notes`)."""
    good = False
    for i, x in enumerate(rows):
        b = first - ONSET_CALL + row_calls * x.tick
        s = b + x.note
        if i == 0 or rows[i - 1].tick + 1 != x.tick:
            good = False
        elif rows[i - 1].num != x.num:       # on to that record's own width
            good = good and t.width.get(s - 1) == (
                t.width.get(b - 2, -1) + t.speed.get(b - 1, 0)) % 0x1000
        if not (x.free or x.note):
            continue
        until, end = _reach(rows, i, first, row_calls)
        width = None if good and x.tick not in again else t.width[s]
        good = True
        at = s + (width is not None)
        yield x, s, end, Ask(width, tuple(
            t.speed.get(c, 0) for c in range(at, until)))


def clone_notes(records, voices: List[tuple], default: Dict[int, Lead]
                ) -> Optional[Dict[int, Lead]]:
    """Give each note that has an entry and no command column for it a copy of
    its instrument, for the copy's own pointer to name that entry: {copy: its
    entry}, or None where the instruments run out. `voices` holds each
    orderlist's (order, [(play, row number, row)] in play order, a row of its
    own for every play, and written to, its `TickRow`s)."""
    copies: Dict[tuple, int] = {}
    for order, flat, rows in voices:
        for x in rows:
            if x.free or x.entry is None or x.entry == default[x.instr]:
                continue
            if (x.instr, x.entry) not in copies:
                if len(records) + 1 >= GT_TEMPO_INSTRUMENT:
                    return None
                records.append(bytearray(records[x.instr - 1]))
                copies[x.instr, x.entry] = len(records)
    for order, flat, rows in voices:
        wants = {x.tick: copies.get((x.instr, x.entry)) for x in rows
                 if not x.free and x.entry is not None}
        meant = held = 0                 # the instrument, as it was, as it is
        again = set(order.returns())
        for k, (play, _, row) in enumerate(flat):
            if play in again:            # reached from elsewhere too
                again.discard(play)
                held = 0
            meant = row[1] or meant
            if wants.get(k):
                row[1] = wants[k]
            elif not row[1] and held != meant and (
                    GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE):
                row[1] = meant
            held = row[1] or held
    return {n: entry for (_, entry), n in copies.items()}


class _StringTable:
    """Pulse table rows by what runs from each: `cell` is (calls, speed), or a
    width alone, `to` the row it goes on to (None: whatever comes to stand
    behind it), `before` the row that stands right before it. A row more than
    one goes on to is jumped to by the others."""

    def __init__(self, longest: int):
        self.longest = longest            # calls a string may have
        self.cell: List[tuple] = []
        self.to: List[Optional[int]] = []
        self.before: List[Optional[int]] = []
        self.jumps = 0
        self._said: List[tuple] = []
        # The strings said, each from its beginning, as a tree: by number, what
        # may come next and the rows it is said from. `_ends`: a row's own.
        self._next: List[dict] = [{}]
        self._from: List[List[int]] = [[]]
        self._ends: List[int] = []

    def __len__(self) -> int:
        return len(self.cell) + self.jumps

    def _row(self, cell: tuple) -> int:
        self.cell.append(cell)
        self.to.append(None)
        self.before.append(None)
        self._said.append(())
        self._ends.append(0)
        return len(self.cell) - 1

    def _say(self, i: int) -> tuple:
        out: List[Optional[int]] = []
        k: Optional[int] = i
        while k is not None and len(out) < self.longest:
            if len(self.cell[k]) == 1:             # a width: a call of its own
                if k != i or out:
                    break
                out.append(self.cell[k])
            else:
                out += [self.cell[k][1]] * self.cell[k][0]
            k = self.to[k]
        return tuple(out[:self.longest])

    def _index(self, row: int) -> None:
        """What `row`, and every row that runs into it, now says."""
        todo, seen = [row], set()
        while todo:
            i = todo.pop()
            if i in seen:
                continue
            seen.add(i)
            said, was = self._say(i), self._said[i]
            at = self._ends[i]
            for v in said[len(was):]:
                on = self._next[at].get(v)
                if on is None:
                    on = self._next[at][v] = len(self._next)
                    self._next.append({})
                    self._from.append([])
                at = on
                self._from[at].append(i)
            self._ends[i] = at
            self._said[i] = said
            todo += [j for j, n in enumerate(self.to)
                     if n == i and len(self._said[j]) < self.longest]

    def _link(self, i: int, j: int) -> None:
        head = i
        while self.before[head] is not None:
            head = self.before[head]
        self.to[i] = j
        if self.before[j] is None and head != j:
            self.before[j] = i
        else:
            self.jumps += 1

    def loop(self, shape: List[int]) -> None:
        cells: List[tuple] = []
        for v in shape:
            if cells and cells[-1][1] == v and cells[-1][0] < MAX_RUN:
                cells[-1] = (cells[-1][0] + 1, v)
            else:
                cells.append((1, v))
        at = [self._row(c) for c in cells]
        for i, j in zip(at, at[1:] + at[:1]):
            self._link(i, j)
        for i in at:
            self._index(i)

    def _find(self, string: tuple, known: dict) -> tuple:
        """(rows it takes to have `string` said behind a new row, how)."""
        if string in known:
            return known[string]
        begun: List[List[int]] = []       # the rows its first n calls are said
        at: Optional[int] = 0
        for v in string:
            at = self._next[at].get(v)
            if at is None:
                break
            begun.append(self._from[at])
        if len(begun) == len(string):
            rows = begun[-1]
            free = next((i for i in rows if self.before[i] is None), None)
            best = (1, ("at", rows[0])) if free is None else (0, ("at", free))
            known[string] = best
            return best
        best = (float("inf"), None)
        # Behind a row nothing follows yet, which says how it begins.
        for n in range(len(begun), 0, -1):
            for i in begun[n - 1]:
                if len(self._said[i]) != n:
                    continue
                end = i
                while self.to[end] is not None and len(
                        self.cell[self.to[end]]) > 1:
                    end = self.to[end]
                if self.to[end] is not None:
                    continue
                more = 0
                if len(self.cell[end]) > 1:
                    calls, v = self.cell[end]
                    while (n + more < len(string) and string[n + more] == v
                           and calls + more < MAX_RUN):
                        more += 1
                for k in {0, more}:
                    rest = string[n + k:]
                    cost = (self.before[i] is not None) + (
                        self._find(rest, known)[0] if rest else 0)
                    if cost < best[0]:
                        best = cost, ("on", i, end, k, rest)
        run = 1
        if not isinstance(string[0], tuple):
            while (run < min(len(string), MAX_RUN)
                   and string[run] == string[0]):
                run += 1
        for k in range(run, 0, -1):
            cost = 1 + (self._find(string[k:], known)[0] if string[k:] else 0)
            if cost < best[0]:
                best = cost, ("new", k)
        known[string] = best
        return best

    def add(self, string: tuple, known: Optional[dict] = None) -> int:
        """The row `string` is said from, laid where it was not. `known`: what
        `_find` found on the table as it stands."""
        if known is None:
            known = {}
        how = self._find(string, known)[1]
        if how[0] == "at":
            return how[1]
        if how[0] == "on":
            _, i, end, k, rest = how
            if k:
                self.cell[end] = (self.cell[end][0] + k, self.cell[end][1])
                self._index(end)
            if rest:
                j = self.add(rest)
                if self.to[end] is not None:       # taken by the rest's own
                    return self.add(string)
                self._link(end, j)
                self._index(end)
            return i
        k = how[1]
        i = self._row(string[0] if isinstance(string[0], tuple)
                      else (k, string[0]))
        if string[k:]:
            self._link(i, self.add(string[k:], known))
        self._index(i)
        return i

    def lay(self) -> Tuple[List[tuple], List[int]]:
        """(the table's rows, those a cell stands on), a jump's target counted
        from 1 at the first of them. What nothing follows stands first and
        runs into the next; a loop's end closes the table."""
        chains = []
        for i in range(len(self.cell)):
            if self.before[i] is None:
                chain = [i]
                while (self.to[chain[-1]] is not None
                       and self.before[self.to[chain[-1]]] == chain[-1]):
                    chain.append(self.to[chain[-1]])
                chains.append(chain)
        chains.sort(key=lambda c: self.to[c[-1]] is not None)
        at: Dict[int, int] = {}
        size = 0
        for chain in chains:
            for i in chain:
                at[i] = size = size + 1
            size += self.to[chain[-1]] is not None
        out: List[tuple] = []
        for chain in chains:
            for i in chain:
                c = self.cell[i]
                out.append(_setrow(c[0]) if len(c) == 1
                           else (c[0], c[1] & 0xFF))
            if self.to[chain[-1]] is not None:
                out.append((0xFF, at[self.to[chain[-1]]]))
        return out, sorted(at.values())


def _build(loops: List[List[int]], strings: List[tuple],
           under: float = float("inf")) -> Optional[_StringTable]:
    """The table of `loops` and then `strings`, or None as soon as it has not
    stayed `under` that many rows: a table never gives one back."""
    table = _StringTable(max(map(len, strings), default=1))
    for shape in loops:
        table.loop(shape)
    for string in strings:
        table.add(string)
        if len(table) >= under:
            return None
    return table


class Cover:
    """A pulse table every ask is said from. `rows`, jumps counted from 1 at
    the first; `loops`, how many of them never end; `entries`, a place each a
    `Lead` whose `phase` is its row, the only thing that tells two apart."""

    def __init__(self, table: _StringTable, loops: int):
        self.rows, at = table.lay()
        self.loops = loops
        self.entries = [Lead(STILL, k - 1, (), self._width(k - 1))
                        for k in at]
        self._said: Dict[Lead, List[int]] = {}

    def _width(self, k: int) -> Optional[int]:
        left, right = self.rows[k]
        return (left & 0x0F) << 8 | right if 0x80 <= left < 0xFF else None

    def says(self, e: Lead, n: int) -> List[int]:
        """The speeds of `e` on its first `n` calls behind the width it sets,
        or up to the next width."""
        got = self._said.get(e)
        if got is None or len(got) < n and got[-1:] != [None]:
            got, k = [], e.phase + (e.width is not None)
            while len(got) < 2 * n + 1:
                left, right = self.rows[k]
                if left == 0xFF:
                    k = right - 1
                    left, right = self.rows[k]
                if left >= 0x80:
                    got.append(None)               # a width: right no longer
                    break
                got += [right - 0x100 if right & 0x80 else right] * left
                k += 1
            self._said[e] = got
        return got

    def reach(self, e: Lead, want: List[int]) -> int:
        """On how many of its first calls `e` runs at the speeds `want`."""
        return next((k for k, (a, b) in enumerate(zip(
            want, self.says(e, len(want)))) if a != b), len(want))


# What `cover_table` found, by all it looks at: Chimera's is a long search, and a song
# is converted many times in a process that searches or tests its presets.
_COVERED: Dict[tuple, Optional[Cover]] = {}


def cover_table(voices: List[tuple], multiplier: int, room: int
                ) -> Optional[Cover]:
    """A table of at most `room` rows that says every ask, or None where none
    was found. `voices`: (rows, `Track`, first call, calls a row, the ticks
    whose row sets the width whatever is held).

    The strings go in longest first, beside the loops of the player's own steps
    that save rows. While that is over `room`, each string goes in before the
    others, or behind them, where that takes fewer: turn about, until a round
    has saved less than is still to go."""
    known = {STILL: [0]}
    for _, t, *_ in voices:
        for loop in set(t.steps.values()) - set(known):
            shape = loop_shape(loop, multiplier)
            if shape is not None:
                known[loop] = shape
    strings = sorted({
        ((ask.width,),) * (ask.width is not None) + ask.speeds
        for v in voices for _, _, _, ask in _asking_rows(*v)
        }, key=lambda s: (-len(s), [
            v if isinstance(v, tuple) else (v, 0) for v in s]))
    order = sorted(known)
    # One that steps too rarely to be asked for whole is not worth its rows.
    loops = [k for k in order if len(known[k]) <= max(map(len, strings))]
    asked = tuple(strings), tuple((k, tuple(known[k])) for k in order), room
    if asked in _COVERED:
        return _COVERED[asked]

    def build(some: List[StepLoop], these: List[tuple],
              under: float = float("inf")) -> Optional[_StringTable]:
        return _build([known[k] for k in some], these, under)

    best = build(loops, strings)
    better = True
    while better and len(best) > room:
        better = False
        for loop in order:
            if loop == STILL:
                continue
            some = sorted(set(loops) ^ {loop})
            other = build(some, strings, len(best))
            if other is not None:
                loops, best, better = some, other, True
    last, saved = True, len(best)
    while room < len(best) <= room + saved:
        last, was = not last, len(best)
        for string in list(strings):
            rest = [s for s in strings if s != string]
            these = rest + [string] if last else [string] + rest
            other = build(loops, these, len(best))
            if other is not None:
                strings, best = these, other
            if len(best) <= room:
                break
        saved = was - len(best)
    _COVERED[asked] = Cover(best, len(loops)) if len(best) <= room else None
    return _COVERED[asked]


def name_rows(rows: List[TickRow], t: Track, first: int, row_calls: int,
              again: set, table: Cover) -> int:
    """Give each row whose running program is not right up to the next one the
    entry that is, for the longest. A note whose instrument has to say it takes
    one that instrument says already, if any will do. Returns the calls on
    which the width is then the original's: all but those before a run's first
    row that can say it."""
    asking = list(_asking_rows(rows, t, first, row_calls, again))
    taken: Dict[int, List[Lead]] = {}
    for x in rows:
        x.entry = x.runs = None
    entry: Optional[Lead] = None         # what runs, from call `since` on
    since = 0
    for x, s, end, ask in asking:
        if ask.width is None and entry is not None and not x.note:
            k, n = s - since, len(ask.speeds)
            if table.says(entry, k + n)[k:k + n] == list(ask.speeds):
                continue
        at = s + (ask.width is not None)
        want = [t.speed.get(c, 0) for c in range(at, end)]
        those = [] if x.free else [
            e for e in taken.setdefault(x.instr, []) if e.width == ask.width
            and table.reach(e, want) >= len(ask.speeds)]
        far, entry = max(
            ((table.reach(e, want), e) for e in those or table.entries
             if e.width == ask.width), key=lambda got: (got[0], -got[1].phase))
        assert far >= len(ask.speeds), "an ask the table does not say"
        if not (x.free or those):
            taken[x.instr].append(entry)
        x.entry = x.runs = entry
        since = at
    right, said = 0, False
    for i, x in enumerate(rows):
        said = x.entry is not None or (
            said and rows[i - 1].tick + 1 == x.tick)
        right += (row_calls - x.note) * said
    return right

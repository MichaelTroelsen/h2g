"""`pulse_dwell` for a player that steps the width every few ticks.

Monty_on_the_Run's record rate `$90` is a step of $80 every second tick
(`DEC counter,X / BPL`), on rows of two ticks. A pulse program slews at the
mean rate, $20 a call, so our width moves on every frame and the original's on
every other one, and stands still a tick at each fetch besides. The loops of
`pulse_dwell` say that too -- one step and its wait, for ever -- but its planner
reads one tick a row and one step a tick. Three things differ here:

* **the count is part of the phase.** Where in its `delay` ticks a voice stands
  decides the call of the next step, and a fetch holds the count as well as the
  width. The plan `patterns.collect_pulse_phases` hands over has no count, so
  the group is walked again (`walk_group`): the player's own loop, X = 2, 1, 0
  within a tick, over the records' widths and the voices' cells. It gives the
  chip's width on every tick, also where two voices step one record.
* **a turn may fall inside a row**, where nothing can be commanded. The row
  before it then names a LEAD: the calls up to the turn written out, and a jump
  into the other loop.
* **a step can fall on a note's init call**, which jumps past `mt_pulseexec`
  (player.s): it is taken on the call after it.

Everything is said call by call. `Track.speed` is what the original's width
does on each of our calls; an entry is right where the loop it runs into gives
those speeds; and a row gets a command only where what the voice is running
does not. The one named is the one that stays right the longest.

**On the finished song.** A turn takes a command column in the middle of a
note, and the passes that write vibrato and slides want those too: planned
before them, the commands cost Devils_Galop 68 of its 208 looped vibratos and
Battle_of_Britain its slides through a rest. So `read_dwell` only reads the
original where the plan is made, and `dwell_song` writes last. It needs no
empty column: a command from 5 up leaves the running effect alone (player.s
`mt_tick0_5`...`mt_tick0_f` store neither `mt_chnfx` nor `mt_chnparam`), so a
row that only repeats the slide or the vibrato in force can carry the pointer
instead (`_free_rows`).

**Where the table is too small** (Monty_on_the_Run asks 765 rows of 238) the
entries least missed a row they cost give way (`fit_table`), and the rows are
then named over again from the ones left, each by what the width is least off
under until the next (`replan`).

**A note held over the orderlist's end** sweeps on through the rows it comes
back to, up to the voice's next note. On the first pass nothing had sounded
there yet, so a plan of one lap names nothing on them, and the loop the note
left running -- which never turns by itself -- goes past the player's bound:
Commodore_64_Music_Examples $E00 to $FC0, Master_of_Magic down through $000.
Such an orderlist holds those rows a second time as the second pass plays them,
and goes back to the row after them instead (`_carried_rows`).
"""
from collections import Counter
from heapq import heappop, heappush
from itertools import accumulate, repeat
from operator import and_, sub
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from . import constants as _gw_constants
from .call_phase import ONSET_CALL
from .constants import (CMD_SETPULSEPTR, CMD_TONEPORTA, CMD_VIBRATO,
                        GT_FIRST_NOTE, GT_LAST_NOTE)
from .pulse import (PACKED_PATTERN_LIMIT, PulseVoiceCell, _setrow,
                    packed_pattern_size)
from .pulse_carry import MAX_RUN
from .pulse_dwell import GT_MAX_PATTERN_ROWS, MODULATION_MAX, MODULATION_MIN
from .pulse_dwell_tail import Piece, TailVoice, tail_orders

# How many of the coming steps an entry may be aligned on: past a turn inside
# the row the loop to run into is the one of the step after it.
ANCHORS = 4
_RECORD_PULSE = 3                  # an instrument record's pulse pointer
_RECORD_VIBRATO = 5                # and its vibrato's speed-table entry
_CMD_SETTEMPO = 0x0F
# How far a width is off, by its difference modulo $1000.
_FAR = [min(d, 0x1000 - d) for d in range(0x1000)]


class StepLoop(NamedTuple):
    """One endless sweep: the step, its sign, and the calls from one step to
    the next. `turns` > 0 is a whole triangle at the mean rate instead, that
    many steps' time each way: it needs no command to turn, and moves on every
    call."""
    step: int
    sign: int
    period: int
    turns: int = 0


STILL = StepLoop(0, 1, 1)          # nothing left to step on


class Lead(NamedTuple):
    """Where a command sends the voice: the speeds of the calls before the
    loop, the call of the loop's period it is then on, and the width set first
    (None: the voice keeps its own)."""
    loop: StepLoop
    phase: int
    lead: Tuple[int, ...]
    width: Optional[int]


def _entry_key(e: Lead) -> tuple:
    """An order over entries, whose widths may be None."""
    return e[:3], e.width is not None, e.width or 0


class TickRow:
    """One row of a voice under a sweeping record: `num` is the record,
    `instr` the finished song's instrument."""

    __slots__ = ("play", "row", "note", "free", "tick", "num", "instr",
                 "entry", "runs")

    def __init__(self, play, row, note, free, tick, num, instr):
        self.play, self.row, self.note, self.free = play, row, note, free
        self.tick, self.num, self.instr = tick, num, instr
        self.entry: Optional[Lead] = None    # what its command names
        self.runs: Optional[Lead] = None     # that, or its instrument's own


def spread(amount: int, call: int, multiplier: int) -> List[tuple]:
    """[(call, speed)] of a step sounding on `call`: alone where a row can
    carry it, else over calls of the same frame, and on past it where the
    frame has too few."""
    if MODULATION_MIN <= amount <= MODULATION_MAX:
        return [(call, amount)]
    size, sign = abs(amount), 1 if amount > 0 else -1
    most = MODULATION_MAX if amount > 0 else -MODULATION_MIN
    n = -(-size // most)
    frame = call // multiplier * multiplier
    start = max(frame, call - ONSET_CALL, min(call, frame + multiplier - n))
    # The most first: what does not fit the frame is the least it can be.
    return [(start + k, sign * min(most, size - k * most))
            for k in range(n)]


def loop_shape(loop: StepLoop, multiplier: int) -> Optional[List[int]]:
    """The loop's speed on every call of its period, the step's first at 0,
    or None where a step takes more calls than there are."""
    if loop.turns:
        rate, leg = loop.step // loop.period, loop.turns * loop.period
        return [rate * loop.sign] * leg + [-rate * loop.sign] * leg
    calls = spread(loop.step * loop.sign, 0, multiplier)
    if len(calls) > loop.period:
        return None
    return [v for _, v in calls] + [0] * (loop.period - len(calls))


def walk_group(g: int, tracks, patterns, sims: dict, ticks: int, start: tuple,
               event_rows: Optional[dict], rows: int,
               carries: bool = False, vibrato=None) -> List[list]:
    """[voice][row] of the group's first `rows` rows, each (pass, position,
    pattern row, kind, instrument, [(width on the chip or None, step or
    None)] a tick): `patterns._walk_triangle_group`'s loop with the reading it
    throws away. `step` is (size, delay) of the record on a tick it steps.
    `carries`: a record's sweep is handed the carry its add meets
    (`lo_phase.PulseLoSim.carry_for`), as that loop does. `vibrato`: that
    carry out of the voices' own counters (`voice_vib.VoiceVibrato`)."""
    from ..patterns import GT_ORDER_RESTART, _NoteDur, _triangle_rows
    prefetch, voices = start
    cells = [PulseVoiceCell(*v[1:]) for v in voices]
    first = [v[0] for v in voices]
    recs = {n: s.clone() for n, s in sims.items()}
    carried = [s for s in recs.values()
               if carries and getattr(s, "VIB_CARRY", False)]
    swing = vibrato.run() if vibrato is not None else None
    for n in range(prefetch):
        for x in (2, 1, 0):
            sim, carry = recs.get(first[x]), 0
            if swing is not None:
                if n == 0 and x == vibrato.mute:
                    continue
                carry = swing.carry(x, first[x], vibrato.durs[x])
            if sim is not None:
                if swing is not None:
                    sim.pending_carry = carry
                sim.cell = cells[x]
                if sim in carried:
                    sim.pending_carry = sim.carry_for(n, sim.lead_dur[x])
                sim.advance(1)
    its = []
    for x in range(3):
        track = tracks[3 * g + x]
        end = track.index(GT_ORDER_RESTART)
        its.append(_triangle_rows(
            track, end, track[end + 1] if end + 1 < len(track) else 0,
            patterns, event_rows))
        if carried:
            its[x] = _NoteDur(its[x], carried[0].lead_dur[x])
        elif swing is not None:
            its[x] = _NoteDur(its[x], vibrato.durs[x])
    out: List[list] = [[], [], []]
    chip: List[Optional[int]] = [None] * 3
    for at_row in range(rows):
        cur = [next(it, None) for it in its]
        read: List[list] = [[], [], []]
        for k in range(ticks):
            for x in (2, 1, 0):
                at = cur[x]
                if at is None:
                    continue
                kind, instr, fetch = at[3:]
                sim, step = recs.get(instr or first[x]), None
                carry = (0 if swing is None or k == 0 and fetch else
                         swing.carry(x, instr or first[x], its[x].last_dur))
                if sim is None:
                    chip[x] = None
                elif k == 0 and fetch:
                    if kind == "note":
                        chip[x] = sim.width
                else:
                    sim.cell = cells[x]
                    before, sign = sim.width, sim.direction
                    if sim in carried:
                        sim.pending_carry = sim.carry_for(
                            prefetch + at_row * ticks + k, its[x].last_dur)
                    elif swing is not None:
                        sim.pending_carry = carry
                    sim.advance(1)
                    if sim.width != before:
                        chip[x] = sim.width
                        step = (sim.step * sign, sim.delay)
                read[x].append((chip[x], step))
        for x in range(3):
            if cur[x] is not None:
                out[x].append(cur[x][:5] + (read[x],))
    return out


class Track:
    """What the original's width does on each of our calls, one voice."""

    def __init__(self) -> None:
        self.speed: Dict[int, int] = {}
        self.width: Dict[int, int] = {}     # after the call
        self.steps: Dict[int, StepLoop] = {}     # first call of a step


def _signed(a: int) -> int:
    return (a + 0x800) % 0x1000 - 0x800


def read_track(rows: List[TickRow], reads: List[list], first: int,
               row_calls: int, tick_calls: int, multiplier: int
               ) -> Track:
    """`rows` and what `walk_group` read on each, as speeds and widths a
    call. `tick` counts rows here."""
    t = Track()
    prev: Optional[TickRow] = None
    was = 0
    held: Dict[int, int] = {}            # call -> speed of the run
    begin = 0

    def close(end: int) -> None:
        width = t.width.get(begin - 1)
        if width is None:
            return
        late = 0
        for x in range(begin, end):
            # Two steps on one call (a record another voice steps too, a step
            # an init call put off) can be more than a row carries.
            due = held.get(x, 0) + late
            now = max(MODULATION_MIN, min(MODULATION_MAX, due))
            late, width = due - now, (width + now) & 0xFFF
            t.speed[x], t.width[x] = now, width

    for x, read in zip(rows, reads):
        own = (prev is not None and prev.tick + 1 == x.tick
               and prev.num == x.num)
        onset = first + row_calls * x.tick
        if not own:
            if prev is not None:
                close(first - ONSET_CALL + row_calls * (prev.tick + 1))
            begin = onset - (0 if x.note else ONSET_CALL)
            held, was = {}, read[0][0]
            t.width[begin - 1] = was
        elif x.note and held.get(onset - 1):
            # The init call runs no pulse: what falls on it comes a call late.
            late = held.pop(onset - 1)
            held[onset] = held.get(onset, 0) + late
        for k, (width, step) in enumerate(read):
            amount = _signed(width - was)
            was = width
            if not own and k == 0:
                continue
            if not amount:
                continue
            got = spread(amount, onset + k * tick_calls, multiplier)
            for c, v in got:
                held[c] = held.get(c, 0) + v
            if step is not None:
                t.steps[got[0][0]] = StepLoop(
                    abs(amount), 1 if amount > 0 else -1,
                    step[1] * tick_calls)
        prev = x
    if prev is not None:
        close(first - ONSET_CALL + row_calls * (prev.tick + 1))
    return t


class _Program:
    """What the voice runs from `start` on."""

    def __init__(self, entry: Lead, start: int, shape: Optional[List[int]]):
        self.entry, self.shape = entry, shape
        self.start = start + (entry.width is not None)

    def speed(self, call: int) -> int:
        k = call - self.start
        if k < 0:
            return 0
        if k < len(self.entry.lead):
            return self.entry.lead[k]
        if self.shape is None:
            return 0
        return self.shape[(self.entry.phase + k - len(self.entry.lead))
                          % len(self.shape)]


def choose(t: Track, s: int, until: int, end: int, width: Optional[int],
           shapes: Dict[StepLoop, List[int]], multiplier: int) -> Lead:
    """The entry for a command that runs from call `s`: right up to `until`,
    where the next can be written, and for as long as it can be after that,
    before `end`."""
    at = s + (width is not None)
    best = None
    anchors = [c for c in range(max(at - multiplier + 1, 0), end)
               if c in t.steps][:ANCHORS]
    for a in anchors:
        loop = t.steps[a]
        shape = shapes.get(loop)
        if shape is None:
            shape = loop_shape(loop, multiplier)
            if shape is None:
                continue
            shapes[loop] = shape
        p = len(shape)
        wrong = [x for x in range(at, min(until, end))
                 if shape[(x - a) % p] != t.speed[x]]
        lead = wrong[-1] + 1 - at if wrong else 0
        reach = min(until, end)
        while reach < end and shape[(reach - a) % p] == t.speed[reach]:
            reach += 1
        got = (-reach, lead, a, Lead(
            loop, (at + lead - a) % p,
            tuple(t.speed[x] for x in range(at, at + lead)), width))
        if best is None or got[:3] < best[:3]:
            best = got
    # Nothing left to step on: written out, and it stands there.
    last = max((x for x in range(at, end) if t.speed[x]), default=at - 1)
    if best is None or -best[0] < end and last < min(until, end):
        shapes[STILL] = [0]
        return Lead(STILL, 0, tuple(t.speed[x] for x in range(at, last + 1)),
                    width)
    return best[3]


def _reach(rows: List[TickRow], i: int, first: int, row_calls: int
           ) -> Tuple[int, int]:
    """(the next row that can be written, the end of the run or the next
    note), as calls, for a command on row `i`."""
    end = first - ONSET_CALL + row_calls * (rows[i].tick + 1)
    until = None
    for j in range(i + 1, len(rows)):    # no copy of the rest: a call a row
        was, y = rows[j - 1], rows[j]
        if y.tick != was.tick + 1 or y.note or y.num != was.num:
            break
        if until is None and y.free:
            until = end
        end += row_calls
    return (end if until is None else until), end


def _reset_rows(rows: List[TickRow], plays) -> set:
    """The tick of the first row of each of `plays` that can be written."""
    firsts = (next((x.tick for x in rows if x.play >= p and x.free), None)
              for p in plays)
    return {f for f in firsts if f is not None}


def plan_rows(rows: List[TickRow], t: Track, first: int, row_calls: int,
              shapes: Dict[StepLoop, List[int]], multiplier: int,
              own_entry: Optional[Dict[int, Lead]] = None,
              reset: frozenset = frozenset()
              ) -> Tuple[int, int, Dict[int, Counter]]:
    """Give each row that needs one its entry. Returns (calls under a
    sweeping record, calls our width is the original's on, what the notes no
    command can be written on ask of their instrument's own pointer:
    {instrument: {entry: rows}}). `own_entry` is what those pointers name.
    `reset`: plays the orderlist comes back to, whose first row that can sets
    the width whatever the voice holds."""
    asks: Dict[int, Counter] = {}
    ours: Optional[int] = None
    prog: Optional[_Program] = None
    calls = right = 0
    again = _reset_rows(rows, reset)
    for i, x in enumerate(rows):
        b = first - ONSET_CALL + row_calls * x.tick
        s, e = b + x.note, b + row_calls
        own = i > 0 and rows[i - 1].tick + 1 == x.tick
        if not own:
            ours, prog = None, None
        want = t.width.get(s - 1)
        if x.note:
            prog = None
        until, end = _reach(rows, i, first, row_calls)
        # A stand still on a row that cannot be written (a tie's fetch) is
        # said on the last one before it that can.
        need = (x.tick in again or prog is None or ours != want or any(
            prog.speed(c) != t.speed.get(c, 0)
            for c in range(s, max(e, until))))
        x.entry = None
        named = None
        if x.note and not x.free and own_entry is not None:
            named = own_entry.get(x.instr)
        elif need and (x.free or x.note):
            width = (None if ours is not None and ours == want
                     and x.tick not in again else t.width[s])
            named = choose(t, s, until, end, width, shapes, multiplier)
            if x.free:
                x.entry = named
            else:
                asks.setdefault(x.instr, Counter())[named] += (
                    (end - b) // row_calls)
        x.runs = named
        if named is not None:
            prog = _Program(named, s, shapes.get(named.loop))
        for c in range(s, e):
            calls += 1
            if named is not None and named.width is not None and c == s:
                ours = named.width
            elif prog is None:
                ours = None
            elif ours is not None:
                ours = (ours + prog.speed(c)) & 0xFFF
            right += ours is not None and ours == t.width.get(c)
    return calls, right, asks


def _runs(speeds) -> List[tuple]:
    rows: List[tuple] = []
    for v in speeds:
        if rows and rows[-1][1] == v & 0xFF and rows[-1][0] < MAX_RUN:
            rows[-1] = (rows[-1][0] + 1, v & 0xFF)
        else:
            rows.append((1, v & 0xFF))
    return rows


class Use(NamedTuple):
    """One time an entry is run: from call `start` to the next one's `stop`,
    and up to `tail` the width it left."""
    track: "Track"
    start: int
    stop: int
    tail: int


def entry_uses(rows: List[TickRow], t: Track, first: int, row_calls: int
               ) -> Dict[Lead, List[Use]]:
    """{entry: where the voice runs it}."""
    out: Dict[Lead, List[Use]] = {}
    end = tail = 0
    after: Optional[TickRow] = None
    for x in reversed(rows):
        b = first - ONSET_CALL + row_calls * x.tick
        if after is None or after.tick != x.tick + 1:
            end = tail = b + row_calls
        if x.runs is not None:
            s = b + x.note
            out.setdefault(x.runs, []).append(Use(t, s, end, tail))
            end = b
            if x.runs.width is not None:
                tail = b
        after = x
    return out


def _sounding(entry: Lead, shape: Optional[List[int]], n: int) -> List[int]:
    """The speeds `entry` runs on its first `n` calls or more:
    `_Program.speed` as a list, for the sums that walk a whole stretch."""
    out = list(entry.lead)
    if len(out) < n:
        if shape is None:
            out += [0] * (n - len(out))
        else:
            k = entry.phase % len(shape)
            out += (shape[k:] + shape[:k]) * ((n - len(out)) // len(shape) + 1)
    return out


def _miss(entry: Lead, uses: List[Use], shape: List[int]) -> int:
    """How far the width is off, summed over the calls, where `entry` is run
    in the place of what `uses` asked."""
    total = 0
    speeds = _sounding(entry, shape, max(
        (stop - s for _, s, stop, _ in uses), default=0))
    for t, s, stop, tail in uses:
        off = 0
        if entry.width is not None:
            off = _signed(entry.width - t.width[s])
            total += abs(off)
            s += 1
        offs = list(accumulate(map(sub, speeds, map(
            t.speed.get, range(s, stop), repeat(0))), initial=off))
        total += sum(map(abs, offs)) - abs(off)
        total += abs(offs[-1]) * (tail - stop)
    return total


def _slope(e: Lead, use: Use) -> Optional[Lead]:
    """`e` as a triangle at the player's mean rate, where its lead turns more
    than once: a stretch of rows whose command columns are all taken, written
    out step by step for as long as it lasts. Halfway up each step where the
    original jumps; None where the rate is no whole number a call."""
    t, at = use.track, use.start + (e.width is not None)
    calls = [c for c in range(at, at + len(e.lead)) if c in t.steps]
    flips = [k for k in range(1, len(calls))
             if t.steps[calls[k]].sign != t.steps[calls[k - 1]].sign]
    if len(flips) < 2:
        return None
    turn = calls[flips[0]]
    loop = t.steps[turn]._replace(turns=flips[1] - flips[0])
    if loop.step % loop.period:
        return None
    rate, apex = loop.step // loop.period, turn - loop.period // 2
    first = _signed(t.width[turn - 1] + rate * loop.sign * (
        apex - 1 - at) - t.width[at - 1])
    if not MODULATION_MIN <= first <= MODULATION_MAX:
        return None
    return Lead(loop, (at + 1 - apex) % (2 * loop.turns * loop.period),
                (first,), e.width)


def fit_table(uses: Dict[Lead, List[Use]], room: int, lay,
              shapes: Dict[StepLoop, List[int]]
              ) -> Optional[Tuple[Dict[Lead, Lead], int]]:
    """({entry: the one that stands for it}, how many gave way) with the table
    in `room`: while it is over, the entry whose uses are least off a row
    saved on another of the entries takes that one.

    How far off is a sum over uses, so it is kept for the uses each entry
    came with: an entry that takes others is priced by adding theirs."""
    uses = dict(uses)
    stands = {e: e for e in uses}
    gone = 0
    size: Dict[StepLoop, int] = {}

    def rows_of(loop: StepLoop, less: Optional[Lead] = None) -> int:
        some = {e for e in uses if e.loop == loop and e != less}
        return len(lay(some)[0]) if some else 0

    saved: Dict[Lead, int] = {}
    for loop in {e.loop for e in uses}:
        size[loop] = rows_of(loop)
    if sum(size.values()) > room:
        for e in list(uses):
            o = _slope(e, uses[e][0])
            if o is not None:
                shapes[o.loop] = loop_shape(o.loop, 1)
                uses[o] = uses.get(o, []) + uses.pop(e)
                stands[e] = o
        size = {loop: rows_of(loop) for loop in {e.loop for e in uses}}
    came = dict(uses)                # the uses each entry came with
    taken = {e: [e] for e in uses}   # whose uses each entry now has
    miss: Dict[Tuple[Lead, Lead], int] = {}
    keys = {e: _entry_key(e) for e in uses}
    # {entry: (how far off, key, entry) of the one it would be least off on}
    nearest: Dict[Lead, Optional[tuple]] = {}
    while sum(size.values()) > room:
        best = None
        for e in uses:
            if e not in saved:
                saved[e] = size[e.loop] - rows_of(e.loop, e)
            if saved[e] <= 0:
                continue
            if e not in nearest:
                least = None
                for o in uses:
                    if o == e or (o.width is None) != (e.width is None):
                        continue
                    far = 0
                    for m in taken[e]:
                        one = miss.get((m, o))
                        if one is None:
                            one = miss[(m, o)] = _miss(
                                o, came[m], shapes[o.loop])
                        far += one
                    if least is None or (far, keys[o]) < least[:2]:
                        least = far, keys[o], o
                nearest[e] = least
            if nearest[e] is None:
                continue
            got = nearest[e][0] / saved[e], keys[e], nearest[e][1]
            if best is None or got < best[0]:
                best = got, e, nearest[e][2]
        if best is None:
            return None
        _, e, o = best
        uses[o] = uses[o] + uses.pop(e)
        taken[o] += taken.pop(e)
        stands = {k: o if v == e else v for k, v in stands.items()}
        nearest = {k: v for k, v in nearest.items() if k not in (e, o)
                   and (v is None or v[2] != e)}
        saved = {k: v for k, v in saved.items() if k.loop != e.loop}
        size[e.loop] = rows_of(e.loop)
        gone += 1
    return stands, gone


def replan(rows: List[TickRow], t: Track, first: int, row_calls: int,
           menu: List[Lead], shapes: Dict[StepLoop, List[int]],
           own: Dict[int, Lead], fixed: set) -> int:
    """Name the entries of `menu` over again, where some that `plan_rows`
    asked for had to go: on each row it commanded, and on each free one the
    voice reaches with another width, the entry the width is least off under
    until the next command -- or none. Rows whose tick is in `fixed` set the
    width whatever the voice holds. Returns the calls' sum of how far."""
    # Where each row's command is relieved: the next one's row, the next
    # width's.
    until: List[Tuple[int, int]] = []
    end = tail = 0
    after: Optional[TickRow] = None
    for x in reversed(rows):
        b = first - ONSET_CALL + row_calls * x.tick
        if after is None or after.tick != x.tick + 1:
            end = tail = b + row_calls
        until.append((end, tail))
        if x.runs is not None:
            end = b
            if x.runs.width is not None:
                tail = b
        after = x
    until.reverse()

    sounded: Dict[int, List[int]] = {}   # id(entry) -> `_sounding` of it

    def off_under(entry: Lead, shape, start: int, off: int, s: int, stop: int,
                  theirs: List[int], limit: int) -> Tuple[int, int]:
        """(sum, last) of how far the width is off over the calls `s` to
        `stop`, on which the original runs `theirs`, under `entry` running
        from `start`. A width that alone is past `limit` has lost already
        and the rest is not summed."""
        total, k = 0, s - start
        if k == -1 and s < stop:         # the width is set on the first call
            off = _signed(entry.width - t.width[s])
            total, s, k, theirs = abs(off), s + 1, 0, theirs[1:]
            if total > limit:
                return total, off
        if s >= stop:
            return total, off
        n = max(stop - start, 0)
        speeds = sounded.get(id(entry))
        if speeds is None or len(speeds) < n:
            speeds = sounded[id(entry)] = _sounding(entry, shape, 2 * n)
        ours = speeds[k:n] if k >= 0 else [0] * -k + speeds[:n]
        offs = list(accumulate(map(sub, ours, theirs), initial=off))
        total += sum(map(_FAR.__getitem__, map(
            and_, offs, repeat(0xFFF)))) - _FAR[off & 0xFFF]
        return total, _signed(offs[-1])

    def theirs_of(s: int, stop: int) -> List[int]:
        return list(map(t.speed.get, range(s, stop), repeat(0)))

    total = 0
    ours: Optional[int] = None           # our width, once one was set
    prog: Optional[_Program] = None
    before: Optional[TickRow] = None
    for x, (stop, relief) in zip(rows, until):
        b = first - ONSET_CALL + row_calls * x.tick
        s, e = b + x.note, b + row_calls
        if before is None or before.tick + 1 != x.tick:
            prog, ours = None, None
        off = 0 if ours is None else _signed(ours - t.width.get(s - 1, ours))
        asked = x.runs is not None
        x.entry = None
        if x.note and not x.free:
            named = own.get(x.instr)
            prog = None if named is None else _Program(
                named, s, shapes[named.loop])
        elif x.free and (asked or off):
            ways = [] if x.note or prog is None or x.tick in fixed else [
                (prog.entry, prog.shape, prog.start, None)]
            ways += [(m, shapes[m.loop], s + (m.width is not None), m)
                     for m in menu if m.width is not None or (
                         ours is not None and x.tick not in fixed)]
            theirs = theirs_of(s, stop)
            best, least = None, float("inf")
            for entry, shape, start, m in ways:
                far, last = off_under(entry, shape, start, off, s, stop,
                                      theirs, least)
                got = (far + abs(last) * (relief - stop), m is not None)
                if best is None or got < best:
                    best, least, named, chosen = got, got[0], (entry, start), m
            if best is not None:
                entry, start = named
                if chosen is not None:
                    prog = _Program(entry, s, shapes[entry.loop])
                x.entry = chosen
        if prog is not None:
            total += off_under(prog.entry, prog.shape, prog.start, off, s, e,
                               theirs_of(s, e), float("inf"))[0]
            for c in range(s, e):
                if c == s and prog.start == s + 1:
                    ours = prog.entry.width
                elif ours is not None:
                    ours = (ours + prog.speed(c)) & 0xFFF
        before = x
    return total


def lay_leads(entries: List[Lead], shape: List[int], base: int
              ) -> Tuple[List[tuple], Dict[Lead, int]]:
    """(rows, {entry: 1-based index}) of one loop and every way into it, laid
    after `base` rows. One way with a lead, and one width of each way, stand
    right before what they run into; the others end in a jump. A lead that is
    another's end is a row inside it."""
    rows: List[tuple] = []
    at: Dict[Lead, int] = {}
    ways = sorted({(e.phase, e.lead) for e in entries})
    way_at: Dict[tuple, int] = {}

    def front(way: tuple) -> None:
        e = next((e for e in entries if e.width is not None
                  and (e.phase, e.lead) == way), None)
        if e is not None:
            at[e] = base + len(rows) + 1
            rows.append(_setrow(e.width))

    def spell(way: tuple) -> Optional[int]:
        """The lead's rows, one starting wherever another way's lead does, up
        to where what is left stands already: its row, None at the end."""
        front(way)
        phase, lead = way
        stop = next((k for k in range(len(lead))
                     if (phase, lead[k:]) in way_at), len(lead))
        cuts = [k for k in range(stop)
                if (phase, lead[k:]) in ways_set] + [stop]
        for k, end in zip(cuts, cuts[1:]):
            way_at[(phase, lead[k:])] = base + len(rows) + 1
            rows.extend(_runs(lead[k:end]))
        return way_at.get((phase, lead[stop:]))

    ways_set = set(ways)
    joins = {p for p, _ in ways}
    led = sorted((w for w in ways if w[1]), key=lambda w: (-len(w[1]), w))
    head = led[0] if led else ways[0]
    if led:
        spell(head)
    else:
        front(head)
    begin, period, k = head[0], len(shape), 0
    loop_at = base + len(rows) + 1
    join_at: Dict[int, int] = {}
    while k < period:
        phase = (begin + k) % period
        run = 1
        while (k + run < period and run < MAX_RUN
               and (begin + k + run) % period not in joins
               and shape[(begin + k + run) % period] == shape[phase]):
            run += 1
        join_at[phase] = base + len(rows) + 1
        rows.append((run, shape[phase] & 0xFF))
        k += run
    rows.append((0xFF, loop_at))
    for way in led:
        if way not in way_at:
            rest = spell(way)
            rows.append((0xFF, rest or join_at[way[0]]))
    for way in ways:
        if not way[1]:
            way_at[way] = join_at[way[0]]
    for e in entries:
        if e in at:
            continue
        target = way_at[(e.phase, e.lead)]
        if e.width is None:
            at[e] = target
        else:
            at[e] = base + len(rows) + 1
            rows += [_setrow(e.width), (0xFF, target)]
    return rows, at


class DwellReading(NamedTuple):
    """The original, read where the pulse plan is made. `walk(g, rows)` is
    [voice][row] of group g: (record or None, whether a note, [(width, step)]
    a tick). `clock` is {orderlist: (calls a row, calls a tick)} of those that
    play a sweeping record."""
    walk: Callable[[int, int], List[list]]
    clock: Dict[int, Tuple[int, int]]
    first: int
    seconds: float


def read_dwell(sid, det, multiplier: int, sims: dict, live, tracks, patterns,
               row_ticks: List[int], row_calls: List[int],
               event_rows: Optional[dict], lead: int, seconds: float,
               first: int):
    """The `DwellReading` of the records `live`, or why there is none. Row
    numbers count from an orderlist's start and are the one thing the passes
    after this leave alone."""
    from ..patterns import GT_ORDER_RESTART, _expand_repeats
    from .pulse import pattern_rows, triangle_start
    begin = triangle_start(sid, det, lead)
    if begin is None:
        return "the player's start state cannot be read"
    # The passes after this one write into both.
    plain = [_expand_repeats(t, fit=False)[0] for t in tracks]
    bodies = [list(p) for p in patterns]
    size = [len(pattern_rows(p)) for p in bodies]
    done: Dict[int, Tuple[int, List[list]]] = {}

    def walk(g: int, rows: int) -> List[list]:
        if g not in done or done[g][0] < rows:
            ticks = row_ticks[g]
            read = walk_group(g, plain, bodies, sims, ticks, (
                begin.prefetch(ticks), tuple(
                    (begin.instruments[x],) + begin.cells[x]
                    for x in range(3))), event_rows, rows)
            done[g] = rows, [[
                (row[4] if row[4] in live
                 and all(w is not None for w, _ in row[5]) else None,
                 row[3] == "note", row[5]) for row in voice]
                for voice in read]
        return done[g][1]

    clock: Dict[int, Tuple[int, int]] = {}
    for g in range(len(plain) // 3):
        ticks, calls = row_ticks[g], row_calls[g]
        lap = max(sum(size[b] for b in t[:t.index(GT_ORDER_RESTART)]
                      if b < len(size)) for t in plain[3 * g:3 * g + 3])
        for x, voice in enumerate(walk(g, lap)):
            if not any(num is not None for num, _, _ in voice):
                continue
            if calls % ticks:
                return (f"rows of {ticks} ticks in {calls} calls, whose "
                        "ticks no one call count spaces")
            clock[3 * g + x] = (calls, calls // ticks)
    return DwellReading(walk, clock, first, seconds)


class _Order:
    """A finished orderlist's plays, as far as they are planned: (pattern,
    transpose, first row). Behind them the list goes back to play `rejoin` of
    the first lap (None: it was planned to its end), whose end loops to
    `restart`.

    `carried`: rows of the second lap no lap's own rows can stand for. They are
    planned too, and `loop_to` is then the play the planned ones' end loops to
    (None: as above), so that every lap's end runs into them."""

    def __init__(self, track, patterns, horizon: float, carried: int = 0):
        from ..patterns import (GT_ORDER_RESTART, GT_REPEAT,
                                GT_TRANSPOSE_DOWN, GT_TRANSPOSE_UP)
        from .pulse import pattern_rows
        end = track.index(GT_ORDER_RESTART)
        back = track[end + 1] if end + 1 < len(track) else 0
        lap: List[Tuple[int, int]] = []
        shift, times, self.restart = GT_TRANSPOSE_UP, 1, 0
        first_shift = shift
        for i, b in enumerate(track[:end]):
            if i == back:
                self.restart, first_shift = len(lap), shift
            if b >= GT_TRANSPOSE_DOWN:
                shift = b
            elif b >= GT_REPEAT:
                times = b - GT_REPEAT + 1
            else:
                lap += [(b, shift)] * times
                times = 1
        # A second pass in another transposition is another set of plays.
        self.sound = bool(lap) and shift == first_shift or all(
            b < GT_REPEAT or GT_REPEAT <= b < GT_TRANSPOSE_DOWN
            for b in track[:end])
        self.sound = self.sound and self.restart < max(1, len(lap))
        self.lap = len(lap)
        self.plays: List[Tuple[int, int, int]] = []
        if carried:
            horizon = max(horizon, carried + sum(
                len(pattern_rows(patterns[b])) for b, _ in lap))
        now, k = 0, 0
        while lap and (len(self.plays) < self.lap or now < horizon):
            pattern, at = lap[k]
            self.plays.append((pattern, at, now))
            now += len(pattern_rows(patterns[pattern]))
            k = k + 1 if k + 1 < self.lap else self.restart
            if not now and len(self.plays) > self.lap:
                break
        self.rejoin = k if len(self.plays) > self.lap else None
        self.loop_to: Optional[int] = None
        if carried and self.rejoin is not None:
            # Behind the carried rows, or where they are the whole lap, on
            # their own play.
            self.loop_to = (self.rejoin if self.rejoin > self.restart
                            else self.lap)

    def returns(self) -> frozenset:
        """The plays an orderlist's end comes back to."""
        if self.loop_to is not None:
            return frozenset((self.loop_to,))
        return frozenset(p for p in (self.rejoin, self.restart) if p)


def _carried_rows(order: _Order, patterns, walk) -> int:
    """How many rows behind the orderlist's end a sweeping note of the lap
    before is held for, up to and with the voice's next note, where the first
    pass over them had not that record sounding; else 0. `walk(rows)` is the
    original's rows of this voice (`DwellReading.walk`)."""
    from .pulse import pattern_rows
    size = [len(pattern_rows(patterns[b])) for b, _, _ in
            order.plays[:order.lap]]
    lap, start = sum(size), sum(size[:order.restart])
    truth = walk(2 * lap - start)
    held = 0
    while start + held < lap and not truth[lap + held][1]:
        held += 1
    if any(truth[lap + k][0] not in (None, truth[start + k][0])
           for k in range(held)):
        return held + 1
    return 0


def _free_rows(rows: List[List[int]], records,
               held: Optional[List[tuple]] = None) -> List[bool]:
    """Whether a `CMD_SETPULSEPTR` may stand on each row a voice plays, in
    play order: its command would only say again what the voice already does.
    A row without one puts the record's own vibrato in force (`mt_tick0_0`),
    1 to 4 themselves, and a note's init the record's vibrato before its
    command (player.s `mt_chnfx`, `mt_chnparam`). A vibrato of no speed is no
    effect, whichever way it is said. `held` is given what the voice holds
    going into each row: (instrument, effect in force)."""
    out: List[bool] = []
    live, now = 0, (0, 0)
    for note, instr, command, data in rows:
        if held is not None:
            held.append((live, now))
        live = instr or live
        own = (0, records[live - 1][_RECORD_VIBRATO]
               if 1 <= live <= len(records) else 0)
        fresh = (GT_FIRST_NOTE <= note <= GT_LAST_NOTE)
        if fresh and command != CMD_TONEPORTA:
            now = own
        if command > 4:
            out.append(False)
            continue
        after = own if not command else (
            (0, 0) if (command, data) == (CMD_VIBRATO, 0)
            else (command, data))
        out.append(after == now and not (fresh and command == CMD_TONEPORTA))
        now = after
    return out


def _silent_twins(records, voices: List[Tuple["_Order", List[tuple]]],
                  swept: set) -> int:
    """Give each instrument of `swept` whose vibrato some of its notes silence
    (`CMD_VIBRATO 00` from the note's own row on) a twin without one, for
    those notes: the command then says nothing, and its column is free. Not
    for a note a later row of which goes back to the record's own vibrato.
    `voices` holds each orderlist's (play, row number, row) in play order, a
    row of its own for every play, and is written to. Returns the twins."""
    from .constants import GT_TEMPO_INSTRUMENT
    twin: Dict[int, int] = {}
    for order, flat in voices:
        notes: List[list] = []           # [index, instrument, silenced]
        live = 0
        for k, (_, _, (note, instr, command, data)) in enumerate(flat):
            live = instr or live
            if (GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                    and command != CMD_TONEPORTA):
                notes.append([k, live, live in swept
                              and (command, data) == (CMD_VIBRATO, 0)
                              and bool(records[live - 1][_RECORD_VIBRATO])])
            elif notes and (instr and instr != notes[-1][1] or not command):
                notes[-1][2] = False
        named = 0                        # what the voice holds, as rewritten
        fresh = {k: (n, silent) for k, n, silent in notes}
        again = set(order.returns())
        for k, (play, _, row) in enumerate(flat):
            if play in again:            # reached from elsewhere too
                again.discard(play)
                named = 0
            if k not in fresh:
                named = row[1] or named
                continue
            n, silent = fresh[k]
            if silent and n not in twin:
                if len(records) + 1 >= GT_TEMPO_INSTRUMENT:
                    silent = False
                else:
                    copy = bytearray(records[n - 1])
                    copy[_RECORD_VIBRATO] = 0
                    records.append(copy)
                    twin[n] = len(records)
            want = twin[n] if silent else n
            if want and (row[1] or named) != want:
                row[1] = want
            named = row[1] or named
    return len(twin)


def _furthest(blob: bytes, reading: DwellReading, multiplier: int,
              reach: float, cover: bool = False) -> Optional[tuple]:
    """(seconds, the song, what was done) at the longest horizon of whole
    seconds behind the reading's, up to `reach`, whose plays still go in
    GoatTracker's patterns; None where none does. `cover`: and whose widths go
    in the pulse table, every one; `reach` itself is asked first."""
    low, high, best = int(reading.seconds), int(reach), None
    seconds = high if cover else (low + high + 1) // 2
    while low < high:
        got = _dwell_song(blob, reading, multiplier, seconds, True, cover)
        if isinstance(got, tuple):
            low, best = seconds, (seconds,) + got
        else:
            high = seconds - 1
        seconds = (low + high + 1) // 2
    return best


def dwell_song(blob: bytes, reading: DwellReading, multiplier: int,
               log=None, reach: float = 0.0, cover: bool = False,
               tail: float = 0.0, tail_band: bool = False
               ) -> Optional[bytes]:
    """`blob` with every sweeping record on loops that dwell as the player
    does, or None where that cannot be said. A song whose plays do not fit is
    planned for one lap of each orderlist alone.

    `reach`, past the reading's seconds, asks for more than that: the width
    runs free across the orderlist's end, so a later lap opens on other
    phases, and a horizon of one lap replays the first one's. The plan then
    runs as far towards `reach` as the patterns go, and the orderlists: two
    laps of Master_of_Magic are 178 patterns, but 288 and 282 entries of the
    254 a list holds (`_join`).

    `cover`: planned from the fewest table rows that say every width
    (`pulse_dwell_cover`), as far towards `reach` as those fit too; where they
    fit for no such stretch, as without.

    `tail`: from where that plan ends up to here, in seconds, the passes are
    played by the patterns it has (`pulse_dwell_tail`). `tail_band`: a width
    is one the original has where it has it within `tail` seconds, not within
    the longer walk the tail is planned from."""
    further, covered = _furthest(blob, reading, multiplier, reach, cover), cover
    if cover and further is None:
        further, covered = _furthest(blob, reading, multiplier, reach), False
    if further is not None:
        if tail:
            further = (further[0],) + _dwell_song(
                blob, reading, multiplier, further[0], True, covered, tail,
                tail_band)
        if log:
            log(f"Pulse dwell.............: planned for {further[0]} s")
            log(f"Pulse dwell.............: {further[2]}")
        return further[1]
    for seconds in (reading.seconds, 0.0):
        got = _dwell_song(blob, reading, multiplier, seconds)
        if isinstance(got, tuple):
            break
        if log:
            log(f"Pulse dwell.............: {got}; not laid"
                + (" past one lap" if seconds else ""))
    if isinstance(got, str):
        return None
    if cover:
        made = _dwell_song(blob, reading, multiplier, seconds, cover=True)
        if isinstance(made, tuple):
            got = made
        elif log:
            log(f"Pulse dwell.............: {made}")
        covered = isinstance(made, tuple)
    if tail:
        got = _dwell_song(blob, reading, multiplier, seconds,
                          cover=covered, tail=tail, tail_band=tail_band)
    if log:
        log(f"Pulse dwell.............: {got[1]}")
    return got[0]


def _join(plays: List[List[List[int]]], cuts: List[set], room: int,
          size_limit: int,
          holds: Callable[[int, List[int]], bool] = lambda v, starts: True
          ) -> Optional[List[List[int]]]:
    """Join neighbouring plays of a voice, the shortest pairs first, until
    their distinct patterns fit in `room`: the play each joined pattern starts
    at, per voice, or None where they never do. `plays[v]` is a voice's
    patterns as flat rows, joined in place; `cuts[v]` the plays a pattern must
    start at. A pattern played twice is not joined: it is one already.

    Then the voices whose orderlist does not hold its plays (`holds(v, starts
    of its patterns)`) are joined on, a pair that takes the fewest patterns
    first; there one that is played elsewhere too may go into a joined one, as
    far as `room` lets both stand. Where nothing is left to join a list stays
    too long, for the caller to refuse."""
    # Counted as it goes: a short tune parked for ten minutes is thousands of
    # plays of a few patterns.
    at = [dict(enumerate(bytes(p) for p in voice)) for voice in plays]
    after = [{i: i + 1 for i in range(len(voice) - 1)} for voice in plays]
    before = [{i + 1: i for i in range(len(voice) - 1)} for voice in plays]
    uses = Counter(p for voice in at for p in voice.values())
    # {(a pattern, the one behind it): the (voice, play)s it may be joined at}
    spots: Dict[Tuple[bytes, bytes], List[Tuple[int, int]]] = {}
    singles: List[Tuple[int, int, int, bytes, bytes]] = []
    never: set = set()

    def offer(v: int, i: int) -> None:
        j = after[v].get(i)
        if j is None or j in cuts[v]:
            return
        a, b = at[v][i], at[v][j]
        rows = (len(a) + len(b)) // 4
        if rows > GT_MAX_PATTERN_ROWS or (a, b) in never:
            return
        heappush(spots.setdefault((a, b), []), (v, i))
        if len(uses) > room:
            heappush(singles, (rows, v, i, a, b))

    def stands(v: int, i: int, a: bytes, b: bytes) -> bool:
        return at[v].get(i) == a and i in after[v] and at[v][after[v][i]] == b

    def packs(a: bytes, b: bytes) -> bool:
        both = a + b
        if packed_pattern_size([tuple(both[k:k + 4]) for k in
                                range(0, len(both), 4)]) <= size_limit:
            return True
        never.add((a, b))
        spots.pop((a, b), None)
        return False

    def join(v: int, i: int) -> None:
        j = after[v].pop(i)
        a, b = at[v][i], at[v].pop(j)
        for p in (a, b):
            uses[p] -= 1
            if not uses[p]:
                del uses[p]
        at[v][i] = a + b
        uses[a + b] += 1
        del before[v][j]
        if j in after[v]:
            k = after[v].pop(j)
            after[v][i], before[v][k] = k, i
        offer(v, i)
        if i in before[v]:
            offer(v, before[v][i])

    for v, voice in enumerate(plays):
        for i in range(len(voice)):
            offer(v, i)
    # A join makes a pattern played once one played twice, never the reverse:
    # a pair that is passed over here stays so.
    while len(uses) > room and singles:
        _, v, i, a, b = heappop(singles)
        if (stands(v, i, a, b) and a != b and uses[a] == uses[b] == 1
                and (a, b) not in never and packs(a, b)):
            join(v, i)
    fits = len(uses) <= room
    held = [not fits or holds(v, sorted(at[v])) for v in range(len(plays))]
    while not all(held):
        best = None
        for (a, b), where in list(spots.items()):
            while where and (held[where[0][0]] or not stands(*where[0], a, b)):
                heappop(where)
            if not where:
                del spots[a, b]
                continue
            gone = uses[a] == 2 if a == b else (uses[a] == 1) + (uses[b] == 1)
            more = (a + b not in uses) - gone
            key = more, (len(a) + len(b)) // 4, where[0]
            if len(uses) + more <= room and (best is None or key < best[0]):
                best = key, a, b
        if best is None:
            break
        (_, _, (v, i)), a, b = best
        if packs(a, b):
            join(v, i)
            held[v] = holds(v, sorted(at[v]))
    starts = [sorted(voice) for voice in at]
    for voice, first, patterns in zip(plays, starts, at):
        voice[:] = [list(patterns[i]) for i in first]
    return starts if fits else None


def _orderlist(order: _Order, starts: Dict[int, int], pieces: List[int],
               slots: List[int]) -> Tuple[List[int], int]:
    """(the entries before the restart marker, the one it goes back to) of
    `order` played as joined patterns: pattern `slots[k]` from piece
    `pieces[k]` on. `starts` is the piece each play starts at."""
    from ..patterns import GT_TRANSPOSE_UP
    shift_at = {starts[i]: play[1] for i, play in enumerate(order.plays)}
    moves = len({play[1] for play in order.plays}) > 1 or (
        order.plays[0][1] != GT_TRANSPOSE_UP)
    entries = []
    for piece, b in zip(pieces, slots):
        shift = next(shift_at[p] for p in range(piece, -1, -1)
                     if p in shift_at)
        entries.append((piece, shift, b))
    if order.rejoin is not None and order.loop_to is None:
        lo, hi = starts[order.rejoin], starts.get(order.lap)
        entries += [e for e in entries
                    if e[0] >= lo and (hi is None or e[0] < hi)]
    track: List[int] = []
    back, was = 0, None
    loop_to = order.restart if order.loop_to is None else order.loop_to
    goes_to = starts[loop_to]
    for piece, shift, b in entries:
        if piece == goes_to and not back and loop_to:
            back, was = len(track), None
        if moves and shift != was:
            track.append(shift)
            was = shift
        track.append(b)
    return track, back


def _dwell_song(blob: bytes, reading: DwellReading, multiplier: int,
                seconds: float, shorten: bool = False, cover: bool = False,
                tail: float = 0.0, tail_band: bool = False):
    """(the song, what was done) or why not, planned for `seconds`. `shorten`:
    an orderlist too long for its plays has them joined until it is not.
    `cover`: every width said, or why not (`pulse_dwell_cover`). `tail`: the
    seconds up to which the passes past that are played by the patterns it
    has (`pulse_dwell_tail`)."""
    from ..patterns import (GT_END_PATTERN, GT_ORDER_RESTART, GT_TRANSPOSE_UP,
                            MAX_PATTERNS)
    from ..vibrato_phase import GT_MAX_SONG_LEN
    from . import pulse_dwell_cover as _cover
    from .pulse import pattern_rows
    from .pulse_resync import _rs_read
    from .tri_loop import compact

    song = _rs_read(blob)
    if song is None:
        return "not a song it can write back"
    first = reading.first
    orders: Dict[int, _Order] = {}
    for ti in sorted(reading.clock):
        track, horizon = list(song.tracks[ti]), (
            seconds * 50 * multiplier / reading.clock[ti][0])
        orders[ti] = _Order(track, song.patterns, horizon)
        if not orders[ti].sound:
            return f"orderlist {ti} loops back in another transposition"
        carried = _carried_rows(orders[ti], song.patterns, lambda rows: (
            reading.walk(ti // 3, rows)[ti % 3]))
        if carried:
            orders[ti] = _Order(track, song.patterns, horizon, carried)

    played = {ti: [(i, r, list(row)) for i, (b, _, _) in
                   enumerate(order.plays) for r, row in
                   enumerate(pattern_rows(song.patterns[b]))]
              for ti, order in orders.items()}
    voiced = {ti: reading.walk(ti // 3, max(
        len(flat) for tj, flat in played.items() if tj // 3 == ti // 3)
        )[ti % 3] for ti in orders}
    swept: set = set()
    still: set = set()
    for ti, flat in played.items():
        truth, live = voiced[ti], 0
        if len(flat) > len(truth):
            return f"orderlist {ti} is longer than the original's"
        for tick, (_, _, (note, instr, command, data)) in enumerate(flat):
            num, sounds, _ = truth[tick]
            live = instr or live
            fresh = GT_FIRST_NOTE <= note <= GT_LAST_NOTE
            if (command == _CMD_SETTEMPO
                    and data & 0x7F != reading.clock[ti][0]):
                return "a tempo of its own inside the song"
            if num is not None and sounds and not fresh:
                return f"orderlist {ti} row {tick} lost its note"
            if fresh and command != CMD_TONEPORTA:
                (still if num is None else swept).add(live)
    if swept & still:
        return "an instrument that sweeps on one note and not on another"
    if not swept:
        return "no note of a sweeping record"
    twins = _silent_twins(song.records, [
        (order, played[ti]) for ti, order in orders.items()], swept)
    plain = {ti: [tuple(row) for _, _, row in flat]
             for ti, flat in played.items()} if tail else {}

    voices = []
    named: set = set()                   # instruments a sweeping note names
    for ti, order in orders.items():
        flat = played[ti]
        free = _free_rows([row for _, _, row in flat], song.records)
        if cover:
            for tick in _cover.tie_rows([row for _, _, row in flat],
                                        song.records, song.tables[0]):
                free[tick] = True
        rows, reads, live = [], [], 0
        for tick, (i, r, (note, instr, command, _)) in enumerate(flat):
            num, _, chip = voiced[ti][tick]
            live = instr or live
            if num is None:
                continue
            init = (GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                    and command != CMD_TONEPORTA)
            if init:
                named.add(live)
            rows.append(TickRow(i, r, init, free[tick], tick, num, live))
            reads.append(chip)
        calls, tick_calls = reading.clock[ti]
        voices.append((ti, order, rows, read_track(
            rows, reads, first, calls, tick_calls, multiplier), calls))

    shapes: Dict[StepLoop, List[int]] = {}
    own: Optional[Dict[int, Lead]] = None
    for _ in range(2):
        asks: Dict[int, Counter] = {}
        said = right = 0
        for ti, order, rows, track, calls in voices:
            a, b, c = plan_rows(rows, track, first, calls, shapes, multiplier,
                                own, order.returns())
            said, right = said + a, right + b
            for n, x in c.items():
                asks.setdefault(n, Counter()).update(x)
        if own is not None or not asks:
            break
        own = {n: min(c, key=lambda e: (-c[e], e[:3], e.width or 0))
               for n, c in asks.items()}
    # What an instrument's own pointer names: what its notes without a free
    # column need, else what most of its notes ask.
    pinned = {n: TickRow(0, 0, True, False, 0, 0, n) for n in own or {}}
    for n, x in pinned.items():
        x.entry = own[n]
    commanded = [x for _, _, rows, _, _ in voices for x in rows
                 if x.entry is not None]
    roots = {r[_RECORD_PULSE] for n, r in enumerate(song.records, 1)
             if n not in swept | named} | {
        row[3] for p in song.patterns for row in pattern_rows(p)
        if row[2] == CMD_SETPULSEPTR}
    table, moved = compact(song.tables[1], roots)

    def lay(wanted: set) -> Tuple[list, Dict[Lead, int]]:
        out: List[tuple] = []
        index: Dict[Lead, int] = {}
        for loop in sorted({e.loop for e in wanted}):
            more, at = lay_leads(sorted(
                (e for e in wanted if e.loop == loop), key=_entry_key),
                shapes[loop],
                len(table) + len(out))
            out += more
            index.update(at)
        return out, index

    uses: Dict[Lead, List[Use]] = {}
    for _, _, rows, track, calls in voices:
        for e, more in entry_uses(rows, track, first, calls).items():
            uses.setdefault(e, []).extend(more)
    room = _gw_constants.GT_MAX_TABLELEN - len(table)
    if cover:
        spans = [(rows, track, first, calls, _reset_rows(
            rows, order.returns())) for _, order, rows, track, calls in voices]
        whole = _cover.cover_table(spans, multiplier, room)
        if whole is None:
            return f"no {room} table row(s) found that say every width"
        right = sum(_cover.name_rows(*span, whole) for span in spans)
        pinned = {}
        commanded = [x for v in voices for x in v[2] if x.entry is not None]
        got = {}, 0

        def lay(wanted: set) -> Tuple[list, Dict[Lead, int]]:
            base = len(table)
            return [(a, b + base) if a == 0xFF else (a, b)
                    for a, b in whole.rows], {
                        e: base + e.phase + 1 for e in wanted}
    else:
        got = fit_table(uses, room, lay, shapes)
    if got is None:
        return "the loops do not fit the pulse table"
    stands, shared = got
    for x in pinned.values():
        x.entry = stands[x.entry]
    if shared:
        pins = {n: x.entry for n, x in pinned.items()}
        # What was missed most first: where naming the entries over again
        # leaves some unused, their rows take one of these back.
        missed = sorted((e for e, o in stands.items() if e != o),
                        key=lambda e: (-_miss(
                            stands[e], uses[e], shapes[stands[e].loop]),
                            _entry_key(e)))
        menu = set(stands.values())
        best = None
        while True:
            far = sum(replan(rows, track, first, calls, sorted(
                menu, key=_entry_key), shapes, pins,
                _reset_rows(rows, order.returns()))
                for _, order, rows, track, calls in voices)
            if best is not None and far >= best[0]:
                break
            best = far, [[x.entry for x in v[2]] for v in voices]
            menu = {x.entry for v in voices for x in v[2]
                    if x.entry is not None} | set(pins.values())
            for e in missed:
                if e not in menu and len(lay(menu | {e})[0]) <= room:
                    menu.add(e)
        for v, entries in zip(voices, best[1]):
            for x, e in zip(v[2], entries):
                x.entry = e
        commanded = [x for _, _, rows, _, _ in voices for x in rows
                     if x.entry is not None]
        shared = len(set(stands) - {x.entry for x in commanded}
                     - set(pins.values()))
    laid_rows, index = lay({x.entry for x in commanded + list(
        pinned.values())})
    default: Dict[int, Lead] = {n: x.entry for n, x in pinned.items()}
    for n in sorted(named - set(default)):
        asked = Counter(x.entry for x in commanded if x.note and x.instr == n)
        default[n] = min(asked, key=lambda e: (
            e.width is not None, -asked[e], e[:3], e.width or 0))

    copies: Optional[Dict[int, Lead]] = {}
    if cover:
        copies = _cover.clone_notes(song.records, [
            (order, played[ti], rows) for ti, order, rows, _, _ in voices],
            default)
        if copies is None:
            return "too few instruments for the notes without a column"

    for body in song.patterns:
        for r in range(0, len(body), 4):
            if body[r + 2] == CMD_SETPULSEPTR:
                body[r + 3] = moved.get(body[r + 3], body[r + 3])
    for flat in played.values():
        for _, _, row in flat:
            if row[2] == CMD_SETPULSEPTR:
                row[3] = moved.get(row[3], row[3])
    # Every play's rows with its commands, then the plays joined to fit.
    laid, cuts, begins = [], [], []
    for ti, order, rows, _, _ in voices:
        by_play: Dict[int, List[TickRow]] = {}
        for x in rows:
            if x.free and x.entry is not None and not (
                    x.note and x.entry == default[x.instr]):
                by_play.setdefault(x.play, []).append(x)
        out: List[List[int]] = []
        starts: Dict[int, int] = {}          # play -> piece
        barrier: set = set()
        own_rows: Dict[int, List[List[int]]] = {}
        for i, _, row in played[ti]:
            own_rows.setdefault(i, []).append(row)
        for i, (_, shift, _) in enumerate(order.plays):
            starts[i] = len(out)
            if i in order.returns() or (
                    i in (order.lap,) or i and order.plays[i - 1][1] != shift):
                barrier.add(len(out))
            body = [v for row in own_rows.get(i, []) for v in row]
            for x in by_play.get(i, []):
                body[4 * x.row + 2] = CMD_SETPULSEPTR
                body[4 * x.row + 3] = index[x.entry]
            parts = [body]
            while any(_packs(p) > PACKED_PATTERN_LIMIT for p in parts):
                parts = [half for p in parts for half in (
                    [p] if _packs(p) <= PACKED_PATTERN_LIMIT else
                    [p[:len(p) // 8 * 4], p[len(p) // 8 * 4:]])]
            out += parts
        laid.append(out)
        cuts.append(barrier)
        begins.append(starts)
    mine = {ti for ti, *_ in voices}
    kept = {b for ti, t in enumerate(song.tracks) if ti not in mine
            for b in t[:t.index(GT_ORDER_RESTART)] if b < MAX_PATTERNS}
    before = len({bytes(p) for voice in laid for p in voice})
    at_piece = _join(
        laid, cuts, MAX_PATTERNS - len(kept), PACKED_PATTERN_LIMIT,
        (lambda v, pieces: len(pieces) <= GT_MAX_SONG_LEN and len(_orderlist(
            voices[v][1], begins[v], pieces, [0] * len(pieces))[0])
         <= GT_MAX_SONG_LEN) if shorten else lambda v, pieces: True)
    if at_piece is None:
        return (f"{before} patterns of its own beside {len(kept)}, more "
                  f"than {MAX_PATTERNS} even joined")

    slot: Dict[bytes, int] = {}
    unused = [b for b in range(len(song.patterns)) if b not in kept]
    for voice in laid:
        for body in voice:
            key = bytes(body)
            if key in slot:
                continue
            if unused:
                at = unused.pop(0)
            else:
                at = len(song.patterns)
                song.patterns.append([])
            song.patterns[at] = body + [GT_END_PATTERN, 0, 0, 0]
            slot[key] = at
    song.tables[1] = table + laid_rows
    _keep_low_nibble(song.tables[1], [
        index[x.entry] for x in reversed(commanded)
        if x.entry.width is not None])
    for n, r in enumerate(song.records, 1):
        r[_RECORD_PULSE] = (index[copies[n]] if n in copies else
                            index[default[n]] if n in named else
                            0 if n in swept else     # its twin has them all
                            moved.get(r[_RECORD_PULSE], r[_RECORD_PULSE]))
    later: Dict[int, tuple] = {}
    if tail:
        later = tail_orders(*_tail_voices(
            reading, multiplier, tail, voices, plain, song.records,
            [[(slot[bytes(b)], b) for b in voice] for voice in laid],
            tail_band),
            song.tables[1], song.records, first, GT_MAX_SONG_LEN,
            GT_TRANSPOSE_UP)
    for (ti, order, *_), voice, pieces, starts in zip(voices, laid, at_piece,
                                                      begins):
        if ti in later:
            song.tracks[ti] = bytes(later[ti][0] + [
                GT_ORDER_RESTART, later[ti][1]])
            continue
        track, back = _orderlist(order, starts, pieces,
                                 [slot[bytes(body)] for body in voice])
        if len(track) > GT_MAX_SONG_LEN:
            return f"orderlist {ti} would hold {len(track)} entries"
        song.tracks[ti] = bytes(track + [GT_ORDER_RESTART, back])
    count = Counter("width" if x.entry.width is not None else
                    "note" if x.note else "row" for x in commanded)
    return song.blob(), (
        f"{len(named)} sweeping instrument(s) ({twins} a twin without the "
        f"vibrato its notes silence) on "
        f"{whole.loops if cover else len({e.loop for e in index})} "
        f"endless loop(s), {len(song.tables[1])} table row(s), the "
        f"original's width on {right} of {said} calls; {count['note']} "
        f"note(s) run on, {count['row']} row(s) named between notes, "
        f"{count['width']} width(s) set, {shared} entry(ies) given up for "
        f"room; {before} pattern(s) for its plays, joined to {len(slot)}, "
        f"{len(song.patterns)} in all" + "".join(
            f"; orderlist {ti} on to "
            f"{end * reading.clock[ti][0] / 50 / multiplier:.0f} s with "
            f"those, the width ${off // n:X} a call off for ${was // n:X}"
            for ti, (_, _, end, off, was, n) in later.items()))


def _tail_voices(reading: DwellReading, multiplier: int, seconds: float,
                 voices, plain: Dict[int, List[tuple]], records, laid,
                 covered: bool = False):
    """What `tail_orders` asks of the planned `voices`: (each written out a
    lap past `seconds`, how many rows that is without the lap). `covered`:
    a voice's `least` and `most` are read over `seconds` alone."""
    out, wanted = [], {}
    for (ti, order, _, _, calls), patterns in zip(voices, laid):
        body = plain[ti]
        lap = next((row for _, _, row in order.plays[order.lap:]), len(body))
        back = order.plays[order.restart][2]
        wanted[ti] = -int(-seconds * 50 * multiplier // calls)
        shift = [s for (_, s, a), (_, _, b) in zip(
            order.plays, order.plays[1:] + [(0, 0, len(body))])
            for _ in range(a, b)]
        total = max(wanted[ti], len(body)) + 2 * (lap - back)
        rows, moved = list(body), list(shift)
        while len(rows) < total:         # the planned end's own lap again
            rows.append(rows[len(rows) - (lap - back)])
            moved.append(moved[len(moved) - (lap - back)])
        held: List[tuple] = []
        _free_rows(rows, records, held)
        truth = reading.walk(ti // 3, total)[ti % 3]
        ticks = [(TickRow(0, 0, GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE
                          and row[2] != CMD_TONEPORTA, False, k, t[0], 0),
                  t[2]) for k, (row, t) in enumerate(zip(rows, truth))
                 if t[0] is not None]
        track = read_track([x for x, _ in ticks], [r for _, r in ticks],
                           reading.first, calls, reading.clock[ti][1],
                           multiplier)
        pieces, at = [], 0
        for number, flat in patterns:
            own = tuple(tuple(flat[k:k + 4]) for k in range(0, len(flat), 4))
            pieces.append(Piece(at, number, own, shift[at]))
            at += len(own)
        width = {c: w for c, w in track.width.items() if c in track.speed}
        # What the list goes on with as `_orderlist` writes it: the planned rows
        # from `loop_to`, or the rest of the first lap and then all of it.
        if order.loop_to is not None:
            begin = order.plays[order.loop_to][2]
            stood, over = [p for p in pieces if p.row >= begin], 0
        else:
            begin = back if order.rejoin is None else (
                order.plays[order.rejoin][2])
            stood = [p for p in pieces if begin <= p.row < lap]
            over = 0 if order.rejoin is None else len(stood)
            if over:
                stood += [p for p in pieces if p.row >= back]
        # `total` runs two laps past `seconds`, so the walk's widths reach
        # past what the tail plays; `covered` bounds them by the latter.
        end = reading.first + calls * wanted[ti] if covered else None
        band = [w for c, w in width.items() if end is None or c < end]
        out.append(TailVoice(ti, calls, lap, back, rows, held, moved, width,
                             pieces, stood, over,
                             min(band, default=0),
                             max(band, default=0)))
    return out, wanted


def _keep_low_nibble(table: List[tuple], sets: List[int]) -> None:
    """Hold gt2reloc off its `SIMPLEPULSE` player. Where no pulse row has a
    low nibble (greloc.c:902-916) it packs a width as one byte, and the chip
    reads the high nibble's mirror in the low one: $8C8 for $8C0, $E0E for
    $E00. The last width set in the song (`sets`, last first) goes one unit
    high instead."""
    if sets and not any(b & 0x0F for a, b in table if a != 0xFF):
        a, b = table[sets[0] - 1]
        table[sets[0] - 1] = (a, b | 1)


def _packs(body: List[int]) -> int:
    return packed_pattern_size([tuple(body[k:k + 4])
                                for k in range(0, len(body), 4)])

"""The triangle engine's sweep with the frames it stands still on.

`pulse_carry` runs one loop a sweep across the notes, laid at the MEAN rate:
Mozart's step of $40 a tick, two ticks in three frames, two calls a frame, is
$15 a call, so our width moves on every frame. The player's does not
($0829-$0833, $0887, $0A7B): it stands still

* on the frame the entry gate skips (`DEC $0C33 / BPL / ... RTS`, one in three),
* on the tick that fetches an event (`$088F` leaves by `$0B39`, past the sweep),
* between two steps of a record with a delay nibble.

**A dwell inside a loop that turns by itself is a row or two a STEP** -- the
pulse table has no counted loop, so a triangle of `2m` steps is `2m` moves and
`2m` waits: 48 rows for Mozart's record $02 alone against 5 for the slew. What
fits is a loop that never turns: one step up and its wait, for ever, and the
same down -- five to eight rows a (step, direction), whatever the band. Where
the original turns, a `CMD_SETPULSEPTR` on that row sends the voice to the
other loop; the command moves the pointer and not the width (player.s
`mt_tick0_9`). So every step of the original's is one step of ours, on its
tick, and nothing drifts:

* a note that runs on (same record, the width the voice holds) names the loop
  at the wait behind its fetch;
* a turn, or an event that fetches without a note, names it on its own row;
* only a note whose record the voice does not hold needs its WIDTH, two rows
  (a set and a jump) per distinct one.

That moves the cost from table rows to PATTERNS: the turns fall elsewhere in
each play of a pattern, so nearly every play is a pattern of its own. Plays are
joined to at most `GT_MAX_PATTERN_ROWS` rows until the table of patterns holds
them, and past the window the orderlist goes back to the first lap's. A song
that still does not fit is declined whole, untouched.

**The call a step sits on.** Tick `j`'s registers show from the call after its
row's tick 0 (`call_phase.ONSET_CALL`), so its step is that call. A step over
the signed byte a modulation row holds ($80, $A0, $D0) is spread over the calls
of the frame that call is in, so it is still one change; the loop is then the
common period of the row and the frame.

One tick a row and a step a tick only: a turn inside a row cannot be commanded.
"""
from collections import Counter
from math import gcd
from typing import Dict, List, NamedTuple, Optional, Tuple

from . import constants as _gw_constants
from .call_phase import (ONSET_CALL, STARTUP_RESET_CALLS,
                         default_startup_calls)
from .constants import CMD_TONEPORTA
from .pulse import (PACKED_PATTERN_LIMIT, _pulse_program, _setrow, is_hold,
                    packed_pattern_size)
from .pulse_carry import _sim_at

GT_MAX_PATTERN_ROWS = 128          # gcommon.h MAX_PATTROWS
MODULATION_MAX = 0x7F              # a modulation row's signed speed, up
MODULATION_MIN = -0x80


class Loop(NamedTuple):
    """One endless sweep: the step, its sign and the subtune's clock."""
    step: int
    sign: int
    group: int


class Entry(NamedTuple):
    """Where a command enters a loop: the call of its period the voice is on
    when the loop takes over, the still calls before that, and the width set
    first (None: the voice keeps its own)."""
    loop: Loop
    phase: int
    idle: int
    width: Optional[int]


class _Row:
    """One tick of a voice under a sweeping record: where it is, whether its
    command column is free, and what the original's width does on it."""

    __slots__ = ("play", "row", "note", "free", "tick", "loop", "moves",
                 "width", "own", "num", "entry")

    def __init__(self, play, row, note, free, tick, loop, moves, width, own,
                 num):
        self.play, self.row, self.note, self.free = play, row, note, free
        self.tick, self.loop, self.moves = tick, loop, moves
        self.width, self.own, self.num = width, own, num
        self.entry: Optional[Entry] = None


class Clock(NamedTuple):
    """Our calls: the one tick 0 sounds from, and those of a row and a
    frame."""
    first: int
    row_calls: int
    multiplier: int

    def onset(self, tick: int) -> int:
        return self.first + self.row_calls * tick


def step_calls(loop: Loop, clock: Clock, tick: int
               ) -> Optional[Dict[int, int]]:
    """{call: speed} of the step of `tick`: the call it sounds on alone where a
    row can carry it, else as many calls of the same frame as it takes, none
    before its row's own first. None where there are not that many."""
    amount, call = loop.step * loop.sign, clock.onset(tick)
    if MODULATION_MIN <= amount <= MODULATION_MAX:
        return {call: amount}
    n = -(-loop.step // MODULATION_MAX)
    frame = call // clock.multiplier * clock.multiplier
    start = min(call, frame + clock.multiplier - n)
    if start < max(frame, call - ONSET_CALL):
        return None
    share, extra = divmod(loop.step, n)
    return {start + k: loop.sign * (share + (k < extra)) for k in range(n)}


def loop_calls(loop: Loop, clock: Clock) -> Optional[List[int]]:
    """The loop's speed on every call of its period, indexed by call number
    modulo its length."""
    whole = MODULATION_MIN <= loop.step * loop.sign <= MODULATION_MAX
    ticks = (1 if whole else clock.multiplier
             // gcd(clock.row_calls, clock.multiplier))
    period = clock.row_calls * ticks
    out = [0] * period
    for j in range(ticks):
        calls = step_calls(loop, clock, j)
        if calls is None:
            return None
        for c, v in calls.items():
            if out[c % period]:
                return None
            out[c % period] = v
    return out


def _enter(row: _Row, loop: Loop, width: Optional[int], clock: Clock,
           speeds: List[int]) -> Entry:
    """The entry that leaves the voice as the original's tick `row` does."""
    period = len(speeds)
    # A note's init call jumps past `mt_pulseexec` (player.s
    # `mt_loadregswaveonly`); any other row's command runs on its own call.
    call = clock.onset(row.tick) - (0 if row.note else ONSET_CALL)
    if width is None and row.moves:
        return Entry(loop, call % period, 0, None)
    if width is not None:
        call += 1
    following = step_calls(loop, clock, row.tick + 1)
    assert following is not None
    start = min(following)
    still = 0                       # calls the loop itself stands still there
    while still < period and not speeds[(start - 1 - still) % period]:
        still += 1
    wait = start - call
    idle = max(0, wait - still)
    return Entry(loop, (start - (wait - idle)) % period, idle, width)


def lay_loop(speeds: List[int], entries: List[Entry], base: int
             ) -> Tuple[List[tuple], Dict[Entry, int]]:
    """(rows, {entry: 1-based index}) of one loop and every way into it, laid
    after `base` rows. One entry with a wait and one with a width stand right
    before the loop and run into it; each other is its row and a jump."""
    period = len(speeds)
    joins = sorted({e.phase for e in entries})
    waits = sorted({(e.phase, e.idle) for e in entries if e.idle})
    head = waits[0] if waits else None
    start = head[0] if head else joins[0]
    rows: List[tuple] = []
    at: Dict[Entry, int] = {}
    widths = sorted({e for e in entries if e.width is not None})
    front = next((e for e in widths
                  if (e.phase, e.idle) == (head or (start, 0))), None)
    if front is not None:
        at[front] = base + 1
        rows.append(_setrow(front.width))
    idle_at: Dict[Tuple[int, int], int] = {}
    if head:
        idle_at[head] = base + len(rows) + 1
        rows.append((head[1], 0))
    loop_at = base + len(rows) + 1
    join_at: Dict[int, int] = {}
    k = 0
    while k < period:
        phase = (start + k) % period
        run = 1
        while (k + run < period and (start + k + run) % period not in joins
               and speeds[(start + k + run) % period] == speeds[phase]):
            run += 1
        join_at[phase] = base + len(rows) + 1
        rows.append((run, speeds[phase] & 0xFF))
        k += run
    rows.append((0xFF, loop_at))
    for wait in waits:
        if wait != head:
            idle_at[wait] = base + len(rows) + 1
            rows += [(wait[1], 0), (0xFF, join_at[wait[0]])]
    for e in entries:
        target = idle_at[(e.phase, e.idle)] if e.idle else join_at[e.phase]
        if e.width is None:
            at[e] = target
        elif e not in at:
            at[e] = base + len(rows) + 1
            rows += [_setrow(e.width), (0xFF, target)]
    return rows, at


class _Voice:
    """One orderlist: its plays (position, pattern, first tick), how many of
    them are a lap, and the ticks it holds a sweeping record on."""

    def __init__(self, ti: int):
        self.ti = ti
        self.plays: List[Tuple[int, int, int]] = []
        self.lap = 0
        self.planned = 0        # plays that carry their own commands
        self.rejoin: Optional[int] = None   # the lap-1 play the rest is
        self.rows: List[_Row] = []


def _rows_of(pattern: List[int]) -> int:
    return next((r for r in range(len(pattern) // 4)
                 if pattern[4 * r] == 0xFF), len(pattern) // 4)


def _read_voice(ti: int, track, patterns, planned: dict, sims: dict,
                event_rows: dict, horizon: float
                ) -> Optional[_Voice]:
    """The voice's plays and its sweeping ticks up to the first play that
    starts past `horizon`; None where a note has no plan or two voices hold
    its record still."""
    from ..patterns import (GT_ORDER_RESTART, MAX_PATTERNS, _phase_note_rows)
    v = _Voice(ti)
    end = next((k for k, b in enumerate(track) if b == GT_ORDER_RESTART),
               len(track))
    body = track[:end]
    if any(b >= MAX_PATTERNS or b >= len(patterns) for b in body):
        return None             # a repeat or a transpose: not one play a byte
    now = 0
    for pos, b in enumerate(body):
        v.plays.append((pos, b, now))
        now += _rows_of(patterns[b])
    restart = track[end + 1] if end + 1 < len(track) else 0
    v.lap = next((p for p in range(1, end + 1) if end % p == 0
                  and body[p:] == body[:end - p]), end)
    reached = next((i for i, p in enumerate(v.plays) if p[2] >= horizon), end)
    v.planned = max(reached, v.lap)
    if v.planned < end:
        v.rejoin = v.planned % v.lap
    if restart:
        return None             # the loop enters a run the first lap set up
    live, num, sim, sign = 0, None, None, 1
    for i in range(v.planned):
        pos, b, now = v.plays[i]
        pattern, fetched = patterns[b], event_rows.get(b)
        for r, kind, instr in _phase_note_rows(pattern, live, sims):
            live = instr or live
            tie = kind == "note" and pattern[4 * r + 2] == CMD_TONEPORTA
            note = kind == "note" and not tie
            own = False
            if note or (tie and (ti, pos, r) in planned):
                was = sim.width if sim is not None and num == instr else None
                num, sim = instr, None
                if instr in sims:
                    phase = planned.get((ti, pos, r))
                    if phase is None or is_hold(phase[1]):
                        return None
                    sim = _sim_at(sims[instr], phase)
                    own, sign = was == sim.width, phase[1]
            if sim is None:
                continue
            moves = not (kind == "note"
                         or (fetched is not None and r in fetched))
            if moves:
                before = sim.width
                sim.advance(1)
                sign = 1 if 0 < (sim.width - before) % 0x1000 < 0x800 else -1
            v.rows.append(_Row(i, r, note, pattern[4 * r + 2] == 0, now + r,
                               Loop(sim.step, sign, ti // 3), moves,
                               sim.width, own or not (note or tie), num))
    return v


def _plan_voice(v: _Voice, clock: Clock,
                speeds: Dict[Loop, List[int]]) -> None:
    """The entry each row needs: a note always (its init call puts the loop a
    call behind), a turn, a fetch without a note, and the width itself where
    the voice does not hold it or a taken command column lost it."""
    held: Optional[Loop] = None     # what the voice runs, None once lost
    for x in v.rows:
        lost = held is None or not x.own
        if x.note or lost or not x.moves or x.loop != held:
            want = _enter(x, x.loop, x.width if lost else None, clock,
                          speeds[x.loop])
            if x.free:
                x.entry, held = want, x.loop
            else:
                held = None


def _rejoin_entry(v: _Voice, clock: Clock,
                  speeds: Dict[Loop, List[int]]) -> Optional[_Row]:
    """The row of the lap's play the orderlist goes back to that sets the
    lap's own width again, or None where that play needs none."""
    for x in v.rows:
        if x.play < v.rejoin or not x.free:
            continue
        if x.entry is not None and x.entry.width is not None:
            return None
        y = _Row(x.play, x.row, x.note, True, x.tick, x.loop, x.moves,
                 x.width, True, x.num)
        y.entry = _enter(y, y.loop, y.width, clock, speeds[y.loop])
        return y
    return None


def _apart(a: int, b: int) -> int:
    d = abs(a - b) % 0x1000
    return min(d, 0x1000 - d)


def _share_widths(rows: List[_Row], spans: Dict[int, int], room: int,
                  lay) -> Optional[Tuple[list, Dict[Entry, int], int]]:
    """Lay the loops, and while they are over `room` rows let the width that
    costs least -- its distance to the nearest other at the same entry, times
    the ticks played on it -- take that one. (rows, index, widths moved)."""
    moved = 0
    while True:
        table, index = lay({x.entry for x in rows})
        if len(table) <= room:
            return table, index, moved
        weight: Counter = Counter()
        for x in rows:
            if x.entry.width is not None:
                weight[x.entry] += spans.get(id(x), 1)
        best = None
        for e, ticks in weight.items():
            for o in weight:
                if o != e and o[:3] == e[:3]:
                    cost = (ticks * _apart(o.width, e.width), e, o)
                    if best is None or cost < best:
                        best = cost
        if best is None:
            return None
        for x in rows:
            if x.entry == best[1]:
                x.entry = best[2]
        moved += 1


def _join(plays: List[List[List[int]]], cuts: List[set], room: int,
          size_limit: int) -> Optional[List[List[int]]]:
    """Join neighbouring plays of a voice, the shortest pairs first, until
    their distinct patterns fit in `room`: the play each joined pattern starts
    at, per voice, or None where they never do. `plays[v]` is a voice's
    patterns as flat rows, joined in place; `cuts[v]` the plays a pattern must
    start at. A pattern played twice is not joined: it is one already."""
    starts = [list(range(len(voice))) for voice in plays]
    while True:
        uses = Counter(bytes(p) for voice in plays for p in voice)
        if len(uses) <= room:
            return starts
        pairs = []
        for v, voice in enumerate(plays):
            for i, (a, b) in enumerate(zip(voice, voice[1:])):
                rows = (len(a) + len(b)) // 4
                if (starts[v][i + 1] in cuts[v] or rows > GT_MAX_PATTERN_ROWS
                        or uses[bytes(a)] > 1 or uses[bytes(b)] > 1):
                    continue
                both = a + b
                if packed_pattern_size([tuple(both[k:k + 4]) for k in
                                        range(0, len(both), 4)]) <= size_limit:
                    pairs.append((rows, v, i))
        if not pairs:
            return None
        _, v, i = min(pairs)
        plays[v][i:i + 2] = [plays[v][i] + plays[v][i + 1]]
        del starts[v][i + 1]


def lay_dwelling_loops(sid, det, instr_used: int, multiplier: int, plan: tuple,
                       sims: dict, tracks, patterns, row_ticks: List[int],
                       row_calls: List[int], event_rows: Optional[dict],
                       lead: int, limit: int, heard_seconds: float,
                       startup: Optional[int] = None, log=None
                       ) -> Optional[tuple]:
    """(entries, starts) with every sweeping record on a pair of loops that
    dwell as the player does, the commands written into `patterns` and
    `tracks`; or None, with neither touched, where that cannot be said.
    `startup` is the packed song's startup row in calls
    (`call_phase.StartupPhase.tempo`), None for gt2reloc's default."""
    def no(why: str) -> None:
        if log:
            log(f"Pulse dwell.............: {why}; not laid")

    from ..patterns import (CMD_SETPULSEPTR, GT_END_PATTERN,
                            GT_ORDER_RESTART)
    phases, writes = plan
    planned = {(ti, pos, r): ph for ti, pos, rows in writes
               for r, (_, ph) in rows.items()}
    live = {n: s for n, s in sims.items() if n in phases}
    if any(getattr(s, "FIXED_DIRECTION", None) is not None
           for s in live.values()):
        return no("a record that only ever rises or falls")
    if any(s.delay != 1 for s in live.values()):
        return no("a record that steps on every other tick or fewer, whose "
                  "count a phase does not carry")
    first = (STARTUP_RESET_CALLS + ONSET_CALL
             + (startup or default_startup_calls(multiplier)))
    sweeping = {ti for ti, _, _ in writes}
    if any(row_ticks[ti // 3] != 1 for ti in sweeping):
        return no(f"rows of {max(row_ticks[ti // 3] for ti in sweeping)} "
                  "ticks, inside which a turn cannot be commanded")
    voices: List[_Voice] = []
    for ti in sorted(sweeping):
        d = row_calls[ti // 3]
        if d < 3:
            return no("a tick under three calls has no call to stand still on")
        v = _read_voice(ti, tracks[ti], patterns, planned, live,
                        event_rows or {},
                        heard_seconds * 50 * multiplier / d)
        if v is None:
            return no(f"orderlist {ti} holds a note or a loop it cannot place")
        voices.append(v)
    clocks = {v.ti // 3: Clock(first, row_calls[v.ti // 3], multiplier)
              for v in voices}
    speeds: Dict[Loop, List[int]] = {}
    for v in voices:
        for x in v.rows:
            for sign in (1, -1):
                loop = x.loop._replace(sign=sign)
                if loop not in speeds:
                    calls = loop_calls(loop, clocks[loop.group])
                    if calls is None:
                        return no(f"a step of ${loop.step:X} does not fit "
                                  f"{multiplier} call(s) of one frame")
                    speeds[loop] = calls
    commanded: List[_Row] = []
    rejoins: Dict[int, _Row] = {}
    spans: Dict[int, int] = {}
    for v in voices:
        _plan_voice(v, clocks[v.ti // 3], speeds)
        mine = [x for x in v.rows if x.entry is not None]
        commanded += mine
        sets = [x for x in mine if x.entry.width is not None]
        for x, y in zip(sets, sets[1:] + [None]):
            spans[id(x)] = (y.tick if y else v.rows[-1].tick + 1) - x.tick
        if v.rejoin:
            y = _rejoin_entry(v, clocks[v.ti // 3], speeds)
            if y is not None:
                rejoins[v.ti] = y
                spans[id(y)] = v.plays[v.lap - 1][2] - y.tick
    if not commanded:
        return no("no note of a sweeping record in the window")

    # The entry most of a record's notes ask is its own pulse pointer, which
    # the note init loads by itself.
    asks: Dict[int, Counter] = {n: Counter() for n in live}
    for x in commanded:
        if x.note and x.entry.width is None:
            asks[x.num][x.entry] += 1
    default = {n: min(c, key=lambda e: (-c[e], e[:3])) if c else None
               for n, c in asks.items()}

    # The records that do not sweep keep their own program, laid first.
    entries: list = [(0x80, 0x00), (0xFF, 0x00)]
    starts = [1] * lead + [0] * (instr_used - lead)
    placed: dict = {}
    for i in range(instr_used - lead):
        if i + 1 + lead in live:
            continue
        program, loop_row = _pulse_program(sid, det, i, True, multiplier)
        key = (tuple(program), loop_row)
        if key not in placed:
            placed[key] = len(entries) + 1
            entries += list(program) + (
                [(0xFF, placed[key] + loop_row)] if loop_row is not None
                else [])
        starts[i + lead] = placed[key]
    base = len(entries)

    def lay(wanted: set) -> Tuple[list, Dict[Entry, int]]:
        table: list = []
        index: Dict[Entry, int] = {}
        for loop in sorted({e.loop for e in wanted}):
            rows, at = lay_loop(speeds[loop], sorted(
                (e for e in wanted if e.loop == loop),
                key=lambda e: (e.phase, e.idle, e.width is not None,
                               e.width or 0)), base + len(table))
            table += rows
            index.update(at)
        return table, index

    everything = commanded + list(rejoins.values())
    got = _share_widths(everything, spans,
                        _gw_constants.GT_MAX_TABLELEN - base, lay)
    if got is None:
        return no("the loops do not fit the pulse table")
    table, index, shared = got

    # Every play's rows with its commands, then the plays joined to fit.
    laid: List[List[List[int]]] = []
    cuts: List[set] = []
    reset: Dict[int, List[int]] = {}
    for v in voices:
        by_play: Dict[int, List[_Row]] = {}
        for x in v.rows:
            if x.entry is not None and not (
                    x.note and x.entry == default[x.num]):
                by_play.setdefault(x.play, []).append(x)

        def written(i: int, extra: Optional[_Row] = None) -> List[int]:
            b = v.plays[i][1]
            flat = list(patterns[b][:4 * _rows_of(patterns[b])])
            for x in by_play.get(i, []) + ([extra] if extra else []):
                flat[4 * x.row + 2] = CMD_SETPULSEPTR
                flat[4 * x.row + 3] = index[x.entry]
            return flat

        laid.append([written(i) for i in range(v.planned)])
        marks = set(range(0, v.planned, v.lap))
        again = rejoins.get(v.ti)
        if v.rejoin:
            marks.add(v.rejoin)
        if again is not None:
            marks |= {again.play, again.play + 1}
            reset[v.ti] = written(again.play, again)
        cuts.append(marks)
    mine = {v.ti for v in voices}
    kept = {b for ti, t in enumerate(tracks) if ti not in mine
            for b in t[:next((k for k, b in enumerate(t)
                              if b == GT_ORDER_RESTART), len(t))]
            if b < len(patterns)}
    before = len({bytes(p) for voice in laid for p in voice}) + len(reset)
    at_play = _join(laid, cuts, limit - len(kept) - len(reset),
                    PACKED_PATTERN_LIMIT)
    if at_play is None:
        return no(f"{before} patterns of its own beside {len(kept)}, more "
                  f"than {limit} even joined to {GT_MAX_PATTERN_ROWS} rows")
    # Behind the window, the first lap again from where it stands.
    for v, voice, begins in zip(voices, laid, at_play):
        if v.rejoin:
            again = rejoins.get(v.ti)
            voice += [reset[v.ti] if again is not None and i == again.play
                      else p for i, p in zip(begins, list(voice))
                      if v.rejoin <= i < v.lap]

    # Each pattern in a slot nothing else plays, its source's own if it can.
    slot: Dict[bytes, int] = {}
    free = [b for b in range(len(patterns)) if b not in kept]
    for voice in laid:
        for flat in voice:
            key = bytes(flat)
            if key in slot:
                continue
            if free:
                at = free.pop(0)
            else:
                at = len(patterns)
                patterns.append([])
            patterns[at][:] = flat + [GT_END_PATTERN, 0, 0, 0]
            slot[key] = at
    for v, voice in zip(voices, laid):
        tracks[v.ti][:] = [slot[bytes(p)] for p in voice] + [
            GT_ORDER_RESTART, 0]
    entries += table
    for n, e in default.items():
        if e is not None:
            starts[n - 1] = index[e]
    if log:
        count = Counter("width" if x.entry.width is not None else
                        "note" if x.note else
                        "turn" if x.moves else "fetch" for x in commanded)
        log(f"Pulse dwell.............: {len(live)} sweeping record(s) on "
            f"{len({e.loop for e in index})} endless loop(s), {len(entries)} "
            f"table row(s); {count['note']} note(s) run on, {count['turn']} "
            f"turn(s) and {count['fetch']} fetch(es) named, {count['width']} "
            f"width(s) set ({shared} shared with a neighbour); {before} "
            f"pattern(s) for its plays, joined to {len(slot)}, "
            f"{len(patterns)} in all")
    return entries, starts

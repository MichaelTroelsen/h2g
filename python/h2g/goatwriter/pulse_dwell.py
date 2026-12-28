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
each play of a pattern, so nearly every play is a pattern of its own.

**What ten minutes cost.** The laps of a song do not come round in phase:
Mozart's 4192 ticks a lap leave every record somewhere else on its band, so
all of 600 s is 427 patterns and 205 widths of two table rows, against 208 and
255. The first three minutes are written as they are
(`PULSE_PHASE_WINDOW_SECONDS`). The rest is said with what patterns are left:

* a lap is cut into as few patterns as it goes in (`_cut_lap`), at the same rows
  in every lap, and a BLOCK is what lies between two cuts at which every lap
  sets its width, so any lap's block can stand in for any other's;
* each later block is played by the stored one whose width stands nearest the
  original's, summed over its ticks, and the spare patterns go to the blocks
  that take the most of that distance away per pattern (`_choose_blocks`);
* where the first minutes' patterns play every later lap too, those go pattern
  by pattern instead, the width carried from one to the next, and the spare
  patterns are bought at one price for all the voices
  (`pulse_dwell_laps.fill_laps`; else `carry_laps`, from the blocks).

The distance is between the original's own register and ours; no scored column
enters it. A cut that no longer falls inside a note also gives that note its
whole length back, which the vibrato's duration gate reads off the pattern.
The orderlist holds `PULSE_DWELL_SECONDS` of laps and starts over.
A song whose first three minutes do not fit is declined whole, untouched.

**The call a step sits on.** Tick `j`'s registers show from the call after its
row's tick 0 (`call_phase.ONSET_CALL`), so its step is that call. A step over
the signed byte a modulation row holds ($80, $A0, $D0) is spread over the calls
of the frame that call is in, so it is still one change; the loop is then the
common period of the row and the frame.

One tick a row and a step a tick only: a turn inside a row cannot be commanded.
"""
from collections import Counter
from math import ceil, gcd, lcm
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from . import constants as _gw_constants
from .call_phase import (ONSET_CALL, STARTUP_RESET_CALLS,
                         default_startup_calls)
from .constants import (CMD_TONEPORTA, GT_FIRST_NOTE, GT_KEYOFF,
                        GT_LAST_NOTE)
from .pulse import (PACKED_PATTERN_LIMIT, _pulse_program, _setrow, is_hold,
                    packed_pattern_size)
from .pulse_carry import _sim_at
from .pulse_dwell_laps import LapVoice, Tick, carry_laps, fill_laps
from .pulse_dwell_said import say_lap

GT_MAX_PATTERN_ROWS = 128          # gcommon.h MAX_PATTROWS
MODULATION_MAX = 0x7F              # a modulation row's signed speed, up
MODULATION_MIN = -0x80
# What the plan is walked and the orderlist written for: a song is judged past
# its first three minutes too, and a lap that comes round is not the first one.
PULSE_DWELL_SECONDS = 600.0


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

    __slots__ = ("row", "note", "free", "tick", "loop", "moves", "width",
                 "own", "num", "entry")

    def __init__(self, row, note, free, tick, loop, moves, width, own, num):
        self.row, self.note, self.free = row, note, free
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
    """One orderlist: the first tick of each play of a lap, a lap's ticks and
    rows, the laps read, and the ticks it holds a sweeping record on."""

    def __init__(self, ti: int):
        self.ti = ti
        self.plays: List[int] = []
        self.lap = 0
        self.laps = 1
        self.source: List[List[int]] = []
        self.rows: List[_Row] = []
        self.cuts: List[int] = []       # a lap in the fewest patterns


def _rows_of(pattern: List[int]) -> int:
    return next((r for r in range(len(pattern) // 4)
                 if pattern[4 * r] == 0xFF), len(pattern) // 4)


def _lap_of(ti: int, track, patterns, events: dict
            ) -> Optional[Tuple[_Voice, set, bool]]:
    """(the voice with one lap of its rows, the rows of it that fetch, whether
    each byte is one play), or None where the loop enters the song's middle."""
    from ..patterns import GT_ORDER_RESTART, MAX_PATTERNS
    end = next((k for k, b in enumerate(track) if b == GT_ORDER_RESTART),
               len(track))
    body = track[:end]
    if not body or (end + 1 < len(track) and track[end + 1]):
        return None
    lap = next((p for p in range(1, end) if end % p == 0
                and body[p:] == body[:end - p]), end)
    v, fetched = _Voice(ti), set()
    plain = True
    for b in body[:lap]:
        if b >= MAX_PATTERNS or b >= len(patterns):
            plain = False
            continue
        pattern = patterns[b]
        v.plays.append(v.lap)
        marks = events.get(b)
        for r in range(_rows_of(pattern)):
            row = list(pattern[4 * r:4 * r + 4])
            v.source.append(row)
            if (r in marks if marks is not None     # `_triangle_rows`' rule
                    else row[0] == GT_KEYOFF or row[1]):
                fetched.add(v.lap)
            v.lap += 1
    return (v, fetched, plain) if v.lap else None


def _read_voice(v: _Voice, planned: dict, sims: dict, fetched: set,
                window: float) -> bool:
    """Fill in the voice's sweeping ticks over its laps; False where a note has
    no plan or, before tick `window`, two voices hold its record still. A hold
    behind that is read as the sweep it opens on: Mozart has two such notes in
    ten minutes."""
    from ..patterns import _phase_note_rows
    pattern = sum(v.source, [])
    live, num, sim, sign = 0, None, None, 1
    for lap in range(v.laps):
        now = lap * v.lap
        for r, kind, instr in _phase_note_rows(pattern, live, sims):
            live = instr or live
            tie = kind == "note" and pattern[4 * r + 2] == CMD_TONEPORTA
            note = kind == "note" and not tie
            own = False
            if note or (tie and (v.ti, lap, r) in planned):
                was = sim.width if sim is not None and num == instr else None
                num, sim = instr, None
                if instr in sims:
                    phase = planned.get((v.ti, lap, r))
                    if phase is None:
                        return False
                    if is_hold(phase[1]):
                        if now + r < window:
                            return False
                        phase = (phase[0], 1)
                    sim = _sim_at(sims[instr], phase)
                    own, sign = was == sim.width, phase[1]
            if sim is None:
                continue
            moves = kind != "note" and r not in fetched
            if moves:
                before = sim.width
                sim.advance(1)
                sign = 1 if 0 < (sim.width - before) % 0x1000 < 0x800 else -1
            v.rows.append(_Row(r, note, pattern[4 * r + 2] == 0, now + r,
                               Loop(sim.step, sign, v.ti // 3), moves,
                               sim.width, own or not (note or tie), num))
    return True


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


def _cut_lap(ticks: int, may: List[int], sets: set, fits
             ) -> List[List[int]]:
    """The ways to cut a lap of `ticks`, each a list of rows with 0 and the end
    in it: the fewest pieces `fits(start, end)` allows, then every larger
    number that puts more of the cuts on `sets`. `may` are the rows it may be
    cut at."""
    at = sorted({0, ticks} | {r for r in may if 0 < r < ticks})
    # row: {pieces up to it: (cuts on `sets`, the row before)}
    best: Dict[int, Dict[int, Tuple[int, int]]] = {0: {0: (0 in sets, 0)}}
    for i, end in enumerate(at[1:], 1):
        mine: Dict[int, Tuple[int, int]] = {}
        for a in at[:i]:
            if end - a > GT_MAX_PATTERN_ROWS or not best[a] or not fits(a, end):
                continue
            for n, (on, _) in best[a].items():
                way = (on + (end in sets), a)
                if n + 1 not in mine or way > mine[n + 1]:
                    mine[n + 1] = way
        best[end] = mine
    ways, most = [], -1
    for n in sorted(best[ticks]):
        if best[ticks][n][0] <= most:
            continue
        most = best[ticks][n][0]
        cuts, end, k = [ticks], ticks, n
        while end:
            end, k = best[end][k][1], k - 1
            cuts.append(end)
        ways.append(cuts[::-1])
    return ways


class _Block:
    """One stretch of a voice that opens on a width of its own: its orderlist,
    its number within the lap (-1: the first lap's lead-in), its first tick,
    its patterns, and per tick the original's width and the one these patterns
    play (None off a sweep)."""

    __slots__ = ("voice", "part", "tick", "plays", "theirs", "ours",
                 "known")

    def __init__(self, voice: int, part: int, tick: int, plays: List[bytes],
                 theirs: list, ours: list):
        self.voice, self.part, self.tick = voice, part, tick
        self.plays, self.theirs, self.ours = plays, theirs, ours
        self.known: Dict[int, Optional[int]] = {}

    def off(self, other: "_Block") -> Optional[int]:
        """How far `other` played here stands from the original, summed; None
        where it is over before this is."""
        if id(other) not in self.known:
            self.known[id(other)] = (
                None if len(other.ours) < len(self.theirs) else
                sum(_apart(a, b) for a, b in zip(self.theirs, other.ours)
                    if a is not None and b is not None))
        return self.known[id(other)]


def _song_of(v: _Voice, index: Dict[Entry, int], default: dict
             ) -> List[List[int]]:
    """The voice's laps written out, each entry named on its row."""
    from ..patterns import CMD_SETPULSEPTR
    song = [list(row) for row in v.source * v.laps]
    for x in v.rows:
        if x.entry is not None and not (x.note and x.entry == default[x.num]):
            song[x.tick][2:] = [CMD_SETPULSEPTR, index[x.entry]]
    return song


def _ways_of(v: _Voice, index: Dict[Entry, int], default: dict
             ) -> List[Tuple[List[_Block], List[_Block]]]:
    """The voice's laps with their commands, each way a lap can be cut: its
    blocks and what else they can play (`_first_lap_again`). `default` is the
    entry a record's own pointer names."""
    from ..patterns import MAX_TRACK_LEN
    lap, total = v.lap, v.lap * v.laps
    song = _song_of(v, index, default)
    theirs: list = [None] * total
    ours: list = [None] * total
    sets: List[set] = [set() for _ in range(v.laps)]
    off = 0
    for x in v.rows:
        if x.entry is not None:
            if x.entry.width is not None:
                off = x.entry.width - x.width
                sets[x.tick // lap].add(x.tick % lap)
        theirs[x.tick] = x.width
        ours[x.tick] = x.width + off
    # Where every lap sets its width, any lap's rows can go on from any
    # other's; the first lap's own start is no other lap's.
    free = (set.intersection(*sets[1:]) & (sets[0] | {0})
            if v.laps > 1 else {0})
    # At most what each row packs to (`packed_pattern_size`), summed: most
    # stretches fit by that alone.
    most = [0]
    for r in range(lap):
        most.append(most[-1] + max(
            1 + bool(song[k + r][1]) + (2 if song[k + r][2]
                                        else bool(r and song[k + r - 1][2]))
            for k in range(0, total, lap)))

    def fits(a: int, b: int) -> bool:
        return most[b] - most[a] < PACKED_PATTERN_LIMIT or all(
            packed_pattern_size([tuple(r) for r in song[k + a:k + b]])
            <= PACKED_PATTERN_LIMIT for k in range(0, total, lap))
    # Not at a note of a record that does not sweep: Mozart would go in two
    # patterns a lap fewer, but a later pass that reads one pattern at a time
    # then bends a few of its notes another way, from the first minute on.
    notes = [x.tick for x in v.rows if x.note and x.tick < lap]
    every = _cut_lap(lap, v.plays + notes, free, fits)
    v.cuts = every[0] if every else []
    cut = [_blocks_of(v, c, free, song, theirs, ours)
           for c in every
           if free & set(c[:-1])
           and v.laps * (len(c) - 1) + 2 <= MAX_TRACK_LEN - 1]
    return [(blocks, _first_lap_again(v, blocks)) for blocks in cut]


def _blocks_of(v: _Voice, cuts: List[int], free: set, song: List[List[int]],
               theirs: list, ours: list) -> List[_Block]:
    """The voice's laps as blocks: from a cut on a row of `free` to the next."""
    total = v.lap * v.laps
    every = [k * v.lap + c for k in range(v.laps) for c in cuts[:-1]] + [total]
    opens = [c for c in cuts[:-1] if c in free]
    heads = [(k * v.lap + c, n) for k in range(v.laps)
             for n, c in enumerate(opens)]
    if heads[0][0]:
        heads.insert(0, (0, -1))
    out = []
    for (a, part), b in zip(heads, [h[0] for h in heads[1:]] + [total]):
        at = [c for c in every if a <= c <= b]
        out.append(_Block(v.ti, part, a, [bytes(sum(song[c:d], []))
                                          for c, d in zip(at, at[1:])],
                          theirs[a:b], ours[a:b]))
    return out


def _first_lap_again(v: _Voice, blocks: List[_Block]) -> List[_Block]:
    """What else a block over the seam of two laps can play: its own way to the
    end of the lap and then the first lap's lead-in, which opens on a width."""
    if blocks[0].part >= 0:
        return []
    lead, out = blocks[0], []
    for b in blocks[1:]:
        tail = -b.tick % v.lap
        if b.part == blocks[-1].part and len(b.ours) == tail + len(lead.ours):
            keep = len(b.plays) - len(lead.plays)
            out.append(_Block(v.ti, b.part, b.tick,
                              b.plays[:keep] + lead.plays, b.theirs,
                              b.ours[:tail] + lead.ours))
    return out


def _choose_blocks(blocks: List[_Block], others: List[_Block], window: float,
                   room: int) -> Optional[List[_Block]]:
    """The block each of `blocks` is played by. Those that open before `window`
    are themselves; each other is the nearest one stored, and patterns are
    spent on the block (or one of `others`) that takes the most distance away
    for each. None where that is more than `room`."""
    held = {p for b in blocks if b.tick < window for p in b.plays}
    if len(held) > room:
        return None
    groups: Dict[tuple, List[int]] = {}
    every = blocks + others
    for n, b in enumerate(every):
        groups.setdefault((b.voice, b.part), []).append(n)
    takes = [n if b.tick < window else None for n, b in enumerate(blocks)]
    left = [0 if t is not None else 0x1000 * (1 + len(blocks[n].theirs))
            for n, t in enumerate(takes)]       # nothing stored: worst of all
    # {a block that could be stored: {the ones it could play: how far off}}
    apart: Dict[int, Dict[int, int]] = {}
    for same in groups.values():
        late = [n for n in same if n < len(blocks) and takes[n] is None]
        for o in same:
            if late:
                apart[o] = {n: d for n in late
                            if (d := blocks[n].off(every[o])) is not None}

    def store(o: int) -> None:
        held.update(every[o].plays)
        for n, d in apart[o].items():
            if d < left[n]:
                left[n], takes[n] = d, o
    for o in apart:
        if o < len(blocks) and blocks[o].tick < window:
            store(o)
    news = {o: set(every[o].plays) for o in apart}
    while True:
        best = None
        for o, reach in apart.items():
            new = len(news[o] - held)
            gain = sum(left[n] - d for n, d in reach.items() if d < left[n])
            if gain and len(held) + new <= room and (
                    best is None or gain * best[1] > best[0] * new):
                best = (gain, new, o)
        if best is None:
            break
        store(best[2])
    if None in takes:
        return None
    return [every[t] for t in takes]


def _cuts_of(v: _Voice, blocks: List[_Block]) -> List[int]:
    """The rows `blocks` cut a lap of the voice at."""
    cuts, at = [0], 0
    for p in (p for b in blocks if b.voice == v.ti for p in b.plays):
        at += len(p) // 4
        if at <= v.lap:
            cuts.append(at)
    return cuts


def _tick_of(x: _Row, entry: Optional[Entry], default: dict) -> Tick:
    """The row as `carry_laps` reads it with `entry` on it. A note whose
    command column is taken starts on its record's own pointer."""
    e = entry or (default[x.num] if x.note else None)
    return Tick(e.loop.sign if e else None, x.loop.step if x.moves else 0,
                entry.width if entry else None, x.width)


def _say_laps(v: _Voice, voice: LapVoice, ways: Callable,
              index: Dict[Entry, int], default: dict) -> None:
    """Every pattern past the window said over (`say_lap`), for `voice`."""
    from ..patterns import CMD_SETPULSEPTR
    at = {x.tick: x for x in v.rows}
    for n in range(voice.first, len(voice.places)):
        rows = [at.get(t) for t in range(*voice.places[n])]
        got = say_lap(rows, ways, default, voice.least, voice.most)
        if got is None:
            continue
        song = []
        for t, x, e in zip(range(*voice.places[n]), rows, got.entries):
            row = list(v.source[t % v.lap])
            if e is not None and not (x.note and e == default[x.num]):
                row[2:] = [CMD_SETPULSEPTR, index[e]]
            song.append(tuple(row))
        if packed_pattern_size(song) <= PACKED_PATTERN_LIMIT:
            voice.say(n, bytes(sum(map(list, song), [])),
                      [x and _tick_of(x, e, default)
                       for x, e in zip(rows, got.entries)])


def _lap_voice(v: _Voice, cuts: List[int], index: Dict[Entry, int],
               default: dict, period: int, window: float) -> LapVoice:
    """The voice for `carry_laps`, a lap cut at `cuts`."""
    ticks: List[Optional[Tick]] = [None] * (v.lap * v.laps)
    for x in v.rows:
        ticks[x.tick] = _tick_of(x, x.entry, default)
    plain, live = [], 0             # the rows, and what each note plays on
    for row in v.source * v.laps:
        live = row[1] or live
        plain.append((bytes(row), GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE
                      and live))
    return LapVoice(v.ti, cuts, v.laps, ticks,
                    [bytes(r) for r in _song_of(v, index, default)],
                    plain, period, window)


def lay_dwelling_loops(sid, det, instr_used: int, multiplier: int, plan: tuple,
                       sims: dict, tracks, patterns, row_ticks: List[int],
                       row_calls: List[int], event_rows: Optional[dict],
                       lead: int, limit: int, exact_seconds: float,
                       walk: Callable, startup: Optional[int] = None, log=None
                       ) -> Optional[tuple]:
    """(entries, starts) with every sweeping record on a pair of loops that
    dwell as the player does, the commands written into `patterns` and
    `tracks`; or None, with neither touched, where that cannot be said.
    `walk(tracks, patterns, event_rows)` is the walk that made `plan`, and is
    asked for `PULSE_DWELL_SECONDS`: the first `exact_seconds` are said step by
    step, the rest as near as the patterns left over come.
    `startup` is the packed song's startup row in calls
    (`call_phase.StartupPhase.tempo`), None for gt2reloc's default."""
    def no(why: str) -> None:
        if log:
            log(f"Pulse dwell.............: {why}; not laid")

    from ..patterns import GT_END_PATTERN, GT_ORDER_RESTART, MAX_PATTERNS
    phases, writes = plan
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
    if any(row_calls[ti // 3] < 3 for ti in sweeping):
        return no("a tick under three calls has no call to stand still on")
    if len(tracks) > MAX_PATTERNS:
        return no(f"{len(tracks)} orderlists to walk at once")
    # The song written out: a lap of a voice is one pattern, played as often as
    # ten minutes take, so the walk's first pass is the whole of them.
    read: List[Tuple[_Voice, set, bool]] = []
    window: Dict[int, float] = {}       # the ticks said step by step
    for ti, track in enumerate(tracks):
        got = _lap_of(ti, track, patterns, event_rows or {})
        if got is None:
            return no(f"orderlist {ti} goes back into its middle")
        v = got[0]
        ticks = 50 * multiplier / (row_calls[ti // 3] * row_ticks[ti // 3])
        v.laps = max(1, ceil(PULSE_DWELL_SECONDS * ticks / v.lap))
        window[ti] = exact_seconds * ticks
        read.append(got)
    long = walk([[v.ti] * v.laps + [GT_ORDER_RESTART, 0] for v, _, _ in read],
                [sum(v.source, []) + [GT_END_PATTERN, 0, 0, 0]
                 for v, _, _ in read],
                {v.ti: frozenset(marks) for v, marks, _ in read})
    planned = {(ti, pos, r): ph for ti, pos, rows in (long or ((), ()))[1]
               for r, (_, ph) in rows.items()}
    voices: List[_Voice] = []
    for ti in sorted(sweeping):
        v, marks, plain = read[ti]
        if not plain or not _read_voice(v, planned, live, marks, window[ti]):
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
    # Every width-less entry the ten minutes ask, and the widths of the first
    # three: a later one takes the nearest of those at the same entry.
    commanded: List[_Row] = []
    later: List[_Row] = []
    spans: Dict[int, int] = {}
    for v in voices:
        _plan_voice(v, clocks[v.ti // 3], speeds)
        mine = [x for x in v.rows if x.entry is not None]
        heard = [x for x in mine if x.tick < window[v.ti]]
        commanded += heard
        later += mine[len(heard):]
        sets = [x for x in heard if x.entry.width is not None]
        for x, y in zip(sets, sets[1:] + [None]):
            spans[id(x)] = (y.tick if y else v.rows[-1].tick + 1) - x.tick
    if not commanded:
        return no("no note of a sweeping record in the window")

    def shape(e: Entry) -> tuple:
        return e[:3] + (e.width is None,)
    shapes = {shape(x.entry) for x in commanded}
    extra: List[_Row] = []
    for x in later:
        if shape(x.entry) not in shapes:
            shapes.add(shape(x.entry))
            extra.append(x)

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

    mine = {v.ti for v in voices}
    kept = {b for ti, t in enumerate(tracks) if ti not in mine
            for b in t[:next((k for k, b in enumerate(t)
                              if b == GT_ORDER_RESTART), len(t))]
            if b < len(patterns)}
    room = limit - len(kept)
    early = min(window[v.ti] for v in voices)
    got = _share_widths(commanded + extra, spans,
                        _gw_constants.GT_MAX_TABLELEN - base, lay)
    if got is None:
        return no("the loops do not fit the pulse table")
    table, index, shared = got
    said: Dict[tuple, List[Entry]] = {}
    for e in index:
        said.setdefault(shape(e), []).append(e)
    ways: List[list] = []       # per voice, its laps cut each way they can be
    for v in voices:
        for x in v.rows:
            if x.entry is not None and x.entry not in index:
                x.entry = min(said[shape(x.entry)], key=lambda e: (
                    _apart(e.width, x.width), e.width))
        ways.append(_ways_of(v, index, default))
        if not ways[-1]:
            return no(f"orderlist {v.ti} does not go in patterns with a row "
                      "every lap sets a width on")

    def played(pick: List[int]) -> Optional[tuple]:
        blocks = [b for w, k in zip(ways, pick) for b in w[k][0]]
        others = [b for w, k in zip(ways, pick) for b in w[k][1]]
        takes = _choose_blocks(blocks, others, early, room)
        return takes and (sum(b.off(by) for b, by in zip(blocks, takes)),
                          blocks, takes)
    # More pieces a lap are more places to change lap at and fewer patterns to
    # spare: each voice takes the cut that leaves the least distance in all.
    pick = [0] * len(voices)
    best = played(pick)
    again = True
    while again:
        again = False
        for n, w in enumerate(ways):
            for k in range(len(w)):
                trial = pick[:n] + [k] + pick[n + 1:]
                now = played(trial) if trial != pick else None
                if now and (best is None or now[0] < best[0]):
                    best, pick, again = now, trial, True
    if best is None:
        return no(f"more patterns than {limit} for {exact_seconds:g} s beside "
                  f"{len(kept)}")
    _, blocks, takes = best
    laid: List[List[bytes]] = [
        [p for b, by in zip(blocks, takes) if b.voice == v.ti
         for p in by.plays[:len(b.plays)]] for v in voices]
    # Rows in the longest loop's period: where a pattern is on it is part of
    # what the pattern plays.
    period = lcm(*(len(speeds[e.loop]) // clocks[e.loop.group].row_calls
                   for e in index))

    known: Dict[tuple, tuple] = {}

    def ways_at(x: _Row) -> tuple:
        # A loop goes round in a frame's ticks at most (`loop_calls`).
        key = (x.loop.step, x.loop.group, x.note, x.moves,
               x.tick % multiplier)
        if key in known:
            return known[key]
        out = []
        for loop in (x.loop._replace(sign=1), x.loop._replace(sign=-1)):
            plain, sets = (_enter(x, loop, w, clocks[loop.group],
                                  speeds[loop]) for w in (None, 0))
            out.append((plain if plain in index else None,
                        said.get(shape(sets), ())))
        known[key] = tuple(out)
        return known[key]
    # A lap in the fewest patterns leaves the later ones the most, and what
    # they play is filled up from the window's own.
    laps = [_lap_voice(v, v.cuts, index, default, period, window[v.ti])
            for v in voices]
    for v, voice in zip(voices, laps):
        _say_laps(v, voice, ways_at, index, default)
    carried = fill_laps(laps, room)
    if carried is None:
        laps = [_lap_voice(v, _cuts_of(v, blocks), index, default, period,
                           window[v.ti]) for v in voices]
        carried = carry_laps(laps, frozenset(p for voice in laid
                                             for p in voice), room)
    if carried is not None:
        laid = carried[1]

    # Each pattern in a slot nothing else plays, its source's own if it can.
    slot: Dict[bytes, int] = {}
    free = [b for b in range(len(patterns)) if b not in kept]
    for voice in laid:
        for key in voice:
            if key in slot:
                continue
            if free:
                at = free.pop(0)
            else:
                at = len(patterns)
                patterns.append([])
            patterns[at][:] = list(key) + [GT_END_PATTERN, 0, 0, 0]
            slot[key] = at
    for v, voice in zip(voices, laid):
        tracks[v.ti][:] = [slot[p] for p in voice] + [
            GT_ORDER_RESTART, 0]
    entries += table
    for n, e in default.items():
        if e is not None:
            starts[n - 1] = index[e]
    if log:
        count = Counter("width" if x.entry.width is not None else
                        "note" if x.note else
                        "turn" if x.moves else "fetch" for x in commanded)
        late = [(b, by) for b, by in zip(blocks, takes) if b.tick >= early]
        far = []
        for part in ([(b, by) for b, by in zip(blocks, takes)
                      if b.tick < early], late):
            for v in voices:
                held = [(b, by) for b, by in part if b.voice == v.ti]
                far.append(sum(b.off(by) for b, by in held) // max(1, sum(
                    w is not None for b, _ in held for w in b.theirs)))
        if carried is not None:
            far[len(voices):] = [d // max(1, sum(
                x.tick >= window[v.ti] for x in v.rows))
                for d, v in zip(carried[0], voices)]
        log(f"Pulse dwell.............: {len(live)} sweeping record(s) on "
            f"{len({e.loop for e in index})} endless loop(s), {len(entries)} "
            f"table row(s); {count['note']} note(s) run on, {count['turn']} "
            f"turn(s) and {count['fetch']} fetch(es) named, {count['width']} "
            f"width(s) set in {exact_seconds:g} s ({shared} shared with a "
            f"neighbour); {len(slot)} pattern(s) for "
            f"{max(v.laps for v in voices)} lap(s), {len(patterns)} in all, "
            f"{sum(p == q for v, voice in zip(laps, laid) for p, q in zip(voice[v.first:], v.own[v.first:]))} of "
            f"{sum(len(v.own) - v.first for v in laps)} later play(s) their "
            "own; the width off by "
            + ", ".join(f"${d:X}" for d in far[:len(voices)]) + " a tick, "
            + ", ".join(f"${d:X}" for d in far[len(voices):]) + " later")
    return entries, starts

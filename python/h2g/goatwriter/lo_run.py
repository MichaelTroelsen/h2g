"""The accumulate pulse engine as loops that run on across the notes.

The engine keeps its low byte in the instrument RECORD (Chimera `$C40C LDA
$C662,Y / ADC $C646 / ORA #$40 / STA $C662,Y / STA $D402,Y`) and a note fetch
only copies it out (`$C31E LDA $C662,X / STA $D402,Y`): nothing ever reseeds
it. A Goattracker instrument that names a pulse program starts it at every
note. `pulse_lo_phase` says the difference with a command on every note, one
table entry a phase, which Chimera's five records have 316 of.

Goattracker can say "runs on" itself: an instrument with pulse pointer 0
leaves the voice's program running (player.s `beq mt_skippulse`), and a note's
init call steps no program (`mt_loadregswaveonly`) where the player's fetch
tick steps no width, so the two sweeps stay together across a note by
themselves. So here each sweep is one loop of the table, shared by every
record on it, every record on a loop has pulse pointer 0, and a
`CMD_SETPULSEPTR` stands only on

* a note behind one of another record (Chimera's voice 2: the drum that
  comes twice in 144 frames), whose own low byte is another, and
* a note where the running loop has drifted off by more than the loop's
  entries are apart.

**The sweep.** `lo = ((lo + rate) & $FF) | fold` walks the bytes that hold the
fold's bits in order, whatever the rate (`lattice`): 128 of them under `ORA
#$40`, $40-$7F and $C0-$FF, all 256 without a fold. A loop is that walk at the
rate the record's sounding ticks have, with a set row wherever the byte jumps
and at each entry between.

**The carry.** `ADC rate` has no `CLC`: a record with a vibrato byte meets the
carry the vibrato block leaves (`detect._pulse_lo_vib_carry`), one unit more
on the frames whose folded counter is 0 under a note long enough. The walk
takes it from the player's bytes, so the loop's rate and every comparison are
with the width the chip has. A player whose vibrato counts per voice is read
by `voice_vib`, where the first reading finds nothing.

**What is chosen, and by what.** The original's width is known tick by tick
(`RunReading.walk`) and ours call by call (`RunLoop.widths`); everything is
chosen by the distance between the two, summed over ten minutes: how many
entries each loop gets of the rows the table has left (`_share_room`), which
entry a command names, which notes share a copy of their instrument
(`_shut_notes`), and which plays share a pattern where there is no room for
one each (`_plan`). No scored column enters it.

On the finished song, like `pulse_dwell_ticks`, whose orderlist and pattern
tools it uses: every column, record and table row nobody else wanted is known
there.
"""
from __future__ import annotations

from collections import defaultdict
from operator import sub
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from . import constants as _gw_constants
from .arpeggio import frame_counter_base
from .constants import (CMD_SETPULSEPTR, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_TEMPO_INSTRUMENT)
from .lo_phase import PulseLoSim
from .pulse import PACKED_PATTERN_LIMIT, _setrow
from .pulse_carry import MAX_RUN
from .pulse_dwell import PULSE_DWELL_SECONDS
from .pulse_dwell_ticks import (_free_rows, _join, _keep_low_nibble, _Order,
                                _orderlist, _packs, _silent_twins)
from .voice_vib import VoiceVibrato, read_voice_vibrato

_RECORD_PULSE = 3                  # an instrument record's pulse pointer
# Laps of the sweep one loop of the table may hold: the calls of a loop are
# whole and the sweep's lap is not, so more laps keep the rate nearer.
MOST_LAPS = 4
LEAD = -1                          # the entry of a loop's lead row


class LoRunSim(PulseLoSim):
    """`PulseLoSim` with the fold (`ORA #imm`, 0 for none) behind the add."""

    def __init__(self, width: int, rate: int, fold: int,
                 carry: tuple = ()) -> None:
        super().__init__(width, rate, carry)
        self.fold = fold

    def advance(self, ticks: int, skip_first: bool = False) -> None:
        carry, self.pending_carry = self.pending_carry, 0
        for k in range(ticks):
            if skip_first and k == 0:
                continue
            self.width = (self.width & 0xF00) | (
                (self.width + self.step + carry) & 0xFF) | self.fold
            carry = 0

    def clone(self, cell=None) -> "LoRunSim":
        return LoRunSim(self.width, self.step, self.fold, self.carry)


def lattice(rate: int, fold: int) -> Optional[List[int]]:
    """The low bytes the sweep walks, in order, or None where a step of `rate`
    (or of the carry's one more) is not that many places along them."""
    places = [b for b in range(0x100) if b & fold == fold]
    at = {b: k for k, b in enumerate(places)}
    for b in places:
        for step in (rate, rate + 1):
            if at[(b + step) & 0xFF | fold] != (at[b] + step) % len(places):
                return None
    return places


def run_sims(sid, det, lead: int, vibrato: Optional[VoiceVibrato] = None
             ) -> Dict[int, LoRunSim]:
    """{instrument byte: its sweep} for every accumulate record the player's
    arithmetic is read exactly for. Under `vibrato` the walk hands every
    record its carry."""
    from ..detect import _pulse_lo_vib_carry
    if det.pulse_lo_base < 0:
        return {}
    vib = (det.triangle_vibrato if det.pulse_lo_fold
           else det.pulse_lo_skip_field)
    if vibrato is None and (vib is None or not 0 <= vib < det.instr_stride):
        return {}
    carry = () if vibrato is not None else _pulse_lo_vib_carry(
        sid, det, lambda counter: frame_counter_base(sid, counter))
    d = sid.data
    out: Dict[int, LoRunSim] = {}
    for i in range(det.instr_used):
        rec = det.pulse_lo_base + i * det.instr_stride
        if rec + det.instr_stride > len(d) or rec + 7 >= len(d):
            break
        if not d[rec + 7] & 0x08 or not 0 < d[rec + 6] < 0x80:
            continue                    # no sweep, or one that runs backwards
        swings = vibrato is None and d[rec + vib] != 0
        if swings and not carry:
            continue
        if lattice(d[rec + 6], det.pulse_lo_fold) is None:
            continue
        out[i + 1 + lead] = LoRunSim(
            (d[rec + 1] & 0x0F) << 8 | d[rec], d[rec + 6], det.pulse_lo_fold,
            carry if swings else ())
    return out


class RunReading(NamedTuple):
    """The original, read where the pulse plan is made. `walk(g, rows)` is
    [voice][row] of group g: (record or None, whether a note, the width on
    each tick). `clock` is {orderlist: (calls a row, calls a tick)} of those
    that play a sweeping record, `sims` its records, `first` the group the song
    starts on: the others are planned for one pass of their orderlists."""
    walk: Callable[[int, int], List[list]]
    clock: Dict[int, Tuple[int, int]]
    sims: Dict[int, LoRunSim]
    first: int


def read_lo_run(sid, det, multiplier: int, tracks, patterns,
                row_ticks: List[int], row_calls: List[int],
                event_rows: Optional[dict], lead: int, first: int = 0):
    """The `RunReading` of the song, or why there is none. Row numbers count
    from an orderlist's start and are the one thing the passes after this
    leave alone."""
    from ..patterns import GT_ORDER_RESTART, _expand_repeats
    from .pulse import pattern_rows, triangle_start
    from .pulse_dwell_ticks import walk_group
    sims, vibrato = run_sims(sid, det, lead), None
    begin = triangle_start(sid, det, lead) if sims else None
    if not sims:
        vibrato = read_voice_vibrato(sid, det, lead)
        if vibrato is not None:
            sims, begin = run_sims(sid, det, lead, vibrato), vibrato.start
    if not sims:
        return "no accumulate record whose step is read"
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
                    for x in range(3))), event_rows, rows, carries=True,
                vibrato=vibrato)
            done[g] = rows, [[
                (row[4] if row[4] in sims
                 and all(w is not None for w, _ in row[5]) else None,
                 row[3] == "note", [w for w, _ in row[5]])
                for row in voice] for voice in read]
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
    if not clock:
        return "no note of a sweeping record"
    return RunReading(walk, clock, sims, first)


class RunLoop:
    """`laps` laps of the sweep over `places` in `calls` play calls, with an
    entry (a set row) at each jump of the byte and every `apart` places, those
    of each lap set off against the last one's. A ramp moves by whole steps, so
    between two entries it runs ahead of the pace or stands; `centred` stands
    in the middle of it instead of the end, for a row more.

    `lead` is a record's own width where that lacks the fold's bits (Chimera's
    $100): the player copies it out once, before its first step, so it is a
    row in front of the loop, whose first is the fold's own byte. It is entry
    `LEAD`."""

    def __init__(self, high: int, places: List[int], laps: int, calls: int,
                 apart: int, centred: bool = False,
                 lead: Optional[int] = None):
        self.lead = lead
        self.apart = apart
        size = len(places)
        whole = laps * size
        breaks = [k for k in range(size) if places[k] != places[k - 1] + 1]
        marks = {lap * size + b for lap in range(laps) for b in breaks}
        marks |= {lap * size + k + lap * apart // laps for lap in range(laps)
                  for k in range(0, size - lap * apart // laps, apart)}
        at: Dict[int, int] = {}             # call -> the place it sets
        for k in sorted(marks):
            at.setdefault(-(-k * calls // whole), k)
        at = {c: k for c, k in at.items() if c < calls}
        # A call that sets a jump's far side late keeps the walk's own place.
        jumps = sorted(lap * size + b for lap in range(laps) for b in breaks)
        self.rows: List[tuple] = []
        self.entries: Dict[int, int] = {}   # call -> row, from 0
        self.widths: List[int] = []
        starts = sorted(at)
        for c, stop in zip(starts, starts[1:] + [calls]):
            place = c * whole // calls
            edge = next((j for j in jumps if j > place), whole)
            here = high | places[place % size]
            self.entries[c] = len(self.rows)
            self.rows.append(_setrow(here))
            self.widths.append(here)
            n = stop - c - 1
            if not n:
                continue
            far = min((stop - 1) * whole // calls, edge - 1) - place
            slow, more = divmod(far, n)
            first = (more + 1) // 2 if centred else more
            for speed, run in ((slow + 1, first), (slow, n - more),
                               (slow + 1, more - first)):
                while run:
                    part = min(run, MAX_RUN)
                    self.rows.append((part, speed & 0xFF))
                    for _ in range(part):
                        here += speed
                        self.widths.append(here)
                    run -= part
        self.starts = sorted(self.entries)
        self.index = {b: k for k, b in enumerate(places)}
        self.places = {c: self.index[self.widths[c] & 0xFF]
                       for c in self.starts}
        self.round = list(self.widths)      # `_off` reads past the end

    @property
    def size(self) -> int:
        """The table rows it takes, its jump and its lead counted."""
        return len(self.rows) + 1 + (self.lead is not None)

    def width(self, call: int) -> int:
        """What it sounds `call` calls behind its first row."""
        if call == LEAD:
            assert self.lead is not None
            return self.lead
        return self.widths[call % len(self.widths)]

    def after(self, at: int, calls: int) -> int:
        """The call a note of `calls` calls that began on `at` leaves it on:
        the note's init call steps no program."""
        return max(0, at + calls - 1) % len(self.widths)

    def program(self, base: int) -> Tuple[List[tuple], Dict[int, int]]:
        """(rows, {call: 1-based table row}) laid after `base` rows."""
        front = [] if self.lead is None else [_setrow(self.lead)]
        first = base + 1 + len(front)
        return (front + self.rows + [(0xFF, first)],
                {**({LEAD: base + 1} if front else {}),
                 **{c: first + r for c, r in self.entries.items()}})


class Span(NamedTuple):
    """A fresh note of a sweeping record up to the voice's next one: the play
    and row it stands on, whether a command may, its loop's key, its calls,
    and the original's width on each of ours from the second."""
    play: int
    row: int
    instr: int
    free: bool
    key: tuple
    calls: int
    theirs: List[int]
    follows: bool                 # behind a note of the same record


def _off(loop: RunLoop, at: int, theirs: List[int]) -> int:
    """The distance over a stretch with the loop on call `at` at its start."""
    if at == LEAD:
        return abs(loop.width(LEAD) - theirs[0]) + _off(loop, 0, theirs[1:]
                                                        ) if theirs else 0
    at %= len(loop.widths)
    end = at + len(theirs)
    while len(loop.round) < end:
        loop.round += loop.widths
    return sum(map(abs, map(sub, loop.round[at:end], theirs)))


def _best(loop: RunLoop, spans: List[Span], i: int) -> int:
    """The entry (a call) the loop is off least from over the notes from
    `spans[i]` that run on, up to a lap of the loop: of those within an
    entry's distance of the byte the first call has, where there are any."""
    first = spans[i].theirs[:1]
    if loop.lead is not None and first == [loop.lead]:
        return LEAD
    ahead, at = [], 0
    for k in range(i, len(spans)):
        s = spans[k]
        if k > i and not s.follows or at >= len(loop.widths):
            break
        ahead.append((at, s.theirs))
        at += s.calls - 1
    size = len(loop.index)
    here = loop.index.get(first[0] & 0xFF, 0) if first else 0
    near = [c for c, place in loop.places.items() if min(
        (place - here) % size, (here - place) % size) <= loop.apart]
    return min(near or loop.starts, key=lambda c: (
        sum(_off(loop, c + j, w) for j, w in ahead), c))


def _run_score(loop: RunLoop, voices: Dict[int, List[Span]]) -> int:
    """What the loop is off by over every note on it, with a command wherever
    one may stand and is wanted."""
    total = 0
    for spans in voices.values():
        at = None
        for i, s in enumerate(spans):
            if not s.follows:
                at = None
            miss = None if at is None else _off(loop, at, s.theirs)
            if miss is None or miss > loop.apart * len(s.theirs):
                at = _best(loop, spans, i)
                miss = _off(loop, at, s.theirs)
            total += miss
            at = loop.after(at, s.calls)
    return total


def _loops(key: tuple, voices: Dict[int, List[Span]], calls_a_tick: int,
           sims: dict) -> List[Tuple[int, int, RunLoop]]:
    """(table rows, distance, loop) of the loops worth their rows, the fewest
    rows first."""
    high, rate, fold = key
    places = lattice(rate, fold)
    assert places is not None
    size = len(places)
    index = {b: k for k, b in enumerate(places)}
    moved = ran = 0
    bare = {s.theirs[0] for spans in voices.values() for s in spans
            if s.theirs and s.theirs[0] & 0xFF not in index}
    lead = bare.pop() if len(bare) == 1 else None
    for spans in voices.values():
        for s in spans:
            for a, b in zip(s.theirs, s.theirs[1:]):
                # A record's own byte may lack the fold's bits until a step.
                if a & 0xFF in index:
                    moved += (index[b & 0xFF] - index[a & 0xFF]) % size
            ran += s.calls - 1
    paces = {moved / ran if ran else 0.0, rate / calls_a_tick}
    lengths = set()
    for laps in range(1, MOST_LAPS + 1):
        for pace in paces:
            if pace > 0:
                exact = laps * size / pace
                lengths |= {(laps, max(laps, int(exact) + k)) for k in (0, 1)}
    # The same rate twice: the fewer laps.
    seen, shapes = set(), []
    for laps, calls in sorted(lengths):
        if calls / laps not in seen:
            seen.add(calls / laps)
            shapes.append((laps, calls))
    scored = []
    for laps, calls in shapes:
        apart = size
        while apart >= max(1, rate):
            for centred in (False, True):
                loop = RunLoop(high, places, laps, calls, apart, centred, lead)
                if loop.size <= _gw_constants.GT_MAX_TABLELEN:
                    scored.append((loop.size, laps, calls, apart,
                                   centred, loop))
            apart //= 2
    out: List[Tuple[int, int, RunLoop]] = []
    for rows, _, _, _, _, loop in sorted(scored, key=lambda t: t[:5]):
        miss = _run_score(loop, voices)
        if not out or miss < out[-1][1]:
            out.append((rows, miss, loop))
    return out


def _share_room(options: Dict[tuple, list], room: int
                ) -> Optional[Dict[tuple, RunLoop]]:
    """One loop a key, in at most `room` rows, off by the least in all."""
    best: Dict[int, tuple] = {0: (0, {})}
    for key in sorted(options):
        after: Dict[int, tuple] = {}
        for used, (miss, taken) in best.items():
            for rows, more, loop in options[key]:
                n = used + rows
                if n <= room and (n not in after
                                  or miss + more < after[n][0]):
                    after[n] = (miss + more, {**taken, key: loop})
        best = after
    if not best:
        return None
    return min(best.items(), key=lambda kv: (kv[1][0], kv[0]))[1][1]


def _shut_notes(spans: Dict[int, List[Span]], again: Dict[int, frozenset],
                loops: Dict[tuple, RunLoop], spare: int
                ) -> Optional[Dict[int, Dict[int, int]]]:
    """{orderlist: {note: the entry it begins on}} of the notes that must be
    set down and have no column for the command: a copy of their instrument
    names the entry, and there is room for `spare` copies. Where the notes
    want more, those give way whose notes lose the least by another's; None
    where that is not enough."""
    wants: Dict[Tuple[int, int], Dict[int, int]] = {}   # {entry: distance}
    kind: Dict[Tuple[int, int], tuple] = {}
    for ti, notes in spans.items():
        now, last = False, -1
        for i, s in enumerate(notes):
            now = now and s.follows and not any(
                last < p <= s.play for p in again[ti])
            last = s.play
            if not now and not s.free:
                loop = loops[s.key]
                best = _best(loop, notes, i)
                wants[ti, i] = {c: _off(loop, c, s.theirs) for c in (
                    [best] if best == LEAD else loop.starts)}
                if best != LEAD:            # over all it runs on for
                    wants[ti, i][best] = min(wants[ti, i].values())
                kind[ti, i] = s.instr, s.key
            now = True
    pick = {n: min(w, key=lambda c: (w[c], c)) for n, w in wants.items()}
    while len(used := {(kind[n], c) for n, c in pick.items()}) > spare:
        moves = []
        for k, c in sorted(used):
            others = [d for j, d in used if j == k and d != c]
            mine = [n for n in pick if (kind[n], pick[n]) == (k, c)]
            to = {n: min((d for d in others if d in wants[n]),
                         key=lambda d: (wants[n][d], d), default=None)
                  for n in mine}
            if None not in to.values():
                moves.append((sum(wants[n][d] - wants[n][c]
                                  for n, d in to.items()), k, c, to))
        if not moves:
            return None
        pick.update(min(moves, key=lambda m: m[:3])[3])
    out: Dict[int, Dict[int, int]] = {ti: {} for ti in spans}
    for (ti, i), c in pick.items():
        out[ti][i] = c
    return out


def _plan(plays: List[tuple], spans: List[Span], loops: Dict[tuple, RunLoop],
          again: frozenset, stock: Dict[int, set], slack: int,
          shut: Dict[int, int]) -> Tuple[int, List[tuple]]:
    """(the distance over all the notes, every play's commands).
    `stock[pattern]` collects the choices, ((row, key, call), ...),
    and a play takes one that is there already where that is off by at most
    `slack` a call more than its own. `shut` is `_shut_notes`' entries."""
    by_play: Dict[int, List[int]] = defaultdict(list)
    for i, s in enumerate(spans):
        by_play[s.play].append(i)

    def run(mine: List[int], now, commands: Optional[dict]) -> Optional[tuple]:
        """(distance, state after, the commands) of a play, its own choice
        where `commands` is None; None where those do not say it."""
        off, made = 0, []
        for i in mine:
            s = spans[i]
            loop = loops[s.key]
            if not s.follows:
                now = None
            miss = (None if now is None else
                    _off(loop, now, s.theirs))
            if commands is None:
                if s.free and (miss is None
                               or miss > loop.apart * len(s.theirs)):
                    now, miss = _best(loop, spans, i), None
                    made.append((s.row, s.key, now))
            elif s.row in commands:
                key, now = commands[s.row]
                miss = None
                if key != s.key:
                    return None
            elif now is None and s.free:
                return None
            if now is None:
                now = shut[i]
            if miss is None:
                miss = _off(loop, now, s.theirs)
            off += miss
            now = loop.after(now, s.calls)
        return off, now, tuple(made)

    total, chosen, state = 0, [], None
    for i, (pattern, _, _) in enumerate(plays):
        if i in again:
            state = None
        mine = by_play.get(i, [])
        got = run(mine, state, None)
        assert got is not None
        made, kept = got[2], stock[pattern]
        if mine and made not in kept:
            most = got[0] + slack * sum(len(spans[k].theirs) for k in mine)
            for other in sorted(kept):
                try_ = run(mine, state, {r: (k, c) for r, k, c in other})
                if try_ is not None and try_[0] <= most:
                    most, got, made = try_[0], try_, other
        kept.add(made)
        chosen.append(made)
        total += got[0]
        if mine:
            state = got[1]
    return total, chosen


def lay_lo_run(blob: bytes, reading: RunReading, multiplier: int, log=None
               ) -> bytes:
    """`blob` with every accumulate sweep on a loop that runs on, for as much
    of ten minutes as the orderlists and patterns hold; unchanged where that
    cannot be said."""
    why = ""
    seconds = PULSE_DWELL_SECONDS
    while True:
        got = _lay(blob, reading, multiplier, seconds)
        if isinstance(got, tuple):
            if log:
                log(f"Pulse lo run............: {got[1]}")
            return got[0]
        why = why or got
        if not seconds:
            break
        seconds = seconds - 60 if seconds > 180 else 0
    if log:
        log(f"Pulse lo run............: {why}; not laid")
    return blob


def _read_notes(orders: Dict[int, _Order], played: Dict[int, List[tuple]],
                voiced: Dict[int, list], reading: RunReading, records):
    """({orderlist: its notes on a sweeping record}, the instruments they
    name), or why they cannot be read."""
    sims = reading.sims
    swept: set = set()
    still: set = set()
    notes: Dict[int, List[Span]] = {}
    for ti, flat in played.items():
        truth, live = voiced[ti], 0
        free = _free_rows([row for _, _, row in flat], records)
        calls, tick = reading.clock[ti]
        fresh = []
        for at, (i, r, (note, instr, command, _)) in enumerate(flat):
            live = instr or live
            sounds = GT_FIRST_NOTE <= note <= GT_LAST_NOTE
            if truth[at][1] and truth[at][0] is not None and not sounds:
                return f"orderlist {ti} row {at} lost its note"
            if sounds and command != CMD_TONEPORTA:
                fresh.append((at, i, r, live))
        spans: List[Span] = []
        before = None
        for (at, i, r, live), (stop, *_) in zip(
                fresh, fresh[1:] + [(len(flat),)]):
            num = truth[at][0]
            if num is None:
                still.add(live)
                before = None
                continue
            swept.add(live)
            sim = sims[num]
            key = (sim.width & 0xF00, sim.step, sim.fold)
            theirs: List[int] = []
            for k in range(at, stop):
                if truth[k][0] is None or (
                        sims[truth[k][0]].width & 0xF00) != key[0]:
                    break               # a tie into another record
                theirs += [w for w in truth[k][2] for _ in range(tick)]
            spans.append(Span(i, r, live, free[at], key, (stop - at) * calls,
                              theirs, before == num))
            before = num
        notes[ti] = spans
    if swept & still:
        return "an instrument that sweeps on one note and not on another"
    if not swept:
        return "no note of a sweeping record"
    return notes, swept


def _lay(blob: bytes, reading: RunReading, multiplier: int, seconds: float):
    """(the song, what was done) or why not, planned for `seconds`."""
    from ..patterns import GT_ORDER_RESTART, MAX_PATTERNS
    from .pulse import pattern_rows
    from .pulse_resync import _rs_read
    from .tri_loop import compact

    song = _rs_read(blob)
    if song is None:
        return "not a song it can write back"
    sims = reading.sims
    orders: Dict[int, _Order] = {}
    played: Dict[int, List[tuple]] = {}
    for ti in sorted(reading.clock):
        order = _Order(list(song.tracks[ti]), song.patterns,
                       seconds * 50 * multiplier / reading.clock[ti][0]
                       if ti // 3 == reading.first else 0)
        if not order.sound:
            return f"orderlist {ti} loops back in another transposition"
        orders[ti] = order
        played[ti] = [(i, r, list(row)) for i, (b, _, _) in
                      enumerate(order.plays) for r, row in
                      enumerate(pattern_rows(song.patterns[b]))]
    voiced = {ti: reading.walk(ti // 3, max(
        len(flat) for tj, flat in played.items() if tj // 3 == ti // 3)
        )[ti % 3] for ti in orders}

    if any(len(flat) > len(voiced[ti]) for ti, flat in played.items()):
        return "an orderlist longer than the original's"
    read = _read_notes(orders, played, voiced, reading, song.records)
    if isinstance(read, str):
        return read
    # A vibrato silenced on the note's own row holds the column a command
    # wants: those notes take a twin without one.
    if _silent_twins(song.records, [(orders[ti], played[ti])
                                    for ti in orders], set(read[1])):
        read = _read_notes(orders, played, voiced, reading, song.records)
        assert not isinstance(read, str)
    notes, swept = read

    roots = {r[_RECORD_PULSE] for n, r in enumerate(song.records, 1)
             if n not in swept} | {
        row[3] for p in song.patterns for row in pattern_rows(p)
        if row[2] == CMD_SETPULSEPTR}
    table, moved = compact(song.tables[1], roots)
    room = _gw_constants.GT_MAX_TABLELEN - len(table)
    options = {}
    for key in sorted({s.key for v in notes.values() for s in v}):
        mine = {ti: [s for s in v if s.key == key] for ti, v in notes.items()}
        mine = {ti: v for ti, v in mine.items() if v}
        options[key] = _loops(key, mine, reading.clock[min(mine)][1], sims)
    loops = _share_room(options, room)
    if loops is None:
        return f"the loops do not go in the {room} pulse row(s) left"
    index: Dict[tuple, int] = {}
    laid_rows: List[tuple] = []
    for key in sorted(loops):
        rows, at = loops[key].program(len(table) + len(laid_rows))
        laid_rows += rows
        index.update({(key, c): r for c, r in at.items()})

    for body in song.patterns:
        for r in range(0, len(body), 4):
            if body[r + 2] == CMD_SETPULSEPTR:
                body[r + 3] = moved.get(body[r + 3], body[r + 3])
    for flat in played.values():
        for _, _, row in flat:
            if row[2] == CMD_SETPULSEPTR:
                row[3] = moved.get(row[3], row[3])
    kept = {b for ti, t in enumerate(song.tracks) if ti not in orders
            for b in t[:t.index(GT_ORDER_RESTART)] if b < MAX_PATTERNS}

    shut = _shut_notes(notes, {ti: o.returns() for ti, o in orders.items()},
                       loops, GT_TEMPO_INSTRUMENT - 1 - len(song.records))
    if shut is None:
        return "too few instruments for the notes without a column"
    blocked = {ti: {(notes[ti][i].play, notes[ti][i].row):
                    index[notes[ti][i].key, c] for i, c in named.items()}
               for ti, named in shut.items()}
    # Fewer patterns for more distance: the least that the table holds.
    fits, least, most = None, 0, max(loop.apart for loop in loops.values())
    slack = 0
    while fits is None or most - least > 1:
        stock: Dict[int, set] = defaultdict(set)
        plans = {ti: _plan(order.plays, notes[ti], loops, order.returns(),
                           stock, slack, shut[ti])
                 for ti, order in sorted(orders.items())}
        got = _write_run(song, orders, played, plans, blocked, index, kept)
        if not isinstance(got, str):
            fits, most = (got, plans, slack), slack
            if not slack:
                break
        elif slack >= most:
            return got
        else:
            least = slack
        slack = (min(most, max(1, 2 * slack)) if fits is None
                 else (least + most) // 2)
    got, plans, slack = fits
    tracks, patterns, records, commands = got
    song.records[:] = records
    song.patterns[:] = patterns
    for ti, t in tracks.items():
        song.tracks[ti] = t
    song.tables[1] = table + laid_rows
    for n, r in enumerate(song.records, 1):
        r[_RECORD_PULSE] = (commands[n] if n in commands else
                            0 if n in swept else
                            moved.get(r[_RECORD_PULSE], r[_RECORD_PULSE]))
    _keep_low_nibble(song.tables[1], [len(table) + 1])
    heard = sum(len(s.theirs) for v in notes.values() for s in v)
    total = sum(p[0] for p in plans.values())
    named = (sum(map(len, shut.values()))
             + sum(len(made) for p in plans.values() for made in p[1]))
    return song.blob(), (
        f"{len(swept)} instrument(s) on {len(loops)} running loop(s) of "
        + ", ".join(str(len(loops[k].starts)) for k in sorted(loops))
        + f" entries, {len(laid_rows)} table row(s) of {room}; "
        f"{sum(map(len, notes.values()))} note(s) in {seconds:.0f} s, {named} "
        f"set down, {total / max(1, heard):.1f} a call off the original's "
        f"width; {len(song.patterns)} pattern(s), plays shared at {slack} a "
        "call")


def _write_run(song, orders: Dict[int, _Order], played: Dict[int, List[tuple]],
           plans: Dict[int, tuple], blocked: Dict[int, dict],
           index: Dict[tuple, int], kept: set):
    """(tracks, patterns, records, {new instrument: the entry it names}) with
    the commands written, or why they do not fit. `song` is left alone."""
    from ..patterns import GT_END_PATTERN, GT_ORDER_RESTART, MAX_PATTERNS
    from ..vibrato_phase import GT_MAX_SONG_LEN
    records = [bytearray(r) for r in song.records]
    copies: Dict[Tuple[int, int], int] = {}
    voices = sorted(orders)
    laid, cuts, begins = [], [], []
    for ti in voices:
        order = orders[ti]
        chosen = plans[ti][1]
        out: List[List[int]] = []
        starts: Dict[int, int] = {}
        barrier: set = set()
        live = held = 0
        own: Dict[int, List[list]] = defaultdict(list)
        for i, _, row in played[ti]:
            own[i].append(list(row))
        for i, (_, shift, _) in enumerate(order.plays):
            starts[i] = len(out)
            if i in order.returns() or i == order.lap or (
                    i and order.plays[i - 1][1] != shift):
                barrier.add(len(out))
            if i in order.returns():
                held = 0
            rows = own[i]
            named = {r: index[k, c] for r, k, c in chosen[i]}
            for r, row in enumerate(rows):
                live = row[1] or live
                sounds = GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE
                if r in named:
                    row[2:] = [CMD_SETPULSEPTR, named[r]]
                want = live
                if (i, r) in blocked[ti]:
                    key = live, blocked[ti][i, r]
                    if key not in copies:
                        records.append(bytearray(records[live - 1]))
                        copies[key] = len(records)
                    want = copies[key]
                if sounds and want and (row[1] or held) != want:
                    row[1] = want
                held = row[1] or held
            parts = [[v for row in rows for v in row]]
            while any(_packs(p) > PACKED_PATTERN_LIMIT for p in parts):
                parts = [half for p in parts for half in (
                    [p] if _packs(p) <= PACKED_PATTERN_LIMIT else
                    [p[:len(p) // 8 * 4], p[len(p) // 8 * 4:]])]
            out += parts
        laid.append(out)
        cuts.append(barrier)
        begins.append(starts)
    before = len({bytes(p) for voice in laid for p in voice})
    pieces = _join(
        laid, cuts, MAX_PATTERNS - len(kept), PACKED_PATTERN_LIMIT,
        lambda v, at: len(at) <= GT_MAX_SONG_LEN and len(_orderlist(
            orders[voices[v]], begins[v], at, [0] * len(at))[0])
        <= GT_MAX_SONG_LEN)
    if pieces is None:
        return (f"{before} patterns of its own beside {len(kept)}, more than "
                f"{MAX_PATTERNS} even joined")
    patterns = [list(p) for p in song.patterns]
    unused = [b for b in range(len(patterns)) if b not in kept]
    slot: Dict[bytes, int] = {}
    for voice in laid:
        for body in voice:
            key = bytes(body)
            if key in slot:
                continue
            if unused:
                at = unused.pop(0)
            else:
                at = len(patterns)
                patterns.append([])
            patterns[at] = body + [GT_END_PATTERN, 0, 0, 0]
            slot[key] = at
    tracks = {}
    for ti, voice, at, starts in zip(voices, laid, pieces, begins):
        track, back = _orderlist(orders[ti], starts, at,
                                 [slot[bytes(body)] for body in voice])
        if len(track) > GT_MAX_SONG_LEN:
            return f"orderlist {ti} would hold {len(track)} entries"
        tracks[ti] = bytes(track + [GT_ORDER_RESTART, back])
    return tracks, patterns, records, {n: e for (_, e), n in copies.items()}

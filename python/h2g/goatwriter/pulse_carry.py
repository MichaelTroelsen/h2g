"""Pulse phases for a record whose width runs on across its notes.

The triangle engine keeps the width in the instrument RECORD and never
reseeds it at a note (`pulse.PulsePhaseSim`), so a voice playing one record
note after note opens each note on the width the last one left. `pulse_phase`
says that with a `CMD_SETPULSEPTR` on EVERY note, one table entry (a set, a
ramp, a jump: three rows) per distinct (width, direction). Mozart's fourteen
sweeping records open on 291 of them; the table has 255 rows, and the record
that plays 645 of voice 2's 693 notes was left on a width that restarts at
every note.

Goattracker can say "runs on" directly: an instrument with pulse pointer 0
leaves the voice's pulse program running (`gplay.c:375`, player.s
`beq mt_skippulse`), so a note after a note of the same record needs no
command, no row and no pattern copy. This module lays the table that way:

* one LOOP per sweep (step, delay and turning points), shared by every record
  on that lattice: the up leg, the down leg and a jump, an entry point where
  a note has to be set down on it -- one set row in the loop's own path, two
  rows a phase instead of three, and the set's absolute width takes out what
  the integer speeds before it rounded;
* every record on a loop gets pulse pointer 0;
* a `CMD_SETPULSEPTR` only on a note the running loop does not serve: the
  first one after another record, and one where the running width is off.

**The rate.** The player spends a note's fetch tick without stepping, so a
record whose notes are `T` ticks long in all, over `F` fetches, steps on
`T - F` of them (over the delay, where it steps every few ticks). Ours stands
still too, for one CALL: a note's init jumps past `mt_pulseexec`
(player.s:858-911). So the loop is laid at the steps the original takes over
the calls ours runs, read off the walk, and a voice that runs on neither gains
nor loses on the original over the song. At one call a tick the two stand
still together and the loop is the original's sweep; at more, what it is off
by in between is what the commands take out.

**Which notes, which entry points, which pattern copies.** Both sides' widths
are known tick by tick (the original's from its own arithmetic, ours from the
loop), so a note's MISS is the width distance summed over its ticks.

* A note takes a command where the running loop would be off by more than half
  a step of the sweep on average -- where another point of the original's own
  lattice is nearer -- and an entry point serves it better.
* Entry points are added where they remove the most miss per row until the
  pulse table is full (`_choose`).
* A command lives in a pattern, so two plays of one pattern on different
  commands are two patterns. Every play starts with the commands it wants, and
  while the pattern table is over its limit the variant whose plays lose the
  least by taking another variant of the same pattern is dropped (`_fit`).

Notes that start past `PULSE_PHASE_WINDOW_SECONDS` weigh nothing in either and
take the variant that serves them best among those kept, the rule
`patterns.apply_pulse_phase` ranks its copies by. The objective is a distance
from the original's own register, chosen here; no scored column enters it and
no constant is fitted.
"""
from collections import Counter
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

from . import constants as _gw_constants
from .constants import CMD_TONEPORTA
from .pulse import (PulsePhaseSim, PulseVoiceCell, _pulse_program,
                    _setrow, _tri_call_speed_ratio, hold_steps, is_hold)
from .tempo import outer_gate_skip

MAX_RUN = 0x7F          # calls one modulation row carries
FALLING = -(1 << 16)    # where the falling lead-in's positions end


class _Note:
    """One fresh note: its record, its row, its length in ticks and the
    original's width on each of them (none for a record that does not
    sweep)."""

    __slots__ = ("num", "row", "phase", "ticks", "fetches", "widths",
                 "follows", "free", "heard")

    def __init__(self, num, row, phase, follows, free, heard):
        self.num, self.row, self.phase = num, row, phase
        self.follows, self.free, self.heard = follows, free, heard
        self.ticks, self.fetches, self.widths = 0, 0, []


class _Play:
    """One orderlist position: the pattern and the notes that start in it."""

    __slots__ = ("ti", "pos", "pat", "heard", "notes", "want")

    def __init__(self, ti, pos, pat, heard):
        self.ti, self.pos, self.pat, self.heard = ti, pos, pat, heard
        self.notes: List[_Note] = []
        self.want: Optional[tuple] = None


class _Sweep:
    """One loop of the table: a lattice of `m` steps between `bottom` and
    `top`, and the notes on it by voice. A position `u` counts steps from the
    bottom: `0..m` up, `m..2m` down.

    Two LEAD-INS join it. The direction is the voice's and not the record's, so
    a record entered after another can sweep AWAY from its band, round through
    $FFF and into it from the far side (Mozart's record $0C opens on $3A0
    falling, and on $800). Rising, that is position `-n`, `n` steps short of
    the bottom; falling, `FALLING - n`, `n` steps short of the top."""

    def __init__(self, bottom: int, top: int, step: int, delay: int,
                 calls: Fraction):
        self.bottom, self.top = bottom, top
        self.step, self.delay = step, delay
        self.calls = calls               # our calls per original tick
        self.m = (top - bottom) // step
        self.nums: set = set()
        self.voices: Dict[int, List[_Note]] = {}
        self.pace = Fraction(1)
        self.keys: List[int] = []
        self.memo: Dict[tuple, float] = {}

    def width(self, u: float) -> float:
        u = self.settle(u)
        if u < 0:
            return ((self.bottom + self.step * u) if u > FALLING / 2 else
                    (self.top - self.step * (u - FALLING))) % 0x1000
        return self.bottom + self.step * (u if u <= self.m else 2 * self.m - u)

    def settle(self, u: float) -> float:
        """`u` with a lead-in that has joined the loop on the loop."""
        if u >= 0:
            return u % (2 * self.m)
        return u if u < FALLING or u > FALLING / 2 else u - FALLING + self.m

    def lead_in(self, phase: tuple) -> Optional[int]:
        """The lead-in position of a planned phase off the loop, to the nearest
        step, or None for one on it."""
        width, d = phase
        if is_hold(d) or self.bottom <= width <= self.top:
            return None
        n = (round(((self.bottom - width) if d > 0 else (width - self.top))
                   % 0x1000 / self.step))
        return ((-n if d > 0 else FALLING - n) if n else None)

    def set_pace(self) -> None:
        """Our steps per call the table runs: the ticks the records step on
        (every `delay`-th of `T - F`) over the calls ours steps on, all but
        each note's first, over every heard note on the loop."""
        notes = [n for v in self.voices.values() for n in v]
        ticks = sum(n.ticks for n in notes)
        moved = (ticks - sum(n.fetches for n in notes)) or ticks
        self.pace = moved / (self.delay * max(
            Fraction(1), ticks * self.calls - len(notes)))

    def miss(self, u: float, note: _Note) -> float:
        """The width distance over `note` with the loop at `u` on its second
        call, the first the table runs (a command's entry point sounds there):
        each tick's register against the middle of ours. `u` is taken to a
        sixteenth of a step."""
        key = (id(note), round(u * 16))
        got = self.memo.get(key)
        if got is None:
            p, c, u = float(self.pace), float(self.calls), key[1] / 16
            got = self.memo[key] = sum(
                abs(self.width(u + p * (t * c + (c - 1) / 2 - 1)) - w)
                for t, w in enumerate(note.widths))
        return got

    def after(self, u: float, note: _Note) -> float:
        return self.settle(u + float(self.pace * (note.ticks * self.calls
                                                  - 1)))


def _cycle(sim: PulsePhaseSim, phase: tuple) -> Optional[Tuple[int, int]]:
    """(bottom, top) of the triangle a sweep from `phase` settles on, or None
    where it settles on none (the width wraps for ever)."""
    s = PulsePhaseSim(phase[0], sim.step, 1, sim.lo, sim.hi,
                      PulseVoiceCell(phase[1], 0))
    turns: list = []
    was = s.direction
    for _ in range(4 * (0x1000 // max(1, sim.step) + 1)):
        s.advance(1)
        if s.direction != was:
            turns.append(s.width)
            was = s.direction
            if len(turns) >= 4 and turns[-1] == turns[-3]:
                lo, hi = sorted(turns[-2:])
                return (lo, hi) if hi - lo >= sim.step else None
    return None


def _sim_at(sim: PulsePhaseSim, phase: tuple) -> PulsePhaseSim:
    """The record's sweep from a planned phase. A HOLD (two voices stepping one
    record against each other) reads one width on every step of the note:
    the width it opens on plus its steps, and no step of its own. A plan does
    not carry the voice's delay count, so a slower sweep starts mid-count: at
    most half a delay off."""
    width, d = phase
    step = sim.step
    if is_hold(d):
        width, d, step = (width + hold_steps(d) * step) & 0xFFF, 1, 0
    return PulsePhaseSim(width, step, sim.delay, sim.lo, sim.hi,
                         PulseVoiceCell(d, (sim.delay - 1) // 2))


def _read_plays(tracks, patterns, planned: dict, sims: dict, row_ticks: list,
                event_rows: Optional[dict], heard_ticks: float
                ) -> Optional[Dict[int, List[_Play]]]:
    """{track index: its plays}, or None where a note of a sweeping record has
    no plan (its voice was declined)."""
    # Not at module level: `patterns` imports this package.
    from ..patterns import (GT_ORDER_RESTART, MAX_PATTERNS,
                            _carries_wide_sweep, _phase_note_rows)
    out: Dict[int, List[_Play]] = {}
    for ti, track in enumerate(tracks):
        ticks = max(1, row_ticks[ti // 3])
        live, cur, sim, prev, now = 0, None, None, None, 0
        plays = out.setdefault(ti, [])
        for pos, b in enumerate(track):
            if b == GT_ORDER_RESTART:
                break
            if b >= MAX_PATTERNS or b >= len(patterns):
                continue
            pat = patterns[b]
            events = (event_rows or {}).get(b)
            play = _Play(ti, pos, b, now < heard_ticks)
            plays.append(play)
            for r, kind, instr in _phase_note_rows(pat, live, sims):
                live = instr or live
                tie = kind == "note" and pat[4 * r + 2] == CMD_TONEPORTA
                at = (ti, pos, r)
                if kind == "note" and not tie:
                    ph = planned.get(at)
                    if instr in sims and ph is None:
                        return None
                    cur = _Note(instr, r, ph, prev == instr,
                                pat[4 * r + 2] == 0
                                and not _carries_wide_sweep(pat, r),
                                now < heard_ticks)
                    sim = _sim_at(sims[instr], ph) if instr in sims else None
                    play.notes.append(cur)
                    prev = instr
                now += ticks
                if cur is None:
                    continue
                fetch = kind == "note" or (events is not None and r in events)
                if tie and at in planned and sim is not None:
                    sim = _sim_at(sims[cur.num], planned[at])
                cur.fetches += fetch
                cur.ticks += ticks
                if sim is not None:
                    for k in range(ticks):
                        if k or not fetch:
                            sim.advance(1)
                        cur.widths.append(sim.width)
    return out


def _decide(stay: Optional[float], at_best: float, note: _Note,
            step: int) -> bool:
    """Whether a note takes a command: its voice runs something else, or its
    own loop would be off by more than half a step a tick and an entry point
    serves it better."""
    return note.free and (stay is None or (2 * stay > step * note.ticks
                                           and at_best < stay))


def _serve(sw: _Sweep, best: Dict[int, tuple], misses: dict,
           k: int) -> float:
    """The miss over every heard note of the loop once `k` joins the entry
    points `best` (note -> (miss, key)) was taken over."""
    total = 0.0
    for notes in sw.voices.values():
        u = None
        for n in notes:
            at_best, key = min(best.get(id(n), (float("inf"), 0)),
                               (misses[id(n)][k], k))
            stay = sw.miss(u, n) if n.follows and u is not None else None
            if _decide(stay, at_best, n, sw.step):
                u, stay = float(key), at_best
            elif stay is None:
                u = None
                continue
            total += stay
            u = sw.after(u, n)
    return total


def _choose(sweeps: List[_Sweep], room: int) -> bool:
    """Set every sweep's `keys`: one entry point each, then the one that takes
    out the most miss per table row while the rows fit in `room`. False where
    not even one a sweep does."""
    state = []
    for sw in sweeps:
        heard = [n for v in sw.voices.values() for n in v]
        places = list(range(2 * sw.m)) + sorted(
            {k for k in (sw.lead_in(n.phase) for n in heard) if k is not None})
        misses = {id(n): {k: sw.miss(float(k), n) for k in places}
                  for n in heard}
        miss, first = min((_serve(sw, {}, misses, k), k)
                          for k in range(2 * sw.m))
        sw.keys = [first]
        state.append([sw, miss,
                      len(_running_loop_rows(sw, sw.keys, 0)[0]),
                      misses, None, places])
    while True:
        used = sum(s[2] for s in state)
        if used > room:
            return False
        best = None
        for s in state:
            sw, miss, rows, misses, options, places = s
            if options is None:
                options = s[4] = []
                taken = {n: min((at[k], k) for k in sw.keys)
                         for n, at in misses.items()}
                for k in places:
                    if k in sw.keys:
                        continue
                    more = sorted(sw.keys + [k])
                    now = _serve(sw, taken, misses, k)
                    n = len(_running_loop_rows(sw, more, 0)[0])
                    if now < miss:
                        options.append(((miss - now) / max(1, n - rows),
                                        now, more, n))
            for ratio, now, more, n in options:
                if used - rows + n <= room and (best is None
                                                or ratio > best[0]):
                    best = (ratio, s, now, more, n)
        if best is None:
            return True
        _, s, now, more, n = best
        s[0].keys, s[1], s[2], s[4] = more, now, n, None


def _running_loop_rows(sw: _Sweep, keys: List[int], base: int
               ) -> Tuple[list, Dict[int, int]]:
    """(rows, {key: 1-based table index}) of the loop and the lead-ins its
    keys ask for, laid after `base` rows. Lattice position `k` sounds on call
    `k * c`, `c` our calls per step; a set row is its key's own call."""
    per_step = 1 / sw.pace
    rows: list = []
    at: Dict[int, int] = {}
    top = _gw_constants.GT_MAX_PULSE_SPEED

    def call(k: int) -> int:
        return round(k * per_step)

    def put(k: int) -> int:
        at[k] = base + len(rows) + 1
        rows.append(_setrow(round(sw.width(k)) & 0xFFF))
        return round(sw.width(k))

    def ramp(width: int, calls: int, goal: float) -> int:
        """Rows from `width` to the nearest a whole speed a call comes to
        `goal`; the width reached."""
        if calls <= 0:
            return width
        speed = max(-top, min(top, round((goal - width) / calls)))
        while calls > 0:
            run = min(MAX_RUN, calls)
            rows.append((run, speed & 0xFF))
            width += speed * run
            calls -= run
        return width

    loop = [k for k in keys if k >= 0]
    turn: Dict[int, int] = {}            # turning point -> the row after it
    span = 2 * sw.m
    for i, k in enumerate(loop):
        end = loop[i + 1] if i + 1 < len(loop) else loop[0] + span
        width = put(k)
        now = call(k) + 1
        for stop in [t for t in (sw.m, span, span + sw.m) if k < t < end]:
            width = ramp(width, call(stop) - now + 1, sw.width(stop))
            now = call(stop) + 1
            turn[stop % span] = base + len(rows) + 1
        # The next entry's own call is its set row's, so the last leg runs up
        # to the call before it.
        last = call(end) - 1
        ramp(width, last - now + 1, sw.width(float(last / per_step)))
    rows.append((0xFF, base + 1))

    for ends, join in ((0, 0), (FALLING, sw.m)):
        lead = sorted(k for k in keys if k < 0
                      and (k > FALLING / 2) == (ends == 0))
        for i, k in enumerate(lead):
            stop = lead[i + 1] if i + 1 < len(lead) else ends
            width = put(k)
            # A set row of its own, the next entry's or the loop's, takes the
            # call it ends on; a turning point without one does not.
            last = call(stop - ends) - (stop != ends or join in loop)
            now = call(k - ends) + 1
            sign = 1 if ends == 0 else -1
            edge = 0x1000 - width if sign > 0 else width + 1
            wrap = now - 1 + -(-edge * per_step // sw.step)
            if now <= wrap <= last:
                # Round through $FFF: a set on the far side.
                ramp(width, wrap - now, width + sign * float(
                    (wrap - now) * sw.step / per_step))
                width = round(sw.width(ends + float(wrap / per_step))) & 0xFFF
                rows.append(_setrow(width))
                now = wrap + 1
            ramp(width, last - now + 1,
                 sw.width(ends + float(last / per_step)
                          if stop != ends or join in loop else join))
        if lead:
            rows.append((0xFF, at[join] if join in loop else turn[join]))
    return rows, at


class _Voices:
    """What the voices play under a choice of commands: a play's commands are a
    tuple of (row, record, key), and the state between plays is (loop or
    None, position or held width)."""

    def __init__(self, plays: Dict[int, List[_Play]], of: Dict[int, _Sweep],
                 fixed: Dict[int, int]):
        self.plays, self.of, self.fixed = plays, of, fixed

    def miss(self, state: tuple, note: _Note) -> float:
        sw, u = state
        if sw is None:
            return sum(abs(u - w) for w in note.widths)
        return sw.miss(u, note)

    def run(self, play: _Play, state: tuple, commands: tuple) -> tuple:
        """(miss, state after, whether a command or a record's own program set
        the voice down in it)."""
        named = {r: (num, k) for r, num, k in commands}
        total, settled = 0.0, False
        for n in play.notes:
            if n.row in named:
                num, k = named[n.row]
                state, settled = (self.of[num], float(k)), True
            elif n.num not in self.of:
                state, settled = (None, self.fixed.get(n.num, 0)), True
            if n.widths and n.heard:
                total += self.miss(state, n)
            if state[0] is not None:
                state = (state[0], state[0].after(state[1], n))
        return total, state, settled

    def wants(self, play: _Play, state: tuple) -> Tuple[tuple, tuple]:
        """(the commands the play wants from `state`, the state after)."""
        out = []
        for n in play.notes:
            sw = self.of.get(n.num)
            if sw is None:
                state = (None, self.fixed.get(n.num, 0))
                continue
            best = min(sw.keys, key=lambda k: (sw.miss(float(k), n), k))
            stay = (self.miss(state, n) if state[0] is sw and n.follows
                    else None)
            if _decide(stay, self.miss((sw, float(best)), n), n, sw.step):
                state = (sw, float(best))
                out.append((n.row, n.num, best))
            if state[0] is not None:
                state = (state[0], state[0].after(state[1], n))
        return tuple(out), state


def _fit(v: _Voices, room: int, first_group: int) -> int:
    """Give every play a variant of its pattern (`want`), at most `room` more
    patterns than are played now, the start subtune's variants the last to go
    (`apply_pulse_phase`'s `first_group`). Returns the variants dropped."""
    heard: List[Tuple[int, int]] = []        # (track, index) of heard plays
    before: Dict[int, list] = {}
    for ti, plays in v.plays.items():
        state: tuple = (None, 0)
        before[ti] = []
        for i, p in enumerate(plays):
            before[ti].append(state)
            if p.heard:
                p.want, state = v.wants(p, state)
                heard.append((ti, i))
    users: Dict[int, Dict[tuple, list]] = {}
    for ti, i in heard:
        p = v.plays[ti][i]
        users.setdefault(p.pat, {}).setdefault(p.want, []).append((ti, i))
    # A pattern only plays past the window need keep one variant: any.
    patterns = {p.pat for plays in v.plays.values() for p in plays}

    def over() -> int:
        return sum(len(x) - 1 for x in users.values()) - room

    def cost(ti: int, i: int, commands: tuple) -> float:
        """What play `i` loses under `commands`, to where its voice is next
        set down."""
        plays = v.plays[ti]
        a = b = before[ti][i]
        loss = 0.0
        for j in range(i, len(plays)):
            want = plays[j].want
            if want is None:
                break
            old, a, _ = v.run(plays[j], a, want)
            new, b, _ = v.run(plays[j], b, commands if j == i else want)
            loss += new - old
            if a == b:
                break
        return loss

    cache: dict = {}
    dropped = 0
    while over() > 0:
        best = None
        for pat, variants in users.items():
            if len(variants) < 2:
                continue
            for mine, where in variants.items():
                key = (pat, mine)
                if key not in cache:
                    moves, loss = [], 0.0
                    for ti, i in where:
                        got = min((cost(ti, i, other), other)
                                  for other in variants if other != mine)
                        loss += got[0]
                        moves.append((ti, i, got[1]))
                    first = any(ti // 3 == first_group for ti, _ in where)
                    cache[key] = ((first, loss), moves)
                if best is None or cache[key][0] < best[0]:
                    best = (cache[key][0], pat, mine, cache[key][1])
        assert best is not None
        _, pat, mine, moves = best
        del users[pat][mine]
        dropped += 1
        stale = {(pat, m) for m in users[pat]} | {(pat, mine)}
        for ti, i, other in moves:
            plays = v.plays[ti]
            plays[i].want = other
            users[pat][other].append((ti, i))
            # The states behind it move to where the voice is next set down,
            # and a play before it that ran on into it sees another width.
            state = before[ti][i]
            for j in range(i, len(plays)):
                if j > i:
                    if before[ti][j] == state:
                        break
                    before[ti][j] = state
                if plays[j].want is None:
                    break
                stale.add((plays[j].pat, plays[j].want))
                state = v.run(plays[j], state, plays[j].want)[1]
            for j in range(i - 1, -1, -1):
                stale.add((plays[j].pat, plays[j].want))
                if v.run(plays[j], before[ti][j], plays[j].want)[2]:
                    break
        for key in stale:
            cache.pop(key, None)
    for ti, plays in v.plays.items():
        for p in plays:
            if p.want is None:
                kept = users.get(p.pat)
                p.want = min(kept, key=lambda c: (-len(kept[c]), c)
                             ) if kept else ()
    return dropped


def lay_running_loops(sid, det, instr_used: int, multiplier: int, plan: tuple,
                      sims: dict, tracks, patterns, row_ticks: List[int],
                      event_rows: Optional[dict], lead: int, limit: int,
                      heard_seconds: float, first_group: int = 0,
                      log=None) -> Optional[tuple]:
    """(entries, starts) with every sweeping record on a running loop, the
    commands written into `patterns` and `tracks`; or None, with neither
    touched, where that cannot be said: a note without a plan, a sweep that
    settles on no triangle, a table too small for one entry a loop."""
    phases, writes = plan
    planned = {(ti, pos, r): ph for ti, pos, rows in writes
               for r, (_, ph) in rows.items()}
    live = {n: s for n, s in sims.items() if n in phases}
    if any(getattr(s, "FIXED_DIRECTION", None) is not None
           for s in live.values()):
        return None
    per_tick = 1 / _tri_call_speed_ratio(multiplier, outer_gate_skip(sid))
    plays = _read_plays(tracks, patterns, planned, live, row_ticks, event_rows,
                        heard_seconds * 50 * multiplier / float(per_tick))
    if plays is None:
        return None
    weight: Dict[int, Counter] = {n: Counter() for n in live}
    notes = [(ti, n) for ti, ps in plays.items() for p in ps for n in p.notes
             if n.num in live]
    for _, n in notes:
        c = None if is_hold(n.phase[1]) else _cycle(live[n.num], n.phase)
        if c is not None:
            weight[n.num][c] += n.ticks
    if not all(weight.values()):
        return None
    sweeps: Dict[tuple, _Sweep] = {}
    of: Dict[int, _Sweep] = {}
    for num, w in weight.items():
        (bottom, top), _ = max(w.items(), key=lambda kv: (kv[1], kv[0]))
        key = (bottom, top, live[num].step, live[num].delay)
        of[num] = sweeps.setdefault(key, _Sweep(*key, Fraction(per_tick)))
        of[num].nums.add(num)
    for ti, n in notes:
        if n.heard:
            of[n.num].voices.setdefault(ti, []).append(n)
    order = [sweeps[k] for k in sorted(sweeps)]
    for sw in order:
        if not sw.voices:
            return None
        sw.set_pace()

    # The records that do not sweep keep their own program, laid first.
    entries: list = [(0x80, 0x00), (0xFF, 0x00)]
    starts = [1] * lead + [0] * (instr_used - lead)
    placed: dict = {}
    fixed: Dict[int, int] = {}
    for i in range(instr_used - lead):
        if i + 1 + lead in of:
            continue
        program, loop = _pulse_program(sid, det, i, True, multiplier)
        key = (tuple(program), loop)
        if key not in placed:
            placed[key] = len(entries) + 1
            entries += list(program) + (
                [(0xFF, placed[key] + loop)] if loop is not None else [])
        starts[i + lead] = placed[key]
        fixed[i + 1 + lead] = ((program[0][0] & 0x0F) << 8) | program[0][1]
    if not _choose(order, _gw_constants.GT_MAX_TABLELEN - len(entries)):
        return None
    index: Dict[tuple, int] = {}
    for sw in order:
        rows, at = _running_loop_rows(sw, sw.keys, len(entries))
        entries += rows
        for k, row in at.items():
            for num in sw.nums:
                index[(num, k)] = row
    dropped = _fit(_Voices(plays, of, fixed), max(0, limit - len(patterns)),
                   first_group)
    commanded = _write(plays, tracks, patterns, index)
    if log:
        heard = sum(n.heard for _, n in notes)
        log(f"Pulse carry.............: {len(live)} sweeping record(s) on "
            f"{len(order)} running loop(s), {sum(len(s.keys) for s in order)} "
            f"entry point(s), {len(entries)} table row(s); of {heard} note(s) "
            f"in the window {heard - commanded} run on and {commanded} are "
            f"set down; {dropped} pattern variant(s) dropped, "
            f"{len(patterns)} pattern(s)")
    return entries, starts


def _write(plays: Dict[int, List[_Play]], tracks, patterns,
           index: Dict[tuple, int]) -> int:
    """Every play's commands into its variant of the pattern: the first variant
    in the pattern's own place, each further one a copy. Returns the
    commanded notes in the window."""
    from ..patterns import CMD_SETPULSEPTR
    made: dict = {}
    source: dict = {}
    count = 0
    for ti in sorted(plays):
        for p in plays[ti]:
            key = (p.pat, p.want)
            if key not in made:
                first = p.pat not in source
                src = source.setdefault(p.pat, list(patterns[p.pat]))
                rows = list(src)
                for r, num, k in p.want:
                    rows[4 * r + 2] = CMD_SETPULSEPTR
                    rows[4 * r + 3] = index[(num, k)]
                if first:
                    patterns[p.pat][:] = rows
                    made[key] = p.pat
                else:
                    made[key] = len(patterns)
                    patterns.append(rows)
            tracks[ti][p.pos] = made[key]
            named = {r for r, _, _ in p.want}
            count += sum(n.heard and n.row in named for n in p.notes)
    return count

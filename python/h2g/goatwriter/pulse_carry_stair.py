"""`pulse_carry` with the player's own staircase, over every lap of the period.

The triangle engine steps a record's width once every `delay` ticks
(`DEC counter,X / BPL`) and stands still on a fetch tick. `pulse_carry`'s
loops say that at the mean rate, and `pulse_phase`'s say it exactly but as a
command on every note, so a later lap needs a copy of every pattern: 5_Title_
Tunes' voices 2 and 3 come round after 11 laps of the song, and the pattern
table holds 3. The orderlist then returns to the first lap's phases at
183.9 s, where the original's sweep has moved on.

Here each sweeping record gets one loop of the table that IS the staircase --
a set row a step, a wait of `delay - 1` calls -- and pulse pointer 0, so the
loop runs on across the notes and across the orderlist's restart. A command
is written only on a note the running loop does not give the original's width
on: the first one after another record. A count that is mid-way there enters
on the step's wait (`stair_rows`). Every other lap's pattern is then the
pattern itself, so the whole period fits the orderlist.

The widths compared are the walk's own, tick by tick
(`pulse_dwell_ticks.walk_group`): the player's loop over the records' widths
and the voices' counts. Nothing is fitted; a position is the one whose width
differs least from those, and one call a tick is the only clock accepted.
"""
from collections import Counter
from typing import Dict, List, NamedTuple, Optional

from . import constants as _gw_constants
from .constants import CMD_TONEPORTA
from .pulse import PulseVoiceCell, _pulse_program, _setrow, _tri_call_speed_ratio, is_hold
from .pulse_carry import _cycle, _Note, _Play, _write
from .pulse_dwell_ticks import walk_group
from .tempo import outer_gate_skip

# The seconds the laid orderlists are read back over for the log's count: the
# ten minutes a sweep is judged on. It chooses nothing.
READ_BACK_SECONDS = 600


class Stair(NamedTuple):
    """One record's triangle: `bottom` up to `bottom + m * step` and back,
    a step every `calls` calls."""
    bottom: int
    m: int
    step: int
    calls: int

    @property
    def length(self) -> int:
        return 2 * self.m * self.calls

    def width(self, s: int) -> int:
        """The width the call at position `s` leaves on the chip."""
        j = (s // self.calls) % (2 * self.m)
        return self.bottom + self.step * (j if j <= self.m else 2 * self.m - j)


def stair_rows(st: Stair, base: int):
    """(rows, {position: 1-based table index}) of the loop, laid after `base`
    rows: a set row a step, then its wait.

    A position inside a wait enters at the wait's row, which sets no width:
    that one call shows what the voice held before, and the next step is on
    time. A lead-in saying it (the set row and a jump) is two rows an entry,
    and 5_Title_Tunes' four further players are appended behind this table:
    with the lead-ins the fourth no longer fitted."""
    rows: list = []
    at: Dict[int, int] = {}
    for j in range(2 * st.m):
        s = j * st.calls
        at[s] = base + len(rows) + 1
        rows.append(_setrow(st.width(s)))
        done = 1
        while done < st.calls:
            run = min(0x7F, st.calls - done)
            row = base + len(rows) + 1
            for k in range(run):
                at[s + done + k] = row
            rows.append((run, 0x00))
            done += run
    rows.append((0xFF, at[0]))
    return rows, at


def _voice_rows(tracks, patterns, walk, ti: int):
    """Per walked row of one voice: (pass, position, pattern row, record,
    whether it starts a note, the width to show on each of its calls).

    Ours shows the original's width a call late: a command set on a note's
    first call is on the chip from the second, which is where our note starts
    sounding (that first call writes the firstwave and runs no table)."""
    live, last = 0, None
    for npass, pos, r, kind, instr, ticks in walk:
        live = instr or live
        note = kind == "note"
        tie = note and patterns[tracks[ti][pos]][4 * r + 2] == CMD_TONEPORTA
        widths = [w for w, _ in ticks]
        yield npass, pos, r, live, note and not tie, [last] + widths[:-1]
        last = widths[-1] if widths else last


def _notes(rows):
    """The rows of one voice split at each note's start:
    [(first row, [(starts a note, [width a call]), ...])]."""
    out: list = []
    for row in rows:
        npass, pos, r, num, starts, widths = row
        if starts or not out or num != out[-1][0][3]:
            out.append((row, []))
        out[-1][1].append((starts, widths))
    return out


def _play(st: Stair, s: int, body, entry: bool = False):
    """(the width distance over one note's rows, the position after it) with
    the next row the table runs at `s`. A note's first call runs no row, and
    where `s` is an `entry` a command has just named inside a wait, neither
    does the call after it write: it shows what the voice held, which no
    choice of `s` changes, so it is not counted."""
    miss = 0
    entry = entry and s % st.calls != 0
    for starts, widths in body:
        for k, w in enumerate(widths):
            if k == 0 and starts:
                continue
            if w is not None and not entry:
                miss += abs(st.width(s) - w)
            entry = False
            s += 1
    return miss, s % st.length


def lay_stair_loops(sid, det, instr_used: int, multiplier: int, plan: tuple,
                    sims: dict, tracks, patterns, row_ticks: List[int],
                    event_rows: Optional[dict], start: list, lead: int,
                    limit: int, log=None) -> Optional[tuple]:
    """(entries, starts) with every sweeping record on its staircase loop, the
    commands written into `patterns` and `tracks`; or None, with neither
    touched, where that cannot be said."""
    from ..patterns import (GT_ORDER_RESTART, _carries_wide_sweep)

    def no(why: str):
        if log:
            log(f"Pulse stair.............: {why}; not laid")

    phases, writes = plan
    live = {n: sims[n] for n in sorted(phases) if n in sims}
    if not live or _tri_call_speed_ratio(multiplier,
                                         outer_gate_skip(sid)) != 1:
        return no("not one play call a tick of the player's")
    if any(getattr(s, "FIXED_DIRECTION", None) is not None
           or getattr(s, "VIB_CARRY", False) for s in sims.values()):
        return no("a record that never turns, or one the vibrato moves")
    stairs: Dict[int, Stair] = {}
    for num, sim in live.items():
        cycles: Counter = Counter()
        for _, _, named in writes:
            for n, ph in named.values():
                if n == num and not is_hold(ph[1]):
                    c = _cycle(sim, ph)
                    if c is not None:
                        cycles[c] += 1
        if not cycles:
            return no(f"instrument {num} settles on no triangle")
        (bottom, top), _ = max(cycles.items(), key=lambda kv: (kv[1], kv[0]))
        stairs[num] = Stair(bottom, (top - bottom) // sim.step, sim.step,
                            max(1, sim.delay))

    walks: Dict[int, list] = {}
    for g in range(len(tracks) // 3):
        ticks = max(1, row_ticks[g])
        longest = max(sum(len(patterns[b]) // 4 for b in
                          tracks[3 * g + x][:tracks[3 * g + x].index(
                              GT_ORDER_RESTART)] if b < len(patterns))
                      for x in range(3))
        rows = max(longest, READ_BACK_SECONDS * 50 // ticks)
        walked = walk_group(g, tracks, patterns, sims, ticks, start[g],
                            event_rows, rows)
        for x in range(3):
            walks[3 * g + x] = list(_voice_rows(tracks, patterns,
                                                walked[x], 3 * g + x))

    # The first pass through each orderlist decides the commands: every
    # position is in it, and a later pass replays them.
    plays: Dict[int, List[_Play]] = {}
    keys: Dict[int, set] = {n: set() for n in live}
    unsaid = 0
    for ti, walk in walks.items():
        state: Optional[tuple] = None              # (record, position)
        here: Dict[int, _Play] = {}
        for (first, body) in _notes([w for w in walk if w[0] == 0]):
            _, pos, r, num, starts, _ = first
            play = here.get(pos)
            if play is None:
                play = here[pos] = _Play(ti, pos, tracks[ti][pos], True)
                play.want = ()
                plays.setdefault(ti, []).append(play)
            st = stairs.get(num)
            if st is None:
                state = None
                continue
            running = None
            if state is not None and state[0] == num:
                miss, after = _play(st, state[1], body)
                running = (miss, after)
            if running is None or running[0]:
                pat = patterns[play.pat]
                if (starts and pat[4 * r + 2] == 0
                        and not _carries_wide_sweep(pat, r)):
                    miss, _, s = min((_play(st, s, body, True)[0],
                                      s % st.calls != 0, s)
                                     for s in range(st.length))
                    if running is None or miss < running[0]:
                        note = _Note(num, r, None, False, True, True)
                        play.notes.append(note)
                        play.want += ((r, num, s),)
                        keys[num].add(s)
                        running = (miss, _play(st, s, body, True)[1])
                elif running is None:
                    unsaid += 1
            state = None if running is None else (num, running[1])
        for play in plays.get(ti, []):
            play.pat = tracks[ti][play.pos]

    variants = {(p.pat, p.want) for ps in plays.values() for p in ps}
    extra = len(variants) - len({pat for pat, _ in variants})
    if len(patterns) + extra > limit:
        return no(f"{extra} pattern variant(s) do not fit")

    # The records that do not sweep keep their own program, laid first. A
    # record no pattern names lays none: the loops and the further players of
    # a compilation need the rows (as `dead_blocks` frees their wavetable).
    named = {patterns[b][4 * r + 1] for t in tracks for b in t
             if b < len(patterns) for r in range(len(patterns[b]) // 4)}
    entries: list = [(0x80, 0x00), (0xFF, 0x00)]
    starts_out = [1] * lead + [0] * (instr_used - lead)
    placed: dict = {}
    for i in range(instr_used - lead):
        if i + 1 + lead in stairs or i + 1 + lead not in named:
            continue
        program, loop = _pulse_program(sid, det, i, True, multiplier)
        key = (tuple(program), loop)
        if key not in placed:
            placed[key] = len(entries) + 1
            entries += list(program) + (
                [(0xFF, placed[key] + loop)] if loop is not None else [])
        starts_out[i + lead] = placed[key]
    index: Dict[tuple, int] = {}
    shared: Dict[Stair, set] = {}
    for num, st in stairs.items():
        shared.setdefault(st, set()).add(num)
    for st in sorted(shared):
        rows, at = stair_rows(st, len(entries))
        entries += rows
        for num in shared[st]:
            for s in keys[num]:
                index[(num, s)] = at[s]
    if len(entries) > _gw_constants.GT_MAX_TABLELEN:
        return no(f"{len(entries)} table rows")

    # Read the orderlists back against the walk, every pass of them.
    wants = {(p.ti, p.pos): {r: (n, s) for r, n, s in p.want}
             for ps in plays.values() for p in ps}
    said = heard = 0
    for ti, walk in walks.items():
        state, entry = None, False
        for npass, pos, r, num, starts, widths in walk:
            st = stairs.get(num)
            named = wants.get((ti, pos), {}).get(r) if starts else None
            if st is None:
                state = None
                continue
            if named is not None:
                state = named
                entry = named[1] % stairs[named[0]].calls != 0
            elif state is not None and state[0] != num:
                state = None
            for k, w in enumerate(widths):
                # no row runs on a note's first call: nothing to judge
                if w is None or (k == 0 and starts):
                    continue
                heard += 1
                if state is not None:
                    said += not entry and st.width(state[1]) == w
                    entry = False
                    state = (num, (state[1] + 1) % st.length)

    count = _write(plays, tracks, patterns, index)
    if log:
        log(f"Pulse stair.............: {len(stairs)} sweeping record(s) on "
            f"{len(shared)} staircase loop(s), {len(entries)} table row(s), "
            f"{count} note(s) set down, {extra} pattern variant(s), "
            f"{unsaid} note(s) with no column for theirs; the original's "
            f"width (a call late) on {said} of {heard} calls in "
            f"{READ_BACK_SECONDS} s")
    return entries, starts_out

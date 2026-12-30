"""The outer gate's passing calls, on our call grid (`arp_gate_lattice`).

The player's effects step once a PASSING call. Behind an entered outer gate of
reload `O` at `-S m` a passing call is `m * (O + 1) / O` of ours. Where that is
not whole (Thrust: 3 * 10 / 9) the steps are 3, 3, 4, 3, 3, 4 ... calls, and
WHICH one is the long one is counted from the note's fetch:
`vibrato_phase.entry_grid`, whose tick `n` is passing call `n` of the note.
Where a row is a whole number of calls (Thrust 3 passes, 10 calls) that one
grid lands every step in the original's own frame, whatever the gate's place at
the fetch.

The nibble arpeggio's halves were spread the same way but counted from the
first half the LOOP plays, after the attack's step and the first run, so the
long half came two steps late (Thrust's noise drum `$0F0A`: `6 9 12 16 19 22`
against the player's `6 10 13 16 20 23`), one or two frames of every ten on
the wrong note. The noise tick is counted on the same grid: passes 1 .. F - 1
of the first row, which end at tick `F`, not at `F * m`. So is a rise (bit $02)
whose first step falls inside the note's first row, which a pattern row can say
only a row late (`first_rises`).
"""
from collections import Counter
from typing import Dict, List, Optional, Tuple

from .constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_MAX_TABLELEN, GT_WAVE_FIRST_CMD,
                        GT_WAVE_JUMP, GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE)
from .held_stair import fit_program, lay_out, unwind

_LONG = 1 << 20              # calls: no pattern command moves the pitch


def pass_grid(sid, det, multiplier: int, row_calls):
    """The `TickGrid` of the start subtune's passing calls where they are no
    whole number of ours and `row_calls` is its row, else None."""
    from ..vibrato_phase import _entry_clock, entry_grid
    if not getattr(det, "arp_gate_lattice", False) or not row_calls:
        return None
    clock = _entry_clock(sid, max(1, getattr(sid, "start_song", 1)) - 1)
    grid = entry_grid(clock, max(1, multiplier)) if clock is not None else None
    if grid is None or grid.period == 1 or grid.span != row_calls:
        return None
    return grid


def arp_halves(grid, steps: int, mask: int) -> Tuple[int, tuple]:
    """`(first run's calls, halves)`: the arpeggio's first run is passes
    1 .. `steps`, and each half after it `mask` passes, up to the shortest even
    count of them that is whole rows."""
    count = 2
    while count * mask % grid.period:
        count += 2
    marks = [grid.at(1 + steps + k * mask) for k in range(count + 1)]
    return (marks[0] - grid.at(1),
            tuple(b - a for a, b in zip(marks, marks[1:])))


def tick_on_grid(grid, multiplier: int, frames: int) -> int:
    """The calls a noise tick of `frames` passes lasts beyond `frames` whole
    frames: it runs from pass 1 to pass `1 + frames` (0 off the grid)."""
    if grid is None:
        return 0
    return (grid.at(1 + frames) - grid.at(1) - frames * max(1, multiplier))


# --- the programs the layout had no room for ----------------------------------

NAME_OF_RECORD = 2          # an instrument's name opens with its record + 2


def note_program(det, record: int, got, full) -> None:
    """Keep 0-based `record`'s whole program in its fewest rows, `(rows, back)`,
    and whether the layout's budget (`got`) cut it down. Its note rows are said
    again where they repeat and that is shorter: a loop that may begin on such
    a row is one row shorter (Thrust's record 5: 8, not 9)."""
    if isinstance(got, int) or isinstance(full, int) or full is None:
        return
    kept = getattr(det, "lattice_programs", None)
    if kept is None:
        kept = det.lattice_programs = {}
    said = unwind(list(zip(*full)), 1)
    if said is None:
        kept.pop(record, None)
        return
    rows, back = min((fit_program(*said, None, quiet) for quiet in (0, _LONG)),
                     key=lambda x: (len(x[0]), x[1] or 0))
    kept[record] = (len(full[0]) > len(got[0]), tuple(rows), back)


def _length(wtbl, at: int) -> int:
    """The rows of the program that starts at `at`, its jump with them."""
    n = 1
    while wtbl[at + n - 2][0] != GT_WAVE_JUMP:
        n += 1
    return n


def _laid(wtbl, rows, back: Optional[int]) -> list:
    """The rows to add behind `wtbl` for the program `(rows, back)`. Records of
    one interval run one loop, wherever each of them enters it: a jump row
    takes no call."""
    if back is None:
        return list(rows) + [(GT_WAVE_JUMP, 0)]
    front, body = list(rows[:back]), list(rows[back:])
    for j, (left, to) in enumerate(wtbl):
        if front and left == GT_WAVE_JUMP and to and j + 1 - to == len(body):
            loop = wtbl[to - 1:j]
            for k in range(len(body)):
                if loop[k:] + loop[:k] == body:
                    return front + [(GT_WAVE_JUMP, to + k)]
    return front + body + [(GT_WAVE_JUMP, len(wtbl) + 1 + back)]


def share_loops(wtbl, pointers: List[int]) -> Tuple[list, Dict[int, int]]:
    """`(rows, {pointer: its row now})` with every loop that is another one
    begun elsewhere played there: what fell into it jumps instead. The rows
    left over stay where they are, for `share_programs` to collect."""
    rows = list(wtbl)
    loops: List[Tuple[int, list]] = []
    to: Dict[int, int] = {}
    for j, (left, first) in enumerate(wtbl):
        if left != GT_WAVE_JUMP or not 0 < first <= j:
            continue
        body = wtbl[first - 1:j]
        if any(row[0] == GT_WAVE_JUMP for row in body):
            continue
        n = len(body)
        twin = next(((at, k) for at, other in loops if len(other) == n
                     for k in range(n) if other[k:] + other[:k] == body), None)
        if twin is None:
            loops.append((first, body))
            continue
        for i in range(n):
            to[first + i] = twin[0] + (twin[1] + i) % n
        rows[first - 1] = (GT_WAVE_JUMP, to[first])
    rows = [(left, to.get(right, right) if left == GT_WAVE_JUMP else right)
            for left, right in rows]
    return rows, {p: to.get(p, p) for p in pointers}


def widen_programs(blob: bytes, det) -> bytes:
    """`blob` with the programs `note_program` kept in place of the ones the
    layout cut, as many as the table has rows for, and then of the others
    where that is shorter: called where the finished song's programs have just
    been said in fewer rows. A record is known by the number its name opens
    with; a program that a record without one of the same rows shares stays.
    The shortest way into a loop is laid first, for the rest to jump into."""
    from ..vibrato_phase import _NAME_AT, _WAVE_AT, share_programs
    from .pulse_resync import _rs_read
    kept = getattr(det, "lattice_programs", None)
    song = _rs_read(blob)
    if not kept or song is None:
        return blob
    drums_own = getattr(det, "drums_own", False)
    users: Dict[int, List[int]] = {}
    progs: Dict[int, set] = {}
    for k, rec in enumerate(song.records):
        try:
            number = int(bytes(rec[_NAME_AT:_NAME_AT + 2]), 16)
        except ValueError:
            number = 0
        if rec[_WAVE_AT]:
            users.setdefault(rec[_WAVE_AT], []).append(k)
            progs.setdefault(rec[_WAVE_AT], set()).add(
                kept.get(number - NAME_OF_RECORD))
    jobs = []
    for ptr, said in progs.items():
        prog = next(iter(said))
        if len(said) == 1 and prog is not None:
            cut, rows, back = prog
            jobs.append((not cut, len(rows) if back is None else back, ptr,
                         rows, back))
    out = blob
    for spare, _front, ptr, rows, back in sorted(jobs):
        song = _rs_read(out)
        wtbl = song.tables[0]
        more = _laid(wtbl, rows, back)
        mine = users[ptr]
        if (len(wtbl) + len(more) > GT_MAX_TABLELEN
                or spare and len(more) >= _length(
                    wtbl, song.records[mine[0]][_WAVE_AT])):
            continue
        for k in mine:
            song.records[k][_WAVE_AT] = len(wtbl) + 1
        song.tables[0] = wtbl + more
        out = share_programs(song.blob(), drums_own)
    song = _rs_read(out)
    at = [(body, r + 3) for body in song.patterns
          for r in range(0, len(body), 4) if body[r + 2] == CMD_SETWAVEPTR]
    at += [(rec, _WAVE_AT) for rec in song.records]
    song.tables[0], to = share_loops(song.tables[0],
                                     [cells[i] for cells, i in at])
    for cells, i in at:
        cells[i] = to[cells[i]]
    return share_programs(song.blob(), drums_own)


# --- a rise that steps inside the note's first row ----------------------------

def first_rises(blob: bytes, sid, det, multiplier: int, log=None) -> bytes:
    """`blob` with each rising note's first step on the pass the player takes
    it, where that is inside the note's first row.

    The rise (`rise_stair`: `LDA counter / AND #$03 / BNE / INC note,X`) steps
    on passes a pattern row cannot stand on: Thrust's record 4 steps on pass 2
    of its three-pass row on 494 of its 573 notes and on pass 4 on the others,
    and the tie that says it is on the second row for both. The program most of
    a record's notes want is the record's own, and `CMD_SETWAVEPTR` on the note
    starts the other one; the tie behind it then says the pitch that sounds."""
    from .. import unison_vibrato as _uv
    from ..instrument_drop import _layout
    from ..vibrato_phase import _NAME_AT, _WAVE_AT, _entry_clock, entry_grid
    from .arpeggio import fixed_arp_first_fetch
    from .drum_pre_onset import drum_record_index
    from .pulse_resync import _rs_read
    from .rise_stair import rise_block, rise_counter_base
    block = rise_block(sid, det)
    song = _rs_read(blob)
    if block is None or song is None or not det.rise_tie_records:
        return blob
    base, first = rise_counter_base(sid, block), fixed_arp_first_fetch(sid, det)
    sub = max(1, getattr(sid, "start_song", 1)) - 1
    clock = _entry_clock(sid, sub)
    grid = entry_grid(clock, max(1, multiplier)) if clock is not None else None
    if (base is None or first is None or grid is None
            or len(song.tracks) != 3):
        return blob
    wtbl = song.tables[0]
    waves = {}                      # instrument -> {call: waveform from it}
    for k, rec in enumerate(song.records, 1):
        got = (unwind(wtbl, rec[_WAVE_AT]) if rec[_WAVE_AT]
               and drum_record_index(bytes(rec[_NAME_AT:]))
               in det.rise_tie_records else None)
        if got is not None and got[1] is None and all(
                left < GT_WAVE_FIRST_CMD and right in (0x00, GT_WAVE_NO_NOTE)
                for left, right in got[0]):
            said, t = {}, 0
            for left, _right in got[0]:
                if left > GT_WAVE_LAST_DELAY and left != said.get(
                        max(said, default=0)):
                    said[t] = left
                t += left + 1 if left <= GT_WAVE_LAST_DELAY else 1
            if 0 in said:
                waves[k] = said
    pats = _layout(blob)[3]
    asks: Dict[Tuple[int, int, int], set] = {}   # (pattern, row, instrument)
    plays: Counter = Counter()
    for order in song.tracks:
        lap = [(p, trans, rows) for _i, p, repeat, trans, rows
               in _uv._rows(order, pats, blob) for _ in range(repeat)]
        lane = [(p, r, row, song.patterns[p][4 * r + 3])
                for p, _t, rows in lap for r, row in enumerate(rows)]
        lane, live = lane + lane, 0
        for a, (p, r, (note, instr, own), _ptr) in enumerate(lane[:-1]):
            live = instr or live
            if (live not in waves or own == CMD_TONEPORTA
                    or not GT_FIRST_NOTE <= note <= GT_LAST_NOTE):
                continue
            tied, _i, cmd = lane[a + 1][2]
            if cmd != CMD_TONEPORTA or lane[a + 1][3] or tied != note + 1:
                continue
            step = -(base + first + a * clock.frames) % (block.mask + 1)
            step = step or block.mask + 1
            step = step if step < clock.frames else 0
            asks.setdefault((p, r, live), set()).add(step)
            plays[live, step] += 1
    laid: Dict[tuple, int] = {}

    def program(k: int, step: int) -> int:
        if not step and len(waves[k]) == 1:
            return song.records[k - 1][_WAVE_AT]
        if not step:
            # The few notes that do not want it do without the noise tick too,
            # for the rows a second program of it would take.
            if (k, 0) not in laid:
                laid[k, 0] = len(wtbl) + 1
                wtbl.extend([(waves[k][0], 0x00), (GT_WAVE_JUMP, 0)])
            return laid[k, 0]
        key = (tuple(sorted(waves[k].items())), step)
        if key not in laid:
            events = {t: (left, 0x00 if not t else GT_WAVE_NO_NOTE)
                      for t, left in waves[k].items()}
            at = grid.at(step)
            events[at] = (waves[k][max(t for t in waves[k] if t <= at)],
                          block.step & 0x7F)
            laid[key] = len(wtbl) + 1
            wtbl.extend(lay_out(events, max(events) + 1)
                        + [(GT_WAVE_JUMP, 0)])
        return laid[key]

    said, moved = 0, {}
    for k in waves:
        cells = {(p, r): next(iter(want)) if len(want) == 1 else 0
                 for (p, r, live), want in asks.items() if live == k}
        steps = {step: n for (live, step), n in plays.items() if live == k}
        most = max(steps, key=lambda s: (steps[s], s), default=0)
        other = {at: want for at, want in cells.items() if want != most}
        if not most or any(song.patterns[p][4 * r + 2] for p, r in other):
            continue
        for (p, r), want in other.items():
            song.patterns[p][4 * r + 2:4 * r + 4] = [CMD_SETWAVEPTR,
                                                     program(k, want)]
        moved[k] = program(k, most)
        said += steps[most]
    for k, at in moved.items():
        song.records[k - 1][_WAVE_AT] = at
    if not moved or len(wtbl) > GT_MAX_TABLELEN:
        return blob
    if log:
        log(f"Rise's first step.......: {said} note(s) of instrument(s) "
            f"{sorted(moved)} step inside their first row, two laps")
    return song.blob()

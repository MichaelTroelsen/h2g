"""The player's rows as frames, not as an average.

A player with a counter above its speed gate (`_find_outer_gate`) reaches its
next row after a whole number of frames that varies: two work calls a row
under a skip of one call in four is 8/3 frames, played 3, 3, 2. A converted
row is `frames * multiplier` calls at one tempo, so the mean is right and every
event inside the three rows lands a third of a frame off.

`gate_rows` runs the player's own counters from the values its init leaves and
returns the frames each row lasts. `schedule_rows` writes them into the
finished song as CMD_SETTEMPO where the length changes, and puts the player's
gate-off where the player puts it: a KEYOFF on the last row of a note (the
tick on which the note's length counter reaches zero). A KEYOFF is fetched
`gatetimer` calls before its row (gplay.c, GETNEWNOTES), so the row ends a
released note and the gatetimer is only a lead on top of it: the records of a
scheduled subtune take the smallest the format has, one call, on a record of
their own where an unscheduled subtune plays them too.

**The gate is off for exactly the note's last row** (`timer`). The player
clears it when the note's length counter reaches zero, at the start of that
row, and the next note opens it at the next row's start, so the gap is that
row's length: 3 frames after a row of 3, 2 after a row of 2. A KEYOFF is two
calls more than that (its fetch call, and the note-init call the gate-off
firstwave spends). Both players take the gatetimer from the instrument COLUMN
on every tick 0 (player.s `mt_nonewpatt`, gplay.c TICK0), so a rest row that
names another record changes the gatetimer, and under an empty command the
vibrato parameter. The note's own record holds the shortest row's gatetimer,
`row - 1`, and a longer last row names one shared record that holds its own;
the row after it names the note's record again, before a shorter row could
stall on it.

**An empty command is not always free** (`_speaking_blanks`): it puts the
voice back on its instrument's vibrato, which is what ends a tie. A tempo is
said on a voice that has nothing to end, the last row of a vibrating note keeps
its effect under the gatetimer's record (`_hold_vibrato`), and a tie's vibrato
delay is what the player's gate has left (`_tie_delays`).

With `timer`, a row whose three command cells are all taken keeps the tempo in
force and the next row that can say one takes the difference back
(`_tempos_with_debt`; Food_Feud row 112, Saboteur_II row 4704). A song whose
second pass would start on another row of the gate's cycle is left alone: the
player's two counters run on through its loop and our orderlists cannot
(Thundercats 4672 rows, Dragons_Lair_Part_II 1144, under a cycle of three).

A row's length is written into a copy of its pattern. Where the copies pass the
patterns a song holds, the patterns are cut anew (`_fold_plays`): the table is
full of short patterns, not of rows (ACE_II, 251 patterns in the bytes of 90).

**What was timed from the row's old length is timed again.** A row that makes
up a debt is longer than the player's, so its gatetimer is the player's own row
(`_player_gaps`; Go_Go_Dash plays 53 rows of 16 calls at 20 and was silent a
frame early on 118 last rows). `pre_note_hr`'s wavetable program waits from the
start of its row, so its delay moves by what the row's length moved
(`_retimed_hr`; Go_Go_Dash's pair, written for rows of 15 calls, landed 3 calls
late on rows of 12 and 5 calls early on rows of 20).
"""
from __future__ import annotations

import re
from collections import Counter
from typing import (AbstractSet, Callable, Dict, List, Optional, Sequence,
                    Tuple)

from ..sidfile import SidFile
from .constants import (CMD_FUNKTEMPO, CMD_SETTEMPO, CMD_SETWAVEPTR,
                        CMD_TONEPORTA, CMD_VIBRATO, GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE, GT_REST,
                        GT_TEMPO_INSTRUMENT, HEADER_LEN, OUTER_GATE,
                        OUTER_GATE_RTS, PACKED_PATTERN_LIMIT, SPEED_GATE,
                        _SONG_MAX_PATTERNS)
from .pre_note_hr import WAVE_CMD_SETAD, WAVE_CMD_SETSR, delay_rows
from .pulse import packed_pattern_size, pattern_rows
from .row_gatetimer import _rg_lane, _RgSong
from .tempo import SongSpeeds, outer_gate_match

# Rows longer than a CMD_SETTEMPO below the channel-only flag ($80) can say.
_ROW_MAX_CALLS = 0x7F
# gplay.c:494: a command value of 2 plays as 3 calls.
_ROW_MIN_CALLS = 3
# How many play calls the counters are run for before a schedule is refused.
_ROW_CALL_CAP = 1 << 20
# The vibrato parameter's place in an instrument record, its delay behind it
# (readme.txt, 6.1.3).
_VIBRATO_AT = 5
# Where the plays want more patterns than a song holds, or an orderlist more
# entries, cut the patterns anew (`_fold_plays`). False declines the song.
FOLD_FOR_ROOM = True
# The gate lead beside a KEYOFF row: the least a gatetimer can say.
_ROW_GATETIMER = 1


def gate_rows(sid: SidFile, speeds: Optional[SongSpeeds], subtune: int,
              count: int) -> Optional[List[int]]:
    """Frames each of the first `count` rows lasts, or None where the player's
    two counters or its new-row test are not read.

    The counters, per play call (Kings_of_the_Beach `$90C6`):

        DEC outer / BPL work / LDA #O / STA outer / JMP voices   (or RTS)
        work: DEC count / BPL voices / LDA reload / STA count
        voices: LDA outer / BEQ effects / LDA count / CMP reload / BNE effects

    A row starts on the call the voices' test passes. Where the gate jumps
    past the counter the test needs both halves: the call that reloads the
    outer counter leaves `count` as it was, and the `BEQ` keeps the call
    before it from taking the row. Where the gate returns instead (`RTS`) a
    skipped call runs no voice and the test is `count == reload` alone.
    """
    from .arpeggio import _init_cells       # arpeggio imports tempo's readers
    if speeds is None or not speeds.skip_for(subtune):
        return None
    # The number the init is given for this song, where it is another
    # (`SongSpeeds.song_of`, Dragons_Lair_Part_II's subtune 0 is song 9).
    if speeds.song_of and subtune not in speeds.song_of:
        return None
    asked = speeds.song_of.index(subtune) if speeds.song_of else subtune
    gate = outer_gate_match(sid)
    if gate is None or gate.re not in (OUTER_GATE, OUTER_GATE_RTS):
        return None
    inner = SPEED_GATE.match(sid.data, gate.end())
    if inner is None or inner.group(1) != inner.group(3):
        return None
    jumps = gate.re is OUTER_GATE
    outer, count_cell, reload_cell = (gate.group(1), inner.group(1),
                                      inner.group(2))
    new_row = re.escape(b"\xad" + count_cell + b"\xcd" + reload_cell + b"\xd0")
    if jumps:
        new_row = re.escape(b"\xad" + outer + b"\xf0") + b"." + new_row
    if re.search(new_row, sid.data, re.DOTALL) is None:
        return None
    ran = (_init_cells(sid, asked)
           or _init_cells(sid, asked, stack_ops=True, extra_ops=True,
                          bit_ops=True))
    if ran is None:
        return None
    _writes, read = ran

    def word(b: bytes) -> int:
        return b[0] | b[1] << 8

    try:
        o = read(word(outer))
        skip = read(sid.to_address(gate.start() + 6))
        c = read(word(count_cell))
        reload_ = read(word(reload_cell))
    except LookupError:
        return None
    # The counters this reading is of must be the ones the tempo was read from.
    if (skip != speeds.skip_for(subtune)
            or reload_ + 1 != speeds.frames_for(subtune)
            or skip > 0x7F or reload_ > 0x7F):
        return None
    starts: List[int] = []
    call = 0
    while len(starts) <= count and call < _ROW_CALL_CAP:
        call += 1
        o = (o - 1) & 0xFF
        if o & 0x80:
            o = skip
            if not jumps:
                continue
        else:
            c = (c - 1) & 0xFF
            if c & 0x80:
                c = reload_
        if c == reload_ and (not jumps or o):
            starts.append(call)
    if len(starts) <= count:
        return None
    return [b - a for a, b in zip(starts, starts[1:])]


def _sched_orders(blob: bytes) -> List[Tuple[int, bytes]]:
    pos = HEADER_LEN + 1
    out: List[Tuple[int, bytes]] = []
    for _ in range(blob[HEADER_LEN] * 3):
        n = blob[pos]
        out.append((pos + 1, bytes(blob[pos + 1:pos + n + 2])))
        pos += n + 2
    return out


def _sched_written_out(order: bytes) -> bytes:
    """An orderlist with each repeat written out, so that every play of a
    pattern is a position of its own; the restart follows."""
    end = order.index(0xFF) if 0xFF in order else len(order)
    restart = order[end + 1] if end + 1 < len(order) else 0
    new: List[int] = []
    moved: Dict[int, int] = {}
    repeat = 1
    for i, b in enumerate(order[:end]):
        moved[i] = len(new)
        if 0xD0 <= b < 0xE0:
            repeat = b - 0xD0 + 1
        elif b < 0xD0:
            new += [b] * repeat
            repeat = 1
        else:
            new.append(b)
    at = min(moved.get(restart, restart), 0xFE)
    return bytes(new) + bytes((0xFF, at))


def _expanded(order: bytes, offset: int, pieces_of: Dict[int, List[int]]
              ) -> Tuple[int, bytes]:
    """An unscheduled orderlist as it was written where none of its patterns
    was cut, else the unrolled one the cuts are keyed by."""
    plain = _sched_written_out(order)
    end = plain.index(0xFF)
    cut = any(len(pieces_of.get(offset + i, [0])) > 1 for i in range(end))
    kept = {pieces_of[offset + i][0] == b for i, b in enumerate(plain[:end])
            if offset + i in pieces_of}
    if cut or False in kept:
        return offset, plain
    return -(1 << 20), order


class _Declined(Exception):
    """A subtune this pass cannot schedule, and why."""


def _plan_subtune(bodies: List[bytes], group: List[Tuple[int, bytes]],
                  frames: Callable[[int], Optional[List[int]]],
                  multiplier: int, release: bool, timer: bool = False,
                  vibrato: Sequence[Tuple[int, int]] = (),
                  onset_of: Optional[Callable[[int, int, int], int]] = None):
    """`({(order offset, row): tempo}, {(order offset, row)} KEYOFFs, calls,
    {(order offset, row): instrument column}, {(order offset, row): (record,
    vibrato delay, calls of a gatetimer's row or 0)})` for one subtune's first
    pass through its orderlists: the last are clones to name there.
    With `timer` there are no KEYOFFs, and a column of `-n` asks for the
    record that holds the gatetimer of an `n`-call row. `vibrato` is each
    record's vibrato parameter and delay, from number 1, and `onset_of` the
    call of a tie the player's own gate lets its vibrato start on
    (`tie_vibrato.tie_onset`)."""
    lanes = _sched_lanes(group, bodies)

    def cell(at) -> bytes:
        entry, p, r = at
        return bodies[p][r * 4:r * 4 + 4]

    # The music ends at the last note: past it lies the silent park, which the
    # other subtunes share.
    end = 0
    for lane in lanes:
        for i, at in enumerate(lane):
            if GT_FIRST_NOTE <= cell(at)[0] <= GT_LAST_NOTE:
                end = max(end, i + 1)
    if not end:
        raise _Declined("no note")
    values = {tuple(cell(at)[2:]) for lane in lanes for at in lane[:end]
              if cell(at)[2] in (CMD_SETTEMPO, CMD_FUNKTEMPO)}
    if len(values) != 1 or next(iter(values))[0] != CMD_SETTEMPO:
        raise _Declined("not one tempo")
    base = next(iter(values))[1]
    lap = max(map(len, lanes))
    rows = frames(lap)
    if rows is None:
        raise _Declined("the player's counters are not read")
    calls = [f * multiplier for f in rows[:lap]]
    if len(set(calls)) < 2:
        raise _Declined("every row the same length")
    if min(calls) < _ROW_MIN_CALLS or max(calls) > _ROW_MAX_CALLS:
        raise _Declined("a row no tempo can say")
    if abs(sum(calls) / len(calls) - base) >= 1:
        raise _Declined(f"its rows are not the {base} calls the song is written at")

    # A cell can carry a tempo only where every visit of it wants that one: a
    # voice looping inside the pass plays its rows at other rows of the song.
    visits: Dict[Tuple[int, int], set] = {}
    for lane in lanes:
        for i, at in enumerate(lane):
            visits.setdefault((at[0], at[2]), set()).add(calls[i])
    tempos: Dict[Tuple[int, int], Optional[int]] = {}
    for lane in lanes:
        for at in lane:
            key = (at[0], at[2])
            if cell(at)[2] == CMD_SETTEMPO:
                # None: the standing command goes.
                tempos[key] = (next(iter(visits[key]))
                               if len(visits[key]) == 1 else None)
    if timer:
        again = _sched_loops_out_of_step(group, lanes, bodies, lap, frames)
        if again:
            raise _Declined("its second pass starts elsewhere in the gate's "
                            "cycle")
        speaks = _speaking_blanks(group, bodies, lap, vibrato)
        own = calls
        tempos, calls = _tempos_with_debt(lanes, cell, calls, visits, end,
                                          speaks)
        in_force = _records_in_force(group, bodies, lap)
        columns = _timer_columns(lanes, cell, calls, in_force,
                                 _player_gaps(own, calls))
        clones = _hold_vibrato(lanes, cell, calls, vibrato, columns, speaks,
                               in_force, tempos)
        clones.update(_tie_delays(lanes, cell, calls, vibrato, tempos, columns,
                                  in_force, onset_of))
        return tempos, set(), calls, columns, clones
    current = None
    # Past the last note the park still keeps the player's time, as far as a
    # row has a cell to say it in.
    for i in range(lap):
        here = [lane[i] for lane in lanes if i < len(lane)]
        standing = None
        for at in here:                 # in voice order: the last one wins
            standing = tempos.get((at[0], at[2]), standing) or standing
        if standing is not None:
            current = standing
        if current != calls[i]:
            free = next((at for at in here
                         if (cell(at)[2:] == b"\0\0"
                             or cell(at)[2] == CMD_SETTEMPO)
                         and visits[at[0], at[2]] == {calls[i]}), None)
            if free is None:
                if i >= end:
                    continue
                raise _Declined(f"row {i} has no free command cell")
            tempos[free[0], free[2]] = calls[i]
            current = calls[i]

    keyoffs: Dict[Tuple[int, int], bool] = {}
    if release:
        for lane in lanes:
            # The whole first pass: the last note's last row lies past the
            # last note-on, where the silent park begins.
            for at, nxt in zip(lane, lane[1:]):
                note, named = cell(at)[:2]
                following, _ins, cmd, _data = cell(nxt)
                ends = (following == GT_KEYOFF
                        or (GT_FIRST_NOTE <= following <= GT_LAST_NOTE
                            and cmd != CMD_TONEPORTA))
                key = (at[0], at[2])
                want = bool(ends and note == GT_REST and not named)
                # Every visit of a row has to agree.
                keyoffs[key] = keyoffs.get(key, want) and want
    return tempos, {k for k, v in keyoffs.items() if v}, calls, {}, {}


def _sched_lanes(group: List[Tuple[int, bytes]], bodies: List[bytes]):
    """The three voices' `(entry, pattern, row)` over the longest one's pass."""
    laps = [_rg_lane(o, b, bodies, 1 << 16)[1] for o, b in group]
    return [_rg_lane(o, b, bodies, max(laps))[0] for o, b in group]


def _player_gaps(own: Sequence[int], played: Sequence[int]) -> List[int]:
    """The calls before each next row on which the player's gate falls, where
    `own` are its rows and `played` ours. The gate falls as the player's row
    starts; a row of ours that pays back a debt ends on the player's call, so
    the last `own` calls of it are the gap, never more than the row."""
    out: List[int] = []
    late = 0
    for want, got in zip(own, played):
        late += got - want
        out.append(min(got, want + late))
    return out


def _hr_delay(wtbl: Sequence[Tuple[int, int]], ptr: int,
              pair: Tuple[int, int]) -> Optional[int]:
    """The calls `pre_note_hr`'s program at 1-based row `ptr` waits before it
    writes `pair`, or None where the program there is another."""
    waited, i = 0, ptr - 1
    while 0 <= i < len(wtbl) and wtbl[i][0] <= 0x0F and wtbl[i][1] == 0x80:
        waited += wtbl[i][0] + 1
        i += 1
    tail = [(WAVE_CMD_SETSR, pair[1]), (WAVE_CMD_SETAD, pair[0]), (0xFF, 0)]
    return waited if waited and list(wtbl[i:i + 3]) == tail else None


def _retimed_hr(lanes, cell, calls: Sequence[int], base: int,
                wtbl: Sequence[Tuple[int, int]], pair: Tuple[int, int]
                ) -> Dict[Tuple[int, int], int]:
    """`{(order offset, row): the delay}` of the pre-note programs on rows of
    another length than the `base` they were written for: `pre_note_hr` counts
    from the row's start to a lead before the next note, so the delay moves by
    what the row's length moved (one call at least, the least a delay says)."""
    lengths: Dict[Tuple[int, int], set] = {}
    delays: Dict[Tuple[int, int], int] = {}
    for lane in lanes:
        for i, at in enumerate(lane):
            _note, _ins, cmd, data = cell(at)
            waited = (_hr_delay(wtbl, data, pair)
                      if cmd == CMD_SETWAVEPTR else None)
            if waited is None:
                continue
            key = (at[0], at[2])
            delays[key] = waited
            lengths.setdefault(key, set()).add(calls[i])
    out: Dict[Tuple[int, int], int] = {}
    for key, seen in lengths.items():
        n = next(iter(seen))
        if len(seen) == 1 and n != base:
            out[key] = max(1, delays[key] + n - base)
    return out


def _sched_loops_out_of_step(group: List[Tuple[int, bytes]], lanes,
                             bodies: List[bytes], lap: int,
                             frames: Callable[[int], Optional[List[int]]]
                             ) -> bool:
    """Whether the song plays on past its first pass and the player's counters,
    which run through, give the second pass other rows than the first."""
    loops = any(GT_FIRST_NOTE <= bodies[p][r * 4] <= GT_LAST_NOTE
                for (o, b) in group
                for _e, p, r in _rg_lane(o, b, bodies, 2 * lap)[0][lap:])
    twice = frames(2 * lap)
    return loops and (twice is None or twice[lap:] != twice[:lap])


def _vibrato_of(vibrato: Sequence[Tuple[int, int]], ins: int) -> int:
    return vibrato[ins - 1][0] if 0 < ins <= len(vibrato) else 0


def _speaking_blanks(group: List[Tuple[int, bytes]], bodies: List[bytes],
                     lap: int, vibrato: Sequence[Tuple[int, int]]) -> set:
    """The `(order offset, row)` cells whose empty command does something.

    Command 0 is not "no command": on every tick 0 it puts the voice back on
    its instrument's vibrato (player.s `mt_tick0_0`). That is nothing where
    the voice is there already, as a struck note leaves it (`mt_newnoteinit`
    clears the effect), and it is what ends the toneportamento of a tied note
    or a slide: a CMD_SETTEMPO in such a cell leaves the voice on the tie's
    effect, still, for as long as the tempo commands go on (Shockway_Rider's
    voice 0 lost 1225 of its vibrato steps in 180 s)."""
    out: set = set()
    for offset, order in group:
        ins, state = 1, (0, _vibrato_of(vibrato, 1))
        # Past the restart too: a pass begins on the state the last one left.
        for entry, p, r in _rg_lane(offset, order, bodies, 2 * lap)[0]:
            note, named, cmd, data = bodies[p][r * 4:r * 4 + 4]
            ins = named or ins
            own = (0, _vibrato_of(vibrato, ins))
            if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                state = own
            if cmd == 0:
                if state != own:
                    out.add((entry, r))
                state = own
            elif cmd <= CMD_VIBRATO:
                state = (cmd, data)
    return out


def _tempos_with_debt(lanes, cell, calls: List[int],
                      visits: Dict[Tuple[int, int], set], end: int,
                      speaks: AbstractSet[Tuple[int, int]] = frozenset()
                      ) -> Tuple[Dict[Tuple[int, int], Optional[int]],
                                 List[int]]:
    """`(tempos, the calls each row then lasts)`. A row with no free command
    cell keeps the tempo in force, and the next row that has one takes back
    what that row is off, so that the row after it starts on the player's call
    again. An empty cell of `speaks` is taken only where no voice has another
    (`_speaking_blanks`)."""
    plays: Dict[Tuple[int, int], int] = {}
    for lane in lanes:
        for at in lane:
            plays[at[0], at[2]] = plays.get((at[0], at[2]), 0) + 1
    tempos: Dict[Tuple[int, int], Optional[int]] = {}
    played: List[int] = []
    current = None
    due = start = 0             # where the next row starts, and where this did
    for i, want in enumerate(calls):
        due += want
        here = [lane[i] for lane in lanes if i < len(lane)]
        # What a row cannot be short enough to take back, the next one does.
        ask = max(due - start, _ROW_MIN_CALLS)
        if ask > _ROW_MAX_CALLS:
            raise _Declined(f"row {i} is {ask} calls after its debt")

        def says(at) -> bool:
            key = (at[0], at[2])
            return plays[key] == 1 or (visits[key] == {want} and ask == want)

        # The standing commands that every play of their row agrees with say
        # it; one that is wrong on some play goes.
        standing = [at for at in here if cell(at)[2] == CMD_SETTEMPO]
        said = False
        for at in standing:
            key = (at[0], at[2])
            if plays[key] > 1 and (len(visits[key]) > 1 or ask != want):
                if tempos.get(key) is not None:
                    raise _Declined(f"row {i} is played on two lengths")
                tempos[key] = None
            else:
                tempos[key] = ask
                said = True
        if not said and current != ask:
            free = min((at for at in here if says(at)
                        and (cell(at)[2:] == b"\0\0" or at in standing)
                        and tempos.get((at[0], at[2]), ask) in (ask, None)),
                       key=lambda at: (at[0], at[2]) in speaks, default=None)
            if free is not None:
                tempos[free[0], free[2]] = ask
                said = True
            elif current is None:
                raise _Declined(f"row {i} has no free command cell")
        # A looping voice's cell written on an earlier row speaks here too.
        for at in here:
            again = tempos.get((at[0], at[2]))
            if again is not None and again != ask:
                raise _Declined(f"row {i} is played on two lengths")
            said = said or again is not None
        if said:
            current = ask
        played.append(current)
        start += current
    return tempos, played


def _records_in_force(group: List[Tuple[int, bytes]], bodies: List[bytes],
                      lap: int) -> Dict[Tuple[int, int], set]:
    """`{(order offset, row): the records its plays have in force}`, 0 for a
    row before the voice has named one. Over two passes: a voice comes back to
    its opening rows with the record its last note left (ACE_II's voice 0
    opens on 136 rows of rest)."""
    out: Dict[Tuple[int, int], set] = {}
    for offset, order in group:
        held = 0
        for entry, p, r in _rg_lane(offset, order, bodies, 2 * lap)[0]:
            held = bodies[p][r * 4 + 1] or held
            out.setdefault((entry, r), set()).add(held)
    return out


def _timer_columns(lanes, cell, calls: List[int],
                   in_force: Dict[Tuple[int, int], set],
                   gaps: Sequence[int]) -> Dict[Tuple[int, int], int]:
    """The instrument columns that keep the gate off for a note's last row:
    `-n` on a last row of `n` calls, longer than the shortest, and the record
    in force again on the row after it, where every play of it has the same
    one. `gaps` are the calls each row's gate is off for (`_player_gaps`),
    `calls` the rows' lengths."""
    short = min(calls)
    # Per cell, what each of its visits asks: a column, or None to stay.
    asks: Dict[Tuple[int, int], set] = {}
    follows: Dict[Tuple[int, int], set] = {}
    for lane in lanes:
        held = 1
        for i, at in enumerate(lane):
            note, named = cell(at)[:2]
            held = named or held
            key = (at[0], at[2])
            nxt = lane[i + 1] if i + 1 < len(lane) else None
            want = None
            if nxt is not None and note == GT_REST and not named:
                following, _ins, cmd, _data = cell(nxt)
                if ((following == GT_KEYOFF
                     or (GT_FIRST_NOTE <= following <= GT_LAST_NOTE
                         and cmd != CMD_TONEPORTA)) and gaps[i] > short):
                    want = -gaps[i]
                follows.setdefault(key, set()).add(
                    ((nxt[0], nxt[2]), cell(nxt)[1] or held))
            asks.setdefault(key, set()).add(want)
    before: Dict[Tuple[int, int], set] = {}
    for key, afters in follows.items():
        for after, _held in afters:
            before.setdefault(after, set()).add(key)
    out: Dict[Tuple[int, int], int] = {}
    for key, wants in asks.items():
        want = next(iter(wants))
        if len(wants) != 1 or want is None or len(follows[key]) != 1:
            continue
        after, held = next(iter(follows[key]))
        # The row after is named for every row that leads into it.
        if (in_force[after] == {held}
                and all(follows.get(k) == {(after, held)}
                        for k in before[after])):
            out[key] = want
            out[after] = held
    return out


def _hold_vibrato(lanes, cell, calls: List[int],
                  vibrato: Sequence[Tuple[int, int]],
                  columns: Dict[Tuple[int, int], int],
                  speaks: AbstractSet[Tuple[int, int]],
                  in_force: Dict[Tuple[int, int], set],
                  tempos: Dict[Tuple[int, int], Optional[int]]
                  ) -> Dict[Tuple[int, int], Tuple[int, int, int]]:
    """Restate the tempo in force on the last rows of a vibrating note that
    name another record for its gatetimer.

    An empty command reads the vibrato parameter of the record named on its
    row, and the gatetimer's record has none. A command that says what already
    holds leaves the voice's effect, and its delay count, as they are.

    Where the empty command is what gives the voice its vibrato (`speaks`, the
    second row of a tie of two) it stays, and the row asks for a clone of the
    record in force that holds the gatetimer: returned."""
    out: Dict[Tuple[int, int], Tuple[int, int, int]] = {}
    for lane in lanes:
        for i, at in enumerate(lane):
            key = (at[0], at[2])
            if columns.get(key, 0) >= 0 or cell(at)[2:] != b"\0\0":
                continue
            held = [k for k in in_force[key] if _vibrato_of(vibrato, k)]
            if held and key not in speaks:
                tempos.setdefault(key, calls[i])
            elif held and not tempos.get(key) and len(in_force[key]) == 1:
                out[key] = (held[0], vibrato[held[0] - 1][1], -columns[key])
    return out


def _tie_delays(lanes, cell, calls: List[int],
                vibrato: Sequence[Tuple[int, int]],
                tempos: Dict[Tuple[int, int], Optional[int]],
                columns: Dict[Tuple[int, int], int],
                in_force: Dict[Tuple[int, int], set],
                onset_of: Optional[Callable[[int, int, int], int]]
                ) -> Dict[Tuple[int, int], Tuple[int, int, int]]:
    """`{note cell: (record, delay, 0)}` of the tied notes whose vibrato the
    record's own delay starts late, and in `columns` the record named again
    on the row after each.

    A tie (`3 00` on the note's row) reloads the vibrato delay and then keeps
    the voice off the instrument's vibrato, which is what counts it down: the
    count runs from the first empty command behind the note and the wobble
    starts a row late (ACE_II, a gate of 4 frames: frame 7 of a tie behind a
    row of 9 calls, frame 6 behind one of 6). The delay is what the player has
    left at the tie (`onset_of`: the whole gate where every fetch zeroes its
    counter, else what the struck note has not yet counted off), in calls
    that run effects (none on a row's tick 0)."""
    if onset_of is None:
        return {}
    asks: Dict[Tuple[int, int], set] = {}
    after: Dict[Tuple[int, int], Tuple[int, int]] = {}
    for lane in lanes:
        held, call = 1, 0
        struck: Optional[Tuple[int, int]] = None    # (call, record)
        fetches = 0                                 # events since it
        starts = _struck_again(lane, cell,
                               getattr(onset_of, "copied_when_held", False))
        for i, at in enumerate(lane):
            note, named, cmd, data = cell(at)
            held = named or held
            key = (at[0], at[2])
            want = None
            fetches += (note == GT_KEYOFF
                        or GT_FIRST_NOTE <= note <= GT_LAST_NOTE)
            if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                if i in starts:
                    struck, fetches = (call, held), 0
                if (cmd == CMD_TONEPORTA and data == 0
                        and _vibrato_of(vibrato, held)
                        and vibrato[held - 1][1]):
                    since, record = struck or (call - (1 << 16), held)
                    delay = _delay_behind(lane, i, cell, calls, tempos,
                                          onset_of(call - since, record,
                                                   fetches))
                    if delay is not None and delay != vibrato[held - 1][1]:
                        want = (held, delay, 0)
                        after[key] = (lane[i + 1][0], lane[i + 1][2])
            asks.setdefault(key, set()).add(want)
            call += calls[i] if i < len(calls) else 0
    out: Dict[Tuple[int, int], Tuple[int, int, int]] = {}
    for key, wants in asks.items():
        want = next(iter(wants))
        if want is None or len(wants) != 1:
            continue
        # The next note may name no record: the tie's own delay ends here.
        if (columns.get(key, want[0]) != want[0]
                or in_force[after[key]] != {want[0]}):
            continue
        columns.setdefault(after[key], want[0])
        out[key] = want
    return out


def _struck_again(lane, cell, copied_when_held: bool) -> set:
    """The rows of `lane` whose note runs the instrument start, which reloads
    the player's counters: every note that is not tied. Where the player tests
    the bit of the last event it held a row (`copied_when_held`), a tie behind
    a one-row event is one only if that last held event's was."""
    out: set = set()
    last = None                 # the row of the previous event
    tie: Optional[bool] = None  # the bit in force, None until an event says
    for i, at in enumerate(lane):
        note, _named, cmd, _data = cell(at)
        if note == GT_REST:
            continue
        if last is None or (last + 1 < i):
            tie = None
        last = i
        if not GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
            continue
        tied = cmd == CMD_TONEPORTA
        if tie is None:
            tie = tied
        if not (tied and (tie or not copied_when_held)):
            out.add(i)
    return out


def _delay_behind(lane, i: int, cell, calls: List[int],
                  tempos: Dict[Tuple[int, int], Optional[int]], onset: int
                  ) -> Optional[int]:
    """The delay that starts the vibrato of the tie on row `i` on call `onset`
    of the note, or on the first call after it that can; None where the note
    ends before its instrument's vibrato is asked for."""
    at_call = calls[i]
    waited = 0
    counting = False
    for j in range(i + 1, min(len(lane), len(calls))):
        note, _named, cmd, _data = cell(lane[j])
        key = (lane[j][0], lane[j][2])
        if note != GT_REST or 0 < cmd <= CMD_VIBRATO:
            break
        counting = counting or (cmd == 0 and not tempos.get(key))
        if counting:
            # Effects run on calls 1..n - 1 of a row.
            waited += max(0, min(calls[j] - 1, onset - at_call - 1))
            if at_call + calls[j] > onset:
                break
        at_call += calls[j]
    return min(waited + 1, 0xFF) if counting else None


def _with_tempos(body: bytes, edits: Dict[int, bytes], keys,
                 renamed: Dict[int, int],
                 columns: Optional[Dict[int, int]] = None) -> bytes:
    out = bytearray(body)
    for r in range(len(out) // 4):
        out[r * 4 + 1] = renamed.get(out[r * 4 + 1], out[r * 4 + 1])
    for r, value in edits.items():
        out[r * 4 + 2:r * 4 + 4] = value
    for r in keys:
        out[r * 4] = GT_KEYOFF
    for r, ins in (columns or {}).items():
        out[r * 4 + 1] = ins
    return bytes(out)


def _fits(body: bytes) -> bool:
    rows = next((r for r in range(len(body) // 4) if body[r * 4] == 0xFF),
                len(body) // 4)
    return packed_pattern_size(pattern_rows(list(body[:rows * 4]))) \
        <= PACKED_PATTERN_LIMIT


def _halves(body: bytes) -> List[bytes]:
    """`body` as pieces that each pack inside greloc.c's limit."""
    if _fits(body):
        return [body]
    rows = next((r for r in range(len(body) // 4) if body[r * 4] == 0xFF),
                len(body) // 4)
    if rows < 2:
        return [body]
    cut = rows // 2 * 4
    tail = bytes((0xFF, 0, 0, 0))
    return _halves(body[:cut] + tail) + _halves(body[cut:rows * 4] + tail)


def _fold_plays(patterns: List[bytes], lists: List[Tuple[List[int], int]],
                limit: int) -> bool:
    """Whether `patterns` came down to `limit`, and every orderlist to the
    entries it holds, by cutting them anew (`pulse_recut.fold_patterns`: a
    pattern goes into the ones beside it, a boundary having no sound).
    `lists` are the orderlists, a command as its negative, and their restarts.
    Both change in place, and nothing plays differently."""
    from ..patterns import (GT_ORDER_RESTART, GT_REPEAT, GT_TRANSPOSE_DOWN,
                            GT_TRANSPOSE_UP)
    from .pulse_recut import CutVoice, _track, fold_patterns
    if any(GT_REPEAT <= -b < GT_TRANSPOSE_DOWN for order, _r in lists
           for b in order):
        return False
    voices: Dict[int, CutVoice] = {}
    for n, (order, restart) in enumerate(lists):
        shift, plays, back = GT_TRANSPOSE_UP, [], 0
        for i, b in enumerate(order):
            if i == restart:
                back = len(plays)
            if b < 0:
                shift = -b
            else:
                plays.append((b, shift))
        # An orderlist's end keeps the transpose it stands at.
        if not plays or plays[back][1] != shift:
            return False
        voices[n] = CutVoice(plays, back, True)
    bodies = [tuple(map(tuple, pattern_rows(list(b)))) for b in patterns]
    got = fold_patterns(voices, bodies, limit)
    if got is None:
        return False
    used = sorted({b for v in got.values() for b, _s in v.plays})
    slot = {b: n for n, b in enumerate(used)}
    patterns[:] = [bytes(x for row in bodies[b] for x in row)
                   + bytes((GT_ORDER_RESTART, 0, 0, 0)) for b in used]
    for n, v in got.items():
        track = _track(v, slot)
        lists[n] = ([-b if b >= GT_REPEAT else b for b in track[:-2]],
                    track[-1])
    return True


def schedule_rows(blob: bytes, multiplier: int, speeds: Optional[SongSpeeds],
                  sid: SidFile, release: bool = True,
                  log: Optional[Callable[[str], None]] = None,
                  done: Optional[set] = None,
                  numbers: Optional[List[int]] = None,
                  timer: bool = False,
                  tie_onset: Optional[Callable[[List[bytearray]],
                                               Optional[Callable]]] = None,
                  pre_note: Optional[Tuple[int, int]] = None) -> bytes:
    """`blob` with each subtune's rows at the lengths its player gives them.

    A subtune is left alone where its rows are all one length, its counters are
    not read, it changes tempo itself, or a row that needs a command has no
    free cell. A position whose pattern another position wants otherwise gets
    a copy; a pattern the commands take past 256 packed bytes is cut in two.
    `tie_onset` reads from the records the call its player's vibrato starts
    on behind a tie (`tie_vibrato.tie_onset`, for `_tie_delays`). `pre_note` is the pair `pre_note_hr` wrote, where it
    ran (`_retimed_hr`). `numbers` is the header's subtune behind each orderlist
    group (every one of them where absent); `done` receives the subtunes
    written."""
    if bytes(blob[:4]) != b"GTS5" or speeds is None:
        return bytes(blob)
    song = _RgSong(blob)
    bodies = song.bodies
    written = _sched_orders(blob)
    if numbers is None:
        numbers = list(range(max(sid.subtunes, 1)))
    if len(written) != 3 * len(numbers):
        return bytes(blob)          # a split subtune: whose counters is unknown
    # The plan reads each repeat written out; a subtune left alone keeps its
    # orderlists as they were. Offsets here are positions in the unrolled song.
    orders: List[Tuple[int, bytes]] = []
    at = 0
    for _offset, order in written:
        orders.append((at, _sched_written_out(order)))
        at += len(orders[-1][1])
    by_entry: Dict[int, Tuple[Dict[int, bytes], set]] = {}
    named_at: Dict[int, Dict[int, int]] = {}    # order offset -> {row: column}
    # order offset -> {row: (record, vibrato delay, gatetimer's row or 0)}
    clone_at: Dict[int, Dict[int, Tuple[int, int, int]]] = {}
    scheduled: Dict[int, int] = {}
    seen_calls: set = set()
    refused: Dict[str, List[int]] = {}
    size = blob[song.tables_at]
    wtbl = list(zip(blob[song.tables_at + 1:song.tables_at + 1 + size],
                    blob[song.tables_at + 1 + size:
                         song.tables_at + 1 + 2 * size]))
    added: List[Tuple[int, int]] = []       # wavetable rows of retimed pairs
    programs: Dict[int, int] = {}           # delay -> 1-based wavetable row
    from ..instrument_drop import _GATETIMER_AT, _GATETIMER_MASK, _RECORD_LEN
    count = blob[song.instr_at]
    recs = song.instr_at + 1
    records = [bytearray(blob[recs + k * _RECORD_LEN:
                              recs + (k + 1) * _RECORD_LEN])
               for k in range(count)]
    vibrato = [(rec[_VIBRATO_AT], rec[_VIBRATO_AT + 1]) for rec in records]
    onset_of = tie_onset(records) if tie_onset else None
    for g in range(len(orders) // 3):
        try:
            tempo_at, keys, calls, columns, clones = _plan_subtune(
                bodies, orders[3 * g:3 * g + 3],
                lambda n, s=numbers[g]: gate_rows(sid, speeds, s, n),
                multiplier, release, timer, vibrato, onset_of)
        except _Declined as why:
            refused.setdefault(str(why), []).append(numbers[g])
            continue
        scheduled[g] = len(calls)
        seen_calls.update(calls)
        for (entry, row), value in tempo_at.items():
            by_entry.setdefault(entry, ({}, set()))[0][row] = (
                bytes((CMD_SETTEMPO, value)) if value else b"\0\0")
        for (entry, row), want in clones.items():
            clone_at.setdefault(entry, {})[row] = want
        for entry, row in keys:
            by_entry.setdefault(entry, ({}, set()))[1].add(row)
        for (entry, row), ins in columns.items():
            named_at.setdefault(entry, {})[row] = ins
        if pre_note is None:
            continue
        lanes = _sched_lanes(orders[3 * g:3 * g + 3], bodies)

        def cell(at):
            return bodies[at[1]][at[2] * 4:at[2] * 4 + 4]

        # The one tempo the song is written at (`_plan_subtune` holds it to
        # one), the row length `pre_note_hr` counted with.
        base = next(cell(at)[3] for lane in lanes for at in lane
                    if cell(at)[2] == CMD_SETTEMPO)
        for (entry, row), delay in sorted(_retimed_hr(
                lanes, cell, calls, base, wtbl, pre_note).items()):
            if delay not in programs:
                new = delay_rows(delay) + [(WAVE_CMD_SETSR, pre_note[1]),
                                           (WAVE_CMD_SETAD, pre_note[0]),
                                           (0xFF, 0)]
                if size + len(added) + len(new) > 0xFF:
                    continue        # no table room: this row keeps its delay
                programs[delay] = size + len(added) + 1
                added += new
            by_entry.setdefault(entry, ({}, set()))[0][row] = bytes(
                (CMD_SETWAVEPTR, programs[delay]))
    if not scheduled:
        if log and refused:
            log("Row schedule............: none, " + "; ".join(
                f"subtune(s) {', '.join(map(str, v))}: {k}"
                for k, v in refused.items()))
        return bytes(blob)

    # The records a scheduled subtune names take the one-call gatetimer: in
    # place, or on a clone where another subtune names them too.
    inside: set = set()
    outside: set = set()
    scheduled_at: set = set()
    for i, (offset, order) in enumerate(orders):
        end = order.index(0xFF) if 0xFF in order else len(order)
        for j, p in enumerate(order[:end]):
            if p >= len(bodies):
                continue
            named = set(bodies[p][1::4]) - {0}
            if i // 3 in scheduled:
                inside |= named
                scheduled_at.add(offset + j)
            else:
                outside |= named
    renamed: Dict[int, int] = {}
    for k in sorted(inside):
        if not release or not 0 < k <= count:
            continue
        short = bytearray(records[k - 1])
        lead = min(seen_calls) - 1 if timer else _ROW_GATETIMER
        short[_GATETIMER_AT] = (short[_GATETIMER_AT] & ~_GATETIMER_MASK & 0xFF
                                ) | lead
        if short == records[k - 1]:
            continue
        if k not in outside:
            records[k - 1] = short
        elif len(records) < GT_TEMPO_INSTRUMENT - 1:
            records.append(short)
            renamed[k] = len(records)
        else:
            if log:
                log("Row schedule............: none, no instrument number "
                    "is left")
            return bytes(blob)

    # One record a length holds the gatetimer of a longer last row. No note
    # plays under it, but an empty command on its row reads its vibrato
    # parameter (`_hold_vibrato`): none.
    timers: Dict[int, int] = {}
    for n in sorted({-ins for rows in named_at.values()
                     for ins in rows.values() if ins < 0}):
        if len(records) >= GT_TEMPO_INSTRUMENT:
            if log:
                log("Row schedule............: none, no instrument number "
                    "is left")
            return bytes(blob)
        rec = bytearray(records[0])
        rec[0] = 0      # its AD, as number 63, would be a startup row's length
        rec[_GATETIMER_AT] = (rec[_GATETIMER_AT] & ~_GATETIMER_MASK & 0xFF
                              ) | (n - 1)
        rec[_VIBRATO_AT] = 0
        records.append(rec)
        timers[-n] = len(records)

    # A tie's own delay is a clone of its record (`_tie_delays`), and so is the
    # gatetimer of a tie's vibrating last row (`_hold_vibrato`): the most asked
    # for first, as far as there are numbers; number 63 is the startup record.
    demand = Counter(want for rows in clone_at.values()
                     for want in rows.values())
    cloned: Dict[Tuple[int, int, int], int] = {}
    for want in sorted(demand, key=lambda w: (-demand[w], w)):
        if len(records) >= GT_TEMPO_INSTRUMENT - 1:
            break
        rec = bytearray(records[renamed.get(want[0], want[0]) - 1])
        rec[_VIBRATO_AT + 1] = want[1]
        if want[2]:
            rec[_GATETIMER_AT] = (rec[_GATETIMER_AT] & ~_GATETIMER_MASK & 0xFF
                                  ) | (want[2] - 1)
        records.append(rec)
        cloned[want] = len(records)
    for entry, rows in clone_at.items():
        for row, want in rows.items():
            if want not in cloned and want[2]:
                # No number left: the row says the vibrato itself, without
                # what is left of its delay (Chain_Reaction, 63 records).
                by_entry.setdefault(entry, ({}, set()))[0][row] = bytes(
                    (CMD_VIBRATO, _vibrato_of(vibrato, want[0])))

    wanted: Dict[int, bytes] = {}       # order offset -> the body it needs
    users: Dict[int, List[int]] = {}    # pattern -> order offsets
    for offset, order in orders:
        end = order.index(0xFF) if 0xFF in order else len(order)
        for i, p in enumerate(order[:end]):
            if p < len(bodies):
                users.setdefault(p, []).append(offset + i)
    for p, entries in users.items():
        for at in entries:
            edits, keys = by_entry.get(at, ({}, set()))
            wanted[at] = _with_tempos(
                bodies[p], edits, keys,
                renamed if at in scheduled_at else {},
                {**{r: timers.get(i, renamed.get(i, i))
                    for r, i in named_at.get(at, {}).items()},
                 **{r: cloned[want] for r, want in clone_at.get(at, {}).items()
                    if want in cloned}})

    out_patterns = list(bodies)
    number: Dict[bytes, int] = {}
    pieces_of: Dict[int, List[int]] = {}
    for p in sorted(users):
        variants: Dict[bytes, List[int]] = {}
        for at in users[p]:
            variants.setdefault(wanted[at], []).append(at)
        # The number stays with the plays that keep the body, else with the
        # most played variant.
        keep = bodies[p] if bodies[p] in variants else max(
            variants, key=lambda b: (len(variants[b]), b))
        for body in sorted(variants, key=lambda b: (b != keep, b)):
            pieces = _halves(body)
            held = []               # the pattern numbers these plays name
            for i, piece in enumerate(pieces):
                if body == keep and i == 0:
                    out_patterns[p] = piece
                    held.append(p)
                elif piece in number:
                    held.append(number[piece])
                else:
                    number[piece] = len(out_patterns)
                    held.append(len(out_patterns))
                    out_patterns.append(piece)
            for at in variants[body]:
                pieces_of[at] = held
    lists: List[Tuple[List[int], int]] = []
    for n, (offset, order) in enumerate(orders):
        if n // 3 not in scheduled:
            # Its own orderlist, repeats and all; only a cut pattern grows it.
            offset, order = _expanded(written[n][1], offset, pieces_of)
        end = order.index(0xFF) if 0xFF in order else len(order)
        restart = order[end + 1] if end + 1 < len(order) else 0
        new: List[int] = []
        moved: Dict[int, int] = {}
        for i, b in enumerate(order[:end]):
            moved[i] = len(new)
            new += (pieces_of.get(offset + i, [b]) if b < len(bodies)
                    else [-b])
        lists.append((new, moved.get(restart, restart)))
    asked = len(out_patterns)
    if asked > _SONG_MAX_PATTERNS or any(len(o) > 254 for o, _r in lists):
        if not (FOLD_FOR_ROOM
                and _fold_plays(out_patterns, lists, _SONG_MAX_PATTERNS)):
            if log:
                log("Row schedule............: none, no pattern number is left")
            return bytes(blob)

    if done is not None:
        done.update(numbers[g] for g in scheduled)
    res = bytearray(blob[:HEADER_LEN + 1])
    for new, restart in lists:
        if len(new) > 254:
            if log:
                log("Row schedule............: none, an orderlist is full")
            return bytes(blob)
        res.append(len(new) + 1)
        res += bytes(abs(b) for b in new) + bytes((0xFF, restart))
    res.append(len(records))
    for rec in records:
        res += rec
    res.append(size + len(added))
    res += bytes(l for l, _r in wtbl + added)
    res += bytes(r for _l, r in wtbl + added)
    res += blob[song.tables_at + 1 + 2 * size:song.patt_at]
    res.append(len(out_patterns))
    for body in out_patterns:
        res.append(len(body) // 4)
        res += body
    if log:
        log(f"Row schedule............: subtune(s) "
            f"{', '.join(str(numbers[g]) for g in sorted(scheduled))} play rows of "
            f"{'/'.join(map(str, sorted(seen_calls)))} calls on the player's "
            f"own counters; {sum(len(v[1]) for v in by_entry.values())} "
            f"KEYOFF(s) at a note's last row; "
            + (f"{sum(i < 0 for v in named_at.values() for i in v.values())} "
               f"longer last row(s) on a gatetimer of their own; "
               if timer else "") +
            f"{asked - len(bodies)} pattern(s) added"
            + (f", {asked} folded into {len(out_patterns)}"
               if len(out_patterns) < asked else ""))
    return bytes(res)

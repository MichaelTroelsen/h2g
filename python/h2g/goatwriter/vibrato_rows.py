"""The duration-gated classic vibrato, row by row (`convert(vibrato_rows=)`).

**What the player does** (Knucklebusters `$0606`-`$0660`; the counter's own
bytes are quoted in `vibrato_resync`). Each frame that fetches no row puts the
voice at `note + (counter - bound // 2) * step`, `step` being the semitone
below the note over the record's shift. A swing is `bound` steps up and as many
down, one a frame, and the counter runs on through notes, ties and rests.

**What our own vibrato makes of it at -S3.** The step is a semitone shifted by
a whole number, so a third of the player's becomes a quarter, and the
half-period is cut by the calls the packed player's tick 0 skips: a swing of
10 calls of 1/8 where the player's is 4 frames of 1/2, 5/8 of its depth. A
note opens it upwards from the note, whatever the counter says.

**What is emitted.** A `CMD_VIBRATO` on every free row of the swing. A `4xy`
takes effect on its row's second call, leaves the oscillator (`vibtime`,
player.s `mt_effect_4`) where it is and holds until the next, so each row says
the speed and, through the turning point it compares `vibtime` with, on which
of its calls the pitch turns. The speed is absolute: the player's step a frame
times the frames of a row over the calls of it that move. The rows are chosen
by running the packed player's arithmetic call by call beside the counter and
keeping the choice that stays nearest the player's pitch and its movement
(`_vw_swing`). A tempo command on such a row is said by another voice instead
(`_vw_spare`), and a wavetable row that names the note a second time, which
would put the vibrato back to it, names none (`_vw_unpin`).

This is `vibrato_phase`'s job done with the command column instead of the
wavetable: it costs speed-table rows, a few a pitch, and patterns, since a row
that sounds at another count of the counter is another row. Two plays of a
pattern whose rows differ are written out one after the other, in patterns as
long as the format lets them be (`_vw_write`). Where that is too many the
swings that gain least stay as they were (`_vw_fit`).

**Where it stays off.** A swing whose program writes the pitch past its first
rows, or loops (`vibrato_resync`'s, `vibrato_phase`'s classes); one with a
slide in it; one that would run on into a row laid by nobody; one in a subtune
whose clock is not read. And, where the player's own gate is the note's AGE
(Thundercats `$EF73`: `LDA $F5AB,X / CMP #n`, `n` by record), the rows that end
before it opens: they keep the command they have (`_vw_waits`).

**A loop's later passes** (`vibrato_row_laps`). A song that comes round at
another count of the counter has its passes written out, the start subtune's
first, so each has rows of its own; what the format has no room for keeps the
instrument's own vibrato, in every pass alike. The room is the patterns', the
orderlists' and `_VW_DATA_ROOM`: Deep_Strike's three passes in full end at
`$A35F`, behind the BASIC ROM, and played at half the original's loudness.

**Rows with a command of their own** keep the entry before them in force. One
that turns every other call is nearer the player's pitch than a vibrato out of
phase with it, and is no vibrato: Lightforce's voice 0 stood still under it
for up to 32 rows from 378 s. Such an entry turns where the instrument's does
(`_VwSwing.turns`).

**The note's own row** waits where the player's counter is on the note a frame
after the note is (`_VwSwing.stands`): the voice stands two frames there, and a
`4xy` on the note's row moves it in the first. Elsewhere it may wait. A wavetable
row only unlaid records play keeps the note it names (`_vw_repin`).
"""
from __future__ import annotations

import dataclasses
import functools
import math
import statistics
from collections import Counter
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

from ..detect import Detection, VIBRATO_SHIFT_MASK
from ..sidfile import SidFile
from .constants import (CMD_SETTEMPO, CMD_SETWAVEPTR, CMD_TONEPORTA,
                        CMD_VIBRATO, GT_FIRST_NOTE, GT_LAST_NOTE,
                        GT_MAX_TABLELEN,
                        GT_WAVE_JUMP, GT_WAVE_NO_NOTE, PACKED_PATTERN_LIMIT)
from .note_passes import _player_interval
from .pulse import packed_pattern_size, pattern_rows
from .pulse_dwell import GT_MAX_PATTERN_ROWS
from .pulse_recut import (CutVoice, _order_entries, _track,
                          fold_patterns)
from .pulse_resync import _RsSong, _rs_copy, _rs_read
from .vibrato_row_laps import LAP_REACH_FRAMES, later_passes

_VW_NO_TRANSPOSE = 0xF0                 # patterns.GT_TRANSPOSE_UP
_VW_WAVE, _VW_STBL, _VW_DELAY = 2, 5, 6
_VW_FREE = "free"
_VW_BLOCK = "block"
# The plans kept at each row of a swing. Sixteen come half a percent nearer on
# Knucklebusters, 32 no nearer than that, for three times the work.
_VW_BEAM = 4
# The songs (PSID titles) keyed before a note's row could wait for the player's
# own first step and an unlaid record kept its program: their bytes stay.
_VW_FIRST_READING = frozenset({"Flash Gordon", "Knucklebusters"})
_VwEntry = Tuple[int, int]                         # speed-table (left, right)


# --- the packed player, one call at a time ----------------------------------

def _vw_step(vibtime: int, offset: int, entry: _VwEntry) -> Tuple[int, int]:
    """One call of `mt_effect_4`: the oscillator and the pitch after it."""
    if vibtime < 0x80 and vibtime > entry[0]:
        vibtime ^= 0xFF
    vibtime = (vibtime + 2) & 0xFF
    return vibtime, offset + (-entry[1] if vibtime & 1 else entry[1])


@dataclasses.dataclass
class _VwRow:
    """A played row: what it holds and what the wavetable does under it."""
    cell: int
    instr: int
    cmd: int
    data: int
    transpose: int
    play: int                           # index into the lane's plays
    row: int
    calls: List[object] = dataclasses.field(default_factory=list)
    record: int = 0                     # the record the row's cmd 0 speaks for
    loops: bool = False                 # its wavetable program never stops
    # (lane, row) of the same tick 0 that can take the tempo this row sets.
    spare: Optional[Tuple[int, int]] = None


@dataclasses.dataclass
class _VwPlay:
    pattern: int
    transpose: int
    first: bool                         # an orderlist restart lands here
    rows: List[Tuple[int, int, int, int]]


def _vw_plays(song: _RsSong, t: int) -> Optional[List[_VwPlay]]:
    """A track's plays, repeats written out."""
    from ..patterns import (GT_END_PATTERN, GT_ORDER_RESTART, GT_REPEAT,
                            GT_TRANSPOSE_DOWN)
    track = song.tracks[t]
    end = track.find(GT_ORDER_RESTART)
    if end < 0:
        return None
    back = track[end + 1] if end + 1 < len(track) else 0
    back = getattr(song, "restarts", {}).get(t, back)
    plays: List[_VwPlay] = []
    transpose, repeat, landed = 0, 1, False
    for i, b in enumerate(track[:end]):
        landed |= i == back
        if b >= GT_TRANSPOSE_DOWN:
            transpose = b - _VW_NO_TRANSPOSE
            continue
        if b >= GT_REPEAT:
            repeat = b - GT_REPEAT + 1
            continue
        if b >= len(song.patterns):
            return None
        rows = []
        body = song.patterns[b]
        for r in range(0, len(body), 4):
            if body[r] == GT_END_PATTERN:
                break
            rows.append(tuple(body[r:r + 4]))
        for k in range(repeat):
            plays.append(_VwPlay(b, transpose, landed and not k, rows))
        repeat, landed = 1, False
    return plays


def _vw_loops(table: List[Tuple[int, int]], ptr: int) -> bool:
    """Whether the wavetable program at `ptr` runs for ever."""
    seen = set()
    while 1 <= ptr <= len(table):
        if ptr in seen:
            return True
        seen.add(ptr)
        ptr = (table[ptr - 1][1] if table[ptr - 1][0] == GT_WAVE_JUMP
               else ptr + 1)
    return False


def _vw_repin(song: _RsSong, was: List[Tuple[int, int]], lanes, laid) -> None:
    """The wavetable rows `was` that only records without a laid swing play,
    as they were: their own vibrato starts where it did."""
    taken = {row.record for i, j in laid for row in lanes[i].swings[j].rows}
    table = song.tables[0]
    seen: Set[int] = set()
    heads = [song.records[r - 1][_VW_WAVE] for r in taken
             if 0 < r <= len(song.records)]
    heads += [row.data for lane in lanes for row in lane.rows
              if row.cmd == CMD_SETWAVEPTR and row.record in taken]
    for ptr in heads:
        while 1 <= ptr <= len(table) and ptr not in seen:
            seen.add(ptr)
            ptr = (table[ptr - 1][1] if table[ptr - 1][0] == GT_WAVE_JUMP
                   else ptr + 1)
    song.tables[0] = [now if k in seen else then for k, (now, then)
                      in enumerate(zip(table, was), start=1)]


def _vw_unpin(song: _RsSong) -> _RsSong:
    """`song` with the wavetable rows that write the note a second time
    writing none. A waveform change late in a note names the note again, which
    puts the packed player's vibrato back to its start (player.s
    `mt_wavenote`); the counter of the player this pass follows runs on."""
    table = song.tables[0]
    heads = {r[_VW_WAVE] for r in song.records} | {
        data for body in song.patterns
        for _cell, _instr, cmd, data in pattern_rows(body)
        if cmd == CMD_SETWAVEPTR}
    # What each row finds written before it, over every program through it.
    found: Dict[int, Set[object]] = {}
    for head in heads:
        ptr, written = head, None
        while 1 <= ptr <= len(table) and written not in found.get(ptr, ()):
            found.setdefault(ptr, set()).add(written)
            left, right = table[ptr - 1]
            if left == GT_WAVE_JUMP:
                ptr = right
                continue
            if left >= 0xF0:
                written = None          # a command's own pitch
            elif right != GT_WAVE_NO_NOTE:
                written = right
            ptr += 1
    out = _rs_copy(song)
    out.tables[0] = [
        (left, GT_WAVE_NO_NOTE) if left < 0xF0 and right == 0
        and found.get(k) == {0} else (left, right)
        for k, (left, right) in enumerate(table, start=1)]
    return out


def _vw_program(rows: List[_VwRow], starts: List[int], song: _RsSong) -> None:
    """Fill in what the wavetable does on each call of `rows`: nothing (the
    call is the effect's), takes the call, or a number: the pitch it writes,
    0 being the note."""
    table = song.tables[0]
    ptr = waited = named = 0
    loops: Dict[int, bool] = {}
    for x, row in enumerate(rows):
        named = row.instr or named
        note = GT_FIRST_NOTE <= row.cell <= GT_LAST_NOTE
        starts_note = note and row.cmd != CMD_TONEPORTA
        row.record = record = named
        row.calls = []
        for call in range(starts[x + 1] - starts[x]):
            if call == 0:
                if starts_note and 0 < record <= len(song.records):
                    ptr, waited = song.records[record - 1][_VW_WAVE], 0
                    if row.cmd == CMD_SETWAVEPTR:
                        ptr = row.data
                    row.calls.append(_VW_BLOCK)
                    continue
                if row.cmd == CMD_SETWAVEPTR:
                    ptr, waited = row.data, 0
            if ptr not in loops:
                loops[ptr] = _vw_loops(table, ptr)
            row.loops |= loops[ptr]
            if not 1 <= ptr <= len(table):
                row.calls.append(_VW_FREE)
                continue
            left, right = table[ptr - 1]
            if left < 0x10 and waited != left:
                waited += 1
                row.calls.append(_VW_FREE)
                continue
            waited = 0
            ptr += 1
            if ptr <= len(table) and table[ptr - 1][0] == GT_WAVE_JUMP:
                ptr = table[ptr - 1][1]
            if left >= 0xF0:
                row.calls.append(_VW_BLOCK if left in (0xF5, 0xF6, 0xF9)
                                 else left)
            else:
                row.calls.append(_VW_FREE if right == GT_WAVE_NO_NOTE
                                 else right)


# --- one swing --------------------------------------------------------------

@dataclasses.dataclass
class _VwSwing:
    rows: List[_VwRow]                  # the swing's
    # The player's offset on each call and its movement over a frame there.
    targets: List[List[Optional[Tuple[float, float]]]]
    step: int                           # the player's, a frame
    speeds: List[int]
    bound: int
    own: List[Tuple[_VwEntry, int]]     # each row's instrument's entry, delay
    note: bool
    tie: bool
    calls: int                          # a frame
    may_wait: bool = False              # its first row may keep its command
    stands: bool = False                # and must: the player's counter is on
    #                                     the note a frame after the note is
    turns: bool = False                 # an entry that a row with a command
    #                                     of its own runs on under turns where
    #                                     the instrument's does
    # The rows with a call before the player's update writes its swing: there
    # the row may stand as it is, and where it is all such, it does.
    waits: List[Optional[bool]] = dataclasses.field(default_factory=list)


_VwState = Tuple[int, int, object, int]  # offset, vibtime, entry, delay


def _vw_run(sw: _VwSwing, x: int, state: _VwState, entry: Optional[_VwEntry]
            ) -> Tuple[_VwState, float]:
    """Row `x` played from `state` under `entry` (None: the row as it
    stands)."""
    offset, vibtime, force, delay = state
    row = sw.rows[x]
    own, wait = sw.own[x]
    snap = False
    if GT_FIRST_NOTE <= row.cell <= GT_LAST_NOTE:
        force, delay = None, wait
        snap = row.cmd == CMD_TONEPORTA
    if entry is not None:
        force = entry
    elif row.cmd == 0:
        force = None
    cost = 0.0
    for c, (what, want) in enumerate(zip(row.calls, sw.targets[x])):
        was = offset
        if isinstance(what, int):
            offset, vibtime = 0, 0
        elif what == _VW_FREE and c:
            if snap:
                offset, vibtime = 0, 0
            elif force is not None:
                if force[1]:
                    vibtime, offset = _vw_step(vibtime, offset, force)
            elif own[1]:
                if delay:
                    delay -= 1
                else:
                    vibtime, offset = _vw_step(vibtime, offset, own)
        if want is not None:
            cost += ((offset - want[0]) ** 2
                     + (sw.calls * (offset - was) - want[1]) ** 2)
    return (offset, vibtime, force, delay), cost


@functools.lru_cache(maxsize=None)
def _vw_paths(moves: Tuple[bool, ...], vibtime: int, turns: Tuple[int, ...]
              ) -> Tuple[Tuple[Tuple[int, ...], int, Tuple[int, ...]], ...]:
    """What a row of `moves` can do from `vibtime`: `(turning points that do
    it, the oscillator after it, the steps moved by each call)`."""
    out: Dict[tuple, List[int]] = {}
    for turn in turns:
        now, at, path = vibtime, 0, []
        for move in moves:
            if move:
                now, at = _vw_step(now, at, (turn, 1))
            path.append(at)
        out.setdefault((now, tuple(path)), []).append(turn)
    return tuple((tuple(same), now, path)
                 for (now, path), same in out.items())


def _vw_swing(sw: _VwSwing, start: _VwState, speeds: Tuple[int, ...]
              ) -> Tuple[Dict[int, _VwEntry], _VwState, float]:
    """The entries of `speeds` for the free rows of a swing, the state it ends
    in and what it stands off, in pitch and in its movement over a frame: a
    pitch held near the player's by turning to and fro is no swing."""
    top = 2 * (max(len(r.calls) for r in sw.rows) * sw.bound // 2 + 2)
    turns = {s: tuple(range(0, top + 1, 2)) for s in speeds}
    free = [row.cmd == 0 or row.spare is not None for row in sw.rows]
    # What is in force matters only to a row that keeps it.
    waits = sw.waits or [None] * len(sw.rows)
    keeps = [x + 1 < len(sw.rows) and (not free[x + 1]
                                       or waits[x + 1] is not None)
             for x in range(len(sw.rows))]
    plans: List[Tuple[float, int, _VwState, tuple]] = [(0.0, 0, start, ())]
    for x, row in enumerate(sw.rows):
        best: Dict[tuple, Tuple[float, int, _VwState, tuple]] = {}
        plain = not any(isinstance(what, int) for what in row.calls) and not (
            GT_FIRST_NOTE <= row.cell <= GT_LAST_NOTE)
        moves = tuple(c > 0 and what == _VW_FREE
                      for c, what in enumerate(row.calls))

        def heard(state: _VwState):
            if not free[x] or waits[x] is not None:
                yield None, _vw_run(sw, x, state, None)
            if not free[x] or waits[x]:
                return
            if sw.may_wait and not x and not row.cmd:
                yield None, _vw_run(sw, x, state, None)
                if sw.stands:
                    return
            for speed, some in turns.items():
                if sw.turns and keeps[x]:
                    some = (sw.own[x][0][0],)
                if not plain:
                    for turn in some:
                        entry = (turn, speed)
                        yield entry, _vw_run(sw, x, state, entry)
                    continue
                offset, vibtime, force, delay = state
                for same, now, path in _vw_paths(moves, vibtime, some):
                    cost, was = 0.0, 0
                    for steps, want in zip(path, sw.targets[x]):
                        if want is not None:
                            cost += ((offset + speed * steps - want[0]) ** 2
                                     + (sw.calls * speed * (steps - was)
                                        - want[1]) ** 2)
                        was = steps
                    entry = (force if force is not None and force[1] == speed
                             and force[0] in same else (same[0], speed))
                    yield entry, ((offset + speed * path[-1], now, entry,
                                   delay), cost)

        for cost, changes, state, path in plans:
            for entry, (after, more) in heard(state):
                key = after if keeps[x] else after[:2]
                new = entry is not None and entry != state[2]
                got = (cost + more, changes + new, after,
                       path + ((x, entry),) if entry is not None else path)
                if key not in best or got[:2] < best[key][:2]:
                    best[key] = got
        plans = sorted(best.values(), key=lambda p: p[:2])[:_VW_BEAM]
    cost, _changes, state, path = plans[0]
    return dict(path), state, cost


def _vw_as_is(sw: _VwSwing, start: _VwState) -> Tuple[_VwState, float]:
    """The state the swing ends in with its rows as they stand, and what it
    stands off."""
    state, total = start, 0.0
    for x in range(len(sw.rows)):
        state, cost = _vw_run(sw, x, state, None)
        total += cost
    return state, total


# --- the song ---------------------------------------------------------------

@dataclasses.dataclass
class _VwLane:
    track: int
    plays: List[_VwPlay]
    rows: List[_VwRow]
    starts: List[int]
    swings: List[Optional[_VwSwing]]    # None: not one this pass can lay
    spans: List[Tuple[int, int]]        # each one's rows
    back: int                           # the row the orderlist's end goes to

    def runs_on(self, j: int) -> bool:
        """Whether a `4xy` swing `j` ends under is still in force on the row
        after it: a one-shot command says nothing of the effect."""
        b = self.spans[j][1]
        row = self.rows[b if b < len(self.rows) else self.back]
        return (row.cmd > CMD_VIBRATO
                and not GT_FIRST_NOTE <= row.cell <= GT_LAST_NOTE)


def _vw_lag(frames: List[int], starts: List[int], m: int) -> float:
    """Calls our rows run behind the player's frames, the median: a row is
    heard from its second call, and a subtune's first rows may stand frames
    off the rest."""
    return statistics.median(s + 1 - m * f for f, s in zip(frames, starts))


def _vw_lane(song: _RsSong, sid: SidFile, det: Detection, m: int, t: int,
             swings, starts: Optional[List[int]]) -> Optional[_VwLane]:
    from .wavetable import _note_freq
    got = _vw_plays(song, t)
    if got is None or starts is None or not swings:
        return None
    plays = got
    rows = [_VwRow(*cells, play.transpose, k, r) for k, play in enumerate(plays)
            for r, cells in enumerate(play.rows)]
    lane = swings[0].lane
    if len(rows) != len(lane) or len(starts) <= len(rows):
        return None
    _vw_program(rows, starts, song)
    lag = _vw_lag([r.frame for r in lane], starts, m)
    pitch = 0
    out: List[Optional[_VwSwing]] = []
    spans = []
    for s in swings:
        mine = rows[s.a:s.b]
        head = mine[0]
        note = GT_FIRST_NOTE <= head.cell <= GT_LAST_NOTE
        if note:
            pitch = head.cell - GT_FIRST_NOTE + head.transpose
        spans.append((s.a, s.b))
        pair = _player_interval(sid, det, pitch) if pitch else None
        if pair is None:
            out.append(None)
            continue
        step = ((pair[0] << 8 | pair[1])
                >> (s.byte & VIBRATO_SHIFT_MASK) + det.vibrato_shift_extra)
        bound = _vw_bound(s.byte)
        above = _note_freq(pitch + 1) - _note_freq(pitch)
        own = []
        for row in mine:
            record = (song.records[row.record - 1]
                      if 0 < row.record <= len(song.records) else None)
            entry = record[_VW_STBL] if record else 0
            left, right = (song.tables[3][entry - 1]
                           if 0 < entry <= len(song.tables[3]) else (0, 0))
            own.append((((left & 0x7F, above >> right) if left & 0x80
                         else (left, right)),
                        # `greloc.c` writes the delay one shorter.
                        max(0, record[_VW_DELAY] - 1) if record else 0))
        writes = [(starts[s.a + x] + c, what) for x, row in enumerate(mine)
                  for c, what in enumerate(row.calls) if isinstance(what, int)]
        # A program that plays other notes is the attack's; one that writes
        # the note itself again puts the vibrato back to it.
        last = max((call for call, what in writes if what), default=-1)
        pitched = bool(writes and writes[-1][1])

        def at(k: int) -> float:
            """The player's offset on the swing's frame `k`."""
            return (0.0 if note and k == 0 or not s.byte or k < s.still
                    else (s.states[k][0] - (bound >> 1)) * step)

        targets: List[List[Optional[Tuple[float, float]]]] = []
        for x, row in enumerate(mine):
            here: List[Optional[Tuple[float, float]]] = []
            for c in range(len(row.calls)):
                call = starts[s.a + x] + c
                k, into = divmod(call + 0.5 - lag, m)
                k = int(k) - s.frame
                if call < last or not 0 <= k < len(s.states):
                    here.append(None)
                    continue
                # We pass the frame's pitch in its middle: before that comes
                # the player's step to it, after it the step to the next.
                a = k - 1 if 2 * into < m else k
                here.append((at(k), at(a + 1) - at(a)
                             if 0 <= a and a + 1 < len(s.states) else 0.0))
            targets.append(here)
        lengths = Counter(len(r.calls) for r in mine)
        rate = sum(n * k for n, k in lengths.items()) / sum(
            (n - 1) * k for n, k in lengths.items())
        speed = round(step * rate / m)
        out.append(_VwSwing(mine, targets, step, [speed, 2 * speed], bound,
                            own, note, head.cmd == CMD_TONEPORTA, m,
                            note and sid.name not in _VW_FIRST_READING,
                            len(s.states) > 1 and not at(1),
                            sid.name not in _VW_FIRST_READING,
                            [_vw_waits(starts[s.a + x], len(row.calls), lag, m,
                                       s.frame + s.still)
                             for x, row in enumerate(mine)]
                            if s.still else []))
        if (not s.byte or not 0 < speed <= 0xFF or not s.whole
                or pitched
                or t in getattr(song, "open_ended", ())
                and s.frame >= LAP_REACH_FRAMES
                or any(r.loops or r.cmd == CMD_VIBRATO for r in mine)):
            out[-1].speeds = []
    back = next((x for x, row in enumerate(rows)
                 if plays[row.play].first), 0)
    return _VwLane(t, plays, rows, starts, out, spans, back)


def _vw_waits(start: int, calls: int, lag: float, m: int, frame: int
              ) -> Optional[bool]:
    """Of a row's calls from `start`: True where all come before the player's
    `frame`, None where none does."""
    ahead = sum(math.floor((start + c + 0.5 - lag) / m) < frame
                for c in range(calls))
    return ahead == calls if ahead else None


def _vw_bound(byte: int) -> int:
    from .vibrato_resync import _vr_bound
    return _vr_bound(byte)


_VwPlan = Tuple[Dict[Tuple[int, int], Dict[int, _VwEntry]],
                Dict[Tuple[int, int], float]]


def _vw_rung(speed: int, percent: int) -> int:
    """The speed nearest `speed` on a ladder whose rungs stand `percent`
    apart: pitches a rung apart share their speed-table rows."""
    if not percent:
        return speed
    rung = math.log(1 + percent / 100)
    return round(math.exp(rung * round(math.log(speed) / rung)))


def _vw_key(sw: _VwSwing) -> tuple:
    """All of a swing that `_vw_swing` and `_vw_as_is` read."""
    return (sw.bound, sw.calls, sw.may_wait, tuple(sw.waits), sw.stands,
            sw.turns, tuple(sw.own),
            tuple((r.cell, r.cmd, r.spare is None, tuple(r.calls))
                  for r in sw.rows), tuple(map(tuple, sw.targets)))


class _VwPlanner:
    """The swings laid for a choice of them and of the speeds' ladder."""

    def __init__(self, lanes: List[_VwLane]) -> None:
        self.lanes = lanes
        self.memo: Dict[tuple, tuple] = {}
        # Swings of the same rows at the same count of the counter are one.
        names: Dict[tuple, int] = {}
        self.same = {(i, j): names.setdefault(_vw_key(sw), len(names))
                     for i, lane in enumerate(lanes)
                     for j, sw in enumerate(lane.swings) if sw is not None}

    def _swing(self, i: int, j: int, state: _VwState,
               speeds: Tuple[int, ...]) -> tuple:
        key = (self.same[i, j], state, speeds)
        if key not in self.memo:
            sw = self.lanes[i].swings[j]
            self.memo[key] = (_vw_swing(sw, state, speeds) if speeds
                              else _vw_as_is(sw, state))
        return self.memo[key]

    def plan(self, taken: Set[Tuple[int, int]], percent: int = 0) -> _VwPlan:
        """`{(lane, swing): {row of the lane: entry}}` for every swing of
        `taken` that comes nearer the player's, and what each gains. One
        that would run on into rows laid by nobody is left as it is."""
        while True:
            laid, gains = self._laid(taken, percent)
            loose = {(i, j) for i, j in laid
                     if self.lanes[i].runs_on(j) and (i, j + 1) not in laid}
            if not loose:
                return laid, gains
            taken = taken - loose

    def _laid(self, taken: Set[Tuple[int, int]], percent: int) -> _VwPlan:
        laid: Dict[Tuple[int, int], Dict[int, _VwEntry]] = {}
        gains: Dict[Tuple[int, int], float] = {}
        for i in sorted({i for i, _j in taken}):
            state: _VwState = (0, 0, None, 0)
            for j, sw in enumerate(self.lanes[i].swings):
                if sw is None:
                    state = (0, 0, None, 0)
                    continue
                after, was = self._swing(i, j, state, ())
                if (i, j) in taken:
                    # A plain entry's right byte is the speed.
                    path, end, cost = self._swing(i, j, state, tuple(
                        s for s in (_vw_rung(s, percent) for s in sw.speeds)
                        if s <= 0xFF) or (0xFF,))
                    if path and cost < was:
                        a = self.lanes[i].spans[j][0]
                        laid[i, j] = {a + x: e for x, e in path.items()}
                        # In steps of the player's, over the calls.
                        gains[i, j] = (was - cost) / max(1, sw.step) ** 2
                        after = end
                state = after
        return laid, gains

    def within(self, taken: Set[Tuple[int, int]], table: List[_VwEntry],
               percent: int = 0) -> Tuple[_VwPlan, int]:
        """`plan` on the finest ladder whose entries the speed table holds."""
        room = GT_MAX_TABLELEN - len(table)

        def fits(step: int) -> Optional[_VwPlan]:
            got = self.plan(taken, step)
            return got if len({e for path in got[0].values()
                               for e in path.values()
                               if e not in table}) <= room else None

        low, high, plan = percent - 1, percent, fits(percent)
        while plan is None:
            low, high = high, 2 * high + 1
            plan = fits(high)
        while high - low > 1:
            middle = (low + high) // 2
            finer = fits(middle)
            if finer is None:
                low = middle
            else:
                high, plan = middle, finer
        return plan, high


# --- writing it -------------------------------------------------------------

# A packed song starts at $0FF6 and its play call reads what lies behind $A000
# from the BASIC ROM. The player's own code and note table took 1212 to 1321
# bytes of four songs; `gt2reloc` compiles out what a song does not use.
_VW_DATA_ROOM = 0xA000 - 0x0FF6 - 0x0600
_VW_RECORD_BYTES = 9
# The most bytes a row takes: instrument, command, its data, note.
_VW_ROW_BYTES = 4


class _VwBody:
    """The rows of a pattern being filled."""

    def __init__(self) -> None:
        self.rows: List[tuple] = []
        self.most = 0                   # it packs to no more bytes than this

    def takes(self, row: tuple) -> bool:
        """`row` appended, if the format holds it."""
        if len(self.rows) >= GT_MAX_PATTERN_ROWS:
            return False
        most = self.most + _VW_ROW_BYTES
        if most > PACKED_PATTERN_LIMIT:
            most = packed_pattern_size(self.rows + [row])
            if self.rows and most > PACKED_PATTERN_LIMIT:
                return False
        self.rows.append(row)
        self.most = most
        return True


def _vw_order(lane: _VwLane, rows_of: Dict[int, Dict[int, Tuple[int, int]]],
              own: List[int],
              number: Callable[[Sequence[tuple]], int]) -> CutVoice:
    """The lane's plays with the commands `rows_of` its plays on their rows: a
    play that takes one is written out for itself, joined to the written plays
    before it while the format holds the rows."""
    order: List[Tuple[int, int]] = []           # (body, transpose byte)
    held = _VwBody()
    under = back = 0

    def flush() -> None:
        nonlocal held
        if held.rows:
            order.append((number(held.rows), _VW_NO_TRANSPOSE + under))
        held = _VwBody()

    for k, play in enumerate(lane.plays):
        mine = rows_of.get(k)
        if mine is None or play.first:
            flush()
        if play.first:
            back = len(order)
        if mine is None:
            order.append((own[play.pattern],
                          _VW_NO_TRANSPOSE + play.transpose))
            continue
        for r, (cell, instr, cmd, data) in enumerate(play.rows):
            if r in mine:
                cmd, data = mine[r]
            note = GT_FIRST_NOTE <= cell <= GT_LAST_NOTE
            row = (cell + play.transpose - under if note else cell,
                   instr, cmd, data)
            if held.rows and (
                    note and not GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE
                    or not held.takes(row)):
                flush()
            elif held.rows:
                continue
            under = play.transpose
            held.takes((cell, instr, cmd, data))
    flush()
    return CutVoice(order, back, True)


def _vw_track(voice: CutVoice, slot: Dict[int, int]) -> bytes:
    """The orderlist's bytes. Its end keeps the transpose it stands at, so a
    play it goes back to under another one names its own."""
    track = _track(voice, slot)
    back, own = track[-1], voice.plays[voice.restart][1]
    if own != voice.plays[-1][1] and track[back] != own:
        track = track[:back] + bytes([own]) + track[back:]
    return track


def _vw_spelled(song: _RsSong, t: int, own: List[int]) -> Optional[CutVoice]:
    """Track `t` as it stands, its repeats written out; None where the
    orderlist does not hold them."""
    from ..vibrato_phase import GT_MAX_SONG_LEN
    plays = _vw_plays(song, t)
    if not plays:
        return None
    back = max((k for k, p in enumerate(plays) if p.first), default=0)
    voice = CutVoice([(own[p.pattern], _VW_NO_TRANSPOSE + p.transpose)
                      for p in plays], back, True)
    return voice if _order_entries(voice) < GT_MAX_SONG_LEN else None


def _vw_recut(voices: Dict[int, CutVoice], bodies: List[tuple]
              ) -> Dict[int, CutVoice]:
    """`voices` with every chain of patterns that only ever play one after the
    other cut anew, each pattern as long as the format lets it be; the new
    bodies are appended to `bodies`."""
    after: Dict[int, Set[object]] = {}
    before: Dict[int, Set[object]] = {}
    for t, voice in voices.items():
        plays = voice.plays
        for k, (b, shift) in enumerate(plays):
            # An orderlist's end, the play it goes back to and an orderlist
            # that keeps its bytes stand alone.
            for beside, j, edge in ((after, k + 1, k + 1), (before, k - 1, k)):
                beside.setdefault(b, set()).add(
                    plays[j][0] if voice.free and 0 <= j < len(plays)
                    and edge != voice.restart and plays[j][1] == shift
                    else None)

    def following(b: int) -> Optional[int]:
        one = next(iter(after[b])) if len(after[b]) == 1 else None
        return one if one is not None and before[one] == {b} else None

    chain_of: Dict[int, List[int]] = {}
    for b in after:
        lead = next(iter(before[b])) if len(before[b]) == 1 else None
        if lead is not None and following(lead) == b:
            continue                    # not the first of its chain
        chain = [b]
        while (then := following(chain[-1])) is not None and then != b:
            chain.append(then)
        if len(chain) < 2:
            continue
        cut = [_VwBody()]
        for row in (row for c in chain for row in bodies[c]):
            if not cut[-1].takes(row):
                cut.append(_VwBody())
                cut[-1].takes(row)
        if len(cut) < len(chain):
            chain_of[b] = list(range(len(bodies), len(bodies) + len(cut)))
            bodies += [tuple(body.rows) for body in cut]
            for c in chain[1:]:
                chain_of[c] = []
    out = {}
    for t, voice in voices.items():
        plays, back = [], 0
        for k, (b, shift) in enumerate(voice.plays):
            if k == voice.restart:
                back = len(plays)
            plays += [(c, shift) for c in chain_of.get(b, [b])]
        out[t] = voice._replace(plays=plays, restart=back)
    return out


def _vw_data_bytes(song: _RsSong) -> int:
    """What the packed song's data takes: patterns with their end marks and
    addresses, orderlists with theirs, records and tables."""
    return (sum(packed_pattern_size(pattern_rows(p)) + 3
                for p in song.patterns)
            + sum(len(track) + 2 for track in song.tracks)
            + _VW_RECORD_BYTES * len(song.records)
            + 2 * sum(map(len, song.tables)))


def _vw_write(song: _RsSong, lanes: List[_VwLane],
              laid: Dict[Tuple[int, int], Dict[int, _VwEntry]]
              ) -> Optional[_RsSong]:
    """`song` with the entries on their rows, or None where the format does
    not hold it: patterns are joined until it does (`pulse_recut.
    fold_patterns`; a pattern boundary has no sound), and the ones nothing
    plays any more are left out."""
    from ..patterns import (GT_END_PATTERN, GT_ORDER_RESTART, GT_REPEAT,
                            MAX_PATTERNS)
    from ..vibrato_phase import GT_MAX_SONG_LEN
    table = list(song.tables[3])
    # An orderlist that takes no command is the one the format holds.
    kept = (getattr(song, "short", None) or song)
    bodies: List[tuple] = []
    numbers: Dict[tuple, int] = {}

    def index(entry: _VwEntry) -> int:
        if entry not in table:
            table.append(entry)
        return table.index(entry) + 1

    def number(rows: Sequence[tuple]) -> int:
        body = tuple(map(tuple, rows))
        if body not in numbers:
            numbers[body] = len(bodies)
            bodies.append(body)
        return numbers[body]

    own = [number(pattern_rows(p)) for p in song.patterns]
    entries: Dict[int, Dict[int, Dict[int, Tuple[int, int]]]] = {}

    def put(i: int, x: int, command: Tuple[int, int]) -> None:
        row = lanes[i].rows[x]
        entries.setdefault(i, {}).setdefault(row.play, {})[row.row] = command

    for (i, _j), path in laid.items():
        for x, entry in path.items():
            row = lanes[i].rows[x]
            put(i, x, (CMD_VIBRATO, index(entry)))
            if row.cmd:
                put(*row.spare, (row.cmd, row.data))
    voices: Dict[int, CutVoice] = {}
    for i, rows_of in entries.items():
        voice = _vw_order(lanes[i], rows_of, own, number)
        voices[lanes[i].track] = voice
    ends = [t.index(GT_ORDER_RESTART) for t in kept.tracks]
    # The other orderlists keep their bytes and only hold their patterns;
    # where the song is over the format, theirs are joined too.
    held = {t: CutVoice([(own[b], 0) for b in track[:end] if b < GT_REPEAT],
                        0, False)
            for t, (track, end) in enumerate(zip(kept.tracks, ends))
            if t not in voices}
    opened = {t: _vw_spelled(kept, t, own) for t in held}
    opened = {t: voice for t, voice in opened.items() if voice is not None}
    for more in ({}, opened):
        joined, written = list(bodies), {*voices, *more}
        got = fold_patterns(_vw_recut({**held, **voices, **more}, joined)
                            if more else {**held, **voices},
                            joined, MAX_PATTERNS)
        if got is not None:
            break
    else:
        return None
    out = _rs_copy(song)
    out.tables[3] = table
    used = sorted({b for v in got.values() for b, _s in v.plays})
    slot = {b: k for k, b in enumerate(used)}
    out.patterns = [[x for row in joined[b] for x in row]
                    + [GT_END_PATTERN, 0, 0, 0] for b in used]
    for t, (track, end) in enumerate(zip(kept.tracks, ends)):
        out.tracks[t] = (_vw_track(got[t], slot) if t in written else
                         bytes(slot[own[b]] if b < GT_REPEAT else b
                               for b in track[:end]) + track[end:])
        if t in written and len(out.tracks[t]) - 2 > GT_MAX_SONG_LEN:
            return None
    return out if _vw_data_bytes(out) <= _VW_DATA_ROOM else None


def _vw_lanes(song: _RsSong, sid: SidFile, det: Detection, m: int
              ) -> List[_VwLane]:
    from .. import vibrato_phase as vp
    from .tempo import find_song_speeds
    from .vibrato_resync import _vr_lanes
    speeds = find_song_speeds(sid, det)
    swings = _vr_lanes(song, sid, det, m)
    if swings is None or speeds is None:
        return []
    blob = song.blob()
    pats = vp._layout(blob)[3]
    out = []
    for sub in range(len(song.tracks) // 3):
        starts = vp.our_row_starts(blob, song.tracks[3 * sub:3 * sub + 3],
                                   pats, m * speeds.frames_for(sub))
        for v in range(3):
            lane = _vw_lane(song, sid, det, m, 3 * sub + v,
                            swings[3 * sub + v],
                            None if starts is None else starts[v])
            if lane is not None:
                out.append(lane)
    for sub in range(len(song.tracks) // 3):
        _vw_spare(out, [i for i, lane in enumerate(out)
                        if lane.track // 3 == sub],
                  {i for i, lane in enumerate(out)
                   if not _vw_holds(song, lane)})
    return out


def _vw_holds(song: _RsSong, lane: _VwLane) -> bool:
    """Whether the format holds the orderlist of a voice whose passes are
    written out, which is what it costs to have it say a tempo."""
    if lane.track not in getattr(song, "restarts", ()):
        return True
    bodies = [tuple(map(tuple, pattern_rows(p))) for p in song.patterns]
    voice = CutVoice([(p.pattern, _VW_NO_TRANSPOSE + p.transpose)
                      for p in lane.plays],
                     next(k for k, p in enumerate(lane.plays) if p.first),
                     True)
    alone = _vw_recut({lane.track: voice}, bodies)
    return fold_patterns(alone, bodies, len(lane.plays)) is not None


def _vw_spare(lanes: List[_VwLane], voices: List[int],
              full: Sequence[int] = ()) -> None:
    """Point the tempo commands under a subtune's swings at a voice with an
    empty command on the same tick 0. A tempo below `$80` is all voices',
    whichever says it: every voice reads it on the next call. That holds on
    every lap only where the two orderlists come round together. An empty
    command that ends a slide or a tie says something, and stays; so does the
    tempo on the row a lap opens with, which is the subtune's clock. Nor does
    a voice of `full` take one: its orderlist has no room to be written."""
    wanted = [(i, x) for i in voices for j, sw in enumerate(lanes[i].swings)
              if sw is not None and sw.speeds
              for x in range(*lanes[i].spans[j])
              if x not in (0, lanes[i].back)
              and lanes[i].rows[x].cmd == CMD_SETTEMPO
              and lanes[i].rows[x].data < 0x80]
    offers: Dict[int, List[Tuple[_VwRow, Tuple[int, int]]]] = {}
    for k in (k for k in voices if k not in full):
        lane = lanes[k]
        taken = {x for j, sw in enumerate(lane.swings)
                 if sw is not None and sw.speeds for x in range(*lane.spans[j])}
        blank, running = set(), 0
        for x, row in enumerate(lane.rows):
            note = GT_FIRST_NOTE <= row.cell <= GT_LAST_NOTE
            if row.cmd == 0 and (note or not running) and x not in taken:
                blank.add(x)
            if note or row.cmd <= CMD_VIBRATO:
                running = row.cmd if row.cmd <= CMD_VIBRATO else 0
        offers[k] = [(lanes[i].rows[x], (k, x)) for i, x in wanted
                     if i != k and x in blank and lane.back == lanes[i].back
                     and lane.starts[-1] == lanes[i].starts[-1]
                     and lane.starts[x] == lanes[i].starts[x]]
    best = max(offers, key=lambda k: (len(offers[k]), -k), default=None)
    for row, at in offers.get(best, ()):
        row.spare = at


def _vw_fit(song: _RsSong, lanes: List[_VwLane], start: int = 0
            ) -> Optional[Tuple[_RsSong, dict, float]]:
    """The song with the swings the format holds, what is laid and the gain:
    voice by voice, the one that stands furthest off a row first, and of a
    voice whose patterns are too many the plays that gain most. Where a loop's
    passes are written out the subtune `start` comes before the others: they do
    not all have the room."""
    planner = _VwPlanner(lanes)
    table = song.tables[3]

    def nearer(gains: Dict[Tuple[int, int], float]) -> float:
        """By the row, so that a short subtune weighs what a long one does."""
        return sum(gain / len(lanes[i].rows) for (i, _j), gain in
                   gains.items())

    of_lane: Dict[int, Set[Tuple[int, int]]] = {}
    alone: Dict[int, float] = {}
    worth: Dict[int, Dict[int, float]] = {}
    for i, lane in enumerate(lanes):
        mine = {(i, j) for j, s in enumerate(lane.swings)
                if s is not None and s.speeds}
        if not mine:
            continue
        laid, gains = planner.plan(mine)
        if not laid:
            continue
        of_lane[i] = set(laid)
        alone[i] = nearer(gains)
        worth[i] = {}
        for at, path in laid.items():
            for play in {lane.rows[x].play for x in path}:
                worth[i][play] = worth[i].get(play, 0.0) + gains[at]
    held: Set[Tuple[int, int]] = set()
    best: Optional[Tuple[_RsSong, dict, float]] = None
    percent = 0
    late = {i for i, lane in enumerate(lanes)
            if hasattr(song, "restarts") and lane.track // 3 != start}
    for i in sorted(alone, key=lambda i: (i in late, -alone[i], i)):
        lane = lanes[i]
        ranked = sorted(worth[i], key=lambda play: (-worth[i][play], play))
        few, many = 0, len(ranked)
        plays = many
        while many > few:
            # The most plays that fit, the ones that gain most first.
            on = set(ranked[:plays])
            mine = {(k, j) for k, j in of_lane[i]
                    if all(row.play in on
                           for row in lane.rows[slice(*lane.spans[j])])}
            (laid, gains), step = planner.within(held | mine, table, percent)
            out = _vw_write(song, lanes, laid) if laid else None
            total = nearer(gains)
            if out is not None and (best is None or total > best[2]):
                best, taken, rung = (out, laid, total), held | mine, step
                few = plays
            else:
                many = plays - 1
            plays = (few + many + 1) // 2
        if few:
            held, percent = taken, rung
    return best


def vibrato_by_rows(blob: bytes, sid: SidFile, det: Detection, multiplier: int,
                    log=None) -> bytes:
    """`blob` with the duration-gated classic vibrato on its rows' command
    column (module docstring). Unchanged where the player is another, a frame
    is one call, or no swing comes nearer."""
    from .. import vibrato_phase as vp
    from .vibrato_resync import _vr_ages
    m = max(1, multiplier)
    if m < 2 or det.vibrato_offset is None or not (
            vp._duration_gate(sid, det) or _vr_ages(det)):
        return bytes(blob)
    song = _rs_read(blob)
    if song is None:
        return bytes(blob)
    before = len(song.tables[3]), len(song.patterns)
    pinned = song.tables[0]
    song = later_passes(_vw_unpin(song), sid, det, m)
    lanes = _vw_lanes(song, sid, det, m)
    mapped = vp.START_SONG.get(sid.name)
    start = (mapped[1] if mapped else max(0, sid.start_song - 1))
    got = _vw_fit(song, lanes, start) if lanes else None
    if got is None:
        return bytes(blob)
    out, laid, _gain = got
    if sid.name not in _VW_FIRST_READING:
        _vw_repin(out, pinned, lanes, laid)
    if log is not None:
        rows = sum(map(len, laid.values()))
        swings = sum(bool(s and s.speeds) for lane in lanes
                     for s in lane.swings)
        log(f"Vibrato by rows.........: CMD_VIBRATO on {rows} row(s) of "
            f"{len(laid)} of {swings} swing(s), "
            f"{len(out.tables[3]) - before[0]} speed entry(ies), "
            f"{before[1]} -> {len(out.patterns)} patterns")
    return out.blob()

"""The per-tick pitch of a player behind an entered gate, as programs.

A play routine that opens with an outer gate (`DEC outer / BPL / LDA #skip /
STA outer / RTS`) runs its voices on `skip` calls of every `skip + 1`. Ninja's
is 3 of 4 (`$C806`), under a speed counter of three passing calls, so a row is
four frames and three TICKS: the note's own frame, the next, a frame on which
nothing runs, and a third tick. Two of its effects step a tick at a time, and
Goattracker's own steps a call at a time:

* **the global triangle** (`convert(gate_swing=)`). `$C811 INC $CC58` counts
  ticks for the whole tune and `$C9A0` folds it, 0 1 2 3 3 2 1 0, into so many
  depths ABOVE the note, on every tick but the fetch's, where the bare note
  sounds. `CMD_VIBRATO` swings about the note, from a phase of its own and on
  every call. `triangle_swing` writes the same swing for the players that run
  every frame.
* **the slide** (`convert(gate_slide=)`). `$CA97` adds the event's step on
  every tick after the fetch, the event's first row included. The row command
  starts on the second row, runs on `calls - 1` of its calls and carries the
  step stretched by calls over ticks to make up for it.

**What is written.** On the finished song, a copy of the note's instrument
with no vibrato of its own whose wavetable program is the player's pitch call
by call (a note sounds on the call after its tick 0, `call_phase.ONSET_CALL`,
and a program runs on every call up to the next note's tick 0):

* a swing is the record's own waveform changes, a move a tick, and a jump into
  the loop of its depth: ticks of one row times the fold's eight, 24 ticks and
  32 calls on Ninja, entered at the note's own counter value;
* a slide is one `$F1`/`$F2` a tick up to the next fetch, and the notes it runs
  over: Ninja's are all tied (`$BF` events: no attack), so a row's tie, which
  puts the voice back on its note on every call the program leaves it, holds
  the command column the program would be named in. A `CMD_SETWAVEPTR` on the
  row before names it, and it sounds the tied note itself (a relative note of
  0 writes the pitch and no gate). A slide that opens on an attack is a copy
  of the instrument, and one tied to another slide runs on into it.

A wavetable row holds a waveform or a move. Where the player does both on one
call, the row that writes the waveform leaves the pitch alone and the PATTERN
row's command makes the move: it runs on every call the program neither writes
a note nor runs a command, so the program's other calls of that row are moves
of nothing. A note whose rows carry something else gets the waveform first and
the move on the next call; so does the last unit of a move of three.

The counter value is the player's: the tick a row is fetched on
(`vibrato_phase.EntryClock`) plus what the counter held. A loop that comes
round on another value is left alone. No number here is fitted.

**What stays as it was.** A note whose program moves the pitch or loops; one
under a tie, a wavetable pointer or a command the program would run beside;
one whose depth the player's own shift takes to nothing; and, heaviest first,
what the wavetable has no room for.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from math import lcm
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from ..detect import Detection
from ..sidfile import SidFile
from .constants import (CMD_SETTEMPO, CMD_SETWAVEPTR, CMD_TONEPORTA,
                        CMD_VIBRATO, GT_FIRST_NOTE, GT_LAST_NOTE,
                        GT_MAX_INSTRUMENTS, GT_MAX_TABLELEN, GT_WAVE_FIRST_CMD,
                        GT_WAVE_JUMP, GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE,
                        SPEED_NOTE_RELATIVE, WAVECMD_PORTADOWN,
                        WAVECMD_PORTAUP)
from .pulse import pattern_rows
from .pulse_recut import CutVoice, fold_patterns
from .pulse_resync import _RsSong, _rs_copy, _rs_read
from .triangle_swing import TS_PERIOD, fold

_GK_WAVE, _GK_VIB, _GK_VIB_DELAY, _GK_NAME = 2, 5, 6, 9
_GK_UP, _GK_DOWN = 1, 2                 # gcommon.h CMD_PORTAUP, CMD_PORTADOWN
_GK_PITCH = frozenset({_GK_UP, _GK_DOWN, CMD_TONEPORTA, CMD_SETWAVEPTR})
Row = Tuple[int, int]


class _GkNote(NamedTuple):
    track: int
    at: int                             # the track's row, counted over a lap
    rows: int                           # up to the next note
    instr: int
    group: tuple                        # ("swing", shift, counter, whether
    #                                     its rows have to carry a command)


class _GkSlide(NamedTuple):
    """Consecutive slides of one voice, each but the first tied."""
    track: int
    at: int
    rows: int                           # of all of them
    instr: int
    lead: bool                          # the first is tied too: named on the
    #                                     row before it
    steps: tuple                        # ((signed step, rows), ...)
    runs_out: bool                      # a tied note follows: its tick 0 runs
    #                                     the program


def _gk_hold(calls: int) -> List[Row]:
    """`calls` calls that change nothing (a delay row lasts value + 1)."""
    rows = []
    while calls > 0:
        n = min(calls, GT_WAVE_LAST_DELAY + 1)
        rows.append((n - 1, GT_WAVE_NO_NOTE))
        calls -= n
    return rows


def wave_changes(wave: List[Row], start: int, calls: int
                 ) -> Optional[Dict[int, int]]:
    """{call after tick 0: waveform} where a program's waveform changes, or
    None where it moves the pitch, runs a command or loops."""
    out: Dict[int, int] = {}
    t, last = 1, None
    while t <= calls:
        if not 1 <= start <= len(wave):
            return None
        left, right = wave[start - 1]
        if left == GT_WAVE_JUMP:
            return out if not right else None
        if left >= GT_WAVE_FIRST_CMD or right not in (0, GT_WAVE_NO_NOTE):
            return None
        if left <= GT_WAVE_LAST_DELAY:
            t += left + 1
        else:
            if left != last:
                out[t] = last = left
            t += 1
        start += 1
    return out


class _GkTable:
    """The wavetable and the speed table being filled."""

    def __init__(self, song: _RsSong) -> None:
        self.wave, self.speeds = list(song.tables[0]), list(song.tables[3])

    def speed(self, left: int, right: int) -> int:
        if (left, right) not in self.speeds:
            if len(self.speeds) >= GT_MAX_TABLELEN:
                raise OverflowError("speed table")
            self.speeds.append((left, right))
        return self.speeds.index((left, right)) + 1

    def place(self, rows: List[Row]) -> int:
        if len(self.wave) + len(rows) > GT_MAX_TABLELEN:
            raise OverflowError("wavetable")
        self.wave += rows
        return len(self.wave) - len(rows) + 1


class _GkSwing:
    """The loops of one song: `ticks` a row, `at(j)` the call tick `j` of a
    note starts on, counted from its first."""

    def __init__(self, table: _GkTable, ticks: int,
                 at: Callable[[int], int]) -> None:
        self.table, self.ticks, self.at = table, ticks, at
        self.row_calls = at(ticks)
        self.length = lcm(ticks, TS_PERIOD)
        # {(shift, counter on tick 0): {call: row}}
        self.loops: Dict[Tuple[int, int], Dict[int, int]] = {}

    def move(self, shift: int, units: int) -> Row:
        """One row that moves `units` (1 or 2) depths of `shift`."""
        return (WAVECMD_PORTAUP if units > 0 else WAVECMD_PORTADOWN,
                self.table.speed(SPEED_NOTE_RELATIVE,
                                 shift + 2 - abs(units)))

    def loop(self, shift: int, counter: int) -> Tuple[Dict[int, int], int]:
        """({call of the loop: the row that starts on it}, its calls) of a
        loop whose tick 0 opens a row on `counter`."""
        calls = self.at(self.length)
        for turn in range(0, self.length, self.ticks):
            held = self.loops.get((shift, (counter - turn) % TS_PERIOD))
            if held is not None:
                by = self.at(turn)
                return {(c - by) % calls: r for c, r in held.items()}, calls
        rows: List[Row] = []
        start: Dict[int, int] = {}
        still = 0

        def wait() -> None:
            nonlocal still
            if still:
                start[call - still] = len(rows)
                rows.extend(_gk_hold(still))
                still = 0
        call = 0
        for j in range(self.length):
            was, now = fold(counter + j - 1), fold(counter + j)
            if was != now:
                wait()
                start[call] = len(rows)
                rows.append((0, 0) if not now
                            else self.move(shift, now - was))
                call += 1
            left = self.at(j + 1) - call
            still += left
            call += left
        wait()
        top = self.table.place(rows + [(GT_WAVE_JUMP,
                                        len(self.table.wave) + 1)])
        at = {c: top + r for c, r in start.items()}
        self.loops[shift, counter % TS_PERIOD] = at
        return at, calls

    def clash(self, waves: Dict[int, int], counter: int) -> bool:
        """Whether a waveform changes on a call the swing moves on."""
        return any(
            call == self.at(j) + 1 and fold(counter + j)
            and fold(counter + j) != (fold(counter + j - 1) if j > 1 else 0)
            for call in waves for j in range(1, call + 1))

    def program(self, waves: Dict[int, int], shift: int, counter: int,
                free: bool) -> Tuple[int, Dict[int, Row]]:
        """The program of a note fetched on `counter`, on the waveforms
        `waves` (`wave_changes`), and the commands it wants on the note's rows
        (none without `free`): {row: (command, speed row)}."""
        loop, calls = self.loop(shift, counter)
        due: set = set()
        barred: set = set() if free else set(range(max(waves) + 1))
        while True:
            rows, asks, late = self._rows(waves, shift, counter, loop, calls,
                                          due, barred)
            if late is not None:
                barred.add(late)
                due = set()
            elif set(asks) == due:
                return self.table.place(rows), asks
            else:
                due = set(asks)

    def _rows(self, waves: Dict[int, int], shift: int, counter: int,
              loop: Dict[int, int], calls: int, due: set, barred: set
              ) -> Tuple[List[Row], Dict[int, Row], Optional[int]]:
        """`program`'s rows where the pattern rows `due` carry a command of
        the program's and those of `barred` cannot; and the row whose command
        would run on a second call, where one would."""
        rows: List[Row] = [(waves[1], 0)]
        asks: Dict[int, Row] = {}
        call, tick, at, last = 2, 0, 0, max(waves)
        while True:
            while self.at(tick + 1) <= call - 1:
                tick += 1
            before = fold(counter + tick - (self.at(tick) == call - 1))
            row = call // self.row_calls
            if (tick and call > last and at == before and row > max(
                    due, default=-1) and (call - 1) % calls in loop):
                rows.append((GT_WAVE_JUMP, loop[(call - 1) % calls]))
                return rows, asks, None
            want = fold(counter + tick) if tick else 0
            units = max(-2, min(2, want - at))
            if call in waves:
                back = not want and at
                if units and want and row not in barred and row not in asks \
                        and call % self.row_calls:
                    # The row's command moves on the one call of the row
                    # that writes no note and runs no command of its own.
                    left, speed = self.move(shift, units)
                    asks[row] = left - GT_WAVE_FIRST_CMD, speed
                    at += units
                elif row in due and not back and call % self.row_calls:
                    return rows, asks, row
                rows.append((waves[call], 0 if back else GT_WAVE_NO_NOTE))
                at = 0 if back else at
            elif units:
                rows.append(self.move(shift, units) if want else (0, 0))
                at = at + units if want else 0
            elif row in due:
                rows.append((WAVECMD_PORTAUP, self.table.speed(0, 0)))
            elif (rows[-1][0] < GT_WAVE_LAST_DELAY
                  and rows[-1][1] == GT_WAVE_NO_NOTE):
                rows[-1] = rows[-1][0] + 1, GT_WAVE_NO_NOTE
            else:
                rows += _gk_hold(1)
            call += 1


class _GkSlides:
    """The slide programs of one song, on `_GkSwing`'s clock."""

    def __init__(self, table: _GkTable, ticks: int,
                 at: Callable[[int], int]) -> None:
        self.table, self.ticks, self.at = table, ticks, at
        self.row_calls = at(ticks)
        # {(steps, runs_out): the row its first tied note sounds on}
        self.tails: Dict[tuple, int] = {}

    def program(self, waves: Optional[Dict[int, int]], steps: tuple,
                runs_out: bool) -> int:
        """The program of `steps`: from the lead row's tick 0 without `waves`
        (tied), else from an attack's first call on those waveforms."""
        table = self.table
        base = len(table.wave) + 1
        out: List[Row] = []
        tails: Dict[tuple, int] = {}

        def hold(calls: int) -> None:
            if (calls and out and out[-1][1] == GT_WAVE_NO_NOTE
                    and out[-1][0] < GT_WAVE_LAST_DELAY):
                out[-1] = out[-1][0] + 1, GT_WAVE_NO_NOTE
                calls -= 1
            out.extend(_gk_hold(calls))
        if waves is None:
            hold(self.row_calls + 1)    # the lead row, this one's tick 0
        for k, (step, rows) in enumerate(steps):
            tied = waves is None or k > 0
            key = steps[k:], runs_out
            if tied:
                if key in self.tails:
                    out.append((GT_WAVE_JUMP, self.tails[key]))
                    break
                tails[key] = base + len(out)
            move = (WAVECMD_PORTAUP if step > 0 else WAVECMD_PORTADOWN,
                    table.speed(abs(step) >> 8, abs(step) & 0xFF))
            due = {self.at(j) + 1 for j in range(1, rows * self.ticks)}
            last = rows * self.row_calls
            goes_on = k + 1 < len(steps) or runs_out
            owed = 0
            for call in range(1, last + goes_on):
                owed += call in due
                if call == 1:
                    out.append((0 if tied else waves[1], 0))
                elif not tied and call in waves:
                    out.append((waves[call], GT_WAVE_NO_NOTE))
                elif owed:
                    out.append(move)
                    owed -= 1
                elif tied and call < self.row_calls:
                    # A wait here would run the row's tie.
                    out.append((WAVECMD_PORTAUP, table.speed(0, 0)))
                else:
                    hold(1)
        else:
            out.append((GT_WAVE_JUMP, 0))
        start = table.place(out)
        self.tails.update(tails)
        return start


class _GkLane(NamedTuple):
    """A track's lap, row by row."""
    where: List[Tuple[int, int]]        # (play, row of its pattern)
    cells: List[tuple]
    transposes: List[int]
    plays: List[Tuple[int, int]]        # (pattern, transpose)
    back: int                           # the play its end goes to


def _gk_lane(song: _RsSong, t: int) -> Optional[_GkLane]:
    from ..patterns import GT_ORDER_RESTART, GT_REPEAT, GT_TRANSPOSE_DOWN
    track = song.tracks[t]
    end = track.index(GT_ORDER_RESTART)
    first: Dict[int, int] = {}
    plays: List[Tuple[int, int]] = []
    shift, repeat = 0, 1
    for i, b in enumerate(track[:end]):
        first[i] = len(plays)
        if b >= GT_TRANSPOSE_DOWN:
            shift = b - 0xF0
        elif b >= GT_REPEAT:
            repeat = b - GT_REPEAT + 1
        elif b < len(song.patterns):
            plays += [(b, shift)] * repeat
            repeat = 1
        else:
            return None
    if not plays:
        return None
    where, cells, transposes = [], [], []
    for k, (b, s) in enumerate(plays):
        for r, row in enumerate(pattern_rows(song.patterns[b])):
            where.append((k, r))
            cells.append(tuple(row))
            transposes.append(s)
    return _GkLane(where, cells, transposes, plays,
                   first.get(track[end + 1] if end + 1 < len(track) else 0, 0))


def _gk_is_note(cell: tuple) -> bool:
    return GT_FIRST_NOTE <= cell[0] <= GT_LAST_NOTE


def _gk_swings(t: int, lane: _GkLane, song: _RsSong, sid: SidFile,
               det: Detection, swings: _GkSwing, first: int
               ) -> List[_GkNote]:
    """The notes of a track the player swings. `first` is the counter on the
    tick of the track's first row."""
    from ..unison_vibrato import _vibrato_byte
    from .skydive import window_vibrato
    gate = det.triangle_gate or TS_PERIOD
    out = []
    for a, end, live in _gk_events(lane):
        cells = lane.cells[a:end]
        if (not 1 <= live <= len(song.records) or end - a - 1 < gate
                or any(c[2] in _GK_PITCH for c in cells)
                or any(c[1] for c in cells[1:])
                or end < len(lane.cells)
                and lane.cells[end][2] == CMD_TONEPORTA):
            continue
        shift = _vibrato_byte(bytes(song.records[live - 1][_GK_NAME:]))
        waves = wave_changes(song.tables[0],
                             song.records[live - 1][_GK_WAVE],
                             swings.row_calls * (end - a))
        if (shift and waves and 1 in waves and window_vibrato(
                sid, shift, cells[0][0] - GT_FIRST_NOTE + lane.transposes[a],
                0) is not None):
            counter = (first + a * swings.ticks) % TS_PERIOD
            free = all(c[2] in (0, CMD_VIBRATO) for c in cells)
            out.append(_GkNote(t, a, end - a, live, (
                "swing", shift, counter,
                free and swings.clash(waves, counter))))
    return out


def _gk_events(lane: _GkLane) -> List[Tuple[int, int, int]]:
    """(row, the next note's row, instrument) of each note of a lap."""
    marks = [a for a, cell in enumerate(lane.cells) if _gk_is_note(cell)]
    out, live, k = [], 0, 0
    for a, cell in enumerate(lane.cells):
        live = cell[1] or live
        if k < len(marks) and marks[k] == a:
            k += 1
            out.append((a, marks[k] if k < len(marks) else len(lane.cells),
                        live))
    return out


def _gk_slides(t: int, lane: _GkLane, song: _RsSong, row_calls: int,
               multiplier: int, steps_read: List[int]) -> List[_GkSlide]:
    """The slides of a track, joined where one is tied to the next.
    `steps_read`: the player's own steps, in the speed table's order."""
    from ..patterns import _scaled_step
    speeds, events = song.tables[3], _gk_events(lane)
    loop = next(a for a, (k, _r) in enumerate(lane.where) if k == lane.back)

    def step(a: int, end: int, live: int) -> Optional[int]:
        """The player's step of the event on rows `a` .. `end`, signed."""
        rest = lane.cells[a + 1:end]
        said = {c[2:] for c in rest}
        if (len(said) != 1 or any(c[1] for c in rest)
                or not 1 <= live <= len(song.records)
                or song.records[live - 1][_GK_VIB]):
            return None
        cmd, arg = next(iter(said))
        own = lane.cells[a][2:]
        if (cmd not in (_GK_UP, _GK_DOWN) or not 1 <= arg <= len(speeds)
                or own not in ((0, 0), (CMD_TONEPORTA, 0), (cmd, arg))):
            return None
        # Later passes add entries of their own behind the slides'.
        size = steps_read[arg - 1] if arg <= len(steps_read) else 0
        if not 0 < size < 0x8000 or tuple(speeds[arg - 1]) != tuple(
                _scaled_step(size, multiplier, row_calls)):
            return None
        return size if cmd == _GK_UP else -size

    out: List[_GkSlide] = []
    k = 0
    while k < len(events):
        first, k0 = events[k][0], k
        steps = []
        while k < len(events):
            a, end, live = events[k]
            tied = lane.cells[a][2] == CMD_TONEPORTA
            got = step(a, end, live)
            if got is None or steps and not tied:
                break
            steps.append((got, end - a))
            k += 1
        if not steps:
            k += 1
            continue
        lead = lane.cells[first][2] == CMD_TONEPORTA
        end = events[k - 1][1]
        if first < loop < end or lead and first == loop:
            continue                    # entered from two places
        if lead:
            # Named on the row before: it has to be a row of its own, past
            # the last thing the voice's own program does.
            before = events[k0 - 1] if k0 else None
            if (before is None or first - 1 == before[0]
                    or lane.cells[first - 1][2:] != (0, 0)
                    or not 1 <= before[2] <= len(song.records)):
                continue
            waves = wave_changes(
                song.tables[0], song.records[before[2] - 1][_GK_WAVE],
                row_calls * (first - before[0]))
            if waves is None or (max(waves, default=0)
                                 >= row_calls * (first - 1 - before[0])):
                continue
        nxt = lane.cells[end] if end < len(lane.cells) else None
        out.append(_GkSlide(t, first, end - first, events[k0][2], lead,
                            tuple(steps), nxt is not None
                            and nxt[2:] == (CMD_TONEPORTA, 0)))
    return out


def _gk_track(plays: List[Tuple[int, int]], restart: int,
              slot: Dict[int, int]) -> bytes:
    from .call_pitch import _cp_track
    return _cp_track(CutVoice(plays, restart, False), slot)


def _gk_write(song: _RsSong, lanes: Dict[int, _GkLane],
              named: Dict[Tuple[int, int], int],
              commands: Dict[Tuple[int, int], Row], taken: list
              ) -> Optional[_RsSong]:
    """`song` with each note of `named` ((track, row): instrument) on it, each
    of `commands` ((track, row): (command, data)) in its column, and the
    commands gone that would run beside a program of `taken`."""
    from ..patterns import (GT_END_ROW, GT_ORDER_RESTART, GT_REPEAT,
                            MAX_PATTERNS)
    from ..vibrato_phase import GT_MAX_SONG_LEN
    quiet = {(n.track, n.at + i) for n in taken for i in range(n.rows)}
    bodies: List[tuple] = []
    numbers: Dict[tuple, int] = {}

    def number(rows) -> int:
        body = tuple(map(tuple, rows))
        if body not in numbers:
            numbers[body] = len(bodies)
            bodies.append(body)
        return numbers[body]

    own = [number(pattern_rows(p)) for p in song.patterns]
    voices: Dict[int, CutVoice] = {}
    written = {t for t, _a in [*named, *commands]}
    for t, track in enumerate(song.tracks):
        if t not in written:
            end = track.index(GT_ORDER_RESTART)
            voices[t] = CutVoice([(own[b], 0) for b in track[:end]
                                  if b < GT_REPEAT], 0, False)
            continue
        lane = lanes[t]
        cells = [list(c) for c in lane.cells]
        loop = next(a for a, (k, _r) in enumerate(lane.where)
                    if k == lane.back)
        live = now = 0
        says: Dict[int, int] = {}
        # The second lap enters the loop on what the first one left.
        for a in [*range(len(cells)), *range(loop, len(cells))]:
            cell = lane.cells[a]
            live = cell[1] or live
            if not _gk_is_note(cell):
                now = cell[1] or now
                continue
            want = named.get((t, a), live)
            if cell[1] or want != now or a in says:
                if says.setdefault(a, want) != want:
                    return None
            now = want
        for a, instr in says.items():
            cells[a][1] = instr
        for a in range(len(cells)):
            if (t, a) in quiet and cells[a][2] in (_GK_UP, _GK_DOWN,
                                                   CMD_VIBRATO):
                cells[a][2] = cells[a][3] = 0
            cells[a][2:] = commands.get((t, a), cells[a][2:])
        rows_of: Dict[int, list] = defaultdict(list)
        for (k, _r), cell in zip(lane.where, cells):
            rows_of[k].append(cell)
        voices[t] = CutVoice([(number(rows_of[k]), 0xF0 + s)
                              for k, (_b, s) in enumerate(lane.plays)],
                             lane.back, False)
    folded = fold_patterns(voices, bodies, MAX_PATTERNS)
    if folded is None:
        return None
    from .constants import PACKED_PATTERN_LIMIT
    from .pulse import packed_pattern_size
    out = _rs_copy(song)
    used = sorted({b for v in folded.values() for b, _s in v.plays})
    if any(packed_pattern_size(bodies[b]) > PACKED_PATTERN_LIMIT
           for b in used if b >= len(set(own))):
        return None
    slot = {b: k for k, b in enumerate(used)}
    out.patterns = [[x for row in bodies[b] for x in row] + GT_END_ROW
                    for b in used]
    for t, track in enumerate(song.tracks):
        if t in written:
            out.tracks[t] = _gk_track(folded[t].plays, folded[t].restart, slot)
            if len(out.tracks[t]) - 2 > GT_MAX_SONG_LEN:
                return None
        else:
            end = track.index(GT_ORDER_RESTART)
            out.tracks[t] = bytes(slot[own[b]] if b < GT_REPEAT else b
                                  for b in track[:end]) + track[end:]
    return out


def _gk_key(n) -> tuple:
    """What a note's program is chosen by: (instrument, or 0 for one a row
    names, whether a row names it, the program)."""
    if isinstance(n, _GkNote):
        return n.instr, False, n.group
    return (0 if n.lead else n.instr, n.lead,
            ("slide", n.steps, n.runs_out))


def gate_tick_programs(blob: bytes, sid: SidFile, det: Detection,
                       multiplier: int, swing: bool,
                       slide: Optional[List[int]],
                       log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with the gated player's triangle (`swing`) and slides (`slide`:
    its steps as the decoder read them, `convert`'s `slide_steps`) stepped on
    its ticks (module docstring). Unchanged where the player enters
    no gate, a row is no whole number of calls, or nothing fits."""
    from ..vibrato_phase import _entry_clock, entry_grid, read_subtune
    from .arpeggio import frame_counter_base
    from .skydive import triangle_counter
    song = _rs_read(blob)
    read = read_subtune(blob, sid) if song is not None else None
    if song is None or read is None:
        return bytes(blob)
    init, sub = read
    clock = _entry_clock(sid, init)
    grid = entry_grid(clock, multiplier) if clock is not None else None
    if clock is None or grid is None:
        return bytes(blob)
    ticks, row_calls = clock.frames, grid.at(clock.frames)
    counter = triangle_counter(sid) if det.triangle_vibrato else None
    base = None if counter is None else frame_counter_base(sid, counter)
    swing = swing and base is not None
    tracks = range(3 * sub, 3 * sub + 3)
    lanes = {t: lane for t in tracks
             if (lane := _gk_lane(song, t)) is not None}
    if any(c[2] == CMD_SETTEMPO and c[3] & 0x7F != row_calls
           for lane in lanes.values() for c in lane.cells):
        return bytes(blob)              # a row of another length
    notes: list = []
    table = _GkTable(song)
    swings = _GkSwing(table, ticks, grid.at)
    slides = _GkSlides(table, ticks, grid.at)
    for t, lane in lanes.items():
        if swing:
            lap = sum(k >= lane.back for k, _r in lane.where)
            if not lap * ticks % TS_PERIOD:
                notes += _gk_swings(t, lane, song, sid, det, swings,
                                    base + clock.inner)
        if slide:
            notes += _gk_slides(t, lane, song, row_calls, max(1, multiplier),
                                slide)
    weight: Counter = Counter()
    longest: Dict[tuple, int] = {}
    for n in notes:
        key = _gk_key(n)
        weight[key] += n.rows
        longest[key] = max(n.rows, longest.get(key, 0))
    records = [bytearray(r) for r in song.records]
    programs: Dict[tuple, Tuple[int, Dict[int, Row]]] = {}
    clones: Dict[tuple, int] = {}
    # {key: its wavetable row, the commands on the note's rows}
    laid: Dict[tuple, Tuple[int, Dict[int, Row]]] = {}
    full = 0
    for key in sorted(weight, key=lambda k: (-weight[k], str(k))):
        instr, lead, group = key
        rec = song.records[instr - 1] if instr else None
        waves = (None if lead else wave_changes(
            song.tables[0], rec[_GK_WAVE], row_calls * longest[key]))
        if not lead and (not waves or 1 not in waves):
            continue
        same = tuple(sorted(waves.items())) if waves else None, group
        keep = (len(table.wave), len(table.speeds), dict(swings.loops),
                dict(slides.tails))
        try:
            if not lead and len(records) >= GT_MAX_INSTRUMENTS - 1:
                raise OverflowError("instruments")
            if same not in programs:
                programs[same] = (
                    swings.program(waves, *group[1:]) if group[0] == "swing"
                    else (slides.program(waves, *group[1:]), {}))
        except OverflowError:
            del table.wave[keep[0]:], table.speeds[keep[1]:]
            swings.loops, slides.tails = keep[2:]
            full += weight[key]
            continue
        laid[key] = programs[same]
        if not lead:
            clone = bytearray(rec)
            clone[_GK_WAVE] = programs[same][0]
            clone[_GK_VIB] = clone[_GK_VIB_DELAY] = 0
            records.append(clone)
            clones[key] = len(records)
    taken = [n for n in notes if _gk_key(n) in laid]
    if not taken:
        return bytes(blob)
    out = _gk_write(
        song, lanes,
        {(n.track, n.at): clones[_gk_key(n)] for n in taken
         if _gk_key(n) in clones},
        {(n.track, n.at - 1): (CMD_SETWAVEPTR, laid[_gk_key(n)][0])
         for n in taken if _gk_key(n) not in clones}
        | {(n.track, n.at + r): ask for n in taken
           for r, ask in laid[_gk_key(n)][1].items() if r < n.rows}, taken)
    if out is None:
        if log:
            log("Gate ticks..............: no room in the patterns")
        return bytes(blob)
    out.records = records
    out.tables[0], out.tables[3] = table.wave, table.speeds
    if log:
        kinds: Counter = Counter()
        for n in taken:
            kinds[_gk_key(n)[2][0]] += len(getattr(n, "steps", "1"))
        log(f"Gate ticks..............: {kinds['swing']} swinging and "
            f"{kinds['slide']} sliding note(s) step on the player's ticks, "
            f"{ticks} in {row_calls} calls; {len(clones)} instrument(s), "
            f"wavetable {len(song.tables[0])} -> {len(table.wave)}, patterns "
            f"{len(song.patterns)} -> {len(out.patterns)}"
            + (f"; no room for {full} row(s) of notes" if full else ""))
    return out.blob()

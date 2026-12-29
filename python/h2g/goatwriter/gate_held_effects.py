"""A drum's fall and an octave arpeggio standing still where the outer gate
skips a call.

A player whose play routine returns at its outer gate (Rasputin `$C012`:
`DEC $C53A / BPL work / LDA $C539 / STA $C53A / JMP exit`) runs none of its
effects on a skipped call. Two of them write the pitch a call at a time:

    LDA effect / AND #$01 / BEQ out     ; the drum
    LDA freqhi,X / BEQ out              ;   the fall stops at zero
    LDA remaining,X / BEQ out           ;   and in the note's last row
    LDA dur,X / AND #$1F / SEC / SBC #$01 / CMP remaining,X
    BCC noise                           ;   the note's first row
    LDA freqhi,X / DEC freqhi,X / STA $D401,Y

    LDA effect / AND #$04 / BEQ out     ; the octave
    LDA counter / AND #$02 / BEQ base   ;   counted by the working calls
    LDA note,X / CLC / ADC #$0C

so on a note's second row to the one before its last the drum falls `$0100` a
WORKING call, the octave turns every other working call, and on the frame the
gate takes both hold what they left. Which frame that is depends on where in
the gate's cycle the note is fetched; how many there are on the reload; and
where the fall ends on the note's own rows. A wavetable is per record and says
none of the three. Rasputin's record 12 fell its eleven steps in eleven frames
under every reload (`$FE nn`: 2, 3, 5, 10, 60, 120 and 6), where the player's
take 17 at a reload of 2; its record 1, laid out for four rows, fell three of
the eleven on the notes of eight; and at a reload of 6 its octaves, two frames
up and two down where the player's row is two working calls and every third row
three frames, were on the other one for half of every note.

What is emitted, on the finished rows of the subtune the header starts:
`CMD_SETWAVEPTR` on the rows of a note in which its own program and the
player's part company. Each points at the calls that are left to do from that
row on and then either the plain effect (a step a frame, a turn every other
frame) or nothing, whichever stays with the player for longer, so a note needs
another pointer only at the next skipped frame and at its end. On the note's
own row the pointer carries the head too, where the skipped frame falls inside
it. Programs that end alike share their ends (`_GhLaid`), and where the
wavetable has no room for all of them the notes that mend the fewest frames go
without.

The frames are the player's: the gate's restarts by the orderlist
(`wave_eor.gate_restart_rows`) or the counters a one-gate player's init leaves
(`vibrato_phase._entry_clock`). Ours are the calls our own rows start on
(`vibrato_phase.our_row_starts`), so a row a call off its frame gets what is
due on it. The plays of a pattern that need different pointers are different
patterns, and where that is more than a song holds the patterns are cut anew
(`row_schedule._fold_plays`).
"""
import math
from collections import Counter
from copy import copy
from dataclasses import replace
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from .constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, EFFECT_PER_FRAME,
                        GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE,
                        GT_MAX_TABLELEN, GT_WAVE_FIRST_CMD, GT_WAVE_JUMP,
                        GT_WAVE_LAST_DELAY, HEADER_LEN, PACKED_PATTERN_LIMIT,
                        WAVECMD_PORTADOWN)
from .primitives import _note_freq

_GH_WAVE = 2                             # a record's wavetable pointer
_GH_NAME = 9
_GH_KEEP = 0x80                          # a right side that leaves the pitch
_GH_LAST_UP = 0x5F                       # the last one that is semitones up
_GH_NOISE = 0x80                         # the drum's own `LDA #$80`
_GH_OCTAVE = 0x04                        # effect bit $04
# Bits another block reads the waveform or the pitch by: this one's are $01
# and $04, $08 sweeps the pulse and $20 is read by no player here.
_GH_OTHERS = 0xFF & ~(EFFECT_PER_FRAME | _GH_OCTAVE | 0x08 | 0x20)
# The fall's step, taken once.
_GH_STEP = (0x01, 0x00)
_GH_UNIT = 0x100
# What a program ends in: nothing, the plain fall, the plain octave from its
# base or from the octave.
_GH_STOP = ("stop",)
_GH_FALL = ("fall",)
_GH_DOWN = ("base",)
_GH_UP = ("octave",)
# A frame holds a waveform and a step.
GATE_HELD_MIN_CALLS = 2


class _GhClock(NamedTuple):
    """`frame(row, k)`: the frame the `k`-th working call after the fetch of
    `row` falls on; `frames`: the working calls of a row."""
    frames: int
    frame: Callable[[int, int], int]


class _GhRecord(NamedTuple):
    """`held`: the waveform behind the first row (None: the one it opens on);
    `falls`: it is a drum's pitch; `octave`: semitones."""
    held: Optional[int]
    falls: bool
    octave: int


class _GhAsk(NamedTuple):
    """A program a row is due: what each of its calls does (a wavetable row's
    two sides, or None), and whether the plain effect goes on behind them."""
    ops: tuple
    on: bool


class _GhNote(NamedTuple):
    record: _GhRecord
    calls: Tuple[int, ...]               # its rows' starts, from its own
    phase: int                           # its first call's place in the frame
    goal: Tuple[tuple, ...]              # (waveform, semitones, steps) a frame
    heard: bool                          # its program is, past its rows


def _gh_clock(sid, det, song: int, subtune: int) -> Optional[_GhClock]:
    from ..vibrato_phase import _entry_clock
    from .wave_eor import gate_tick
    restarts = getattr(det, "gate_restarts", None)
    if restarts:
        rows = restarts["restarts"].get(subtune)
        if not rows or rows[0][0] != 0 or len({f for _r, f, _R in rows}) != 1:
            return None
        begun = [0]
        for (r0, f, R), (r1, _f, _R) in zip(rows, rows[1:]):
            begun.append(begun[-1] + gate_tick(R, f * (r1 - r0)))

        def restarted(row: int, k: int) -> int:
            n = max(i for i, x in enumerate(rows) if x[0] <= row)
            r0, f, R = rows[n]
            return begun[n] + gate_tick(R, f * (row - r0) + k)

        return _GhClock(rows[0][1], restarted)
    clock = _entry_clock(sid, song)
    if clock is None:
        return None
    first = clock.frame(clock.inner)
    return _GhClock(clock.frames, lambda row, k: clock.frame(
        clock.inner + clock.frames * row + k) - first)


def _gh_octave(sid, det):
    """`(whether a counter reading is up, working calls a turn)`, the reading
    counted from the fetch of row 0; or None where the block is another or its
    two halves are not alike."""
    from .arpeggio import (fixed_arp_counter_base, fixed_arp_first_fetch,
                           fixed_arp_period, fixed_arp_up)
    from .primitives import fixed_arp_mask
    mask = fixed_arp_mask(sid, det)
    base, first = (fixed_arp_counter_base(sid, det),
                   fixed_arp_first_fetch(sid, det))
    if mask is None or base is None or first is None or mask[0] & (
            mask[0] - 1):
        return None
    return (lambda c: fixed_arp_up(*mask, base + first + c),
            fixed_arp_period(mask[0]) // 2)


def _gh_records(sid, det, song, octaves: bool) -> Dict[int, _GhRecord]:
    """The instruments whose pitch one of the two blocks writes last."""
    from ..unison_vibrato import _vibrato_byte
    from .drum_pre_onset import drum_record_index
    out: Dict[int, _GhRecord] = {}
    for k, rec in enumerate(song.records, 1):
        name = bytes(rec[_GH_NAME:])
        index = drum_record_index(name)
        if index is None or index < 0 or not rec[_GH_WAVE]:
            continue
        at = det.instr_start + index * det.instr_stride
        if at + 7 >= len(sid.data) or sid.data[at + 7] & _GH_OTHERS:
            continue
        drum = bool(sid.data[at + 7] & EFFECT_PER_FRAME)
        up = bool(sid.data[at + 7] & _GH_OCTAVE)
        if up and not octaves or not up and (not drum or _vibrato_byte(name)):
            continue
        wave = sid.data[at + 2] & 0xFE
        if wave > GT_WAVE_LAST_DELAY:
            out[k] = _GhRecord(wave if drum else None, not up,
                               det.arp_fixed_up if up else 0)
    return out


class _GhVoice:
    """What a wavetable program leaves on the voice, call by call: the
    waveform, the semitones above the note and how far below them it stands."""

    def __init__(self, wave: List[tuple], speed: List[tuple], at: int) -> None:
        self.table, self.speed = wave, speed
        self.at, self.wait = at, 0
        self.wave: Optional[int] = None
        self.up = self.drop = 0
        self.read = True

    def play(self, left: int, right: int) -> None:
        if left == WAVECMD_PORTADOWN and right:
            hi, lo = self.speed[right - 1]
            self.drop += hi << 8 | lo
            return
        if left >= GT_WAVE_FIRST_CMD:
            self.read = False
            return
        if left > GT_WAVE_LAST_DELAY:
            self.wave = left
        if right <= _GH_LAST_UP:
            self.up, self.drop = right, 0
        elif right != _GH_KEEP:
            self.read = False

    def call(self) -> None:
        if not self.at:
            return
        left, right = self.table[self.at - 1]
        if self.wait < left <= GT_WAVE_LAST_DELAY:
            self.wait += 1               # its right side is due when it ends
            return
        self.wait = 0
        self.play(left, right)
        self.at += 1
        if self.at > len(self.table):
            self.at, self.read = 0, False
        elif self.table[self.at - 1][0] == GT_WAVE_JUMP:
            self.at = self.table[self.at - 1][1]

    @property
    def state(self) -> tuple:
        return self.wave, self.up, self.drop


class _GhRunning(_GhVoice):
    """A `_GhVoice` on an `_GhAsk` that has no rows yet; `turn`: the calls
    from one step or turn of the plain effect to the next."""

    def __init__(self, was: _GhVoice, ask: _GhAsk, record: _GhRecord,
                 step: int, turn: int) -> None:
        super().__init__(was.table, was.speed, 0)
        self.wave, self.up, self.drop = was.state
        self.ask, self.record, self.step, self.turn = ask, record, step, turn
        self.n = 0

    def call(self) -> None:
        behind = self.n - len(self.ask.ops)
        if behind < 0:
            if self.ask.ops[self.n] is not None:
                self.play(*self.ask.ops[self.n])
        elif self.ask.on and behind % self.turn == self.turn - 1:
            if self.record.falls:
                self.play(WAVECMD_PORTADOWN, self.step)
            else:
                self.up = self.record.octave - self.up
        self.n += 1


def _gh_goal(record: _GhRecord, wave: int, clock: _GhClock, row: int,
             rows: int, high: int, octave) -> Tuple[tuple, ...]:
    """`(waveform, semitones up, pitch below them)` of each frame of a note,
    `wave` the waveform of its fetch frame."""
    first = clock.frame(row, 0)
    out: List[tuple] = []
    ticks = {clock.frame(row, k) - first: k
             for k in range(rows * clock.frames)}
    now_wave, up, drop, steps = wave, 0, 0, 0
    for f in range(clock.frame(row + rows, 0) - first):
        k = ticks.get(f)
        if k:
            at = k // clock.frames
            if record.held is not None:
                now_wave = record.held if at else _GH_NOISE
            if record.falls and 0 < at < rows - 1 and steps < high:
                drop, steps = steps * _GH_UNIT, steps + 1
            if record.octave:
                up = (record.octave
                      if octave[0](clock.frames * row + k) else 0)
        out.append((now_wave, up, drop))
    return tuple(out)


def _gh_runs(voice: _GhVoice, note: _GhNote, multiplier: int, start: int,
             end: int) -> Dict[int, tuple]:
    """The state `voice` leaves at the end of each frame that ends in calls
    `start`..`end` of the note, by frame."""
    out = {}
    for c in range(start, end):
        voice.call()
        if (note.phase + c) % multiplier == multiplier - 1:
            out[(note.phase + c) // multiplier] = voice.state
    return out


def _gh_wrong(got: Dict[int, tuple], goal) -> List[int]:
    """The frames of `got` that are not the player's. The gate of the noise is
    not compared: the records' own programs leave it set there."""
    def heard(state):
        wave = state[0]
        return (wave | 1 if wave and wave & _GH_NOISE else wave,) + state[1:]

    return [f for f, state in sorted(got.items())
            if 0 <= f < len(goal) and heard(state) != heard(goal[f])]


def _gh_turns(op: Optional[tuple], record: _GhRecord) -> bool:
    """Whether `op` is a step of the effect, the plain one going on from it."""
    if op is None:
        return False
    return (op[0] == WAVECMD_PORTADOWN if record.falls
            else op[1] != _GH_KEEP)


def _gh_trimmed(ops: tuple, last=lambda op: op is not None) -> tuple:
    """`ops` up to the last one that is `last`."""
    n = len(ops)
    while n and not last(ops[n - 1]):
        n -= 1
    return ops[:n]


class _GhPass:
    """The planner: `turns` is `{whether a drum's fall: calls a turn}`, a kind
    the table has no plain program for left out."""

    def __init__(self, wave, speed, step: int, multiplier: int,
                 turns: Dict[bool, int]) -> None:
        self.wave, self.speed, self.step = wave, speed, step
        self.m, self.turns = multiplier, turns

    def programs(self, voice: _GhVoice, note: _GhNote, start: int, end: int
                 ) -> List[_GhAsk]:
        """What the calls from `start` have to do to leave the player's
        frames, from what `voice` holds: up to `end` and then nothing, up to
        `end` and then the plain effect, or up to its first step behind `end`
        and then the plain effect."""
        wave, up, drop = voice.state
        ops: List[Optional[tuple]] = []
        last = len(note.goal) - 1
        until = None
        for c in range(start, max(end, note.calls[-1] - 1)):
            f = min((note.phase + c) // self.m, last)
            want = note.goal[f] if f >= 0 else (wave, up, drop)
            op = None
            if want[0] != wave or want[1] != up:
                # A note's first row is the one that sounds its pitch.
                op = (want[0] if want[0] != wave else 0,
                      want[1] if want[1] != up or wave is None else _GH_KEEP)
                wave, up = want[:2]
            elif drop + _GH_UNIT <= want[2]:
                op = (WAVECMD_PORTADOWN, self.step)
                drop += _GH_UNIT
            ops.append(op)
            if c >= end and _gh_turns(op, note.record):
                until = len(ops)
                break
        mine = tuple(ops[:end - start])
        # An octave turns on in a release and under a tie, where a stop would
        # leave it as it is.
        out = ([] if note.heard and not note.record.falls
               else [_GhAsk(_gh_trimmed(mine), False)])
        if note.record.falls in self.turns:
            to_turn = _gh_trimmed(mine,
                                  lambda op: _gh_turns(op, note.record))
            if to_turn == _gh_trimmed(mine) and to_turn:
                out.append(_GhAsk(to_turn, True))
            if until:
                out.append(_GhAsk(tuple(ops[:until]), True))
        return out

    def plan(self, note: _GhNote, own: int, free: List[bool]
             ) -> Tuple[Dict[int, _GhAsk], int, int]:
        """({row of the note: its pointer's program}, the frames the record's
        own program leaves wrong, the frames left wrong with them)."""
        m, end = self.m, note.calls[-1] - 1
        voice = _GhVoice(self.wave, self.speed, own)
        whole = copy(voice)
        was = len(_gh_wrong(_gh_runs(whole, note, m, 0, end), note.goal))
        if not whole.read or not was:
            return {}, 0, 0
        turn = self.turns.get(note.record.falls, 1)
        asks: Dict[int, _GhAsk] = {}
        left = start = 0

        def lasts(ask: _GhAsk) -> Tuple[int, int]:
            """The first frame from `start` on that `ask` leaves wrong, and
            how few it does in all."""
            run = _GhRunning(voice, ask, note.record, self.step, turn)
            wrong = _gh_wrong(_gh_runs(run, note, m, start, end), note.goal)
            return wrong[0] if wrong else len(note.goal), -len(wrong)

        for q in range(len(note.calls) - 1):
            # A pointer's first row runs on its own row's tick 0, a call ahead
            # of where a note's would; the note's own row starts nothing on it.
            stop = note.calls[q + 1] - 1
            trial = copy(voice)
            off = len(_gh_wrong(_gh_runs(trial, note, m, start, stop),
                                note.goal))
            if off and free[q] and q == 0:
                voice.wave = None
            asked = (self.programs(voice, note, start, stop)
                     if off and free[q] else [])
            if asked:
                best = max(asked,
                           key=lambda ask: (lasts(ask)[0], -len(ask.ops),
                                            lasts(ask)[1], not ask.on))
                again: _GhVoice = _GhRunning(voice, best, note.record,
                                             self.step, turn)
                better = len(_gh_wrong(_gh_runs(again, note, m, start, stop),
                                       note.goal))
                if better < off:
                    asks[q], trial, off = best, again, better
            left += off
            voice, start = trial, stop
        return asks, was, left


def _gh_rows(ops) -> List[tuple]:
    """`ops` as wavetable rows, the calls that do nothing as delays."""
    rows: List[tuple] = []
    wait = 0
    for op in tuple(ops) + ((),):
        if op is None:
            wait += 1
            continue
        while wait:
            n = min(wait, GT_WAVE_LAST_DELAY + 1)
            rows.append((n - 1, _GH_KEEP))
            wait -= n
        if op:
            rows.append(op)
    return rows


class _GhLaid:
    """The programs in the table, each a chain of rows that ends in the plain
    effect or in a stop. Programs that end alike are one from there on: a row
    stands ahead of the row it leads to, and only a second row that leads
    there needs a jump."""

    def __init__(self, wave: List[tuple], step: int, multiplier: int,
                 turn: int, octave: int) -> None:
        self.wave, self.turn, self.octave = wave, turn, octave
        self.fall = _gh_rows([(WAVECMD_PORTADOWN, step)]
                             + [None] * (multiplier - 1))
        # Chains the table holds already: the records' own.
        self.held: Dict[tuple, int] = {}
        self.nodes: Dict[tuple, None] = {}
        self.asked: Dict[_GhAsk, tuple] = {}
        tail: Optional[tuple] = None
        for n in range(len(wave), 0, -1):
            if wave[n - 1][0] == GT_WAVE_JUMP:
                tail = _GH_STOP if not wave[n - 1][1] else None
            elif tail is not None:
                tail = (wave[n - 1],) + tail
                self.held.setdefault(tail, n)
        if turn:
            loop = octave_loop(wave, turn, octave)
            if loop:
                self.held[_GH_DOWN], self.held[_GH_UP] = loop

    def chain(self, ask: _GhAsk, falls: bool) -> tuple:
        """`ask`'s rows and what follows them."""
        if not ask.on:
            return tuple(_gh_rows(ask.ops)) + _GH_STOP
        if falls:
            rows = _gh_rows(ask.ops[:-1] + self._plain(ask.ops[-1]))
            while rows[-len(self.fall):] == self.fall:
                del rows[-len(self.fall):]
            return tuple(rows) + _GH_FALL
        up = ask.ops[-1][1]
        wait = ask.ops[-self.turn:]
        if wait == (None,) * (self.turn - 1) + ((0, up),):
            # The loop's own row waits as long and turns the pitch.
            return (tuple(_gh_rows(ask.ops[:-self.turn]))
                    + (_GH_UP if up else _GH_DOWN))
        return tuple(_gh_rows(ask.ops)) + (_GH_DOWN if up else _GH_UP)

    def _plain(self, op: tuple) -> tuple:
        return (op,) + (None,) * sum(left + 1 for left, right in self.fall[1:])

    def _size(self, nodes) -> int:
        """The rows `nodes` take: their own, a jump for each that does not
        stand ahead of the one it leads to, and the plain fall's."""
        led = {node[1:] for node in nodes if node != _GH_FALL}
        size = sum(2 for node in nodes if node != _GH_FALL)
        if _GH_FALL in nodes:
            size += len(self.fall) + 1
        return size - sum(1 for node in led if node in nodes)

    def _needs(self, kind: tuple) -> Tuple[dict, set]:
        """`kind`'s asks with their chains, and the nodes those are laid as."""
        falls, by_row = kind
        asks = {ask: self.chain(ask, falls) for _row, ask in by_row}
        nodes = set()
        for chain in asks.values():
            while chain not in self.held and chain != _GH_STOP:
                nodes.add(chain)
                if chain == _GH_FALL:
                    break
                chain = chain[1:]
        return asks, nodes

    def take(self, worth: Dict[tuple, int]) -> List[tuple]:
        """The kinds of note the table has room for: all of them less the one
        that mends the fewest frames for its share of the rows, a row being
        shared by the kinds that ask for it, until they fit; and then what
        fits in the rows left over."""
        room = GT_MAX_TABLELEN - len(self.wave)
        order = sorted(worth, key=lambda kind: (-worth[kind], str(kind)))
        needs = {kind: self._needs(kind) for kind in order}
        users = Counter(node for kind in order for node in needs[kind][1])

        def size() -> int:
            return self._size({node for node, n in users.items() if n})

        def rate(kind: tuple) -> float:
            share = sum(1 / users[node] for node in needs[kind][1])
            return worth[kind] / share if share else math.inf

        def drop(kind: tuple) -> None:
            for node in needs[kind][1]:
                users[node] -= 1

        kept = list(order)
        while kept and size() > room:
            worst = min(reversed(kept), key=rate)
            kept.remove(worst)
            drop(worst)
        for kind in order:
            if kind not in kept:
                users.update(needs[kind][1])
                if size() > room:
                    drop(kind)
                else:
                    kept.append(kind)
        self.nodes = {node: None for kind in order if kind in kept
                      for node in sorted(needs[kind][1], key=str)}
        for kind in kept:
            self.asked.update(needs[kind][0])
        return sorted(kept, key=order.index)

    def lay(self) -> Dict[_GhAsk, int]:
        """The rows written; {ask: the row its program starts on}."""
        ahead: Dict[tuple, tuple] = {}   # a chain -> the row it stands behind
        for node in self.nodes:
            if node != _GH_FALL:
                ahead.setdefault(node[1:], node)
        at = {_GH_STOP: 0, **self.held}  # pointer 0 is a program that stops
        spots = []                       # (a jump, the chain it leads to)
        for node in self.nodes:
            if node in ahead:
                continue                 # written behind the row that leads
            while True:
                at[node] = len(self.wave) + 1
                if node == _GH_FALL:
                    self.wave.extend(self.fall)
                    self.wave.append((GT_WAVE_JUMP, at[node]))
                    break
                self.wave.append(node[0])
                then = node[1:]
                if ahead[then] != node or then not in self.nodes:
                    spots.append((len(self.wave), then))
                    self.wave.append((GT_WAVE_JUMP, 0))
                    break
                node = then
        for row, then in spots:
            self.wave[row] = (GT_WAVE_JUMP, at[then])
        return {ask: at[chain] for ask, chain in self.asked.items()}


def octave_loops(wave: List[tuple], turn: int, octave: int) -> List[int]:
    """The first rows of the loops in the table that hold the note for `turn`
    calls and its octave for as many."""
    halves = {(turn - 1, 0), (turn - 1, octave)}
    return [n for n in range(1, len(wave) - 1)
            if wave[n + 1] == (GT_WAVE_JUMP, n)
            and set(wave[n - 1:n + 1]) == halves]


def octave_loop(wave: List[tuple], turn: int, octave: int
                ) -> Optional[Tuple[int, int]]:
    """`(the row that turns to the note, the one that turns to its octave)` of
    the first such loop, or None."""
    loops = octave_loops(wave, turn, octave)
    if not loops:
        return None
    n = loops[0]
    return (n, n + 1) if not wave[n - 1][1] else (n + 1, n)


def _gh_one_loop(song, turn: int, octave: int) -> None:
    """Every such loop but the first left by a jump to the first: a jump costs
    no call, and the rows it leaves behind are `share_programs`' to drop."""
    wave = song.tables[0]
    entered = {rec[_GH_WAVE] for rec in song.records} | {
        body[r + 3] for body in song.patterns for r in range(0, len(body), 4)
        if body[r + 2] == CMD_SETWAVEPTR}
    kept: Dict[tuple, int] = {}
    for n in octave_loops(wave, turn, octave):
        first = kept.setdefault(wave[n - 1], n)
        if first == n or entered & {n, n + 1, n + 2}:
            continue
        for at, (left, right) in enumerate(wave):
            if left == GT_WAVE_JUMP and right in (n, n + 1):
                wave[at] = (left, first + right - n)
        wave[n - 1] = (GT_WAVE_JUMP, first)


def hold_gated_effects(blob: bytes, sid, det, multiplier: int,
                       tempos: List[int], log=None) -> bytes:
    """`blob` with the falls and the octaves of the subtune the header starts
    standing still where the player's outer gate does."""
    from .. import unison_vibrato as _uv
    from ..instrument_drop import _layout
    from ..patterns import MAX_PATTERNS
    from ..vibrato_phase import (our_row_starts, read_subtune, share_programs,
                                 unroll_repeats)
    from .call_phase import default_onset_position
    from .pulse_resync import _rs_read
    if multiplier < GATE_HELD_MIN_CALLS or bytes(blob[:4]) != b"GTS5":
        return blob
    read = read_subtune(blob, sid)
    clock = _gh_clock(sid, det, *read) if read is not None else None
    if clock is None:
        return blob
    given = blob
    for subtune in range(blob[HEADER_LEN]):
        blob = unroll_repeats(blob, subtune)
    song = _rs_read(blob)
    if song is None:
        return given
    octave = _gh_octave(sid, det) if det.arp_fixed_up else None
    records = _gh_records(sid, det, song, octave is not None)
    pats = _layout(blob)[3]
    starts = our_row_starts(
        blob, [song.tracks[3 * read[1] + v] for v in range(3)], pats,
        tempos[min(read[1], len(tempos) - 1)])
    if not records or starts is None:
        return given
    _gh_whole_steps(song, multiplier)
    drums_own = getattr(det, "drums_own", False)
    song = _rs_read(share_programs(song.blob(), drums_own))
    if octave is not None:
        _gh_one_loop(song, octave[1] * multiplier, det.arp_fixed_up)
        song = _rs_read(share_programs(song.blob(), drums_own))
    wave, speed = song.tables[0], song.tables[3]
    if _GH_STEP not in speed:
        if len(speed) >= GT_MAX_TABLELEN:
            return given
        speed.append(_GH_STEP)
    step = speed.index(_GH_STEP) + 1
    turns = {True: multiplier}
    if octave is not None and octave_loop(wave, octave[1] * multiplier,
                                          det.arp_fixed_up):
        turns[False] = octave[1] * multiplier
    work = _GhPass(wave, speed, step, multiplier, turns)
    place = default_onset_position(multiplier)

    # {(track, entry): [(row, its program, the note's kind)]}, a kind being
    # (whether a fall, the asks by the note's rows), and what each one mends.
    plans: Dict[tuple, List[tuple]] = {}
    worth: Counter = Counter()
    notes = off = 0
    for v in range(3):
        ti = 3 * read[1] + v
        lane = [(i, trans, rows) for i, _p, repeat, trans, rows
                in _uv._rows(song.tracks[ti], pats, blob)
                for _play in range(repeat)]
        if len({x[0] for x in lane}) != len(lane):
            continue                     # a repeat that found no room
        line = [(i, r, trans, row) for i, trans, rows in lane
                for r, row in enumerate(rows)]
        events = [n for n, (_i, _r, _t, row) in enumerate(line)
                  if GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE
                  or row[0] == GT_KEYOFF] + [len(line)]
        for n, end in zip(events, events[1:]):
            row = line[n][3]
            live = next((x[3][1] for x in line[n::-1] if x[3][1]), 0)
            if (live not in records or row[0] == GT_KEYOFF
                    or row[2] == CMD_TONEPORTA or end - n < 2):
                continue
            own = song.records[live - 1][_GH_WAVE]
            opens = _gh_opens(work, own)
            if opens is None:
                continue
            at = starts[v][n]
            # The place of our first wavetable call against the player's
            # fetch.
            phase = at + place - clock.frame(n, 0) * multiplier
            note = _GhNote(
                records[live], tuple(c - at for c in starts[v][n:end + 1]),
                phase, _gh_goal(
                    records[live], opens, clock, n, end - n,
                    _note_freq(row[0] - GT_FIRST_NOTE + line[n][2]) >> 8,
                    octave),
                end < len(line) and (line[end][3][0] == GT_KEYOFF or
                                     line[end][3][2] == CMD_TONEPORTA))
            asks, was, left = work.plan(
                note, own, [not x[3][2] for x in line[n:end]])
            notes += 1
            off += was
            if asks and left < was:
                kind = (records[live].falls, tuple(sorted(asks.items())))
                worth[kind] += was - left
                for q, ask in asks.items():
                    i, r = line[n + q][:2]
                    plans.setdefault((ti, i), []).append((r, ask, kind))
    laid = _GhLaid(wave, step, multiplier, turns.get(False, 0),
                   det.arp_fixed_up or 0)
    kept = laid.take(worth)
    pointer = laid.lay()
    wrote = None
    while kept and wrote is None:
        wrote = _gh_spelled(song, plans, pointer, set(kept), MAX_PATTERNS)
        if wrote is None:
            kept.pop()                   # no cut makes room for them all
    if wrote is None:
        return given
    if log:
        log(f"Gate-held effects.......: {sum(worth[k] for k in kept)} of "
            f"{off} frame(s) of {notes} note(s) mended by {len(pointer)} "
            f"program(s), wavetable {len(wave)}/{GT_MAX_TABLELEN} rows, "
            f"patterns {len(wrote.patterns)}"
            + (f"; {len(worth) - len(kept)} of {len(worth)} kind(s) of note "
               f"found no room" if len(kept) < len(worth) else ""))
    return wrote.blob()


def _gh_spelled(song, plans, pointer, kept, limit: int):
    """`song` with the `kept` notes' pointers written, a copy of a pattern for
    each spelling its plays need, or None where the patterns cannot be cut
    down to `limit`."""
    from ..patterns import GT_ORDER_RESTART, GT_REPEAT
    from .pulse import packed_pattern_size, pattern_rows
    from .row_schedule import _fold_plays
    bodies = [bytes(body) for body in song.patterns]
    number = {body: p for p, body in reversed(list(enumerate(bodies)))}
    # The orderlists, a command as its negative: a copy's number may be one.
    lists = []
    for track in song.tracks:
        end = track.index(GT_ORDER_RESTART)
        lists.append(([-b if b >= GT_REPEAT else b for b in track[:end]],
                      track[end + 1]))
    for (ti, i), asked in plans.items():
        body = bytearray(bodies[lists[ti][0][i]])
        for r, ask, kind in asked:
            if kind in kept:
                body[4 * r + 2:4 * r + 4] = bytes((CMD_SETWAVEPTR,
                                                   pointer[ask]))
        if (packed_pattern_size(pattern_rows(list(body)))
                >= PACKED_PATTERN_LIMIT):
            continue
        spelled = bytes(body)
        if spelled not in number:
            number[spelled] = len(bodies)
            bodies.append(spelled)
        lists[ti][0][i] = number[spelled]
    used = sorted({b for order, _back in lists for b in order if b >= 0})
    if len(used) > limit:
        if not _fold_plays(bodies, lists, limit):
            return None
    else:
        slot = {b: n for n, b in enumerate(used)}
        lists = [([slot.get(b, b) for b in order], back)
                 for order, back in lists]
        bodies = [bodies[b] for b in used]
    return replace(song, patterns=[list(body) for body in bodies], tracks=[
        bytes([abs(b) for b in order] + [GT_ORDER_RESTART, back])
        for order, back in lists])


def _gh_opens(work: _GhPass, own: int) -> Optional[int]:
    """The waveform the record's own program holds on a note's first frame, or
    None where the program is not read."""
    voice = _GhVoice(work.wave, work.speed, own)
    for _c in range(work.m):
        voice.call()
    return voice.wave if voice.read else None


def _gh_whole_steps(song, multiplier: int) -> None:
    """The records' own falls written a whole step on a frame's first call,
    not a share of it on each: the player steps once a frame, and a pointer
    that leaves the program inside a frame leaves whole steps behind. One fall
    is the last steps of the longest."""
    wave, speed = song.tables[0], song.tables[3]
    share = divmod(_GH_UNIT // multiplier, 256)
    if _GH_UNIT % multiplier or share not in speed or (
            _GH_STEP not in speed and len(speed) >= GT_MAX_TABLELEN):
        return
    split = speed.index(share) + 1
    if _GH_STEP not in speed:
        speed.append(_GH_STEP)
    step = speed.index(_GH_STEP) + 1
    runs = {}
    for at in sorted({rec[_GH_WAVE] for rec in song.records} - {0}):
        run = []
        while at <= len(wave) and wave[at - 1][0] != GT_WAVE_JUMP:
            if wave[at - 1] == (WAVECMD_PORTADOWN, split):
                run.append(at)
            at += 1
        if (run and not len(run) % multiplier and at <= len(wave)
                and run == list(range(at - len(run), at))
                and wave[at - 1] == (GT_WAVE_JUMP, 0)):
            runs[run[0]] = len(run)
    chain = max(runs, key=lambda at: (runs[at], -at), default=None)
    for first, size in runs.items():
        if first != chain:
            wave[first - 1] = (GT_WAVE_JUMP, chain + 2 * (
                runs[chain] - size) // multiplier)
            continue
        steps = [(WAVECMD_PORTADOWN, step),
                 (multiplier - 2, _GH_KEEP)] * (size // multiplier)
        for n in range(size):
            wave[first - 1 + n] = (steps[n] if n < len(steps) - 1
                                   else (GT_WAVE_JUMP, 0))

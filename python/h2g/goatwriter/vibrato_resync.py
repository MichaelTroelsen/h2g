"""The classic vibrato held through ties and rests, on the finished song.

**What the player does.** The duration-gated classic update steps a per-voice
counter and direction once a frame and nothing but the row fetch interrupts it
(Knucklebusters):

    0606  BD 0A 04  LDA $040A,X     ; direction
    0609  10 0A     BPL $0615       ; up: INC $0404,X, turn above the bound
    060B  DE 04 04  DEC $0404,X     ; down, turn at 0
    ...
    0631  the pitch: note - (bound >> 1) * step + counter * step,
          step = (f(note) - f(note - 1)) >> shift

and the fetch (`$04A3`-`$05C2`, `JMP $0851`) skips that block, so a note, a tie
or a rest each hold the counter one frame and none of them resets it. The swing
is one step a frame: `2 * bound` frames a cycle, ten for the byte `$2B`, eight
for `$22`, whatever the row is.

**What Goattracker's vibrato does.** The record's own speed entry steps on
every play call but a row's tick 0, about the note a tie row's
`CMD_TONEPORTA 00` snaps to. No entry gives thirty calls a cycle behind a
skipped tick 0, its depth is a power of two of the player's (.60 - .67 of it at
-S3), and the counter's phase is lost. On Knucklebusters' subtune 0 one swing
runs through ties for 4000 frames, so the two part company once and for good.

**What is emitted.** The triangle as a wavetable program of one step a frame
(`_vr_loop`): `$F1`/`$F2` portamento rows of the player's own step (note
relative, the record's shift) with delay rows between, and where the swing
passes the note a delay row that writes the note itself. That row is what lets
one loop serve every note: a tie moves the voice to a new note under the
running loop, and the next pass over the note, at most `bound + 1` frames on,
puts the swing about it.

A `CMD_SETWAVEPTR` on a hold row after a fetch enters the loop at the step the
player takes on that row's first frame. Every phase is a row of the loop, so an
entry costs no table row. A rest whose rows are all taken lets the loop run on,
one frame ahead. A tie onto the note the voice already stands on, on the same
record, moves nothing, so its row can be an entry too.

A slide or a tie to a record with no vibrato cannot run over the loop (a
wavetable command row takes the call the slide wants, and the note row undoes
it): `CMD_SETWAVEPTR 0` on the last free row before it stops the program, and a
swing that cannot be stopped is not started. A slide tied to the note the voice
stands on carries its command from its second row, its first being the tie's
`CMD_TONEPORTA`, a row (two frames there) after the player's: the program of
`_vr_slide_rows` puts the voice on the note instead, and the tie's row takes
the slide.

A pattern played again at another phase of the counter gets a copy
(`_vr_split`), and `_vr_join` frees the slot by writing a short pattern onto
the end of the only ones it ever follows.

**What it needs.** Rows of a whole number of frames (`_vr_on_grid`): the row's
tick 0 is the last call of the original's previous frame
(`call_phase.ONSET_CALL`), so the wavetable row a pointer names is executed on
the call the player's step shows. A record all of whose swings are covered
gives up its own vibrato (its speed pointer); one that some swing off the grid
still needs keeps it, and the rows under a loop are held still by
`CMD_VIBRATO 0`. The table's room is what `tri_loop.compact` frees (rows no
pointer reaches, programs written twice); the loops are taken by the frames
they cover until it is spent.

Per song (`vibrato_resync`), off by default. The row clock and the counter are
`vibrato_phase`'s; the lanes are `pulse_resync`'s, which runs before this pass
and whose pointer rows are left alone.
"""
from __future__ import annotations

import dataclasses
from collections import Counter
from typing import Dict, List, Optional, Tuple

from ..detect import (Detection, VIBRATO_BOUND_MASK, VIBRATO_BOUND_SHIFT,
                      VIBRATO_SHIFT_MASK)
from ..sidfile import SidFile
from .constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, CMD_VIBRATO,
                        GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE,
                        GT_MAX_TABLELEN, GT_REST, GT_WAVE_JUMP,
                        GT_WAVE_NO_NOTE,
                        PACKED_PATTERN_LIMIT, SPEED_NOTE_RELATIVE)
from .pulse import packed_pattern_size, pattern_rows
from .pulse_resync import (_RsRow, _RsSong, _rs_apply, _rs_copy, _rs_lanes,
                           _rs_read, _rs_weight)

_VR_UP, _VR_DOWN = 0xF1, 0xF2
_VR_STBL, _VR_WAVE, _VR_NAME = 5, 2, 9
_VR_PITCH = (1, 2, 3)
_VR_WAIT = 16                   # calls the longest delay row holds
_VrState = Tuple[int, int]


# --- the player's cycle and the loop that plays it --------------------------

def _vr_cycle(bound: int) -> List[_VrState]:
    """The counter states of one swing, in order, from the first the update
    reaches again."""
    from ..unison_vibrato import step
    seen: List[_VrState] = []
    state = (0, 0)
    while state not in seen:
        seen.append(state)
        state = step(*state, bound)
    return seen[seen.index(state):]


def _vr_loop(bound: int, calls: int, up: int, down: int, first: int
             ) -> Tuple[List[Tuple[int, int]], Dict[_VrState, int]]:
    """`(rows, entry)`: the looping program of a swing of `bound` at `calls`
    play calls a frame, laid from table row `first`, and the row of the step to
    each counter state. The state on the note has none: the row that writes it
    waits first. `up` and `down` are the speed-table rows of one step."""
    cycle = _vr_cycle(bound)
    rows: List[Tuple[int, int]] = []
    entry: Dict[_VrState, int] = {}
    was = cycle[-1][0]
    for state in cycle:
        if state[0] == bound >> 1:
            rows.append((calls - 1, 0))
        else:
            rows.append((calls - 2, GT_WAVE_NO_NOTE))
            entry[state] = first + len(rows)
            rows.append((_VR_UP, up) if state[0] > was else (_VR_DOWN, down))
        was = state[0]
    rows.append((GT_WAVE_JUMP, first))
    return rows, entry


# --- the song's swings ------------------------------------------------------

@dataclasses.dataclass
class _VrSwing:
    """The rows from one fetch to the next on a record that vibrates."""
    lane: List[_RsRow]
    a: int
    b: int
    byte: int
    states: List[_VrState]             # the counter on each frame of the rows
    note: bool                      # opens on a note that restarts the program
    whole: bool                     # nothing on its rows moves the pitch
    record: int
    grid: bool                      # its subtune's rows are whole frames
    still: int = 0                  # frames of it before the swing is written

    @property
    def frame(self) -> int:
        return self.lane[self.a].frame

    @property
    def frames(self) -> int:
        return len(self.states)


def _vr_note(row: _RsRow) -> bool:
    return GT_FIRST_NOTE <= row.note <= GT_LAST_NOTE


def _vr_swings(song: _RsSong, lane: List[_RsRow], sid: SidFile, det: Detection,
               state: _VrState, voice: int, gate: Optional[int], grid: bool
               ) -> List[_VrSwing]:
    """`lane`'s fetches as swings, the counter walked from `state`. `gate` is
    the length gate; None where each record has an age of its own to wait for
    (`_vr_ages`)."""
    from .. import vibrato_phase as vp
    from ..unison_vibrato import step

    record = vp._start_instrument(det, voice)
    byte = vp._record_byte(sid, det, record)
    for _ in range(1, lane[0].frame):
        if byte:
            state = step(*state, _vr_bound(byte))
    at = [x for x, r in enumerate(lane) if _vr_note(r) or r.note == GT_KEYOFF]
    out = []
    for a, b in zip(at, at[1:] + [len(lane)]):
        head = lane[a]
        if head.instr:
            name = bytes(song.records[head.instr - 1][_VR_NAME:_VR_NAME + 2])
            record = int(name, 16) - 2
            byte = vp._record_byte(sid, det, record)
        states = []
        for row in lane[a:b]:
            for f in range(row.length):
                if byte and (f or row is not head):
                    state = step(*state, _vr_bound(byte))
                states.append(state)
        out.append(_VrSwing(
            lane, a, b, byte or 0, states, head.kind == "note",
            not any(r.cmd in _VR_PITCH and (r.data or r.cmd != 3)
                    for r in lane[a:b]), head.instr, grid))
        if gate is None:
            out[-1].still = det.vibrato_gate.gate_for(record) or 0
        if ((len(states) <= out[-1].still if gate is None else b - a <= gate)
                or _vr_bound(byte) < 2):
            # Under the length gate the update writes no pitch.
            out[-1].byte = 0
    return out


def _vr_ages(det: Detection) -> bool:
    """Whether the update writes its swing from an age the record names on
    (Thundercats `$EF73`: `LDA $F5AB,X / CMP #n / BCC`, `n` stored there out of
    `$F787,Y`): the frames since the fetch, which counts as none. The counter
    itself runs on under the gate."""
    gate = det.vibrato_gate
    return (gate is not None and gate.form == "counter"
            and gate.table is not None)


def _vr_on_grid(lane: List[_RsRow], starts: List[int], m: int) -> bool:
    """Whether every row of the first 180 s lasts as long in ours."""
    from ..vibrato_phase import WEIGHT_WINDOW
    return all(b - a == m * row.length
               for row, a, b in zip(lane, starts, starts[1:])
               if row.frame < WEIGHT_WINDOW)


def _vr_bound(byte: Optional[int]) -> int:
    return ((byte or 0) & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT


def _vr_off(byte: int, state: _VrState) -> float:
    """The swing's distance from the note, in semitones."""
    bound = _vr_bound(byte)
    return (state[0] - (bound >> 1)) / (1 << (byte & VIBRATO_SHIFT_MASK))


# --- the pointers -----------------------------------------------------------

_VrPlace = Tuple[int, int]                                 # (pattern, its row)


class _VrPlanner:
    """The entries and stops of the records `on` a loop."""

    def __init__(self, lanes: List[List[_VrSwing]], busy: Dict[int, int]
                 ) -> None:
        self.lanes, self.busy = lanes, busy
        self.memo: Dict[tuple, float] = {}
        # Swings that are the same frames of the same rows cost the same.
        self.same = {id(s): (
            s.byte, _vr_note(s.lane[s.a]), tuple(s.states),
            tuple(r.length for r in s.lane[s.a:s.b]))
            for lane in lanes for s in lane}
        names: Dict[tuple, int] = {}
        self.same = {k: names.setdefault(v, len(names))
                     for k, v in self.same.items()}
        self.shut: set = set()
        self.groups: Dict[_VrPlace, List[Tuple[int, int]]] = {}
        for t, lane in enumerate(lanes):
            for i, s in enumerate(lane):
                self.groups.setdefault(self.place(s, s.a), []).append((t, i))
                for x in range(s.a, s.b):
                    if not s.lane[x].usable:
                        self.shut.add(self.place(s, x))
        self.order = sorted(self.groups, key=lambda g: lanes[
            self.groups[g][0][0]][self.groups[g][0][1]].frame)
        self.entries: Dict[_VrPlace, Tuple[int, _VrState]] = {}
        self.stops: set = set()
        self.damped: set = set()
        self.full: set = set()
        self.slides: set = set()

    @staticmethod
    def place(s: _VrSwing, x: int) -> _VrPlace:
        return s.lane[x].pattern, s.lane[x].place[3]

    def cost(self, s: _VrSwing, at: Optional[int], key: Optional[tuple],
             runs: bool, end: Optional[int] = None) -> float:
        """What the frames of `s` (its rows before `end`) stand off the
        original's with the loop `key` (byte, state) entered on its row `at`.
        `runs`: the loop of the swing before runs on into this one, a frame
        ahead."""
        memo = (self.same[id(s)], at, key, runs, end)
        if memo not in self.memo:
            self.memo[memo] = self._cost(s, at, key, runs, end)
        return self.memo[memo]

    @staticmethod
    def _cost(s: _VrSwing, at: Optional[int], key: Optional[tuple],
              runs: bool, end: Optional[int]) -> float:
        from ..unison_vibrato import step
        rest = not _vr_note(s.lane[s.a])
        total = shift = 0.0
        ours: Optional[_VrState] = None
        for x in range(s.a, s.b if end is None else s.a + end):
            row = s.lane[x]
            for f in range(row.length):
                k = row.frame - s.frame + f
                if x - s.a == at and not f:
                    # The voice stands about the note, or on the running loop:
                    # off the entry's swing by the difference, until the first
                    # pass over the note.
                    byte, ours = key
                    bound = _vr_bound(byte)
                    cycle = _vr_cycle(bound)
                    stands = _vr_off(s.byte, s.states[k]) if runs else 0.0
                    shift = stands - _vr_off(byte, cycle[
                        cycle.index(ours) - 1])
                elif ours is not None:
                    ours = step(*ours, bound)
                if ours is not None:
                    if ours[0] == bound >> 1:
                        shift = 0.0
                    got = _vr_off(byte, ours) + shift
                elif runs and (rest or x > s.a):
                    got = _vr_off(s.byte, s.states[min(k + 1, s.frames - 1)])
                else:
                    got = 0.0
                total += abs(got - _vr_off(s.byte, s.states[k]))
        return total

    def rows(self, plays: List[_VrSwing]) -> List[int]:
        """The rows after their fetch that may carry a pointer in every one of
        `plays`, all in the fetch's own pattern."""
        lead = plays[0]
        home = lead.lane[lead.a].pattern
        out = []
        for r in range(min(s.b - s.a for s in plays)):
            at = {self.place(s, s.a + r) for s in plays}
            if len(at) > 1 or at & self.shut or next(iter(at))[0] != home:
                continue
            if all(r >= self.busy.get(s.record, 1) for s in plays if s.note):
                out.append(r)
        return out

    def choose(self, on: set, plays: List[Tuple[int, int]], live: set
               ) -> Tuple[float, Optional[int], Optional[tuple], List[bool]]:
        """`(cost, row, key, runs)`: the entry that leaves the least of the
        `plays` of one fetch off the original, or no row where none does. No
        play of the first 180 s pays for another."""
        swings = [self.lanes[t][i] for t, i in plays]
        runs = [(t, i - 1) in live and not s.note
                and self.lanes[t][i - 1].byte == s.byte
                for (t, i), s in zip(plays, swings)]
        if not all(runs) and not {s.record for s in swings} <= self.full:
            # Rows held still for the loop that runs on into one play would
            # take the record's own vibrato from the others: all or none.
            runs = [False] * len(runs)
        weights = [_rs_weight(s.frame) for s in swings]
        # A rest behind a slide: the player's next frame is about the note
        # again, ours stays where the slide left it.
        alone = [float("inf") if (i and not self.lanes[t][i - 1].whole
                                  and not _vr_note(s.lane[s.a]))
                 else self.cost(s, None, None, ran)
                 for (t, i), s, ran in zip(plays, swings, runs)]
        best = (sum(w * c for w, c in zip(weights, alone)), None, None)
        sung = [s for s in swings if s.record in on and s.byte]
        if not sung or not all(s.byte and s.whole and s.grid for s in swings):
            return best + (runs,)
        keys = sorted({(s.byte, state) for s in sung
                       for state in _vr_cycle(_vr_bound(s.byte))
                       if _vr_off(s.byte, state)})
        for r in self.rows(swings):
            if sum(w * self.cost(s, None, None, ran, r) for w, s, ran
                   in zip(weights, swings, runs)) >= best[0]:
                break                   # what is lost before a later row grows
            for key in keys:
                got = 0.0
                for s, ran, w, was in zip(swings, runs, weights, alone):
                    one = self.cost(s, r, key, ran)
                    got += w * one if one <= was or w < 1 else float("inf")
                    if got >= best[0]:
                        break
                else:
                    best = (got, r, key)
        return best + (runs,)

    def plan(self, on: set, banned: set) -> None:
        self.entries, self.stops = {}, set(self.slides)
        live: set = set()
        for g in self.order:
            if g in banned:
                continue
            plays = self.groups[g]
            swings = [self.lanes[t][i] for t, i in plays]
            if not all(s.byte and s.whole and s.grid for s in swings):
                continue
            _cost, r, key, runs = self.choose(on, plays, live)
            if r is not None:
                self.entries[self.place(swings[0], swings[0].a + r)] = key
            live |= {p for p, ran in zip(plays, runs) if r is not None or ran}

    def settle(self, on: set, full: set) -> Tuple[set, set]:
        """Stop each loop before what cannot run over it, and hold still the
        rows of a loop whose record keeps its own vibrato (`on`, not in
        `full`). Returns the fetches whose entries cannot stay and the records
        of `full` one of whose swings no loop covers."""
        while True:
            stops = len(self.stops)
            bad: set = set()
            missed: set = set()
            self.covered: Dict[int, float] = {}
            self.heard: set = set()
            self.carried: Dict[_VrPlace, float] = {}
            ran: Dict[_VrPlace, _VrPlace] = {}  # a loop runs on it -> entry
            still: set = set()                  # a row a play has none on
            self.damped = set()
            for lane in self.lanes:
                opened: Optional[_VrPlace] = None
                last: Optional[_VrPlace] = None    # a free row since the entry
                for s in lane:
                    if s.note:
                        opened = last = None
                    if opened and not (s.byte and s.whole):
                        if last is None:
                            bad.add(opened)
                        else:
                            self.stops.add(last)
                        opened = last = None
                    sings = opened is not None
                    for x in range(s.a, s.b):
                        at = self.place(s, x)
                        if at in self.entries:
                            opened, last = self.place(s, s.a), None
                            sings = True
                        elif at in self.stops:
                            opened = last = None
                        elif opened and at not in self.shut:
                            last = at
                    if not sings:
                        still |= {self.place(s, x) for x in range(s.a, s.b)}
                        if s.record in full and s.byte and s.whole:
                            missed.add(s.record)
                        continue
                    if s.record not in on:
                        continue
                    weight = _rs_weight(s.frame)
                    home = opened or self.place(s, s.a)
                    self.carried[home] = self.carried.get(
                        home, 0.0) + weight * s.frames
                    self.covered[s.byte] = self.covered.get(
                        s.byte, 0.0) + weight * s.frames
                    if weight == 1:
                        self.heard.add(s.record)
                    if s.record in full:
                        continue
                    for x in range(s.a + 1, s.b):
                        at = self.place(s, x)
                        if (not s.lane[x].cmd and at not in self.entries
                                and at not in self.stops):
                            self.damped.add(at)
                            ran[at] = opened or self.place(s, s.a)
            if len(self.stops) == stops:
                break
        if not bad and self.damped & still:
            # A row one play has a loop on and another its own vibrato: the
            # entry that is worth least goes first, the rest may then agree.
            bad = {min({ran[at] for at in self.damped & still},
                       key=lambda g: (self.carried.get(g, 0.0), g))}
        return bad, missed

    def lay(self, on: set, full: set) -> Tuple[set, set]:
        """Plan for as many of the records `on` as it can, those of `full`
        without a vibrato of their own; returns both as they came out."""
        on, full = set(on), set(full)
        banned: set = set()
        while on:
            self.full = full
            self.plan(on, banned)
            bad, missed = self.settle(on, full)
            if bad - banned:
                banned |= bad
            elif missed:
                full -= missed
            elif on - self.heard:
                # Nothing in the first 180 s says what it is worth.
                on &= self.heard
            else:
                break
        return on, full & on


# --- a slide that starts on its own row --------------------------------------

def _vr_slide_rows(calls: int) -> List[Tuple[int, int]]:
    """The program of the row before a slide, `calls` calls long: it waits
    into the slide's row and writes the note on that row's call 1, the frame
    the player fetches the slide on, then stops."""
    out: List[Tuple[int, int]] = []
    left = calls + 2
    while left > _VR_WAIT:
        out.append((_VR_WAIT - 1, GT_WAVE_NO_NOTE))
        left -= _VR_WAIT
    return out + [(left - 1, 0), (GT_WAVE_JUMP, 0)]


def _vr_slides(song: _RsSong, lanes: List[List[_VrSwing]],
               busy: Dict[int, int], shut: set, m: int
               ) -> Dict[_VrPlace, Tuple[int, int, int]]:
    """`{row before the slide: (its calls, slide command, data)}` for every
    tied slide onto the note the voice already stands on: the tie has nothing
    to move, so its row can carry the slide the tie's command kept off it."""
    from ..patterns import GT_TRANSPOSE_DOWN
    want: Dict[_VrPlace, Optional[tuple]] = {}
    for t, lane in enumerate(lanes):
        plain = all(b < GT_TRANSPOSE_DOWN
                    for b in _vr_order(song.tracks[t])[0])
        note = None
        for i, s in enumerate(lane):
            head = s.lane[s.a]
            if s.whole or head.kind != "tie" or head.cmd != CMD_TONEPORTA:
                note = (head.note if _vr_note(head) else note) \
                    if s.whole else None
                continue
            row, n = head.place[3], head.pattern
            slide = {(r.cmd, r.data) for r in s.lane[s.a + 1:s.b]}
            held = lane[i - 1] if i else None
            name = song.patterns[n][4 * row + 1]
            good = (plain and s.grid and row and held is not None
                    and head.note == note and not head.data
                    and len(slide) == 1 and next(iter(slide))[0] in (1, 2)
                    and name in (0, held.record) and (n, row - 1) not in shut
                    and busy.get(held.record, 1 << 16)
                    <= (held.b - held.a - 1 if held.note else 1 << 15))
            got = ((m * s.lane[s.a - 1].length,) + next(iter(slide))
                   if good else None)
            place = (n, row - 1)
            if _rs_weight(s.frame) < 1 and want.get(place) and got:
                got = want[place]           # a later play at another tempo
            if want.setdefault(place, got) != got:
                want[place] = None
            note = None
    return {place: got for place, got in want.items() if got}


def _vr_still_ties(song: _RsSong, lanes: List[List[_VrSwing]]) -> set:
    """The tie rows that move nothing: the note the voice already stands on,
    on the record it already plays. Such a row is a hold row whose command
    column the loop may take."""
    from ..patterns import GT_TRANSPOSE_DOWN
    still: Dict[_VrPlace, bool] = {}
    for t, lane in enumerate(lanes):
        plain = all(b < GT_TRANSPOSE_DOWN
                    for b in _vr_order(song.tracks[t])[0])
        note = None
        for i, s in enumerate(lane):
            head = s.lane[s.a]
            at = (head.pattern, head.place[3])
            good = (plain and s.whole and head.kind == "tie"
                    and head.cmd == CMD_TONEPORTA and not head.data
                    and head.note == note and i > 0
                    and lane[i - 1].record == s.record
                    and s.lane[s.a - 1].cmd not in _VR_PITCH)
            still[at] = still.get(at, True) and good
            note = (head.note if _vr_note(head) else note) if s.whole else None
    return {at for at, good in still.items() if good}


# --- room for a pattern whose plays part ------------------------------------

def _vr_order(track: bytes) -> Tuple[bytes, bytes]:
    """An orderlist's entries, and its `$FF` with what follows it."""
    from ..patterns import GT_ORDER_RESTART
    end = track.find(GT_ORDER_RESTART)
    return (track, b"") if end < 0 else (track[:end], track[end:])


def _vr_join(song: _RsSong) -> bool:
    """Free a pattern slot: a short pattern that nothing but the end of its
    leaders comes before, and that every play of a leader runs into, is written
    onto each leader's end instead. Nothing plays differently."""
    from ..patterns import GT_MAX_ROWS, GT_REPEAT
    lead: Dict[int, set] = {}
    follow: Dict[int, set] = {}
    for track in song.tracks:
        body, tail = _vr_order(track)
        for i, b in enumerate(body):
            if b >= GT_REPEAT:
                continue
            # None: the list's start, its restart or a repeated leader.
            before = body[i - 1] if i and tail[1:2] != bytes([i]) else None
            if i > 1 and body[i - 2] >= GT_REPEAT:
                before = None
            lead.setdefault(b, set()).add(before)
            follow.setdefault(b, set()).add(
                body[i + 1] if i + 1 < len(body) else None)
    size = {p: len(pattern_rows(body)) for p, body in enumerate(song.patterns)}
    for q in sorted(lead, key=lambda p: (size[p], p)):
        if None in lead[q] or q in lead[q] or max(lead[q]) >= GT_REPEAT:
            continue
        joined = {p: song.patterns[p][:4 * size[p]] + song.patterns[q]
                  for p in lead[q]}
        if all(follow[p] == {q} and size[p] + size[q] <= GT_MAX_ROWS
               and packed_pattern_size(pattern_rows(joined[p]))
               <= PACKED_PATTERN_LIMIT for p in joined):
            break
    else:
        return False
    for p, body in joined.items():
        song.patterns[p] = body
    del song.patterns[q]
    for t, track in enumerate(song.tracks):
        body, tail = _vr_order(track)
        if len(tail) > 1:
            back = tail[1] - body[:tail[1]].count(q)
            tail = tail[:1] + bytes([back]) + tail[2:]
        song.tracks[t] = bytes(b - (q < b < GT_REPEAT) for b in body
                               if b != q) + tail
    return True


@dataclasses.dataclass(frozen=True)
class _VrPlay:
    """One play of a pattern (`pulse_resync._rs_apply` reads its place)."""
    place: Tuple[int, int, int]


def _vr_split(song: _RsSong, planner: _VrPlanner, on: set, slots: int
              ) -> int:
    """Give a pattern whose plays in the first 180 s meet the counter in
    different phases a copy for each, the ones that gain most first, `slots`
    at most. Returns the copies made."""
    from ..vibrato_phase import GT_MAX_SONG_LEN
    plays: Dict[int, Dict[tuple, List[Tuple[int, int]]]] = {}
    for t, lane in enumerate(planner.lanes):
        for i, s in enumerate(lane):
            row = s.lane[s.a]
            plays.setdefault(row.pattern, {}).setdefault(
                row.place[:3], []).append((t, i))

    def phase(where: tuple, by: dict) -> tuple:
        out = []
        for t, i in by[where]:
            s = planner.lanes[t][i]
            out.append((s.byte, s.states[0], s.grid, s.whole))
        return tuple(out)

    def off(wheres: List[tuple], by: dict) -> float:
        """What the plays `wheres` of one pattern stand off, laid as one."""
        total = 0.0
        for heads in zip(*(by[w] for w in wheres)):
            got = planner.choose(on, list(heads), set())[0]
            if got < float("inf"):
                total += got
        return total

    groups: List[Tuple[int, List[tuple]]] = [
        (p, list(by)) for p, by in plays.items()]
    best: Dict[int, Optional[tuple]] = {}
    made = 0
    while made < slots:
        for g, (p, wheres) in enumerate(groups):
            if g in best:
                continue
            best[g] = None
            by = plays[p]
            if len({len(by[w]) for w in wheres}) > 1:
                continue                # a repeat's plays open on other rows
            heard = {phase(w, by) for w in wheres if any(
                _rs_weight(planner.lanes[t][i].frame) == 1 for t, i in by[w])}
            for one in sorted(heard) if len(wheres) > 1 else ():
                mine = [w for w in wheres if phase(w, by) == one]
                rest = [w for w in wheres if phase(w, by) != one]
                if not rest:
                    continue
                gain = off(wheres, by) - off(mine, by) - off(rest, by)
                if gain > 0 and (best[g] is None or gain > best[g][0]):
                    best[g] = (gain, mine, rest)
        todo = [(got[0], -g) for g, got in best.items() if got]
        if not todo:
            break
        g = -max(todo)[1]
        _gain, mine, rest = best[g]
        trial = _rs_copy(song)
        parted = groups[:g] + [(groups[g][0], mine)] + groups[g + 1:] + [
            (groups[g][0], rest)]
        _rs_apply(trial, [(p, [_VrPlay(w) for w in wheres], {})
                          for p, wheres in parted])
        if any(len(t) > GT_MAX_SONG_LEN for t in trial.tracks):
            best[g] = None
            continue
        groups = parted
        del best[g]
        made += 1
        done = trial
    if made:
        song.tracks, song.patterns = done.tracks, done.patterns
    return made


# --- writing it -------------------------------------------------------------

def _vr_speed(table: List[Tuple[int, int]], byte: int) -> int:
    entry = (SPEED_NOTE_RELATIVE, byte & VIBRATO_SHIFT_MASK)
    if entry not in table:
        table.append(entry)
    return table.index(entry) + 1


def _vr_lanes(song: _RsSong, sid: SidFile, det: Detection, m: int
              ) -> Optional[List[List[_VrSwing]]]:
    """Every voice's swings, or None where the player's clock is not read."""
    from .. import vibrato_phase as vp
    from .rest_reseed import rest_reaches_bounds_reseed
    from .tempo import find_song_speeds
    gate = vp._min_wait(sid, det)
    cells = vp._counter_cells(sid, det)
    speeds = find_song_speeds(sid, det)
    if (gate is None and not _vr_ages(det)
            or cells is None or speeds is None):
        return None
    read = _rs_lanes(song, sid, det, rest_reaches_bounds_reseed(sid, det))
    if read is None:
        return None
    blob = song.blob()
    pats = vp._layout(blob)[3]
    mapped = vp.START_SONG.get(sid.name)
    lanes: List[List[_VrSwing]] = []
    for sub in range(len(song.tracks) // 3):
        init = mapped[0] if mapped and mapped[1] == sub else sub
        state = vp.precall_state(sid, det, vp.start_state(sid, cells, init))
        starts = vp.our_row_starts(blob, song.tracks[3 * sub:3 * sub + 3],
                                   pats, m * speeds.frames_for(sub))
        rows = [read[0][3 * sub + v] for v in range(3)]
        grid = starts is not None and all(
            _vr_on_grid(lane, starts[v], m) for v, lane in enumerate(rows))
        lanes += [_vr_swings(song, lane, sid, det, state[v], v, gate, grid)
                  for v, lane in enumerate(rows)]
    return lanes


def _vr_busy(song: _RsSong, lanes: List[List[_VrSwing]], m: int
             ) -> Dict[int, int]:
    """The rows of a note each record's own program still runs on."""
    from .tri_loop import _program_calls
    out: Dict[int, int] = {}
    for k, record in enumerate(song.records, 1):
        calls = _program_calls(song.tables[0], record[_VR_WAVE])
        shortest = min((s.lane[s.a].length for lane in lanes for s in lane
                        if s.record == k), default=1)
        out[k] = 1 << 16 if calls is None else -(-(calls + 1)
                                                 // (m * shortest))
    return out


def resync_vibrato(blob: bytes, sid: SidFile, det: Detection, multiplier: int,
                   log=None) -> bytes:
    """`blob` with its held classic vibrato on looping programs in the
    original's phase (module docstring). Unchanged where the player is not the
    duration-gated classic one, a frame has under three calls (the note's row
    and the step's need a delay between), or no record can be taken."""
    from .. import vibrato_phase as vp
    from ..patterns import MAX_PATTERNS
    from .tri_loop import compact
    m = max(1, multiplier)
    if m < 3 or det.vibrato_offset is None or not vp._duration_gate(sid, det):
        return bytes(blob)
    song = _rs_read(blob)
    lanes = song and _vr_lanes(song, sid, det, m)
    if not lanes:
        return bytes(blob)
    wave = song.tables[0]
    roots = {r[_VR_WAVE] for r in song.records} | {
        body[r + 3] for body in song.patterns for r in range(0, len(body), 4)
        if body[r + 2] == CMD_SETWAVEPTR}
    packed, moved = compact(wave, roots)
    room = GT_MAX_TABLELEN - len(packed)

    slides: Dict[_VrPlace, Tuple[int, int, int]] = {}
    spare = 0

    def lay(on: set) -> Tuple[_VrPlanner, set, set]:
        busy = _vr_busy(song, lanes, m)
        planner = _VrPlanner(lanes, busy)
        slides.clear()
        slides.update(_vr_slides(song, lanes, busy, planner.shut, m))
        left = spare
        for calls, _n in Counter(c for c, _k, _d in
                                 slides.values()).most_common():
            left -= len(_vr_slide_rows(calls))
            if left < 0:
                for at in [a for a, got in slides.items() if got[0] == calls]:
                    del slides[at]
        planner.slides = set(slides)
        planner.shut |= planner.slides
        planner.shut -= _vr_still_ties(song, lanes)
        return (planner,) + planner.lay(on, on - {
            s.record for lane in lanes for s in lane if s.byte and not s.grid})

    on = {s.record for lane in lanes for s in lane if s.byte and s.record}
    while True:
        planner, on, full = lay(on)
        if not on:
            return bytes(blob)
        worth = {s.byte: planner.covered[s.byte] for lane in lanes
                 for s in lane if s.byte and s.record in on}
        need = {b: len(_vr_loop(_vr_bound(b), m, 0, 0, 1)[0]) for b in worth}
        if sum(need.values()) <= room:
            break
        out = min(worth, key=lambda b: (worth[b] / need[b], b))
        on -= {s.record for lane in lanes for s in lane if s.byte == out}
    spare = room - sum(need.values())
    copies = 0
    want = _vr_split(_rs_copy(song), planner, on, MAX_PATTERNS)
    if want:
        # A pattern number is under `MAX_PATTERNS` even for a moment (the next
        # byte is a repeat), so the slots are freed first.
        while len(song.patterns) + want > MAX_PATTERNS and _vr_join(song):
            pass
        lanes = _vr_lanes(song, sid, det, m)
        planner = lay(on)[0]
        copies = _vr_split(song, planner, on,
                           MAX_PATTERNS - len(song.patterns))
        lanes = _vr_lanes(song, sid, det, m)
    planner, on, full = lay(on)
    if not on:
        return bytes(blob)
    worth = {b: planner.covered[b] for b in worth if b in planner.covered}
    song.tables[0] = packed
    for record in song.records:
        record[_VR_WAVE] = moved.get(record[_VR_WAVE], record[_VR_WAVE])
    for body in song.patterns:
        for r in range(0, len(body), 4):
            if body[r + 2] == CMD_SETWAVEPTR:
                body[r + 3] = moved.get(body[r + 3], body[r + 3])
    enter: Dict[Tuple[int, _VrState], int] = {}
    for byte in sorted(worth):
        speed = _vr_speed(song.tables[3], byte)
        rows, entry = _vr_loop(_vr_bound(byte), m, speed, speed,
                               len(packed) + 1)
        packed += rows
        enter.update({(byte, state): at for state, at in entry.items()})
    for (pattern, r), key in planner.entries.items():
        if song.patterns[pattern][4 * r + 2] == CMD_TONEPORTA:
            song.patterns[pattern][4 * r:4 * r + 2] = [GT_REST, 0]
        song.patterns[pattern][4 * r + 2:4 * r + 4] = [CMD_SETWAVEPTR,
                                                       enter[key]]
    aimed: Dict[int, int] = {}
    for (pattern, r), (calls, cmd, data) in sorted(slides.items()):
        if calls not in aimed:
            aimed[calls] = len(packed) + 1
            packed += _vr_slide_rows(calls)
        song.patterns[pattern][4 * r + 2:4 * r + 8] = [
            CMD_SETWAVEPTR, aimed[calls], GT_REST, 0, cmd, data]
    for pattern, r in planner.stops - set(slides):
        song.patterns[pattern][4 * r + 2:4 * r + 4] = [CMD_SETWAVEPTR, 0]
    for pattern, r in planner.damped:
        song.patterns[pattern][4 * r + 2:4 * r + 4] = [CMD_VIBRATO, 0]
    for k in full:
        song.records[k - 1][_VR_STBL] = 0
    if len(song.tables[3]) > GT_MAX_TABLELEN or any(
            packed_pattern_size(pattern_rows(song.patterns[p]))
            > PACKED_PATTERN_LIMIT for p in
            {p for p, _r in {*planner.entries, *planner.stops,
                             *planner.damped}}):
        if log is not None:
            log("Vibrato resync..........: declined, a table or a pattern "
                "over its size")
        return bytes(blob)
    if log is not None:
        log(f"Vibrato resync..........: {len(planner.entries)} entry(ies) and "
            f"{len(planner.stops)} stop(s) on {len(worth)} loop(s) "
            f"({', '.join(f'${b:02X}' for b in sorted(worth))}), records "
            f"{', '.join(f'${k:02X}' for k in sorted(on))} "
            f"({len(planner.damped)} row(s) held still), {len(slides)} "
            f"slide(s) on the tie's own row, {copies} pattern "
            f"cop(ies), {len(song.patterns)} patterns, wavetable "
            f"{len(wave)} -> {len(packed)} rows")
    return song.blob()

"""The command-table engine's pitch, call by call (`convert(call_pitch=)`).

Two blocks of that player write a voice's frequency on every call, and neither
is a vibrato or a slide Goattracker's own effects can say. Both are read from
Chicken_Song; the first is Hollywood_or_Bust's too (`$05CE`).

**The LFO** (Chicken_Song `$1199`-`$126F`; `lfo_wave` quotes the walk). A
record with a parameter byte (+5) puts the voice at `note + value * count *
((freq(note) - freq(note - 1)) >> 4)`, `value` being the next byte of a table
at a per-voice index that no note resets. Goattracker's vibrato restarts at
each note, skips the call that fetches a row and halves the interval a whole
number of times, so it swings in another phase and at another depth.

**The stored-waveform fall** (`$133B`, `detect._find_stored_wave_fall`). A
record with effect bit $01 opens on the voice's own waveform (`$15ED,X`: noise
on voices 0 and 2, a triangle on voice 1), takes its own from call
`first_call`, and from the call after it the frequency's HIGH byte is one lower
each call, down to 1. `stored_fall` carries it only beside bit $02's
alternation, and a chord (`cmd_chord`) writes over it.

**What is written.** Wavetable programs, on the finished song. Every row is one
call, tick 0 of a row without a note included, so a program and the player step
together from the note's first frame to the call before the next note's own (the
one the packed player spends on the note's init).

* A fall is the voice's waveform, a delay, the record's waveform and one
  `F2 $0100` a call. The steps are one run all programs share, entered where as
  many are left as the note's high byte allows (`_cp_falls`).
* A swing is one cycle a (table, count): a step a call, each a semitone above
  the note halved `r` times. The steps are chosen over the whole cycle, so that
  every position names the semitone the player's does and is as near it as such
  steps come (`_cp_cycle`), at the player's depth over the period; a count that
  is no power of two never drifts. A note enters it through a lead for the
  index it opens on: the semitone nearest the player's first position, up to
  three steps, a jump (`_cp_leads`).

A note says which lead with a `CMD_SETWAVEPTR` on its own row; the record's
pointer is the lead most notes ask for. Plays of a pattern that open on other
indexes get patterns of their own, and a loop that comes round at another index
is written out until it repeats or the ten minutes are over (`_cp_passes`).

A chord's note this play of its pattern sounds with the chord off
(`Detection.cmd_chord_bare`) is written back to the note the player reads.

**What stays.** A note under a slide, one tied to another pitch, one whose
command column is taken (it plays the record's lead), a record whose program
says more than its waveform, and a record with an effect bit that writes the
pitch after the LFO. What the wavetable has no room for: the leads are laid in
the order of what each brings nearer per row, and a note without one takes the
laid lead that stands nearest its own.

-S1 only: a step is one call and the player's is one frame.
"""
from __future__ import annotations

import dataclasses
import functools
from collections import Counter
from typing import Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

from ..detect import Detection
from ..sidfile import SidFile, find_freq_table
from .constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, CMD_VIBRATO,
                        GT_FIRST_NOTE, GT_LAST_NOTE, GT_MAX_TABLELEN,
                        GT_WAVE_JUMP, GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE,
                        WAVECMD_PORTADOWN, WAVECMD_PORTAUP)
from .dead_blocks import reached_rows, remap_rows, remap_setwaveptr
from .drum_pre_onset import drum_record_index
from .lfo_wave import LFO_HOLD, LFO_SPEED_RELATIVE, _byte, _walk_reads
from .pulse import pattern_rows
from .pulse_recut import CutVoice, fold_patterns
from .pulse_resync import _RsSong, _rs_copy, _rs_read
from .vibrato_row_laps import LAP_REACH_FRAMES
from .vibrato_rows import (_VW_DATA_ROOM, _vw_data_bytes, _vw_plays)

_CP_WAVE, _CP_VIB, _CP_VIB_DELAY, _CP_NAME = 2, 5, 6, 9
# Record byte +7's bits whose blocks write the pitch or the waveform.
_CP_PITCH_BITS = 0x07
_CP_SEMITONE = 2 ** (1 / 12)
# The finest step, one of the player's units (`$10` a semitone): the grid a
# cycle is laid on.
_CP_GRID = 16
_CP_SHIFTS = range(_CP_GRID.bit_length())
_CP_LEAD = 3                            # the most steps before the cycle
_CP_FALL_STEP = (0x01, 0x00)            # $0100 a call, an absolute speed row
_CP_NO_TRANSPOSE = 0xF0


class _CpNote(NamedTuple):
    """An untied note one of the two blocks sounds."""
    play: Tuple[int, int]               # (track, play)
    row: int
    instr: int
    group: tuple                        # what its program is chosen by
    calls: int                          # up to the next note's init
    free: bool                          # its command column is
    lower: Optional[int] = None         # a chord's note played without the
    #                                     chord: semitones it is written high


class _CpLead(NamedTuple):
    rows: Tuple[Tuple[int, int, int], ...]  # (left, sign, shift) or a hold
    semitone: int
    enters: int                         # the cycle's step it goes on with
    cost: float


# --- the cycle --------------------------------------------------------------

def _cp_at(semitones: int) -> float:
    """The pitch `semitones` off the note, in semitones above it."""
    return (_CP_SEMITONE ** semitones - 1) / (_CP_SEMITONE - 1)


def _cp_names(position: float) -> Optional[int]:
    """The semitone nearest a position; None half way between two."""
    apart = sorted((abs(_cp_at(k) - position), k) for k in range(-13, 14))
    return None if apart[1][0] - apart[0][0] < 1e-9 else apart[0][1]


@functools.lru_cache(maxsize=None)
def _cp_miss(position: float, target: float) -> float:
    """How far off a position is, squared; one that names another semitone
    than the player's stands half a semitone further."""
    named = _cp_names(position)
    return (0.25 * (named is None or named != _cp_names(target))
            + (position - target) ** 2)


@functools.lru_cache(maxsize=None)
def _cp_cycle(targets: Tuple[float, ...]) -> Optional[Tuple[tuple, ...]]:
    """The steps `(sign, shift)` into each target from the one before it (the
    last, for the first), the cycle closing on itself; a held one is (0, 0).
    A swing deeper or shallower than the player's is charged as if every call
    stood that far off."""
    n = len(targets)
    moves = [targets[j] - targets[j - 1] for j in range(n)]
    deep = sum(map(abs, moves)) / 2

    def steps(j: int) -> List[Tuple[int, tuple]]:
        if not moves[j]:
            return [(0, (0, 0))]
        sign = 1 if moves[j] > 0 else -1
        return [(sign * (_CP_GRID >> r), (sign, r)) for r in _CP_SHIFTS]

    best = None
    near = round(targets[-1] * _CP_GRID)
    reach = _CP_GRID // 4
    for first in range(near - reach, near + reach + 1):
        # {(position, travel): (cost, steps)}
        states: Dict[Tuple[int, int], Tuple[float, tuple]] = {
            (first, 0): (0.0, ())}
        for j in range(n):
            after: Dict[Tuple[int, int], Tuple[float, tuple]] = {}
            for (at, gone), (cost, path) in states.items():
                for move, step in steps(j):
                    q = at + move
                    if abs(q / _CP_GRID - targets[j]) > 0.5:
                        continue
                    got = cost + _cp_miss(q / _CP_GRID, targets[j])
                    key = q, gone + abs(move)
                    if key not in after or got < after[key][0]:
                        after[key] = (got, path + (step,))
            states = after
        for (at, gone), (cost, path) in states.items():
            cost += n * (gone / 2 / _CP_GRID - deep) ** 2
            if at == first and (best is None or cost < best[0]):
                best = cost, path
    return None if best is None else best[1]


def _cp_size(step: tuple) -> float:
    return step[0] / (1 << step[1])


def _cp_leads(targets: Tuple[float, ...], cycle: Tuple[tuple, ...],
              walk: Tuple[int, ...], lengths: Counter
              ) -> Dict[int, _CpLead]:
    """{rows of steps: the best lead with as many} for the notes that open
    where `walk` (the table index on each call) says, `lengths` of them."""
    longest = max(lengths)
    heard = [sum(n for size, n in lengths.items() if size > k)
             for k in range(longest)]
    want = [targets[j] for j in walk[:longest]]
    period = len(targets)
    every = [(0, 0)] + [(s, r) for s in (1, -1) for r in _CP_SHIFTS]
    out: Dict[int, _CpLead] = {}
    for count in range(_CP_LEAD + 1):
        if count >= longest:
            break
        paths = [()]
        for _ in range(count):
            paths = [p + (s,) for p in paths for s in every]
        # Where the index leaves the table's own order is behind the lead.
        if any(walk[k] != (walk[k - 1] + 1) % period
               for k in range(count + 1, longest)):
            continue
        enters = (walk[count] + 1) % period
        for semitone in (0, 1, -1):
            scale = _CP_SEMITONE ** semitone
            for path in paths:
                at = _cp_at(semitone)
                cost = heard[0] * _cp_miss(at, want[0])
                for k in range(1, longest):
                    step = (path[k - 1] if k <= count
                            else cycle[(enters + k - count - 1) % period])
                    at += _cp_size(step) * scale
                    cost += heard[k] * _cp_miss(at, want[k])
                    if count in out and cost >= out[count].cost:
                        break
                else:
                    if count not in out or cost < out[count].cost:
                        out[count] = _CpLead(path, semitone, enters, cost)
    return out


# --- what the player does ---------------------------------------------------

class _CpPlayer:
    """The two blocks as the image holds them."""

    def __init__(self, sid: SidFile, det: Detection) -> None:
        from ..cmd_chord import find_cmd_chord
        self.sid, self.det, self.tv = sid, det, det.table_vibrato
        self.frames = max(1, det.frames_per_row)
        chord = find_cmd_chord(sid, det)
        fall = det.stored_wave_fall
        self.intro = (chord.intro_table if fall is not None
                      and chord is not None and chord.intro_table >= 0
                      and chord.intro_frames == fall.first_call >= 2 else -1)
        self.table = find_freq_table(sid)

    def record(self, i: int, k: int) -> int:
        at = self.det.instr_start + i * self.det.instr_stride + k
        return self.sid.data[at] if 0 <= at < len(self.sid.data) else 0

    def swing(self, i: Optional[int]) -> Optional[Tuple[int, int]]:
        """(table address, count) of a record the LFO block runs for."""
        if i is None or self.tv is None or self.tv.index_cell < 0:
            return None
        byte = self.record(i, self.tv.offset)
        table = byte >> 4
        if not byte or table >= len(self.tv.bases) or not self.tv.bases[table]:
            return None
        return self.tv.bases[table], byte & 0x0F

    def targets(self, table: int, count: int) -> Optional[Tuple[float, ...]]:
        """The positions of one period, in semitones above the note."""
        got = _walk_reads(self.sid, table, 0, 256)
        if got is None or 0 not in got[1][1:]:
            return None
        period = got[1].index(0, 1)
        return tuple(v * self.unit(count) for v in got[0][:period])

    def unit(self, count: int) -> float:
        """A table value of 1, in semitones above the note."""
        return count / (1 << self.tv.unit_shift) / _CP_SEMITONE

    def top(self, note: int) -> Optional[int]:
        """The high byte of a Goattracker pitch in the player's own table."""
        if self.table is None:
            return None
        at = self.sid.to_offset(self.table.addr) + 2 * (note
                                                        - self.table.shift)
        if not 0 <= note - self.table.shift < self.table.length:
            return None
        return self.sid.data[at + 1] if at + 1 < len(self.sid.data) else None


class _CpPass(NamedTuple):
    plays: list                         # vibrato_rows._VwPlay
    back: int                           # the play its end goes to
    count: int


def _cp_step(player: _CpPlayer, i: Optional[int], idx: int, frames: int
             ) -> Optional[int]:
    """The index after `frames` calls under record `i`; None off the image."""
    swing = player.swing(i)
    if swing is None:
        return idx
    got = _walk_reads(player.sid, swing[0], idx, frames)
    return None if got is None else (got[1][-1] + 1) & 0xFF


def _cp_passes(song: _RsSong, player: _CpPlayer, t: int,
               index: Dict[int, Optional[int]], most: int
               ) -> Optional[_CpPass]:
    """Track `t` with its loop written out until a pass opens where an earlier
    one did, or behind the reach; at most `most` passes."""
    plays = _vw_plays(song, t)
    if not plays:
        return None
    first = max((k for k, p in enumerate(plays) if p.first), default=0)
    out = list(plays)
    idx: Optional[int] = _byte(player.sid, player.tv.index_cell + t % 3)
    rec: Optional[int] = None
    frame, at = 0, 0
    opened: Dict[tuple, int] = {}
    while True:
        while at < len(out):
            if (at - first) % (len(plays) - first) == 0 and at >= first:
                key = rec, idx
                if (key in opened or frame >= LAP_REACH_FRAMES
                        or len(opened) == most):
                    return _CpPass(out[:at], opened.get(key, first),
                                   max(1, len(opened)))
                opened[key] = at
            for _cell, instr, _cmd, _data in out[at].rows:
                if instr:
                    rec = index.get(instr)
                idx = _cp_step(player, rec, idx, player.frames)
                if idx is None:
                    return None
                frame += player.frames
            at += 1
        out += plays[first:]


def _cp_notes(player: _CpPlayer, t: int, made: _CpPass,
              index: Dict[int, Optional[int]], plain: Set[int]
              ) -> List[_CpNote]:
    """The untied notes of a track either block sounds, with the program each
    is due. A chord's note is not one, except where this play of its pattern
    comes with the chord off."""
    voice = t % 3
    rows = [(k, r, row, play.transpose) for k, play in enumerate(made.plays)
            for r, row in enumerate(play.rows)]
    instr, idx = 0, _byte(player.sid, player.tv.index_cell + voice)
    seen = []
    for k, r, (cell, named, cmd, data), shift in rows:
        instr = named or instr
        seen.append((instr, idx, cell + shift
                     if GT_FIRST_NOTE <= cell <= GT_LAST_NOTE else None))
        idx = _cp_step(player, index.get(instr), idx, player.frames)
    out = []
    for x, (k, r, (cell, _named, cmd, data), _shift) in enumerate(rows):
        instr, idx, note = seen[x]
        lower = (player.det.cmd_chord_bare.get((t, x * player.frames))
                 if cmd == CMD_SETWAVEPTR else None)
        if (note is None or cmd in range(1, CMD_VIBRATO + 1)
                or cmd == CMD_SETWAVEPTR and lower is None
                or instr not in plain):
            continue
        end = x + 1
        while end < len(rows):
            on, at = rows[end][2][2], seen[end][2]
            if at is not None and on != CMD_TONEPORTA:
                break
            if at not in (None, note) or on in range(1, CMD_TONEPORTA):
                note = None             # bent, or tied to another pitch
                break
            end += 1
        if note is None:
            continue
        i = index[instr]
        calls = (end - x) * player.frames - 1
        group = _cp_group(player, i, voice,
                          note - (lower or 0) - GT_FIRST_NOTE, idx, calls)
        if group is not None:
            out.append(_CpNote((t, k), r, instr, group, calls,
                               not cmd and not data or lower is not None,
                               lower))
    return out


def _cp_group(player: _CpPlayer, i: int, voice: int, note: int, idx: int,
              calls: int) -> Optional[tuple]:
    bits = player.record(i, 7) & _CP_PITCH_BITS
    swing = player.swing(i)
    if swing is not None:
        if bits or not swing[1]:
            return None
        got = _walk_reads(player.sid, swing[0], idx, 1)
        return ("swing", player.record(i, 2)) + swing + (got[1][0],)
    if bits != 1 or player.intro < 0:
        return None
    top, opens = player.top(note), _byte(player.sid, player.intro + voice)
    if not top or not opens or opens < 0x10:
        return None
    most = top - 1
    due = min(calls - 1 - player.det.stored_wave_fall.first_call, most)
    return ("fall", player.record(i, 2), opens, max(0, due), most)


# --- laying them ------------------------------------------------------------

class _CpTable:
    """The wavetable and the speed table being filled."""

    def __init__(self, song: _RsSong) -> None:
        self.wave, self.speed = song.tables[0], song.tables[3]

    def room(self) -> int:
        return GT_MAX_TABLELEN - len(self.wave)

    def speed_row(self, entry: Tuple[int, int]) -> int:
        if entry not in self.speed:
            self.speed.append(entry)
        return self.speed.index(entry) + 1

    def step(self, step: tuple) -> Tuple[int, int]:
        sign, shift = step
        if not sign:
            return LFO_HOLD
        return (WAVECMD_PORTAUP if sign > 0 else WAVECMD_PORTADOWN,
                self.speed_row((LFO_SPEED_RELATIVE, shift)))

    def lay(self, rows: Sequence[Tuple[int, int]]) -> int:
        self.wave += rows
        return len(self.wave) - len(rows) + 1


def _cp_falls(table: _CpTable, player: _CpPlayer, notes: List[_CpNote]
              ) -> Dict[tuple, int]:
    """{group: the row its program starts on} for the falls, or {} where the
    table has no room for them."""
    waves = {n.group[1] for n in notes}
    out: Dict[tuple, int] = {}
    for wave in sorted(waves):
        mine = {n.group for n in notes if n.group[1] == wave}
        run = max(due for _k, _w, _o, due, _m in mine)
        # Per opening waveform, the fewest entries that leave every note at
        # least the steps it is due and at most those its high byte allows.
        entries: List[Tuple[int, int, List[tuple]]] = []
        for opens in sorted({g[2] for g in mine}):
            left = sorted((g for g in mine if g[2] == opens),
                          key=lambda g: g[4])
            while left:
                steps = min(left[0][4], run)
                taken = [g for g in left if g[3] <= steps]
                entries.append((steps, opens, taken))
                left = [g for g in left if g not in taken]
        entries.sort(key=lambda e: (e[0] != run, e[1], -e[0]))
        # The first falls through into the run; the others jump into it.
        size = run + 1 + sum(3 + (k > 0 or e[0] != run)
                             for k, e in enumerate(entries))
        if size > table.room():
            continue
        delay = player.det.stored_wave_fall.first_call - 2
        down = (WAVECMD_PORTADOWN, table.speed_row(_CP_FALL_STEP))
        body = [(delay, GT_WAVE_NO_NOTE), (wave, GT_WAVE_NO_NOTE)]
        if entries[0][0] == run:
            head = table.lay([(entries[0][1], 0)] + body)
            for g in entries[0][2]:
                out[g] = head
            entries = entries[1:]
        start = table.lay([down] * run + [(GT_WAVE_JUMP, 0)])
        for steps, opens, taken in entries:
            head = table.lay([(opens, 0)] + body
                             + [(GT_WAVE_JUMP, start + run - steps)])
            for g in taken:
                out[g] = head
    return out


@dataclasses.dataclass
class _CpSwing:
    """One (waveform, table, count)'s notes."""
    targets: Tuple[float, ...]
    cycle: Tuple[tuple, ...]
    # By the index a note opens on: where the player puts it, call by call,
    # how long its notes are and, inside the table, the leads into the cycle.
    wants: Dict[int, Tuple[float, ...]]
    lengths: Dict[int, Counter]
    leads: Dict[int, Dict[int, _CpLead]]

    def held(self, idx: int) -> float:
        """How far off the notes are on a pitch that never moves."""
        return sum(n * sum(map(abs, self.wants[idx][:size]))
                   for size, n in self.lengths[idx].items())


def _cp_swings(player: _CpPlayer, notes: List[_CpNote]
               ) -> Dict[tuple, _CpSwing]:
    out: Dict[tuple, _CpSwing] = {}
    for key in sorted({n.group[:4] for n in notes}):
        _kind, _wave, table, count = key
        targets = player.targets(table, count)
        cycle = None if targets is None or len(targets) < 2 else (
            _cp_cycle(targets))
        if cycle is None:
            continue
        lengths: Dict[int, Counter] = {}
        for n in notes:
            if n.group[:4] == key:
                lengths.setdefault(n.group[4], Counter())[n.calls] += 1
        unit = player.unit(count)
        wants, leads = {}, {}
        for idx, sizes in lengths.items():
            got = _walk_reads(player.sid, table, idx, max(sizes))
            if got is None:
                continue
            wants[idx] = tuple(v * unit for v in got[0])
            if max(got[1]) < len(targets):
                found = _cp_leads(targets, cycle, tuple(got[1]), sizes)
                if 0 in found:
                    leads[idx] = found
        if leads:
            out[key] = _CpSwing(targets, cycle, wants, lengths, leads)
    return out


def _cp_choose(swings: Dict[tuple, _CpSwing], room: int
               ) -> Dict[tuple, Dict[int, int]]:
    """{swing: {index: rows of steps in its lead}}: what the table holds, the
    lead that brings its notes nearest per row first. A swing's first lead
    pays for the cycle, and its own jump is spared (`_cp_lay`)."""
    out: Dict[tuple, Dict[int, int]] = {}

    def short(s: _CpSwing, idx: int) -> int:
        """One step, or none where that is no further off."""
        return min((lead.cost, c) for c, lead in s.leads[idx].items()
                   if c <= 1)[1]

    def rows(idx: int, s: _CpSwing) -> int:
        return 2 + short(s, idx)

    todo = [(key, idx) for key, s in swings.items() for idx in s.leads]
    whole = {key: sum(map(s.held, s.leads))
             / (len(s.cycle) + sum(rows(i, s) for i in s.leads))
             for key, s in swings.items()}
    while todo:
        def worth(item):
            key, idx = item
            s = swings[key]
            return (s.held(idx) / rows(idx, s) if key in out
                    else whole[key]), key, -idx
        key, idx = max(todo, key=worth)
        todo.remove((key, idx))
        if key not in out:              # the swing's best lead opens it
            s = swings[key]
            mine = [i for k, i in todo if k == key] + [idx]
            todo += [(key, idx)]
            idx = max(mine, key=lambda i: (s.held(i) / rows(i, s), -i))
            todo.remove((key, idx))
        size = rows(idx, swings[key]) + (
            0 if key in out else len(swings[key].cycle))
        if size <= room:
            room -= size
            out.setdefault(key, {})[idx] = short(swings[key], idx)
        elif key not in out:
            todo = [item for item in todo if item[0] != key]
    # What is left buys longer leads, where a row brings the most.
    while True:
        longer = [((leads[c].cost - leads[more].cost) / (more - c),
                   key, idx, more)
                  for key, laid in out.items() for idx, c in laid.items()
                  for leads in (swings[key].leads[idx],)
                  for more in leads if c < more <= c + room]
        gain, key, idx, more = max(longer, default=(0, (), 0, 0))
        if gain <= 0:
            break
        room -= more - out[key][idx]
        out[key][idx] = more
    return out


def _cp_lay(table: _CpTable, key: tuple, swing: _CpSwing,
            laid: Dict[int, int]) -> Dict[tuple, int]:
    """The cycle and its leads written: {group: the row its lead starts on}.
    The lead most frames sound falls through into the cycle."""
    wave = key[1]
    period = len(swing.cycle)

    def heard(idx: int) -> int:
        return sum(size * n for size, n in swing.lengths[idx].items())

    def spelt(lead: _CpLead) -> List[Tuple[int, int]]:
        right = lead.semitone if lead.semitone >= 0 else 0x80 + lead.semitone
        return [(wave, right)] + [table.step(s) for s in lead.rows]

    order = sorted(laid, key=lambda idx: (-heard(idx), idx))
    lead = swing.leads[order[0]][laid[order[0]]]
    out = {key + (order[0],): table.lay(spelt(lead))}
    opens = lead.enters
    start = table.lay([table.step(swing.cycle[(opens + k) % period])
                       for k in range(period)])
    table.lay([(GT_WAVE_JUMP, start)])
    for idx in order[1:]:
        lead = swing.leads[idx][laid[idx]]
        out[key + (idx,)] = table.lay(spelt(lead) + [
            (GT_WAVE_JUMP, start + (lead.enters - opens) % period)])
    return out


def _cp_stand_in(swing: _CpSwing, laid: Dict[int, int], idx: int) -> int:
    """The laid index whose positions stand nearest those from `idx`."""
    want = swing.wants[idx]

    def apart(other: int) -> float:
        n = len(swing.targets)
        return sum(abs(at - swing.targets[(other + k) % n])
                   for k, at in enumerate(want))
    return min(laid, key=lambda other: (apart(other), other))


def _cp_unreached(song: _RsSong, instead: Set[int]) -> None:
    """The wavetable without the rows nothing reaches once the records
    `instead` start elsewhere, and with one of every two programs that hold
    the same rows up to a stop."""
    wave = song.tables[0]
    starts = [0 if k in instead else r[_CP_WAVE]
              for k, r in enumerate(song.records, 1)]
    roots = [*starts, *(row[3] for p in song.patterns for row in
                        pattern_rows(p) if row[2] == CMD_SETWAVEPTR)]
    same: Dict[tuple, int] = {}
    into = {}
    for start in sorted({r for r in roots if r}):
        end = start
        while end <= len(wave) and wave[end - 1][0] != GT_WAVE_JUMP:
            end += 1
        rows = tuple(wave[start - 1:end])
        whole = rows and rows[-1] == (GT_WAVE_JUMP, 0)
        into[start] = same.setdefault(rows, start) if whole else start
    kept = sorted(reached_rows(wave, into.values()))
    row_map = {row: k for k, row in enumerate(kept, 1)}
    song.tables[0] = [
        (left, row_map[right] if left == GT_WAVE_JUMP and right else right)
        for left, right in (wave[row - 1] for row in kept)]
    row_map.update({start: row_map[at] for start, at in into.items()})
    remap_rows(starts, row_map)
    for r, start in zip(song.records, starts):
        r[_CP_WAVE] = start
    remap_setwaveptr(song.patterns, row_map)


def _cp_track(voice: CutVoice, slot: Dict[int, int]) -> bytes:
    """The orderlist's bytes, runs of one play as the format's repeat."""
    from ..patterns import GT_ORDER_RESTART, GT_REPEAT, GT_TRANSPOSE_DOWN
    most = GT_TRANSPOSE_DOWN - GT_REPEAT
    out: List[int] = []
    shift, back, k = _CP_NO_TRANSPOSE, 0, 0
    plays = voice.plays
    while k < len(plays):
        b, s = plays[k]
        if k == voice.restart:
            back = len(out)
            if s != plays[-1][1]:
                shift = -1              # the end stands at another one
        if s != shift:
            out.append(s)
            shift = s
        n = 1
        while (n < most and k + n < len(plays) and plays[k + n] == (b, s)
               and k + n != voice.restart):
            n += 1
        out += [GT_REPEAT + n - 1, slot[b]] if n > 2 else [slot[b]] * n
        k += n
    return bytes(out + [GT_ORDER_RESTART, back])


def _cp_write(song: _RsSong, passes: Dict[int, _CpPass],
              commands: Dict[Tuple[int, int], Dict[int, Tuple[int, int]]]
              ) -> Tuple[Optional[_RsSong], Set[int]]:
    """`song` with the pointers on their rows, a play that takes one in a
    pattern of its own, or None where the format does not hold it; and the
    tracks that are too long."""
    from ..patterns import (GT_END_ROW, GT_ORDER_RESTART, GT_REPEAT,
                            MAX_PATTERNS)
    from ..vibrato_phase import GT_MAX_SONG_LEN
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
    written = {t for t, _k in commands}
    for t, track in enumerate(song.tracks):
        if t not in written:
            end = track.index(GT_ORDER_RESTART)
            voices[t] = CutVoice([(own[b], 0) for b in track[:end]
                                  if b < GT_REPEAT], 0, False)
            continue
        plays = []
        for k, play in enumerate(passes[t].plays):
            put = commands.get((t, k), {})
            rows = [(c - put[r][1], n, CMD_SETWAVEPTR, put[r][0]) if r in put
                    else (c, n, cmd, data) for r, (c, n, cmd, data)
                    in enumerate(pattern_rows(song.patterns[play.pattern]))]
            plays.append((number(rows), _CP_NO_TRANSPOSE + play.transpose))
        voices[t] = CutVoice(plays, passes[t].back, False)
    voices = fold_patterns(voices, bodies, MAX_PATTERNS)
    if voices is None:
        return None, written
    out = _rs_copy(song)
    used = sorted({b for v in voices.values() for b, _s in v.plays})
    slot = {b: k for k, b in enumerate(used)}
    out.patterns = [[x for row in bodies[b] for x in row] + GT_END_ROW
                    for b in used]
    for t, track in enumerate(song.tracks):
        if t in written:
            out.tracks[t] = _cp_track(voices[t], slot)
        else:
            end = track.index(GT_ORDER_RESTART)
            out.tracks[t] = bytes(slot[own[b]] if b < GT_REPEAT else b
                                  for b in track[:end]) + track[end:]
    long = {t for t in written if len(out.tracks[t]) - 2 > GT_MAX_SONG_LEN}
    if not long and _vw_data_bytes(out) > _VW_DATA_ROOM:
        long = written
    return (None if long else out), long


def _cp_plain(song: _RsSong, index: Dict[int, Optional[int]],
              player: _CpPlayer) -> Set[int]:
    """The instruments whose program holds their record's waveform and its
    note and does nothing else."""
    wave = song.tables[0]
    out = set()
    for k, i in index.items():
        if i is None or i < 0:
            continue
        own = player.record(i, 2)
        rows = reached_rows(wave, [song.records[k - 1][_CP_WAVE]])
        if own & 0xF0 and rows and all(
                left == GT_WAVE_JUMP and not right
                or right in (0, GT_WAVE_NO_NOTE)
                and (left <= GT_WAVE_LAST_DELAY or left & 0xFE == own & 0xFE)
                for left, right in (wave[r - 1] for r in rows)):
            out.add(k)
    return out


def _cp_elsewhere(passes: Dict[int, _CpPass], notes: List[_CpNote]
                  ) -> Set[int]:
    """The instruments that sound a note neither in `notes` nor with a program
    named on its row: these play the rows they have."""
    mine = {(n.play, n.row) for n in notes}
    out = set()
    for t, made in passes.items():
        instr = 0
        for k, play in enumerate(made.plays):
            for r, (cell, named, cmd, _data) in enumerate(play.rows):
                instr = named or instr
                if (GT_FIRST_NOTE <= cell <= GT_LAST_NOTE
                        and cmd not in (CMD_SETWAVEPTR, CMD_TONEPORTA)
                        and ((t, k), r) not in mine):
                    out.add(instr)
    return out


class _CpLaid(NamedTuple):
    song: _RsSong                       # its tables filled
    at: Dict[tuple, int]                # each group's program
    leads: Tuple[int, int, int]         # cycles, leads laid, leads asked for


def _cp_programs(song: _RsSong, player: _CpPlayer, notes: List[_CpNote],
                 gone: Set[int]) -> _CpLaid:
    """The programs the table holds once the records `gone` give up theirs."""
    out = _rs_copy(song)
    _cp_unreached(out, gone)
    table = _CpTable(out)
    at = _cp_falls(table, player, [n for n in notes if n.group[0] == "fall"])
    swings = _cp_swings(player, [n for n in notes if n.group[0] == "swing"])
    chosen = _cp_choose(swings, table.room())
    for key, laid in sorted(chosen.items()):
        at.update(_cp_lay(table, key, swings[key], laid))
        for idx in swings[key].wants:
            if idx not in laid:
                at[key + (idx,)] = at[
                    key + (_cp_stand_in(swings[key], laid, idx),)]
    return _CpLaid(out, at, (len(chosen), sum(map(len, chosen.values())),
                             sum(len(s.wants) for s in swings.values())))


def _cp_lay_notes(song: _RsSong, player: _CpPlayer,
                  index: Dict[int, Optional[int]],
                  passes: Dict[int, _CpPass], notes: List[_CpNote]) -> tuple:
    """(the song with every note's program, or the tracks that do not fit;
    the programs; cycles and leads; pointers written, rows taken)."""
    # A record gives its own rows up where every note it sounds is one of
    # these or names its program itself, and the table holds a program for all.
    # One that keeps them keeps its vibrato, which would run on a program's
    # held calls: its swings stay as they are.
    kept = _cp_elsewhere(passes, notes)
    notes = [n for n in notes if n.group[0] == "fall" or n.instr not in kept]
    due = {n.instr for n in notes}
    kept &= due
    while True:
        out, at, leads = _cp_programs(song, player, notes, due - kept)
        lost = {n.instr for n in notes if n.group not in at} - kept
        if not lost:
            break
        kept |= lost
        notes = [n for n in notes if n.instr not in lost]
    own: Dict[int, int] = {}
    for k in due - kept:
        votes: Counter = Counter()
        for n in notes:
            if n.instr == k:
                votes[at[n.group]] += n.calls
        taken_rows = {at[n.group] for n in notes if n.instr == k
                      and not n.free}
        own[k] = max(votes, key=lambda row: (row in taken_rows, votes[row],
                                             -row))
        out.records[k - 1][_CP_WAVE] = own[k]
        out.records[k - 1][_CP_VIB] = out.records[k - 1][_CP_VIB_DELAY] = 0
    commands: Dict[Tuple[int, int], Dict[int, Tuple[int, int]]] = {}
    taken = asked = 0
    for n in notes:
        row = at.get(n.group)
        if row is None or row == own.get(n.instr) and n.lower is None:
            continue
        if not n.free:
            taken += 1
            continue
        commands.setdefault(n.play, {})[n.row] = row, n.lower or 0
        asked += 1
    done, long = _cp_write(out, passes, commands)
    return done or long, at, leads, asked, taken


def pitch_by_call(blob: bytes, sid: SidFile, det: Detection, multiplier: int,
                  log=None) -> bytes:
    """`blob` with the LFO's swings and the stored-waveform falls as wavetable
    programs of their own phase (module docstring). Unchanged where the player
    is another, a frame is more than one call, or nothing fits."""
    if (det.table_vibrato is None or det.table_vibrato.index_cell < 0
            or multiplier > 1 or det.instr_start < 0):
        return bytes(blob)
    song = _rs_read(blob)
    if song is None or len(song.tracks) // 3 > max(1, sid.subtunes):
        return bytes(blob)
    player = _CpPlayer(sid, det)
    index = {k: drum_record_index(bytes(r[_CP_NAME:]))
             for k, r in enumerate(song.records, 1)}
    plain = _cp_plain(song, index, player)
    most = {t: LAP_REACH_FRAMES for t in range(len(song.tracks))}
    while True:
        passes, notes = {}, []
        for t in most:
            made = _cp_passes(song, player, t, index, most[t])
            if made is None:
                continue
            mine = _cp_notes(player, t, made, index, plain)
            if made.count > 1 and not any(n.group[0] == "swing"
                                          for n in mine):
                # Nothing in it hears the index.
                made = _cp_passes(song, player, t, index, 1)
                mine = _cp_notes(player, t, made, index, plain)
            passes[t] = made
            notes += mine
        if not notes:
            return bytes(blob)
        done, at, leads, asked, taken = _cp_lay_notes(song, player, index,
                                                      passes, notes)
        if not at:
            return bytes(blob)
        if isinstance(done, _RsSong):
            break
        # The passes that do not fit, the last ones first.
        short = {t: passes[t].count - 1 for t in done if passes[t].count > 1}
        if not short:
            return bytes(blob)
        most.update(short)
    if log is not None:
        laid = Counter(n.group[0] for n in notes if n.group in at)
        log(f"Pitch by calls..........: {laid['fall']} stored-wave fall(s) and "
            f"{laid['swing']} LFO swing(s) over the passes written, "
            f"{leads[0]} cycle(s) with {leads[1]} of {leads[2]} lead(s), "
            f"wavetable {len(song.tables[0])} -> {len(done.tables[0])}, "
            f"patterns {len(song.patterns)} -> {len(done.patterns)}, "
            f"{asked} pointer(s), {taken} row(s) taken")
    return done.blob()

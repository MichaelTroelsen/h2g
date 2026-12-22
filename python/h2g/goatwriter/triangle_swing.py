"""The global-triangle vibrato's own swing, frame by frame, as a wavetable loop.

The player (`detect._find_triangle_vibrato`, 25 corpus files) adds
`fold(counter & 7) * X` to the note, `X = (freq(note + 1) - freq(note)) >>
(byte + 1)` and `fold` = 0 1 2 3 3 2 1 0 (Master_of_Magic `$C1A0-$C1FA`), off
one play-entry counter for the whole tune, on every frame but the note-fetch
one, which sounds the bare note. Goattracker's vibrato (gplay.c:795-801) is a
triangle AROUND the note with a phase of its own that restarts at the note:
the same record swings `1.5 * X` flat and up to half a swing out of step.

**Why not lift the note and keep Goattracker's vibrato** (the first form of this
pass, `vibrato_centre`: two portamento steps ahead of an `$F4`). It raised `aud`
on Master_of_Magic (.9543 -> .9560) and took `bend` .995 -> .916. Note by note
(C:/t/master-of-magic-vibrato-centre-bend, voice 0, -t 180): the shipped .995 was
two errors cancelling -- record `$0C20`'s clean swing over-counted (182304
against the original's 131952, because the flat swing never crosses the
boundary to the next table note the original's crosses, where siddump prints
a tie and counts no bend), every other record's under-counted -- and the lift
repaired the first only. What it left short: the swing's first step (the
original goes 0, 2, 3, 3; ours was already lifted on the fetch frame), and the
`$0C20` notes whose bit-$02 fall resets the pitch to the note, where the lift
was lost for the fall and for the tied note after it. And it lifted the notes
the player does NOT vibrate (shorter than its length gate), which then sounded
`1.5 * X` sharp.

**What is emitted instead.** `X` is a note-relative speed-table entry
(`$80, byte + 1`) and `2 * X` another (`$80, byte`), and the triangle moves by
`X` or nothing from frame to frame, so the whole swing is a wavetable loop of
eight frames (`swing_loop`): `$F1 X` up, a hold, `$F2 X` down, and a
relative-note-0 row on the frame the fold comes back to 0, which re-anchors it.
A note enters the loop at its own counter value: `swing_head` sounds the bare
note on the fetch frame, moves to `fold(counter + 1)` on the next and jumps to
the loop's row for the one after. No constant is fitted; depth, rate and phase
are the player's.

* Only a note the player vibrates names the swing, through a copy of its
  instrument with no vibrato of its own; the record keeps its plain block for
  the notes under the length gate, whose rows already carry `CMD_VIBRATO 0`. The
  long notes' `CMD_VIBRATO` rows are set to 0 too: a hold row runs the
  continuous effect.
* A tie goes through: the loop runs on the global counter, as the player's does.
* **The bit-$02 fall** (`goatwriter.skydive`) alternates a frame of the swing with
  a store of `high(note) - k` in the high byte. Its held program sounds the bare
  note in between; `fall_program` puts the swing back there: `note`, then the
  move to `fold(counter)`, and on the store frames `$F2 k:00` with the swing
  taken off again. After the last store it re-enters the loop on the tied note
  that follows. Pitch-independent, so one program serves every note, as the
  held one did, in as many rows. A record whose vibrato byte is above 1 takes
  `fitted_fall` there, in as many rows again: its peak has no spelling from
  the note.

**The unit is read off Goattracker's note table, the player's off its own**,
and on a few notes the two intervals shift to units one apart (Monty_on_the_Run
note 50: 37 for the player's 36, so the loop swings 111 for 108). The record's
own vibrato halves that unit and drops the odd one: it swings 108. With
`record_depth` (`swing_record_depth`) a note keeps the record where the record's
peak-to-peak is strictly nearer the player's than the loop's (`_record_depth`):
both sides come from the two note tables and the entry emitted, so no threshold
is chosen. It trades the loop's phase on those notes for their depth, so it is
off by default and per song.

**What declines** (and keeps the record's own vibrato): a block that is not the
plain `wave, wave, wave, $FF, $FF`; a note whose row does not read on ONE counter
value every time the orderlists play it, or whose rows carry a slide, or whose
first move is three units on a song of one call a frame; more calls a frame than
two (the fall needs exactly two); a program the wavetable has no room for. Rows no record reaches any more (`_free_runs`) are reused first.
Where a program still does not fit, the whole pass runs again on the table
`tri_loop.compact` packs -- dead rows out, a program written twice pointed at
once -- which gathers the holes too short for a block into one run at the end.
Only then: a table that fits keeps its rows where they are, byte for byte.

**Where the packed table is still short** (Chimera by 3 rows, Gerry_the_Germ by
4) the song is not declined (`_fit_partly`): instruments keep their record,
the one whose vibrato the song plays for the fewest frames first, until the
rest fit; then each of those is laid after all, most used first, where the
table has room for it (Gerry_the_Germ's shared loops free nothing until a
depth's last instrument goes, so four of its six come back). The frames are the
song's own, one lap of every orderlist (`_swing_frames`); no score picks them.
"""
from __future__ import annotations

from collections import Counter
from math import log2
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from ..detect import Detection
from ..sidfile import SidFile
from .constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_MAX_INSTRUMENTS, GT_MAX_TABLELEN,
                        GT_MAX_VIB_SHIFT, GT_REST, GT_WAVE_FIRST_CMD,
                        GT_WAVE_JUMP, GT_WAVE_LAST_CMD, GT_WAVE_NO_NOTE,
                        SPEED_NOTE_RELATIVE)

TS_UP, TS_DOWN = GT_WAVE_FIRST_CMD + 1, GT_WAVE_FIRST_CMD + 2
TS_VIBRATO = 4
TS_PERIOD = 8
TS_WAVE_AT, TS_STBL_AT, TS_DELAY_AT, TS_NAME_AT = 2, 5, 6, 9
TS_PLAIN_ROWS = 5
# Commands a swinging note's rows may carry: none, the vibrato the swing
# replaces, a tie, and the one-shot register and pointer writes.
TS_ROW_COMMANDS = frozenset({0, CMD_TONEPORTA, TS_VIBRATO, 5, 6, 9,
                             0xA, 0xB, 0xC, 0xD, 0xF})
SwingRow = Tuple[int, int]


def fold(counter: int) -> int:
    """`AND #$07 / CMP #$04 / BCC / EOR #$07`: 0 1 2 3 3 2 1 0."""
    c = counter & 7
    return c ^ 7 if c >= 4 else c


def _swing_hold(calls: int) -> List[SwingRow]:
    """`calls` play calls that change nothing (a delay row of value v lasts
    v + 1 calls: gplay.c:697-704)."""
    return [(calls - 1, GT_WAVE_NO_NOTE)] if calls > 0 else []


def swing_loop(one: int, multiplier: int
               ) -> Tuple[List[SwingRow], Dict[int, int]]:
    """(rows, {counter value: 0-based row its frame starts on}); the caller
    appends the jump back to row 0. `one` is the speed-table row of `X`."""
    rows: List[SwingRow] = []
    at: Dict[int, int] = {}
    for c in range(TS_PERIOD):
        at[c] = len(rows)
        step = fold(c) - fold(c - 1)
        if not step:
            rows += _swing_hold(multiplier)
            continue
        rows.append((0, 0) if not fold(c)
                    else (TS_UP if step > 0 else TS_DOWN, one))
        rows += _swing_hold(multiplier - 1)
    return rows, at


def swing_entry(counter: int, one: int, two: int, multiplier: int
                ) -> Optional[List[SwingRow]]:
    """The frame after a fetch: from the bare note to `fold(counter)`."""
    moves = {0: [], 1: [(TS_UP, one)], 2: [(TS_UP, two)],
             3: [(TS_UP, two), (TS_UP, one)]}[fold(counter)]
    if len(moves) > multiplier:
        return None
    return moves + _swing_hold(multiplier - len(moves))


def swing_head(wave: int, counter: int, one: int, two: int,
               multiplier: int) -> Optional[List[SwingRow]]:
    """A note's first two frames, `counter` the player's on the fetch frame;
    the caller appends the jump to the loop's row for `counter + 2`."""
    entry = swing_entry(counter + 1, one, two, multiplier)
    if entry is None:
        return None
    return [(wave, 0)] + _swing_hold(multiplier - 1) + entry


def fall_program(counter: int, frames: int, high: Callable[[int], int],
                 one: int, two: int) -> List[SwingRow]:
    """The bit-$02 window at two calls a frame, the swing on its other frames.

    `counter` is the player's on the window's first frame, `high(k)` the
    speed-table row of `$100 * k`. The store runs on every odd counter value,
    `k` = 0, 1, 2 ... (`skydive`). The window row's own tick 0 is the last call
    of the frame before (`skydive_row_offset`), which the first row holds.
    A store frame steps down from the swing's frame before it and takes that
    frame's swing off on its second call; three units are not one shift, so
    after the peak one unit stays on. Stepping down from the note there
    instead gives that store's high byte exactly and was measured: `aud`
    +.0002, `bend` 1.006 -> .968, because G-6's `65F6` store (ours `6553`, the
    low byte being the player's) then falls the other side of siddump's note
    boundary with nothing beside it to make up the step (historical)."""
    rows, k = _swing_hold(1), 0
    for i in range(frames):
        c = counter + i
        if c & 1:
            if not k:
                rows += [(0, 0)] + _swing_hold(1)
            else:
                rows.append((TS_DOWN, high(k)))
                rows += {0: _swing_hold(1), 1: [(TS_DOWN, one)]}.get(
                    fold(c - 1), [(TS_DOWN, two)])
            k += 1
            continue
        # Three units are `note + 1` less one: 0.74 of the interval for 0.75.
        rows += {0: [(0, 0)] + _swing_hold(1), 1: [(0, 0), (TS_UP, one)],
                 2: [(0, 0), (TS_UP, two)],
                 3: [(0, 1), (TS_DOWN, one)]}[fold(c)]
    return rows


def fitted_fall(counter: int, frames: int, byte: int,
                notes: Sequence[Tuple[int, int, int, int, int]],
                speed: Callable[[int, int], int]) -> List[SwingRow]:
    """`fall_program`'s window as the program nearest the player's own pitch.

    `notes` are the notes that play it, each (Goattracker's frequency, its
    interval to the next note, the player's frequency, the player's `X`, times
    played); `speed(hi, lo)` is the speed-table row holding those two bytes.

    A store writes the high byte alone (One_Man_and_his_Droid $1352 `STA
    $D401,Y`): the voice sounds `high(note) - k` over the low byte the swing
    wrote on that frame, and how often `note + fold * X` has carried into the
    high byte by then is each note's own. One program serves every note, so it
    cannot be right for all of them. The rows are therefore chosen, not
    written down: over every program of one row a call made of a hold, a
    return to the note, a move by `X / 2` to `4 * X` and a move of the high
    byte, the one whose distance from the player's frequency -- in pitch, on
    both calls of every frame, over every time a note is played -- is least.

    For a vibrato byte above 1 only. At byte 1 `note + 1` less one unit IS the
    peak, so `fall_program` ends every swing frame on the player's pitch, and
    this one, which trades those frames against the stores, was measured worse
    on Master_of_Magic (`aud` .9571 -> .9566, `bend` 1.006 -> .986, `travel`
    1.011 -> 1.033, `cents` .982 -> .980). Above it that row is `7 * X`: on
    One_Man_and_his_Droid (byte 2) `cents` fell .991 -> .982. Writing `4 * X`
    there instead gave `aud` .9479 and `travel` .984: the peak stood 157 over
    the player's 5496, which on D#6 and A-5 took the steps of offsets 29-38
    past an eighth of the pitch, where `travel` stops counting them. This
    program: `aud` .9452 -> .9481, `bend` .908 -> .960, `travel` .987 ->
    1.009, `cents` and `tiefr` level (v0.5.741, -t 180, against
    `triangle_loop`, historical)."""
    half = byte + 2                         # the shift of `X / 2`
    units = [1 << i for i in range(4)]      # in halves of `X`: X / 2 .. 4 * X
    top = max(units)
    deep = frames // 2 + 2
    states = [(a, m) for a in range(-top, top + 1) for m in range(deep)]
    best: Dict[Tuple[int, int], float] = {(0, 0): 0.0}
    came: List[Dict[Tuple[int, int],
                    Tuple[Tuple[int, int], Tuple[str, int]]]] = []
    k = 0
    for i in range(frames):
        c = counter + i
        cost = dict.fromkeys(states, 0.0)
        for ours, gap, base, step, times in notes:
            want = base + fold(c) * step
            if c & 1:
                want = max((base >> 8) - k, 0) << 8 | want & 0xFF
            for a, m in states:
                got = ours + ((a * gap) >> half) - (m << 8)
                cost[a, m] += times * abs(log2(max(got, 1) / max(want, 1)))
        k += c & 1
        for _call in range(2):
            now: Dict[Tuple[int, int], float] = {}
            back: Dict[Tuple[int, int],
                       Tuple[Tuple[int, int], Tuple[str, int]]] = {}
            nearest = min(best, key=lambda s: (best[s], s))
            column: Dict[int, Tuple[int, int]] = {}
            for s in best:
                if s[0] not in column or best[s] < best[column[s[0]]]:
                    column[s[0]] = s
            for a, m in states:
                # A tie goes to the row named first.
                ways = [((a, m), ("hold", 0))]
                if not a and not m:
                    ways.append((nearest, ("note", 0)))
                ways += [((a - d, m), ("unit", d))
                         for u in units for d in (u, -u)]
                if a in column:
                    ways.append((column[a], ("high", column[a][1] - m)))
                ways = [w for w in ways if w[0] in best]
                if ways:
                    was, row = min(ways, key=lambda w: best[w[0]])
                    now[a, m] = best[was] + cost[a, m]
                    back[a, m] = was, row
            best = now
            came.append(back)
    at = min(best, key=lambda s: (best[s], s))
    rows: List[SwingRow] = []
    for back in reversed(came):
        at, row = back[at]
        if row[0] == "note":
            rows.append((0, 0))
        elif row[0] == "hold" or not row[1]:
            rows += _swing_hold(1)
        else:
            hi, lo = ((SPEED_NOTE_RELATIVE, half - units.index(abs(row[1])))
                      if row[0] == "unit" else (abs(row[1]), 0))
            rows.append((TS_UP if row[1] > 0 else TS_DOWN, speed(hi, lo)))
    # The window row's own tick 0, the last call of the frame before.
    return _swing_hold(1) + rows[::-1]


def _track_rows(blob: bytes, orders: Sequence[bytes], pats) -> List[list]:
    """Per orderlist, the (pattern, row) one lap plays."""
    from .skydive import _lap_rows
    rows = [[blob[s + k] for k in range(4 * n)] for s, n in pats]
    return [[(p, r) for p, r, _t in _lap_rows(list(o), rows)] for o in orders]


def _fall_notes(blob: bytes, orders: Sequence[bytes], pats, sid: SidFile,
                falls: Dict[tuple, tuple]) -> Dict[tuple, list]:
    """{program key: the notes that play it}, as `fitted_fall` takes them.
    `falls` is {window row: its program key, the vibrato byte first}."""
    from .skydive import GT_FREQ_TABLE, _lap_rows, window_vibrato
    rows = [[blob[s + k] for k in range(4 * n)] for s, n in pats]
    played: Dict[tuple, Counter] = {}
    for order in orders:
        note = None
        for p, r, transpose in _lap_rows(list(order), rows):
            left = rows[p][4 * r]
            if GT_FIRST_NOTE <= left <= GT_LAST_NOTE:
                note = left - GT_FIRST_NOTE + transpose
            if (p, r) in falls and note is not None:
                played.setdefault(falls[p, r], Counter())[note] += 1
    out: Dict[tuple, list] = {}
    for key, count in played.items():
        for note, times in sorted(count.items()):
            vib = window_vibrato(sid, key[0], note, 0)
            if vib is not None:
                out.setdefault(key, []).append(
                    (GT_FREQ_TABLE[note],
                     GT_FREQ_TABLE[note + 1] - GT_FREQ_TABLE[note],
                     vib.base, vib.step, times))
    return out


def _wave_reach(wtbl: List[SwingRow], roots) -> set:
    seen: set = set()
    todo = [r for r in roots if r]
    while todo:
        r = todo.pop()
        if r in seen or not 1 <= r <= len(wtbl):
            continue
        seen.add(r)
        left, right = wtbl[r - 1]
        todo.append(right if left == GT_WAVE_JUMP else r + 1)
        if left == GT_WAVE_FIRST_CMD + CMD_SETWAVEPTR:
            todo.append(right)
    return seen


def _is_plain(wtbl: List[SwingRow], wptr: int) -> bool:
    rows = wtbl[wptr - 1:wptr - 1 + TS_PLAIN_ROWS] if wptr else []
    left = [a for a, _b in rows]
    return (len(rows) == TS_PLAIN_ROWS and not any(b for _a, b in rows)
            and left[0] == left[1] == left[2]
            and 0x10 <= left[0] < 0xE0
            and left[3] == left[4] == GT_WAVE_JUMP)


class _Table:
    """The wavetable and speed table being written, all or nothing."""

    def __init__(self, wtbl, stbl, roots):
        self.w, self.s = list(wtbl), list(stbl)
        live = _wave_reach(self.w, roots)
        self.free = [r for r in range(1, len(self.w) + 1) if r not in live]
        self.done: Dict[tuple, int] = {}

    def speed(self, hi: int, lo: int) -> int:
        if (hi, lo) not in self.s:
            if len(self.s) >= GT_MAX_TABLELEN:
                raise OverflowError("speed table")
            self.s.append((hi, lo))
        return self.s.index((hi, lo)) + 1

    def place(self, rows: Callable[[int], List[SwingRow]], n: int) -> int:
        """1-based start of `rows(start)`, `n` long: the first free run that
        holds it, else the table's end."""
        run: List[int] = []
        for r in self.free:
            run = run + [r] if run and r == run[-1] + 1 else [r]
            if len(run) == n:
                break
        if len(run) == n:
            self.free = [r for r in self.free if r not in run]
            self.w[run[0] - 1:run[-1]] = rows(run[0])
            return run[0]
        if len(self.w) + n > GT_MAX_TABLELEN:
            raise OverflowError("wavetable")
        start = len(self.w) + 1
        self.w += rows(start)
        return start


def _record_depth(blob: bytes, orders: Sequence[bytes], pats, sid: SidFile,
                  cells, shift: Dict[int, int], entries: Dict[int, tuple]
                  ) -> frozenset:
    """The note cells whose record swings nearer the player's depth than the
    loop does, over every row and transpose the orderlists play them at.

    `shift` is {instrument: its vibrato byte} and `entries` {instrument: its
    note-relative speed-table entry `($80 | cmp, shift)`}. The player swings
    `3 * X` on its own table's interval (`skydive.window_vibrato`), the loop
    `3 * X` on Goattracker's, the record `(cmp + 2) * speed` (gplay.c:795-801).
    """
    from .skydive import (GT_FREQ_TABLE, SKYDIVE_VIBRATO_PEAK, _lap_rows,
                          window_vibrato)
    rows = [[blob[s + k] for k in range(4 * n)] for s, n in pats]
    miss: Dict[tuple, List[int]] = {}
    for order in orders:
        current, head, at = 0, None, None
        for p, r, transpose in _lap_rows(list(order), rows):
            number, instr, cmd, arg = cells[p, r]
            current = instr or current
            if GT_FIRST_NOTE <= number <= GT_LAST_NOTE:
                at = number - GT_FIRST_NOTE + transpose
                if not (cmd == CMD_TONEPORTA and not arg):
                    head = ((p, r), current) if current in entries else None
            if head is None:
                continue
            cell, record = head
            byte, (left, right) = shift[record], entries[record]
            vib = window_vibrato(sid, byte, at, 0)
            if vib is None or not left & SPEED_NOTE_RELATIVE:
                continue
            gap = GT_FREQ_TABLE[at + 1] - GT_FREQ_TABLE[at]
            want = SKYDIVE_VIBRATO_PEAK * vib.step
            loop = SKYDIVE_VIBRATO_PEAK * (gap >> (byte + 1))
            own = ((left & ~SPEED_NOTE_RELATIVE) + 2) * (gap >> right)
            total = miss.setdefault(cell, [0, 0])
            total[0] += abs(loop - want)
            total[1] += abs(own - want)
    return frozenset(c for c, (loop, own) in miss.items() if own < loop)


def _swing_notes(tracks, cells, records, sid: SidFile, det: Detection,
                 multiplier: int, barred: frozenset = frozenset(),
                 kept_notes: frozenset = frozenset()):
    """{note cell: (instrument, fetch counter, {fall cell: (counter,
    frames)}, its cells)} for the notes that take the swing, none of them in
    a `barred` pattern or among `kept_notes`, which keep their record."""
    from . import arpeggio as _arp
    from . import tempo as _tempo
    from .skydive import triangle_counter
    ctr = triangle_counter(sid)
    base = None if ctr is None else _arp.frame_counter_base(sid, ctr)
    first = _arp.fixed_arp_first_fetch(sid, det)
    speeds = _tempo.find_song_speeds(sid, det)
    if base is None or first is None or speeds is None:
        return {}
    if len(tracks) // 3 > max(sid.subtunes, 1):
        return {}
    gate = det.triangle_gate or TS_PERIOD
    sky = det.skydive if (det.skydive is not None
                          and det.skydive.counter == ctr) else None
    found: Dict[tuple, set] = {}
    bad: set = {c for c in cells if c[0] in barred} | kept_notes
    owners: Dict[tuple, set] = {}
    for ti, rows in enumerate(tracks):
        frames = speeds.frames_for(ti // 3)
        current, note = 0, None
        marks = [a for a, cell in enumerate(rows)
                 if GT_FIRST_NOTE <= cells[cell][0] <= GT_LAST_NOTE]
        ends = dict(zip(marks, marks[1:] + [len(rows)]))
        for a, cell in enumerate(rows):
            _n, instr, cmd, arg = cells[cell]
            current = instr or current
            if a in ends:
                tie = cmd == CMD_TONEPORTA and not arg
                span = [cells[c] for c in rows[a:ends[a]]]
                vib = [x[3] for x in span if x[2] == TS_VIBRATO]
                long = any(vib) if vib else ends[a] - a - 1 >= gate
                if not tie:
                    note = cell
                    if not (long and frames and current in records):
                        note = None
                    else:
                        found.setdefault(note, set()).add(
                            (current, (base + first + a * frames)
                             % TS_PERIOD))
                elif note is not None and not long:
                    bad.add(note)
                start, falls = a, {}
                dur = ends[a] - a - 1
                if (sky is not None and frames and multiplier == 2
                        and records.get(current, 0) & 2
                        and dur >= sky.min_length):
                    at = a + dur - sky.last_ticks + 1
                    if at > start:
                        falls[at] = ((base + first + at * frames) % TS_PERIOD,
                                     sky.last_ticks * frames)
            if ((cmd == TS_VIBRATO and arg) or cmd == CMD_SETWAVEPTR
                    or (a in ends and instr)):
                owners.setdefault(cell, set()).add(note)
            if note is None:
                continue
            if cell[0] in barred:
                bad.add(note)
            if cmd == CMD_SETWAVEPTR and a in falls:
                found[note].add(("fall", cell) + falls[a])
            elif (cmd not in TS_ROW_COMMANDS
                  or (cmd == CMD_TONEPORTA and arg)):
                bad.add(note)
    out: Dict[tuple, tuple] = {}
    for note, facts in found.items():
        heads = [f for f in facts if f[0] != "fall"]
        # At one call a frame `fold` 3 on the frame after the fetch is two
        # commands for one call: that note keeps the record, the rest swing.
        if (note not in bad and len(heads) == 1
                and swing_entry(heads[0][1] + 1, 0, 0, multiplier)
                is not None):
            falls = {f[1]: f[2:] for f in facts if f[0] == "fall"}
            if len(falls) == sum(f[0] == "fall" for f in facts):
                out[note] = heads[0] + (falls,)
    # A row two notes sound (a pattern entered from several places) is one
    # row of bytes: where the swing has to change it, every note that owns it
    # swings, or none does.
    while True:
        drop = {n for own in owners.values() if own - out.keys()
                for n in own if n in out}
        if not drop:
            break
        for n in drop:
            del out[n]
    return {n: v + ([c for c, own in owners.items() if n in own],)
            for n, v in out.items()}


def _swing_frames(tracks, cells, notes, speeds) -> Counter:
    """{instrument: frames one lap of the orderlists sounds a note of `notes`
    on it}, a tie counted with the note it continues."""
    out: Counter = Counter()
    for ti, rows in enumerate(tracks):
        frames = speeds.frames_for(ti // 3)
        note = None
        for cell in rows:
            number, _instr, cmd, arg = cells[cell]
            if (GT_FIRST_NOTE <= number <= GT_LAST_NOTE
                    and not (cmd == CMD_TONEPORTA and not arg)):
                note = cell
            if note in notes:
                out[notes[note][0]] += frames
    return out


def _fit_partly(blob: bytes, sid: SidFile, det: Detection, multiplier: int,
                log: Optional[Callable[[str], None]], barred: frozenset,
                sounded: Counter, record_depth: bool = False) -> bytes:
    """The swing for as many instruments as the packed wavetable holds;
    `sounded` is `_swing_frames` with every instrument laid."""
    def lay(kept: set):
        said: List[str] = []
        try:
            out = triangle_swing_pass(blob, sid, det, multiplier, said.append,
                                      barred, True, frozenset(kept),
                                      record_depth)
        except OverflowError:
            return None
        return out, said

    order = sorted(sounded, key=lambda i: (sounded[i], i))
    kept: set = set()
    got = None
    for instr in order:
        kept.add(instr)
        got = lay(kept)
        if got:
            break
    if got is None or got[0] == blob:
        if log:
            log("Triangle swing..........: the wavetable is full, not emitted")
        return blob
    for instr in sorted(kept, key=lambda i: (-sounded[i], i)):
        again = lay(kept - {instr})
        if again and again[0] != blob:
            kept.discard(instr)
            got = again
    if log:
        for instr in sorted(kept):
            log(f"Triangle swing..........: the wavetable is full: instrument "
                f"{instr} keeps its record ({sounded[instr]} frames of "
                f"vibrato)")
        for line in got[1]:
            log(line)
    return got[0]


def triangle_swing_pass(blob: bytes, sid: SidFile, det: Detection,
                        multiplier: int = 1,
                        log: Optional[Callable[[str], None]] = None,
                        barred: frozenset = frozenset(),
                        compacting: bool = False,
                        kept: Optional[frozenset] = None,
                        record_depth: bool = False) -> bytes:
    """`blob` with the player's own swing on every note that can carry it.

    `barred` names patterns whose notes keep the record: the pass calls itself
    with the ones a changed instrument column took past gt2reloc's 256 packed
    bytes (Devils_Galop, forced: no `.sid` is written for the song).
    `compacting` is the second run, on a packed wavetable (module docstring);
    a `kept` set is one of `_fit_partly`'s trials, naming the instruments
    that keep their record, and raises where the rest do not fit.
    `record_depth` leaves the record on the notes it spells the player's depth
    nearer on (`_record_depth`)."""
    # Imported here: both modules import this package at load time.
    from ..instrument_drop import _RECORD_LEN, _layout
    from . import tempo as _tempo
    from ..unison_vibrato import _vibrato_byte
    from .constants import HEADER_LEN, PACKED_PATTERN_LIMIT
    from .pulse import packed_pattern_size, pattern_rows
    from .tri_loop import compact

    def say(msg: str) -> None:
        if log:
            log(f"Triangle swing..........: {msg}")

    if (det.triangle_vibrato is None or bytes(blob[:4]) != b"GTS5"
            or multiplier not in (1, 2)):
        return blob
    try:
        instr_at, tables_at, patt_at, pats = _layout(blob)
    except ValueError:
        return blob
    pos, orders = HEADER_LEN + 1, []
    for _ in range(blob[HEADER_LEN] * 3):
        orders.append(bytes(blob[pos + 1:pos + blob[pos] + 2]))
        pos += blob[pos] + 2
    pos, tables = tables_at, []
    for _ in range(4):
        n = blob[pos]
        tables.append(list(zip(blob[pos + 1:pos + 1 + n],
                               blob[pos + 1 + n:pos + 1 + 2 * n])))
        pos += 1 + 2 * n
    wtbl, ptbl, ftbl, stbl = tables
    recs = [bytearray(blob[instr_at + 1 + i * _RECORD_LEN:
                           instr_at + 1 + (i + 1) * _RECORD_LEN])
            for i in range(blob[instr_at])]
    cells = {(p, r): [blob[s + 4 * r + k] for k in range(4)]
             for p, (s, n) in enumerate(pats) for r in range(n)}

    shift: Dict[int, int] = {}
    effects: Dict[int, int] = {}
    for i, rec in enumerate(recs, 1):
        name = bytes(rec[TS_NAME_AT:_RECORD_LEN])
        byte = _vibrato_byte(name)
        if (i not in (kept or ()) and byte and byte < GT_MAX_VIB_SHIFT
                and rec[TS_STBL_AT] and _is_plain(wtbl, rec[TS_WAVE_AT])):
            shift[i] = byte
            effects[i] = int(name.split(b"\0")[0].strip()[-2:], 16)
    tracks = _track_rows(blob, orders, pats)
    nearer = frozenset()
    if record_depth:
        nearer = _record_depth(blob, orders, pats, sid, cells, shift, {
            i: stbl[recs[i - 1][TS_STBL_AT] - 1] for i in shift})
    notes = _swing_notes(tracks, cells, effects, sid, det, multiplier,
                         barred, nearer)
    if not notes:
        say("no note to carry it")
        return blob

    # The notes of an instrument that do not swing keep the record; the ones
    # that do name a copy of it, or the record itself where none is left.
    used = Counter()
    held: set = set()
    for rows in tracks:
        current = 0
        for cell in rows:
            current = cells[cell][1] or current
            if (GT_FIRST_NOTE <= cells[cell][0] <= GT_LAST_NOTE
                    and cell not in notes
                    and not (cells[cell][2] == CMD_TONEPORTA
                             and not cells[cell][3])):
                held.add(current)
    for note, (instr, counter, _falls, _own) in notes.items():
        used[(instr, counter)] += 1
    # One plain block per waveform is enough for the notes that keep one.
    first_plain: Dict[int, int] = {}
    for rec in recs:
        wptr = rec[TS_WAVE_AT]
        if _is_plain(wtbl, wptr):
            rec[TS_WAVE_AT] = first_plain.setdefault(wtbl[wptr - 1][0], wptr)
    number: Dict[tuple, int] = {}
    for key in sorted(used, key=lambda k: (-used[k], k)):
        instr = key[0]
        if instr not in held and all(k[0] != instr for k in number):
            number[key] = instr
            continue
        if len(recs) >= GT_MAX_INSTRUMENTS - 1:
            say("no instrument left, not emitted")
            return blob
        recs.append(bytearray(recs[instr - 1]))
        number[key] = len(recs)
    falls = {cell: f for v in notes.values() for cell, f in v[2].items()}
    roots = [rec[TS_WAVE_AT] for i, rec in enumerate(recs, 1)
             if i not in number.values()]
    roots += [c[3] for cell, c in cells.items()
              if c[2] == CMD_SETWAVEPTR and cell not in falls]
    start_rows, moved = wtbl, {}
    if compacting:
        start_rows, moved = compact(wtbl, roots)
        roots = [moved.get(r, r) for r in roots]
    table = _Table(start_rows, stbl, roots)
    try:
        def units(byte: int) -> Tuple[int, int]:
            return (table.speed(SPEED_NOTE_RELATIVE, byte + 1),
                    table.speed(SPEED_NOTE_RELATIVE, byte))

        def loop(byte: int) -> Dict[int, int]:
            rows, at = swing_loop(units(byte)[0], multiplier)
            if byte not in loops:
                start = table.place(
                    lambda s: rows + [(GT_WAVE_JUMP, s)], len(rows) + 1)
                loops[byte] = start
            return {c: loops[byte] + r for c, r in at.items()}

        loops: Dict[int, int] = {}
        programs: Dict[tuple, int] = {}
        played = _fall_notes(blob, orders, pats, sid, {
            cell: (shift[v[0]],) + f
            for v in notes.values() for cell, f in v[2].items()})
        # Longest first: a fall program is a whole table's third.
        for note, (instr, _c, own_falls, _own) in notes.items():
            byte = shift[instr]
            for counter, frames in own_falls.values():
                if (byte, counter, frames) in programs:
                    continue
                fits = played.get((byte, counter, frames))
                rows = (fitted_fall(counter, frames, byte, fits, table.speed)
                        if fits and byte > 1 else
                        fall_program(counter, frames,
                                     lambda k: table.speed(k, 0),
                                     *units(byte)))
                programs[byte, counter, frames] = table.place(
                    lambda s: rows + [(GT_WAVE_JUMP, 0)], len(rows) + 1)
        for byte in sorted({shift[k[0]] for k in number}):
            loop(byte)
        for (byte, counter, frames), start in programs.items():
            # The tied note after the last store: its fetch frame, its entry.
            one, two = units(byte)
            c = counter + frames
            entry = swing_entry(c + 1, one, two, multiplier)
            rows = ([(0, 0)] + _swing_hold(multiplier - 1) + entry
                    + [(GT_WAVE_JUMP, loop(byte)[(c + 2) % TS_PERIOD])])
            at = table.place(lambda s: rows, len(rows))
            end = next(r for r in range(start, len(table.w) + 1)
                       if table.w[r - 1][0] == GT_WAVE_JUMP)
            table.w[end - 1] = (GT_WAVE_JUMP, at)
        heads: Dict[tuple, int] = {}
        for (instr, counter), n in number.items():
            byte, rec = shift[instr], recs[n - 1]
            wave = wtbl[rec[TS_WAVE_AT] - 1][0]
            if (wave, byte, counter) not in heads:
                one, two = units(byte)
                rows = swing_head(wave, counter, one, two, multiplier)
                rows.append((GT_WAVE_JUMP,
                             loop(byte)[(counter + 2) % TS_PERIOD]))
                heads[wave, byte, counter] = table.place(
                    lambda s: rows, len(rows))
            rec[TS_WAVE_AT] = heads[wave, byte, counter]
            rec[TS_STBL_AT] = rec[TS_DELAY_AT] = 0
    except OverflowError as full:
        if str(full) == "wavetable" and not compacting:
            return triangle_swing_pass(blob, sid, det, multiplier, log,
                                       barred, True, kept, record_depth)
        if str(full) == "wavetable":
            if kept is not None:
                raise
            return _fit_partly(
                blob, sid, det, multiplier, log, barred,
                _swing_frames(tracks, cells, notes,
                              _tempo.find_song_speeds(sid, det)),
                record_depth)
        say(f"the {full} is full, not emitted")
        return blob

    out = bytearray(blob)

    def put(cell: tuple, column: int, value: int) -> None:
        out[pats[cell[0]][0] + 4 * cell[1] + column] = value

    for i, rec in enumerate(recs, 1):
        if i not in number.values():
            rec[TS_WAVE_AT] = moved.get(rec[TS_WAVE_AT], rec[TS_WAVE_AT])
    for cell, c in cells.items():
        if c[2] == CMD_SETWAVEPTR and cell not in falls:
            put(cell, 3, moved.get(c[3], c[3]))
    for instr, counter, own_falls, own in notes.values():
        for cell in own:
            if cells[cell][2] == TS_VIBRATO:
                put(cell, 3, 0)
            if cells[cell][0] != GT_REST and cells[cell][1] == instr:
                put(cell, 1, number[instr, counter])
        for cell, f in own_falls.items():
            put(cell, 3, programs[(shift[instr],) + f])
    for note in notes:
        put(note, 1, number[notes[note][:2]])
    # A note that names no instrument plays its predecessor's, which may now
    # be the copy: it names its own from here on.
    named: Dict[tuple, int] = {}
    for rows in tracks:
        was = now = 0
        for cell in rows + rows:         # the second lap enters on the first
            was = cells[cell][1] or was
            now = out[pats[cell[0]][0] + 4 * cell[1] + 1] or now
            if (cell in notes or was == now or cells[cell][1]
                    or not GT_FIRST_NOTE <= cells[cell][0] <= GT_LAST_NOTE
                    or (cells[cell][2] == CMD_TONEPORTA
                        and not cells[cell][3])):
                continue
            if named.setdefault(cell, was) != was:
                say("a note naming no instrument plays two, not emitted")
                return blob
            put(cell, 1, was)
            now = was
    over = {p for p, (s, n) in enumerate(pats)
            if out[s:s + 4 * n] != blob[s:s + 4 * n]
            and packed_pattern_size(pattern_rows(list(out[s:s + 4 * n])))
            > PACKED_PATTERN_LIMIT}
    if over <= barred and over:
        say("a pattern would pack past gt2reloc's limit, not emitted")
        return blob
    if over:
        return triangle_swing_pass(blob, sid, det, multiplier, log,
                                   barred | over, compacting, kept,
                                   record_depth)
    body = out[patt_at:]
    head = bytearray(out[:instr_at]) + bytes([len(recs)])
    for rec in recs:
        head += rec
    for tbl in (table.w, ptbl, ftbl, table.s):
        head += bytes([len(tbl)])
        head += bytes(left for left, _right in tbl)
        head += bytes(right for _left, right in tbl)
    say(f"{len(notes)} note row(s) on {len(number)} instrument(s) carry the "
        f"player's own swing, {len(programs)} fall program(s) "
        f"({len(table.w)} wavetable rows"
        + (f", {len(wtbl) - len(start_rows)} dead or double taken out"
           if compacting else "") + ")")
    return bytes(head + body)

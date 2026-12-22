"""The global triangle's plateaus: the folded vibrato as one looping program.

**What the player does.** The triangle dialect (`detect._find_triangle_vibrato`,
25 corpus files) folds one counter for all voices and writes the pitch once a
frame. Battle_of_Britain:

    8154  AD 1F 84  LDA $841F       ; INC'd once a play call at $8006
    8157  29 07     AND #$07
    8159  C9 04     CMP #$04
    815B  90 02     BCC $815F
    815D  49 07     EOR #$07        ; 0,1,2,3,3,2,1,0
    815F  8D 0A 84  STA $840A

so the voice stands `phase` depths above its note and the phase **repeats at
both ends**: the pitch moves on six frames of eight and holds on two, the
frames whose counter is 4 and 0 (mod 8).

**What Goattracker's vibrato does.** `CMD_VIBRATO` steps on every effect call,
so at two calls a frame it moves the pitch on all eight. Battle_of_Britain's
ours-only pitch changes sit on those two counter values and nowhere else:
932 of the 1395 left after its slides and rests were mended were records of
shift byte 2, 160 and 160 those of bytes 3 and 4, every one of them on the two
plateau frames. It also swings about the note, where the player swings above
it (`_triangle_vibrato_entry`: peak-to-peak is matched, the centre is not).

**What is emitted.** A wavetable command row (`$F1`/`$F2`, one portamento step
of a note-relative speed) runs on exactly the call it is read on and a delay
row holds, so the triangle is a program: up, up, up, hold, down, down, down,
hold, one step a frame. One `CMD_SETWAVEPTR` on the row after the note enters
it, and it runs to the next note, which reloads the pointer by itself. Eleven
rows a depth, shared by every record of that shift byte, voice and pattern.
The rows that carried the vibrato command carry `CMD_VIBRATO 00` instead: the
command column runs on the loop's delay calls and must be silent there.

The entry is the loop's own state at that call. The counter is global and a
row is a whole number of frames, so which state that is follows from the row's
index in the song: `arpeggio.frame_counter_base` and `fixed_arp_first_fetch`
give the counter on each frame, and a note whose rows are played at two
different phases (a pattern re-entered off the eight-frame grid) keeps its
`CMD_VIBRATO`. Where the entry's offset is not the note's own pitch a few rows
walk to it first (`entry_program`).

**The grid.** Rows of two frames at two calls a frame, `CMD_SETTEMPO 4`: ten of
the corpus' 25 triangle files in their start subtune. Row call 0 is the last
call of the original's previous frame (`call_phase.ONSET_CALL`: a note sounds
on the call after its tick 0), so frame `t` is calls `2t+1`, `2t+2`.

**What stops it.** Everything after the note is read before a note is taken: a
rest or a damped event under the gate needs a stop row, a tie (`CMD_TONEPORTA`,
which snaps the voice to its note on every call the program leaves to the
command column) needs a fresh entry on the row after it, and a slide or another
`CMD_SETWAVEPTR` inside the note leaves the note as it was.

**Room.** The table is 255 rows and the passes before this one fill it. Rows no
pointer reaches and programs that are the same program twice (`compact`) are
taken out first; the depths are then taken by the frames they cover, and one
that does not fit keeps its command.

**Where it is on.** Per song (`presets.json` `triangle_loop`): five of the ten
files. At -t 180 Battle_of_Britain's slides go 7025 -> 5880 against 5962 and
Devils_Galop's 5998 -> 4910 against 4589 (v0.5.739, historical). Not
Monty_on_the_Run, whose one loop costs its aud .9459 -> .9435, nor
Rasputin, whose bend ratio goes 1.12 -> 1.19; Phantoms_of_the_Asteroid
(bend 1.13 -> 1.14) and Last_V8_C128_version gain nothing worth it, and
Master_of_Magic takes `triangle_swing` instead.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Callable, Dict, List, Optional, Set, Tuple

from ..detect import (Detection, TRIANGLE_VIBRATO_GATE,
                      TRIANGLE_VIBRATO_MAX_SHIFT, TRIANGLE_VIBRATO_SHAPE)
from ..search import search_file
from ..sidfile import SidFile
from .arpeggio import fixed_arp_first_fetch, frame_counter_base
from .constants import (CMD_SETWAVEPTR, CMD_VIBRATO, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_MAX_TABLELEN, GT_WAVE_JUMP, PACKED_PATTERN_LIMIT,
                        SPEED_NOTE_RELATIVE)
from .pulse import packed_pattern_size, pattern_rows
from .tempo import find_song_speeds

Row = Tuple[int, int]

# The grid this reads: calls a frame, frames a row.
FRAME_CALLS = 2
ROW_FRAMES = 2
ROW_CALLS = FRAME_CALLS * ROW_FRAMES
# The folded counter's period, in frames and in calls.
PERIOD = 8
LOOP_CALLS = PERIOD * FRAME_CALLS

# The loop by call, `u` = 2 * counter + call of the frame: the calls that step
# up and down. One a frame; which of a frame's two calls is free, and these
# leave the wait at calls 11-12 and 15-1 where a tie row's CMD_TONEPORTA needs
# one to snap to the note, and make each half-swing four rows.
UP_CALLS = (2, 5, 6)
DOWN_CALLS = (10, 13, 14)

_CMD_UP, _CMD_DOWN, _CMD_TONE = 1, 2, 3
_WAVE_UP, _WAVE_DOWN = 0xF1, 0xF2
_NO_NOTE = 0x80
_STBL_AT, _WAVE_AT, _NAME_AT = 5, 2, 9
_ORDER_REPEAT, _ORDER_TRANSPOSE, _ORDER_RESTART = 0xD0, 0xE0, 0xFF


def folded(counter: int) -> int:
    """The player's phase at `counter`: 0,1,2,3,3,2,1,0."""
    c = counter & (PERIOD - 1)
    return c if c < PERIOD // 2 else c ^ (PERIOD - 1)


def loop_offset(u: int) -> int:
    """Depths above the note after call `u` of the loop."""
    u %= LOOP_CALLS
    return (sum(1 for c in UP_CALLS if c <= u)
            - sum(1 for c in DOWN_CALLS if c <= u))


def loop_rows(start: int) -> List[Tuple[int, int]]:
    """The loop from call `start` as `(first call, step)` rows: step +1 or -1
    for a portamento, 0 for a delay up to the next step."""
    steps = {**{c: 1 for c in UP_CALLS}, **{c: -1 for c in DOWN_CALLS}}
    rows = []
    for k in range(LOOP_CALLS):
        u = (start + k) % LOOP_CALLS
        if u in steps:
            rows.append((u, steps[u]))
        elif not rows or rows[-1][1]:
            rows.append((u, 0))
    return rows


LOOP_STARTS = frozenset(u for u, _s in loop_rows(UP_CALLS[0]))


def entry_program(u0: int, cur: int, tied: bool
                  ) -> Optional[Tuple[List[int], int]]:
    """`(prefix, join)`: the steps (depths, 0 a waiting call) that bring a
    voice standing `cur` depths above its note onto the loop when the pointer
    is taken at call `u0`, and the loop call the prefix joins at.

    `tied` is a pointer row whose command column still holds the note row's
    `CMD_TONEPORTA 00`: every call of that row the program leaves to it puts
    the voice back on the note, so the loop may only wait there at offset 0.
    None where it does not."""
    prefix: List[int] = []
    for k in range(LOOP_CALLS):
        u = (u0 + k) % LOOP_CALLS
        if cur == loop_offset(u - 1) and u in LOOP_STARTS:
            if tied and any(loop_offset(u + q - k)
                            and (u + q - k) % LOOP_CALLS
                            not in UP_CALLS + DOWN_CALLS
                            for q in range(k, ROW_CALLS)):
                return None
            return prefix, u
        need = loop_offset(u) - cur
        step = max(-2, min(2, need))
        if not step and tied and k < ROW_CALLS and cur:
            return None
        prefix.append(step)
        cur += step
    return None


def tie_row_offset(u0: int) -> int:
    """Depths off the note the loop stands at after the four calls of a tie's
    own row (`u0` its first): the row's `CMD_TONEPORTA 00` snaps the voice to
    the note on each call the loop waits, but for the row's tick 0, which
    runs no command."""
    cur = loop_offset(u0 - 1)
    for k in range(ROW_CALLS):
        u = (u0 + k) % LOOP_CALLS
        if u in UP_CALLS:
            cur += 1
        elif u in DOWN_CALLS:
            cur -= 1
        elif k:
            cur = 0
    return cur


def tail_steps(u0: int) -> Tuple[int, ...]:
    """The loop's steps on the four calls from `u0`, the waits after the last
    left out: the last row before a tie the loop cannot run into."""
    steps = []
    for k in range(ROW_CALLS):
        u = (u0 + k) % LOOP_CALLS
        steps.append(1 if u in UP_CALLS else -1 if u in DOWN_CALLS else 0)
    while steps and not steps[-1]:
        steps.pop()
    return tuple(steps)


def _reached(rows: List[Row], roots) -> Set[int]:
    seen: Set[int] = set()
    todo = [r for r in roots if r]
    while todo:
        r = todo.pop()
        if r in seen or not 1 <= r <= len(rows):
            continue
        seen.add(r)
        left, right = rows[r - 1]
        todo.append(right if left == GT_WAVE_JUMP else r + 1)
    return seen


def compact(rows: List[Row], roots) -> Tuple[List[Row], Dict[int, int]]:
    """`rows` without the rows no pointer reaches, a program written twice
    pointed at once, and the map from each old row a pointer may name.

    Two rows are one program where they read the same and what follows them
    does, jumps followed: partition refinement, so a loop is compared with a
    loop (three records' arpeggio blocks, each ending in a jump to itself).
    """
    n = len(rows)
    live = _reached(rows, roots)
    cls = {r: (rows[r - 1] if rows[r - 1][0] != GT_WAVE_JUMP
               else (GT_WAVE_JUMP, 0 if not rows[r - 1][1] else 1))
           for r in live}
    count = len(set(cls.values()))
    while True:
        def after(r: int):
            left, right = rows[r - 1]
            return cls.get(right if left == GT_WAVE_JUMP else r + 1)
        sig = {r: (cls[r], after(r)) for r in live}
        ids: Dict[tuple, int] = {}
        cls = {r: ids.setdefault(sig[r], len(ids)) for r in sorted(live)}
        if len(ids) == count:
            break
        count = len(ids)
    first: Dict[int, int] = {}
    for r in sorted(live):
        first.setdefault(cls[r], r)
    rep = {r: first[cls[r]] for r in live}
    merged = [(left, rep[right]) if left == GT_WAVE_JUMP and right in rep
              else (left, right) for left, right in rows]
    kept = sorted(_reached(merged, (rep[r] for r in roots if r in rep)))
    at = {r: i + 1 for i, r in enumerate(kept)}
    out = [(left, at[right]) if left == GT_WAVE_JUMP and right in at
           else (left, right) for left, right in (merged[r - 1] for r in kept)]
    return out, {r: at[rep[r]] for r in live if rep[r] in at}


def counter_base(sid: SidFile, det: Detection) -> Optional[int]:
    """The folded counter on frame 0 of the original, or None."""
    at = search_file(sid.data, TRIANGLE_VIBRATO_SHAPE)
    if at < 3 or sid.data[at - 3] != 0xAD:          # LDA counter / AND #$07
        return None
    return frame_counter_base(sid, sid.data[at - 2] | sid.data[at - 1] << 8)


def _order_plays(order: List[int]) -> Tuple[List[int], Optional[int]]:
    """The patterns one lap of an orderlist plays, and the index in that list
    the restart goes to."""
    plays: List[int] = []
    at_pos: Dict[int, int] = {}
    i = 0
    repeat = 1
    while i < len(order):
        x = order[i]
        if x == _ORDER_RESTART:
            back = order[i + 1] if i + 1 < len(order) else 0
            return plays, at_pos.get(back)
        at_pos[i] = len(plays)
        if _ORDER_REPEAT <= x < _ORDER_TRANSPOSE:
            repeat = (x & 0x0F) + 1
        elif x < _ORDER_REPEAT:
            plays += [x] * repeat
            repeat = 1
        i += 1
    return plays, None


class _LoopSong:
    def __init__(self, blob: bytes):
        from ..instrument_drop import _RECORD_LEN
        from ..prev_class_firstwave import _layout
        (self.tracks, self.instr_at, self.wtbl, self.tables_at, self.patt_at,
         self.pats) = _layout(blob)
        self.blob = blob
        pos = self.tables_at
        self.tables: List[List[Row]] = []
        for _ in range(4):
            n = blob[pos]
            self.tables.append(list(zip(blob[pos + 1:pos + 1 + n],
                                        blob[pos + 1 + n:pos + 1 + 2 * n])))
            pos += 1 + 2 * n
        at = self.instr_at + 1
        self.recs = [bytearray(blob[at + i * _RECORD_LEN:
                                    at + (i + 1) * _RECORD_LEN])
                     for i in range(blob[self.instr_at])]
        self.rows = [[bytearray(blob[s + r * 4:s + r * 4 + 4])
                      for r in range(n) if blob[s + r * 4] != 0xFF]
                     for s, n in self.pats]

    def write(self) -> bytes:
        out = bytearray(self.blob[:self.instr_at + 1])
        for rec in self.recs:
            out += rec
        for table in self.tables:
            out.append(len(table))
            out += bytes(a for a, _b in table) + bytes(b for _a, b in table)
        out.append(len(self.pats))
        for (s, n), rows in zip(self.pats, self.rows):
            out.append(n)
            out += b"".join(bytes(r) for r in rows)
            out += self.blob[s + len(rows) * 4:s + n * 4]
        return bytes(out)


def _program_calls(wtbl: List[Row], start: int) -> Optional[int]:
    """Calls until the record's own program has nothing left to say: it writes
    only waveforms on the note's own pitch and stops. None where it moves the
    pitch or never stops."""
    if not start:
        return 0
    t = 0
    seen = set()
    while True:
        if start in seen or not 1 <= start <= len(wtbl):
            return None
        seen.add(start)
        left, right = wtbl[start - 1]
        if left == GT_WAVE_JUMP:
            if not right:
                return t
            start = right
            continue
        if left < 0x10:
            t += left + 1
        elif left < 0xF0 or left in (0xF5, 0xF6, 0xF9):
            t += 1
        else:
            return None
        if left < 0xF0 and right not in (0, _NO_NOTE):
            return None
        start += 1


def triangle_loop(blob: bytes, sid: SidFile, det: Detection, multiplier: int,
                  log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with the vibrating notes of the triangle dialect on the looping
    program (module docstring); unchanged where the grid is another, the
    counter is not read or nothing fits."""
    return _loop_pass(blob, sid, det, multiplier, log)[0]


def loop_reserve(blob: bytes, sid: SidFile, det: Detection,
                 multiplier: int) -> int:
    """The wavetable rows that have to be free in `blob` for `triangle_loop`
    to take every depth, or 0 where it already does: what `convert` holds
    back from the note rise, which spends whatever is left."""
    short = _loop_pass(blob, sid, det, multiplier, None)[1]
    return (GT_MAX_TABLELEN - len(_LoopSong(blob).wtbl) + short) if short else 0


def _loop_pass(blob: bytes, sid: SidFile, det: Detection, multiplier: int,
               log: Optional[Callable[[str], None]]) -> Tuple[bytes, int]:
    from ..patterns import GT_KEYOFF
    from ..unison_vibrato import _vibrato_byte
    missing = 0
    if (multiplier != FRAME_CALLS or det.triangle_vibrato is None
            or bytes(blob[:4]) != b"GTS5"):
        return blob, missing
    base = counter_base(sid, det)
    first = fixed_arp_first_fetch(sid, det)
    speeds = find_song_speeds(sid, det)
    if base is None or first is None or speeds is None:
        return blob, missing
    song = _LoopSong(blob)
    gate = det.triangle_gate or TRIANGLE_VIBRATO_GATE
    subtunes = len(song.tracks) // 3
    on_grid = [s for s in range(subtunes)
               if speeds.exact_row(s) == ROW_FRAMES]
    if not on_grid:
        return blob, missing
    # A pattern another grid plays too is not this pass's.
    foreign = {p for s in range(subtunes) if s not in on_grid
               for v in range(3) for p in _order_plays(song.tracks[s * 3 + v])[0]}

    voices = []
    for s in on_grid:
        for v in range(3):
            plays, back = _order_plays(song.tracks[s * 3 + v])
            if any(p >= len(song.rows) for p in plays):
                return blob, missing
            seq = [(p, r) for p in plays for r in range(len(song.rows[p]))]
            if back is not None and back < len(plays):
                lap = [(p, r) for p in plays[back:]
                       for r in range(len(song.rows[p]))]
                # The lap comes back at another phase until its rows are a
                # whole number of periods.
                turns = PERIOD // ROW_FRAMES
                for _ in range(turns - 1 if len(lap) % turns else 1):
                    seq += lap
            voices.append(seq)

    vptr = [rec[_STBL_AT] for rec in song.recs]
    byte_of = [_vibrato_byte(bytes(rec[_NAME_AT:])) for rec in song.recs]
    calls_of = [_program_calls(song.wtbl, rec[_WAVE_AT]) for rec in song.recs]

    def is_note(row) -> bool:
        return GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE

    # Each span: a note row to the row before the next one, with the
    # instrument it plays, on one voice's walk.
    spans = []
    for vi, seq in enumerate(voices):
        live = 0
        starts = []
        for k, (p, r) in enumerate(seq):
            row = song.rows[p][r]
            if row[1]:
                live = row[1]
            if is_note(row):
                starts.append((k, live))
        for (k, ins), nxt in zip(starts, [x[0] for x in starts[1:]]
                                 + [len(seq)]):
            spans.append((vi, k, nxt, ins))

    dropped_bytes: Set[int] = set()

    def plan_span(vi, k, nxt, ins, carried: Optional[int], leave: bool):
        """`(decisions, runs on)` of one span or a reason (str). `carried` is
        the depths the loop of the note before leaves a tie on, None where no
        loop runs into this row. `leave`: the note after is a tie the loop
        cannot run into, so it ends on this span's last row."""
        seq = voices[vi]
        rows = [song.rows[p][r] for p, r in seq[k:nxt]]
        if any(p in foreign for p, _r in seq[k:nxt]):
            return "another grid"
        tied = rows[0][2] == _CMD_TONE
        if tied and rows[0][3]:
            return "slide"
        if not 1 <= ins <= len(song.recs):
            return "no instrument"
        byte = byte_of[ins - 1]
        ptr = vptr[ins - 1]
        events = [0] + [i for i in range(1, len(rows))
                        if rows[i][0] == GT_KEYOFF]
        ends = events[1:] + [len(rows)]

        def heard(i: int) -> bool:
            return bool((rows[i][2] == CMD_VIBRATO and rows[i][3])
                        or (rows[i][2] == 0 and ptr))
        wanted = [b - a > gate and any(heard(i) for i in range(a + 1, b))
                  for a, b in zip(events, ends)]
        if carried is None and not any(wanted):
            return "flat"
        if any(wanted) and (not byte or byte >= TRIANGLE_VIBRATO_MAX_SHIFT
                            or byte in dropped_bytes):
            return "no room" if byte in dropped_bytes else "no depth"
        if any(row[2] in (_CMD_UP, _CMD_DOWN, CMD_SETWAVEPTR)
               or row[2] == _CMD_TONE and row[3] for row in rows[1:]):
            return "slide"
        lead = calls_of[ins - 1]
        if lead is None:
            return "program"
        dec: Dict[int, tuple] = {}
        used = []
        on = carried is not None
        cur = carried or 0
        # The first row whose tick 0 comes after the record's own program.
        silent = 1 if tied else -(-(lead + 1) // ROW_CALLS)

        def free(i: int) -> bool:
            return i < len(rows) and rows[i][2] in (0, CMD_VIBRATO)

        def counter(i: int) -> int:
            """The loop call of row `i`'s tick 0."""
            frame = first + ROW_FRAMES * (k + i) - 1
            return (FRAME_CALLS * (base + frame) + 1) % LOOP_CALLS

        pending = "enter" if on else None
        for ei, (a, b) in enumerate(zip(events, ends)):
            if wanted[ei]:
                if not on:
                    pending = "enter"
                    at = a + (silent if ei == 0 else 1)
                else:
                    at = a + 1
            elif on:
                pending = "stop"
                at = a if ei else 1
            for i in range(a, b):
                row = rows[i]
                if (pending and i >= at
                        and (free(i) or pending == "enter")):
                    if not free(i):
                        return "column"
                    after_tie = i > 0 and rows[i - 1][2] == _CMD_TONE
                    if pending == "stop":
                        dec[i] = ("stop",)
                        on, cur = False, 0
                    else:
                        prog = entry_program(counter(i), cur, after_tie)
                        if prog is None:
                            return "tie phase"
                        if after_tie and i + 1 < len(rows) and not free(i + 1):
                            return "column"
                        dec[i] = ("enter", byte, counter(i), cur)
                        used.append(i)
                        on = True
                    pending = None
                elif row[2] == _CMD_TONE and i:
                    if on:
                        # A tied rest: back on the note, then in again.
                        cur = tie_row_offset(counter(i))
                        pending, at = "enter", i + 1
                    dec[i] = ("as is",)
                elif free(i):
                    dec[i] = ("flat",)
        if pending:
            return "column"
        if leave and on:
            i = len(rows) - 1
            if dec.get(i) != ("flat",) or rows[i - 1][2] == _CMD_TONE:
                return "tie after"
            dec[i] = ("tail", byte, tail_steps(counter(i)))
            on = False
        if not used and carried is None:
            return "flat"
        return dec, on

    banned: Dict[int, str] = {}
    leaving: Set[int] = set()
    while True:
        plans: Dict[int, dict] = {}
        runs: Dict[int, bool] = {}
        again = False
        for si, (vi, k, nxt, ins) in enumerate(spans):
            prev = spans[si - 1] if si else None
            row0 = song.rows[voices[vi][k][0]][voices[vi][k][1]]
            into = (prev is not None and prev[0] == vi and prev[2] == k
                    and runs.get(si - 1) and row0[2] == _CMD_TONE)
            carried = None
            if into:
                frame = first + ROW_FRAMES * k - 1
                carried = tie_row_offset(
                    (FRAME_CALLS * (base + frame) + 1) % LOOP_CALLS)
            got = (banned[si] if si in banned
                   else plan_span(vi, k, nxt, ins, carried,
                                       si in leaving))
            if isinstance(got, str):
                if into:
                    # The loop would run on through a note it cannot leave.
                    leaving.add(si - 1)
                    again = True
                    break
                if got != "flat":
                    banned[si] = got
                continue
            plans[si], runs[si] = got
        if again:
            continue
        # One row, one decision: every play of it has to agree.
        want: Dict[tuple, Dict[tuple, List[int]]] = defaultdict(
            lambda: defaultdict(list))
        for si, (vi, k, nxt, ins) in enumerate(spans):
            dec = plans.get(si)
            for i in range(nxt - k):
                p, r = voices[vi][k + i]
                if song.rows[p][r][2] not in (0, CMD_VIBRATO):
                    continue
                d = ("kept",) if dec is None else dec[i]
                want[(p, r)][d].append(si)
        clash = set()
        for place, by in want.items():
            if len(by) > 1:
                row = song.rows[place[0]][place[1]]
                if set(by) == {("kept",), ("flat",)} and row[2] and not row[3]:
                    continue            # already CMD_VIBRATO 00
                clash |= {si for d, sis in by.items() for si in sis
                          if d != ("kept",)}
        if clash:
            for si in clash:
                banned[si] = "phase"
            continue
        # The records whose own vibrato something still sounds keep it; the
        # command column then has to be silenced row by row, and a note row
        # that holds another command would leave it running under the entry.
        keep_ptr = set()
        for si, (vi, k, nxt, ins) in enumerate(spans):
            if si in plans or not 1 <= ins <= len(vptr) or not vptr[ins - 1]:
                continue
            own = True
            for i, (p, r) in enumerate(voices[vi][k:nxt]):
                cmd = song.rows[p][r][2]
                own = (cmd == 0 or own
                       and cmd not in (_CMD_UP, _CMD_DOWN, _CMD_TONE,
                                       CMD_VIBRATO))
                if own and (i or (calls_of[ins - 1] or 0) < ROW_CALLS - 1):
                    keep_ptr.add(ins)
                    break
        late = {si for si in plans if spans[si][3] in keep_ptr
                and song.rows[voices[spans[si][0]][spans[si][1]][0]][
                    voices[spans[si][0]][spans[si][1]][1]][2]
                not in (0, CMD_VIBRATO, _CMD_TONE)}
        if late:
            for si in late:
                banned[si] = "record"
            continue
        if not plans:
            return blob, missing

        # The table: what is left once nothing dead or double is in it.
        roots = {rec[_WAVE_AT] for rec in song.recs} | {
            row[3] for rows in song.rows for row in rows
            if row[2] == CMD_SETWAVEPTR}
        wtbl, moved = compact(song.wtbl, roots)
        stbl = list(song.tables[3])
        weight: Counter = Counter()
        tails = {d[1:] for dec in plans.values() for d in dec.values()
                 if d[0] == "tail" and d[2]}
        entries: Dict[int, Counter] = defaultdict(Counter)
        for si, dec in plans.items():
            for i, d in dec.items():
                if d[0] == "enter":
                    life = spans[si][2] - spans[si][1] - i
                    weight[d[1]] += life
                    entries[d[1]][d[2:]] += life
        room = GT_MAX_TABLELEN - len(wtbl)
        stops = any(d == ("stop",) for dec in plans.values()
                    for d in dec.values())
        stop_at = None
        if stops:
            tail = ((0x02, 0), (GT_WAVE_JUMP, 0))
            stop_at = next((r + 1 for r in range(len(wtbl) - 1)
                            if (wtbl[r], wtbl[r + 1]) == tail), None)
        cost = {}
        built: Dict[int, tuple] = {}
        for byte in weight:
            progs = {key: entry_program(*key, False)
                     for key in entries[byte]}
            # The heaviest entry with steps of its own falls into the loop.
            lead_key = next((key for key, _n in entries[byte].most_common()
                             if progs[key][0]), None)
            start = progs[lead_key][1] if lead_key else UP_CALLS[0]
            built[byte] = (progs, lead_key, start)
            cost[byte] = len(loop_rows(start)) + 1 + sum(
                len(prefix) + (key != lead_key)
                for key, (prefix, _join) in progs.items() if prefix) + sum(
                len(steps) + 1 for b, steps in tails if b == byte)
        left = room - (2 if stops and stop_at is None else 0)
        over = []
        lacking = sum(cost.values()) - left
        for byte, _w in sorted(weight.items(), key=lambda t: (-t[1], t[0])):
            if cost[byte] <= left:
                left -= cost[byte]
            else:
                over.append(byte)
        if over:
            missing = max(missing, lacking)
            dropped_bytes.update(over)
            continue
        break

    def speed(byte: int, step: int) -> int:
        """The speed entry of one depth, `interval >> (byte + 1)`, or two."""
        entry = (SPEED_NOTE_RELATIVE, byte + 2 - abs(step))
        if entry not in stbl:
            stbl.append(entry)
        return stbl.index(entry) + 1

    def step_row(byte: int, step: int) -> Row:
        return ((_WAVE_UP if step > 0 else _WAVE_DOWN), speed(byte, step))

    at_of: Dict[tuple, int] = {}
    for byte in sorted(weight):
        progs, lead_key, start = built[byte]
        if lead_key:
            at_of[(byte,) + lead_key] = len(wtbl) + 1
            wtbl += [step_row(byte, s) if s else (0, _NO_NOTE)
                     for s in progs[lead_key][0]]
        loop_at = len(wtbl) + 1
        rows = loop_rows(start)
        row_at = {u: loop_at + i for i, (u, _s) in enumerate(rows)}
        for i, (u, s) in enumerate(rows):
            nxt = rows[i + 1][0] if i + 1 < len(rows) else start
            wtbl.append(step_row(byte, s) if s
                        else ((nxt - u) % LOOP_CALLS - 1, _NO_NOTE))
        wtbl.append((GT_WAVE_JUMP, loop_at))
        for key, (prefix, join) in progs.items():
            if key == lead_key:
                continue
            if not prefix:
                at_of[(byte,) + key] = row_at[join]
                continue
            at_of[(byte,) + key] = len(wtbl) + 1
            wtbl += [step_row(byte, s) if s else (0, _NO_NOTE) for s in prefix]
            wtbl.append((GT_WAVE_JUMP, row_at[join]))
    tail_at = {}
    for byte, steps in sorted(tails):
        tail_at[(byte, steps)] = len(wtbl) + 1
        wtbl += [step_row(byte, s) if s else (0, _NO_NOTE) for s in steps]
        wtbl.append((GT_WAVE_JUMP, 0))
    if stops and stop_at is None:
        # A rest under the gate: the frame the player fetches it on writes no
        # pitch, the next is the note's own.
        stop_at = len(wtbl) + 1
        wtbl += [(0x02, 0), (GT_WAVE_JUMP, 0)]
    if len(wtbl) > GT_MAX_TABLELEN or len(stbl) > GT_MAX_TABLELEN:
        return blob, missing

    for rec in song.recs:
        rec[_WAVE_AT] = moved.get(rec[_WAVE_AT], rec[_WAVE_AT])
    for rows in song.rows:
        for row in rows:
            if row[2] == CMD_SETWAVEPTR:
                row[3] = moved.get(row[3], row[3])
    silenced = {ins for ins in {spans[si][3] for si in plans}
                if ins not in keep_ptr}
    for ins in silenced:
        song.recs[ins - 1][_STBL_AT] = 0
    touched = set()
    for si, dec in plans.items():
        vi, k, _nxt, ins = spans[si]
        for i, d in dec.items():
            p, r = voices[vi][k + i]
            row = song.rows[p][r]
            if d[0] == "enter":
                row[2:4] = bytes((CMD_SETWAVEPTR, at_of[d[1:]]))
            elif d[0] == "tail":
                # Pointer 0 stops the program (`mt_waveexec: beq`).
                row[2:4] = bytes((CMD_SETWAVEPTR, tail_at.get(d[1:], 0)))
            elif d[0] == "stop":
                row[2:4] = bytes((CMD_SETWAVEPTR, stop_at))
            elif d[0] == "flat" and (row[2] or ins in keep_ptr):
                row[2:4] = bytes((CMD_VIBRATO, 0))
            else:
                continue
            touched.add(p)
    song.tables[0], song.tables[3] = wtbl, stbl
    for p in touched:
        flat = [x for row in song.rows[p] for x in row]
        if packed_pattern_size(pattern_rows(flat)) > PACKED_PATTERN_LIMIT:
            if log:
                log("Triangle loop...........: declined, a pattern over the "
                    "packed size")
            return blob, missing
    if log:
        why = Counter(banned.values())
        log(f"Triangle loop...........: {len(plans)} note(s) on "
            f"{len(weight)} looping program(s) (shift byte(s) "
            f"{sorted(weight)}), {len({k for k in at_of})} entry(ies), "
            f"wavetable {len(song.wtbl)} -> {len(wtbl)} rows ("
            f"{len(song.wtbl) - (GT_MAX_TABLELEN - room)} dead or double "
            f"taken out), {len(silenced)} record(s) without a vibrato of "
            "their own"
            + ("; left: " + ", ".join(f"{n} {k}" for k, n in
                                      sorted(why.items())) if why else ""))
    return song.write(), missing

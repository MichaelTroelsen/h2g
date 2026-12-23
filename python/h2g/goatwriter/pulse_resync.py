"""The bounds engine's pulse sweep re-aligned after ties, on the finished song.

The per-record-bounds player's row fetch never reaches its sweep block
(`detect.pulse_fetch_skips_sweep`), so the original's width holds one frame at
every fetch, and a fetch that does not reseed the accumulator (a note with bit
7 set: our tie, `CMD_TONEPORTA` 0) carries on from the held width -- under the
NEW record's rate and bounds where the tie changes the instrument. A
Goattracker pulse program does neither: it steps through the tie, and an
instrument named on a tie row loads no pulse pointer (player.s
`mt_nonewnoteinit`). On a long chain of ties the two sweeps part company a step
a tie. A rest event is a fetch too, and one the player reseeds on
(`rest_reseed.rest_reaches_bounds_reseed`).

`pulse_tie_hold` plans the same repair before the song is written, one table
program per phase, and on Knucklebusters it lays nothing in subtune 0: that
walk needs every repeat of an orderlist written out ("cannot expand its repeats
inside the orderlist limit; declined", all three voices). This pass runs on the
finished bytes, where the table has the rows the dropped records gave back, and
asks for less:

* **What is not played is not kept.** A program runs from its pointer to the
  next one; the rows no play of any subtune reaches are cut out
  (`_rs_cut_unplayed`), every pointer renumbered and a stop row put where a
  program was shortened. No played call changes. A sweep that turns nowhere
  in the song is written as a loop of one frame's steps (`_rs_loop_unturned`).
* **One entry serves many ties.** An entry is the width the original holds, the
  rest of that leg and a jump into the record's OWN program
  (`_rs_entry_rows`), so it costs two or three rows; and the hold row that
  carries the pointer is any of the first `RESYNC_ROWS` free ones, so a sweep
  whose cycle is a whole number of rows needs only the phases a row apart
  (Knucklebusters' `$40` a frame: a cycle of 18 frames over rows of 6, six
  classes for the eighteen phases).
* **A record change that has not turned yet needs no entry**: the new record's
  own first leg, entered past its set row, runs on from the width that stands.
* **Only what pays for it is copied.** The plays of a pattern share one set of
  pointers, the set that leaves least error over them and none of those in the
  first 180 s worse off than without; the pattern slots go where a copy saves
  most, and a repeat is written out only where two of its plays part.

The pointer goes on a row whose voice runs no command (`CMD_DONOTHING` ran on
the row before): a one-shot leaves a running portamento or tie running
(player.s `mt_tick0_9` stores no effect). The table's room goes to the entries
that lay most frames times the step a held frame costs, the frames of the
first 180 s in full (`vibrato_phase.WEIGHT_WINDOW`).

The width model is the player's own (`PulseBoundsSim`'s step, equality turn and
12-bit mask; the row clock of `vibrato_phase`) and is compared with a trace of
the original in tests/test_pulse_resync.py. What the finished song does not say
is taken from the player:

* a rest is a fetch, so it holds the frame also where it reaches no reseed;
* a `GT_KEYOFF` that `release_row` or `pre_note_hr` wrote is no fetch
  (`keyoff_places`, taken before them: W_A_R, 270 of 2594 rows of one voice
  wrong read as rests, and aud .9559 -> .9495, v0.5.744);
* on the songs `SHARED_CELL_VERIFIED` names a rest after a tie only holds
  (`_rs_tied_cell`);
* a clock `vibrato_phase` does not read is read by `_rs_cells`' fallbacks.

It remains an option per song.
"""
from __future__ import annotations

import dataclasses
import re
from typing import Dict, List, Optional, Tuple

from ..detect import Detection, pulse_fetch_skips_sweep
from ..sidfile import SidFile
from .constants import (CMD_SETPULSEPTR, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_KEYOFF, GT_LAST_NOTE, GT_MAX_TABLELEN, GT_REST)

# How many usable hold rows after a fetch may carry the pointer. Three is what
# `patterns.PULSE_TIE_HOLD_ROWS` allows: a row waited is a row of the held
# frame left uncorrected, one step of the sweep.
RESYNC_ROWS = 3
_RS_JUMP = 0xFF
_RS_RECORD = 25
_RS_PULSE, _RS_NAME = 3, 9
_RS_FULL = 0x1000


# --- the finished song, taken apart and put together ------------------------

@dataclasses.dataclass
class _RsSong:
    head: bytes
    tracks: List[bytes]
    records: List[bytearray]
    tables: List[List[Tuple[int, int]]]
    patterns: List[List[int]]

    def blob(self) -> bytes:
        out = bytearray(self.head)
        for t in self.tracks:
            out.append(len(t) - 1)
            out += t
        out.append(len(self.records))
        for r in self.records:
            out += r
        for t in self.tables:
            out.append(len(t))
            out += bytes(a for a, _ in t) + bytes(b for _, b in t)
        out.append(len(self.patterns))
        for p in self.patterns:
            out.append(len(p) // 4)
            out += bytes(p)
        return bytes(out)

    def plays(self, t: int):
        """(orderlist index, pattern, play, rows) of each play of a track's
        lap, a row being its (note, instrument, command, data)."""
        from ..patterns import (GT_END_PATTERN, GT_ORDER_RESTART, GT_REPEAT,
                                GT_TRANSPOSE_DOWN)
        repeat = 1
        for i, b in enumerate(self.tracks[t]):
            if b == GT_ORDER_RESTART:
                return
            if b >= GT_TRANSPOSE_DOWN:
                continue
            if b >= GT_REPEAT:
                repeat = b - GT_REPEAT + 1
                continue
            if b < len(self.patterns):
                body = self.patterns[b]
                rows = []
                for r in range(0, len(body), 4):
                    if body[r] == GT_END_PATTERN:
                        break
                    rows.append(body[r:r + 4])
                for play in range(repeat):
                    yield i, b, play, rows
            repeat = 1


def _rs_read(blob: bytes) -> Optional[_RsSong]:
    """`blob` taken apart, or None where it is no GTS5 song this module can
    write back byte for byte."""
    from . import HEADER_LEN
    if bytes(blob[:4]) != b"GTS5":
        return None
    pos = HEADER_LEN
    n = blob[pos]
    pos += 1
    head = bytes(blob[:pos])
    tracks = []
    for _ in range(3 * n):
        size = blob[pos] + 1
        tracks.append(bytes(blob[pos + 1:pos + 1 + size]))
        pos += 1 + size
    count = blob[pos]
    pos += 1
    records = [bytearray(blob[pos + k * _RS_RECORD:pos + (k + 1) * _RS_RECORD])
               for k in range(count)]
    pos += count * _RS_RECORD
    tables = []
    for _ in range(4):
        size = blob[pos]
        tables.append(list(zip(blob[pos + 1:pos + 1 + size],
                               blob[pos + 1 + size:pos + 1 + 2 * size])))
        pos += 1 + 2 * size
    count = blob[pos]
    pos += 1
    patterns = []
    for _ in range(count):
        size = 4 * blob[pos]
        patterns.append(list(blob[pos + 1:pos + 1 + size]))
        pos += 1 + size
    song = _RsSong(head, tracks, records, tables, patterns)
    return song if song.blob() == bytes(blob) else None


# --- the pulse table, call by call ------------------------------------------

class _RsPrograms:
    """What the pulse table plays from a row, as `mt_pulseexec` does: a set row
    takes a call, a modulation row its left side's calls."""

    def __init__(self, rows: List[Tuple[int, int]]) -> None:
        self.rows = rows
        self._ops: Dict[int, list] = {}
        self._orbits: Dict[int, list] = {}

    def _next(self, row: int) -> int:
        """The row played after `row`; 0 where the program stops."""
        row += 1
        if row > len(self.rows):
            return 0
        if self.rows[row - 1][0] == _RS_JUMP:
            return self.rows[row - 1][1]
        return row

    def ops(self, start: int, calls: int) -> list:
        """`(row, calls left of it, set width or None, step)` of each of the
        first `calls` calls from `start`; shorter where the program stops."""
        got = self._ops.setdefault(start, [])
        if got and got[-1] is None:
            return got[:-1]
        row = start if not got else (
            got[-1][0] if got[-1][1] else self._next(got[-1][0]))
        left = got[-1][1] if got else 0
        while len(got) < calls:
            if not 1 <= row <= len(self.rows):
                got.append(None)
                return got[:-1]
            a, b = self.rows[row - 1]
            if a & 0x80:
                got.append((row, 0, (a & 0x0F) << 8 | b, 0))
                left = 0
            else:
                left = (left or a) - 1
                got.append((row, left, None, b - 256 if b & 0x80 else b))
            if not left:
                row = self._next(row)
        return got

    def widths(self, start: int, width: int, calls: int) -> List[int]:
        """The width after each of the first `calls` calls."""
        out = []
        for _row, _left, at, step in self.ops(start, calls)[:calls]:
            width = at if at is not None else (width + step) % _RS_FULL
            out.append(width)
        out += [width] * (calls - len(out))
        return out

    def orbit(self, start: int) -> list:
        """`(row, calls left, set width or None, step, width)` of every call
        from `start` until the program is where it has been before."""
        if start in self._orbits:
            return self._orbits[start]
        seen: set = set()
        out = []
        width = calls = 0
        while calls < 64 * _RS_FULL:
            calls += 1024
            ops = self.ops(start, calls)
            for row, left, at, step in ops[len(out):]:
                width = at if at is not None else (width + step) % _RS_FULL
                state = (row, left, width)
                if state in seen:
                    calls = 64 * _RS_FULL
                    break
                seen.add(state)
                out.append((row, left, at, step, width))
            if len(ops) < calls:
                break
        self._orbits[start] = out
        return out


def _rs_off(a: int, b: int) -> int:
    d = abs(a - b) % _RS_FULL
    return min(d, _RS_FULL - d)


# --- the song's fetches and the original's width at each --------------------

@dataclasses.dataclass
class _RsRow:
    note: int
    cmd: int
    data: int
    place: Tuple[int, int, int, int]    # track, orderlist index, play, row
    pattern: int
    frame: int
    kind: str = ""                      # "note", "tie", "rest" or ""
    instr: int = 0                      # in force once the row has run
    rec: Optional[tuple] = None         # (seed, rate, lo, hi) in force
    usable: bool = False                # a one-shot may go here
    width: int = 0                      # the original's, on the row's frame
    direction: int = 1
    length: int = 1                     # frames to the next row
    ours: int = 0                       # pulse pointer the row loads by itself


# The stores that would change a clock cell, `STA/STX/STY abs[,X/Y]` and the
# read-modify-writes.
_RS_WRITES = (0x8D, 0x8E, 0x8C, 0x9D, 0x99, 0xEE, 0xCE, 0x0E, 0x2E, 0x4E, 0x6E)


def _rs_untouched(sid: SidFile) -> Optional[tuple]:
    """(writes, read) of an init that leaves the clock alone: the file image's,
    where nothing in the file stores to the speed cell or the outer gate's
    reload operand, and the two counters are stored by their own gates only.
    None otherwise. I_Ball's init plays a sample and waits on its NMI, so no
    run of it ends; its `$E546`-`$E548` hold the image's 0, 2, 0."""
    from .constants import OUTER_GATE, SPEED_GATE
    data = sid.data
    m = OUTER_GATE.search(data)
    g = m and SPEED_GATE.match(data, m.end())
    if not g:
        return None

    def read(addr: int) -> int:
        off = sid.to_offset(addr & 0xFFFF)
        if 0 <= off < len(data):
            return data[off]
        raise LookupError(addr)

    imm = sid.to_address(m.start(2))
    cells = [(m.group(1), (m.start(), m.start(3) - 1)),
             (g.group(1), (g.start(), g.start(3) - 1)),
             (g.group(2), ()), (bytes([imm & 0xFF, imm >> 8]), ())]
    for cell, own in cells:
        at = data.find(cell)
        while at >= 0:
            if at and data[at - 1] in _RS_WRITES and at - 1 not in own:
                return None
            at = data.find(cell, at + 1)
    return {}, read


def _rs_init_run(sid: SidFile, subtune: int) -> Optional[tuple]:
    """`vibrato_phase`'s init run, for a file where that one declines: the
    same interpreter with `SEI`, `CLI` and `ROR A` (`_init_cells`' `extra_ops`),
    and else the cells no init can have changed (`_rs_untouched`)."""
    from .. import vibrato_phase as vp
    from .arpeggio import _init_cells
    return (vp._init_run(sid, subtune)
            or _init_cells(sid, subtune, extra_ops=True)
            or _rs_untouched(sid))


def _rs_cells(sid: SidFile, speeds, sub: int, init: int) -> Optional[tuple]:
    """(outer, inner, frames, skip) at the first play call, or None.

    `vibrato_phase`'s reading where it reads and agrees with the speed table's
    entry for `sub`; only where that finds nothing, the fallbacks: the wider
    init run (`_rs_init_run`), and, for a player whose init starts another
    song than the subtune's own number (`SongSpeeds.song_of`,
    Dragons_Lair_Part_II), the run's (frames, skip) where some entry of the
    tables carries that pair."""
    from .. import vibrato_phase as vp
    for run in (None, _rs_init_run):
        try:
            cells = vp._clock_cells(sid, init, run=run)
        except Exception:                   # noqa: BLE001 -- unreadable init
            return None
        if cells is None:
            continue
        if speeds.frames_for(sub) == cells[2]:
            return cells
        if speeds.song_of and any(
                (speeds.frames_for(j), speeds.skip_for(j)) == cells[2:]
                for j in range(len(speeds.frames))):
            return cells
        return None
    return None


# `LDA blocks,X / STA cells,Y / INX / INY / CPY #6 / BNE`: the init's copy of a
# song's six orderlist pointer bytes.
_RS_SONG_COPY = re.compile(rb"\xbd(..)\x99(..)\xe8\xc8\xc0\x06\xd0\xf4",
                           re.DOTALL)


def _rs_init(sid: SidFile, speeds, sub: int) -> Optional[int]:
    """The number to run the original's init with for our subtune `sub`.

    `sub` itself, except `vibrato_phase.START_SONG`'s pin and, only for a
    player whose init starts another song than the number it is given
    (`SongSpeeds.song_of`, Dragons_Lair_Part_II), the first number whose init
    run copies song `sub`'s pointer block (`_RS_SONG_COPY`); None where no
    run does."""
    from .. import vibrato_phase as vp
    from .arpeggio import _init_cells
    mapped = vp.START_SONG.get(sid.name)
    if mapped and mapped[1] == sub:
        return mapped[0]
    if not speeds.song_of:
        return sub
    m = _RS_SONG_COPY.search(sid.data)
    if m is None:
        return None
    src, dst = (int.from_bytes(g, "little") for g in m.groups())
    block = sid.to_offset(src) + 6 * sub
    want = list(sid.data[block:block + 6])
    for number in range(max(1, sid.subtunes)):
        ran = _init_cells(sid, number)
        if ran is not None and [ran[0].get(dst + i) for i in range(6)] == want:
            return number
    return None


def _rs_other_data(sid: SidFile, det: Detection, speeds, sub: int) -> bool:
    """Whether subtune `sub`'s init leaves other pattern data than the file
    image's, which is what was converted. Asked only of a player whose init
    starts another song than the number it is given (`SongSpeeds.song_of`)."""
    from .arpeggio import _init_cells
    if speeds is None or not speeds.song_of:
        return False
    init = _rs_init(sid, speeds, sub)
    ran = None if init is None else _init_cells(sid, init, extra_ops=True)
    if ran is None or det.pattern_lo < 0 or det.pattern_hi < 0:
        return True
    for i in range(det.pattern_used):
        address = (sid.data[det.pattern_lo + i]
                   | sid.data[det.pattern_hi + i] << 8)
        # The pattern's bytes, to its `$FF`.
        at = sid.to_offset(address)
        while 0 <= at < len(sid.data):
            if ran[0].get(address, sid.data[at]) != sid.data[at]:
                return True
            if sid.data[at] == 0xFF:
                break
            at, address = at + 1, address + 1
    return False


def _rs_clock(sid: SidFile, det: Detection, song: _RsSong, sub: int,
           rows: int) -> Optional[List[int]]:
    """The frame each of a subtune's rows starts on (`vibrato_phase`'s row
    clock), or None where it is not read."""
    from .. import vibrato_phase as vp
    from . import tempo as _tempo
    speeds = _tempo.find_song_speeds(sid, det)
    init = None if speeds is None else _rs_init(sid, speeds, sub)
    cells = None if init is None else _rs_cells(sid, speeds, sub, init)
    if cells is None:
        return None
    patched: dict = {}
    cp = getattr(det, "clock_patches", None)
    if cp and cp["groups"] == len(song.tracks) // 3:
        for v in range(3):
            patched.update(cp["patches"].get(3 * sub + v, {}))
    return vp.row_frames(cells, rows, patches=patched)


def _rs_bounds(sid: SidFile, det: Detection, record: bytes) -> Optional[tuple]:
    """(seed, rate, lo, hi) of the original record a written one was made from
    (the number its name opens with counts the lead record and is 1-based)."""
    from .pulse import _bounds_record
    try:
        i = int(bytes(record[_RS_NAME:_RS_NAME + 2]), 16) - 2
    except ValueError:
        return None
    if not 0 <= i < det.instr_used:
        return None
    got = _bounds_record(sid, det, i)
    if got is not None:
        return got
    at = det.instr_start + i * det.instr_stride
    if at + 1 >= len(sid.data):
        return None
    return (sid.data[at + 1] & 0x0F) << 8 | sid.data[at], 0, 0, 0


def keyoff_places(blob: bytes) -> Optional[set]:
    """(track, orderlist index, play, row) of every KEYOFF `blob` plays.
    Taken before `release_row` and `pre_note_hr`, these are the player's
    rests: a later one is the writer's gate-off, which the original's voice
    never fetches."""
    song = _rs_read(blob)
    if song is None:
        return None
    return {(t, i, play, r)
            for t in range(len(song.tracks))
            for i, _p, play, rows in song.plays(t)
            for r, row in enumerate(rows) if row[0] == GT_KEYOFF}


# The songs (PSID titles) the shared-cell reading below was checked on against
# a trace of the original. It reads Knucklebusters too (274 rows of 8922 wrong
# without it, 3 with, v0.5.745), which was keyed before it and is not listed:
# its bytes stay.
SHARED_CELL_VERIFIED = frozenset({"Dragon's Lair Part II", "Flash Gordon",
                                  "W.A.R."})


def _rs_tied_cell(lanes: List[List[_RsRow]]) -> None:
    """A rest reseeds only where bit 7 of the note byte last read is clear,
    and the gate reads it from ONE cell (`LDA cell / BMI`, unindexed) that
    every voice's note fetch writes and a rest does not (W_A_R `$E539 STA
    $E934`, `$E568 LDA $E934`). The voices run 2, 1, 0 inside a frame. A rest
    met with the cell tied only holds ("hold")."""
    events = sorted(((row.frame, -v, x, row) for v, lane in enumerate(lanes)
                     for x, row in enumerate(lane) if row.kind),
                    key=lambda e: e[:3])
    tied = False
    for _frame, _v, _x, row in events:
        if row.kind == "rest":
            if tied:
                row.kind = "hold"
        else:
            tied = row.cmd == CMD_TONEPORTA and not row.data


def _rs_lanes(song: _RsSong, sid: SidFile, det: Detection, rest_reseeds: bool,
           rests: Optional[set] = None
           ) -> Optional[Tuple[Dict[int, List[_RsRow]], set]]:
    """(every voice's rows of one lap with the original's width on each, the
    records whose sweep turns somewhere in it), or None where a subtune's
    clock is not read."""
    from .. import vibrato_phase as vp
    from . import tempo as _tempo
    recs = [None] + [_rs_bounds(sid, det, r) for r in song.records]
    subs = len(song.tracks) // 3
    if subs > max(1, sid.subtunes):
        return None
    out: Dict[int, List[_RsRow]] = {}
    turned: set = set()
    for sub in range(subs):
        lanes = []
        for v in range(3):
            t = 3 * sub + v
            lane = []
            for i, p, play, rows in song.plays(t):
                for r, (n, k, c, d) in enumerate(rows):
                    lane.append((_RsRow(n, c, d, (t, i, play, r), p, 0), k))
            lanes.append(lane)
        frames = _rs_clock(sid, det, song, sub, max(map(len, lanes)))
        speeds = _tempo.find_song_speeds(sid, det)
        if frames is None:
            return None
        for lane in lanes:
            named = 0
            for x, (row, k) in enumerate(lane):
                row.frame = frames[x]
                row.length = max(1, frames[x + 1] - frames[x])
                named = k or named
                if GT_FIRST_NOTE <= row.note <= GT_LAST_NOTE:
                    tied = row.cmd == CMD_TONEPORTA and not row.data
                    free = named and not song.records[named - 1][_RS_PULSE]
                    row.kind = "tie" if tied or free else "note"
                    if named and row.cmd != CMD_TONEPORTA:
                        row.ours = song.records[named - 1][_RS_PULSE]
                elif row.note == GT_KEYOFF and (
                        rests is None or row.place in rests):
                    # A rest is a fetch, so it holds the frame whether or not
                    # it reseeds.
                    row.kind = "rest" if rest_reseeds else "hold"
                row.instr = named
        if sid.name in SHARED_CELL_VERIFIED:
            _rs_tied_cell([[row for row, _k in lane] for lane in lanes])
        # A subtune whose init loads other pattern data than the image's
        # (Dragons_Lair_Part_II copies two pages over `$BE00` for PSID 2-8)
        # plays rows the converted song does not have: nothing is laid in it,
        # and none of its sweeps is taken for one that never turns.
        other = _rs_other_data(sid, det, speeds, sub)
        for v, lane in enumerate(lanes):
            instr = 0
            rec: Optional[tuple] = None
            width, direction, running = 0, 1, 0
            for x, (row, k) in enumerate(lane):
                named = row.instr
                if row.kind not in ("", "hold") and named <= len(song.records):
                    # An instrument named on a rest row (the envelope a tie
                    # brings, set a row ahead) is the original's from the
                    # next fetch on.
                    instr, rec = named, recs[named]
                row.instr, row.rec = instr, rec
                if other and rec is not None:
                    turned.add(rec)
                    row.rec = rec = None
                if rec is None:
                    running = row.cmd
                    continue
                if row.kind in ("note", "rest"):
                    width, direction = rec[0], 1
                row.width, row.direction = width, direction
                row.usable = (row.cmd == 0 and running == 0 and row.note
                              in (GT_REST, GT_KEYOFF))
                if row.cmd == 0 or 1 <= row.cmd <= 4:
                    running = row.cmd
                for f in range(frames[x + 1] - frames[x]):
                    if not rec[1] or (f == 0 and row.kind):
                        pass
                    elif direction > 0:
                        width = (width + rec[1]) % _RS_FULL
                        if width >> 8 == rec[3]:
                            direction = -1
                            turned.add(rec)
                    else:
                        width = (width - rec[1]) % _RS_FULL
                        if width >> 8 == rec[2]:
                            direction = 1
                    if f == 0:
                        row.width, row.direction = width, direction
            out[3 * sub + v] = [row for row, _k in lane]
    return out, turned


# --- an entry: the original's width, then the record's own program ----------

def _rs_entry_rows(prog: _RsPrograms, start: int, width: int, direction: int
                ) -> Optional[tuple]:
    """The rows that put a voice on the record's program (from `start`) where
    the original's sweep stands at `width` heading `direction`: the set row,
    the calls left of the leg it lands in, and a jump on. None where the
    program never passes there."""
    ops = prog.orbit(start)
    best = None
    for n in range(1, len(ops) - 1):
        ahead = ops[n + 1]
        if ops[n][2] is not None or ahead[2] is not None:
            continue
        if (ahead[3] > 0) != (direction > 0) or not ahead[3]:
            continue
        off = _rs_off(ops[n][4], width)
        if best is None or off < best[0]:
            best = (off, n)
            if not off:
                break
    if best is None or best[0] > max(abs(ops[best[1]][3]), 1):
        return None
    # The program's own width there, not the original's: the two differ by the
    # rounding of a frame's step over the calls, and a leg set off by that much
    # would turn that much past the program's bound.
    row, left, _at, step, there = ops[best[1]]
    first = (there - step) % _RS_FULL
    out = [(0x80 | first >> 8, first & 0xFF)]
    # The call the entry is read on stands for the one before the sample
    # (the pointer's own call plays the set row, player.s `mt_waveexec`).
    left += 1
    if left == prog.rows[row - 1][0]:
        return tuple(out + [(_RS_JUMP, row)])
    return tuple(out + [(left, prog.rows[row - 1][1]),
                        (_RS_JUMP, prog._next(row))])


# --- a leg nothing leaves ---------------------------------------------------

def _rs_loop_unturned(song: _RsSong, turned: set, sid: SidFile, det: Detection,
                   m: int) -> int:
    """Write the first leg of every record whose sweep never turns as a loop of
    one frame's steps; returns how many records. The writer spells a leg in
    runs of up to 120 calls, 62 rows to a turn no play of the song reaches."""
    rows = song.tables[1]
    prog = _RsPrograms(rows)
    done = 0
    aimed = _rs_pointed(song) | {r[_RS_PULSE] for r in song.records} | {
        b for a, b in rows if a == _RS_JUMP} | {
        body[r + 3] for body in song.patterns for r in range(0, len(body), 4)
        if body[r + 2] == CMD_SETPULSEPTR}
    for record in song.records:
        start = record[_RS_PULSE]
        rec = _rs_bounds(sid, det, record)
        if not start or not rec or not rec[1] or rec in turned:
            continue
        first = prog.ops(start, 1)
        if not first or first[0][2] is None:
            continue
        per, more = divmod(rec[1], m)
        if per + (more > 0) > 0x7F:
            continue
        leg = [(n, step) for n, step in ((m - more, per), (more, per + 1))
               if n]
        end = start
        while end + 1 <= len(rows) and rows[end][0] < 0x80:
            end += 1
        if (end - start < len(leg) + 1
                or aimed & set(range(start + 1, start + len(leg) + 2))):
            continue
        # In place: the rows behind it are nobody's now and the cut takes
        # them.
        rows[start:start + len(leg) + 1] = leg + [(_RS_JUMP, start + 1)]
        done += 1
    return done


# --- the plan ----------------------------------------------------------------

@dataclasses.dataclass
class _RsPlay:
    """One play of a pattern: its rows in the voice's lane."""
    lane: List[_RsRow]
    a: int
    b: int
    pattern: int
    place: Tuple[int, int, int]


@dataclasses.dataclass(frozen=True)
class _RsState:
    """What our voice's pulse program runs on from: the pointer, the width it
    found, the frame it was read on and the calls it leads the sample by."""
    ptr: int
    width: int
    frame: int
    lead: int


def _rs_weight(frame: int) -> float:
    from ..vibrato_phase import LATE_WEIGHT, WEIGHT_WINDOW
    return 1.0 if frame < WEIGHT_WINDOW else LATE_WEIGHT


class _RsPlanner:
    def __init__(self, song: _RsSong, lanes: Dict[int, List[_RsRow]], m: int
                 ) -> None:
        self.song, self.lanes, self.m = song, lanes, m
        self.prog = _RsPrograms(song.tables[1])
        self.plays: List[_RsPlay] = []
        for lane in lanes.values():
            a = 0
            for x in range(1, len(lane) + 1):
                if x == len(lane) or lane[x].place[:3] != lane[a].place[:3]:
                    self.plays.append(_RsPlay(lane, a, x, lane[a].pattern,
                                            lane[a].place[:3]))
                    a = x
        self.entries: Dict[int, List[int]] = {}
        self.orbit: Dict[tuple, Optional[tuple]] = {}

    def width(self, at: _RsState, frame: int) -> int:
        """Our width on the row of `frame`."""
        if not at.ptr:
            return at.width
        n = self.m * (frame - at.frame) + at.lead
        return self.prog.widths(at.ptr, at.width, n + 1)[n]

    def error(self, at: _RsState, lane: List[_RsRow], a: int, b: int) -> int:
        """Width error over rows a .. b, a frame a frame of each row."""
        if a >= b:
            return 0
        if not at.ptr:
            return sum(_rs_off(at.width, r.width) * r.length
                       for r in lane[a:b])
        n = self.m * (lane[b - 1].frame - at.frame) + at.lead
        got = self.prog.widths(at.ptr, at.width, n + 1)
        return sum(_rs_off(got[self.m * (r.frame - at.frame) + at.lead],
                           r.width) * r.length
                   for r in lane[a:b] if r.rec and r.rec[1])

    def start(self, row: _RsRow) -> int:
        """The program of the original record in force on `row`."""
        records = self.song.records
        name = records[row.instr - 1][_RS_NAME:_RS_NAME + 2]
        own = records[row.instr - 1][_RS_PULSE]
        return own or next((r[_RS_PULSE] for r in records if r[_RS_PULSE]
                            and r[_RS_NAME:_RS_NAME + 2] == name), 0)

    @staticmethod
    def slots(lane: List[_RsRow], a: int, b: int) -> List[int]:
        """The rows from a fetch to the next that may carry the pointer."""
        if lane[a].kind == "rest" and lane[a].usable:
            return [a]
        return [x for x in range(a + 1, b) if lane[x].usable
                and not lane[x].kind][:RESYNC_ROWS]

    def need(self, row: _RsRow) -> Optional[tuple]:
        """The entry that lays `row`'s width exactly. On a rest that is the
        program from its first call, held for one: a pointer is read a call
        before the one a note's would be (player.s `mt_nonewnoteinit`)."""
        start = self.start(row)
        key = (start, row.width, row.direction, row.kind)
        if key not in self.orbit:
            self.orbit[key] = (
                (self.prog.rows[start - 1], (1, 0), (_RS_JUMP, start + 1))
                if row.kind == "rest"
                else _rs_entry_rows(self.prog, start, row.width,
                                    row.direction))
        return self.orbit[key]

    def choose(self, room: int) -> int:
        """Add the entries `room` rows pay for: each time the one that lays
        most of what is left, frames times the step a frame, per row."""
        left = []
        for lane in self.lanes.values():
            at = [x for x, row in enumerate(lane) if row.kind]
            for a, b in zip(at, at[1:] + [len(lane)]):
                row = lane[a]
                if row.kind in ("", "note") or not row.rec or not row.rec[1]:
                    continue
                start = self.start(row)
                slots = self.slots(lane, a, b)
                if not start or not slots:
                    continue
                rest = row.kind == "rest" and slots == [a]
                if row.kind == "rest" and not rest:
                    continue
                if (not rest and (self.start(lane[a - 1]) if a and
                                  lane[a - 1].rec else 0) != start
                        and self.relative(lane, slots[0], b, start)):
                    continue
                wants = {self.need(lane[x]) for x in slots} - {None}
                if wants:
                    frames = lane[b - 1].frame + lane[b - 1].length - row.frame
                    # A rest's plain pointer is a call early, a tie a frame.
                    left.append((_rs_weight(row.frame) * frames * row.rec[1]
                                 / (self.m if rest else 1), start, wants))
        table = self.song.tables[1]
        added = 0
        while left:
            worth: Dict[tuple, float] = {}
            for w, _start, wants in left:
                for rows in wants:
                    if added + len(rows) <= room:
                        worth[rows] = worth.get(rows, 0.0) + w
            if not worth:
                break
            rows = max(worth, key=lambda r: (worth[r] / len(r), r))
            ptr = len(table) + 1
            table += rows
            added += len(rows)
            for start in {start for _w, start, wants in left if rows in wants}:
                self.entries.setdefault(start, []).append(ptr)
            left = [e for e in left if rows not in e[2]]
        self.prog = _RsPrograms(table)
        return added

    def relative(self, lane: List[_RsRow], x: int, b: int, start: int) -> bool:
        """Whether the record's own first leg, entered past its set row, runs
        from the width that stands to the next fetch without a turn: a frame's
        step at most between them."""
        at = _RsState(start + 1, (lane[x].width - self.prog.widths(
            start + 1, 0, 2)[1]) % _RS_FULL, lane[x].frame, 1)
        return all(_rs_off(self.width(at, r.frame), r.width) <= lane[x].rec[1]
                   for r in lane[x:b])

    def lay(self, plays: List[_RsPlay], before: Dict[tuple, _RsState]
            ) -> Tuple[Dict[int, int], float]:
        """One set of pointers for all `plays` of a pattern: at each fetch the
        row and pointer that leave least error over the plays, or none.
        Returns (row -> pointer, the error)."""
        states = [before[p.place] for p in plays]
        lead = plays[0]
        n = lead.b - lead.a
        cuts = [r for r in range(n) if lead.lane[lead.a + r].kind]
        writes: Dict[int, int] = {}
        total = 0.0
        weights = [_rs_weight(p.lane[p.a].frame) for p in plays]
        for i, r0 in enumerate([0] + [r for r in cuts if r]):
            later = [r for r in cuts if r > r0]
            r1 = later[0] if later else n
            for k, p in enumerate(plays):
                row = p.lane[p.a + r0]
                if row.ours:
                    states[k] = _RsState(row.ours, self.width(
                        states[k], row.frame), row.frame, 0)
            alone = [self.error(at, p.lane, p.a + r0, p.a + r1)
                     for at, p in zip(states, plays)]
            cost = sum(w * e for w, e in zip(weights, alone))
            best = (cost, -1, 0)
            row = lead.lane[lead.a + r0]
            sweeps = [p.lane[p.a + r0] for p in plays]
            if (row.kind and all(q.rec and q.rec[1] for q in sweeps)
                    and (row.kind != "note")):
                start = self.start(row)
                rows = [x - lead.a for x in self.slots(
                    lead.lane, lead.a + r0, lead.a + r1)]
                rows = [r for r in rows if all(p.lane[p.a + r].usable
                                               for p in plays)]
                ptrs = [start + (row.kind != "rest")] + self.entries.get(
                    start, [])
                for r in rows if start else ():
                    head = [self.error(at, p.lane, p.a + r0, p.a + r)
                            for at, p in zip(states, plays)]
                    for ptr in ptrs:
                        got = 0.0
                        for w, at, p, e, was in zip(weights, states, plays,
                                                    head, alone):
                            f = p.lane[p.a + r].frame
                            e += self.error(_RsState(
                                ptr, self.before(at, f), f, 1), p.lane,
                                p.a + r, p.a + r1)
                            got += w * e
                            # No play in the first 180 s pays for another.
                            if got >= best[0] or (e > was and w == 1.0):
                                got = best[0]
                                break
                        if got < best[0]:
                            best = (got, r, ptr)
            total += best[0]
            if best[1] >= 0:
                writes[best[1]] = best[2]
                for k, p in enumerate(plays):
                    f = p.lane[p.a + best[1]].frame
                    states[k] = _RsState(best[2], self.before(states[k], f),
                                       f, 1)
        return writes, total

    def before(self, at: _RsState, frame: int) -> int:
        """Our width on the call before the row of `frame`'s first."""
        if not at.ptr:
            return at.width
        n = self.m * (frame - at.frame) + at.lead - 2
        return self.prog.widths(at.ptr, at.width, n + 1)[n] if n >= 0 \
            else at.width

    def follow(self, laid: Dict[tuple, Dict[int, int]]
               ) -> Dict[tuple, _RsState]:
        """The state each play starts in, its pointers being `laid`'s."""
        out: Dict[tuple, _RsState] = {}
        lane: Optional[List[_RsRow]] = None
        at = _RsState(0, 0, 0, 0)
        for p in self.plays:
            if p.lane is not lane:
                lane, at = p.lane, _RsState(0, 0, 0, 0)
            out[p.place] = at
            writes = laid.get(p.place, {})
            for r in range(p.b - p.a):
                row = p.lane[p.a + r]
                if r in writes:
                    at = _RsState(writes[r], self.before(at, row.frame),
                                row.frame, 1)
                elif row.ours:
                    at = _RsState(row.ours, self.width(at, row.frame),
                                row.frame, 0)
        return out


def _rs_place(plan: _RsPlanner) -> Tuple[List[tuple], int]:
    """([(pattern, its plays, row -> pointer)], copies): the patterns' pointers
    after a pattern was copied wherever that saves most, while the song has a
    pattern and the orderlist a byte for it."""
    from ..patterns import MAX_PATTERNS
    from ..vibrato_phase import GT_MAX_SONG_LEN
    song = plan.song
    groups: List[Tuple[int, List[_RsPlay]]] = []
    by: Dict[int, List[_RsPlay]] = {}
    for p in plan.plays:
        by.setdefault(p.pattern, []).append(p)
    groups = list(by.items())
    before = plan.follow({})

    def lay_all() -> List[tuple]:
        return [plan.lay(plays, before) for _p, plays in groups]

    def follow(laid: List[tuple]) -> Dict[tuple, _RsState]:
        return plan.follow({p.place: got[0] for (_p, plays), got
                            in zip(groups, laid) for p in plays})

    # Again: a play's first rows run on from the play before it.
    before = follow(lay_all())
    laid = lay_all()
    count: Dict[tuple, int] = {}
    for p in plan.plays:
        count[p.place[:2]] = count.get(p.place[:2], 0) + 1
    size = {t: len(track) for t, track in enumerate(song.tracks)}
    split: set = set()
    tried: Dict[int, Optional[tuple]] = {}
    copies = 0
    while len(song.patterns) + copies < MAX_PATTERNS:
        for g, (_p, plays) in enumerate(groups):
            if g in tried or len(plays) < 2:
                continue
            tried[g] = None
            own: Dict[tuple, List[_RsPlay]] = {}
            for p in plays:
                writes = plan.lay([p], before)[0]
                own.setdefault(tuple(sorted(writes.items())), []).append(p)
            for mine in own.values():
                rest = [p for p in plays if p not in mine]
                if not rest:
                    continue
                inside: Dict[tuple, int] = {}
                for p in mine:
                    inside[p.place[:2]] = inside.get(p.place[:2], 0) + 1
                opened = {e for e, n in inside.items()
                          if n < count[e] and e not in split}
                gain = laid[g][1] - plan.lay(mine, before)[1] \
                    - plan.lay(rest, before)[1]
                if gain > 0 and (tried[g] is None or gain > tried[g][0]):
                    tried[g] = (gain, mine, rest, opened)
        fits = []
        for g, got in tried.items():
            if got is None:
                continue
            grown = dict(size)
            for t, i in got[3] - split:
                grown[t] += count[(t, i)] - 2
            if all(n <= GT_MAX_SONG_LEN for n in grown.values()):
                fits.append((got[0], -g, grown))
        if not fits:
            break
        _gain, g, size = max(fits, key=lambda e: e[:2])
        g = -g
        _gain, mine, rest, opened = tried[g]
        split |= opened
        groups[g] = (groups[g][0], mine)
        groups.append((groups[g][0], rest))
        laid[g] = plan.lay(mine, before)
        laid.append(plan.lay(rest, before))
        del tried[g]
        copies += 1
    before = follow(laid)
    laid = lay_all()
    return [(p, plays, got[0]) for (p, plays), got
            in zip(groups, laid)], copies


# --- writing it -------------------------------------------------------------

def _rs_apply(song: _RsSong, placed: List[tuple]) -> int:
    """Write the pointers and the copies; returns the pointers the orderlists
    play."""
    from ..patterns import GT_ORDER_RESTART, GT_REPEAT, GT_TRANSPOSE_DOWN
    repoint: Dict[tuple, int] = {}
    seen: set = set()
    clean = {p: list(song.patterns[p]) for p, _plays, _w in placed}
    written = 0
    for p, plays, writes in placed:
        at = p
        if p in seen:
            at = len(song.patterns)
            song.patterns.append(list(clean[p]))
        seen.add(p)
        for r, ptr in writes.items():
            song.patterns[at][4 * r + 2:4 * r + 4] = [CMD_SETPULSEPTR, ptr]
        written += len(writes) * len(plays)
        for play in plays:
            repoint[play.place] = at
    for t, track in enumerate(song.tracks):
        out = bytearray()
        moved: Dict[int, int] = {}
        i = 0
        while i < len(track):
            b = track[i]
            moved[i] = len(out)
            if b == GT_ORDER_RESTART:
                out.append(b)
                out += bytes(moved.get(c, c) for c in track[i + 1:i + 2])
                out += track[i + 2:]
                break
            if GT_REPEAT <= b < GT_TRANSPOSE_DOWN:
                n = b - GT_REPEAT + 1
                at = [repoint.get((t, i + 1, k), track[i + 1])
                      for k in range(n)]
                moved[i + 1] = len(out)
                out += bytes([b, at[0]] if len(set(at)) == 1 else at)
                i += 2
                continue
            out.append(repoint.get((t, i, 0), b))
            i += 1
        song.tracks[t] = bytes(out)
    return written


# --- the rows nothing plays -------------------------------------------------

def _rs_pointed(song: _RsSong) -> set:
    """Table rows a pointer this module does not follow may start: a record no
    lane sounds, a command in a pattern no lane plays, a wavetable command."""
    out = {b for a, b in song.tables[0] if a == 0xF0 | CMD_SETPULSEPTR}
    return {b for b in out if b}


def _rs_cut_unplayed(song: _RsSong, sid: SidFile, det: Detection, m: int
                     ) -> int:
    """Drop every pulse row no play of the song reaches; returns how many."""
    rows = song.tables[1]
    prog = _RsPrograms(rows)
    lasts: Dict[int, int] = {}
    played: set = set()
    sounded: set = set()
    subs = len(song.tracks) // 3
    for t in range(len(song.tracks)):
        lane = []
        for _i, p, _play, body in song.plays(t):
            played.add(p)
            lane += body
        frames = _rs_clock(sid, det, song, t // 3, len(lane))
        if frames is None or subs < 1:
            return 0
        ptr = at = instr = 0
        for x, (n, k, c, d) in enumerate(lane + [(GT_FIRST_NOTE, 0, 0, 0)]):
            instr = k or instr
            new = 0
            if x == len(lane):
                new = -1
            elif c == CMD_SETPULSEPTR:
                new = d or -1
            elif (GT_FIRST_NOTE <= n <= GT_LAST_NOTE and c != CMD_TONEPORTA
                  and instr):
                sounded.add(instr)
                new = song.records[instr - 1][_RS_PULSE]
            if new:
                if ptr:
                    # A frame of slack: a row of ours is a call or two longer
                    # or shorter than the original's.
                    calls = m * (frames[x] - at + 1) + 1
                    lasts[ptr] = max(lasts.get(ptr, 0), calls)
                ptr, at = max(new, 0), frames[x]
    keep: set = set()
    for start, calls in lasts.items():
        for row, _left, _at, _step in prog.ops(start, calls)[:calls]:
            keep.add(row)
    # Not followed: everything a static walk reaches.
    roots = _rs_pointed(song)
    roots |= {r[_RS_PULSE] for k, r in enumerate(song.records, 1)
              if k not in sounded and r[_RS_PULSE]}
    for p, body in enumerate(song.patterns):
        if p not in played:
            roots |= {body[r + 3] for r in range(0, len(body), 4)
                      if body[r + 2] == CMD_SETPULSEPTR and body[r + 3]}
    whole: set = set()
    todo = list(roots)
    while todo:
        row = todo.pop()
        if row in whole or not 1 <= row <= len(rows):
            continue
        whole.add(row)
        nxt = prog._next(row)
        if nxt:
            todo.append(nxt)
    keep |= whole
    out: List[Tuple[int, int]] = []
    index: Dict[int, int] = {}
    jumps = []
    for row in range(1, len(rows) + 1):
        if row not in keep:
            continue
        index[row] = len(out) + 1
        out.append(rows[row - 1])
        nxt = row + 1
        if nxt > len(rows):
            continue
        if rows[nxt - 1][0] == _RS_JUMP:
            jumps.append(len(out))
            out.append((_RS_JUMP, rows[nxt - 1][1]))
        elif nxt not in keep:
            out.append((_RS_JUMP, 0))
    for at in jumps:
        out[at] = (_RS_JUMP, index.get(out[at][1], 0))
    if len(out) >= len(rows):
        return 0
    song.tables[1] = out
    for r in song.records:
        r[_RS_PULSE] = index.get(r[_RS_PULSE], 0)
    song.tables[0] = [(a, index.get(b, 0)) if a == 0xF0 | CMD_SETPULSEPTR
                      else (a, b) for a, b in song.tables[0]]
    for body in song.patterns:
        for r in range(0, len(body), 4):
            if body[r + 2] == CMD_SETPULSEPTR and body[r + 3]:
                body[r + 3] = index.get(body[r + 3], 0)
    return len(rows) - len(out)


def _rs_copy(song: _RsSong) -> _RsSong:
    return _RsSong(song.head, list(song.tracks),
                [bytearray(r) for r in song.records],
                [list(t) for t in song.tables],
                [list(p) for p in song.patterns])


def resync_pulse(blob: bytes, sid: SidFile, det: Detection, multiplier: int,
                 log=None, rests: Optional[set] = None) -> bytes:
    """`blob` with its tied and rested pulse sweeps re-aligned (module
    docstring). Returned unchanged where the player is not the bounds engine
    whose fetch skips its sweep, or its row clock is not read."""
    from .pulse import pulse_reseed_gated
    from .rest_reseed import rest_reaches_bounds_reseed
    if (det.pulse_bounds < 0 or det.pulse_tri_hi >= 0 or len(det.players) > 1
            or not pulse_reseed_gated(sid)
            or not pulse_fetch_skips_sweep(sid)):
        return bytes(blob)
    song = _rs_read(blob)
    if song is None:
        return bytes(blob)
    read = _rs_lanes(song, sid, det, rest_reaches_bounds_reseed(sid, det),
                     rests)
    if read is None:
        return bytes(blob)
    lanes, turned = read
    m = max(1, multiplier)
    looped = _rs_loop_unturned(song, turned, sid, det, m)
    room = GT_MAX_TABLELEN - len(song.tables[1])

    def attempt(rows: int):
        trial = _rs_copy(song)
        plan = _RsPlanner(trial, lanes, m)
        added = plan.choose(rows)
        placed, copies = _rs_place(plan)
        written = _rs_apply(trial, placed)
        return (trial, added, written, copies,
                _rs_cut_unplayed(trial, sid, det, m))

    best = attempt(room)
    # What the cut gives back is known once the pointers are placed: planned
    # again with it, less where the longer plan keeps more rows played.
    for spare in range(best[4], 0, -3):
        got = attempt(room + spare)
        if len(got[0].tables[1]) <= GT_MAX_TABLELEN:
            best = got
            break
    trial, added, written, copies, cut = best
    if not written:
        return bytes(blob)
    if log is not None:
        log(f"Pulse resync............: {written} CMD_SETPULSEPTR over the "
            f"orderlists, {added} table row(s) of entries, {looped} "
            f"unturned sweep(s) looped, {cut} unplayed row(s) cut, {copies} "
            f"pattern copy(ies), pulse table {len(trial.tables[1])}/"
            f"{GT_MAX_TABLELEN}")
    return trial.blob()

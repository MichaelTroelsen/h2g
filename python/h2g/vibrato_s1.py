"""The duration-gated classic vibrato at one call a frame (Sanxion, `-S1`).

`vibrato_phase`'s early classes put the swing's step on a frame's first call
and a delay row on the others, and one call a frame has no others: every step
is a wavetable row of its own, and so is everything else the note does. What
is laid here instead:

* a loop per `(bound, shift)`: `bound` `$F1` ups and `bound` `$F2` downs of one
  depth and the jump, `2 * bound + 1` rows, a frame each (`loop_rows`);
* a program per `(waveforms, phase)`: the record's own rows, the steps that
  bring the pitch to the original's offset, the jump into the loop at the row
  of the original's next step (`program_rows`). A frame whose call goes to a
  waveform row shows no step, and the next frame's step makes it up (one, two
  or four depths, `SPEED_NOTE_RELATIVE` with a smaller shift);
* `CMD_SETWAVEPTR` on the note's OWN row picks the program. Tick 0 runs the
  row's command after the note init has loaded the record's pointer (player.s
  `mt_tick0jump1`, gplay.c:436), so a phased note costs no instrument.

**The ties.** Sanxion's lead is mostly legato: a tie row is `CMD_TONEPORTA 00`,
which occupies the command column, and its instant portamento is carried out
by the continuous effect of a call that runs no wavetable command
(gplay.c:805-813) -- under a loop that runs one on every call it never is. So
from a run's first phased note on, its ties are spelled as the converter
already spells others (`goatwriter.note_passes.legato_tie_clones`): a plain
note on a legato clone of the record (firstwave 0, gatetimer bit 6, no pulse
or filter pointer: waveform, gate and both sweeps go on), whose command column
is free for the pointer and whose program opens on a row that sets the pitch.
A tie that shows no swing (shorter than the length gate, or a slide) gets a
program that sets the pitch and stops.

**The waveform of a legato note.** Its program writes what the player's fetch
does: the record's own waveform, then the two-stage handler's while the stage
counter lasts, where that is most of the note (a program changes its waveform on its
own rows, not in the loop). The counter is loaded at a note that is no tie and
steps on every update of a record with the handler, not on a fetch (Sanxion's
record `22-30-04`, `$43` for a frame and `$41` for 112): 5949 of 6007 frames of
the ties the trace holds.

**The pulse sweep.** A note's tick 0 runs no pulse step and a tie's does, so a
tie spelled as a note holds the width for one call. The original holds it too,
on the fetch frame, one frame later (`tests/test_pulse_hold_on_fetch.py`); the
tie rows it replaces never did.

Measured, Sanxion, whole song (`-t 600 --presets --sound`, v0.5.749,
historical, C:/t/sanxion-duration-gated-vibrato-at-one-call-a-frame): 309 of 317
notes and ties, 8615 of 8897 frames; `aud` .9460 -> .9490 (minutes 0-3 .9503 ->
.9531, 3 to the end .9404 -> .9445), `cents` .919 -> .956, `bend` .67 -> 1.00,
`travel` .76 -> 1.02, `depth` .76 -> 1.06, `tiefr` 79 -> 84%, `sync` 1.014 ->
1.003. `pul` falls 28022 -> 27821 of 30380: on the 145 events whose count
moves it was one over the original's on each and is equal on 89, and the
surplus had stood against a deficit elsewhere.

Tarzan is the second file (zero-page counters; whole song, `-t 600`, v0.5.750,
historical): `aud` .9427 -> .9460, `bend` .64 -> .79, `travel` .87 -> 1.03,
`depth` .80 -> 1.06, `cents` .924 -> .950. What the loop does not carry is the
one-call hold of the counter at a REST's fetch: the swing through a long release
after it (384 frames a lap) runs a frame out, worth `aud` .0003 by replay.

Sigma_Seven is the third, and its update has no gate at all (`vibrato_phase.
_ungated`): the swing shows from every note's first frame, through its rests
and on to the tune's end. Matched frame by frame over the whole song (65 s; the
tune then stops), v0.5.765, historical, C:/t/sigma-seven-pitch-changes-by-record:
180 of 181 notes and ties; frames of voices 1 and 2 over 12 cents off 3221 ->
288 of 5484, pitch changes missed 134 and 141 -> 15 and 9, none extra before or
after; `aud` .9593 -> .9665, `tiefr` 60 -> 93%, `bend` .65 -> .99, `travel` .68
-> 1.05, `depth` .80 -> 1.06, `cents` .972 -> .995. `pul` falls 9437 -> 9399 of
9835, all of it at the ties: the original's width stands still for a frame at
each of the 56, ours did at 16 and now does at every one.

* A note on a row that sets the TEMPO (eight, the re-grid's) is started from a
  copy of its record, whose program is the note's (`TEMPO_ROW_VERIFIED`).
  Without the name such a note keeps the record's own vibrato.
* A row that OUR grid starts a call after the player's fetch is counted from
  the fetch (`OWN_START_VERIFIED`; four ties).
* A track that ends on a silent park has no note left to inherit a clone, and
  its last loop is stopped with a `CMD_SETWAVEPTR 0` (`_parked`).

Whatever the 255 wavetable rows have no room for keeps the record's own vibrato:
the programs go in by the swing they mend a row (`_Rows`).
"""
from typing import Callable, Dict, List, Optional, Tuple

from . import unison_vibrato as _uv
from . import vibrato_phase as _vp
from .detect import Detection
from .goatwriter import HEADER_LEN
from .goatwriter.constants import (CMD_SETTEMPO, CMD_SETWAVEPTR,
                                   CMD_TONEPORTA, CMD_VIBRATO,
                                   GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE,
                                   GT_MAX_TABLELEN, GT_WAVE_JUMP,
                                   GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE,
                                   SPEED_NOTE_RELATIVE, WAVECMD_PORTADOWN,
                                   WAVECMD_PORTAUP)
from .instrument_drop import _RECORD_LEN, _layout
from .patterns import MAX_PATTERNS
from .sidfile import SidFile
from .vibrato_hold import (_PLAIN_WAVE_LAST, _WAVE_AT, _program, _read_tables)

_PULSE_AT, _FILTER_AT, _VIB_AT, _VIBDELAY_AT = 3, 4, 5, 6
_GATETIMER_AT, _FIRSTWAVE_AT = 7, 8
_LEGATO = 0x40
_CMD_SETWAVE = 7                                # gcommon.h
_WAVECMD_SETWAVE = 0xF0 | _CMD_SETWAVE
_SLIDES = (_vp.CMD_PORTAUP, _vp.CMD_PORTADOWN, CMD_VIBRATO)
_STOP = (GT_WAVE_JUMP, 0)


# The files whose phased note on a row that sets the tempo takes its program
# from a record of its own, the command column being the tempo's, by PSID title.
# Sigma_Seven's re-grid lengthens a row on eight such notes. Sanxion and Tarzan
# keep the bytes they were measured with.
TEMPO_ROW_VERIFIED = frozenset({"Sigma Seven"})
# The files whose program follows the frame its row falls on in OUR song. The
# player's row clock and the re-grid's stretch different rows (one call in 109
# here), so a row between the two starts a call after the player's fetch or
# before it, and a triangle counted from the row's own start is that call out
# for the whole of the note.
OWN_START_VERIFIED = frozenset({"Sigma Seven"})


def loop_rows(bound: int, shift: int) -> List[tuple]:
    """The shared triangle, its closing jump left out: symbolic steps
    `(command, (left, right) of the speed)`."""
    unit = (SPEED_NOTE_RELATIVE, shift)
    return ([(WAVECMD_PORTAUP, unit)] * bound
            + [(WAVECMD_PORTADOWN, unit)] * bound)


def _move(delta: int, shift: int) -> Tuple[tuple, int]:
    """`(row, depths)`: the one row that brings the pitch nearest `delta`
    depths further, and what it moves. A speed is the semitone shifted, so a
    move is one, two, four, ... depths, and none of more than a semitone."""
    if not delta:
        return (WAVECMD_PORTAUP, (0, 0)), 0
    by = 1
    while by * 2 <= abs(delta) and by * 2 <= 1 << shift:
        by *= 2
    sign = 1 if delta > 0 else -1
    k = by.bit_length() - 1
    return ((WAVECMD_PORTAUP if delta > 0 else WAVECMD_PORTADOWN,
             (SPEED_NOTE_RELATIVE, shift - k)), sign * by)


def program_rows(events: Dict[int, tuple], offsets: List[int], bound: int,
                 shift: int) -> Optional[List[tuple]]:
    """A note's program from frame 0: `events` (frame -> the record's own
    waveform row; frame 0's sets the note), and on every other frame the step
    that brings the pitch to `offsets[frame]` (depths about the note), until
    the last event is past and the triangle's own next step does. The last row
    is the jump, `(GT_WAVE_JUMP, ("L", row of the loop))`. None where the
    offsets end before that."""
    if 0 not in events or events[0][1] != 0:
        return None
    cycle = [1] * bound + [-1] * bound
    rows: List[tuple] = [events[0]]
    cur: Optional[int] = 0
    last = max(events)
    for t in range(1, len(offsets)):
        if t in events:
            left, right = events[t]
            if right not in (0, GT_WAVE_NO_NOTE):
                cur = None                  # an absolute note of the record's
            elif cur is None:
                # The row that puts the pitch back: on the note, or where a
                # depth is a semitone on the offset itself.
                cur = offsets[t] if shift == 0 else 0
                right = cur & 0x7F
            elif abs(offsets[t]) <= abs(offsets[t] - cur):
                cur, right = 0, 0
            else:
                rows.append((_WAVECMD_SETWAVE, left))
                continue
            rows.append((left, right))
            continue
        if cur is None:
            return None
        if t > last:
            steps = [offsets[t] - cur] + [
                offsets[j] - offsets[j - 1]
                for j in range(t + 1, min(len(offsets), t + 2 * bound))]
            for j in range(2 * bound):
                if all(cycle[(j + i) % (2 * bound)] == d
                       for i, d in enumerate(steps)):
                    return rows + [(GT_WAVE_JUMP, ("L", j))]
        row, by = _move(offsets[t] - cur, shift)
        rows.append(row)
        cur += by
    return None


class _Rows:
    """The wavetable being filled: loops once, programs whole or by the tail
    another program already holds."""

    def __init__(self, wtbl: List[tuple], stbl: List[tuple]):
        self.wtbl, self.stbl = wtbl, stbl
        self.loops: Dict[tuple, int] = {}
        self.blocks: List[Tuple[int, List[tuple]]] = []     # (first row, rows)
        self.held: Dict[tuple, int] = {}        # a whole program -> its row

    def _find(self, rows: List[tuple]) -> Optional[int]:
        if tuple(rows) in self.held:
            return self.held[tuple(rows)]
        for at, held in self.blocks:
            k = len(held) - len(rows)
            if k >= 0 and held[k:] == rows:
                return at + k
        return None

    def plan(self, rows: List[tuple], loop: Optional[tuple]) -> List[tuple]:
        """The rows `rows` needs added: none, or its head and a jump into the
        block that holds its tail."""
        rows = self._keyed(rows, loop)
        if self._find(rows) is not None:
            return []
        for i in range(1, len(rows) - 1):
            at = self._find(rows[i:])
            if at is not None:
                return rows[:i] + [(GT_WAVE_JUMP, at)]
        return rows

    @staticmethod
    def _keyed(rows, loop):
        left, right = rows[-1]
        return (rows[:-1] + [(left, (loop, right[1]))]
                if isinstance(right, tuple) else rows)

    def cost(self, rows: List[tuple], loop: Optional[tuple]) -> int:
        return len(self.plan(rows, loop)) + (
            0 if loop is None or loop in self.loops else 2 * loop[0] + 1)

    def _concrete(self, row: tuple) -> tuple:
        left, right = row
        if left == GT_WAVE_JUMP and isinstance(right, tuple):
            return left, self.loops[right[0]] + right[1]
        if isinstance(right, tuple):
            return left, _vp._entry(self.stbl, right)
        return row

    def add(self, rows: List[tuple], loop: Optional[tuple]) -> int:
        """The 1-based row `rows` starts at, laid where it is not held."""
        if loop is not None and loop not in self.loops:
            at = self.loops[loop] = len(self.wtbl) + 1
            self.wtbl.extend(map(self._concrete, loop_rows(*loop)))
            self.wtbl.append((GT_WAVE_JUMP, at))
        new = self.plan(rows, loop)
        whole = self._keyed(rows, loop)
        if not new:
            return self._find(whole)
        at = len(self.wtbl) + 1
        self.wtbl.extend(map(self._concrete, new))
        self.blocks.append((at, new))
        self.held[tuple(whole)] = at
        return at


def _stage(events: Dict[int, tuple]) -> Optional[Tuple[int, int, int]]:
    """`(record's waveform, stage's waveform, frames)` of a program that is a
    two-stage record's: the stage from frame 1, the record's own again after
    `frames`."""
    waves = sorted((t, left) for t, (left, right) in events.items()
                   if GT_WAVE_LAST_DELAY < left <= _PLAIN_WAVE_LAST)
    if (len(waves) == 3 and waves[0][0] == 0 and waves[1][0] == 1
            and waves[2][1] == waves[0][1] != waves[1][1]
            and all(events[t][1] in (0, GT_WAVE_NO_NOTE) for t, _w in waves)):
        return waves[0][1], waves[1][1], waves[2][0] - 1
    return None


def _spoken(events: Dict[int, tuple], before: int) -> Dict[int, tuple]:
    """`events` before frame `before`, without the rows that write the byte
    already in force and no other note."""
    out: Dict[int, tuple] = {}
    wave, off = None, False
    for t in sorted(events):
        left, right = events[t]
        if t >= before:
            break
        plain = right in (0, GT_WAVE_NO_NOTE)
        if t and left == wave and plain and not off:
            continue
        out[t] = (left, right)
        wave, off = left, not plain
    return out


def phase_one_call(blob: bytes, sid: SidFile, det: Detection,
                   log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with the vibrating notes and ties of the first lap started in the
    original's triangle phase, as many as the wavetable has rows for
    (module docstring). Unchanged where the clock or the counter is not read,
    or nothing fits."""
    read = _vp.read_subtune(blob, sid)
    if read is None or bytes(blob[:4]) != b"GTS5":
        return blob
    room = _vp.unroll_repeats(_vp.share_programs(blob), read[1])
    try:
        instr_at, tables_at, patt_at, pats = _layout(room)
    except ValueError:
        return blob
    trace: dict = {}
    notes = {n["place"]: n for n in _vp.note_phases(
        room, sid, det, slides=True, trace=trace, ties=True)}
    if not notes:
        return blob
    count = room[instr_at]
    recs_at = instr_at + 1
    recs = [bytes(room[recs_at + i * _RECORD_LEN:
                       recs_at + (i + 1) * _RECORD_LEN]) for i in range(count)]
    wtbl, ptbl, ftbl, stbl = _read_tables(room, tables_at, patt_at)
    events_of: Dict[int, Dict[int, tuple]] = {}
    for k in range(1, count + 1):
        prog = _program(wtbl, recs[k - 1][_WAVE_AT])
        if prog is not None and all(
                GT_WAVE_LAST_DELAY < left <= _PLAIN_WAVE_LAST
                for left, _right in prog[0].values()):
            events_of[k] = prog[0]
    # The stage belongs to the player's record, which the name says: a clone of
    # ours whose program is another (Sanxion's slide notes of record `22-30-04`,
    # held on `$43`) loads the counter all the same.
    stages = {recs[k - 1][_vp._NAME_AT:]: _stage(ev)
              for k, ev in events_of.items() if _stage(ev)}

    sub = read[1]
    pos = HEADER_LEN + 1
    orders: List[Tuple[int, bytes]] = []        # (first byte's place, bytes)
    for q in range(3 * (sub + 1)):
        n = room[pos]
        if q >= 3 * sub:
            orders.append((pos + 1, bytes(room[pos + 1:pos + n + 2])))
        pos += n + 2
    speeds = _vp._gw_tempo.find_song_speeds(sid, det)
    ours = _vp.our_row_starts(room, [o for _at, o in orders], pats,
                              speeds.frames_for(sub))
    if ours is None:
        return blob

    # Per voice: the rows of the lap, and its events (a note, a tie, a rest).
    lanes: List[List[dict]] = []
    for v, (_at, order) in enumerate(orders):
        lane = []
        cur = 0
        for i, p, repeat, _trans, rows in _uv._rows(order, pats, room):
            for play in range(repeat):
                for r in range(len(rows)):
                    at = pats[p][0] + r * 4
                    note, ins, cmd, data = room[at:at + 4]
                    cur = ins or cur
                    lane.append(dict(place=(3 * sub + v, i, play, r), note=note,
                                     ins=ins, cmd=cmd, data=data, cur=cur,
                                     repeat=repeat,
                                     pitched=GT_FIRST_NOTE <= note
                                     <= GT_LAST_NOTE))
        lanes.append(lane)

    segments: List[dict] = []
    for v, lane in enumerate(lanes):
        starts = [q for q, e in enumerate(lane)
                  if e["pitched"] or e["note"] == GT_KEYOFF]
        run = 0
        left = 0                                # frames the stage has left
        for q, end in zip(starts, starts[1:] + [len(lane)]):
            row = lane[q]
            k = row["cur"]
            life = ours[v][end] - ours[v][q]
            events = events_of.get(k)
            stage = stages.get(recs[k - 1][_vp._NAME_AT:]) if k else None
            tie = (row["pitched"] and row["cmd"] == CMD_TONEPORTA
                   and row["data"] == 0)
            if row["pitched"] and not tie:
                run += 1
                left = stage[2] if stage else 0
            if row["pitched"]:
                segments.append(dict(
                    v=v, q=q, end=end, k=k, tie=tie, run=(v, run), life=life,
                    events=events, stage=stage, left=left, row=row,
                    note=notes.get(row["place"])))
            if stage:
                left = max(0, left - (life - 1))

    parked = [_parked(order, pats, room) for _at, order in orders]

    def quiet(seg: dict) -> bool:
        """Whether nothing on the rows up to the next note moves the pitch or
        the wavetable pointer: a loop would starve it, or lose to it."""
        lane = lanes[seg["v"]]
        for e in lane[seg["q"] + 1:]:
            if e["pitched"]:
                return e["cmd"] != CMD_TONEPORTA or e["data"] == 0
            if e["cmd"] in _SLIDES + (_CMD_SETWAVE, CMD_SETWAVEPTR) or (
                    e["cmd"] == CMD_TONEPORTA and e["data"]):
                return False
        return parked[seg["v"]]

    def opening(seg: dict) -> Optional[Dict[int, tuple]]:
        """The waveform rows of the segment's program."""
        if not seg["events"] or 0 not in seg["events"]:
            return None
        if not seg["tie"]:
            return _spoken(seg["events"], seg["life"])
        own = seg["events"][0][0]
        out = {0: (own, 0)}
        if seg["stage"] and 2 * seg["left"] > seg["life"]:
            out[1] = (seg["stage"][1], 0)
        return out

    for seg in segments:
        note = seg["note"]
        rows = opening(seg)
        seg["still"] = (None if rows is None else
                        [rows[t] for t in sorted(rows) if t < 2] + [_STOP])
        seg["rows"] = None
        if (note is None or rows is None or not quiet(seg)
                or seg["row"]["repeat"] != 1
                or (not seg["tie"] and (seg["row"]["cmd"]
                                        or seg["row"]["data"])
                    and not (seg["row"]["cmd"] == CMD_SETTEMPO
                             and sid.name in TEMPO_ROW_VERIFIED))):
            continue
        bound, shift = note["bound"], note["shift"]
        if bound < 2 or not 0 <= shift < 8:
            continue
        # The offsets past the note's own end: the triangle goes on.
        offs = [0] + [note["offsets"][j] for j in range(1, note["life"])]
        # The calls our row starts after the player's fetch.
        late = (ours[seg["v"]][seg["q"]] - (note["frame"] - trace["frames"][0])
                if sid.name in OWN_START_VERIFIED else 0)
        offs = [0] + (offs[1 + late:] if late >= 0 else
                      [0] * -late + offs[1:])
        while len(offs) < max(rows) + 6 * bound and len(offs) > 2 * bound + 1:
            offs.append(offs[-2 * bound])
        seg["loop"] = (bound, shift)
        seg["rows"] = program_rows(rows, offs, bound, shift)
        # Swing a frame, in semitones: what a row of the table buys.
        seg["weight"] = seg["life"] * bound / (1 << shift)

    limit = _vp._MAX_RECORDS - getattr(det, "record_reserve", 0)
    lap = max(ours[v][-1] for v in range(3))
    built = None
    for tenth in range(10, 0, -1):
        # Every segment, or where the pattern copies do not fit the ones
        # before a cutoff, the lap taken back a tenth at a time.
        table = _Rows(list(wtbl), list(stbl))
        taken = _choose(
            [s for s in segments
             if ours[s["v"]][s["q"]] * 10 < lap * tenth or tenth == 10],
            segments, table)
        if not taken:
            return blob
        built = _spell(room, taken, segments, lanes, orders, pats, recs,
                       (table, ptbl, ftbl), limit, instr_at, patt_at)
        if built is not None:
            break
    if built is None:
        return blob
    out, clones, copies = built
    final, _gone = _vp.drop_unplayed_from(out, room)
    if log:
        frames = sum(segments[j]["life"] for j in taken)
        log(f"Phased vibrato..........: {len(taken)} of "
            f"{len(notes)} vibrating note(s) and tie(s), "
            f"{frames} of {sum(n['life'] for n in notes.values())} frames, "
            f"started in the original's phase at one call a frame by "
            f"{len(table.blocks)} program(s) on {len(table.loops)} loop(s) and "
            f"{clones} clone(s), {copies} pattern(s) copied, "
            f"wavetable {len(table.wtbl)}/{GT_MAX_TABLELEN} rows")
    return final


def _choose(offered: List[dict], segments: List[dict], table: _Rows
            ) -> Dict[int, int]:
    """`{segment number: its program's row}`: the programs taken into `table`,
    most swing mended a row first. A run's later ties need the program that
    sets their pitch and stops, whatever the table then holds, so the rows a
    program costs include theirs."""
    number = {id(s): j for j, s in enumerate(segments)}
    runs: Dict[tuple, List[dict]] = {}
    for s in segments:
        runs.setdefault(s["run"], []).append(s)

    def after(seg):
        """The stops the ties after `seg` want, or None where one has none."""
        rest = [s for s in runs[seg["run"]] if s["q"] > seg["q"]]
        if any(s["still"] is None for s in rest):
            return None
        return [s["still"] for s in rest]

    groups: Dict[tuple, List[dict]] = {}
    for s in offered:
        if s["rows"] is not None and after(s) is not None:
            groups.setdefault((s["loop"], tuple(s["rows"])), []).append(s)
    taken: Dict[int, int] = {}
    while groups:
        best = None
        for key, group in groups.items():
            loop, rows = key[0], list(key[1])
            stops = {tuple(r) for s in group for r in after(s)}
            cost = table.cost(rows, loop) + sum(
                table.cost(list(r), None) for r in stops)
            if len(table.wtbl) + cost > GT_MAX_TABLELEN:
                continue
            score = (sum(s["weight"] for s in group) / max(cost, 1), -cost,
                     -number[id(group[0])])
            if best is None or score > best[0]:
                best = (score, key, stops)
        if best is None:
            break
        _score, key, stops = best
        for r in sorted(stops, key=len, reverse=True):
            table.add(list(r), None)
        at = table.add(list(key[1]), key[0])
        for s in groups.pop(key):
            taken[number[id(s)]] = at
    return taken


def _parked(order: bytes, pats, room: bytes) -> bool:
    """Whether the orderlist entry the track restarts on and all after it start
    no note and move no pitch: the tune has ended there, and nothing is left to
    inherit a record or to be starved by a loop."""
    entries = _uv._rows(order, pats, room)
    entry = _vp._restart_entry(order, entries)
    return entry is not None and not any(
        GT_FIRST_NOTE <= note <= GT_LAST_NOTE
        or cmd in _SLIDES + (_CMD_SETWAVE, CMD_SETWAVEPTR, CMD_TONEPORTA)
        for _i, _p, _repeat, _trans, rows in entries[entry:]
        for note, _ins, cmd in rows)


def _spell(room: bytes, taken: Dict[int, int], segments: List[dict],
           lanes, orders, pats, recs: List[bytes], tables, limit: int,
           instr_at: int, patt_at: int) -> Optional[Tuple[bytes, int, int]]:
    """`(bytes, clones, pattern copies)`: the pointers on their rows, or on a
    copy of the record where the row's command is the tempo's; a run's
    ties from its first phased segment on as notes of a legato clone, and the
    record named again on the first note that would inherit one. None where the
    instruments or the patterns run out."""
    table, ptbl, ftbl = tables
    count = len(recs)
    number = {(s["v"], s["q"]): j for j, s in enumerate(segments)}
    # A legato clone by its record, a note's own program by `(record, row)`.
    clone_of: Dict[object, int] = {}
    rows_new: Dict[tuple, bytes] = {}           # place -> the row's four bytes
    for v, lane in enumerate(lanes):
        live, started = None, None              # a clone in force; the run
        for q, e in enumerate(lane):
            j = number.get((v, q))
            if j is None:
                if e["ins"]:
                    live = None
                continue
            seg = segments[j]
            k, new = seg["k"], None
            if seg["tie"] and (j in taken or started == seg["run"]):
                clone = clone_of.setdefault(k, count + 1 + len(clone_of))
                at = taken[j] if j in taken else table.add(seg["still"], None)
                new = (e["note"], clone, CMD_SETWAVEPTR, at)
                live, started = clone, seg["run"]
            else:
                if j in taken:
                    started = seg["run"]
                    if e["cmd"]:
                        live = clone_of.setdefault(
                            (k, taken[j]), count + 1 + len(clone_of))
                        rows_new[e["place"]] = bytes(
                            (e["note"], live, e["cmd"], e["data"]))
                        continue
                    new = (e["note"], e["ins"], CMD_SETWAVEPTR, taken[j])
                if e["ins"]:
                    live = None
                elif live is not None:
                    new = (new or (e["note"], 0, e["cmd"], e["data"]))
                    new = (new[0], k) + new[2:]
                    live = None
            if new is not None:
                rows_new[e["place"]] = bytes(new)
        over = _parked(orders[v][1], pats, room)
        last = max((s["q"] for s in segments if s["v"] == v), default=None)
        if over and number.get((v, last)) in taken:
            # The tune is over: its last loop stops with it, on the last row
            # that has its command column free.
            row = next((e for e in reversed(lane[last + 1:])
                        if e["repeat"] == 1
                        and not (e["ins"] or e["cmd"] or e["data"])), None)
            if row is not None:
                rows_new[row["place"]] = bytes(
                    (row["note"], 0, CMD_SETWAVEPTR, 0))
        if live is not None and not over:
            # The restart's first note must not inherit it.
            tail = orders[v][1]
            entry = _vp._restart_entry(tail, _uv._rows(tail, pats, room))
            first = None if entry is None else next(
                (e for e in lane if e["pitched"] and e["place"][1]
                 >= _uv._rows(tail, pats, room)[entry][0]), None)
            if first is None or not first["ins"]:
                return None
    if len(table.wtbl) > GT_MAX_TABLELEN or count + len(clone_of) > limit:
        return None

    by_entry: Dict[Tuple[int, int], Dict[int, bytes]] = {}
    for (ti, i, _play, r), raw in rows_new.items():
        by_entry.setdefault((ti, i), {})[r] = raw
    out = bytearray(room)
    copies: Dict[bytes, int] = {}
    where: List[Tuple[int, int]] = []           # orderlist byte -> its copy
    for (ti, i), changed in sorted(by_entry.items()):
        at = orders[ti % 3][0] + i
        start, nrows = pats[room[at]]
        body = bytearray(room[start:start + nrows * 4])
        for r, raw in changed.items():
            body[r * 4:r * 4 + 4] = raw
        raw_pat = bytes([nrows]) + bytes(body)
        where.append((at, copies.setdefault(raw_pat, len(copies))))
    # The copies take the slots of the patterns they leave unplayed first (an
    # orderlist byte from `$D0` up names no pattern).
    was = set(_vp.pattern_references(_vp._tracks_of(room)[1]))
    for at, _j in where:
        out[at] = _vp.GT_COMMAND_FLOOR
    free = sorted(was - set(_vp.pattern_references(
        _vp._tracks_of(bytes(out))[1])))
    slot = (free + list(range(len(pats), len(pats) + len(copies))))[
        :len(copies)]
    if len(pats) + max(0, len(copies) - len(free)) > MAX_PATTERNS:
        return None
    for at, j in where:
        out[at] = slot[j]
    bodies = [bytes(out[start - 1:start + n * 4]) for start, n in pats]
    for raw, j in copies.items():
        if slot[j] < len(bodies):
            bodies[slot[j]] = raw
        else:
            bodies.append(raw)

    res = bytearray(out[:instr_at])
    res.append(count + len(clone_of))
    for rec in recs:
        res += rec
    for k, _number in sorted(clone_of.items(), key=lambda kv: kv[1]):
        if isinstance(k, tuple):
            rec = bytearray(recs[k[0] - 1])
            rec[_WAVE_AT] = k[1]
            res += rec
            continue
        rec = bytearray(recs[k - 1])
        still = next(s["still"] for s in segments
                     if s["k"] == k and s["tie"] and s["still"])
        rec[_WAVE_AT] = table.add(still, None)
        rec[_PULSE_AT] = rec[_FILTER_AT] = 0
        rec[_VIB_AT] = rec[_VIBDELAY_AT] = 0
        rec[_FIRSTWAVE_AT] = 0
        rec[_GATETIMER_AT] |= _LEGATO
        res += rec
    if len(table.wtbl) > GT_MAX_TABLELEN:
        return None
    for tbl in (table.wtbl, ptbl, ftbl, table.stbl):
        res += bytes([len(tbl)])
        res += bytes(left for left, _right in tbl)
        res += bytes(right for _left, right in tbl)
    res.append(len(bodies))
    for raw in bodies:
        res += raw
    return bytes(res), len(clone_of), len(copies)

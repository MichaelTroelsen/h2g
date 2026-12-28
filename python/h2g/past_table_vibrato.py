"""The global-triangle vibrato of a note byte past the frequency table.

The global-triangle player (`detect._find_triangle_vibrato`) takes its
vibrato step from the table itself, unbounded: `(freq(n+1) - freq(n)) >>
(shift + 1)`, added `fold(counter & 7)` = 0,1,2,3,3,2,1,0 times to
`freq(n)` on every call that fetches no note (Crazy_Comets `$51B3`-`$5221`:
`LDA $5509 / AND #$07 / CMP #$04 / BCC / EOR #$07`, `SEC / LDA $5411,Y /
SBC $540F,Y`, `LSR / ROR / DEC shift / BPL`). The fetch call writes
`freq(n)` alone. For `n` past the table the two words are whatever follows
it, so the "semitone" is anything: Crazy_Comets' `$7F` reads `$2003` and
`$0000`, a step of `$37FF`, and the note sounds `$2003 $5802 $9001 $C800`,
all of it above the note. No speed-table vibrato spells that (the step is
16 bits, the swing one-sided and in phase with the player's global counter),
so the note's row points at a wavetable program of one `$F1`/`$F2`
portamento a call (`CMD_SETWAVEPTR`, which replaces the instrument's wave
pointer on the note's first call): the record's waveform on the note, one
step to where the original stands on the next call, then the eight-call
period as a loop.

**Only constant cells.** Both words must be bytes the tune never changes
while music plays: written by nothing (`patterns.past_table_notes`'
condition), or only by writers read as dormant (`patterns.
SFX_DORMANT_CELLS` for `freq(n)`, `NEXT_CELL` below for `freq(n+1)`). A
word that is running state (a stored waveform, `stored_wave`) is left as it
was.

**The phase** is the counter at the call that fetches the note's row. The
new-song call stores 0 in it (`LDA #$00 / STA counter`) and every later
call steps it, so at call `k` it holds `k`; rows are fetched at call
`gate + tick * frames`, `gate` being the speed gate's counter as the file
loads it. All four are read off the player (`row_clock`), and the pass
declines where any is missing, where there is an outer gate, or where the
conversion calls the player more than once a frame (one wavetable row is
then less than a frame).

**The end.** A wavetable program runs until a new note names another, so
where a keyoff or rest follows, the note's last row points at a second
program (`end_rows`): that row's own calls, then a portamento of nothing.
The original leaves the voice on the last level there.

A row is left alone, and counted, where its command column holds anything
but the vibrato command or nothing, where the instrument's program is more
than one held waveform, where the orderlist visits sharing the row disagree
about the program, where the next note ties into it (no new wave pointer to
end the loop), or where the wavetable has no run of rows left.
"""
from __future__ import annotations

from math import log2
from typing import Callable, Dict, List, Optional, Tuple

from .detect import TRIANGLE_VIBRATO_GATE
from .goatwriter.appending import _parse_song, _write_song
from .goatwriter.constants import CMD_VIBRATO, GT_MAX_TABLELEN
from .goatwriter.skydive import (GT_FREQ_TABLE, take_from_runs,
                                 triangle_counter)
from .goatwriter.tempo import find_song_speeds
from .past_table_wave import _duplicate_runs
from .patterns import (cell_writer_sites, command_floor, decode_entry,
                       past_table_notes, sfx_dormant_notes)
from .search import search_file
from .sidfile import SidFile
from .tracks import convert_tracks

# The writers of the word AFTER a dormant landing cell, keyed like
# `patterns.SFX_DORMANT_CELLS`: {name: {byte: (guard, writer addresses)}}.
# Crazy_Comets' `$7F` + 1 is `$550F`/`$5510`, `00 00` in the file; its two
# writers `$5541 STA $5510` and `$5546 STA $550F` sit in the SFX start
# `$5514`, whose one caller `$539E` is behind `$5396 BIT $550A / BPL / RTS`.
NEXT_CELL: Dict[str, Dict[int, Tuple[int, frozenset]]] = {
    "Crazy Comets": {
        0x7F: (0x550A, frozenset({0x5541, 0x5546})),
    },
}

_GATE = "CE ?? ?? 10 06 AD ?? ?? 8D ?? ??"     # DEC gate / BPL / LDA / STA
_WAVE_PORTAUP, _WAVE_PORTADOWN, _JUMP = 0xF1, 0xF2, 0xFF
_CMD_SETWAVEPTR, _CMD_TONEPORTA = 0x8, 0x3
_FIRST_NOTE, _LAST_NOTE = 0x60, 0xBC           # gcommon.h:48-49
_ORDER_REPEAT, _ORDER_TRANSPOSE = 0xD0, 0xE0
_END_PATTERN = 0xFF
_VIBRATO_PERIOD = 8


def _word(data: bytes, at: int) -> Optional[int]:
    if at < 0 or at + 1 >= len(data):
        return None
    return data[at] | (data[at + 1] << 8)


def drone_words(sid: SidFile, det) -> Dict[int, Tuple[int, int]]:
    """{note byte past the table: (freq(n), freq(n+1))} where both words
    hold one value for the whole of the music."""
    ft = det.freq_table
    if ft is None:
        return {}
    data = sid.data
    base = sid.to_offset(ft.addr)
    constant = {**past_table_notes(sid, det), **sfx_dormant_notes(sid, det)}
    out: Dict[int, Tuple[int, int]] = {}
    for n in constant:
        here, above = _word(data, base + 2 * n), _word(data, base + 2 * n + 2)
        if here is None or above is None:
            continue
        writers = cell_writer_sites(sid, ft.addr + 2 * n + 2)
        if writers:
            guard, recorded = NEXT_CELL.get(sid.name, {}).get(
                n, (None, frozenset()))
            g = -1 if guard is None else sid.to_offset(guard)
            if writers != recorded or not 0 <= g < len(data) \
                    or not data[g] & 0x80:
                continue
        out[n] = (here, above)
    return out


def row_clock(sid: SidFile, det) -> Optional[Tuple[int, Dict[int, int]]]:
    """(the call that fetches row 0, {subtune: calls a row}), or None.

    Reads the speed gate `DEC gate / BPL / LDA reload / STA gate` and its
    fetch test `LDA gate / CMP reload / BNE`, the gate cell's value in the
    file, and the counter's `INC` and new-song `LDA #$00 / STA`."""
    counter = triangle_counter(sid)
    speeds = find_song_speeds(sid, det)
    if counter is None or speeds is None or speeds.skip:
        return None
    data = sid.data
    lo_hi = bytes((counter & 0xFF, counter >> 8))
    if (data.find(b"\xEE" + lo_hi) < 0
            or data.find(b"\xA9\x00\x8D" + lo_hi) < 0):
        return None
    at = search_file(data, _GATE)
    if at < 0:
        return None
    gate = data[at + 1:at + 3]
    reload = data[at + 6:at + 8]
    if data[at + 9:at + 11] != gate \
            or (reload[0] | reload[1] << 8) != speeds.reload_addr:
        return None
    if data.find(b"\xAD" + gate + b"\xCD" + reload + b"\xD0", at) < 0:
        return None
    first = sid.to_offset(gate[0] | gate[1] << 8)
    if not 0 <= first < len(data):
        return None
    frames = {s: f for s, f in enumerate(speeds.frames) if f}
    return data[first], frames


def triangle_level(counter: int) -> int:
    c = counter & 7
    return c ^ 7 if c >= 4 else c


def drone_rows(wave: int, note_freq: int, here: int, step: int,
               phase: int) -> List[Tuple[int, int]]:
    """The program as (left, right) rows, `right` of a portamento row being
    the signed 16-bit move still to be given a speed-table entry and the
    last row's being the 0-based row the loop jumps back to.

    Call 0 is the note (`wave`, its own pitch); call k stands at `here +
    fold((phase + k) & 7) * step`, modulo 65536 as the player adds it."""
    def target(k: int) -> int:
        return (here + triangle_level(phase + k) * step) & 0xFFFF

    rows = [(wave, 0x00)]
    at = note_freq
    for k in range(1, 2 + _VIBRATO_PERIOD):
        move = (target(k) - at) & 0xFFFF
        if move > 0x8000:
            rows.append((_WAVE_PORTADOWN, 0x10000 - move))
        else:
            rows.append((_WAVE_PORTAUP, move))
        at = target(k)
    rows.append((_JUMP, 2))
    return rows


def end_rows(here: int, step: int, phase: int, ticks: int,
             frames: int) -> List[Tuple[int, int]]:
    """The program for the last row of a note of `ticks` rows: the calls from
    that row's fetch to the note's end, then a portamento of nothing, which
    keeps the loop and the instrument's own vibrato off whatever keyoff or
    rest follows, where the original leaves the voice on its last level.
    Encoded like `drone_rows`, and counted as it counts. Call 0 there is the
    PACKED player's call after the one that fetches the note's row (that one
    writes the waveform and envelope alone), so it fetches row `r` of the
    note at call `r * frames - 1`, and runs the program named there on the
    same call."""
    def target(k: int) -> int:
        return (here + triangle_level(phase + k) * step) & 0xFFFF

    first = (ticks - 1) * frames - 1
    rows: List[Tuple[int, int]] = []
    at = target(first - 1)
    for k in range(first, ticks * frames):
        move = (target(k) - at) & 0xFFFF
        if move > 0x8000:
            rows.append((_WAVE_PORTADOWN, 0x10000 - move))
        else:
            rows.append((_WAVE_PORTAUP, move))
        at = target(k)
    rows.append((_WAVE_PORTAUP, 0))
    rows.append((_JUMP, len(rows) - 1))
    return rows


def _original_drones(sid: SidFile, det, words, clock
                     ) -> Tuple[Dict[tuple, tuple], Dict[int, int]]:
    """({(subtune, voice, tick): (note byte, step, phase, ticks held)},
    {subtune: ticks walked}) for every note the original vibrates off the
    table, over twice its longest voice's first pass."""
    floor = command_floor(det.read_track_version, det.track_fd_transpose)
    tracks = convert_tracks(sid, det, lambda _m: None)
    first, frames = clock
    gate = det.triangle_gate or TRIANGLE_VIBRATO_GATE
    cache: Dict[int, list] = {}

    def events(entry: int) -> list:
        if entry not in cache:
            ev: list = []
            if decode_entry(sid, det, entry, slides=True,
                            status_bit6=det.status_bit6, event_log=ev) is None:
                ev = []
            cache[entry] = ev
        return cache[entry]

    out: Dict[tuple, tuple] = {}
    walked: Dict[int, int] = {}
    for g in range(len(tracks) // 3):
        if g not in frames:
            continue
        bodies, restarts, plain = [], [], True
        for v in range(3):
            track, body, at, restart = tracks[3 * g + v], [], [], None
            for i, b in enumerate(track):
                if b == 0xFF:
                    back = track[i + 1] if i + 1 < len(track) else 0
                    restart = sum(1 for j in at if j < back)
                    break
                if b >= floor:
                    plain = plain and b == 0xFE
                    break
                body.append(b)
                at.append(i)
            bodies.append(body)
            restarts.append(restart)
        if not plain or not all(bodies):
            continue
        lengths = [sum(w + 1 for p in b for (w, _r, _n) in events(p))
                   for b in bodies]
        if min(lengths) <= 0:
            continue
        horizon = walked[g] = 2 * max(lengths)
        for v in range(3):
            t, pos, guard = 0, 0, 0
            record = (det.initial_instruments[v]
                      if det.initial_instruments else None)
            while t < horizon and guard < 100_000:
                guard += 1
                if pos >= len(bodies[v]):
                    if restarts[v] is None or restarts[v] >= len(bodies[v]):
                        break
                    pos = restarts[v]
                for wait, rec, note in events(bodies[v][pos]):
                    if rec is not None:
                        record = rec
                    if note in words and record is not None and wait >= gate:
                        at = (det.instr_start + record * det.instr_stride
                              + det.triangle_vibrato)
                        shift = sid.data[at] if 0 <= at < len(sid.data) else 0
                        here, above = words[note]
                        step = ((above - here) & 0xFFFF) >> (shift + 1)
                        if shift and step:
                            phase = (first + t * frames[g]) & 7
                            out[(g, v, t)] = (note, step, phase, wait + 1)
                    t += wait + 1
                pos += 1
    return out, walked


def _visits(track: bytes, patterns, horizon: int):
    """(tick, pattern, byte offset of the row, transpose) for every row one
    orderlist plays before `horizon`, one row being one tick."""
    t, pos, trans, repeat, turns = 0, 0, 0, 1, 0
    while t < horizon and pos < len(track) and turns < 1000:
        b = track[pos]
        if b == 0xFF:
            turns += 1
            pos = track[pos + 1]
            continue
        if b >= _ORDER_TRANSPOSE:
            trans = b - 0xF0
        elif b >= _ORDER_REPEAT:
            repeat = (b & 0x0F) + 1
        elif b < len(patterns):
            pat = patterns[b]
            for _ in range(repeat):
                for k in range(0, len(pat), 4):
                    if pat[k] == _END_PATTERN:
                        break
                    yield t, b, k, trans
                    t += 1
            repeat = 1
        pos += 1


def _held_wave(wave: List[Tuple[int, int]], start: int) -> Optional[int]:
    """The one waveform the program at 1-based `start` holds at the note's
    own pitch, or None where it does anything else."""
    seen: set = set()
    held: set = set()
    while 0 < start <= len(wave) and start not in seen:
        seen.add(start)
        left, right = wave[start - 1]
        if left == _JUMP:
            if not right:
                break
            start = right
            continue
        if not 0x10 <= left < 0xE0 or right != 0x00:
            return None
        held.add(left)
        start += 1
    return held.pop() if len(held) == 1 else None


def _free(pattern, k: int) -> bool:
    """Whether the row at byte `k` can take a new command."""
    cmd, data = pattern[k + 2], pattern[k + 3]
    return cmd == CMD_VIBRATO or (cmd == 0 and not data)


def _speed_index(speed: list, value: int) -> Optional[int]:
    """1-based speed-table entry holding the 16-bit `value` (0: no move)."""
    if not value:
        return 0
    if value >= 0x8000:
        return None             # a high byte of $80 up is a calculated speed
    entry = (value >> 8, value & 0xFF)
    if entry not in speed:
        if len(speed) >= GT_MAX_TABLELEN:
            return None
        speed.append(entry)
    return speed.index(entry) + 1


def lay_past_table_vibrato(blob: bytes, sid: SidFile, det, multiplier: int,
                           log: Optional[Callable[[str], None]] = None
                           ) -> bytes:
    """`blob` with every row that sounds a constant past-table note's
    vibrato pointed at the wavetable program of that vibrato."""
    if det.triangle_vibrato is None or det.pattern_dialect != "classic":
        return blob
    words = drone_words(sid, det)
    if not words:
        return blob
    clock = row_clock(sid, det)
    if clock is None or multiplier != 1:
        if log:
            log("Past-table vibrato......: left alone: "
                + ("the row clock is not read" if clock is None
                   else f"{multiplier} play calls a frame"))
        return blob
    drones, walked = _original_drones(sid, det, words, clock)
    if not drones:
        return blob
    song = _parse_song(blob)
    wave, speed = song.tables[0], song.tables[3]
    visits: Dict[Tuple[int, int], set] = {}
    after_of: Dict[Tuple[int, int], set] = {}
    busy = tied = odd = 0
    for track_no, track in enumerate(song.tracks):
        g, v = divmod(track_no, 3)
        instr = 1
        rows = list(_visits(track, song.patterns, walked.get(g, 0)))
        keys: List[Optional[tuple]] = [None] * len(rows)
        for i, (t, p, k, trans) in enumerate(rows):
            note, ins, cmd, data = song.patterns[p][k:k + 4]
            if ins:
                instr = ins
            drone = drones.get((g, v, t))
            if drone is None or not _FIRST_NOTE <= note <= _LAST_NOTE:
                continue
            byte, step, phase, ticks = drone
            here = words[byte][0]
            gt = note - _FIRST_NOTE + trans
            held = (_held_wave(wave, song.instruments[instr - 1][2])
                    if 0 < instr <= len(song.instruments) else None)
            after = next((song.patterns[q][j:j + 4]
                          for _t, q, j, _tr in rows[i + 1:]
                          if _FIRST_NOTE <= song.patterns[q][j]
                          <= _LAST_NOTE), None)
            if not (0 <= gt < len(GT_FREQ_TABLE) and here
                    and abs(log2(GT_FREQ_TABLE[gt] / here)) < 1 / 12) \
                    or held is None:
                odd += 1
            elif not _free(song.patterns[p], k):
                busy += 1
            elif after is not None and after[2] == _CMD_TONEPORTA:
                tied += 1
            else:
                keys[i] = ("note", held, GT_FREQ_TABLE[gt], here, step, phase)
                # A keyoff or rest after the note keeps the wavetable
                # running: the note's last row ends the loop.
                end = i + ticks - 1
                if end < len(rows):
                    _t, q, j, _tr = rows[end]
                    if not _FIRST_NOTE <= song.patterns[q][j] <= _LAST_NOTE \
                            and _free(song.patterns[q], j):
                        keys[end] = ("end", here, step, phase, ticks,
                                     clock[1][g])
                        after_of.setdefault((q, j), set()).add((p, k))
        for (_t, p, k, _tr), key in zip(rows, keys):
            visits.setdefault((p, k), set()).add(key)
    # A row one visit sounds as a drone and another does not keeps its bytes.
    plans = {rk: next(iter(found)) for rk, found in visits.items()
             if len(found) == 1 and None not in found}
    plans = {rk: key for rk, key in plans.items()
             if key[0] == "note" or after_of[rk] <= set(plans)}
    shared = sum(1 for found in visits.values()
                 if len(found) > 1 and found - {None})
    runs, hole_detail = _duplicate_runs(song)
    starts: Dict[tuple, int] = {}
    noroom = 0
    # Ends sort after notes, so one never takes the room of a program.
    for key in sorted(set(plans.values()), key=lambda k: (k[0] == "end", k)):
        body = (drone_rows if key[0] == "note" else end_rows)(*key[1:])
        moves = []
        before = len(speed)
        for left, right in body:
            if left in (_WAVE_PORTAUP, _WAVE_PORTADOWN):
                right = _speed_index(speed, right)
            moves.append((left, right))
        at = None
        if all(r is not None for _l, r in moves):
            if len(wave) + len(moves) <= GT_MAX_TABLELEN:
                at = len(wave) + 1
            else:
                at = take_from_runs(runs, len(moves))
        if at is None:
            del speed[before:]
            noroom += 1
            continue
        loop = moves[-1][1]
        moves[-1] = (_JUMP, at + loop)
        if at > len(wave):
            wave.extend(moves)
        else:
            wave[at - 1:at - 1 + len(moves)] = moves
            for first, size, target in hole_detail:
                if first < at + len(moves) and at < first + size:
                    for ins in song.instruments:
                        if ins[2] == first:
                            ins[2] = target
        starts[key] = at
    pointed = ended = 0
    for (p, k), key in plans.items():
        if key in starts:
            song.patterns[p][k + 2] = _CMD_SETWAVEPTR
            song.patterns[p][k + 3] = starts[key]
            pointed += key[0] == "note"
            ended += key[0] == "end"
    if log:
        log(f"Past-table vibrato......: {pointed} note row(s) play "
            f"{sum(k[0] == 'note' for k in starts)} portamento program(s) "
            f"of the original's step off the table"
            + (f"; {ended} row(s) end one" if ended else "")
            + (f"; {shared} row(s) left (visits disagree)" if shared else "")
            + (f"; {busy} left (command column in use)" if busy else "")
            + (f"; {tied} left (tied into)" if tied else "")
            + (f"; {odd} visit(s) left (the row is not the plain note)"
               if odd else "")
            + (f"; {noroom} program(s) with no room" if noroom else ""))
    return _write_song(song) if starts else blob

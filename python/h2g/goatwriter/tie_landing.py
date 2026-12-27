"""The tie into another record that `tie_restart` left a tie.

`CMD_TONEPORTA 00` skips Goattracker's whole note init, and the classic
players run their instrument start on every landing (Chimera `$C2FF-$C330`:
waveform, both width bytes, AD, SR from the record the event names). So a tied
note that names another instrument than the voice is on plays the old one's
envelope, wave program and pulse until the next note that is struck.

`tie_restart` respells such a tie where the pattern is written, one spelling
for every place the pattern is played. A row whose restart is silent at one
place (the voice is on the record already) and heard at another keeps the tie
at both, and so does one on a row-locked arpeggio, whose block restarts on
every row by itself. Chimera's pattern 6 is entered on its own record at two
plays and behind the triangle lead's at a third: 571 frames of every pass, on
voice 1, with the lead's `$79`/`$80`, pulse and no octave.

Here on the finished song, where what a play lands on is known: the play gets
its own copy of the pattern, in which the row is a plain note on a legato
clone (gatetimer `$40`), so the gate stays open and everything else is the
record's own, as the player has it.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .constants import (CMD_TONEPORTA, FIRSTWAVE_TESTBIT, GATETIMER_LEGATO,
                        GT_FIRST_NOTE, GT_LAST_NOTE, GT_TEMPO_INSTRUMENT,
                        GT_WAVE_FIRST_CMD, GT_WAVE_LAST_DELAY)

_AD, _SR, _WAVE, _GATETIMER, _FIRSTWAVE = 0, 1, 2, 7, 8


def _legato_firstwave(record, wavetable) -> Optional[int]:
    """The firstwave of a landing that must not close the gate: 0 ("no
    change") where the wave program opens on a waveform of its own, the
    record's where that has the gate and no test bit; None where neither."""
    start = record[_WAVE]
    if 0 < start <= len(wavetable) and (
            GT_WAVE_LAST_DELAY < wavetable[start - 1][0] < GT_WAVE_FIRST_CMD):
        return 0
    first = record[_FIRSTWAVE]
    return first if first & 0x01 and first != FIRSTWAVE_TESTBIT else None


def strike_landings(blob: bytes, log=None) -> bytes:
    """`blob` with every tie that names an instrument of another envelope than
    the voice's written as a note on a legato clone, at the plays where it
    does."""
    from ..patterns import (GT_END_PATTERN, GT_ORDER_RESTART, GT_REPEAT,
                            GT_TRANSPOSE_DOWN, MAX_PATTERNS)
    from .pulse import pattern_rows
    from .pulse_resync import _rs_read
    song = _rs_read(blob)
    if song is None:
        return blob
    records = song.records
    rows = [pattern_rows(p) for p in song.patterns]

    def land(pattern: int, live: int) -> Tuple[Tuple[int, ...], int]:
        """(the rows of a play that land on another envelope, the instrument
        the voice is left on) of a voice that comes to it on `live`."""
        out = []
        for r, (note, instr, command, data) in enumerate(rows[pattern]):
            if not GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                continue
            if command != CMD_TONEPORTA:
                live = instr or live
            elif (not data and instr and live and instr != live
                  and instr <= len(records) >= live
                  and records[instr - 1][:_SR + 1]
                  != records[live - 1][:_SR + 1]):
                out.append(r)
                live = instr
        return tuple(out), live

    clones: Dict[int, int] = {}
    copies: Dict[Tuple[int, tuple], int] = {}
    struck = plays = 0
    for ti, track in enumerate(song.tracks):
        order = list(track)
        end = order.index(GT_ORDER_RESTART)
        back = order[end + 1] if end + 1 < len(order) else 0
        lands: Dict[int, set] = {}
        live, at = 0, 0
        for start in (0, back if back < end else end):
            times = 1
            for i in range(start, end):
                if order[i] >= GT_TRANSPOSE_DOWN:
                    continue
                if order[i] >= GT_REPEAT:
                    times = order[i] - GT_REPEAT + 1
                    continue
                if order[i] >= len(rows):
                    continue
                for _ in range(times):
                    got, live = land(order[i], live)
                    lands.setdefault(i, set()).add(got)
                times = 1
        for i, found in lands.items():
            if len(found) != 1 or not (hit := next(iter(found))):
                continue                # nothing, or not at each of its plays
            source = order[i]
            if (source, hit) not in copies:
                names = {rows[source][r][1] for r in hit}
                first = {n: _legato_firstwave(records[n - 1], song.tables[0])
                         for n in names}
                fresh = [n for n in sorted(names) if n not in clones]
                if (None in first.values()
                        or len(song.patterns) >= MAX_PATTERNS
                        or len(records) + len(fresh) >= GT_TEMPO_INSTRUMENT):
                    continue
                for n in fresh:
                    clone = bytearray(records[n - 1])
                    clone[_GATETIMER] |= GATETIMER_LEGATO
                    clone[_FIRSTWAVE] = first[n]
                    records.append(clone)
                    clones[n] = len(records)
                body: List[int] = []
                for r, row in enumerate(rows[source]):
                    body += ([row[0], clones[row[1]], 0, 0] if r in hit
                             else list(row))
                copies[source, hit] = len(song.patterns)
                song.patterns.append(body + [GT_END_PATTERN, 0, 0, 0])
            order[i] = copies[source, hit]
            plays, struck = plays + 1, struck + len(hit)
        song.tracks[ti] = bytes(order)
    if not struck:
        if log:
            log("Tie landing.............: no tie into another envelope that "
                "can be written; not laid")
        return blob
    if log:
        log(f"Tie landing.............: {struck} tie(s) at {plays} play(s) "
            f"strike the record they name, {len(copies)} pattern cop(ies), "
            f"{len(clones)} legato clone(s)")
    return song.blob()

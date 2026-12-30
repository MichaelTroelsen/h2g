"""Instant ties of the digi dialect as notes on legato records, behind the
vibrato phase pass (`vibrato_phase.phase_classic_vibrato`).

`CMD_TONEPORTA 00` on a note row is how a tie is written. Two things of it are
not the original's, both read off Pygmies_Revenge (C:/t/pygmies-revenge-catch-
up-loses-voice-1-reversals, historical):

* the original's update stands still on the frame a tie is fetched on -- its
  pulse with it -- where a packed toneporta row runs a full call of pulse
  (player.s `mt_nonewnoteinit` falls into `mt_waveexec`), one step of the sweep
  too many at every tie;
* a note whose swing is a wavetable cycle has to be stopped on the row BEFORE
  the tie (`STOP_AT_FETCH`), because the cycle's commands starve the tie's own
  effect, and stands still for that whole row and the frame behind it.

A note row on a legato record -- first-frame waveform 0, no pulse or filter
start, gate timer bit $40, the envelope the voice already has -- restarts
nothing but the wavetable, on a program that writes the note's pitch on the
call the toneporta would and ends. Its fetch call runs neither table, so the
pulse stands still as the original's does, and the cycle runs up to it.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Set, Tuple

from .goatwriter.constants import (CMD_SETTEMPO, CMD_SETWAVEPTR,
                                   CMD_TONEPORTA, GATETIMER_LEGATO,
                                   GT_FIRST_NOTE, GT_LAST_NOTE,
                                   GT_MAX_TABLELEN, GT_WAVE_JUMP,
                                   GT_WAVE_LAST_DELAY)
from .vibrato_hold import _RECORD_LEN, _read_tables

# By PSID title (module docstring).
LEGATO_TIES = True
LEGATO_TIES_VERIFIED = frozenset({"Pygmies Revenge"})
# The note's pitch with no waveform of its own (a delay of 0), and the end.
TIE_PROGRAM = [(0, 0), (0xFF, 0)]
_AD, _SR, _WAVE, _PULSE, _FILTER, _GATETIMER, _FIRSTWAVE = 0, 1, 2, 3, 4, 7, 8
_FIRST_WAVE_COMMAND = 0xF0
_SET_AD, _SET_SR = 5, 6                         # gcommon.h
_MAX_RECORDS = 62


def _is_note(byte: int) -> bool:
    return GT_FIRST_NOTE <= byte <= GT_LAST_NOTE


def _plays(track: List[int]) -> List[int]:
    """The patterns one orderlist plays, a second lap from its restart
    behind the first."""
    laps, at, end = [], 0, track.index(0xFF) if 0xFF in track else len(track)
    for start in (0, track[end + 1] if end + 1 < len(track) else 0):
        at, repeat = start, 1
        while at < end:
            byte = track[at]
            at += 1
            if byte < 0xD0:
                laps += [byte] * repeat
                repeat = 1
            elif byte < 0xE0:
                repeat = byte - 0xD0 + 1
    return laps


def _last_wave_call(wave: List[Tuple[int, int]], at: int) -> Optional[int]:
    """The call on which the program at row `at` (1-based) last writes a
    waveform, -1 where it writes none, None where it goes on writing them."""
    call, last, seen, waves = 0, -1, {}, []
    while 1 <= at <= len(wave):
        left, right = wave[at - 1]
        if left == GT_WAVE_JUMP:
            if at in seen:
                return last
            seen[at] = len(waves)
            at = right
            continue
        if at in seen:
            return None if len(waves) > seen[at] else last
        seen[at] = len(waves)
        if left <= GT_WAVE_LAST_DELAY:
            call += left
        elif left < _FIRST_WAVE_COMMAND:
            last = call
            waves.append(at)
        call += 1
        at += 1
    return last


def legato_ties(blob: bytes, tracks: List[List[int]], instr_at: int,
                tables_at: int, patt_at: int, pats: List[Tuple[int, int]],
                log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with every instant tie whose voice holds one record and one
    envelope wherever its pattern is played respelled on a legato copy of the
    record the row plays, and the stop on the row before it taken out. A tie
    met while the note's program still has a waveform to write keeps its
    spelling: the legato record would end the program there."""
    count = blob[instr_at]
    recs = [bytes(blob[instr_at + 1 + k * _RECORD_LEN:
                       instr_at + 1 + (k + 1) * _RECORD_LEN])
            for k in range(count)]
    tables = _read_tables(blob, tables_at, patt_at)
    wave = tables[0]
    # The shortest row the song sets, in calls.
    tempo = min((blob[start + 4 * r + 3] & 0x7F
                 for start, nrows in pats for r in range(nrows)
                 if blob[start + 4 * r + 2] == CMD_SETTEMPO
                 and blob[start + 4 * r + 3] & 0x7F > 2), default=6)

    def ends(ptr: int, row: int) -> Optional[int]:
        """The first row on whose first call the program started at `ptr` on
        `row` has written its last waveform."""
        last = _last_wave_call(wave, ptr)
        return None if last is None else row + (last + 1) // tempo + 1

    held: Dict[Tuple[int, int], Set[tuple]] = {}
    for track in tracks:
        live, env, row, quiet = 0, None, 0, 0
        for p in _plays(track):
            start, nrows = pats[p]
            for r in range(nrows):
                note, instr, cmd, data = blob[start + 4 * r:start + 4 * r + 4]
                if note == 0xFF:
                    break
                live = instr or live
                if _is_note(note):
                    if cmd == CMD_TONEPORTA:
                        if data == 0:
                            held.setdefault((p, r), set()).add(
                                (live, env if quiet is not None
                                 and row >= quiet else None))
                    elif 1 <= live <= count:
                        env = recs[live - 1][_AD], recs[live - 1][_SR]
                        quiet = ends(recs[live - 1][_WAVE], row)
                if cmd == CMD_SETWAVEPTR:
                    quiet = ends(data, row)
                if cmd in (_SET_AD, _SET_SR):
                    env = None                  # no record's envelope
                row += 1
    clones: Dict[tuple, int] = {}
    out = bytearray(blob)
    kept = done = 0
    for (p, r), ways in sorted(held.items()):
        start, nrows = pats[p]
        at = start + 4 * r
        (live, env), after = next(iter(ways)), at + 4
        if (len(ways) > 1 or env is None or not 1 <= live <= count
                or r + 1 >= nrows or blob[after] == 0xFF
                or ((live, env) not in clones
                    and count + len(clones) >= _MAX_RECORDS)):
            kept += 1
            continue
        out[at + 1] = clones.setdefault((live, env), count + 1 + len(clones))
        out[at + 2] = out[at + 3] = 0
        if not out[after + 1]:
            out[after + 1] = live               # the column latches
        if (r and blob[at - 2] == CMD_SETWAVEPTR and blob[at - 1] == 0
                and not _is_note(blob[at - 4])):
            out[at - 2] = 0
        done += 1
    program = next((i + 1 for i in range(len(wave) - 1)
                    if wave[i:i + 2] == TIE_PROGRAM), len(wave) + 1)
    if program > len(wave):
        wave += TIE_PROGRAM
    if not clones or len(wave) > GT_MAX_TABLELEN:
        return blob
    res = bytearray(out[:instr_at])
    res.append(count + len(clones))
    res += out[instr_at + 1:tables_at]
    for (live, env), _number in clones.items():
        rec = bytearray(recs[live - 1])
        rec[_AD], rec[_SR] = env
        rec[_WAVE] = program
        rec[_PULSE] = rec[_FILTER] = rec[_FIRSTWAVE] = 0
        rec[_GATETIMER] |= GATETIMER_LEGATO
        res += rec
    for table in tables:
        res += bytes([len(table)]) + bytes(a for a, _b in table) + bytes(
            b for _a, b in table)
    res += out[patt_at:]
    if log:
        log(f"Legato tie..............: {done} tie row(s) on {len(clones)} "
            f"legato record(s) behind the phased vibrato"
            + (f", {kept} kept CMD_TONEPORTA" if kept else ""))
    return bytes(res)

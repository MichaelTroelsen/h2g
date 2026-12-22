"""The classic vibrato's step in absolute speeds, one per pitch
(`convert(vibrato_exact_speed=)`, off by default).

The instrument's own entry (`vibrato._classic_vibrato_entry`) is note-relative:
the semitone at the sounding note shifted right by a whole number, once a call.
The player moves `u = semitone >> shift` on each frame it runs. That is
`u / multiplier` a call, which only a power-of-two multiplier says as a shift.
Kentilla (-S10) wants 1/10 of `u` and gets 1/8: either the swing is 1.375 of the
original's or, with `CLASSIC_DEPTH_CMP_TRIM` taking the swing back, the period
is 0.8 of it and the voice travels that much further.

A speed entry with a plain left byte (`< $80`) is an absolute speed, which says
the fraction as closely as an integer can, but for one pitch. So it goes on the
rows: `CMD_VIBRATO nn` on every free row of the note, its own included where the
player's vibrato has no delay. A `4xy` changes the parameter and leaves the
oscillator's phase alone (player.s `mt_tick0_34`; the portamentos are what
clear it). On the note's row it replaces the instrument's entry before the
first swing: at the wrong speed that swing puts the whole note off centre,
because Goattracker adds steps where the player places the pitch.

The half-period is the instrument entry's (the bound, the outer gate's stretch
and the packed player's tick 0 included). The speed is the integer nearest the
player's step a call; the half-period is then taken from the speed, so the
swing is right to a call and the integer's rounding goes to the period.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Dict, List, Optional, Tuple

from ..detect import (Detection, VIBRATO_BOUND_MASK, VIBRATO_BOUND_SHIFT,
                      VIBRATO_SHIFT_MASK)
from ..sidfile import SidFile
from .constants import (CMD_SETWAVEPTR, CMD_VIBRATO, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_MAX_TABLELEN, PACKED_PATTERN_LIMIT,
                        VIBRATO_CMP_BIAS)
from .note_passes import _player_interval
from .pre_note_hr import program_calls
from .pulse import packed_pattern_size, pattern_rows
from .rise_stair import _played_rows
from .vibrato import _classic_vibrato_entry


def exact_speed(interval: int, byte: int, calls: int,
                gate_skip: Optional[int] = None,
                extra: int = 0) -> Optional[Tuple[int, int]]:
    """Speed-table entry `(cmp, speed)` for a record's vibrato `byte` on a note
    whose semitone below is `interval`, at a half-period of `calls` calls; None
    where the speed rounds to nothing or the entry cannot hold it.

    The player takes `bound` steps in a half-period that an outer gate of
    reload `gate_skip` stretches by `(O + 1) / O`. Ours moves on through the
    skipped frame at the same slope, so its swing carries that factor.
    """
    bound = (byte & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT
    if not bound or not calls:
        return None
    step = interval >> ((byte & VIBRATO_SHIFT_MASK) + extra)
    swing = bound * step
    if gate_skip:
        swing = swing * (gate_skip + 1) / gate_skip
    speed = round(swing / calls)
    if not 0 < speed <= 0xFF:
        return None
    cmp_value = round(swing / speed) - VIBRATO_CMP_BIAS
    if not 0 <= cmp_value < 0x80:
        return None
    return cmp_value, speed


def _vibrato_first_row(det: Detection, records: List[int], multiplier: int,
                       row_calls: int) -> int:
    """The first row of a note the player's vibrato runs on: 0, or past the
    frames a counter gate keeps it still (`detect.VibratoGate`)."""
    vg = det.vibrato_gate
    if vg is None or vg.form != "counter":
        return 0
    gate = max((vg.gate_for(r) or 0 for r in records), default=0)
    return -(-gate * multiplier // max(1, row_calls)) or 1


def exact_speed_pass(sid: SidFile, det: Detection, tracks: List[List[int]],
                     patterns: List[List[int]], vib_ptrs: dict,
                     vib_of: Dict[int, int], wave_ptr_of: Dict[int, int],
                     wave_entries: List[tuple], table: List[tuple],
                     multiplier: int, row_calls: int,
                     gate_skip: Optional[int], log=None) -> int:
    """Write the entries over `patterns` (in place, rows with a free command
    column only) and `table`; returns the rows written.

    `vib_ptrs` is `{record: (speed index, vibdelay)}`, `vib_of` each
    instrument's index in the finished file, clones included. A row two plays
    put at different pitches takes the pitch most plays ask for; one that some
    play needs left to its instrument stays free.

    Only while the wavetable program is one that stops, the instrument's or
    the one a `CMD_SETWAVEPTR` put in its place: one that loops (an arpeggio)
    keeps writing its notes, and the player's arpeggio overwrites its vibrato
    the same way.
    """
    if det.vibrato_offset is None or not vib_ptrs:
        return 0
    mult = max(1, multiplier)
    records = defaultdict(list)
    for record, (index, _delay) in vib_ptrs.items():
        if index:
            records[index].append(record)
    facts = {}
    for index, recs in records.items():
        found = {sid.data[at] for at in
                 (det.instr_start + r * det.instr_stride + det.vibrato_offset
                  for r in recs) if 0 <= at < len(sid.data)}
        if len(found) != 1:
            continue
        byte = found.pop()
        entry = _classic_vibrato_entry(byte, mult, row_calls,
                                       gate_skip=gate_skip,
                                       dwell=det.vibrato_dwell)
        if entry is not None:
            facts[index] = (
                byte, (entry[0] & 0x7F) + VIBRATO_CMP_BIAS,
                _vibrato_first_row(det, recs, mult, row_calls))
    if not facts:
        return 0
    wants: Dict[Tuple[int, int], Counter] = defaultdict(Counter)
    for track in tracks:
        # `named` is the last instrument a row named; a hold row's naming
        # loads nothing until the next note, which is when it is `current`
        named = current = note = wave = age = 0
        for _v, _pos, p, r, transpose in _played_rows(track, len(patterns),
                                                      patterns):
            cell, instr, cmd, data = patterns[p][4 * r:4 * r + 4]
            named = instr or named
            age += 1
            if GT_FIRST_NOTE <= cell <= GT_LAST_NOTE:
                note, age = cell + transpose - GT_FIRST_NOTE, 0
                current = named
                wave = wave_ptr_of.get(current, 0)
            if cmd == CMD_SETWAVEPTR:
                wave = data
            if cmd:
                continue
            fact = facts.get(vib_of.get(current, 0))
            got = None
            if (fact is not None and age >= fact[2]
                    and program_calls(wave_entries, wave) is not None):
                pair = _player_interval(sid, det, note)
                if pair is not None:
                    got = exact_speed(pair[0] << 8 | pair[1], fact[0], fact[1],
                                      gate_skip, det.vibrato_shift_extra)
            wants[p, r][got] += 1
    split = shared = full = over = written = 0
    by_pattern: Dict[int, dict] = defaultdict(dict)
    for (p, r), votes in wants.items():
        if None in votes:
            shared += len(votes) > 1
            continue
        split += len(votes) > 1
        by_pattern[p][r] = votes.most_common(1)[0][0]
    used = set()
    for p, rows in by_pattern.items():
        trial = list(patterns[p])
        grown = list(table)
        taken = []
        for r, got in rows.items():
            if got not in grown:
                if len(grown) >= GT_MAX_TABLELEN:
                    full += 1
                    continue
                grown.append(got)
            taken.append(got)
            trial[4 * r + 2:4 * r + 4] = [CMD_VIBRATO, grown.index(got) + 1]
        if packed_pattern_size(pattern_rows(trial)) > PACKED_PATTERN_LIMIT:
            over += 1
            continue
        patterns[p] = trial
        table[:] = grown
        used.update(taken)
        written += len(taken)
    if log and (written or full or over):
        log(f"Exact vibrato speed.....: CMD_VIBRATO on {written} row(s), "
            f"{len(used)} speed entry(ies)"
            + (f", {split} row(s) played at two pitches take the commoner"
               if split else "")
            + (f", {shared} left to the instrument for another play"
               if shared else "")
            + (f", {full} with the speed table full" if full else "")
            + (f", {over} pattern(s) over the packed size" if over else ""))
    return written

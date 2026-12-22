"""A note row that opens a slide keeps the calls after its onset frame.

The player's slide is the one effect an event's fetch frame skips: the fetch
leaves through `JMP $831F` past the per-frame effects (Battle_of_Britain
`$8034`/`$8054`/`$8114`), so the slide's add at `$8249` runs on every frame of
the event but its first. Voice 1 frame 648 (the original): the note's
frequency `01F0` on the fetch frame, `0200` on the next, `+8` a frame from
there.

A Goattracker note row is a frame short and then some. Its tick 0 plays the
note and goes to `NEXTCHN` (gplay.c:403-406), the next row's tick 0 runs no
slide under `optimizerealtime`, which leaves `row_calls - 1` calls to slide on
-- and the record's wavetable then takes them. The plain program `wave,
wave(hold), tail, stop` writes the frequency on three consecutive calls (a
relative note of 0 is `cptr->freq = freqtbl[note]`, then `goto PULSEEXEC` past
the tick-N effects: gplay.c:706-723). At 4-call rows that is ALL THREE slide
calls: the note row delivers nothing and the whole slide runs one frame
behind, a steady -8 units on Battle_of_Britain voice 1 from frame 648.

The original's skipped frame is the frame its note SOUNDS in -- ours is the
frame of the note's first wavetable call (call 1, the onset: `call_phase.
ONSET_CALL`), which sits at call `p` of its `multiplier` calls
(`call_phase.onset_position`). So the calls to hold the slide off are the
`multiplier - p` of the onset frame (the wavetable's own writes already do),
and the slide runs on the rest of the row: `row_calls - 1 - (multiplier - p)`
calls. Past the onset frame the later writes only restate the note, so
`WAVE_NOTE_KEEP` (`$80`: leave the frequency alone) is the same pitch where no
effect has moved it and lets the slide run where one has. The row's
speed-table entry spends what the original delivers over the row (the step of
every frame but the fetch's) on the calls it keeps:

    step per frame   = exact * multiplier * (row_calls - 1) / row_calls
    note row's total = step * (frames - 1),  frames = row_calls / multiplier
    its entry        = total / calls kept

(`exact` is `patterns.SpeedTable.exact`, the unrounded per-call step the table
was built from.) Everything is read off the player (the fetch skip) and the
packed player's loop (one tick-0 call, one note write); nothing is tuned.

Only a record played on a slide NOTE row is touched, and only where its
program is the plain one (every entry a waveform or a delay writing a relative
note 0, ending in a stop) and no instrument sharing the block runs a vibrato
or a tone portamento, which the freed calls would let through. Anything else
keeps its bytes.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from .constants import (GT_FIRST_NOTE, GT_LAST_NOTE, WAVE_MAX_DELAY,
                        WAVE_NOTE_KEEP)
from .note_passes import _entry_instruments
from .primitives import _speed_index

CMD_PORTAUP, CMD_PORTADOWN = 1, 2           # gcommon.h:5-6
CMD_TONEPORTA, CMD_VIBRATO = 3, 4
# The commands that act on tick N and would run on a call a note entry no
# longer takes (gplay.c:726-806): a slide is the one wanted.
_TICK_N_EFFECTS = frozenset({CMD_TONEPORTA, CMD_VIBRATO})

# Test seam: False leaves every note row and every wavetable as it was
# (tests/test_note_row_slide.py short-circuits the pass with it).
ENABLED = True


def call_slots(wave_entries: list, start: int, calls: int) -> Optional[list]:
    """The program at 1-based `start`, call by call: `[(entry, writes), ...]`
    for calls 1..`calls` after a note's tick 0 (`(None, False)` once the
    program has stopped), where `writes` is whether that call sets the
    frequency and so skips the tick-N effects. None where the program is not
    the plain one: waveform entries (`$10-$EF`) and delays (`$01-$0F`, `left +
    1` calls with the note code on the last: gplay.c:697-717), the right side
    a relative note 0 or `WAVE_NOTE_KEEP`, ended by a stop (`$FF` to row 0)."""
    if not 0 < start <= len(wave_entries):
        return None
    slots: list = []
    pos = start - 1
    while len(slots) < calls:
        if pos >= len(wave_entries):
            return None
        left, right = wave_entries[pos]
        if left == 0xFF:
            if right != 0:
                return None
            break
        if right not in (0, WAVE_NOTE_KEEP):
            return None
        if 0 < left <= WAVE_MAX_DELAY:
            slots += [(pos, False)] * left + [(pos, right == 0)]
        elif 0x10 <= left < 0xF0:
            slots.append((pos, right == 0))
        else:
            return None
        pos += 1
    slots += [(None, False)] * (calls - len(slots))
    return slots[:calls]


def note_row_commands(patterns: list, tracks: list) -> dict:
    """`{instrument: {command, ...}}` over every note row, the instrument being
    the one held on that row; `None` is a row whose instrument is unsettled."""
    entry = _entry_instruments(tracks, patterns) if tracks else {}
    out: dict = {}
    for pn, rows in enumerate(patterns):
        held = entry.get(pn, set())
        live = next(iter(held)) if len(held) == 1 else None
        for r in range(len(rows) // 4):
            k = r * 4
            if rows[k] == 0xFF:
                break
            if rows[k + 1]:
                live = rows[k + 1]
            if GT_FIRST_NOTE <= rows[k] <= GT_LAST_NOTE:
                out.setdefault(live, set()).add(rows[k + 2])
    return out


def slide_note_rows(patterns: list, tracks: list, table_len: int,
                    exact_len: int) -> dict:
    """`{instrument: [(pattern, row), ...]}` of note rows whose command column
    opens a slide at a known speed-table entry, the instrument being the one
    the channel holds on that row (`instr 00` keeps: gplay.c:914). A row whose
    pattern is entered holding two different instruments is left out."""
    entry = _entry_instruments(tracks, patterns) if tracks else {}
    out: dict = {}
    for pn, rows in enumerate(patterns):
        held = entry.get(pn, set())
        live = next(iter(held)) if len(held) == 1 else None
        for r in range(len(rows) // 4):
            k = r * 4
            b = rows[k]
            if b == 0xFF:
                break
            if rows[k + 1]:
                live = rows[k + 1]
            if (GT_FIRST_NOTE <= b <= GT_LAST_NOTE and live
                    and rows[k + 2] in (CMD_PORTAUP, CMD_PORTADOWN)
                    and 0 < rows[k + 3] <= min(table_len, exact_len)):
                out.setdefault(live, []).append((pn, r))
    return out


def note_row_slide_pass(patterns: list, tracks: list, wave_entries: list,
                       wave_starts: list, table: list, exact: Optional[list],
                       multiplier: int, row_calls: int,
                       onset_position: Optional[int],
                       vib_instruments: frozenset = frozenset(),
                       log=None) -> Tuple[list, list, int]:
    """Returns `(patterns, wave_entries, rows)`: the finished program with the
    later writes of every plain record that a slide note row plays turned to
    `WAVE_NOTE_KEEP`, and each such row's entry set to what the calls it
    keeps spend (module docstring). Both lists are copied, not edited.
    `onset_position` is `call_phase.onset_position()`; None leaves it all."""
    m = max(1, multiplier)
    if (not ENABLED or not exact or onset_position is None or row_calls < 3
            or row_calls % m or row_calls // m < 2):
        return patterns, wave_entries, 0
    frames = row_calls // m
    sites = slide_note_rows(patterns, tracks, len(table), len(exact))
    if not sites:
        return patterns, wave_entries, 0
    slide_calls = row_calls - 1
    held_calls = m - onset_position             # calls 1..held_calls: no slide
    kept = slide_calls - held_calls
    if kept <= 0:
        return patterns, wave_entries, 0
    new_entries = list(wave_entries)
    commands = note_row_commands(patterns, tracks)
    users: dict = {}
    for g, start in enumerate(wave_starts, 1):
        if start:
            users.setdefault(start, []).append(g)

    def restates_safely(start: int) -> bool:
        """Every instrument sharing the block plays it on rows whose only
        tick-N effect is a slide, and has no vibrato of its own: a note
        entry that stops restating the pitch lets a vibrato run on the calls
        it was held off."""
        for other in users.get(start, ()):
            if other in vib_instruments:
                return False
            if commands.get(other, set()) & _TICK_N_EFFECTS:
                return False
        return True

    chosen: set = set()
    for g in sorted(sites):
        if not 0 < g <= len(wave_starts) or not wave_starts[g - 1]:
            continue
        start = wave_starts[g - 1]
        slots = call_slots(new_entries, start, slide_calls)
        # The onset frame's calls must be writes (they hold the slide off).
        if slots is None or not all(w for _p, w in slots[:held_calls]):
            continue
        later = sorted({pos for pos, w in slots[held_calls:] if w})
        if later and not restates_safely(start):
            continue
        for pos in later:
            new_entries[pos] = (new_entries[pos][0], WAVE_NOTE_KEEP)
        chosen.add(g)
    if not chosen:
        return patterns, wave_entries, 0
    new_patterns = [list(p) for p in patterns]
    edited = 0
    for g in sorted(chosen):
        for pn, r in sites[g]:
            k = r * 4
            e = exact[new_patterns[pn][k + 3] - 1]
            step = e * m * (row_calls - 1) / row_calls
            total = step * (frames - 1)
            v = max(1, min(0x7FFF, int(total / kept + 0.5)))
            i = _speed_index(table, ((v >> 8) & 0xFF, v & 0xFF))
            if i:
                new_patterns[pn][k + 3] = i
                edited += 1
    if log is not None and edited:
        log(f"Note-row slide..........: {edited} note row(s) of "
            f"{len(chosen)} record(s) slide on the {kept} call(s) after "
            "the onset frame")
    return new_patterns, new_entries, edited

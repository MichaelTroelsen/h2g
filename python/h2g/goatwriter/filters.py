"""Filter steps, ILV filter routing and classic clearing (split out of goatwriter.py, text moved unchanged)."""
from __future__ import annotations

from collections import (Counter)
from dataclasses import (dataclass)
from typing import (List, Optional)

from ..detect import (Detection, FILTER_ENABLE_BIT,
                      find_sfx_drum_bandpass, find_sfx_drum_shadow_spike)
from ..sidfile import (SidFile)
from .constants import (CMD_SETFILTERCTRL, CMD_SETFILTERCUTOFF,
                        CMD_SETFILTERPTR, CMD_TONEPORTA, _SONG_MAX_PATTERNS,
                        FILT_MODULATE, FILT_SET_CUTOFF, FILT_SET_PARAMS,
                        FILT_STOP, GT_MAX_FILT, ILV_EMPTY_UNION,
                        ILV_FILTER_ROUTING, ILV_ROUTE_NOTHING,
                        PACKED_PATTERN_LIMIT, WAVE_JUMP, WAVE_MAX_DELAY,
                        WAVE_NOISE_GATEOFF, WAVE_NOTE_KEEP)
from ..detect import FILTER_SHAPE, _stores_to
from ..search import search_file
from .constants import GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE, GT_REST
from . import exact_step
from .pulse import (packed_pattern_size, pattern_rows)


def _filter_step_per_call(step: int, multiplier: int) -> int:
    """The player's per-FRAME cutoff step as a per-CALL one, signed.

    The filter table's right side is "speed, signed 8-bit" and Goattracker
    applies it once per play CALL (readme 3.4.3); the player adds its record
    byte once per FRAME. They coincide only at `-S1`, and above it the sweep
    runs `multiplier` times too far -- ACE II's original steps the cutoff by
    768 a frame and ours stepped 2304, which is 768x3 at its `-S3`, measured
    as `cut` 2.39x over 30 s.

    This is the rule CLAUDE.md already states -- a rate read out of the player
    is per frame and every table applies it per call -- and the list of
    emitters that obey it (`build_speed_table`, `_drum_speed`,
    `_rise_speed_index`, `_wave_hold_byte`, the pulse programs,
    `_wave_program_entries`) did not include this one.

    Rounded to NEAREST rather than truncated, and floored at a magnitude of 1
    so a sweep never becomes static: `3 // 4` is 0, and a filter that stops
    moving is a worse error than one moving slightly too fast, because it is
    inaudible as a sweep at all rather than merely mistimed.
    """
    if not step:
        return 0
    signed = step - 256 if step >= 0x80 else step
    scaled = round(signed / multiplier)
    if scaled == 0:                       # never round a live sweep to nothing
        scaled = 1 if signed > 0 else -1
    scaled = max(-128, min(127, scaled))
    return scaled & 0xFF


def _ilv_programs(sid: SidFile, det: Detection, instr_used: int,
                  multiplier: int = 1, level: int = 0,
                  hold: Optional[int] = None,
                  mute: bool = False) -> dict:
    """record -> (passband, resonance, cutoff, sweep) for every interleaved
    record that gets a filter program, in record order. `sweep` is
    `_ilv_sweep`'s rows, which `level` 1 spends fewer of -- or, for a file
    whose filtered notes take pattern `$87`, `_ilv_first_leg`'s two.

    The one reading both `_ilv_filter_entries` and `ilv_filter_routing_plan`
    emit from, so the two spellings of the table cannot drift apart.

    `mute` (see `ilv_filter_voice_mute`): the player's flush reads a voice
    that never loads a program, so every routed note routes with passband 0,
    resonance 0 and no cutoff write -- a program that is its params row and
    a stop.
    """
    filt = det.ilv_filter
    if filt is None:
        return {}
    data = sid.data
    out: dict = {}
    inherits = ilv_start_cutoff_records(sid, det)
    for i in range(max(instr_used - 1, 0)):
        rec = det.instr_start + i * det.instr_stride
        if rec + filt.program_off >= len(data):
            break
        # The player's own switch, the same `$20` the classic engine tests and
        # at the same record offset -- only the table behind it differs.
        if not data[rec + filt.enable_off] & FILTER_ENABLE_BIT:
            continue
        base = filt.table + data[rec + filt.program_off] * filt.stride
        if base + 7 >= len(data):
            continue
        prog = data[base:base + 8]
        passband = (prog[6] & 0x07) << 4
        if not passband:
            continue  # switched off at the mode register: nothing to say
        # `+6` bit 7 SET is up: the player stores 0 for up and $FF for down and
        # branches `BNE` to its subtract path, so the sense inverts twice.
        out[i] = (passband, prog[7] & 0xF0, prog[0], prog)
    # **A FILE WHOSE FILTERED NOTES TAKE `$87` KEEPS THE ONE-ROW SWEEP, ALL
    # OF ITS PROGRAMS.** Measured per record first: gating only record 8 of
    # Sun_Never_Shines (the one the 119 `$87` name) left `cut` at 0.600, since
    # the jumps the original makes land on every program's notes. See
    # `ilv_start_cutoff_records`.
    if mute:        # the records that would have a program keep one, emptied
        return {i: (0, 0, 0, ((FILT_STOP, 0x00),)) for i in out}
    commanded = getattr(det, 'ilv_cutoff_cmd', frozenset()) & out.keys()
    if commanded:
        # `ilv_start_cutoff`: a record whose every note starts on a `$87` is
        # given its start by a `CMD_SETFILTERCUTOFF` on the note's row, so its
        # table leaves the cutoff row out (the command would be overwritten by
        # it one tick later) and runs the first leg only. Every other record
        # reloads its own start at each note and keeps the full ping-pong.
        return {i: ((pb, res, None, _ilv_first_leg_fractional(prog, multiplier))
                    if i in commanded else
                    (pb, res, cut, _ilv_sweep(prog, multiplier, level)))
                for i, (pb, res, cut, prog) in out.items()}
    first_leg_only = bool(inherits & out.keys())
    if first_leg_only and hold:
        held = {i: _ilv_hold_sweep(prog, hold, multiplier, prog[0])
                for i, (pb, res, cut, prog) in out.items()}
        if all(h is not None for h in held.values()):
            return {i: (pb, res, cut, held[i][0])
                    for i, (pb, res, cut, prog) in out.items()}
    return {i: (pb, res, cut, _ilv_first_leg(prog, multiplier)
                if first_leg_only else _ilv_sweep(prog, multiplier, level))
            for i, (pb, res, cut, prog) in out.items()}


def _marker_note(note: int) -> bool:
    """A row a start-cutoff marker may sit on: a note, or the hold row a
    displaced one moves to (`ilv_filter_routing_plan`)."""
    return GT_FIRST_NOTE <= note <= GT_LAST_NOTE or note == GT_REST


def strip_start_cutoff_markers(patterns: List[List[int]]) -> List[List[int]]:
    """`patterns` with every marker (command 0, data byte set, on a note row)
    cleared, for a pass that asks which command columns are free."""
    out = []
    for p in patterns:
        if any(p[k + 2] == 0 and p[k + 3] and _marker_note(p[k])
               for k in range(0, len(p) - 3, 4)):
            p = list(p)
            for k in range(0, len(p) - 3, 4):
                if p[k + 2] == 0 and _marker_note(p[k]):
                    p[k + 3] = 0
        out.append(p)
    return out


def finalize_start_cutoffs(patterns: List[List[int]]) -> List[List[int]]:
    """The `$87` start cutoffs that survived every other pass, as commands.

    The decoder leaves each in the data byte of a note row whose command is
    0 (`patterns._build_raw_pattern_ilv`); a pass that wanted the column wrote
    both bytes and so displaced it, and what is left here is a cutoff nobody
    else needed. One `CMD_SETFILTERCUTOFF` on the note's own row.
    """
    out = []
    for p in patterns:
        rows = [k for k in range(0, len(p) - 3, 4)
                if p[k] != 0xFF and p[k + 2] == 0 and p[k + 3]
                and _marker_note(p[k])]
        if rows:
            p = list(p)
            for k in rows:
                trial = list(p)
                trial[k + 2] = CMD_SETFILTERCUTOFF
                # A command adds two bytes to the packed pattern; past
                # the packer's limit the marker is dropped, not the row.
                if packed_pattern_size(pattern_rows(trial)) > PACKED_PATTERN_LIMIT:
                    p[k + 3] = 0
                else:
                    p = trial
        out.append(p)
    return out


def _cutoff_rows(cutoff) -> list:
    """The `FILT_SET_CUTOFF` row of a program's block, or none where the
    program's start is a per-note command (`_ilv_programs`)."""
    return [] if cutoff is None else [(FILT_SET_CUTOFF, cutoff)]


# False reads no record and `ilv_start_cutoff` is inert (tests pin both ways).
START_CUTOFF_ENABLED = True


def ilv_start_cutoff_command_records(sid: SidFile, det: Detection,
                                     played=None) -> frozenset:
    """Raw records every one of whose notes starts on a `$87 nn mm`.

    **`$87` NAMES THE CUTOFF A NOTE'S SWEEP STARTS FROM, AND SUN_NEVER_SHINES'
    FILTERED VOICE-0 RECORD TAKES IT ON ALL 621 OF ITS NOTES IN 180 s** (71
    distinct values; the record's own start `$24` is used by none of them
    that the ear can place). A table row is one value per instrument, so the
    value rides on the note's own `CMD_SETFILTERCUTOFF` instead
    (`patterns.IlvArps.start_cutoff`). A record where only SOME notes take it
    is left alone: its other notes need the record's start, which the table
    row gives and a command column may not.

    Read from the patterns an orderlist reaches (`played`, when given): a
    `$84` in a pattern nothing plays must not disqualify the record
    (Sun_Never_Shines' 79 sit in patterns 19, 20 and 26).
    """
    filt = det.ilv_filter
    if filt is None or not START_CUTOFF_ENABLED:
        return frozenset()
    from ..patterns import ILV_COMMAND_OPERANDS, ILV_END, ILV_REST
    data = sid.data
    routed = _ilv_routed_records(sid, det, det.instr_used)
    notes: Counter = Counter()
    commanded: Counter = Counter()
    for p in range(det.pattern_used + 1):
        if played is not None and p not in played:
            continue
        st = p * det.table_stride
        at = sid.to_offset(data[det.pattern_hi + st] * 256
                           + data[det.pattern_lo + st])
        j, rec, c87, c84 = 0, None, False, False
        while 1 < at + j < len(data):
            b = data[at + j]
            if b == ILV_END:
                break
            if b >= 0xC0:
                j += 1
                continue
            if b >= 0x80:
                n = ILV_COMMAND_OPERANDS.get(b)
                if n is None:
                    break
                if b == 0x80 and at + j + 1 < len(data):
                    rec = data[at + j + 1]
                elif b == 0x87:
                    c87 = True
                elif b == 0x84:
                    c84 = True
                j += 1 + n
                continue
            if b != ILV_REST and rec in routed:
                notes[rec] += 1
                commanded[rec] += c87 and not c84
            c87 = c84 = False
            j += 1
    return frozenset(r for r, n in notes.items() if n and commanded[r] == n)


def ilv_filter_voices(sid: SidFile, det: Detection) -> frozenset:
    """The operands of every pattern command `$89 nn` in the raw patterns.

    `$89 nn` stores `nn` to the global `$1A66` (`patterns` command table),
    and the per-frame flush reads the cutoff, resonance and passband cells of
    THAT voice alone (`_ilv_filter_passband`). Walked the way
    `ilv_start_cutoff_records` walks.
    """
    if det.ilv_filter is None:
        return frozenset()
    from ..patterns import ILV_COMMAND_OPERANDS, ILV_END
    data = sid.data
    found: set = set()
    for p in range(det.pattern_used + 1):
        st = p * det.table_stride
        at = sid.to_offset(data[det.pattern_hi + st] * 256
                           + data[det.pattern_lo + st])
        j = 0
        while 1 < at + j < len(data):
            b = data[at + j]
            if b == ILV_END:
                break
            if b >= 0xC0:
                j += 1
                continue
            if b >= 0x80:
                n = ILV_COMMAND_OPERANDS.get(b)
                if n is None:
                    break
                if b == 0x89 and at + j + 1 < len(data):
                    found.add(data[at + j + 1])
                j += 1 + n
                continue
            j += 1
    return frozenset(found)


def ilv_filter_voice_mute(sid: SidFile, det: Detection,
                          tracks: List[List[int]],
                          patterns: List[List[int]],
                          instr_base: int) -> bool:
    """True where every `$89` names a voice that never names a filtered record.

    **THE PLAYER'S PASSBAND, RESONANCE AND CUTOFF ARE THE FILTER VOICE'S, AND
    A VOICE THAT NEVER LOADS A PROGRAM HOLDS ZERO** (`_ilv_filter_passband`).
    Pacific_Coast's one `$89 00` names voice 0 while its one filtered record
    plays on voice 1, so the original routes voice 1 for 6 frames
    (7629-7634 at -t 180) with passband 0, resonance 0 and no cutoff write --
    the voice is cut, not filtered. Emitting the record's own program there
    routed it through passband 3 at resonance $F and swept the cutoff 17,664
    steps (`band` 0 of 6 union frames, `res` 0%, `route` .83).

    False -- and the programs stay the records' own -- where no `$89` exists
    or any of them names a voice that plays a filtered record.
    """
    filt = det.ilv_filter
    if filt is None or not tracks:
        return False
    named = ilv_filter_voices(sid, det)
    if not named:
        return False
    data = sid.data
    filtered = {i for i in range(max(det.instr_used - 1, 0))
                if det.instr_start + i * det.instr_stride + filt.enable_off
                < len(data)
                and data[det.instr_start + i * det.instr_stride
                         + filt.enable_off] & FILTER_ENABLE_BIT}
    if not filtered:
        return False
    per_voice = _instruments_named_per_voice(tracks, patterns, instr_base)
    return all(v < 3 and not per_voice[v] & filtered for v in named)


def ilv_start_cutoff_records(sid: SidFile, det: Detection) -> frozenset:
    """Raw record indices that some note starts on with pattern command `$87`.

    **`$87 nn mm` WRITES THE NOTE'S START CUTOFF, AND THE RECORD'S START IS
    NOT USED THEN.** It stores `nn`/`mm` in the voice's cutoff cell and sets the
    flag at `$1A63`, which makes the note-start loader skip the TWO start loads
    from the record (Sun_Never_Shines `$1335 LDA $1A63 / BNE $1346` jumps over
    `$133A-$1343`, the hi and lo of the start; step, limits and direction load
    at `$1346-$137C` as ever -- the first version of this paragraph said all
    six were inherited, which `ilv_start_cutoff` found wrong). The bounded
    ping-pong `_ilv_sweep` emits starts from the RECORD'S values every note, so
    on such a record it turns round at the wrong places; Sun_Never_Shines, whose
    record 8 takes 119 of these, fell from `cut` 1.024 to 0.585 under it
    (92% of the original's travel there is the jumps between the start values:
    1,892 steps over 1024 summing 16.1M, against 2,124 summing 8.7M in ours,
    whose jumps all land on the record's one start). The old one-row sweep
    wrapped its 8-bit cutoff and so made jumps of about the original's total by
    luck (16.1M), which is why `_ilv_programs` leaves a file with a filtered
    `$87` record on `_ilv_first_leg` until the starts are read.

    Walks the raw patterns the way `patterns._build_raw_pattern_ilv` does; the
    record is the last `$80 nn` of the pattern.
    """
    filt = det.ilv_filter
    if filt is None:
        return frozenset()
    from ..patterns import ILV_COMMAND_OPERANDS, ILV_END
    data = sid.data
    found: set = set()
    for p in range(det.pattern_used + 1):
        st = p * det.table_stride
        at = sid.to_offset(data[det.pattern_hi + st] * 256
                           + data[det.pattern_lo + st])
        j, rec = 0, None
        while 1 < at + j < len(data):
            b = data[at + j]
            if b == ILV_END:
                break
            if b >= 0xC0:
                j += 1
                continue
            if b >= 0x80:
                n = ILV_COMMAND_OPERANDS.get(b)
                if n is None:
                    break
                if b == 0x80 and at + j + 1 < len(data):
                    rec = data[at + j + 1]
                elif b == 0x87 and rec is not None:
                    found.add(rec)
                j += 1 + n
                continue
            j += 1
    return frozenset(found)


def ilv_start_cutoffs(sid: SidFile, det: Detection) -> dict:
    """record -> {high byte of the `$87` start cutoff} over the notes that
    `$87` starts on that record (and no `$84` skips): the values
    `ilv_filter_resume` makes a clone for. Walks the raw patterns as
    `ilv_start_cutoff_records` does."""
    filt = det.ilv_filter
    if filt is None:
        return {}
    from ..patterns import (ILV_COMMAND_OPERANDS, ILV_END, ILV_NOFILTER,
                            ILV_REST, ILV_STARTCUT)
    data = sid.data
    found: dict = {}
    for p in range(det.pattern_used + 1):
        st = p * det.table_stride
        at = sid.to_offset(data[det.pattern_hi + st] * 256
                           + data[det.pattern_lo + st])
        j, rec = 0, None
        cut = skip = None
        while 1 < at + j < len(data):
            b = data[at + j]
            if b == ILV_END:
                break
            if b >= 0xC0:
                j += 1
                continue
            if b >= 0x80:
                n = ILV_COMMAND_OPERANDS.get(b)
                if n is None:
                    break
                if b == 0x80 and at + j + 1 < len(data):
                    rec = data[at + j + 1]
                elif b == ILV_STARTCUT and at + j + 1 < len(data):
                    cut = data[at + j + 1]
                elif b == ILV_NOFILTER:
                    skip = True
                j += 1 + n
                continue
            if b != ILV_REST and cut is not None and not skip \
                    and rec is not None:
                found.setdefault(rec, set()).add(cut)
            cut = skip = None
            j += 1
    return found


def ilv_hold_period(sid: SidFile, det: Detection,
                    multiplier: int) -> Optional[int]:
    """Play calls between the note starts of the filtered records, or None.

    **THE ORIGINAL'S SWEEP DOES NOT STEP ON A NOTE-START FRAME.** The note
    start ends in `$13CA JMP $17B7`, past the effects block that holds the
    sweep's step (`$15F9-$1661`), so on every frame a fetched note starts the
    cutoff stays where it was: Radio_ACE's cutoff steps `$0295` a frame for
    five frames and holds for the sixth (measured: frames 2318, 2324, 2330 of
    its trace are the repeats). Goattracker's table steps every call, so a
    sweep that runs on through a `$84` note overshoots by one step in the
    period.

    The period is the notes' own length -- `wait + 1` units of the song's
    frames per unit, a call per frame at `-S1` -- and is only a period where
    `ILV_HOLD_SHARE` of the notes on filter-enabled records have the same
    wait (Radio_ACE: 298 of 300); any other file returns None and keeps the
    unbroken sweep.
    """
    filt = det.ilv_filter
    if filt is None or not ILV_HOLD_ENABLED:
        return None
    from fractions import Fraction
    from ..patterns import (ILV_COMMAND_OPERANDS, ILV_END, ILV_REST)
    from .tempo import effective_frames, find_song_speeds
    speeds = find_song_speeds(sid)
    unit = effective_frames(speeds, 0, True)
    if unit is None:
        return None
    unit = Fraction(unit)
    if unit.denominator != 1:
        return None
    data = sid.data
    routed = _ilv_routed_records(sid, det, det.instr_used)
    waits: Counter = Counter()
    for p in range(det.pattern_used + 1):
        st = p * det.table_stride
        at = sid.to_offset(data[det.pattern_hi + st] * 256
                           + data[det.pattern_lo + st])
        j, rec, wait = 0, None, 0
        while 1 < at + j < len(data):
            b = data[at + j]
            if b == ILV_END:
                break
            if b >= 0xC0:
                wait = b & 0x1F
                j += 1
                continue
            if b >= 0x80:
                n = ILV_COMMAND_OPERANDS.get(b)
                if n is None:
                    break
                if b == 0x80 and at + j + 1 < len(data):
                    rec = data[at + j + 1]
                j += 1 + n
                continue
            if b != ILV_REST and rec in routed:
                waits[wait] += 1
            j += 1
    if not waits:
        return None
    wait, n = waits.most_common(1)[0]
    if n < ILV_HOLD_SHARE * sum(waits.values()):
        return None
    return (wait + 1) * int(unit) * multiplier


def _hi_trajectory(prog: bytes, v0: int, frames: int, period: int) -> list:
    """The cutoff's high byte at frames 0..`frames`, as the player's sweep
    (`$15F9-$1661`) moves it from `v0` with a hold on every `period`-th
    frame: the 16-bit accumulator steps by the record's `+2/+3`, and a limit
    pins the high byte, zeroes the low and turns the sweep round."""
    step = prog[2] << 8 | prog[3]
    upper, lower = prog[4], prog[5]
    down = not prog[6] & 0x80
    acc = v0 << 8 | (prog[1] if v0 == prog[0] else 0)
    out = [acc >> 8]
    for f in range(1, frames + 1):
        if f % period:
            if down:
                acc -= step
                if acc < 0 or acc >> 8 <= lower:
                    acc, down = lower << 8, False
            else:
                acc += step
                if acc > 0xFFFF or acc >> 8 >= upper:
                    acc, down = upper << 8, True
        out.append(acc >> 8)
    return out


# Switched off by `tests/test_ilv_filter_hold.py`, which proves the period is
# what moves the bytes.
ILV_HOLD_ENABLED = True

# The share of a file's filtered notes that must have one length for
# `ilv_hold_period` to call it a period.
ILV_HOLD_SHARE = 0.95

# Rows a hold sweep may spend (the rest of the 64-row table holds the
# params/cutoff rows of the record's block, the clear block and the `$87`
# clones' three-row blocks).
ILV_HOLD_ROWS = 32


def _ilv_hold_sweep(prog: bytes, period: int, multiplier: int,
                    v0: int) -> Optional[tuple]:
    """(rows, anchors) for a first-leg sweep that holds on each note start.

    A note start is `period` calls apart; the call the table's set-cutoff row
    sits on is the first of them, then each period is `period - m` stepping
    calls and `m` holding ones (`m` = `multiplier`, calls a frame). The
    sweep runs from `v0` to its first limit and stops there; the high byte
    after each period is the player's own (`_hi_trajectory`), reached by
    one run of an integer step per period with the rounding carried to the
    next, so the sweep stays within a step or two of the player's.

    `anchors` is `[(row offset, high byte)]` at the start of each period:
    the rows a `$87` note's clone jumps to once it has set its own start.
    None for a sweep this shape cannot say (no step, a start already past
    its limit, or more periods than the table has rows for).
    """
    step = prog[2] << 8 | prog[3]
    upper, lower = prog[4], prog[5]
    if not step or upper <= lower or period % multiplier:
        return None
    frames = period // multiplier
    if frames < 2:
        return None
    down = not prog[6] & 0x80
    limit = lower if down else upper
    if (down and v0 <= limit) or (not down and v0 >= limit):
        return None
    reach = -(-abs(v0 - limit) * 256 // step)       # stepping frames to it
    n_periods = -(-reach // (frames - 1))
    if 2 * n_periods + 1 > ILV_HOLD_ROWS:
        return None
    his = _hi_trajectory(prog, v0, n_periods * frames, frames)
    calls = (frames - 1) * multiplier
    rows: list = []
    anchors: list = []
    actual = v0
    for u in range(n_periods):
        anchors.append((len(rows), actual))
        want = his[min((u + 1) * frames, len(his) - 1)]
        per = max(-ILV_SWEEP_MAX_STEP,
                  min(ILV_SWEEP_MAX_STEP, round((want - actual) / calls)))
        rows.append((calls, per & 0xFF))
        actual += per * calls
        rows.append((multiplier, 0))
    return tuple(rows) + ((FILT_STOP, 0x00),), anchors


def ilv_hold_anchors(sid: SidFile, det: Detection, instr_used: int,
                     multiplier: int, hold: Optional[int]) -> dict:
    """record -> `_ilv_hold_sweep`'s anchors, for the records whose sweep
    `_ilv_programs` emits that way (`hold` set, a `$87` in the file)."""
    if not hold or det.ilv_filter is None:
        return {}
    if not ilv_start_cutoff_records(sid, det):
        return {}
    data = sid.data
    filt = det.ilv_filter
    out: dict = {}
    for i in range(max(instr_used - 1, 0)):
        rec = det.instr_start + i * det.instr_stride
        if rec + filt.program_off >= len(data):
            break
        if not data[rec + filt.enable_off] & FILTER_ENABLE_BIT:
            continue
        base = filt.table + data[rec + filt.program_off] * filt.stride
        if base + 7 >= len(data):
            continue
        prog = data[base:base + 8]
        if not (prog[6] & 0x07):
            continue
        got = _ilv_hold_sweep(prog, hold, multiplier, prog[0])
        if got is not None:
            out[i] = got[1]
    return out


def _ilv_first_leg(prog: bytes, multiplier: int) -> tuple:
    """One `FILT_MODULATE` row in the start direction, then stop: the sweep
    before the ping-pong was emitted, kept for `ilv_start_cutoff_records`."""
    step = (prog[2] << 8 | prog[3]) + 128 >> 8
    if not prog[6] & 0x80:
        step = -step
    per_call = _filter_step_per_call(step, multiplier)
    return (((FILT_MODULATE, per_call),) if per_call else ()) \
        + ((FILT_STOP, 0x00),)


def _ilv_first_leg_fractional(prog: bytes, multiplier: int) -> tuple:
    """The first leg at the player's FRACTIONAL step, as a short loop.

    The player adds the 16-bit `(+2, +3)` a frame and shows the high byte;
    Sun_Never_Shines' record 8 steps `$00AE`, 0.68 of a high-byte step a
    frame, which `_ilv_first_leg` rounds to 1 (+47% travel on the voice that
    plays all its notes). A table step is an integer a call, so the leg is a
    cycle of `q` calls (q <= 4) whose steps sum to the nearest `p`, closed by
    a jump: 2 of every 3 calls step for 0.68. A whole-number rate keeps the
    one-row leg.
    """
    step = prog[2] << 8 | prog[3]
    down = not prog[6] & 0x80
    g = step / 256 / multiplier
    best = None
    for q in range(1, 5):
        p = round(g * q)
        if p and (best is None or abs(p / q - g) < best[0] - 1e-9):
            best = (abs(p / q - g), p, q)
    if best is None or best[2] == 1 or best[1] > ILV_SWEEP_MAX_STEP * best[2]:
        return _ilv_first_leg(prog, multiplier)
    _err, p, q = best
    steps = sorted((((n + 1) * p) // q - (n * p) // q for n in range(q)),
                   reverse=True)
    rows: list = []
    for s in steps:
        value = (-s if down else s) & 0xFF
        if rows and rows[-1][1] == value:
            rows[-1] = (rows[-1][0] + 1, value)
        else:
            rows.append((1, value))
    return tuple(rows) + (("jump", 0),)


ILV_SWEEP_MAX_STEP = 126        # a signed per-call step, with one to spare
# Rows the programs may spend before `level` 1 takes over: the table is
# GT_MAX_FILT and the clear block, the init block and the restore copies
# all live in what is left.
ILV_SWEEP_BUDGET = 36


def _leg_rows(distance: int, calls: int, down: bool,
              exact: bool = True) -> list:
    """Modulation rows moving the cutoff `distance` units in `calls` calls.

    A table step is an integer per call and the player's is a fraction of a
    unit per frame, so the leg is split into two runs of adjacent integers
    (`distance % calls` calls at `s + 1`, the rest at `s`): the travel and
    the clock both land, which one rounded step cannot do. `exact=False`
    keeps the ENDPOINT and bends the clock instead -- one step, one run --
    for a table that has no rows to spare.
    """
    if distance <= 0:
        return []
    calls = max(calls, -(-distance // ILV_SWEEP_MAX_STEP), 1)
    if exact:
        s, extra = divmod(distance, calls)
        runs = [(extra, s + 1), (calls - extra, s)]
    else:
        s = max(1, min(ILV_SWEEP_MAX_STEP, round(distance / calls)))
        runs = [(max(1, round(distance / s)), s)]
    rows = []
    for n, step in runs:
        while n > 0:
            take = min(n, FILT_MODULATE)
            rows.append((take, (-step if down else step) & 0xFF))
            n -= take
    return rows


def _ilv_sweep(prog: bytes, multiplier: int, level: int = 0) -> tuple:
    """The sweep a program's notes run, as table rows ending in the jump or
    stop that closes them. A jump row is `("jump", k)`: row k of the sweep,
    0-based, which `_ilv_sweep_resolve` turns into a table index.

    **THE PLAYER'S SWEEP IS A PING-PONG BETWEEN TWO LIMITS, AND A NOTE RUNS
    IT AS LONG AS IT LASTS.** Read out of Lion_Heart's `$15F9-$1661`: each
    frame the 16-bit accumulator `(hi, lo)` moves by the record's `+2/+3`;
    going up, `hi >= upper (+4)` (or a carry) sets `hi = upper`, `lo = 0` and
    turns it round, going down, `hi <= lower (+5)` (or a borrow) does the same
    at the lower limit. The note-start loader (`$1320-$137C`) restores start,
    step, limits and direction every filtered note, so a note is one run from
    the start value, to its first limit, and then back and forth.

    Emitted as that: the first leg from the start value to the limit in the
    start direction, then the two full legs in a loop closed by a jump. A
    single `$7F`-call row, as this emitted before, is not a first leg at all:
    it ran past the limit and wrapped the 8-bit cutoff (Lion_Heart's `$4E`
    stepping down 127 calls lands on `$CF`), which is most of the 1.74x
    `cut` the file measured.

    Frames per leg are the player's own count -- the first frame whose
    accumulator crosses the limit -- times `multiplier` calls a frame
    (CLAUDE.md: one frame is `multiplier` play calls).
    """
    step = prog[2] << 8 | prog[3]
    up = bool(prog[6] & 0x80)
    upper, lower = prog[4], prog[5]
    acc = prog[0] << 8 | prog[1]
    if not step or upper <= lower:
        return ((FILT_STOP, 0x00),)
    ceil = lambda a, b: -(-a // b)          # noqa: E731
    exact = level == 0

    def leg(distance: int, frames: int, down: bool) -> list:
        return _leg_rows(distance, frames * multiplier, down, exact)

    f_up = ceil((upper - lower) * 256, step)
    f_down = ceil((upper - lower - 1) * 256 + 1, step)
    if up:
        first = leg(upper - prog[0], ceil(upper * 256 - acc, step), False) \
            if prog[0] < upper else []
        pin = [] if first else [(FILT_SET_CUTOFF, upper)]
        loop = leg(upper - lower, f_down, True) + leg(upper - lower, f_up, False)
    else:
        first = leg(prog[0] - lower, ceil(acc - (lower + 1) * 256 + 1, step),
                    True) if prog[0] > lower else []
        pin = [] if first else [(FILT_SET_CUTOFF, lower)]
        loop = leg(upper - lower, f_up, False) + leg(upper - lower, f_down, True)
    # The legs of the loop are each other's turn-round: down-then-up after an
    # upward first leg, up-then-down after a downward one.
    if not first:
        first = pin
    return tuple(first + loop + [("jump", len(first))])


def _ilv_sweep_resolve(sweep: tuple, at: int) -> list:
    """`sweep`'s rows with their jumps made absolute, `at` being the 1-based
    table index of the sweep's first row."""
    return [(FILT_STOP, at + row[1]) if row[0] == "jump" else row
            for row in sweep]


def _ilv_filter_entries(sid: SidFile, det: Detection, instr_used: int,
                        multiplier: int = 1,
                        clearing_instruments: set | None = None,
                        hold: Optional[int] = None,
                        mute: bool = False):
    """(entries, pointers) for the interleaved dialect's filter table.

    The same four rows the classic path emits -- set params, set cutoff,
    modulate, stop -- from a differently shaped source: a stride-8 record per
    filter PROGRAM, indexed by a number held in the instrument's own byte +12,
    where the classic engine indexes an array by the instrument itself.

    Three things are worth stating, because they are where this could go wrong
    quietly.

    **The step is 16-bit here and Goattracker's is 8.** The player adds
    `(hi, lo)` to a 16-bit accumulator whose HIGH byte is what reaches $D416,
    so the cutoff byte moves `step / 256` per frame -- 13.8 for Sun Never
    Shines' `$0DC8`, not 13. Rounding the whole 16-bit quantity rather than
    taking `hi` is what keeps a slow sweep from becoming static: that file's
    program 8 steps `$00AE`, whose high byte is zero.

    **The sweep is a bidirectional ping-pong, and a Goattracker filter table
    can say that**: a modulation row per leg and a jump row (`FF nn`) back to
    the first full leg. This used to emit one `$7F`-call row and call the
    reversal inexpressible; the row ran past the limit and wrapped the 8-bit
    cutoff. See `_ilv_sweep`.

    **The routing nibble is the player's LIVE per-voice accumulator**, not the
    per-instrument constant the classic engine keeps: it ORs a voice's bit in
    at note start and masks it out again. Nothing static names the voice an
    instrument will play on, so every routed program takes all three. That
    over-routes whenever one voice filters and another does not, and it is the
    one approximation here rather than a reading.
    """
    if det.ilv_filter is None:
        return [], {}
    entries: List[tuple] = []
    pointers: dict = {}
    programs = _ilv_programs(sid, det, instr_used, multiplier, hold=hold,
                             mute=mute)
    if sum(2 + len(s) for *_x, s in programs.values()) > ILV_SWEEP_BUDGET:
        programs = _ilv_programs(sid, det, instr_used, multiplier, level=1,
                                 hold=hold, mute=mute)
    for i, (passband, res, cutoff, sweep) in programs.items():
        block = [(FILT_SET_PARAMS | passband, res | ILV_FILTER_ROUTING),
                 *_cutoff_rows(cutoff)]
        if len(entries) + len(block) + len(sweep) > GT_MAX_FILT:
            break
        pointers[i] = len(entries) + 1  # table steps are 1-based
        entries += block + _ilv_sweep_resolve(
            sweep, len(entries) + len(block) + 1)

    # **THE PLAYER TAKES A VOICE OUT OF THE FILTER WHEN IT PLAYS AN UNFILTERED
    # RECORD, AND GOATTRACKER CANNOT SAY THAT PER VOICE** -- there is one
    # $D417 and `FILT_STOP` ends the table rather than the routing, so without
    # a clear one filtered note holds the circuit for the rest of the song.
    # See ILV_FILTER_ROUTING for the disassembly and for the two arms that
    # were measured and rejected before this one.
    if entries and clearing_instruments and len(entries) + 2 <= GT_MAX_FILT:
        clear = len(entries) + 1
        entries += [(FILT_SET_PARAMS | _ilv_filter_passband(sid, det), 0x00),
                    (FILT_STOP, 0x00)]
        for i in sorted(clearing_instruments):
            if i not in pointers:
                pointers[i] = clear
    return entries, pointers


def _ilv_filter_passband(sid: SidFile, det: Detection) -> int:
    """The passband the clear entry keeps.

    The player's own clear touches $D417 alone, so the passband it leaves
    standing is whatever the last filtered record set. The first filtered
    program's is the closest a single shared entry can come, and five of the
    six files have only one.

    **THE PLAYER'S PASSBAND IS THE FILTER VOICE'S, NOT THE FILTERED
    RECORD'S.** The per-frame flush (Pacific_Coast `$17F1 LDY $1A66`) reads
    cutoff, resonance (`$1A87,Y`) and passband (`$1A6D,Y`, loaded from
    program +6 at `$1369`/`$137C`) of the ONE voice `$1A66` names, which
    pattern command `$89 nn` sets; it writes `$D417`/`$D418` only on a frame
    where `$1A8C` counts an arm or a clear (`$1807 LDA $1A8C / BEQ $1823`).
    Each file's single `$89` names: Radio_ACE, Lion_Heart, Go_Go_Dash 02,
    Sun_Never_Shines 00 -- each a voice that plays a filtered record -- but
    Pacific_Coast 00, while its one filtered record plays on voice 1. Voice 0
    never loads a program, so the original routes voice 1 with passband 0 and
    resonance 0 -- the voice is cut, not filtered -- for 6 frames (7629-7634
    at -t 180), where this entry routes it through passband 3 with resonance
    $F (frames 7634-7639). Not emitted, measured at v0.5.617: 6 frames of
    9000 on one ILV file, and a mute row would need `$89` carried through the
    orderlist walk for that alone.
    """
    filt = det.ilv_filter
    data = sid.data
    if filt is None:
        return 0
    for i in range(max(det.instr_used - 1, 0)):
        rec = det.instr_start + i * det.instr_stride
        if rec + max(filt.program_off, filt.enable_off) >= len(data):
            break
        if not data[rec + filt.enable_off] & FILTER_ENABLE_BIT:
            continue
        base = filt.table + data[rec + filt.program_off] * filt.stride
        if base + 7 < len(data):
            return (data[base + 6] & 0x07) << 4
    return 0


def _instruments_named_per_voice(tracks: List[List[int]],
                                 patterns: List[List[int]],
                                 instr_base: int) -> list:
    """The raw record indices each voice NAMES, walking its orderlists.

    `instr 00` is inheritance, so naming is the quantity (CLAUDE.md). Shared
    by both dialects' clearing gates, which ask the same question of the
    orderlists and differ only in which records may carry a clear.
    """
    per_voice: list = [set() for _ in range(3)]
    for ti, track in enumerate(tracks):
        voice = ti % 3
        for b in track:
            if b >= len(patterns):      # a repeat/transpose byte, or a gap
                continue
            pat = patterns[b]
            for r in range(0, len(pat), 4):
                if pat[r] == 0xFF:      # ENDPATT, patterns.GT_END_PATTERN
                    break
                if pat[r + 1]:
                    per_voice[voice].add(pat[r + 1] - instr_base)
    return per_voice


def _ilv_clearing_instruments(sid: SidFile, det: Detection,
                              tracks: List[List[int]],
                              patterns: List[List[int]],
                              instr_base: int) -> set:
    """Unfiltered records that may write the routing clear.

    **ONLY THOSE PLAYED EXCLUSIVELY ON VOICES THAT ALSO PLAY A FILTERED
    RECORD**, which is the narrowest rule that reproduces the player and the
    third of three that was measured. A Goattracker filter pointer belongs to
    the INSTRUMENT, so it fires on every voice that plays it; the player's
    mask belongs to the VOICE. An instrument shared between a filtering voice
    and a non-filtering one therefore cannot carry the clear without stamping
    out a filter the player would have left standing.

    Measured at v0.5.461 -- per-frame record occupancy of the ORIGINALS, keyed
    by the ADSR pair the `onset`/`hold` columns already key on, over frames
    with a waveform selected:

        Radio_ACE          voice 2  2688 frames on filtered records, and the
                                    original routes 2688 -- exact
        Lion_Heart         voice 2  8391 of 8998 (93.3%), 43 unfiltered
        Sun_Never_Shines   voice 0  7532, voice 2 6204
        Pacific_Coast      voice 1  6 frames, and no passband, so 0 routed

    Lion_Heart's 8954-of-9000 needed no special mechanism: its filtered pair
    simply occupies almost all of voice 2. The earlier census that made it
    look like a puzzle counted instruments NAMED, not frames occupied.
    """
    filt = det.ilv_filter
    if filt is None or not tracks:
        return set()
    data = sid.data
    filtered = {i for i in range(max(det.instr_used - 1, 0))
                if det.instr_start + i * det.instr_stride + filt.enable_off
                < len(data)
                and data[det.instr_start + i * det.instr_stride
                         + filt.enable_off] & FILTER_ENABLE_BIT}
    if not filtered:
        return set()
    per_voice = _instruments_named_per_voice(tracks, patterns, instr_base)
    filtering = {v for v in range(3) if per_voice[v] & filtered}
    if not filtering:
        return set()
    # **EXACTLY ONE FILTERING VOICE, WHICH IS THE HALF ARM 3 LACKED.**
    # Goattracker has one $D417 and one filter pointer per INSTRUMENT, so a
    # clear written by voice A stamps out a circuit voice B may still be
    # holding. Where two voices filter, the player never does that and we
    # would. Measured at v0.5.467 over the six interleaved files -- Radio_ACE,
    # Lion_Heart and Pacific_Coast filter on ONE voice (2, 2 and 1);
    # Go_Go_Dash and Sun_Never_Shines on TWO (0 and 2 each); Lakers enables
    # no record at all. Without this gate arm 3 took Sun_Never_Shines from
    # 8992 filtered frames against its original's 8997 -- essentially exact --
    # down to 4370, which is the one file the clear must not touch.
    if len(filtering) != 1:
        return set()
    out = set()
    for i in set().union(*per_voice) - filtered:
        played_on = {v for v in range(3) if i in per_voice[v]}
        if played_on and played_on <= filtering:
            out.add(i)
    return out


@dataclass
class IlvRouting:
    """`ilv_filter_routing_plan`'s result: the edited lists, the filter table
    to write instead of `_ilv_filter_entries`', and the counts it logs."""
    tracks: List[List[int]]
    patterns: List[List[int]]
    entries: List[tuple]
    pointers: dict
    mode: str
    changes: int = 0        # rows where the wanted $D417 byte changes
    placed: int = 0         # CMD_SETFILTERCTRL written
    inits: int = 0          # CMD_SETFILTERPTR written ("shared" only)
    unplaceable: int = 0    # changes with no free column on their own row
    lagged: int = 0         # notes whose params row overwrote the union
    late_rows: int = 0      # rows ending with the routing wrong
    clones: int = 0         # pattern copies added
    dropped: int = 0        # commands lost to MAX_PATTERNS / packed size
    restores: int = 0       # passband-restore CMD_SETFILTERPTR ("restore")
    restore_unplaceable: int = 0  # majority notes wanting one, no free cell
    late_restores: int = 0  # of `restores`, placed on a row after the note
    passband_late: int = 0  # rows ending on the wrong passband
    stopped_live: int = 0   # replayed `B $00` on a row with a voice routed


def _ilv_routed_records(sid: SidFile, det: Detection, instr_used: int) -> set:
    """The records whose note start ARMS the voice's routing bit: the
    player's `AND #$20` at $15B1, whatever its program says. A record whose
    program has no passband still routes (Sun_Never_Shines' records 5 and 14
    are such, and its original routes the voice they play on)."""
    filt = det.ilv_filter
    data = sid.data
    out = set()
    for i in range(max(instr_used - 1, 0)):
        at = det.instr_start + i * det.instr_stride + filt.enable_off
        if at >= len(data):
            break
        if data[at] & FILTER_ENABLE_BIT:
            out.add(i)
    return out


def _ilv_voice_rows(track: List[int], patterns: List[List[int]],
                    horizon: Optional[int] = None) -> list:
    """(position, play, pattern, row) for each row one orderlist plays.

    `position` is the orderlist index of the pattern byte -- the key a
    per-occurrence copy is substituted at -- and `play` numbers the pattern
    plays in time order, so a REPEAT's second play and the loop's replay are
    distinguishable from the first. Without `horizon`, one pass to the `$FF`;
    with it, the list continues from the restart position until it has that
    many rows (or the loop plays nothing).
    """
    from ..patterns import GT_ORDER_RESTART, GT_REPEAT, MAX_PATTERNS
    plays: List[tuple] = []
    rep, restart, i = 1, None, 0
    while i < len(track):
        b = track[i]
        if b == GT_ORDER_RESTART:
            restart = track[i + 1] if i + 1 < len(track) else None
            break
        if GT_REPEAT <= b < GT_REPEAT + 16:
            rep = b - GT_REPEAT + 1
        elif b < MAX_PATTERNS:
            plays += [(i, b)] * rep
            rep = 1
        i += 1
    lengths = {p: len(pattern_rows(patterns[p])) if p < len(patterns) else 0
               for _, p in plays}
    loop = ([k for k, (pos, _) in enumerate(plays) if pos >= restart]
            if restart is not None else [])
    rows: list = []
    seq = list(range(len(plays)))
    n = 0
    while True:
        for k in seq:
            pos, p = plays[k]
            for r in range(lengths[p]):
                if horizon is not None and len(rows) >= horizon:
                    return rows
                rows.append((pos, n, p, r))
            n += 1
        if (horizon is None or len(rows) >= horizon or not loop
                or not any(lengths[plays[k][1]] for k in loop)):
            return rows
        seq = loop


def _skipped(skip: Optional[dict], p: int, r: int) -> bool:
    """Whether row `r` of pattern `p` is a note the player starts no filter
    program on (`ilv_filter_resume`'s `$84` rows)."""
    return bool(skip) and r in (skip.get(p) or ())


def _ilv_routing_walk(groups: list, patterns: List[List[int]],
                      instr_base: int, routed: set, programs: dict,
                      mode: str, params: dict, init_row: dict,
                      restore: Optional[dict] = None,
                      skip: Optional[dict] = None) -> tuple:
    """One walk of every subtune on Goattracker's row clock.

    Returns (plan, stats): plan maps (track index, orderlist position) to
    {pattern row: (command, value)}, stats the counts `IlvRouting` carries.
    `params` is each program's params-row value ("params" and "restore"
    modes, else ignored); `init_row` maps a subtune to the (track,
    position, row) its `CMD_SETFILTERPTR` takes ("shared" mode; placed by
    the caller). `restore` ("restore" mode only) is the passband-restore
    bookkeeping `ilv_filter_routing_plan` lays the table out from: the
    majority passband `pb`, its programs `majority`, the 1-based table
    index the first restore block may take (`next`), each majority
    program's block length (`len`), and `blocks`, (program, $D417 value) ->
    index, which this walk fills in first-use order.

    `skip` ({pattern: rows}, `ilv_filter_resume`) names the notes the player
    does not start a program on: they arm their voice's routing bit as any
    filtered note does, but load no program, so no params row runs there.
    """
    from ..patterns import GT_FIRSTNOTE, GT_LASTNOTE
    plan: dict = {}
    stats = Counter()
    if mode == "restore":
        majority = restore["majority"]
        # What a restore block's params row writes, by table index.
        a_info: dict = {idx: key for key, idx in restore["blocks"].items()}
    for g, (horizon, timeline) in enumerate(groups):
        if g in init_row:
            key, r, value = init_row[g]
            plan.setdefault(key, {})[r] = (CMD_SETFILTERPTR, value)
            stats["inits"] += 1
        live = [0, 0, 0]
        bits = [False, False, False]
        res = 0
        have = 0                    # gplay.c:174 / player.s: filterctrl = 0
        pb_have = 0                 # gplay.c:39 / player.s: filttype = 0
        pb_want = None              # the passband the last program set
        pending = None              # a majority program awaiting its restore
        first_play: dict = {}
        prev_want, prev_wrong = None, False
        for t in range(horizon):
            cells = []
            noted = []
            started = None          # the program the table runs from here
            executed = None
            stops = False           # a replayed `B $00` ran this row
            # "restore": what loads the filter pointer last this row, in
            # channel order -- a note's instrument, or a replayed `A`, which
            # tick 0 runs AFTER the note init (player.s "Execute tick 0 FX
            # after newnote init"; gplay.c:388 before :459).
            ptr = None
            for v in range(3):
                if t >= len(timeline[v]):
                    continue
                pos, n, p, r = timeline[v][t]
                key = (3 * g + v, pos)
                first = first_play.setdefault(key, n) == n
                note, ins, cmd, dat = patterns[p][4 * r:4 * r + 4]
                mine = plan.get(key, {}).get(r)
                if ins:
                    live[v] = ins
                if GT_FIRSTNOTE <= note <= GT_LASTNOTE and cmd != CMD_TONEPORTA:
                    rec = live[v] - instr_base
                    bits[v] = rec in routed
                    noted.append(v)
                    if rec in programs and not _skipped(skip, p, r):
                        # The pointer is loaded in channel order, so the
                        # last channel's program is the one that runs.
                        started = rec
                        res = programs[rec][1]
                        ptr = ("prog", rec, v)
                if mine is not None and not first:
                    # A replayed occurrence's own command: a `B` writes its
                    # value; the init's `A` runs a params row writing $00.
                    if mine[0] == CMD_SETFILTERCTRL:
                        executed = mine[1]
                        stops = stops or mine[1] == ILV_ROUTE_NOTHING
                    elif mode == "restore":
                        ptr = ("A", mine[1], v)
                    else:
                        executed = 0
                cells.append((v, key, r, first, cmd, dat, mine))
            if executed is not None:
                have = executed
            if started is not None:
                pb_want = programs[started][0]
            params_hit = mode == "params" and started is not None
            if params_hit:
                have = params[started]
                pb_have = pb_want
            elif mode == "shared":
                pb_have = pb_want   # its one block runs before any program
            elif mode == "restore" and ptr is not None:
                if ptr[0] == "A":
                    pb_have, have = a_info[ptr[1]][2], a_info[ptr[1]][1]
                    params_hit = True
                elif ptr[1] not in majority:
                    pb_have, have = programs[ptr[1]][0], params[ptr[1]]
                    params_hit = True
            mask = sum(1 << v for v in range(3) if bits[v])
            want = (res | mask) if mask else None
            if stops and want is not None:
                # A replay's `B $00` also stopped whatever program runs.
                stats["stopped_live"] += 1
            target = None
            if mode == "restore":
                if (ptr is not None and ptr[0] == "prog"
                        and ptr[1] in majority and pb_have != restore["pb"]):
                    # A majority note on a passband other than its own: its
                    # own command column takes an `A` to a copy of its
                    # program that opens with [PARAMS majority, want], so
                    # the passband and this row's union land together.
                    target = (ptr[1], [ptr[2]] + [v for v in range(3)
                                                  if v != ptr[2]], True)
                elif (ptr is None and pending is not None
                        and pb_have != restore["pb"]):
                    # Its own column was taken: the copy runs from the first
                    # free column of a later row while that program is still
                    # the one running -- the program restarted that late,
                    # which is counted (`late_restores`), not hidden.
                    target = (pending, noted + [v for v in range(3)
                                                if v not in noted], False)
                if ptr is not None:
                    pending = None
            if target is not None:
                rec, order, at_note = target
                value = want if want is not None else (res or ILV_EMPTY_UNION)
                free = [c for v in order for c in cells if c[0] == v
                        and c[3] and not c[4] and not c[5]
                        and c[6] is None]
                idx = restore["blocks"].get((rec, value))
                if (idx is None and free and restore["next"]
                        + restore["len"][rec] - 1 <= GT_MAX_FILT):
                    idx = restore["next"]
                    restore["blocks"][(rec, value)] = idx
                    a_info[idx] = (rec, value, restore["pb"])
                    restore["next"] += restore["len"][rec]
                if idx is not None and free:
                    _, key, r, *_rest = free[0]
                    plan.setdefault(key, {})[r] = (CMD_SETFILTERPTR, idx)
                    pb_have, have = restore["pb"], value
                    params_hit = True
                    stats["restores"] += 1
                    stats["late_restores"] += not at_note
                    pending = None
                elif at_note:
                    stats["restore_unplaceable"] += 1
                    pending = rec
            if pb_want is not None and pb_have != pb_want:
                stats["passband_late"] += 1
            if want != prev_want:
                stats["changes"] += 1
            wrong = (have & 0x0F) != 0 if want is None else have != want
            if wrong and params_hit:
                stats["lagged"] += 1
            elif wrong:
                # An empty union stops the program too: the original's
                # cutoff never moves while nothing is routed.
                value = want if want is not None else ILV_ROUTE_NOTHING
                order = noted + [v for v in range(3) if v not in noted]
                for v in order:
                    cell = next((c for c in cells if c[0] == v), None)
                    if cell is None:
                        continue
                    _, key, r, first, cmd, dat, mine = cell
                    # Every spelling takes a pattern's row 0 where its command
                    # column is empty: the tempo is written before this plan,
                    # so an empty cell is one no subtune's clock needs.
                    # ("restore" only, until Go_Go_Dash: its seven unplaceable
                    # changes were all row 0 cells.)
                    if (first and not cmd and not dat and mine is None):
                        plan.setdefault(key, {})[r] = (CMD_SETFILTERCTRL,
                                                       value)
                        have = value
                        stats["placed"] += 1
                        wrong = False
                        break
                if wrong and (want != prev_want or not prev_wrong):
                    stats["unplaceable"] += 1
            if wrong:
                stats["late_rows"] += 1
            prev_want, prev_wrong = want, wrong
    return plan, stats


def ilv_filter_routing_plan(sid: SidFile, det: Detection,
                            tracks: List[List[int]],
                            patterns: List[List[int]], instr_used: int,
                            multiplier: int, instr_base: int,
                            log=None,
                            skip: Optional[dict] = None,
                            hold: Optional[int] = None,
                            mute: bool = False
                            ) -> Optional[IlvRouting]:
    """The interleaved dialect's routing as `B` commands, or None.

    None -- and the caller keeps `_ilv_filter_entries` -- where the file has
    no interleaved filter, no record with a program, or no orderlist. See the
    block comment above `CMD_SETFILTERPTR` for the model and its two
    spellings; both are walked and the one leaving fewer rows wrong is kept
    (ties to "params", which writes no `CMD_SETFILTERPTR`).

    `skip` is `{pattern: rows}` of the notes that start no program
    (`ilv_filter_resume`); None leaves every filtered note starting its
    record's.
    """
    from ..patterns import MAX_PATTERNS, GT_FIRSTNOTE, GT_LASTNOTE
    if det.ilv_filter is None or len(tracks) < 3:
        return None
    programs = _ilv_programs(sid, det, instr_used, multiplier, hold=hold,
                             mute=mute)
    if sum(2 + len(s) for *_x, s in programs.values()) > ILV_SWEEP_BUDGET:
        programs = _ilv_programs(sid, det, instr_used, multiplier, level=1,
                                 hold=hold, mute=mute)
    if not programs:
        return None
    routed = _ilv_routed_records(sid, det, instr_used)
    # A `$87` start-cutoff marker (data byte, command 0) is a column the
    # routing may take: its `B` outranks the cutoff, which then falls back to
    # the previous note's. The walk reads a marker-free copy; the rows it
    # edits are the marked originals, so a marker nobody displaced survives.
    marked = patterns
    patterns = strip_start_cutoff_markers(patterns)
    groups = []
    for g in range(len(tracks) // 3):
        firsts = [_ilv_voice_rows(tracks[3 * g + v], patterns)
                  for v in range(3)]
        horizon = max(len(f) for f in firsts)
        groups.append((horizon, [_ilv_voice_rows(tracks[3 * g + v], patterns,
                                                 horizon) for v in range(3)]))

    # "params": each program's params row carries the union its notes most
    # often open on -- the static value that leaves the fewest lagged notes.
    opened: dict = {}
    for horizon, timeline in groups:
        live, bits = [0, 0, 0], [False, False, False]
        for t in range(horizon):
            started = None
            for v in range(3):
                if t >= len(timeline[v]):
                    continue
                _pos, _n, p, r = timeline[v][t]
                note, ins, cmd, _dat = patterns[p][4 * r:4 * r + 4]
                if ins:
                    live[v] = ins
                if GT_FIRSTNOTE <= note <= GT_LASTNOTE and cmd != CMD_TONEPORTA:
                    rec = live[v] - instr_base
                    bits[v] = rec in routed
                    if rec in programs and not _skipped(skip, p, r):
                        started = rec
            if started is not None:
                mask = sum(1 << v for v in range(3) if bits[v])
                opened.setdefault(started, Counter())[
                    programs[started][1] | mask] += 1
    params = {i: (opened[i].most_common(1)[0][0] if i in opened
                  else res | ILV_FILTER_ROUTING)
              for i, (_pb, res, _c, _s) in programs.items()}
    candidates = [("params", _ilv_routing_walk(
        groups, patterns, instr_base, routed, programs, "params", params,
        {}, None, skip))]

    # "shared": one passband for every program, set once per subtune by a
    # CMD_SETFILTERPTR on the last free non-zero row before its first routed
    # note. A subtune with no such row makes the spelling unavailable.
    passbands = {pb for pb, _r, _c, _s in programs.values()}
    # Programs open at CUTOFF here: cutoff, [modulate,] stop.
    init_index = sum(len(_cutoff_rows(c)) + len(s)
                     for _pb, _r, c, s in programs.values()) + 1
    if len(passbands) == 1 and init_index + 1 <= GT_MAX_FILT:
        init_row: dict = {}
        feasible = True
        for g, (horizon, timeline) in enumerate(groups):
            live = [0, 0, 0]
            free = None
            first_play: dict = {}
            for t in range(horizon):
                hit = False
                row_free = None
                for v in range(3):
                    if t >= len(timeline[v]):
                        continue
                    pos, n, p, r = timeline[v][t]
                    key = (3 * g + v, pos)
                    first = first_play.setdefault(key, n) == n
                    note, ins, cmd, dat = patterns[p][4 * r:4 * r + 4]
                    if ins:
                        live[v] = ins
                    if (GT_FIRSTNOTE <= note <= GT_LASTNOTE
                            and cmd != CMD_TONEPORTA
                            and live[v] - instr_base in routed):
                        hit = True
                    if first and r and not cmd and not dat and row_free is None:
                        row_free = (key, r)
                if hit:
                    if free is None:
                        feasible = False
                    else:
                        init_row[g] = (free[0], free[1], init_index)
                    break
                if row_free is not None:
                    free = row_free
            if not feasible:
                break
        if feasible:
            candidates.append(("shared", _ilv_routing_walk(
                groups, patterns, instr_base, routed, programs, "shared", {},
                init_row, None, skip)))
    # "restore": where the programs need different passbands, the MAJORITY
    # passband's programs open at CUTOFF -- so a `B` on their note rows is
    # never overwritten -- and keep the minority's params rows. A majority
    # note finding a passband other than its own (power-on's 0, or one a
    # minority program set) takes a CMD_SETFILTERPTR on its own command
    # column to a copy of its program opening [PARAMS majority, union]; the
    # `A` runs after the note's own pointer load, so the copy is what runs.
    restore = None
    if len(passbands) > 1:
        notes_by_pb = Counter()
        for i, seen in opened.items():
            notes_by_pb[programs[i][0]] += sum(seen.values())
        pb = max(sorted(notes_by_pb), key=lambda b: notes_by_pb[b])
        majority = frozenset(i for i, prog in programs.items()
                             if prog[0] == pb)
        base_len = sum(len(_cutoff_rows(c)) + len(s) + (i not in majority)
                       for i, (_pb, _r, c, s) in programs.items())
        if base_len <= GT_MAX_FILT:
            restore = {"pb": pb, "majority": majority, "next": base_len + 1,
                       "len": {i: 1 + len(_cutoff_rows(programs[i][2]))
                               + len(programs[i][3]) for i in majority},
                       "blocks": {}}
            candidates.append(("restore", _ilv_routing_walk(
                groups, patterns, instr_base, routed, programs, "restore",
                params, {}, restore, skip)))
    mode, (plan, stats) = min(
        candidates, key=lambda c: (c[1][1]["late_rows"]
                                   + c[1][1]["passband_late"],
                                   c[1][1]["placed"] + c[1][1]["inits"]
                                   + c[1][1]["restores"]))

    entries: List[tuple] = []
    pointers: dict = {}
    for i, (passband, res, cutoff, sweep) in programs.items():
        block = ([] if mode == "shared"
                 or (mode == "restore" and i in restore["majority"])
                 else [(FILT_SET_PARAMS | passband, params[i])])
        block += _cutoff_rows(cutoff)
        if len(entries) + len(block) + len(sweep) > GT_MAX_FILT:
            break
        pointers[i] = len(entries) + 1  # table steps are 1-based
        entries += block + _ilv_sweep_resolve(
            sweep, len(entries) + len(block) + 1)
    if mode == "shared":
        assert len(entries) + 1 == init_index, (len(entries), init_index)
        entries += [(FILT_SET_PARAMS | passbands.pop(), 0x00),
                    (FILT_STOP, 0x00)]
    if mode == "restore":
        assert len(entries) + 1 == min(restore["blocks"].values(),
                                       default=len(entries) + 1), entries
        for (i, value), idx in sorted(restore["blocks"].items(),
                                      key=lambda kv: kv[1]):
            _pb, _res, cutoff, sweep = programs[i]
            assert idx == len(entries) + 1, (idx, len(entries))
            entries.append((FILT_SET_PARAMS | restore["pb"], value))
            entries += _cutoff_rows(cutoff)
            entries += _ilv_sweep_resolve(sweep, len(entries) + 1)

    # Each pattern's occurrences, keyed as the walk keyed them; one copy per
    # distinct command set, and the unedited pattern kept for occurrences
    # wanting none.
    occurrences: dict = {}
    for ti, track in enumerate(tracks):
        for pos, b in enumerate(track):
            if b == 0xFF:           # patterns.GT_ORDER_RESTART: operand next
                break
            if b < MAX_PATTERNS and b < len(patterns):
                occurrences.setdefault(b, []).append((ti, pos))
    new_tracks = [list(t) for t in tracks]
    new_patterns = list(marked)
    clones = dropped = 0
    for p, occs in occurrences.items():
        sigs = {occ: tuple(sorted(plan.get(occ, {}).items())) for occ in occs}
        distinct = list(dict.fromkeys(sigs.values()))
        if distinct == [()]:
            continue
        keeper = (() if () in distinct
                  else Counter(sigs.values()).most_common(1)[0][0])
        number = {(): p}
        for sig in distinct:
            if not sig:
                continue
            edited = list(marked[p])
            displaced = [(r, edited[4 * r + 3]) for r, _cv in sig
                         if edited[4 * r + 2] == 0 and edited[4 * r + 3]
                         and GT_FIRST_NOTE <= edited[4 * r] <= GT_LAST_NOTE]
            for r, (cmd, value) in sig:
                edited[4 * r + 2], edited[4 * r + 3] = cmd, value
            # A `$87` start cutoff the `B` displaced moves to the note's first
            # hold row when that column is free: a row late rather than lost.
            for r, cut in displaced:
                nxt = 4 * (r + 1)
                if (nxt + 3 < len(edited) and edited[nxt] == GT_REST
                        and edited[nxt + 2] == 0 and edited[nxt + 3] == 0):
                    edited[nxt + 3] = cut
            if packed_pattern_size(pattern_rows(edited)) > PACKED_PATTERN_LIMIT:
                dropped += len(sig)
                number[sig] = p
            elif sig == keeper:
                new_patterns[p] = edited
                number[sig] = p
            elif len(new_patterns) >= MAX_PATTERNS:
                dropped += len(sig)
                number[sig] = p
            else:
                number[sig] = len(new_patterns)
                new_patterns.append(edited)
                clones += 1
        for ti, pos in occs:
            new_tracks[ti][pos] = number[sigs[(ti, pos)]]

    result = IlvRouting(new_tracks, new_patterns, entries, pointers, mode,
                        clones=clones, dropped=dropped,
                        **{k: stats[k] for k in ("changes", "placed", "inits",
                                                 "unplaceable", "lagged",
                                                 "late_rows", "restores",
                                                 "restore_unplaceable",
                                                 "late_restores",
                                                 "passband_late",
                                                 "stopped_live")})
    if log:
        log(f"ILV filter routing......: {mode}, {result.changes} change(s), "
            f"{result.placed} CMD_SETFILTERCTRL + {result.inits} "
            f"CMD_SETFILTERPTR, {result.unplaceable} unplaceable, "
            f"{result.lagged} lagged, {result.late_rows} row(s) late, "
            f"{clones} pattern copy(ies)"
            + (f", {result.restores} passband restore(s), "
               f"{result.late_restores} late, "
               f"{result.restore_unplaceable} unplaceable at the note, "
               f"{result.passband_late} row(s) on the wrong passband"
               if mode == "restore" else "")
            + (f", {result.stopped_live} live program(s) stopped by a "
               f"replayed B $00" if result.stopped_live else "")
            + (f", {dropped} DROPPED" if dropped else ""))
    return result


# Off, a routed-record union naming more than one voice refuses the clear, as
# before. Read at call time, so a test can short-circuit it.
CLASSIC_CLEAR_MULTI_VOICE = True
# Test seam: False leaves the multi-voice union's refused clears refused, as
# before voice 0's last write was read (tests/test_voice0_filter_clear.py).
VOICE0_CLEAR = True


def _classic_clearing_instruments(sid: SidFile, det: Detection,
                                  tracks: List[List[int]],
                                  patterns: List[List[int]],
                                  instr_base: int) -> set:
    """The classic dialect's own clear records that a Goattracker clear may carry.

    **THE CLASSIC PLAYER CLEARS THE FILTER WITH A RECORD, NOT WITH A VOICE
    MASK.** Its filter block (`FILTER_SHAPE`) runs every frame for a voice
    whose record has `FILTER_ENABLE_BIT` set and ends `LDA resctl,Y / STA
    $D417` -- so an enabled record whose resctl low nibble is 0 writes "route
    nothing" on every frame it plays. That is the mechanism behind Sanxion's
    original routing 0 for 12 of every 48 frames (107 writes of $00 against
    106 of $F2 over 9000 frames) and I_Ball's 270 unfiltered frames.
    `_filter_entries` used to skip those records as "nothing to hear"; they
    are the clear, and the ONLY records the player ever clears with -- an
    unfiltered record (bit $20 clear) skips the block and leaves $D417
    standing, so the interleaved rule of clearing on every exclusive
    unfiltered record over-fires here: on Sanxion it named records 3 and 10
    beside the player's 2, on Nemesis_the_Warlock records 6 and 13 where the
    player clears on none in the first 180 s.

    **THE ROUTING MASK IS THE RECORD'S, SO THE GATE READS THE MASK.** The
    same `LDA resctl,Y / STA $D417` that makes the clear a record makes the
    routing one: which voice the filter hears is the resctl low nibble of
    whatever record is playing, not the voice that plays it. The gate is
    therefore (a) the union of the routed records' low nibbles (bits 0-2)
    names exactly ONE voice, and (b) a clearing record is named on any voice
    at all. Both halves replaced a voice-naming gate copied from
    `_ilv_clearing_instruments` (one voice NAMES a routed record; the clear
    is played on no other voice), which is right for the interleaved
    dialect, whose mask belongs to the voice, and wrong here: Deep_Strike's
    routed record 5 is named on voices 0 and 1 and both route voice 0
    ($F1); Nemesis_the_Warlock's clear 9 is played on voice 2 while voice 1
    routes, and the ORIGINAL clears there too -- $D417 goes $F2 -> $00 at
    frame 13162 of a 900 s trace, past the 180 s window, and the new gate's
    conversion does it at 13169 (filtered frames over 900 s: original
    31064, old gate 44992, new 31070). The single-voice half of (a) is kept
    from the old gate, not re-derived: a two-voice union is the cross-voice
    race `CMD_SETFILTERCTRL` would have to model.

    Measured at v0.5.508 under presets at `-t 180` (filtered frames ours /
    original): Deep_Strike 8823 -> 2048 / 2048, Food_Feud 12344 -> 10126 /
    9956, Nineteen 8416 -> 8018 / 8016; I_Ball {7}, Sanxion {2} and
    Saboteur_II {5} unchanged (8725/8730, 7132/7133, 4696/4699 at v0.5.487).
    Auf_Wiedersehen_Monty's clear 14 and Nemesis' 9 change bytes and no
    register in the window: 14 is never struck in 900 s on either side, 9
    first at frame 13162. Dragons_Lair_Part_II and
    Delta_Mix-E-Load_loader ($3) and Bangkok_Knights ($5) route more than one
    voice and stay refused; Pandora's, Thundercats' and Bangkok_Knights' 14
    and Delta_Mix's 23 are never named.
    `tests/test_classic_clear_mask.py` pins the corpus sets.

    **A MULTI-VOICE UNION IS ADMITTED WHERE THE CLEAR IS THE SWEEPING VOICE'S
    OWN.** Knucklebusters ($6) and Lightforce ($7) route more than one voice
    and were refused wholesale as a cross-voice race. The race needs the clear
    played on a voice the routed records never touch: Knucklebusters' record 1
    sweeps voice 3 for 48 frames and the clear (record 0) is that voice's next
    note, so the original's `$D417` goes `$F4 -> $00` at frame 481 and back at
    529 (96-frame cycle) where ours kept routing for the 48 in between (3025
    of 8563 filtered frames the original does not have). So a union naming
    several voices clears with the records named on voices that ALSO name a
    routed record (`sweeping`), and on no other: Dragons_Lair_Part_II's clear
    23 is named on voice 3, which names no routed record, and admitted it
    dropped `band` 94% -> 32% (measured at 1c9d17c, `-t 180`). Knucklebusters_1
    `band` 65% -> 98%, `cut` 0.86 -> 1.00, filtered frames 8563 -> 5539 against
    5543, Lightforce `band` 98% -> 100%; the other subtunes do not move.
    `tests/test_classic_clear_multi_voice.py` pins it.
    """
    filt = det.filter
    if filt is None or not tracks:
        return set()
    data = sid.data
    routed, unrouted = set(), set()
    for i in range(max(det.instr_used - 1, 0)):
        base = filt.offset + i * det.instr_stride
        status = filt.status + i * det.instr_stride
        if base + 1 >= len(data) or status >= len(data):
            break
        if not data[status] & FILTER_ENABLE_BIT:
            continue
        (routed if data[base] & 0x0F else unrouted).add(i)
    if not routed or not unrouted:
        return set()
    mask = 0
    for i in routed:
        mask |= data[filt.offset + i * det.instr_stride] & 0x07
    if not mask:
        return set()
    per_voice = _instruments_named_per_voice(tracks, patterns, instr_base)
    if mask not in (0x01, 0x02, 0x04):
        # Records routing more than one voice: a clear is the END of the
        # sweep of the voice that plays it only where that voice also plays
        # a routed record. One played on a voice that never names a routed
        # record clears another voice's circuit (the original lets that
        # voice's own writes win the frame).
        if not CLASSIC_CLEAR_MULTI_VOICE:
            return set()
        sweeping = {v for v in range(3)
                    if any(i in per_voice[v] for i in routed)}
        return {i for i in unrouted
                if any(i in per_voice[v] for v in range(3))
                and all(v in sweeping for v in range(3)
                        if i in per_voice[v])}
    return {i for i in unrouted if any(i in per_voice[v] for v in range(3))}


def classic_voice0_clear_records(sid: SidFile, det: Detection,
                                 tracks: List[List[int]],
                                 patterns: List[List[int]],
                                 instr_base: int) -> set:
    """Clearing records the multi-voice gate refuses, which voice 0 may clear with.

    **THE PLAYER'S VOICE LOOP RUNS 2, 1, 0, SO VOICE 0'S FILTER WRITE IS THE
    FRAME'S LAST.** Its voice loop is `LDX $C503` (2) ... `DEX / BMI exit`
    (Dragons_Lair_Part_II `$C3F1`), and the filter block inside it stores
    `$D416`/`$D417` per voice (`$C3A4`, `$C3AA`): of the three voices that
    write a frame, the one with the lowest index writes last and stays. A
    clearing record (enabled, resctl route nibble 0: `$D417` := 0) played on
    voice 0 therefore always stands, whatever the other voices sweep;
    played on voice 1 or 2 it stands only where no lower voice writes in
    the same frame. `_classic_clearing_instruments` cannot say which, so for
    a union that routes several voices it admits only the clears of voices
    that also sweep and REFUSES the rest, and Goattracker's one global clear
    on the instrument would stamp out a circuit the player leaves
    (Dragons_Lair_Part_II: `band` 94% -> 32% admitted). The refusal costs the
    clears that DO stand: Dragons' record `$0A6C` is struck by all three
    voices together at eleven breaks of 43 frames, the original's `$D417`
    goes `$F2 -> $00` at the first frame (voice 0 writes last) and stays 0,
    and ours kept routing for the 470 frames.

    So the records the instrument-level gate refused that voice 0 names are
    cleared by a `CMD_SETFILTERPTR` to a one-program clear on voice 0's own
    note rows (`classic_filter_stop.voice0_clear_sites`) -- a command belongs
    to the voice's row, an instrument's filter program to every voice that
    names it. The program is `_strike_lag_head` and a stop: Dragons' block
    writes nothing on the fetch frame (D416/D417 written on the two frames
    after it, none on it, siddump of frames 2369-2371) and the chip's route
    goes to 0 a frame after the gate rises.
    Empty unless the union routes several voices: a one-voice mask admits its
    clears on every voice already.
    """
    filt = det.filter
    if filt is None or not tracks or not VOICE0_CLEAR:
        return set()
    data = sid.data
    routed, unrouted = set(), set()
    for i in range(max(det.instr_used - 1, 0)):
        base = filt.offset + i * det.instr_stride
        status = filt.status + i * det.instr_stride
        if base + 1 >= len(data) or status >= len(data):
            break
        if not data[status] & FILTER_ENABLE_BIT:
            continue
        (routed if data[base] & 0x0F else unrouted).add(i)
    if not routed or not unrouted:
        return set()
    mask = 0
    for i in routed:
        mask |= data[filt.offset + i * det.instr_stride] & 0x07
    if not mask or mask in (0x01, 0x02, 0x04):
        return set()
    per_voice = _instruments_named_per_voice(tracks, patterns, instr_base)
    admitted = _classic_clearing_instruments(sid, det, tracks, patterns,
                                             instr_base)
    return {i for i in unrouted
            if i in per_voice[0] and i not in admitted}


def _clamp_frames(start: int, step: int) -> int:
    """Frames the player accumulates before `cutoff,X` first reads >= $80.

    FILTER_SHAPE_CLAMP's `BMI` tests the value LOADED, before the add, so the
    frame that carries it to $80 or over still adds and writes; the next one
    skips both. 0 when the note starts negative (the block never writes
    $D416 at all), and capped at 256 -- a step of 0 never gets there."""
    c, n = start & 0xFF, 0
    while not c & 0x80 and n < 256:
        c = (c + step) & 0xFF
        n += 1
    return n


# Most frames of per-frame staircase `_clamped_block` will write: two rows a
# frame, and the whole filter table is `GT_MAX_FILT` (64) rows, of which the
# block spends three on params, start and stop. A clamp that takes longer to
# reach $80 (Thanatos' takes 32 frames) stops 2 frames short of it; the rest
# of the table is none of this block's to spend.
STAIRCASE_MAX_FRAMES = (GT_MAX_FILT - 3) // 2


def _frame_staircase(passband: int, resctl: int, start: int, step: int,
                     multiplier: int, frames: int) -> List[tuple]:
    """The clamped block for a step that is not a whole number per call.

    The player adds `step` once a frame and holds the value for the rest of it;
    a table row adds per CALL. `_filter_step_per_call` rounds `step / m` to a
    whole number, and `3 / 4` rounds to 1: a sweep 4/3 too fast (Thanatos,
    `cut` 1.12x, `cfrm` 65%). A one-call row of the whole step followed by a
    row holding the other `m - 1` calls is the same staircase exactly -- the
    chip sees the value the player writes, the frame it writes it -- for two
    rows a frame.

    The strike frame writes no cutoff (`_classic_sweep_block`: the fetch
    resets the accumulator without writing the chip), so it is a params row
    and `m - 1` held calls; the next frame's first call is a set-cutoff row
    carrying the first stepped value, and `frames - 1` staircase pairs follow.
    `2 * frames + 3` rows, which `STAIRCASE_MAX_FRAMES` keeps inside the
    table."""
    block = [(FILT_SET_PARAMS | passband, resctl), (multiplier - 1, 0x00),
             (FILT_SET_CUTOFF, (start + step) & 0xFF), (multiplier - 1, 0x00)]
    for _ in range(frames - 1):
        block.append((1, step & 0xFF))
        block.append((multiplier - 1, 0x00))
    block.append((FILT_STOP, 0x00))
    return block


def _clamped_block(passband: int, resctl: int, start: int, step: int,
                   per_call: int, multiplier: int = 1) -> List[tuple]:
    """Set params, set cutoff, modulate to the player's hold value, stop.

    **THE ENDPOINT IS KEPT, NOT THE CLOCK.** The player travels
    `frames * step` and then holds; a per-call step is `step / multiplier`
    rounded (`_filter_step_per_call`), so running it `frames * multiplier`
    calls lands somewhere the player never goes and HOLDS there for the rest
    of the note. Thanatos' record 3 at `-S4` steps 3 a frame from $20 to $80
    in 32 frames: 128 calls of +1 would hold $A0, 96 calls hold $80 and get
    there 8 frames early. The duration is the travel over the per-call step,
    split into $7F-call modulation rows."""
    block = [(FILT_SET_PARAMS | passband, resctl), (FILT_SET_CUTOFF, start)]
    frames = _clamp_frames(start, step)
    if not frames:
        # Already negative at note start: the player writes the start value to
        # its accumulator and never to $D416, so no cutoff can be said.
        return [block[0], (FILT_STOP, 0x00)]
    if per_call:
        signed = step - 256 if step >= 0x80 else step
        p = per_call - 256 if per_call >= 0x80 else per_call
        if multiplier > 1 and signed != p * multiplier:
            return _frame_staircase(
                passband, resctl, start, step, multiplier,
                min(frames, STAIRCASE_MAX_FRAMES))
        calls = max(1, round(frames * signed / p))
        while calls:
            n = min(calls, FILT_MODULATE)
            block.append((n, per_call))
            calls -= n
    block.append((FILT_STOP, 0x00))
    return block


def _sweep_rows(per_call: int, calls: Optional[int]) -> List[tuple]:
    """The classic sweep's modulation rows and the `FILT_STOP` that ends them.

    **THE PLAYER ADDS ITS STEP EVERY FRAME THE VOICE'S RECORD IS CURRENT, AND
    A $7F-CALL ROW IS NOT THAT LONG.** The accumulator is 8 bits and wraps, so
    a note longer than 127 calls keeps sweeping (Tarzan's record at frame
    3495: the original runs $22..$99, wraps, and runs on; ours held $79 for 65
    frames after its one row ran out). `calls` is `classic_sweep_calls`'
    length for the record, split into $7F rows exactly as `_clamped_block`
    splits a clamp; None is the single row every earlier version wrote.
    """
    if not calls:
        return [(FILT_MODULATE, per_call), (FILT_STOP, 0x00)]
    rows: List[tuple] = []
    while calls > 0:
        n = min(calls, FILT_MODULATE)
        rows.append((n, per_call))
        calls -= n
    rows.append((FILT_STOP, 0x00))
    return rows


# `_filter_step_per_call` rounds a per-frame step that does not divide by the
# multiplier to the nearest whole per-call one, floored at 1: Dragons_Lair_
# Part_II's record 0x12 steps 2 a frame at -S3, 2/3 a call, and ours stepped 1 a
# call, 3 a frame, 1.5x the player's rate (`cutoff_frame` 10%, `cutoff_sweep`
# 1.44x). A rounding off by more than this fraction of the step is replaced by
# the exact pattern of whole steps, repeated (`_fractional_period_rows`).
FRACTIONAL_SWEEP_TOLERANCE = 0.12


def _fractional_sweep_applies(step: int, multiplier: int) -> bool:
    """Whether `_filter_step_per_call` is off by more than
    FRACTIONAL_SWEEP_TOLERANCE of the player's per-frame step."""
    if not step or multiplier < 2:
        return False
    signed = step - 256 if step >= 0x80 else step
    per_call = _filter_step_per_call(step, multiplier)
    p = per_call - 256 if per_call >= 0x80 else per_call
    return abs(signed - p * multiplier) > FRACTIONAL_SWEEP_TOLERANCE * abs(signed)


def _fractional_period_rows(step: int, multiplier: int) -> List[tuple]:
    """Rows of ONE period of the exact per-call pattern.

    The player's `step` a frame as whole per-call steps whose running sum is
    `floor(k * step / multiplier)` (2 a frame at -S3 is 0, +1, +1), over the
    `multiplier / gcd(step, multiplier)` calls after which it repeats."""
    from math import gcd
    m = max(1, multiplier)
    signed = step - 256 if step >= 0x80 else step
    period = m // gcd(abs(signed), m)
    travel = signed * period // m
    steps = [((k * travel) // period) - (((k - 1) * travel) // period)
             for k in range(1, period + 1)]
    return _run_length_rows([x & 0xFF for x in steps])


def _strike_lag_head(passband: int, resctl: int, m: int) -> List[tuple]:
    """`m` held calls, then the params row: `filter_strike_lag`'s head.

    **THE PLAYER'S $D417 WRITE SITS IN THE EFFECTS SECTION TOO, SO A STRIKE
    FRAME LEAVES THE ROUTING WHERE IT WAS.** Saboteur_II's store
    (`STA $D417` at $F433) is reached by the same non-fetch path as the
    cutoff accumulator's: a note's fetch call jumps over it (`$F097` ...
    `JMP $F480`), so the record's resonance/routing byte reaches the chip a
    frame after the strike -- the filter circuit opens a frame late on a
    filtered note and closes a frame late on an unfiltered follower's
    clearing record. Traced on the original (siddump, 12585 frames): all 400
    routing edges stand exactly one frame after the voice's gate-on edge
    (300 of 300 on each side checked), where ours wrote the params ON the
    strike call (0 calls). A held-calls row writes no register, so the head
    spends the strike frame's `m` calls holding and writes the params on the
    first call of the next frame, wherever in the frame the strike fell
    (`3 <= phase + m <= 5` for every phase of `m = 3`)."""
    return [(m, 0x00), (FILT_SET_PARAMS | passband, resctl)]


def _classic_sweep_block(passband: int, resctl: int, cutoff: int,
                         per_call: int, multiplier: int,
                         calls: Optional[int],
                         step: Optional[int] = None,
                         window: int = 0,
                         loop_at: Optional[int] = None,
                         lag: bool = False) -> List[tuple]:
    """Set params, hold the strike frame, set the FIRST swept value, modulate.

    **THE PLAYER NEVER WRITES A NOTE'S START CUTOFF TO $D416.** A fetch frame
    skips the effects section the filter block sits in, and the fetch
    resets the voice's accumulator (`LDA #cutoff / STA acc,X`) without
    writing the chip: the first value the chip sees is `cutoff + step`, a
    frame after the strike. Sanxion $B3DE (traced with `siddump -w` on
    $B55B,X): strike frame `8C00` held, next frame `1C00`, then `3800` ...
    `8C00`, five steps in a six-frame gap. A `[params][set-cutoff start]`
    head writes `start` on the strike call, so every strike paid the swing
    to the start value and back (`8C00 -> 0000 -> 1C00` for the player's
    `8C00 -> 1C00`): `cutoff_sweep` 1.179 on Sanxion, 1.20 on
    Auf_Wiedersehen_Monty, 1.27 on Knucklebusters.

    The pointer is set on the strike call and its first row runs on that
    call without moving the chip (gplay.c:265-275), so `multiplier` params
    rows hold the strike frame, the next one is combined with the set-cutoff
    row, and that row carries the first stepped value. One frame's worth of
    modulation moved into the set, so the rows run `multiplier` calls fewer
    (at least one).

    **A STEP THAT DOES NOT DIVIDE BY THE MULTIPLIER RUNS AS A LOOP.** Where
    `loop_at` (the 1-based table step this block starts on) is given, every
    gap of the record ends on a strike or a placed stop (`SweepLengths.free`),
    so the sweep needs no length: the set row carries exactly one frame of the
    player's travel (`cutoff + step`) and the rows are the exact pattern,
    `$FF` jumping back to the first of them. Dragons_Lair_Part_II's record
    0x12 (2 a frame at -S3, 0x200 on the chip a frame, traced on the original
    and ours: `cutoff_frame` 10% -> 93%, `cutoff_sweep` 1.44 -> 1.00). A record
    that is not free keeps the rounded rate and its sized length.

    **ONE MECHANISM WITH THE EXACT WINDOWS.** `window` (`exact_step`, a sized
    sweep whose strikes share one call phase) is tried first and keeps what it
    measured on Knucklebusters; the loop covers the free records it does not
    take (Dragons' strikes are not on one phase, and its sweep needs no
    length)."""
    m = max(1, multiplier)
    block = [(FILT_SET_PARAMS | passband, resctl)] * (m + 1)
    if lag:
        block = _strike_lag_head(passband, resctl, m)
    if window and step and calls and exact_step.fractional(step, m):
        # The multiplier does not divide the player's per-frame step: the
        # first swept value is one whole frame's step and the rows after it
        # keep the frame's total (`exact_step.exact_step_rows`).
        signed = step - 256 if step >= 0x80 else step
        block.append((FILT_SET_CUTOFF, (cutoff + signed) & 0xFF))
        return (block + exact_step.exact_step_rows(
            step, m, max(1, calls - m), window) + [(FILT_STOP, 0x00)])
    if (loop_at is not None and step is not None
            and _fractional_sweep_applies(step, m)):
        block.append((FILT_SET_CUTOFF, (cutoff + step) & 0xFF))
        return (block + _fractional_period_rows(step, m)
                + [(FILT_STOP, loop_at + len(block))])
    block.append((FILT_SET_CUTOFF, (cutoff + per_call * m) & 0xFF))
    return block + _sweep_rows(per_call, max(1, calls - m) if calls else calls)


def _best_sweep_length(gaps: List[tuple]) -> Optional[int]:
    """The length in calls that errs least over a record's occurrences.

    `gaps` is (calls to the voice's next note, whether that note's record
    leaves the filter alone). Running short of a gap holds the cutoff where
    the player kept sweeping; running past it is an error only where the next
    note does not restart or replace the program -- an unfiltered record, or
    the end of the orderlist. The sum of both errors is convex and piecewise
    linear with its knots at the gaps, so the minimum is at one of them
    (the smaller on a tie).

    **WHERE MOST OF THE GAPS ARE STOPS, THAT MINIMUM IS THE WRONG ONE.** The
    absolute error is minimised at the weighted median, and a record that
    mostly ends on an unfiltered follower has a right-skewed spread of gaps:
    the median sits at the short mode and the conversion sweeps half what the
    player does. Nemesis' record 2 has 54 gaps of 32 calls, 34 of 64, 4 of
    96 and 13 of 128 (91 of 105 end on an unfiltered follower): the median is
    32 and `cutoff_sweep` read 0.500. For such a record the length is the
    smallest one at which the travel the player made and ours did not (the
    longer gaps' shortfall) is paid for by the travel ours makes past the
    stops, `sum(max(g - L, 0) for the gaps that end filtered) + sum(g - L for
    the stops) <= 0`: the sweeps' total matches the player's, which is what
    `cutoff_sweep` scores (0.500 -> 0.887, measured at v0.5.550). Held to a
    stop MAJORITY because the same rule on every record moved Sanxion 1.100
    -> 1.364 and Dragons_Lair_Part_II 0.835 -> 0.736, and so did each other
    global variant tried (stops' mean, half-weighted shortfall, a cap at the
    next strike on any voice). **THAT WAS THE START VALUE, NOT THE GAP**
    (measured at 2b50aee): on Sanxion the player sweeps gap-1 steps and
    holds, and the conversion's extra travel came from writing the note's
    start cutoff to $D416 on every strike, which the player never does
    (`_classic_sweep_block`). With the start hidden a longer length no longer
    costs a visible swing per strike."""
    best = None
    for length in sorted({g for g, _ in gaps}):
        cost = sum(max(g - length, 0) + (max(length - g, 0) if stop else 0)
                   for g, stop in gaps)
        if best is None or cost < best[0]:
            best = (cost, length)
    if best is None:
        return None
    if 2 * sum(1 for _, stop in gaps if stop) <= len(gaps):
        return best[1]

    def shortfall(length: int) -> int:
        return sum((g - length) if stop else max(g - length, 0)
                   for g, stop in gaps)

    lo, hi = 1, max(g for g, _ in gaps)
    while lo < hi:
        mid = (lo + hi) // 2
        if shortfall(mid) <= 0:
            hi = mid
        else:
            lo = mid + 1
    return lo


def classic_sweep_calls(tracks: List[List[int]], patterns: List[List[int]],
                        filtered: set, instr_base: int, row_calls: int,
                        instr_row_calls: Optional[dict] = None) -> dict:
    """{record: calls its sweep should run} from the orderlists' own notes.

    A record's sweep lasts from the note that strikes it to the next note on
    the same voice, whatever that note is: the same record restarts it
    (`filt.cutoff` is loaded at every fetch), another filtered record's
    program replaces it, and an unfiltered record leaves the cutoff where it
    stood -- which Goattracker's single global program cannot do, so the
    length is a compromise (`_best_sweep_length`). A tie (`CMD_TONEPORTA`)
    strikes nothing. A voice's last note in the pass has no next note and is
    left out, as is a record no row names (it keeps the one $7F row).

    The gap is in rows, times the record's row length in calls: the START
    subtune's (`InstrumentRowCalls.start_rows`, the drum sweep's choice and for
    the same reason -- one table serves every subtune), else the shortest it
    is ever played at, else the file's `row_calls`. `filtered` is the records
    `_filter_entries` gave a pointer.
    """
    from ..patterns import GT_FIRSTNOTE, GT_LASTNOTE
    per_record: dict = {}
    start = getattr(instr_row_calls, "start_rows", None) or {}
    for track in tracks:
        live = 1                    # player.s: every voice starts on instr 1
        events: List[tuple] = []    # (row index, record or None, calls/row)
        for t, (_pos, _n, p, r) in enumerate(_ilv_voice_rows(track, patterns)):
            note, ins, cmd, _dat = patterns[p][4 * r:4 * r + 4]
            if ins:
                live = ins
            if GT_FIRSTNOTE <= note <= GT_LASTNOTE and cmd != CMD_TONEPORTA:
                rc = (start.get(live) or (instr_row_calls or {}).get(live)
                      or row_calls or 1)
                events.append((t, live - instr_base, rc))
        for (t0, rec, rc), (t1, nxt, _rc) in zip(events, events[1:]):
            if rec in filtered:
                per_record.setdefault(rec, []).append(
                    ((t1 - t0) * rc, nxt not in filtered))
    out = {}
    for rec, gaps in per_record.items():
        length = _best_sweep_length(gaps)
        if length:
            out[rec] = length
    return out


def _free_running_block(passband: int, resctl: int, per_call: int,
                        at: int, hold_calls: int = 1) -> List[tuple]:
    """Set params, then modulate forever; no set-cutoff row at all.

    For an accumulator nothing resets (`FilterInfo.free_running`): every note
    of a filtered record continues the sweep from where the last left it, so
    a SET_CUTOFF row would reset it on every note, which the player never
    does. player.s `mt_nextfiltstep` takes a $FF row's jump on the same call
    the modulation row runs out, so `[7F step][FF back]` adds `step` on every
    call with no gap, wrapping at 8 bits as the player's `ADC` does. `at` is
    the 1-based table step this block starts on.

    `hold_calls` is how many calls a pointer set to the block's first row
    steps nothing (`free_running_fetch_holds`): each params row is one call
    (gplay.c:265-270), so the head is that many params rows and the loop
    jumps back to the modulation row after them. The original's hold is a
    frame without a step, which is `multiplier` calls, not one."""
    hold_calls = max(1, hold_calls) if per_call else 1
    block = [(FILT_SET_PARAMS | passband, resctl)] * hold_calls
    if per_call:
        block += [(FILT_MODULATE, per_call), (FILT_STOP, at + hold_calls)]
    else:
        block.append((FILT_STOP, 0x00))
    return block


def sfx_drum_hit_lattice(entries: List[tuple], start: int, multiplier: int,
                         period: int) -> Optional[tuple]:
    """(call of the first hit, calls between hits) of the drum loop at `start`.

    Read off the LAID-OUT wavetable rather than derived from the options that
    wrote it, because the hit's first call is not one formula: the plain loop
    opens with a whole frame of the record's own note (`multiplier` calls) and
    the second-note prologue opens on the noise itself, and what the filter
    program has to line up with is where the noise actually lands. Calls are
    counted from the record's first wavetable row, which is also the first
    call its filter program runs (the instrument loads both pointers on the
    note's tick 0, and neither table steps until the next call; gplay.c:388-389
    and :519-522).

    None unless three bursts of noise are seen at an even spacing of exactly
    `period * multiplier` calls: a record whose hits do not sit on that lattice
    (a prologue longer than one period, a table cut short by its budget) is
    one the filter program must not guess about.
    """
    wanted = period * multiplier
    if wanted <= 0 or not 1 <= start <= len(entries):
        return None
    idx, call, hit_before, starts = start, 0, False, []
    for _ in range(8 * (len(entries) + 8) + 64):
        if not 1 <= idx <= len(entries):
            return None
        left, right = entries[idx - 1]
        if left == WAVE_JUMP:
            if not right:
                break
            idx = right
            continue
        delay = 1 <= left <= WAVE_MAX_DELAY
        hit = left == (WAVE_NOISE_GATEOFF | 0x01) and right > WAVE_NOTE_KEEP
        if hit and not hit_before:
            starts.append(call)
        if not delay:           # a delay holds the waveform it follows
            hit_before = hit
        call += left + 1 if delay else 1
        idx += 1
        if len(starts) >= 3:
            break
    if len(starts) < 3 or starts[0] < 1:
        return None
    if starts[1] - starts[0] != wanted or starts[2] - starts[1] != wanted:
        return None
    return starts[0], wanted


def _run_length_rows(steps: List[int]) -> List[tuple]:
    """Modulation rows for per-call steps: one row per run, at most $7F calls."""
    rows: List[tuple] = []
    for step in steps:
        step &= 0xFF
        if rows and rows[-1][1] == step and rows[-1][0] < FILT_MODULATE:
            rows[-1] = (rows[-1][0] + 1, step)
        else:
            rows.append((1, step))
    return rows


def _sfx_bandpass_block(passband: int, blip: int, resctl: int, cutoff: int,
                        step: int, multiplier: int, period: int,
                        first_hit: int, at: int,
                        spike: int = -1) -> List[tuple]:
    """A drum record's filter program with the drum's one-frame blip in it.

    **THE BLIP LIVES IN THE RECORD'S OWN PROGRAM, NOT BEHIND A WAVETABLE
    `CMD_SETFILTERPTR`.** Goattracker has one filter pointer for the whole
    tune, so a pointer jump from the drum would abandon whatever sweep the
    program was running (and a sweep on another voice with it) and could not
    come back to it: nothing records where the accumulator stood. A program
    that carries the blip itself loses nothing. It is a loop, because the
    player's drum is -- one hit every `period` frames from the note's start,
    on a counter zeroed there -- and because the original's sweep does not stop
    after the table's longest modulation step: `[set][blip][restore][sweep]
    [jump]`, the jump taking no call (gplay.c:256-260).

    The blip is `FILT_SET_PARAMS | blip` for `multiplier` calls (one frame),
    then the record's own passband back. A params row with no cutoff row
    beside it leaves the cutoff alone (gplay.c:265-275), so the sweep's value
    runs through the blip; **the drum's own `$D416` write (the `$60` in
    Nineteen) is NOT carried.** Restoring the cutoff after it takes an
    ABSOLUTE `FILT_SET_CUTOFF` whose value differs at every hit of a note, and
    a looped restore can only be one constant. See
    `tests/test_sfx_drum_bandpass.py` for the row count of the unrolled
    alternative against the table's `GT_MAX_FILT`.

    The two calls the params rows take do not modulate, so the sweep would fall
    two steps short every period. The period's whole travel (`period * step`,
    mod 256) is therefore spread over the `period * multiplier - 2` calls that
    do, the remainder going on the LAST calls so each period ends exactly where
    the player's would; the run before the first hit keeps the table's usual
    per-call step.
    """
    m = max(1, multiplier)
    calls = period * m
    n_bp = m - 1                    # rest of the hit frame, still bandpass
    n_tail = calls - m - 1          # the rest of the period, restored
    signed = step - 256 if step >= 0x80 else step
    total = period * signed
    n_mod = n_bp + n_tail
    q, r = divmod(total, n_mod)
    each = [q] * (n_mod - r) + [q + 1] * r
    per_call = _filter_step_per_call(step, m)
    if spike >= 0 and m == 1 and first_hit == 1 and period > 2:
        # The SHADOW-form drum (IK+, `find_sfx_drum_shadow_spike`): a note holds
        # one hit and the player restarts its accumulator at the note, so the
        # first hit is written out -- the strike frame held (the player never
        # writes a note's start cutoff, `_classic_sweep_block`), the hit's own
        # `$D416` spike on the blip call, the first stepped value (two steps
        # down: the hit frame's step is the one the spike hides) on the
        # restore call, then the sweep. Later hits of a long note fall
        # through to the loop below, without the spike.
        block = [(FILT_SET_PARAMS | passband, resctl),
                 (FILT_SET_PARAMS | blip, resctl),
                 (FILT_SET_CUTOFF, spike & 0xFF),
                 (FILT_SET_PARAMS | passband, resctl),
                 (FILT_SET_CUTOFF, (cutoff + 2 * per_call) & 0xFF)]
        block += _run_length_rows([per_call] * (calls - 2))
        loop_at = at + len(block)
        n_bp = 0
        n_tail = calls - 2
        total = period * (step - 256 if step >= 0x80 else step)
        q, r = divmod(total, n_tail)
        each = [q] * (n_tail - r) + [q + 1] * r
        block.append((FILT_SET_PARAMS | blip, resctl))
        block.append((FILT_SET_PARAMS | passband, resctl))
        block += _run_length_rows(each)
        block.append((FILT_STOP, loop_at))
        return block
    block: List[tuple] = [(FILT_SET_PARAMS | passband, resctl),
                          (FILT_SET_CUTOFF, cutoff)]
    block += _run_length_rows([per_call] * (first_hit - 1))
    loop_at = at + len(block)
    block.append((FILT_SET_PARAMS | blip, resctl))
    block += _run_length_rows(each[:n_bp])
    block.append((FILT_SET_PARAMS | passband, resctl))
    block += _run_length_rows(each[n_bp:])
    block.append((FILT_STOP, loop_at))
    return block


def _sfx_bandpass_exact_block(passband: int, blip: int, resctl: int,
                              cutoff: int, step: int, period: int,
                              first_hit: int, at: int, blip_cutoff: int,
                              limit: int) -> Optional[List[tuple]]:
    """The drum record's filter program frame for frame at -S1, or None.

    `_sfx_bandpass_block` leaves two things wrong where the sweep is the
    classic accumulator (Pandora, traced with `siddump` against the original,
    `-t 180`, `$D416` / `$D418` per frame):

    * it opens `[params][set start cutoff]`, which writes the note's START
      cutoff on the first call -- the player never does (`_classic_sweep_block`:
      the fetch resets the accumulator without writing the chip, the first
      value the chip sees is `cutoff + step` a frame after the strike), and
    * it spreads the period's travel over the calls its params rows leave
      free, so every call but the hit's steps `-6` where the player steps `-4`
      and the sweep runs two steps behind for the rest of the note.

    The player's frames are simple: the accumulator steps every frame and the
    drum's fire block overwrites ONE of them -- `$D416 <- blip_cutoff` and the
    blip passband -- without touching the accumulator, so the frame after the
    hit shows `cutoff + n * step` for the hit's call `n`. A params row
    followed by a set-cutoff row is ONE call (gplay.c:265-275), so a hit is
    `[params blip][set blip_cutoff]`, the restore is `[params passband][set
    cutoff + n * step]`, and the rest of the period's calls are modulation.
    The restore value differs at every hit, so the hits are unrolled over the
    accumulator's cycle: it is back where it started after
    `256 / gcd(256, period * step)` hits, and a `$FF` jump closes the loop
    (it takes no call, gplay.c:256-260). None where `limit` rows do not hold
    one cycle, or where the shape's own premises fail (`period` under 3).

    Derived from the player's bytes alone: `period`, `step`, `cutoff`, the
    blip's passband and its `$D416` immediate are all read off the file.
    """
    from math import gcd
    if period < 3 or first_hit < 1:
        return None
    signed = step - 256 if step >= 0x80 else step
    travel = (period * signed) & 0xFF
    cycle = 256 // gcd(256, travel) if travel else 1
    hold = (FILT_SET_PARAMS | passband, resctl)
    block: List[tuple] = [hold]
    if first_hit > 1:
        # The first swept value is not hidden by a hit: it is set outright
        # on call 2, then the run to the first hit.
        block += [hold, (FILT_SET_CUTOFF, (cutoff + signed) & 0xFF)]
        block += _run_length_rows([step] * (first_hit - 2))
    loop_at = at + len(block)
    for k in range(cycle):
        call = first_hit + 1 + k * period      # the hit's call; the strike is 0
        block += [(FILT_SET_PARAMS | blip, resctl),
                  (FILT_SET_CUTOFF, blip_cutoff & 0xFF),
                  (FILT_SET_PARAMS | passband, resctl),
                  (FILT_SET_CUTOFF, (cutoff + call * signed) & 0xFF)]
        block += _run_length_rows([step] * (period - 2))
        if len(block) + 1 > limit:
            return None
    block.append((FILT_STOP, loop_at))
    return block


def _sfx_bandpass_prefix_block(passband: int, blip: int, resctl: int,
                               cutoff: int, step: int, period: int,
                               first_hit: int, at: int, blip_cutoff: int,
                               limit: int) -> Optional[List[tuple]]:
    """The exact program for as many hits as the table holds, then a loop.

    `_sfx_bandpass_exact_block` needs the accumulator's whole cycle in rows,
    `256 / gcd(256, period * step)` hits at five rows each: Trans-Atlantic's
    -8 a frame over a 6-frame period is 16 hits, 80 rows, against the 58 its
    table has left; Nineteen's two records are 32 and 128 hits, I_Ball's 128.
    Those fell back to `_sfx_bandpass_block`, whose spread loop steps every
    call by the average and so puts the cutoff on the wrong value on most
    frames of a note (Trans-Atlantic `cutoff_frame` .867 -> .661 with the
    option on), while its band-pass frame was right (`passband_agree` .848 ->
    .998).

    A note is only as long as the program runs from its strike, and the
    player's drum counts hits from that strike, so the first hits are the
    ones every note reaches. They are written exactly, as
    `_sfx_bandpass_exact_block` writes them, for as many as `limit` holds with
    the closing loop; the loop then continues the hits that are left with the
    one thing that needs no absolute cutoff, the call's own step:

        [params blip]        the hit's call: band-pass, cutoff as it stands
        [params passband]    the restore call: the same cutoff, passband back
        [modulate 1 x 3*step]  the first swept call: acc(m+2) = acc(m-1) + 3*step
        [modulate period-3 x step]
        [$FF jump to the loop]

    Neither params row modulates (gplay.c:265-275), so those two calls hold
    the cutoff of the call before; every other call of the period is the
    player's own value and the period ends where the player's does, with no
    absolute row to differ at each hit. The two held calls differ from the
    player's cutoff (the drum's `blip_cutoff`, the restore's accumulator), and
    `blip_cutoff` is not carried in the loop, which no absolute-free row can.

    None where no hit fits (the loop alone would start from the strike's
    unknown cutoff), or `period` is under 3.
    """
    if period < 3 or first_hit < 1:
        return None
    signed = step - 256 if step >= 0x80 else step
    hold = (FILT_SET_PARAMS | passband, resctl)
    block: List[tuple] = [hold]
    if first_hit > 1:
        block += [hold, (FILT_SET_CUTOFF, (cutoff + signed) & 0xFF)]
        block += _run_length_rows([step] * (first_hit - 2))
    run = _run_length_rows([step] * (period - 2))
    tail = [(FILT_SET_PARAMS | blip, resctl), (FILT_SET_PARAMS | passband, resctl),
            (1, (3 * step) & 0xFF)]
    tail += _run_length_rows([step] * (period - 3))
    hits = 0
    while len(block) + 4 + len(run) + len(tail) + 1 <= limit:
        call = first_hit + 1 + hits * period    # the hit's call; the strike is 0
        block += [(FILT_SET_PARAMS | blip, resctl),
                  (FILT_SET_CUTOFF, blip_cutoff & 0xFF),
                  (FILT_SET_PARAMS | passband, resctl),
                  (FILT_SET_CUTOFF, (cutoff + call * signed) & 0xFF)]
        block += run
        hits += 1
    if not hits:
        return None
    loop_at = at + len(block)
    block += tail
    block.append((FILT_STOP, loop_at))
    return block


class SfxBlips(dict):
    """`sfx_bandpass_plan`'s {record: (blip passband, first hit call)}, plus
    the one switch the table builder reads off it: `share` splits the rows
    the prefix blocks may use evenly between them (`_prefix_share_pool`).
    An attribute rather than a parameter for the reason `SweepLengths` carries
    its own: `_filter_entries` has six callers that thread the plan through."""
    share = False


def sfx_bandpass_plan(sid: SidFile, det: Detection, filter_ptrs: dict,
                      wave_entries: List[tuple], wave_starts: List[int],
                      lead: int, multiplier: int,
                      share: bool = False) -> dict:
    """{record index: (blip passband, first hit call)} for the drum records.

    A record qualifies when all of: the file's drum block sets a passband for
    its frame (`find_sfx_drum_bandpass`) that differs from the filter's own;
    the filter is the plain set-cutoff-then-sweep block (not the clamped or
    free-running one, whose programs are not a single sweep to put a loop
    around); the record carries effect bit `$80`; it has a filter program of
    its own (`filter_ptrs`, which already excludes records routing no voice);
    and the wavetable laid out for it really is a regular drum loop
    (`sfx_drum_hit_lattice`). Everything else keeps the program it had.
    """
    filt = det.filter
    if (filt is None or filt.free_running or filt.clamp or not filter_ptrs
            or det.sfx_pitch < 0 or det.sfx_period <= 0
            or det.instr_stride <= 0):
        return {}
    blip, _cutoff = find_sfx_drum_bandpass(sid)
    if blip < 0 or blip == filt.passband:
        return {}
    data = sid.data
    plan = SfxBlips()
    plan.share = share
    for i in sorted(filter_ptrs):
        eff_at = det.instr_start + i * det.instr_stride + 7
        if eff_at >= len(data) or not data[eff_at] & 0x80:
            continue
        if i + lead >= len(wave_starts):
            continue
        lattice = sfx_drum_hit_lattice(wave_entries, wave_starts[i + lead],
                                       multiplier, det.sfx_period)
        if lattice is None:
            continue
        plan[i] = (blip, lattice[0])
    return plan


def free_running_start(tracks: List[List[int]], patterns: List[List[int]],
                       start: int, log=None):
    """Seed Goattracker's cutoff with the free-running accumulator's file byte.

    `_free_running_block` has no set-cutoff row, because a row there would
    reset the sweep on every note; the player's accumulator is initialised
    once, by the file (`FilterInfo.cutoff`, Sigma_Seven's `$84A1` = $08),
    and Goattracker's `filtercutoff` powers on at 0. Measured on Sigma_Seven
    (presets, -t 180): the original's first cutoff write is $0A (the file's
    $08 + one step), ours was $02, and the whole sweep ran 8 behind the
    original's for the first 400 frames.

    A `CMD_SETFILTERCUTOFF` on row 0 of each subtune's entry pattern is the
    once-only spelling: gplay.c runs the filter step BEFORE the channels, so
    the call that fetches row 0 writes the old 0, the command then sets
    `start`, and the next call's first sweep step writes `start + step`.

    Row 0 only, never over an occupied command column (the subtune's
    `CMD_SETTEMPO` owns it, CLAUDE.md) and only on a pattern played once at
    its position (no repeat prefix). A pattern the song enters elsewhere is
    CLONED, so the command cannot fire mid-song; past `_SONG_MAX_PATTERNS`
    the subtune is left unseeded and counted. Returns (patterns, tracks,
    placed, skipped), new lists.
    """
    patterns = [list(p) for p in patterns]
    tracks = [list(t) for t in tracks]
    placed = skipped = 0
    uses = Counter(b for t in tracks for b in _pattern_bytes(t))
    for s in range(len(tracks) // 3):
        done = False
        for v in range(3):
            tr = tracks[3 * s + v]
            at = _entry_position(tr)
            if at is None:
                continue
            number = tr[at]
            if number >= len(patterns) or len(patterns[number]) < 4:
                continue
            if patterns[number][2] != 0:
                continue                      # the tempo's (or another) column
            if uses[number] > 1:
                if len(patterns) >= _SONG_MAX_PATTERNS:
                    continue
                patterns.append(list(patterns[number]))
                uses[number] -= 1
                number = len(patterns) - 1
                uses[number] = 1
                tr[at] = number
            patterns[number][2] = CMD_SETFILTERCUTOFF
            patterns[number][3] = start & 0xFF
            placed += 1
            done = True
            break
        if not done:
            skipped += 1
    if log and (placed or skipped):
        log(f"Free-running filter start: cutoff ${start:02X} on {placed} "
            f"subtune(s) via CMD_SETFILTERCUTOFF"
            + (f"; {skipped} left unseeded (no free row-0 command column)"
               if skipped else ""))
    return patterns, tracks, placed, skipped


def _pattern_bytes(track: List[int]):
    """Pattern numbers an orderlist names (operands of $FF excluded)."""
    skip = False
    for b in track:
        if skip:
            skip = False
        elif b == 0xFF:
            skip = True
        elif b < 0xD0:
            yield b


def _entry_position(track: List[int]):
    """Index of the first pattern byte, or None when a repeat prefix ($D1-$DF,
    which plays it more than once) or a restart comes first."""
    for i, b in enumerate(track):
        if b == 0xD0 or 0xE0 <= b < 0xFF:
            continue                           # no-op repeat / transpose
        return i if b < 0xD0 else None
    return None


# `STA`-free fetch tail of the classic player: the end of the note-fetch path
# (instrument byte list exhausted -> advance the track position), whose JMP is
# the fetch frame's only way out (`tests/test_filter_fetch_hold.py`).
_FETCH_TAIL = "C9 FF D0 08 A9 00 9D ?? ?? FE ?? ?? 4C ?? ??"
_FETCH_TAIL_JMP = 12            # offset of the 4C within _FETCH_TAIL
_FILTER_BLOCK_LEN = 26          # FILTER_SHAPE's length, up to `STA $D417`
# `INC counter,X / DEX / BMI +3 / JMP loop`: the voice loop counts X DOWN, so
# voice 0 runs last and its `STA $D416` is the one the chip keeps.
_VOICE_LOOP_DOWN = "FE ?? ?? CA 30 03 4C ?? ??"
# How many rows before its event a hold may be written when the event's own
# command column is taken (a tie's is `CMD_TONEPORTA 00`).
FETCH_HOLD_BACK = 3


def free_running_fetch_hold_voice(sid: SidFile) -> Optional[int]:
    """The voice whose note FETCH frame skips the free-running filter block,
    or None when the player is not read that way.

    Sigma_Seven's fetch path ends `JMP $8347` (`$8197`), past the filter
    block at `$8304-$831E`, so on the frame a voice fetches an event it does
    not step the cutoff. The voices run X = 2, 1, 0 (`DEX / BMI`), so voice
    0's `STA $D416` is the one that stays, and voice 0's fetch frames are
    the cutoff's holds. Read from the bytes: the block, a fetch tail lying
    before it whose every JMP lands past it, and the descending voice loop
    after it. Anything else (After_8, Rikky and Mr_Meaner carry no fetch tail
    of this spelling) returns None and gets no hold.
    """
    data = sid.data
    at = search_file(data, FILTER_SHAPE)
    if at <= -1:
        return None
    end = at + _FILTER_BLOCK_LEN
    tails, j = [], 0
    while True:
        k = search_file(data[j:], _FETCH_TAIL)
        if k <= -1:
            break
        k += j
        if k >= at:
            break
        tails.append(data[k + _FETCH_TAIL_JMP + 1]
                     | data[k + _FETCH_TAIL_JMP + 2] << 8)
        j = k + 1
    if not tails or any(t < sid.to_address(end) for t in tails):
        return None
    if search_file(data[end:], _VOICE_LOOP_DOWN) <= -1:
        return None
    return 0


def _fetch_hold_pattern(pattern: List[int], instr: int, running: int,
                        ptr_of: dict, back: int, ties: bool = True) -> tuple:
    """One pass of one pattern from one entry state: (writes, skips, instr,
    running). `writes` is the frozenset of (row, filter pointer) wanted, a
    `CMD_SETFILTERPTR` to the params row of the instrument the event plays;
    `skips` the (row, reason) owed a hold and not given one.

    An event is a row the player FETCHES: a tie or a KEYOFF. A new note
    already holds, because its instrument loads the filter pointer and the
    next call runs the table's params row, which steps nothing
    (gplay.c:265-275); a tie skips the instrument load (gplay.c:354) and a
    KEYOFF has none, so neither does. The hold goes on the event's own row
    where its command column is free, else on the nearest free row within
    `back` rows before it, never before the previous event (it would be that
    event's). Row 0 is allowed: the subtune's clock was written before this
    pass runs and an occupied column is never taken. A one-shot leaves the
    channel's running command as it was, so only a row entered with no
    running command takes one."""
    n = 0
    while 4 * n + 3 < len(pattern) and pattern[4 * n] != 0xFF:
        n += 1
    rows = []
    for r in range(n):
        note, named, cmd, data = pattern[4 * r:4 * r + 4]
        if named:
            instr = named
        rows.append((note, cmd, data, running, instr))
        if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
            running = cmd if cmd <= 4 else 0      # a new note resets it
        elif cmd <= 4:
            running = cmd
    writes, skips = set(), set()
    last_event = -1
    for r, (note, cmd, data, _run, eff) in enumerate(rows):
        tie = (ties and GT_FIRST_NOTE <= note <= GT_LAST_NOTE
               and cmd == CMD_TONEPORTA and data == 0)
        if note == GT_KEYOFF or tie:
            ptr = ptr_of.get(eff, 0)
            if ptr:
                for c in range(r, max(r - back, last_event + 1, 0) - 1, -1):
                    if rows[c][1] == 0 and rows[c][3] == 0:
                        writes.add((c, ptr))
                        break
                else:
                    skips.add((r, "no free row"))
        if note != GT_REST:
            last_event = r
    return frozenset(writes), frozenset(skips), instr, running


def _fetch_hold_plan(tracks: List[List[int]], patterns: List[List[int]],
                     ptr_of: dict, voice: Optional[int], back: int,
                     ties: bool = True) -> tuple:
    """(plan, skipped): `plan` maps (track index, orderlist position) to the
    (row, pointer) writes every visit of that position agrees on, for the
    tracks of `voice` only; `skipped` counts the (position, row) pairs owed
    a hold that got none, by reason. Walked as `_rest_reseed_plan` walks
    (instrument 1 and no running command before any row, transposes
    skipped, a repeat is that many visits, the restart lapped once)."""
    plan: dict = {}
    missed: set = set()
    for ti, track in enumerate(tracks):
        if voice is not None and ti % 3 != voice:
            continue
        end = track.index(0xFF) if 0xFF in track else len(track)
        restart = track[end + 1] if end + 1 < len(track) else None
        laps = [range(0, end)]
        if restart is not None and restart < end:
            laps.append(range(restart, end))
        instr, running = 1, 0
        for lap in laps:
            repeat = 1
            for pos in lap:
                b = track[pos]
                if 0xE0 <= b < 0xFF:
                    continue
                if 0xD0 <= b < 0xE0:
                    repeat = b - 0xD0 + 1
                    continue
                if b >= len(patterns):
                    repeat = 1
                    continue
                for _ in range(repeat):
                    want, skips, instr, running = _fetch_hold_pattern(
                        patterns[b], instr, running, ptr_of, back, ties)
                    key = (ti, pos)
                    missed |= {(key, row, why) for row, why in skips}
                    if key in plan and plan[key] != want:
                        missed |= {(key, row, "disagree")
                                   for row, _ in plan[key] ^ want}
                        want = plan[key] & want
                    plan[key] = want
                repeat = 1
    skipped: dict = {}
    for _key, _row, why in missed:
        skipped[why] = skipped.get(why, 0) + 1
    return plan, skipped


def free_running_fetch_holds(tracks: List[List[int]],
                             patterns: List[List[int]], ptr_of: dict,
                             voice: Optional[int] = 0,
                             back: int = FETCH_HOLD_BACK,
                             log=None, ties: bool = True) -> tuple:
    """(patterns, tracks, written): a `CMD_SETFILTERPTR` to the params row of
    the instrument's own block on every tie and KEYOFF `voice` plays, so the
    free-running cutoff holds for one call at each of the voice's events.

    The player does not step the accumulator on a fetch frame, and the
    original's is the only sweep nothing resets: a missed hold is a step
    the conversion takes that the original does not, 2 on the cutoff for
    ever (`FilterInfo.free_running`; Sigma_Seven held on 128 of its first
    3563 frames, the conversion's new notes on 80). `ptr_of` maps an
    instrument number to its 1-based filter pointer, 0 for none. Changed
    patterns and tracks are COPIES; a pattern shared with another voice, or
    wanted differently at another position, is cloned and only the
    `voice`'s positions repointed (same length, same place). Past
    `_SONG_MAX_PATTERNS` or `PACKED_PATTERN_LIMIT` a position keeps its old
    rows, counted."""
    plan, skipped = _fetch_hold_plan(tracks, patterns, ptr_of, voice, back,
                                     ties)
    occurrences: dict = {}
    for ti, track in enumerate(tracks):
        for pos, b in enumerate(track):
            if b == 0xFF:               # patterns.GT_ORDER_RESTART: operand next
                break
            if b < _SONG_MAX_PATTERNS and b < len(patterns):
                occurrences.setdefault(b, []).append((ti, pos))
    new_tracks = [list(t) for t in tracks]
    new_patterns = list(patterns)
    written = clones = dropped = 0
    for p, occs in occurrences.items():
        sigs = {occ: tuple(sorted(plan.get(occ, frozenset()))) for occ in occs}
        distinct = list(dict.fromkeys(sigs.values()))
        if distinct == [()]:
            continue
        keeper = (() if () in distinct
                  else Counter(sigs.values()).most_common(1)[0][0])
        number = {(): p}
        for sig in distinct:
            if not sig:
                continue
            edited = list(patterns[p])
            for r, value in sig:
                edited[4 * r + 2], edited[4 * r + 3] = CMD_SETFILTERPTR, value
            if packed_pattern_size(pattern_rows(edited)) > PACKED_PATTERN_LIMIT:
                dropped += len(sig)
                number[sig] = p
            elif sig == keeper:
                new_patterns[p] = edited
                number[sig] = p
                written += len(sig)
            elif len(new_patterns) >= _SONG_MAX_PATTERNS:
                dropped += len(sig)
                number[sig] = p
            else:
                number[sig] = len(new_patterns)
                new_patterns.append(edited)
                clones += 1
                written += len(sig)
        for ti, pos in occs:
            new_tracks[ti][pos] = number[sigs[(ti, pos)]]
    if log and (written or skipped or dropped):
        log(f"Filter fetch hold.......: CMD_SETFILTERPTR on {written} "
            f"row(s), {clones} pattern copy(ies)"
            + "".join(f", {n} {why}" for why, n in sorted(skipped.items()))
            + (f", {dropped} DROPPED (pattern table / packed size)"
               if dropped else ""))
    return new_patterns, new_tracks, written


# ---------------------------------------------------------------------------
# Delta's free-running second accumulator (`FilterInfo.slow`)
# ---------------------------------------------------------------------------
#
# Delta writes `$D416 = saw,X + base,X`. The sawtooth is reset at every note
# FETCH of its voice and steps by a record byte on every other frame; `base,X`
# is a second accumulator that nothing resets, stepped every `reload + 1`
# non-fetch frames by a second record byte. A fetch frame writes no cutoff and
# does not tick the slow counter (its path never reaches the filter block), so
# the slow clock reads 11.25 frames where it counts 9 ticks. The pair is a
# deterministic machine driven by nothing but the row length, so the cutoff
# deltas of a voice that keeps one filtered record repeat exactly (Delta s12:
# 45 frames). `_delta_deltas` runs that machine from the record's own bytes;
# the converter never reads the trace.

DELTA_LOOP_FRAMES = 4000         # frames the model runs when looking for the loop
DELTA_LOOP_MAX_PERIOD = 128      # longest loop (frames) looked for
_ORDERLIST_MAX = 254             # gcommon.h MAX_SONGLEN


@dataclass
class FilterLoop:
    """One voice's free-running cutoff loop: where it plays and what it is.

    `rows` are the loop's modulation rows (calls, step). With `through_params`
    the loop's jump lands on its params row, so the params call is one of the
    loop's own calls (a step of 0): it saves the row a rotation of the loop
    would otherwise split a run for. `entry` is the pattern (a clone of the
    voice's entry pattern) whose row 0 starts the loop with
    `CMD_SETFILTERPTR`, and `seeder` the pattern whose row 0 seeds the cutoff.
    """
    instrument: int            # original index whose own filter block is left out
    subtune: int
    voice: int
    rows: list
    through_params: bool
    seed: int
    passband: int
    resctl: int
    frames: int                # the loop's length in frames
    entry: int = -1
    seeder: int = -1

    @property
    def size(self) -> int:
        """Table rows: params, the modulation rows, the jump."""
        return len(self.rows) + 2

    def block(self, start: int) -> List[tuple]:
        """The table rows, the first of which is 1-based table step `start`."""
        return ([(FILT_SET_PARAMS | self.passband, self.resctl)] + self.rows
                + [(FILT_STOP, start if self.through_params else start + 1)])


def _delta_deltas(saw_step: int, slow_step: int, period: int, counter: int,
                  base: int, fetches: set, frames: int) -> list:
    """The cutoff hi byte after each frame t of a voice whose first fetch is
    frame 0 and which fetches on the frames in `fetches`; None before the
    first write.

    `period` is the reload byte (the counter underflows every period + 1 ticks).
    """
    saw = 0
    out: list = []
    cur = None
    for t in range(frames):
        if t in fetches:                 # a fetch frame: reset, no write, no tick
            saw = 0
        else:
            saw = (saw + saw_step) & 0xFF
            cur = (saw + base) & 0xFF
            counter -= 1
            if counter < 0:
                counter = period
                base = (base + slow_step) & 0xFF
        out.append(cur)
    return out


def _delta_loop_period(co: list):
    """(frames in the loop, its per-frame cutoff deltas, the cutoff after the
    frame BEFORE the first write on the loop's own cycle), or None.

    The first write (frame 1) comes from the power-on cutoff, not from the
    loop, so the loop's delta for that frame is its periodic extension; the
    value it implies for frame 0 is what the seed must put in the register.
    """
    n = len(co)
    if n < 4 or co[1] is None:
        return None
    delta = [None, None] + [(co[t] - co[t - 1]) & 0xFF for t in range(2, n)]
    for p in range(1, DELTA_LOOP_MAX_PERIOD + 1):
        if all(delta[t] == delta[t + p] for t in range(2, n - p)):
            loop = [delta[1 + p + j] for j in range(p)]
            return p, loop, (co[1] - loop[0]) & 0xFF
    return None


def _call_steps(delta: int, calls: int) -> List[int]:
    """One frame's signed cutoff step split over its `calls` play calls."""
    signed = delta - 256 if delta >= 0x80 else delta
    q, r = divmod(signed, calls)
    return [(q + (1 if i < r else 0)) & 0xFF for i in range(calls)]


def _voice_instruments(track: List[int], patterns: List[List[int]]) -> set:
    """Instrument numbers the patterns an orderlist plays select."""
    used: set = set()
    for number in set(_pattern_bytes(track)):
        if number < len(patterns):
            pat = patterns[number]
            used.update(pat[k] for k in range(1, len(pat), 4) if pat[k])
    return used


def _voice_fetch_rows(track: List[int], patterns: List[List[int]],
                      count: int) -> Optional[List[bool]]:
    """For the first `count` rows the orderlist plays (repeats unrolled, the
    restart followed), whether the row FETCHES an event: a note or a gate
    marker fetches, `GT_REST` is the hold row between events. None where a row
    is anything else (a row the model has no reading for) or the first row
    does not fetch."""
    flags: List[bool] = []
    i, reps, hops = 0, 1, 0
    while len(flags) < count:
        if i >= len(track):
            return None
        b = track[i]
        if b == 0xFF:
            hops += 1
            if hops > 8 or i + 1 >= len(track):
                return None
            i = track[i + 1]
            continue
        if 0xD0 <= b < 0xE0:
            reps, i = b - 0xD0 + 1, i + 1
            continue
        if b >= 0xE0:
            i += 1
            continue
        if b >= len(patterns):
            return None
        for _ in range(reps):
            pat = patterns[b]
            for r in range(0, len(pat), 4):
                note = pat[r]
                if note == 0xFF:
                    break
                if note == GT_REST:
                    flags.append(False)
                elif GT_FIRST_NOTE <= note <= GT_LAST_NOTE or note in (
                        GT_KEYOFF, 0xBF):
                    flags.append(True)
                else:
                    return None
        reps, i, hops = 1, i + 1, 0
    return flags[:count] if flags[0] else None


def _loop_entry(track: List[int]):
    """(index of the entry pattern, plays of it) for an orderlist that is
    `[Dn] P ... FF 00`, else None. A restart anywhere but 0 is declined: the
    loop-back would replay the clone."""
    if len(track) < 4 or track[-2] != 0xFF or track[-1] != 0:
        return None
    if 0xFF in track[:-2]:
        return None
    if track[0] < 0xD0:
        return 0, 1
    if 0xD0 <= track[0] < 0xE0 and track[1] < 0xD0:
        return 1, track[0] - 0xD0 + 1
    return None


def delta_record_model(sid: SidFile, det: Detection, record: int, voice: int,
                       track: List[int], patterns: List[List[int]],
                       ticks: List[int]) -> Optional[list]:
    """`_delta_deltas` for original record `record` played by `voice` along
    `track`: the cutoff hi byte after each frame from the voice's first fetch
    (frame 0), from the player's own bytes and the gate's tick frames."""
    filt, data, stride = det.filter, sid.data, det.instr_stride
    flags = _voice_fetch_rows(track, patterns, len(ticks))
    if flags is None:
        return None
    fetches = {ticks[r] - ticks[0] for r, f in enumerate(flags) if f}
    return _delta_deltas(
        data[filt.offset + record * stride + 1],
        data[sid.to_offset(filt.slow[2] + record * stride)],
        data[sid.to_offset(filt.slow[1] + record * stride)],
        data[sid.to_offset(filt.slow[0] + voice)],
        data[sid.to_offset(filt.addend + voice)], fetches,
        min(DELTA_LOOP_FRAMES, ticks[-1] - ticks[0]))


def _gate_ticks(sid: SidFile, subtune: int, row_calls: int, multiplier: int,
                frames: int) -> Optional[List[int]]:
    """The original's fetch frame of each row of `subtune` (one row a tick),
    for about `frames` frames, or None.

    The JMP-form gate's own schedule (`call_phase.jmp_gate_ticks`), taken only
    where our rows ARE its ticks to the call (`row_calls * reload == (counter
    reload + 1) * (reload + 1) * multiplier`, the rule `first_row_deltas`
    applies): then a row's frame in the original is a fixed lag from ours and
    the lag does not drift.
    """
    from . import arpeggio as _arp, call_phase as _cp, tempo as _tempo
    cells = _cp.jmp_gate_cells(sid)
    reload = _tempo.outer_gate_skip(sid, subtune)
    init = _arp._init_cells(sid, subtune)
    if cells is None or not reload or init is None or not row_calls:
        return None
    try:
        cell, ctr, ctr_reload = (init[1](a) for a in cells)
    except LookupError:
        return None
    if row_calls * reload != (ctr_reload + 1) * (reload + 1) * multiplier:
        return None
    ticks = _cp.jmp_gate_ticks(cell, reload, ctr, ctr_reload, frames)
    return ticks if len(ticks) > 8 else None


# The seam a test turns off to measure the song without the loop.
DELTA_FILTER_LOOP = True


def delta_filter_loop_plan(sid: SidFile, det: Detection,
                           tracks: List[List[int]],
                           patterns: List[List[int]], multiplier: int,
                           subtune_row_calls: tuple, lead: int,
                           instr_used: int, log=None) -> Optional[FilterLoop]:
    """The free-running cutoff loop of a filtered record only one voice plays.

    Declined unless (everything the model assumes, each checked):
      * the player is Delta's (`FilterInfo.slow`, a sawtooth array written only
        by the sweep and one reset to 0 -- the fetch) and the packed song
        starts on gt2reloc's default startup row (`call_phase.onset_position`);
      * a record with the filter and slow-clock status bits (`$A0`) is played
        by exactly ONE voice of ONE subtune, which plays no other filtered
        record, whose row 0 selects it, in a whole-frame row length;
      * the machine repeats (`_delta_loop_period`) in a loop that fits the
        table.
    Timing is derived, not scanned: row 0 executes on call `c0 =
    STARTUP_RESET_CALLS + default startup row` (`call_phase`), the loop's
    first modulation call is `c0 + 2` (the command, then the params call), and
    the original's first cutoff write is the frame after the fetch our first
    onset sits on (`_loop_rows`).
    """
    filt = det.filter
    if (not DELTA_FILTER_LOOP or filt is None or not filt.addend
            or not filt.slow or not filt.saw or multiplier < 2):
        return None
    from . import call_phase as _cp
    if _cp.onset_position() is None:      # the default startup row is not established
        return None
    data = sid.data
    lo, hi = filt.saw & 0xFF, filt.saw >> 8
    if len(_stores_to(data, filt.saw, 1)) != 2:
        return None
    if search_file(data, f"A9 00 9D ?? ?? 9D {lo:02X} {hi:02X}") <= -1:
        return None                      # the fetch's reset is not read: no model
    stride = det.instr_stride
    wanted = FILTER_ENABLE_BIT | 0x80
    filtered = {i + lead + 1 for i in range(max(instr_used - 1, 0))
                if filt.status + i * stride < len(data)
                and data[filt.status + i * stride] & FILTER_ENABLE_BIT}
    for i in range(max(instr_used - 1, 0)):
        base = filt.offset + i * stride
        at = filt.status + i * stride
        if base + 1 >= len(data) or at >= len(data):
            break
        if data[at] & wanted != wanted or not data[base] & 0x0F:
            continue
        gt = i + lead + 1
        users = [(k, v) for k in range(len(tracks) // 3) for v in range(3)
                 if gt in _voice_instruments(tracks[3 * k + v], patterns)]
        if len(users) != 1:
            continue
        k, v = users[0]
        rivals: set = set()
        for w in range(3):
            rivals |= _voice_instruments(tracks[3 * k + w], patterns) & filtered
        if rivals != {gt} or k >= len(subtune_row_calls):
            continue
        calls = subtune_row_calls[k]
        ticks = _gate_ticks(sid, k, calls, multiplier, DELTA_LOOP_FRAMES)
        if ticks is None:
            continue
        track = tracks[3 * k + v]
        found = _loop_entry(track)
        if found is None:
            continue
        number = track[found[0]]
        if (number >= len(patterns) or len(patterns[number]) < 4
                or patterns[number][1] != gt or patterns[number][2]
                or patterns[number][3]):
            continue
        co = delta_record_model(sid, det, i, v, track, patterns, ticks)
        found = _delta_loop_period(co) if co else None
        if found is None:
            if log:
                log(f"Filter loop.............: record {gt} has no loop of "
                    f"{DELTA_LOOP_MAX_PERIOD} frames or less")
            continue
        period, deltas, co0 = found
        rows, through, seed = _loop_rows(multiplier, deltas, co0)
        if len(rows) + 2 > GT_MAX_FILT:
            continue
        loop = FilterLoop(instrument=i, subtune=k, voice=v, rows=rows,
                          through_params=through, seed=seed,
                          passband=filt.passband, resctl=data[base],
                          frames=period)
        if log:
            log(f"Filter loop.............: record {gt} subtune {k} voice {v}"
                f": {period}-frame loop, {len(rows)} rows"
                + (", params call inside the loop" if through else "")
                + f", cutoff seed ${seed:02X}")
        return loop
    return None


def _loop_rows(multiplier: int, deltas: list, co0: int):
    """(modulation rows, through_params, seed) of the loop, phased to the
    packed song's call grid.

    Row 0's tick 0 is call `c0 = STARTUP_RESET_CALLS + default startup row`.
    The command executes on it, the params row on `c0 + 1`, the first
    modulation on `c0 + 2`. Our first onset is on frame `(c0 + ONSET_CALL) //
    multiplier` and the original's first write one frame after its fetch, so
    loop slot 0 (frame 1's first call) is call `n0`; the first modulation call
    applies slot `rho = (c0 + 2 - n0) mod len`. The `n0 - (c0 + 2)` calls
    before slot 0 are the loop's own last slots, so the seed is the register
    the loop implies at slot 0, less those steps.
    """
    from . import call_phase as _cp
    m = multiplier
    c0 = _cp.STARTUP_RESET_CALLS + _cp.default_startup_calls(m)
    n0 = m * ((c0 + _cp.ONSET_CALL) // m + 1)
    steps: List[int] = []
    for d in deltas:
        steps += _call_steps(d, m)
    n = len(steps)
    rho = (c0 + 2 - n0) % n
    sigma = (rho - 1) % n                  # the slot the params call occupies
    ahead = steps[rho:] + steps[:rho]      # slots in the order the loop plays them
    before = n0 - (c0 + 2)                 # calls that run ahead of slot 0
    seed = (co0 - sum(ahead[:before])) & 0xFF
    if steps[sigma] == 0:
        return _run_length_rows(ahead[:n - 1]), True, seed
    return _run_length_rows(ahead), False, seed


def _once_through(tracks: List[List[int]], patterns: List[List[int]],
                  index: int, command: int, data: int) -> Optional[int]:
    """Give orderlist `tracks[index]` a clone of its entry pattern that plays
    ONCE, carrying `command data` on row 0, and return the clone's number.

    `[Dn] P ... FF 00` becomes `C [D(n-1)] P ... [Dn] P ... FF a`: the restart
    `a` lands on the copy of the body that follows, so the command fires on
    the first play only and the subtune's own restart never replays it. None
    (and nothing changed) where the orderlist is not that shape, the entry
    row-0 command column is taken, or a limit is reached."""
    track = tracks[index]
    found = _loop_entry(track)
    if found is None or len(patterns) >= _SONG_MAX_PATTERNS:
        return None
    at, plays = found
    number = track[at]
    if (number >= len(patterns) or len(patterns[number]) < 4
            or patterns[number][2] or patterns[number][3]):
        return None
    remaining = plays - 1
    rest = ([] if remaining == 0 else [number] if remaining == 1
            else [0xD0 + remaining - 1, number])
    head = [len(patterns)] + rest + track[at + 1:-2]
    new = head + track[:-2] + [0xFF, len(head)]
    if len(new) > _ORDERLIST_MAX:
        return None
    clone = list(patterns[number])
    clone[2], clone[3] = command, data
    patterns.append(clone)
    tracks[index] = new
    return len(patterns) - 1


def place_filter_loop(tracks: List[List[int]], patterns: List[List[int]],
                      loop: FilterLoop):
    """(tracks, patterns) with the loop's start and seed written, or None.

    Both commands fire ONCE (`_once_through`). The start is `CMD_SETFILTERPTR`
    on row 0 of the clone of the loop's voice's entry pattern (Delta s12
    restarts at frame 3842, 17 frames into a 45-frame loop, so a replay would
    re-phase it). The seed is `CMD_SETFILTERCUTOFF` on row 0 of another
    voice's clone -- never a pattern that carries a subtune's
    `CMD_SETTEMPO` -- and it too must not replay: a re-seed mid-loop would
    offset the cutoff for the rest of the tune. The pointer's data byte is a
    placeholder until `start_filter_loop`.
    """
    base = loop.subtune * 3
    tracks = [list(t) for t in tracks]
    patterns = [list(p) for p in patterns]
    loop.entry = _once_through(tracks, patterns, base + loop.voice,
                               CMD_SETFILTERPTR, 0x01)
    if loop.entry is None:
        return None
    clock = set()
    for s in range(len(tracks) // 3):
        ref = _first_pattern(tracks[3 * s])
        if ref is not None:
            clock.add(tracks[3 * s][ref])
    for w in (2, 1, 0):
        if w == loop.voice:
            continue
        found = _loop_entry(tracks[base + w])
        if found is None or tracks[base + w][found[0]] in clock:
            continue
        loop.seeder = _once_through(tracks, patterns, base + w,
                                    CMD_SETFILTERCUTOFF, loop.seed)
        if loop.seeder is not None:
            return tracks, patterns
    return None


def _first_pattern(track: List[int]):
    """Index of the first byte naming a pattern (a repeat prefix skipped)."""
    for i, b in enumerate(track):
        if b < 0xD0:
            return i
        if b == 0xFF:
            return None
    return None


def start_filter_loop(patterns: List[List[int]], loop: FilterLoop,
                      start: int) -> None:
    """Point the loop's entry pattern at the table row its block starts on."""
    patterns[loop.entry][3] = start & 0xFF


def _filter_entries(sid: SidFile, det: Detection, instr_used: int,
                    lead: int = 1, multiplier: int = 1,
                    clearing_instruments: set | None = None,
                    sfx_blips: dict | None = None,
                    sweep_calls: dict | None = None,
                    loop: Optional["FilterLoop"] = None):
    """(entries, pointers) for the filter table, or ([], {}) when unreadable.

    `loop` (`delta_filter_loop_plan`) leaves its record's own block out and
    holds back `loop.size` rows of the table for the loop's block, which the
    caller appends.

    `sweep_calls` (`classic_sweep_calls`) sizes the classic sweep: see
    `_sweep_rows`. A table too small for the sized sweeps is built again
    with the records that wrote the same rows sharing one block, then with
    the costliest sizes given back (`_fit_sized_sweeps`), and only then
    without them, which is the table every earlier version wrote.
    """
    if (exact_step.EXACT_FRAME_STEP and sweep_calls and multiplier > 1
            and det.filter is not None and not det.filter.free_running
            and not det.filter.clamp
            and any(exact_step.wanted(
                sweep_calls, i, sid.data[det.filter.offset
                                         + i * det.instr_stride + 1],
                multiplier, _filter_step_per_call(
                    sid.data[det.filter.offset + i * det.instr_stride + 1],
                    multiplier)) for i in sweep_calls
                    if det.filter.offset + i * det.instr_stride + 1
                    < len(sid.data))):
        # A sized classic sweep keeps the player's per-frame step where the
        # table affords it (`exact_step`): the first window that fits, truest
        # first, shared or not. Where no window fits, the table is the one
        # every earlier version wrote.
        for share in (False, True):
            for window in exact_step.EXACT_STEP_WINDOWS:
                entries, pointers, overflowed = _filter_entries_once(
                    sid, det, instr_used, lead, multiplier,
                    clearing_instruments, sfx_blips, sweep_calls,
                    share=share, exact_window=window, loop=loop)
                if not overflowed:
                    return entries, pointers
    entries, pointers, overflowed = _filter_entries_once(
        sid, det, instr_used, lead, multiplier, clearing_instruments,
        sfx_blips, sweep_calls, loop=loop)
    if overflowed:
        shared = _fit_sized_sweeps(
            sid, det, instr_used, lead, multiplier, clearing_instruments,
            sfx_blips, sweep_calls, loop=loop)
        if shared is not None:
            return shared
        if sweep_calls:
            entries, pointers, _ = _filter_entries_once(
                sid, det, instr_used, lead, multiplier, clearing_instruments,
                sfx_blips, None, loop=loop)
    return entries, pointers


def _lift_free_sweeps(sid: SidFile, det: Detection, instr_used: int,
                      lead: int, multiplier: int,
                      clearing_instruments: set | None,
                      sfx_blips: dict | None, sizes: dict, free,
                      loop: Optional["FilterLoop"] = None) -> dict:
    """`sizes` with each group of records that write one program given the
    group's longest length, for the records in `free`.

    A record whose every gap ends on a filtered strike sweeps exactly as
    well at any length from its longest gap up (`SweepLengths`), so the
    records sharing a program (equal blocks unsized: the same resonance
    and step) can share one sized block too. Star_Paws' five programs were
    13 blocks of 6 to 13 rows, 88 rows in all; as five they are 39."""
    free = {rec for rec in free if rec in sizes}
    if len(free) < 2:
        return sizes
    _entries, pointers, _ov = _filter_entries_once(
        sid, det, instr_used, lead, multiplier, clearing_instruments,
        sfx_blips, None, share=True, loop=loop)
    groups: dict = {}
    for rec in free:
        if rec in pointers:
            groups.setdefault(pointers[rec], []).append(rec)
    lifted = dict(sizes)
    for recs in groups.values():
        longest = max(sizes[rec] for rec in recs)
        for rec in recs:
            lifted[rec] = longest
    return lifted


def _fit_sized_sweeps(sid: SidFile, det: Detection, instr_used: int,
                      lead: int, multiplier: int,
                      clearing_instruments: set | None,
                      sfx_blips: dict | None, sweep_calls: dict | None,
                      loop: Optional["FilterLoop"] = None):
    """(entries, pointers) of the first table that fits, or None.

    **A TABLE OVER `GT_MAX_FILT` ROWS USED TO DROP RECORDS, THEN ALL SIZES.**
    Every classic record wrote its own block, though records of one
    resonance and step write the same rows: Star_Paws' 13 filtered records
    are five distinct programs unsized, and its table (6 rows a record at
    multiplier 2) held 10 of the 13, the other three never got a pointer;
    sized, it needed 88 rows of 64, so the sizes were thrown away too and
    its sweeps ran 127 calls where the player runs 190-250
    (`cutoff_sweep` 0.790). Here a record whose block equals an earlier one
    takes that block's pointer, and where the sized table still does not fit
    the sizes that cost rows are given back, the costliest first (the most
    rows past the first), until it does. A record sized to one $7F row costs
    no more rows than an unsized one, so those keep their size.
    """
    sizes = dict(sweep_calls) if sweep_calls else None
    m = max(1, multiplier)
    if sizes:
        sizes = _lift_free_sweeps(
            sid, det, instr_used, lead, multiplier, clearing_instruments,
            sfx_blips, sizes, getattr(sweep_calls, "free", ()), loop=loop)
    while True:
        entries, pointers, overflowed = _filter_entries_once(
            sid, det, instr_used, lead, multiplier, clearing_instruments,
            sfx_blips, sizes, share=True, loop=loop)
        if not overflowed:
            return entries, pointers
        if not sizes:
            return None
        extra = {rec: -(-max(1, calls - m) // FILT_MODULATE) - 1
                 for rec, calls in sizes.items()}
        extra = {rec: n for rec, n in extra.items() if n > 0}
        if extra:
            del sizes[max(extra, key=lambda rec: (extra[rec], rec))]
        else:
            sizes = None


def _plain_rows_after(sid: SidFile, det: Detection, instr_used: int,
                      lead: int, multiplier: int,
                      clearing_instruments: set | None,
                      sfx_blips: dict | None,
                      sweep_calls: dict | None, share: bool,
                      exact_window: int, loop: Optional["FilterLoop"],
                      record: int) -> int:
    """Rows the records AFTER `record` take in the table without the prefix.

    The table is written in record order, so a block that may use whatever is
    left (`_sfx_bandpass_prefix_block`) must leave the rows the later records
    need, or the last of them overflows and is dropped or loses its blip
    (`_filter_entries`). Read off the same build with the prefix switched off,
    which is what each later record would write otherwise (its own sweep, or
    the exact or spread blip block): the rows from the next block's pointer
    on. Zero when the record is not in it.
    """
    entries, pointers, _ = _filter_entries_once(
        sid, det, instr_used, lead, multiplier, clearing_instruments,
        sfx_blips, sweep_calls, share=share, exact_window=exact_window,
        loop=loop, prefix=False)
    if record not in pointers:
        return 0
    later = [p for p in pointers.values() if p > pointers[record]]
    return len(entries) + 1 - min(later) if later else 0


def _prefix_share_pool(sid: SidFile, det: Detection, instr_used: int,
                       lead: int, multiplier: int,
                       clearing_instruments: set | None,
                       sfx_blips: dict | None,
                       sweep_calls: dict | None, share: bool,
                       exact_window: int, loop: Optional["FilterLoop"]):
    """(rows the prefix blocks may share, how many distinct blocks) or None.

    **`_sfx_bandpass_prefix_block` TAKES EVERYTHING THE LATER RECORDS DO NOT
    NEED, SO THE FIRST DRUM RECORD EATS THE TABLE.** Nineteen's two drum
    programs both overflow the exact block (128 and 32 hits). The step -4 hat
    is first in the table and took 41 rows, eight hits; the step -3 record
    behind it was left the 7 rows of `_sfx_bandpass_block`, the spread loop
    that writes the note's start cutoff on its first call, which the player
    never does -- 64 where the original shows its drum's `$D416` and then
    58 55 52 49 on the sweep's own steps. That record's notes run six frames,
    one hit, so the hat's eighth hit was rows no note reaches and the second
    program's first one was rows it could not have.

    Read off a build without the prefix, which is what each prefix record
    would write otherwise: the pool is the table less every row that build
    spends on anything but those records' spread blocks, and the count is the
    DISTINCT programs (records sharing a key share one block, the first
    one's). None when no record takes the prefix path.
    """
    stats: dict = {}
    _filter_entries_once(
        sid, det, instr_used, lead, multiplier, clearing_instruments,
        sfx_blips, sweep_calls, share=share, exact_window=exact_window,
        loop=loop, prefix=False, stats=stats)
    spread = stats.get("spread", [])
    if not spread:
        return None
    others = stats["rows"] - sum(rows for _key, rows in spread)
    pool = GT_MAX_FILT - (loop.size if loop else 0) - others
    return pool, len({key for key, _rows in spread})


def _filter_entries_once(sid: SidFile, det: Detection, instr_used: int,
                         lead: int, multiplier: int,
                         clearing_instruments: set | None,
                         sfx_blips: dict | None,
                         sweep_calls: dict | None, share: bool = False,
                         exact_window: int = 0,
                         loop: Optional["FilterLoop"] = None,
                         prefix: bool = True,
                         stats: Optional[dict] = None):
    """(entries, pointers, overflowed): `_filter_entries`' one build.

    `prefix` allows `_sfx_bandpass_prefix_block` where the exact block's cycle
    does not fit; `_plain_rows_after` builds without it.

    `stats` (a prefix-less build only) is filled with the rows the build took
    (`rows`) and, per drum record that fell to the spread block where the
    prefix would have been tried, its key and rows (`spread`): the input of
    `_prefix_share_pool`. `sfx_blips.share` splits the prefix budget with it.

    `loop` (`delta_filter_loop_plan`): its record's own block is left out
    (the loop is started by a pattern command, so the record's pointer stays
    0) and `loop.size` rows are held back from the table's budget.

    `share` gives a record whose block equals an earlier record's that
    block's pointer instead of a copy (`_fit_sized_sweeps`).

    `sfx_blips` (`sfx_bandpass_plan`) names the drum records whose program
    carries the drum's one-frame bandpass; the others are written as ever.


    The player adds a per-instrument step to a per-voice cutoff accumulator
    every frame and writes the result to $D416; Goattracker's filter table
    expresses exactly that as "set params, set cutoff, modulate". What it
    cannot express is the accumulator being *per voice* -- Goattracker has one
    filter and one cutoff for the whole tune, as the SID chip does, so two
    voices sweeping at once come out as whichever instrument was struck last.
    That is the chip's limit, not the format's: the original has the same
    single filter and the same last-writer-wins race.
    """
    filt = det.filter
    if filt is None:
        return [], {}, False
    lag = bool(getattr(det, "filter_strike_lag", False))
    data = sid.data
    entries: List[tuple] = []
    pointers: dict = {}
    shared: dict = {}
    exact_at: dict = {}
    overflowed = False
    sharing = prefix and bool(getattr(sfx_blips, "share", False))
    pool_left = None            # [rows, blocks left] once a prefix record asks
    for i in range(max(instr_used - 1, 0)):
        base = filt.offset + i * det.instr_stride
        if base + 1 >= len(data):
            break
        status = filt.status + i * det.instr_stride
        if status >= len(data):
            break
        # The player's own switch, not ours: it runs the whole filter block
        # only for an instrument whose status byte has bit $20 set. Reading the
        # array without this test gives a plausible resonance byte for every
        # instrument in every file that merely *contains* the routine.
        if not data[status] & FILTER_ENABLE_BIT:
            continue
        if loop is not None and i == loop.instrument:
            continue
        resctl, step = data[base], data[base + 1]
        if not resctl & 0x0F and i not in (clearing_instruments or ()):
            # Routes no voice through the filter. The player writes that $00
            # to $D417 every frame the record plays -- it is its clear -- and
            # `_classic_clearing_instruments` names the records where a
            # Goattracker clear can say the same thing; elsewhere it stays
            # unsaid rather than stamping out another voice's circuit.
            continue
        per_call = _filter_step_per_call(step, multiplier)
        block = None
        spread_key = None
        if sfx_blips and i in sfx_blips and resctl & 0x0F:
            blip, first_hit = sfx_blips[i]
            spike = find_sfx_drum_shadow_spike(sid)
            block = None
            if multiplier == 1 and spike < 0:
                # One looping program serves every drum record that asks for
                # the same one: the pointer is the table's, not the record's.
                key = (blip, first_hit, resctl, step)
                if key in exact_at:
                    pointers[i] = exact_at[key]
                    continue
                block = _sfx_bandpass_exact_block(
                    filt.passband, blip, resctl, filt.cutoff, step,
                    det.sfx_period, first_hit, len(entries) + 1,
                    find_sfx_drum_bandpass(sid)[1],
                    GT_MAX_FILT - len(entries)
                    - (loop.size if loop else 0))
                if block is not None:
                    exact_at[key] = len(entries) + 1
                elif prefix:
                    # The cycle does not fit: the exact hits that do, then
                    # the loop (`_sfx_bandpass_prefix_block`), in the rows
                    # the records after this one do not need.
                    key = ("prefix", blip, first_hit, resctl, step)
                    if key in exact_at:
                        pointers[i] = exact_at[key]
                        continue
                    reserve = _plain_rows_after(
                        sid, det, instr_used, lead, multiplier,
                        clearing_instruments, sfx_blips, sweep_calls, share,
                        exact_window, loop, i)
                    room = (GT_MAX_FILT - len(entries) - reserve
                            - (loop.size if loop else 0))
                    fair = room
                    if sharing:
                        if pool_left is None:
                            got = _prefix_share_pool(
                                sid, det, instr_used, lead, multiplier,
                                clearing_instruments, sfx_blips, sweep_calls,
                                share, exact_window, loop)
                            pool_left = list(got) if got else [room, 1]
                        fair = min(room, pool_left[0] // pool_left[1])
                    for limit in (fair, room):
                        block = _sfx_bandpass_prefix_block(
                            filt.passband, blip, resctl, filt.cutoff, step,
                            det.sfx_period, first_hit, len(entries) + 1,
                            find_sfx_drum_bandpass(sid)[1], limit)
                        if block is not None or fair == room:
                            break
                    if block is not None:
                        exact_at[key] = len(entries) + 1
                        if pool_left is not None:
                            pool_left[0] -= len(block)
                            pool_left[1] = max(1, pool_left[1] - 1)
                elif stats is not None:
                    spread_key = ("prefix", blip, first_hit, resctl, step)
            if block is None:
                block = _sfx_bandpass_block(
                    filt.passband, blip, resctl, filt.cutoff, step,
                    multiplier, det.sfx_period, first_hit, len(entries) + 1,
                    spike)
            if spread_key is not None and block is not None:
                stats.setdefault("spread", []).append((spread_key, len(block)))
            if len(entries) + len(block) > GT_MAX_FILT:
                block = None        # the blip does not fit: keep the sweep
        if block is not None:
            pass
        elif filt.free_running:
            # The fetch-frame hold (`free_running_fetch_holds`) is a frame
            # without a step: `multiplier` calls. Only a player that skips
            # the filter block on a fetch frame is held, so only its block
            # carries the extra params rows.
            held = (multiplier if free_running_fetch_hold_voice(sid)
                    is not None else 1)
            block = _free_running_block(filt.passband, resctl, per_call,
                                        len(entries) + 1, held)
        elif filt.clamp:
            block = _clamped_block(filt.passband, resctl, filt.cutoff, step,
                                   per_call, multiplier)
        else:
            if per_call:
                block = _classic_sweep_block(
                    filt.passband, resctl, filt.cutoff, per_call, multiplier,
                    (sweep_calls or {}).get(i), step,
                    exact_window if exact_step.wanted(
                        sweep_calls, i, step, multiplier, per_call) else 0,
                    len(entries) + 1
                    if i in getattr(sweep_calls, "free", ()) else None,
                    lag=lag)
            else:
                block = [(FILT_SET_PARAMS | filt.passband, resctl),
                         (FILT_SET_CUTOFF, filt.cutoff), (FILT_STOP, 0x00)]
                if lag:
                    block = ([(max(1, multiplier), 0x00)] + block)
        if len(entries) + len(block) > GT_MAX_FILT - (loop.size if loop else 0):
            overflowed = True
            break
        if share and not any(left == FILT_STOP and right for left, right
                             in block):
            # A jump to a row is a position in THIS block: not shareable.
            key = tuple(block)
            if key in shared:
                pointers[i] = shared[key]
                continue
            shared[key] = len(entries) + 1
        pointers[i] = len(entries) + 1  # table steps are 1-based
        entries += block
    if stats is not None:
        stats["rows"] = len(entries)
    return entries, pointers, overflowed


def _write_filtertable(out: bytearray, entries: List[tuple]) -> None:
    if not entries:
        out += bytes([0x02, 0x11, 0xFF, 0x22, 0x01])  # empty filter table
        return
    out.append(len(entries))
    out += bytes(left for left, _ in entries)
    out += bytes(right for _, right in entries)


def _highest_instrument_referenced(patterns: List[List[int]]) -> int:
    """Largest instrument number any pattern row selects (column 1 of 4)."""
    highest = 0
    for pattern in patterns:
        for k in range(1, len(pattern), 4):
            if pattern[k] > highest:
                highest = pattern[k]
    return highest

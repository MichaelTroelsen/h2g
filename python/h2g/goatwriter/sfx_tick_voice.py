"""The bit-$80 drum's tick on the VOICE the player writes it to.

Thundercats' sfx block (`$F17E-$F1AE`) stores to the voice-3 registers by
absolute address, whichever voice's record carries bit $80 (`detect`'s
`sfx_voice`; `SFX_DRUM_SHAPE` checks the two stores name one voice). A record
with the bit that voice 1 plays therefore ticks VOICE 3, and voice 1 keeps its
own waveform:

    frames 8193-8213 of Thundercats, voice 1 = record `$0E` (effect `$A0`,
    the 127-row note), voice 3 resting after a bit-6 rest

                       voice 1 (wave)       voice 3 (wave)
        original       41 41 41 41 41 41    08 08 08 08 08 81 08 ...  (every 6)
        ours before    41 81 41 41 41 41    40 40 40 40 40 40 40 ...

`_sfx_drum_entries` writes the hit into the record's own wavetable, which can
only reach the voice that plays the record. For a record the sfx voice plays
(Bangkok, Nineteen's record 1, IK+ ...) that is the right voice; for
Thundercats' `$0E`, played on voice 1 ALONE (16 rows, none on voice 3), it is
the wrong one on both ends: 134 frames of voice 1 read `81` where the original
holds `41`, and 112 frames of voice 3 read the parked `40` where the original
has the tick.

Two halves, both narrow, both keyed on the same reading:

* `stray_drum_record` -- the record carries no hit in its own wavetable
  (`wavetable._wavetable_entries`' `sfx_stray`), so the played voice keeps the
  waveform the player leaves on it;
* `sfx_tick_voice_plan` -- the sfx voice's REST rows (a bit-6 rest is the
  fetch that zeroes the drum's counter) that fall inside a stretch the stray
  record is live on its voice become a note on a click clone like
  `sfx_rest_click`'s (AD/SR `$00`, firstwave `$08`, the drum's lattice with the
  held frames parked, so each hit is a gate edge under `$0000`) whose hit is on
  the rest's OWN first frame -- see `tick_entries` for why that is one frame
  earlier than `sfx_rest_click`'s.

A record the sfx voice plays too (any row of it) keeps the old reading: a
wavetable is per instrument and cannot tick one voice for one play and
another voice for the next.

Where no rest of the sfx voice is inside the stretch (it plays notes under it)
nothing can be placed without silencing a note, and the plan changes nothing;
the record is still written without its hit in that case, because the hit it
would write sounds on the wrong voice either way.

`sfx_tick_voice_plan` takes the testbit-kind rests
(`det.rest_silence_kind == "testbit"` with the envelope zeroed in the rest
branch); `sfx_tick_envelope_plan` takes the envelope kind, whose counter a
rest does not zero and whose drum record the sfx voice may play too.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .constants import (CMD_SETAD, CMD_SETSR, CMD_SETWAVEPTR, CMD_TONEPORTA,
                        GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE,
                        GT_MAX_TABLELEN, GT_REST, GT_WAVE_JUMP,
                        TEMPO_DUTY_MAX_CLONE)
from .rest_park import CMD_SETWAVE, REST_SILENT_WAVE
from .sfx_rest_click import (ENVELOPE_FIRSTWAVE, ENVELOPE_HELD,
                             ENVELOPE_LEAD, ENVELOPE_PARK_WAVE,
                             ENVELOPE_ROW_FRAMES,
                             GT_ENDPATT, INSTR_BYTES, _carries_hit,
                             _effect_byte, drop_unreached_rows, entry_notes,
                             sfx_rest_click_entries)
from .primitives import _sfx_note_byte

# orderlist bytes (songview's constants, gcommon.h)
_ORDER_RESTART = 0xFF
_TRANSPOSE_LO = 0xE0
_REPEAT_LO = 0xD0
# The pitch a click row names where no note precedes it anywhere: the row's
# frames after the hit are parked under the test bit, so it only has to be
# a legal note.
FALLBACK_NOTE = GT_FIRST_NOTE + 36


def stray_drum_record(instr_voices: Optional[dict], instr: int,
                      sfx_voice: int) -> bool:
    """Whether GT instrument `instr` is played, and never on the sfx voice.

    `instr_voices` is `tracks.instrument_voices`: {instrument: {voice: rows}}.
    One row on the sfx voice is enough to keep the record's own hit, because
    the wavetable is per instrument."""
    per = (instr_voices or {}).get(instr)
    return bool(per) and sfx_voice not in per and sum(per.values()) > 0


def _rows(pat: List[int]) -> int:
    """Content rows of a pattern: those before its terminator."""
    n = len(pat) // 4
    for r in range(n):
        if pat[4 * r] == GT_ENDPATT:
            return r
    return n


def plays(track: List[int], patterns: List[List[int]]
          ) -> Tuple[List[tuple], int]:
    """([(entry index, play number, pattern, first row, rows)], total rows):
    one lap of an orderlist, repeats honoured, transposes skipped."""
    out: List[tuple] = []
    row, repeat = 0, 1
    for ei, b in enumerate(track):
        if b == _ORDER_RESTART:
            break
        if b >= _TRANSPOSE_LO:
            continue
        if b >= _REPEAT_LO:
            repeat = b - _REPEAT_LO + 1
            continue
        if b >= len(patterns):
            repeat = 1
            continue
        n = _rows(patterns[b])
        for k in range(repeat):
            out.append((ei, k, b, row, n))
            row += n
        repeat = 1
    return out, row


def live_spans(track: List[int], patterns: List[List[int]], stray: set
               ) -> List[Tuple[int, int]]:
    """[(first row, end row)) the voice spends on a stray record, from the
    note that names it to the next note that names another instrument.
    Rests keep the record live (the player's effect block reads the record
    the voice holds, a rest does not change it)."""
    spans: List[Tuple[int, int]] = []
    ps, total = plays(track, patterns)
    live: Optional[int] = None
    open_at: Optional[int] = None
    for _ei, _k, pn, first, n in ps:
        pat = patterns[pn]
        for r in range(n):
            note, ins = pat[4 * r], pat[4 * r + 1]
            if not GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                continue
            if ins:
                live = ins
            if live in stray:
                if open_at is None:
                    open_at = first + r
            elif open_at is not None:
                spans.append((open_at, first + r))
                open_at = None
    if open_at is not None:
        spans.append((open_at, total))
    return spans


def tick_rows(track: List[int], patterns: List[List[int]],
              spans: List[Tuple[int, int]]) -> Dict[int, set]:
    """{entry index: {row}} of the sfx voice's rest rows inside `spans`.

    An entry played more than once (a repeat) is kept only where every play
    has the same rows inside: the copy replaces the entry's pattern for all of
    its plays. Where the stretch opens ON a rest the player's first hit waits
    a whole period (the note-start frame does not run the effect block;
    Thundercats: stray note and voice-3 rest both at frame 8193, first tick
    8199), so that rest's first hit is one this lattice adds -- one tick in a
    stretch of 800 frames, left in because the orderlist's repeat cannot give
    one play its own pattern without changing the track's length."""
    ps, _total = plays(track, patterns)
    found: Dict[int, List[set]] = {}
    for ei, _k, pn, first, n in ps:
        pat = patterns[pn]
        rows = set()
        for r in range(n):
            if pat[4 * r] == GT_KEYOFF and not pat[4 * r + 1]:
                if any(a <= first + r < b for a, b in spans):
                    rows.add(r)
        found.setdefault(ei, []).append(rows)
    return {ei: got[0] for ei, got in found.items()
            if got[0] and all(g == got[0] for g in got)}


def click_pattern(pat: List[int], rows: set, clone: int,
                  carried: Optional[int]) -> List[int]:
    """A copy of `pat` with each of `rows` (rest rows) spelt as a note on the
    click clone; the rest's own `SETAD/SETSR $00` and parked-wave commands go
    (the clone's `$0000` is that state)."""
    copy = list(pat)
    last: Optional[int] = carried
    n = _rows(pat)
    r = 0
    while r < n:
        note = copy[4 * r]
        if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
            last = note
        if r in rows:
            copy[4 * r] = last if last is not None else FALLBACK_NOTE
            copy[4 * r + 1] = clone
            h = r + 1
            while h < n and copy[4 * h] == GT_REST and not copy[4 * h + 1]:
                h += 1
            for k in range(r, h):
                cmd, data = copy[4 * k + 2], copy[4 * k + 3]
                if ((cmd in (CMD_SETSR, CMD_SETAD) and data == 0)
                        or (cmd == CMD_SETWAVE and data == REST_SILENT_WAVE)):
                    copy[4 * k + 2] = copy[4 * k + 3] = 0
            last = copy[4 * r]
            r = h
        else:
            r += 1
    return copy


def tick_entries(pitch_hi: int, period: int, multiplier: int
                 ) -> Optional[tuple]:
    """(left, right, loop): the click program with the hit ON the note's own
    first frame and every `period` frames after.

    The tick a stray record fires lands on the frame the sfx voice's own rest
    is fetched: that voice's iteration of the play routine zeroes its counter
    and steps it to 1 before the stray voice's iteration reads it, so the hit
    is on frame 0 -- where `sfx_rest_click`'s (the sfx voice's own record,
    whose check precedes the step) is on frame 1. Thundercats frames
    8265-8304: hits at 8265/8271/8277/8284/8290, `sfx_rest_click`'s lattice
    one frame late on every one of them."""
    prog = sfx_rest_click_entries(pitch_hi, period, multiplier)
    if prog is None:
        return None
    left, right, loop = prog
    return left[loop:], right[loop:], 0


def sfx_tick_voice_plan(det, tracks: List[List[int]],
                        patterns: List[List[int]], out: bytearray,
                        instr_at: int, written: int,
                        wave_entries: List[Tuple[int, int]],
                        multiplier: int, log=None):
    """(tracks, patterns, wave_entries, written): the sfx voice's rests inside
    a stray record's stretch spelt as clicks. Unchanged where nothing places."""
    unplaced = (tracks, patterns, wave_entries, written)
    if not (det.effect_bit80 == "sfx" and det.sfx_pitch > 0
            and det.sfx_period > 0 and det.sfx_voice in (0, 1, 2)
            and det.rest_silence_kind == "testbit"
            and det.rest_silence_envelope):
        return unplaced
    from ..tracks import instrument_voices
    instr_voices = instrument_voices(tracks, patterns)
    note = _sfx_note_byte(det.sfx_pitch)
    stray = set()
    for g in range(1, written + 1):
        eff = _effect_byte(out, instr_at, g)
        if eff is None or not eff & 0x80:
            continue
        if not stray_drum_record(instr_voices, g, det.sfx_voice):
            continue
        # Only a record whose own block really has no hit: the wavetable's
        # `sfx_stray` and this agree, or the tick would sound twice.
        if _carries_hit(wave_entries,
                        out[instr_at + 1 + (g - 1) * INSTR_BYTES + 2], note):
            continue
        stray.add(g)
    if not stray:
        return unplaced
    prog = tick_entries(det.sfx_pitch, det.sfx_period, multiplier)
    if prog is None:
        return unplaced
    left, right, loop = prog
    from .note_passes import clone_number_ceiling
    clone = written + 1
    if clone > min(TEMPO_DUTY_MAX_CLONE,
                   clone_number_ceiling(patterns, written)):
        return unplaced
    if len(wave_entries) + 1 + len(left) > GT_MAX_TABLELEN:
        if log:
            log("Sfx tick voice..........: no room in the wavetable")
        return unplaced
    new_patterns = list(patterns)
    new_tracks = [list(t) for t in tracks]
    carried_by_pattern = entry_notes(tracks, patterns)
    sv = det.sfx_voice
    by_key: Dict[tuple, int] = {}
    placed = 0
    for st in range(len(tracks) // 3):
        base = 3 * st
        spans: List[Tuple[int, int]] = []
        for v in range(3):
            if v != sv:
                spans += live_spans(tracks[base + v], patterns, stray)
        if not spans:
            continue
        for ei, rows in tick_rows(tracks[base + sv], patterns, spans).items():
            pn = tracks[base + sv][ei]
            got = carried_by_pattern.get(pn, ())
            carried = next(iter(got)) if len(got) == 1 else None
            key = (pn, frozenset(rows), carried)
            if key not in by_key:
                if len(new_patterns) >= 208:
                    continue
                new_patterns.append(click_pattern(patterns[pn], rows, clone,
                                                  carried))
                by_key[key] = len(new_patterns) - 1
            new_tracks[base + sv][ei] = by_key[key]
            placed += len(rows)
    if not placed:
        return unplaced
    # The click clone: a record of the stray drum's own bytes with the click
    # program, as `sfx_rest_click_plan` cuts its clones (and no vibrato: the
    # stray record's own would move the parked voice's frequency).
    src = min(stray)
    start = len(wave_entries) + 1
    rec = bytearray(out[instr_at + 1 + (src - 1) * INSTR_BYTES:
                        instr_at + 1 + src * INSTR_BYTES])
    rec[0] = 0x00
    rec[1] = 0x00
    rec[2] = start & 0xFF
    rec[3] = 0x00
    rec[4] = 0x00
    rec[5] = 0x00
    rec[6] = 0x00
    rec[8] = REST_SILENT_WAVE
    out += rec
    out[instr_at] = written + 1
    if log:
        log(f"Sfx tick voice..........: {placed} rest(s) of voice "
            f"{sv + 1} sound the drum a record on another voice fires there")
    return (new_tracks, new_patterns,
            wave_entries + list(zip(left, right))
            + [(GT_WAVE_JUMP, start + loop)], written + 1)


def _walk_track(track: List[int], patterns: List[List[int]]
                ) -> Tuple[List[tuple], List[tuple]]:
    """([(position, pattern, transpose)] of the first pass, the same of one
    later lap), repeats honoured, the transpose carried as `gplay.c` carries
    it: it persists across the restart."""
    end = track.index(_ORDER_RESTART)
    trans, repeat = 0, 1
    laps: List[List[tuple]] = []
    for first in (0, track[end + 1]):
        lap: List[tuple] = []
        for at in range(first, end):
            b = track[at]
            if b >= _TRANSPOSE_LO:
                trans = b - 0xF0
            elif b >= _REPEAT_LO:
                repeat = b - _REPEAT_LO + 1
            else:
                if b < len(patterns):
                    lap += [(at, b, trans)] * repeat
                repeat = 1
        laps.append(lap)
    return laps[0], laps[1]


def _row_stream(laps: tuple, patterns: List[List[int]]) -> List[tuple]:
    """[(lap, play, position, pattern, row, transpose)] over both laps."""
    return [(n, k, at, pn, r, trans)
            for n, lap in enumerate(laps)
            for k, (at, pn, trans) in enumerate(lap)
            for r in range(_rows(patterns[pn]))]


def record_rows(stream: List[tuple], patterns: List[List[int]],
                records: set, clicks: set = frozenset()) -> set:
    """The rows of a voice's stream on which it holds one of `records`: from
    the note that names it to the note naming another, across the restart --
    the player's record byte is not reset by the lap. A click another pass
    spelt (`clicks`) is a rest of the record before it."""
    out: set = set()
    live: Optional[int] = None
    for i, (_n, _k, _at, pn, r, _t) in enumerate(stream):
        note, ins = patterns[pn][4 * r], patterns[pn][4 * r + 1]
        if ins and ins not in clicks and (
                GT_FIRST_NOTE <= note <= GT_LAST_NOTE):
            live = ins
        if live in records:
            out.add(i)
    return out


def counter_ticks(streams: list, patterns: List[List[int]], bit80: set,
                  records: set, sv: int, clicks: set, period: int) -> set:
    """The frames (3 a row, frame 0 a row's fetch) on which a voice other
    than the sfx voice, holding one of `records`, fires the sfx voice's drum:
    the player's counter run over the three voices' rows.

    Mega_Apocalypse's loop takes the voices X = 2, 1, 0. A voice on a record
    with bit 7 (`bit80`) reads voice 3's counter `$BE` -- except on a frame
    it fetches a row, which jumps past the block (`$4C09`, `$4BF7`): at 1 it
    fires, at `period` (`CMP #$06`) or more it zeroes. Voice 3's own note zeroes it (`$4BDB`; a
    tie and a rest do not) and its iteration increments it (`$4E76`). So the
    phase is the player's, not the row's: where nothing has wrapped the
    counter for a while, the first check zeroes it and the hit is one frame
    after that."""
    counter = 0
    live: List[Optional[int]] = [None, None, None]
    out: set = set()
    for i in range(min(len(s) for s in streams)):
        rows = [patterns[s[i][3]][4 * s[i][4]:4 * s[i][4] + 4]
                for s in streams]
        for v, (note, ins, _cmd, _data) in enumerate(rows):
            if ins and ins not in clicks and (
                    GT_FIRST_NOTE <= note <= GT_LAST_NOTE):
                live[v] = ins
        for f in range(ENVELOPE_ROW_FRAMES):
            for v in (2, 1, 0):
                note, ins, cmd = rows[v][:3]
                struck = GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                fetch = not f and (struck or note == GT_KEYOFF)
                if (fetch and v == sv and struck and ins not in clicks
                        and cmd != CMD_TONEPORTA):
                    counter = 0
                if not fetch and live[v] in bit80:
                    if counter == 1:
                        if live[v] in records:
                            out.add(i * ENVELOPE_ROW_FRAMES + f)
                    elif counter >= period:
                        counter = 0
                if v == sv:
                    counter = (counter + 1) & 0xFF
    return out


def envelope_tick_edits(stream: List[tuple], patterns: List[List[int]],
                        ticks: set, held: set, clicks: set,
                        period: int) -> Optional[Dict[int, list]]:
    """{stream row: [kind, pitch byte, instrument or lead]} of the sfx voice's
    rows to rewrite so it ticks on the frames in `ticks` (`counter_ticks`),
    or None where a row cannot be spelt without sounding a later note on the
    click.

    Inside a rest, a `"click"` goes on the row holding a tick the running
    program does not already hit, led by that tick's frame in the row; a rest
    fetch under a running click becomes `"rest"`, and a row command that
    would move the wavetable pointer off it `"mute"`. Where the other voice
    lets the record go (`held`) inside a rest, or the lattice holds a hit the
    player skips (that voice's own fetch), the click is released
    (`"off"`); the next note names its instrument again (`"name"`). A rest
    another pass already spelt as a click (one of `clicks`) keeps running and
    the voice's live record stays the one before it."""
    out: Dict[int, list] = {}
    live: Optional[int] = None
    last: Optional[int] = None          # sounding pitch byte, transposed
    resting = False                     # the voice is inside a rest
    running = False                     # a click of this pass is running
    phase = 0                           # the frame it last started on a hit
    named = True                        # the instrument is still `live`'s
    for i, (_n, _k, _at, pn, r, trans) in enumerate(stream):
        note, ins, cmd = patterns[pn][4 * r:4 * r + 3]
        if ins and ins not in clicks:
            live = ins
        if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
            if ins in clicks:
                # A rest another pass already spelt as a click: it runs,
                # first hit `ENVELOPE_LEAD + 1` frames in.
                resting, running, named = True, True, True
                phase = i * ENVELOPE_ROW_FRAMES + ENVELOPE_LEAD + 1
                continue
            if not named:
                if cmd == CMD_TONEPORTA:
                    return None
                if not ins:
                    if live is None:
                        return None
                    out[i] = ["name", None, live]
            resting, running, named = False, False, True
            last = note + trans
            continue
        if note == GT_KEYOFF:
            resting = True
        if not resting or ins:
            continue
        first = i * ENVELOPE_ROW_FRAMES
        here = [f for f in range(first, first + ENVELOPE_ROW_FRAMES)
                if f in ticks]
        skipped = running and i in held and any(
            not (f - phase) % period and f not in ticks
            for f in range(first, first + ENVELOPE_ROW_FRAMES))
        if here and (not running or (here[0] - phase) % period):
            raw = None if last is None else last - trans
            if raw is None or not GT_FIRST_NOTE <= raw <= GT_LAST_NOTE:
                raw = FALLBACK_NOTE
            out[i] = ["click", raw, here[0] - first]
            running, named, phase = True, False, here[0]
        elif running and (skipped or i not in held):
            if note == GT_REST:
                out[i] = ["off", None, 0]
            running = False
        elif running:
            if note == GT_KEYOFF:
                out[i] = ["rest", None, 0]
            elif cmd in (CMD_SETWAVEPTR, CMD_SETWAVE):
                out[i] = ["mute", None, 0]
    return out


def _unrolled(track: List[int], upto: int) -> List[int]:
    """`track` with the entries of its loop up to position `upto` written out
    once more before the restart, which then points past them: the same
    positions are played forever, and the first pass keeps its own."""
    end = track.index(_ORDER_RESTART)
    restart = track[end + 1]
    return (list(track[:end]) + list(track[restart:upto + 1])
            + [_ORDER_RESTART, upto + 1] + list(track[end + 2:]))


def _by_position(edits: Dict[int, list], stream: List[tuple], lap: int
                 ) -> Optional[Dict[int, tuple]]:
    """{position: ((row, kind, pitch, instrument), ...)} of one lap's edits,
    or None where two plays of one position disagree."""
    per: Dict[tuple, list] = {}
    for i, (n, k, at, _pn, r, _t) in enumerate(stream):
        if n == lap:
            rows = per.setdefault((k, at), [])
            if i in edits:
                rows.append((r, *edits[i]))
    out: Dict[int, tuple] = {}
    for (_k, at), rows in per.items():
        if out.setdefault(at, tuple(rows)) != tuple(rows):
            return None
    return out


def _over_unplayed(tracks: List[List[int]], patterns: List[List[int]],
                   copies: Dict[tuple, int]) -> tuple:
    """(tracks, patterns): a pattern whose every position took a copy gets
    that copy written over it, so no pattern is left unplayed. `copies` is
    {(pattern, rows): number}, all numbered past the patterns they copy."""
    if not copies:
        return tracks, patterns
    base = min(copies.values())
    used = {b for t in tracks for b in t[:t.index(_ORDER_RESTART)]}
    out, number = list(patterns[:base]), {}
    taken: set = set()
    for (pn, _rows_), c in copies.items():
        if pn not in used and pn not in taken:
            out[pn] = patterns[c]
            number[c] = pn
            taken.add(pn)
    for c in range(base, len(patterns)):
        if c not in number:
            number[c] = len(out)
            out.append(patterns[c])
    moved = []
    for t in tracks:
        end = t.index(_ORDER_RESTART)
        moved.append([number.get(b, b) for b in t[:end]] + t[end:])
    return moved, out


def _edited(pat: List[int], rows: tuple, clones: Dict[int, int]
            ) -> List[int]:
    """A copy of `pat` with `envelope_tick_edits`' `rows` applied; `clones`
    is {lead: click instrument}."""
    from .sfx_trail_rest import respell
    copy = respell(pat, tuple(
        (r, raw, 0 if kind == "click" else ins)
        for r, kind, raw, ins in rows if kind not in ("off", "mute")), 0)
    for r, kind, _raw, lead in rows:
        if kind == "click":
            copy[4 * r + 1] = clones[lead]
        if kind == "off":
            copy[4 * r] = GT_KEYOFF
        elif (kind in ("click", "rest", "mute")
                and copy[4 * r + 2] in (CMD_SETWAVEPTR, CMD_SETWAVE)):
            copy[4 * r + 2] = copy[4 * r + 3] = 0
    return copy


def _find_program(wave_entries: List[Tuple[int, int]], left: list,
                  right: list, loop: int) -> Optional[int]:
    """The 1-based row where `left`/`right`, looping to its row `loop`,
    already stands, or None."""
    for s in range(1, len(wave_entries) - len(left) + 1):
        if (wave_entries[s - 1:s - 1 + len(left)] == list(zip(left, right))
                and wave_entries[s - 1 + len(left)]
                == (GT_WAVE_JUMP, s + loop)):
            return s
    return None


def _shared_starts(wave_entries: List[Tuple[int, int]], starts: List[int]
                   ) -> Dict[int, int]:
    """{start: earlier start} of the record blocks that are the same rows
    ending in a plain stop, which one record can then play for both."""
    seen: Dict[tuple, int] = {}
    out: Dict[int, int] = {}
    for s in sorted({s for s in starts if 0 < s <= len(wave_entries)}):
        block = []
        for left, right in wave_entries[s - 1:]:
            block.append((left, right))
            if left == GT_WAVE_JUMP:
                break
        if block[-1] != (GT_WAVE_JUMP, 0):
            continue
        first = seen.setdefault(tuple(block), s)
        if first != s:
            out[s] = first
    return out


def sfx_tick_envelope_plan(det, tracks: List[List[int]],
                           patterns: List[List[int]], out: bytearray,
                           instr_at: int, written: int,
                           wave_entries: List[Tuple[int, int]],
                           multiplier: int, originals: int, log=None):
    """(tracks, patterns, wave_entries, written): the envelope rest kind's
    tick on the sfx voice where a record on ANOTHER voice fires it.

    Mega_Apocalypse's block (`$4E43-$4E61`) tests bit 7 of the record of the
    voice being processed (`$EC`) and then reads voice 3's counter (`$BE`)
    and writes voice 3's registers (`STA $D40F` / `STA $D412`), skipping the
    processed voice's own write. So voice 1 holding record `$0E` ticks voice
    3 every 6 frames while voice 3 rests, and voice 1 never sounds it. Voice 3
    plays the same record itself, so voice 1's rows name a clone without the
    hit; voice 3's rests in voice 1's stretch become clicks
    (`envelope_tick_edits`). The stretch outlives the lap (the record byte is
    kept), so where the second lap's rests differ from the first's, the loop's
    head is written out once more (`_unrolled`). The sfx voice's own drum
    rests that the click passes declined (its pattern is entered under more
    than one record) are spelt here too, from the same counter.

    `originals` is the instrument count before the click passes; a record past
    it with `$0000` and the hit is one of their clicks. The returned tracks
    may be LONGER than the ones given. All or nothing: unchanged where
    anything cannot be spelt or placed."""
    unplaced = (tracks, patterns, wave_entries, written)
    if not (det.effect_bit80 == "sfx" and det.sfx_pitch > 0
            and det.sfx_period > 0 and det.sfx_voice in (0, 1, 2)
            and det.rest_silence_kind == "envelope"
            and det.rest_silence_envelope):
        return unplaced
    from ..tracks import instrument_voices
    voices = instrument_voices(tracks, patterns)
    note = _sfx_note_byte(det.sfx_pitch)
    sv = det.sfx_voice

    def at(g: int) -> int:
        return instr_at + 1 + (g - 1) * INSTR_BYTES

    own_drums, clicks, strays, bit80 = set(), set(), set(), set()
    for g in range(1, written + 1):
        eff = _effect_byte(out, instr_at, g)
        if eff is None or not eff & 0x80:
            continue
        bit80.add(g)
        if _carries_hit(wave_entries, out[at(g) + 2], note):
            if g > originals and not out[at(g)] and not out[at(g) + 1]:
                clicks.add(g)
            else:
                own_drums.add(g)
        elif stray_drum_record(voices, g, sv):
            strays.add(g)
    others = [v for v in range(3) if v != sv]
    played = {v: {tracks[3 * st + v][i]
                  for st in range(len(tracks) // 3)
                  for i in range(tracks[3 * st + v].index(_ORDER_RESTART))
                  if tracks[3 * st + v][i] < min(_REPEAT_LO, len(patterns))}
              for v in range(3)}
    named = {v: {patterns[pn][4 * r + 1]
                 for pn in played[v] for r in range(_rows(patterns[pn]))}
             for v in range(3)}
    # A record another voice plays, with the hit in its own program: its rows
    # there move to a clone without it, which needs patterns the sfx voice
    # does not share.
    mixed = sorted(
        g for g in own_drums if g <= originals
        and any(g in named[v] for v in others)
        and not any(pn in played[sv] for v in others for pn in played[v]
                    if g in patterns[pn][1:4 * _rows(patterns[pn]):4]))
    records = strays | set(mixed)
    if not records:
        return unplaced
    plan = []                           # (track, lap 1 edits, lap 2 edits)
    for st in range(len(tracks) // 3):
        ti = 3 * st + sv
        streams = [_row_stream(_walk_track(tracks[3 * st + v], patterns),
                               patterns) for v in range(3)]
        held_rows: set = set()
        for v in others:
            held_rows |= record_rows(streams[v], patterns, records, clicks)
        if not held_rows:
            continue
        held_rows |= record_rows(streams[sv], patterns, own_drums, clicks)
        ticks = counter_ticks(streams, patterns, bit80, records | own_drums,
                              sv, clicks, det.sfx_period)
        edits = envelope_tick_edits(streams[sv], patterns, ticks, held_rows,
                                    clicks, det.sfx_period)
        if edits is None:
            return unplaced
        laps = [_by_position(edits, streams[sv], n) for n in (0, 1)]
        if None in laps:
            return unplaced
        if any(row[1] == "click" for lap in laps for rows in lap.values()
               for row in rows):
            plan.append((ti, laps[0], laps[1]))
    if not plan:
        return unplaced

    # -- the new records: a click per lead, and the hit-less drum --------
    # A tick can stand on any frame of its row, so the program opens with a
    # row's frames less one of held calls before the hit: the lead the click
    # is entered with picks how many of them it plays.
    hit = sfx_rest_click_entries(det.sfx_pitch, det.sfx_period, multiplier,
                                 ENVELOPE_PARK_WAVE, ENVELOPE_ROW_FRAMES - 2,
                                 ENVELOPE_HELD)
    if hit is None or multiplier != 1:
        return unplaced
    left, right, loop = hit
    leads = sorted({row[3] for _t, a, b in plan for lap in (a, b)
                    for rows in lap.values() for row in rows
                    if row[1] == "click"})
    entries = list(wave_entries)
    starts = [out[at(g) + 2] for g in range(1, written + 1)]
    held = {}                           # mixed drum -> its held first row
    for g in mixed:
        row = entries[starts[g - 1] - 1]
        if row == (0x81, note) or row[0] == GT_WAVE_JUMP:
            return unplaced
        held[g] = row
    repoint: Dict[int, int] = {}        # record -> its new wave start
    new_patterns = list(patterns)
    need = (0 if _find_program(entries, left, right, loop)
            else len(left) + 1) + 2 * len(mixed)
    if len(entries) + need > GT_MAX_TABLELEN:
        shared = _shared_starts(entries, starts)
        repoint = {g: shared[s] for g, s in enumerate(starts, 1)
                   if s in shared}
        freed = drop_unreached_rows(
            entries, new_patterns,
            [repoint.get(g, s) for g, s in enumerate(starts, 1)])
        if freed is None or len(freed[0]) + need > GT_MAX_TABLELEN:
            if log:
                log("Sfx envelope tick.......: no room in the wavetable")
            return unplaced
        entries, new_patterns, row_map = freed
        repoint = {g: row_map[repoint.get(g, s)]
                   for g, s in enumerate(starts, 1) if s}
    from .note_passes import clone_number_ceiling
    ceiling = min(TEMPO_DUTY_MAX_CLONE,
                  clone_number_ceiling(patterns, written))
    if written + len(leads) + len(mixed) > ceiling:
        return unplaced
    click_at = _find_program(entries, left, right, loop)
    if click_at is None:
        click_at = len(entries) + 1
        entries += list(zip(left, right)) + [(GT_WAVE_JUMP, click_at + loop)]
    drum = min(records)
    ticks_as = {lead: written + 1 + k for k, lead in enumerate(leads)}
    silent = {g: written + 1 + len(leads) + k for k, g in enumerate(mixed)}

    # -- the sfx voice's orderlist and pattern copies --------------------
    new_tracks = [list(t) for t in tracks]
    made: Dict[tuple, int] = {}

    def copy_of(pn: int, rows: tuple) -> int:
        if not rows:
            return pn
        if (pn, rows) not in made:
            made[(pn, rows)] = len(new_patterns)
            new_patterns.append(_edited(new_patterns[pn], rows, ticks_as))
        return made[(pn, rows)]

    for ti, first, later in plan:
        old = tracks[ti]
        end = old.index(_ORDER_RESTART)
        differ = [p for p, rows in later.items() if rows != first.get(p)]
        track = _unrolled(old, max(differ)) if differ else list(old)
        for p, rows in first.items():
            track[p] = copy_of(old[p], rows)
        if differ:
            upto = max(differ)
            restart = old[end + 1]
            for p, rows in later.items():
                if p <= upto:
                    track[end + p - restart] = copy_of(old[p], rows)
            # The transpose carries along the orderlist, so writing the
            # head out again must leave every play's as it was.
            was, now = ([t for _a, _p, t in one + loop + loop]
                        for one, loop in (_walk_track(old, patterns),
                                          _walk_track(track, new_patterns)))
            if (any(x != y for x, y in zip(was, now))
                    or track.index(_ORDER_RESTART) > 0xFE):
                return unplaced
        new_tracks[ti] = track
    new_tracks, new_patterns = _over_unplayed(new_tracks, new_patterns, made)
    if len(new_patterns) > 208:
        return unplaced
    for v in others:
        for pn in played[v]:
            body = new_patterns[pn]
            if any(body[4 * r + 1] in silent for r in range(_rows(body))):
                body = list(body)
                for r in range(_rows(body)):
                    body[4 * r + 1] = silent.get(body[4 * r + 1],
                                                 body[4 * r + 1])
                new_patterns[pn] = body

    # -- nothing below can fail ------------------------------------------
    for g, s in repoint.items():
        out[at(g) + 2] = s
    for lead in leads:
        rec = bytearray(out[at(drum):at(drum) + INSTR_BYTES])
        rec[0] = rec[1] = 0x00
        rec[2] = click_at + loop - lead     # `lead` held frames, then the hit
        rec[3] = rec[4] = rec[5] = rec[6] = 0x00
        rec[8] = ENVELOPE_FIRSTWAVE
        out += rec
    for g in mixed:
        rec = bytearray(out[at(g):at(g) + INSTR_BYTES])
        rec[2] = len(entries) + 1
        entries += [held[g], (GT_WAVE_JUMP, 0x00)]
        out += rec
    written += len(leads) + len(mixed)
    out[instr_at] = written
    if log:
        clicked = sum(1 for _t, a, b in plan for lap in (a, b)
                      for rows in lap.values() for row in rows
                      if row[1] == "click")
        log(f"Sfx envelope tick.......: {clicked} rest(s) of voice {sv + 1} "
            f"sound the drum a record on another voice fires there")
    return new_tracks, new_patterns, entries, written

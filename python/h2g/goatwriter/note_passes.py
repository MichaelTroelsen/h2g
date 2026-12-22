"""Per-note passes: instrument entry, ties and legato clones, vibrato command, attack hold, past-table drum, expanding vibrato (split out of goatwriter.py, text moved unchanged)."""
from __future__ import annotations

import math
from typing import (List, Optional, Set, Tuple)

from ..detect import (Detection, TRIANGLE_VIBRATO_GATE, VIBRATO_BOUND_MASK,
                      VIBRATO_BOUND_SHIFT, VIBRATO_SHIFT_MASK)
from ..search import (search_file)
from ..sidfile import (SidFile)
from .constants import (CLASSIC_TIE_START_SHAPES, CLASSIC_TIE_START_WINDOW,
                        CMD_SETAD, CMD_SETSR, CMD_SETWAVEPTR, CMD_TONEPORTA,
                        CMD_VIBRATO, EFFECT_SFX_DRUM_MASK,
                        EXPANDING_VIBRATO_COUNTER_AT, EXPANDING_VIBRATO_SHAPES,
                        EXPANDING_VIBRATO_TABLE_AT, GT_FIRST_NOTE, GT_KEYOFF,
                        GT_LAST_NOTE, GT_MAX_INSTRUMENTS, GT_MAX_VIB_SHIFT,
                        GT_REST, GT_WAVE_FIRST_CMD, GT_WAVE_JUMP,
                        GT_WAVE_LAST_CMD, GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE,
                        LEGATO_TIE_FLAG_STORE_SHAPE, LEGATO_TIE_GATE_SHAPE,
                        PACKED_PATTERN_LIMIT,
                        _SONG_MAX_PATTERNS,
                        SPEED_NOTE_RELATIVE, TEMPO_DUTY_MAX_CLONE,
                        VIBRATO_CMP_BIAS, WAVE_GATE_BIT, WAVE_SILENT_BASE,
                        WAVE_TEST_BIT, WAVECMD_BASE, GT_MAX_TABLELEN,
                        WAVECMD_PORTAUP, WAVECMD_PORTADOWN)
from .attack import (fixed_attack_only)
from .primitives import (_counter_gate_call, _fixed_pitch_yield_field,
                         _note_freq, _second_stage_base, _speed_index,
                         _wave_byte)
from .pulse import (packed_pattern_size, pattern_rows)
from . import constants as _gw_constants
from . import swell_phase as _gw_swell_phase
import contextlib
import contextvars

# The instrument number each voice's FIRST lap starts holding, set around one
# `build_sng` by `entry_instruments_start`; None is Goattracker's own start
# (instrument 1, gplay.c:223). A context variable and not a parameter because
# `_entry_instruments` is read by a dozen passes in three modules that must
# all agree on it (one pass settling a row on the player's `$1B` while the
# next settles it on 1 would respell the same row two ways), and a pass left
# on the default is the bug, not the exception.
_ENTRY_START: contextvars.ContextVar = contextvars.ContextVar(
    "entry_start", default=None)


def init_entry_start(det: Detection, instr_base: int) -> Optional[Tuple[int, ...]]:
    """The Goattracker instrument number each voice enters its first
    orderlist position holding in the ORIGINAL, or None where that is not
    known (`Detection.init_instrument`: the index the player's init writes
    into all three slots, plus `instr_base` to put it in the numbering the
    patterns' instrument column uses).

    None too where the player parks silence until the first instrument
    (`pre_instrument_silence`: nothing a row before it plays is heard, and
    `silence_pre_instrument_notes` has already keyed those notes off), where
    the index names no record the writer keeps, and where the number is past
    the 50 `apply_initial_instruments` caps at."""
    k = det.init_instrument
    if k is None or det.pre_instrument_silence:
        return None
    number = k + instr_base
    if number > min(det.instr_used + instr_base - 1, 50):
        return None
    return (number, number, number)


@contextlib.contextmanager
def entry_instruments_start(start: Optional[Tuple[int, ...]]):
    """Make `_entry_instruments` and `_position_entries` start every voice's
    first lap holding `start[voice]` instead of instrument 1, for the
    duration of the block."""
    token = _ENTRY_START.set(start)
    try:
        yield
    finally:
        _ENTRY_START.reset(token)


def _track_start(start: Optional[Tuple[int, ...]], ti: int) -> int:
    """The instrument track `ti` (voice `ti % 3`) enters its first position
    holding: `start`'s, else Goattracker's instrument 1.

    Every subtune takes it, which is a statement about the player, not about
    each subtune: a siddump of frame 0 (`tests/test_init_instrument.py`,
    36 players that write an init index, 166 subtunes) finds the index in all
    three slots of 108 of them and on voice 0 alone in 32 (a jingle that uses
    one voice, or a first event that had already named another), but the
    slots still hold the file image in 26 (a count that predates
    `_reconcile_instrument_index`): the 24 later subtunes of IK_plus, I_Ball,
    One_on_One, Sanxion, Tarzan and Thundercats never run the loop. A voice
    there holds whatever the last tune left, which the file cannot say; the
    start is wrong for it exactly where a row precedes the pattern's first
    named instrument.

    **One_on_One and Powerplay subtune 0 are NOT in that list any more.** The
    two were an artefact of reading another player's array (`3F 42 88` /
    `00 01 01`); the tune player's own array holds `0F 0F 0F` at frame 0 of
    subtune 0 in both (`tests/test_init_instrument.py::
    test_siddump_finds_the_init_index_in_every_slot_at_frame_0`). Nor can a
    converted byte depend on the later subtunes' image in those two: presets
    emit ONE subtune for each (`subtunes` 1) and One_on_One parks silence
    (`pre_instrument_silence`), so it takes no start at all."""
    if start is None:
        start = _ENTRY_START.get()
    return start[ti % 3] if start and ti % 3 < len(start) else 1


def _entry_instruments(tracks: List[List[int]],
                       patterns: List[List[int]],
                       start: Optional[Tuple[int, ...]] = None) -> dict:
    """Pattern number -> the set of instruments a channel HOLDS when it enters
    that pattern, walked in play order over every orderlist.

    `pulse_usage`'s walk (gplay.c:62/:223 -- a channel holds instrument 1
    before any row names one; `instr 00` keeps the current one, gplay.c:914;
    repeats honoured, transposes skipped) recording the channel's instrument
    at each pattern's first row instead of counting notes. A pattern reached
    from two places with two different instruments gets both, and the caller
    treats that as unknown.

    **The first lap starts on the ORIGINAL's instrument, where it is read.**
    The player's init writes an instrument index into every voice
    (`Detection.init_instrument`) and a voice sounds it until a pattern names
    another: Knucklebusters starts on `$1B`, where Goattracker's channel
    starts on instrument 1 (the Clear-Voice or first record, whichever the
    numbering makes it). Every pass below respells a row to the instrument the
    ORIGINAL plays there -- an explicit column, re-latched afterwards -- so
    the walk has to say what the original holds, not what a file that copies
    nothing would. `start` (default: `entry_instruments_start`'s, else 1)
    is the number per voice. The lap that follows carries the first lap's
    last instrument, as before.

    The restart is followed for one more lap (`_lapped_tracks`): the loop
    (gplay.c:966-968, songptr = the operand) leaves `instr` alone, so a
    pattern the restart re-enters is entered holding whatever the last lap
    ended on, not instrument 1. One lap is the fixpoint -- a lap naming no
    instrument ends holding what it began with, and one naming any ends on
    the same last name every time. Walked once, a pattern the loop re-enters
    holding a different instrument came out SETTLED on the first lap's
    value, and the caller wrote against an instrument the loop does not hold.
    """
    entry: dict = {}
    for ti, track in enumerate(_lapped_tracks(tracks)):
        current, repeat, operand = _track_start(start, ti), 1, False
        for b in track:
            if operand:
                operand = False
                continue
            if b == 0xFF:
                operand = True
                continue
            if 0xE0 <= b < 0xFF:
                continue
            if 0xD0 <= b < 0xE0:
                repeat = b - 0xD0 + 1
                continue
            if b >= len(patterns):
                continue
            pat = patterns[b]
            for _ in range(repeat):
                entry.setdefault(b, set()).add(current)
                for r in range(0, len(pat), 4):
                    if pat[r] == 0xFF:
                        break
                    if pat[r + 1]:
                        current = pat[r + 1]
            repeat = 1
    return entry


def _tied_instrument_envelopes(patterns: List[List[int]], envelopes: dict,
                               tracks: Optional[List[List[int]]] = None,
                               log=None, skip: Optional[set] = None,
                               only: Optional[set] = None,
                               alias: Optional[dict] = None) -> List[List[int]]:
    """Write the envelope a tied note's NEW instrument carries, which the tie
    itself never loads.

    The classic players re-initialise the instrument on EVERY fetched note
    event, tied or not: Samantha Fox `$70F8-$7127` writes the waveform (with
    the gate mask `$B7`, `$FF` for a note), the pulse, then `$D405` and
    `$D406` from the record the operand named. A status-bit-5 event before it
    only keeps the gate from closing at the note end (`$7154 AND #$20 / BNE`
    past the gate-off at `$715E`), so an event such as pattern `$04`'s

        21 3C        wait 1, bit 5, note $3C      -- gate held open
        87 06 3C     wait 7, instrument 6, note $3C

    is the SAME pitch, no attack, and a new envelope: the trace shows
    `$1A0F -> $0F9F` at frame 301 with `$D404` unchanged. Goattracker cannot
    say that in one row. `patterns._build_raw_pattern` spells the tie as
    `CMD_TONEPORTA 0` with the instrument in the column, and BOTH players
    skip the envelope load on that command -- gplay.c:354 `if (newcommand !=
    CMD_TONEPORTA)` wraps the `sidreg[5] = iptr->ad; sidreg[6] = iptr->sr`
    at :397-398, and player.s:833-835 `cmp #TONEPORTA / beq mt_nonewnoteinit`
    jumps past `mt_inssr`/`mt_insad` at :882-892. So the instrument column
    latches (gplay.c:912) and the chip keeps the OLD pair: Samantha Fox
    held `$1A00` for 380 gate-on frames the original spent on `$0F9F`, 14
    runs, all on voice 1 (runs.jsonl,
    `samantha-fox-has-380-gate-on-frames...`).

    The row's one command column is the tie, so the pair cannot share it.
    Where it goes was measured on Samantha Fox over the harness's 92 s
    window -- gate-on frames whose AD or sustain nibble disagrees with the
    original, 380 before any of this -- and on the 27 corpus files the
    change reaches, all at v0.5.486:

    * **The SR write goes on the row BEFORE the tie** -- the tied-from
      event's last hold row, where `instr` alone latches (gplay.c:912,
      player.s:1252 `mt_instr`) and `CMD_SETSR` writes -- the tie keeps its
      own row, and `CMD_SETAD` takes the tie's first hold row. The sustain
      nibble is the audible half (instrument 6 here sustains at 0 and
      instrument 7 at 9, and a level already decayed below the new sustain
      never comes back); a row early it lands on a note still decaying from
      its peak, above either sustain, so nothing is heard of the lead, and
      the tie row is untouched, which every other reader of a tie row
      relies on. 380 -> **109** frames, all of them the one-row lead and the
      one-row lag; `bend` 0.922 -> 0.917, `depth` 0.759 -> 0.799.

      Three other spellings were measured and refused. (a) SR on the tie's
      row with the note dropped and no tie at all: 380 -> 56 and the best
      `bend`, but the running vibrato is never re-anchored -- Goattracker's
      vibrato integrates its steps from wherever the frequency IS, so when
      the next `CMD_DONOTHING` row loads the new instrument's speed-table
      entry (gplay.c:406-408) the centre moves for the rest of the note:
      the tied C-5 sat 0x10A flat of the original's 22D0, Warhawk's D-4
      0xC0 flat. (b) SR on the row, AD next, the tie two rows down: 380 ->
      56, but the OLD instrument's vibrato runs on for two rows where the
      original already has the new one's, and `depth` fell 0.759 -> 0.622
      (Bump Set Spike 0.944 -> 0.635). (c) SR on the row, the tie next, AD
      after it: 380 -> 101, `depth` 0.673, and a command row after a
      `CMD_TONEPORTA` row prolongs it -- only `CMD_DONOTHING` resets the
      running command -- so the frequency stood still 7 frames instead of
      4 at every Bump Set Spike switch.
    * **No free row before the tie** (a row-0 tie from
      `_apply_boundary_ties`, or a tied-from event with no hold row): the
      pair goes on the hold rows after the tie, SR first, and the SR row
      carries the instrument number again -- a re-latch of what the tie
      row latched, gplay.c:912 storing the same value -- so that it reads
      as the instrument's own write and not as a hold row a one-shot
      command leaked into, the defect tests/test_hold_rows.py exists to
      catch. `_vibrato_command_pass` reads such a re-latch as part of the
      note's block for the same reason. Forced onto all five Samantha Fox
      rows this spelling measured 380 -> 101 and `bend` 0.922 -> 0.894,
      the tie's freeze lengthened by the two command rows.

    A row with no free hold row keeps the defect rather than losing what it
    has, and a hold row already carrying a command stops the fill.
    `_vibrato_command_pass` runs AFTER this and fills only free rows.

    Scoped to a row whose instrument column names a DIFFERENT instrument
    from the one the channel holds there. Inside a pattern that is the last
    instrument a row named; before any row has, it is what the orderlists
    say the channel carried INTO the pattern (`_entry_instruments`), and only
    when every orderlist entry agrees -- Samantha Fox's patterns `$12` and
    `$15` open on a bit-5 note and tie into instrument 7 on their second
    event, holding instrument 6 from pattern `$0D` before them, and those
    two are 52 of the 380 frames. A tie into the same instrument re-writes
    the pair the chip already holds, so nothing is owed; a tie whose held
    instrument cannot be settled (no `tracks`, or two entries disagreeing)
    is left alone, counted and logged, because a write the writer cannot
    justify is a command slot the clock and the slides compete for.

    `envelopes` maps a Goattracker instrument number to the `(ad, sr)` pair
    `_write_instruments` will emit for it -- from `record_envelope`, so the
    two cannot disagree.

    `alias` maps a legato clone's number to its instrument's, for a pass run
    after `legato_tie_clones`: a channel holding the clone holds its
    instrument's envelope (`clone` is the record's bytes), so a tie back
    into that instrument changes nothing.
    """
    alias = alias or {}
    entry = _entry_instruments(tracks, patterns) if tracks else {}
    out: List[List[int]] = []
    placed = short = unknown = 0
    for pn, pattern in enumerate(patterns):
        rows = list(pattern)
        n = len(rows) // 4
        held = {alias.get(i, i) for i in entry.get(pn, set())}
        live = next(iter(held)) if len(held) == 1 else 0

        def free(q: int) -> bool:
            return (0 <= q < n and rows[q * 4] == GT_REST
                    and rows[q * 4 + 1] == 0 and rows[q * 4 + 2] == 0)

        for r in range(n):
            k = r * 4
            note, instr, cmd, data = rows[k], rows[k + 1], rows[k + 2], rows[k + 3]
            prev = live
            if instr:
                live = alias.get(instr, instr)
            if not GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                continue
            if cmd != CMD_TONEPORTA or data != 0 or not instr:
                continue
            # `skip`: rows `legato_tie_clones` will respell as a legato
            # clone, which loads its own envelope at the note (gplay.c:397);
            # `only`: the rows it declined, given this pass after all.
            if skip and (pn, r) in skip:
                continue
            if only is not None and (pn, r) not in only:
                continue
            if not prev:
                unknown += 1
                continue
            if instr == prev or instr not in envelopes:
                continue
            ad, sr = envelopes[instr]
            if free(r - 1):
                rows[k - 4:k] = [GT_REST, instr, CMD_SETSR, sr & 0xFF]
                writes: tuple = ((CMD_SETAD, 0, ad),)
            else:
                writes = ((CMD_SETSR, instr, sr), (CMD_SETAD, 0, ad))
            rr = r + 1
            for c, who, v in writes:
                if free(rr):
                    rows[rr * 4 + 1:rr * 4 + 4] = [who, c, v & 0xFF]
                    rr += 1
                else:
                    short += 1
                    break
            placed += 1
        out.append(rows)
    if log is not None and (placed or unknown):
        log(f"Tied instrument change..: {placed} row(s) given the new "
            f"instrument's envelope"
            + (f", {short} short of a free hold row" if short else "")
            + (f", {unknown} whose held instrument could not be settled"
               if unknown else ""))
    return out


def legato_tie_family(sid: SidFile, det: Detection) -> bool:
    """True where the player's instrument start is skipped by the note
    byte's bit 7 and by nothing else: `LDA flag / BMI / LDA pulse,X / STA
    $D402,Y`, with `flag` the cell the note store (`INY / LDA (patt),Y / STA
    flag / AND #$7F`) wrote. Both spellings of `detect`'s `note_flag` start
    with that store. Mega_Apocalypse's store is the same `INY / LDA (patt),Y
    / STA $5001 / AND #$7F` (its NOTE goes on to zero page, `$4B80 STA
    $B9,X`, which is what `note_flag`'s spellings do not allow for) and its
    `$4BB0 LDA $5001 / BMI $4BF2` skips the pulse, AD, SR and per-voice
    sweep seeds: the decoder reads the bit there under `counter_fall`
    (`patterns._build_raw_pattern`'s `legato_bit7`), so that player is in
    the family on the same two shapes."""
    if det.pattern_dialect != "classic" or not (
            det.note_flag or det.counter_fall is not None):
        return False
    data = sid.data
    gate = search_file(data, LEGATO_TIE_GATE_SHAPE)
    store = search_file(data, LEGATO_TIE_FLAG_STORE_SHAPE)
    if gate < 0 or store < 0:
        return False
    return data[gate + 1:gate + 3] == data[store + 4:store + 6]


def classic_tie_restart_family(sid: SidFile, det: Detection) -> Optional[str]:
    """Where a classic player with no legato marker re-runs its instrument
    start on EVERY fetched event, a tie's landing included: "record" or
    "voice" by what its pulse write means, else None (see
    `CLASSIC_TIE_START_SHAPES`).

    Read off the code: the block `LDA wave,X / AND mask / STA $D404,Y / LDA
    pulse,X / STA $D402,Y`, whose `mask` is the cell an `LDA #$FF / STA
    mask` reloads right before the status fetch (`LDA (ptr),Y`) -- so the
    gate goes back on for every event that is not a rest -- with no `AND
    #$20` between that fetch and the block: the tie's bit is read at the
    note's end and nowhere on the way in. "voice" where the `STA $D402,Y` is
    followed by `PHA` (the start reseeds per-voice sweep cells: a tie
    restarts the sweep), "record" where it is not (the sweep lives in the
    record and the fetch writes its live value: a tie into the same
    instrument moves no pulse). A note_flag player is
    `legato_tie_family`'s, whatever its block looks like."""
    if det.pattern_dialect != "classic" or det.note_flag:
        return None
    data = sid.data
    for shape in CLASSIC_TIE_START_SHAPES:
        at = search_file(data, shape)
        if at < 0:
            continue
        zp = data[at + 3] == 0x25
        mask = data[at + 4:at + (5 if zp else 6)]
        reload = bytes((0xA9, 0xFF, 0x85 if zp else 0x8D)) + mask
        k = data.rfind(reload, max(0, at - CLASSIC_TIE_START_WINDOW), at)
        if k < 0:
            continue
        fetch = k + len(reload)
        if not (fetch + 1 < at and data[fetch] == 0xB1):
            continue
        if data.find(b"\x29\x20", fetch, at) >= 0:
            continue
        pulse = at + (14 if zp else 15)
        return "voice" if data[pulse] == 0x48 else "record"
    return None


def note_bit7_rows(patterns: List[List[int]], known: dict,
                   decoded: int, ghosts: tuple = ()) -> dict:
    """Pattern index -> the rows whose note byte carried bit 7 (or None:
    unknown). `known` is `patterns.PatternList.note_bit7` for the first
    `decoded` patterns; every pattern appended since is a copy some pass made
    with its notes in place, attributed by note column where exactly one
    known pattern's notes match and every such match carries one set
    (`patterns.inherit_free_rows`' rule, with an unknown source counting as
    a set of its own so a copy that might be its is unattributed).

    `ghosts` is `patterns.PatternList.ghosts`: the `(note column, rows)` of
    decoded patterns `drop_unplayed_patterns` removed. They no longer have
    a number but were candidates for the match above, and a copy whose
    notes they shared stays unattributed exactly as it was with them in
    the list."""
    def notes(p):
        return tuple(p[4 * r] for r in range(len(p) // 4))

    out: dict = {}
    by_notes: dict = {}
    for idx in range(min(decoded, len(patterns))):
        flags = known.get(idx)
        out[idx] = flags
        by_notes.setdefault(notes(patterns[idx]), set()).add(flags)
    for col, flags in ghosts:
        by_notes.setdefault(col, set()).add(flags)
    for idx in range(decoded, len(patterns)):
        found = by_notes.get(notes(patterns[idx]), set())
        out[idx] = next(iter(found)) if len(found) == 1 else None
    return out


def legato_tie_rows(patterns: List[List[int]], bit7: dict) -> set:
    """(pattern, row) of every tie row whose landing note restarts the
    instrument: `CMD_TONEPORTA 00` on a note, in a pattern whose bit-7 rows
    are known, on a row not among them."""
    rows = set()
    for pn, pat in enumerate(patterns):
        flags = bit7.get(pn)
        if flags is None:
            continue
        for r in range(len(pat) // 4):
            k = r * 4
            if (GT_FIRST_NOTE <= pat[k] <= GT_LAST_NOTE
                    and pat[k + 2] == CMD_TONEPORTA and pat[k + 3] == 0
                    and r not in flags):
                rows.add((pn, r))
    return rows


def flagged_tie_rows(patterns: List[List[int]], bit7: dict) -> set:
    """(pattern, row) of every tie row (`CMD_TONEPORTA 00` on a note) whose
    note byte carried bit 7: the complement of `legato_tie_rows`.

    In the legato-marker player the flag skips the pulse AND the envelope
    write (`free_note_skips_two_stage`), so a flagged tie that names another
    instrument latches it and loads nothing in the original either."""
    rows = set()
    for pn, pat in enumerate(patterns):
        for r in (bit7.get(pn) or ()):
            k = r * 4
            if (k + 3 < len(pat) and GT_FIRST_NOTE <= pat[k] <= GT_LAST_NOTE
                    and pat[k + 2] == CMD_TONEPORTA and pat[k + 3] == 0):
                rows.add((pn, r))
    return rows


def _lapped_tracks(tracks: List[List[int]]) -> List[List[int]]:
    """Each orderlist followed by a second lap from its restart position, so
    `_entry_instruments` (which calls this itself -- do not lap twice: the
    appended `$FF 00` would add a lap from position 0 the player never
    plays) sees the instrument a channel carries across the loop as well as
    the first time through. A restart out of range (the tune ends,
    gplay.c:969 `songptr >= songlen` stops the song) adds nothing."""
    out = []
    for t in tracks:
        end = t.index(0xFF) if 0xFF in t else None
        if end is None or end + 1 >= len(t) or t[end + 1] >= end:
            out.append(list(t))
            continue
        out.append(list(t[:end]) + list(t[t[end + 1]:end]) + [0xFF, 0x00])
    return out


def _pattern_successors(tracks: List[List[int]], count: int) -> dict:
    """Pattern number -> the set of patterns a channel plays NEXT after it,
    over every orderlist in play order (repeats honoured, transposes
    skipped -- `_entry_instruments`' walk), the restart followed one lap
    (`_lapped_tracks`). A pattern the song ends on (no restart, or one out
    of range: gplay.c:969 stops the song) has no successor from there."""
    nxt: dict = {}
    for track in _lapped_tracks(tracks):
        prev, repeat, operand = None, 1, False
        for b in track:
            if operand:
                operand = False
                continue
            if b == 0xFF:
                operand = True
                continue
            if 0xE0 <= b < 0xFF:
                continue
            if 0xD0 <= b < 0xE0:
                repeat = b - 0xD0 + 1
                continue
            if b >= count:
                continue
            for _ in range(repeat):
                if prev is not None:
                    nxt.setdefault(prev, set()).add(b)
                prev = b
            repeat = 1
    return nxt


def _successor_relatch(out: List[List[int]], pn: int, base: int,
                       entry: dict, successors: dict):
    """For a tie on pattern `pn`'s LAST row: (successors whose row 0 must
    name `base`, None), or (None, decline reason).

    The clone stays latched across the pattern boundary -- gplay.c:912
    replaces `cptr->instr` only where a row names one, player.s:1251
    `mt_instr` likewise -- and both players test the legato bit of the
    instrument latched at the fetch (gplay.c:930, after :912), so a
    successor whose first note comes before any row names an instrument
    would play that note legato. A successor that names nothing at all
    carries the clone on into the pattern after it. Writing `base` on such
    a successor's row 0 re-latches it (gplay.c:912 stores it; on a note row
    it is the instrument the note was going to play anyway). It is taken
    only where `_entry_instruments` settles the successor on exactly
    `base` -- every other way into it already holds `base`, so the write
    changes nothing they hear -- and only where the copy still packs
    (`PACKED_PATTERN_LIMIT`, greloc.c packpattern): the column costs a
    byte."""
    need = []
    for q in sorted(successors.get(pn, ())):
        pat = out[q]
        covered = False
        for r in range(len(pat) // 4):
            note, ins = pat[4 * r], pat[4 * r + 1]
            if note == 0xFF:
                break
            if ins:
                covered = True
                break
            if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                break
        if covered:
            continue
        if entry.get(q) != {base}:
            return None, "successor entered holding another instrument"
        trial = list(pat)
        trial[1] = base
        if packed_pattern_size(pattern_rows(trial)) > PACKED_PATTERN_LIMIT:
            return None, "successor would pack past the limit"
        need.append(q)
    return need, None


def _position_entries(tracks: List[List[int]],
                      patterns: List[List[int]]) -> dict:
    """(track index, orderlist position) -> the set of instruments a channel
    holds entering the pattern named there: `_entry_instruments`' walk,
    lapped the same way, kept per position instead of per pattern. A
    position the restart re-enters is the same position on both laps, and a
    repeat (`$D0+n`) plays one position n times, so either can give one
    position two instruments."""
    out: dict = {}
    for ti, track in enumerate(_lapped_tracks(tracks)):
        raw = tracks[ti]
        end = raw.index(0xFF) if 0xFF in raw else len(raw)
        current, repeat, operand = _track_start(None, ti), 1, False
        for pos, b in enumerate(track):
            if operand:
                operand = False
                continue
            if b == 0xFF:
                operand = True
                continue
            if 0xE0 <= b < 0xFF:
                continue
            if 0xD0 <= b < 0xE0:
                repeat = b - 0xD0 + 1
                continue
            if b >= len(patterns):
                continue
            # The second lap is `raw[restart:end]` appended at `end`.
            at = pos if pos < end else raw[end + 1] + pos - end
            pat = patterns[b]
            for _ in range(repeat):
                out.setdefault((ti, at), set()).add(current)
                for r in range(0, len(pat), 4):
                    if pat[r] == 0xFF:
                        break
                    if pat[r + 1]:
                        current = pat[r + 1]
            repeat = 1
    return out


def _first_named_row(pat: List[int]) -> int:
    """The first row whose instrument column names one (the row count where
    none does): every row before it plays what the channel entered with."""
    n = len(pat) // 4
    for r in range(n):
        if pat[4 * r] == 0xFF:
            return r
        if pat[4 * r + 1]:
            return r
    return n


def entry_instrument_split(tracks: List[List[int]],
                           patterns: List[List[int]], rows: set,
                           limit: int = _SONG_MAX_PATTERNS, log=None,
                           only=None):
    """`_entry_instrument_split`, the pass itself (see there)."""
    return _entry_instrument_split(tracks, patterns, rows, limit, log, only)


def entry_split_has_work(tracks: List[List[int]], patterns: List[List[int]],
                         rows: set) -> bool:
    """Whether `entry_instrument_split` would copy any pattern for `rows` --
    the question `build` asks before a phase split is allowed to switch the
    split off. Not the pass's public name, so it is no call of the pass."""
    return bool(_entry_instrument_split(tracks, patterns, rows)[2])


def _entry_instrument_split(tracks: List[List[int]],
                            patterns: List[List[int]], rows: set,
                            limit: int = _SONG_MAX_PATTERNS, log=None,
                            only=None):
    """Copy each pattern a clone respell (`_respell_on_clones`) would decline
    as "entered with two instruments" once per instrument it is entered
    with, and repoint every orderlist position at the copy for the
    instrument that position enters holding. Returns (tracks, patterns,
    {copy: source}); the arguments are not touched.

    A copy is byte-identical and every position still plays the same
    bytes, so nothing anyone hears changes here: the instrument a position
    is entered with is set by the patterns before it, which no copy moves.
    What changes is that each copy is entered with ONE instrument, which
    `_entry_instruments` then settles, so a respell row before the
    pattern's first named instrument has a base to clone. Wanted: a pattern
    with two entry instruments holding one of `rows` before its first named
    instrument; and a successor of a pattern whose LAST row is one of
    `rows`, where the successor has two entry instruments and names none
    before its first note (`_successor_relatch` declines it as "successor
    entered holding another instrument" -- the re-latch needs the successor
    settled on the tie's base).

    A position that is itself entered with two instruments -- a repeat whose
    pattern names one, or the restart re-entering on another lap's -- has no
    copy to point at and stays on the source, still unsettled; where none
    does, the instrument met first (by track, then position) keeps the
    source number.
    `only`, where given, restricts the patterns copied (`build._heard_splits`).
    The copies are numbered past the table; a pattern whose copies would
    take it past `limit` (gcommon.h MAX_PATT) is left whole."""
    entry = _entry_instruments(tracks, patterns)
    successors = _pattern_successors(tracks, len(patterns))
    want: Set[int] = set()
    by_pattern: dict = {}
    for pn, r in rows:
        if pn < len(patterns):
            by_pattern.setdefault(pn, []).append(r)
    for pn, rs in by_pattern.items():
        pat = patterns[pn]
        n = len(pat) // 4
        if len(entry.get(pn, ())) > 1 and min(rs) < _first_named_row(pat):
            want.add(pn)
        if not any(r + 1 >= n or pat[4 * r + 4] == 0xFF for r in rs):
            continue
        for q in successors.get(pn, ()):
            if len(entry.get(q, ())) < 2:
                continue
            first = _first_named_row(patterns[q])
            note = next((r for r in range(len(patterns[q]) // 4)
                         if GT_FIRST_NOTE <= patterns[q][4 * r] <= GT_LAST_NOTE),
                        None)
            if note is not None and note < first:
                want.add(q)
    if only is not None:
        want &= set(only)
    if not want:
        return tracks, patterns, {}
    at = _position_entries(tracks, patterns)
    new_tracks = [list(t) for t in tracks]
    new_patterns = [list(p) for p in patterns]
    copies: dict = {}
    for p in sorted(want):
        groups: dict = {}
        mixed = False
        for (ti, pos), held in sorted(at.items()):
            if tracks[ti][pos] != p:
                continue
            if len(held) == 1:
                groups.setdefault(next(iter(held)), []).append((ti, pos))
            else:
                mixed = True
        order = list(groups)       # first met in track, then position
        moved = order if mixed else order[1:]
        if not moved or len(new_patterns) + len(moved) > limit:
            continue
        for ins in moved:
            c = len(new_patterns)
            new_patterns.append(list(patterns[p]))
            copies[c] = p
            for ti, pos in groups[ins]:
                new_tracks[ti][pos] = c
    if log is not None and copies:
        log(f"Entry instrument split..: {len(copies)} pattern cop(ies) of "
            + ", ".join(f"{p:02X}" for p in sorted(set(copies.values())))
            + ", one per instrument a position enters with, for the "
            "clone respell")
    return new_tracks, new_patterns, copies


def split_bit7_rows(rows: dict, copies: dict) -> dict:
    """`rows` (`note_bit7_rows`) with each `entry_instrument_split` copy given
    its source's bit-7 rows, in the order the copies were made (a copy of a
    copy follows its source). `note_bit7_rows` attributes a copy by its
    note column, which leaves it unknown where two decoded patterns share
    that column with different rows -- but a split copy is known to be its
    source's, so it is not asked. Updates `rows` and returns it."""
    for copy, source in copies.items():
        rows[copy] = rows.get(source)
    return rows


def legato_tie_clones(patterns: List[List[int]], rows: set,
                      tracks: Optional[List[List[int]]],
                      cloneable: Set[int], first_number: int,
                      last_number: int = 0, log=None, kind=None,
                      kinds: Optional[dict] = None, row_kind=None,
                      phased: Optional[dict] = None):
    """Respell each of `rows` (`legato_tie_rows`) as a plain note on a legato
    clone of the instrument it plays. Returns (patterns, clones, declined):
    `clones` is [(instrument, clone number)] in number order from
    `first_number`; `declined` the rows that kept `CMD_TONEPORTA 00`.
    `kind` splits an instrument's clones (`_respell_on_clones`); `kinds`,
    where given, is filled with {clone number: its kind}. `row_kind(pattern,
    row)` splits them by the ROW: a row it answers a tag for (not None) gets
    a clone of its own per (instrument, kind, tag), and `phased`, where
    given, is filled with {clone number: that tag} -- the wavetable start
    the caller points the clone at (`build_sng`'s phase-mismatched ties).

    The instrument column latches (gplay.c:912-913, player.s `mt_instr`), so
    a clone left latched would make the NEXT note legato too. The base is
    written back on the first later row that would otherwise inherit the
    clone: the next note row with an empty column, or -- where no note
    follows in the pattern -- the row after the tie, as a re-latch (the
    spelling `_tied_instrument_envelopes` uses). A tie on the pattern's LAST
    row has no row after it, so that pattern ends on the clone: the base is
    written on row 0 of each successor pattern (`_pattern_successors`)
    whose first note would otherwise inherit it, or that names nothing and
    would pass it on (`_successor_relatch`). The orderlists are already
    written when this runs, so a successor cannot be copied: one also
    entered holding another instrument declines the tie instead.

    A row declines, and keeps the old spelling, where the instrument it
    plays cannot be settled (an empty column before any row names one, the
    pattern entered with two instruments -- the orderlists are fixed here;
    `build_sng` splits such a pattern per entry instrument BEFORE writing
    them (`entry_instrument_split`), and what still declines is a position
    entered with two itself, or a split past MAX_PATT), where that
    instrument has no record to clone (`cloneable`), where a last-row tie's successors cannot
    take the re-latch (no `tracks`; a successor entered holding another
    instrument; one that would pack past `PACKED_PATTERN_LIMIT`), or where
    the numbers run out: `last_number` defaults to `GT_MAX_INSTRUMENTS`
    (gcommon.h MAX_INSTR - 1). The log names each decline's reason."""
    out, clone_of, declined, why = _respell_on_clones(
        patterns, rows, tracks, cloneable, first_number, last_number,
        clear_command=True, kind=kind, row_kind=row_kind)
    inner = {c: (key[0] if isinstance(key, _PhasedKey) else key)
             for key, c in clone_of.items()}
    if phased is not None:
        phased.update({c: key[1] for key, c in clone_of.items()
                       if isinstance(key, _PhasedKey)})
    if kind is not None and kinds is not None:
        kinds.update({c: inner[c][1] for c in inner})
    clones = sorted((((inner[c][0] if kind is not None else inner[c]), c)
                     for c in inner), key=lambda bc: bc[1])
    if log is not None and (clones or declined):
        log(f"Legato tie..............: "
            f"{len(rows) - len(declined)} tie row(s) on "
            f"{len(clones)} legato clone(s)"
            + (f", {len(declined)} kept CMD_TONEPORTA ("
               + "; ".join(f"{c} {w}" for w, c in sorted(why.items())) + ")"
               if declined else ""))
    return out, clones, declined


def clone_number_ceiling(patterns: List[List[int]], written: int) -> int:
    """The highest number a clone appended after record `written` may take:
    one below the lowest DANGLING reference -- an instrument byte some
    pattern names above `written` -- else `GT_MAX_INSTRUMENTS`.

    Clones are numbered upward from `written + 1`, and a dangling byte is
    only dangling because nothing sits at its number yet. A clone given that
    number would satisfy it: every row naming it (bytes that were never note
    data, in the patterns no orderlist reaches, on every corpus case so far)
    silently plays the clone, and build_sng's DANGLING warning, which tests
    `> written_instr`, stops reporting it. Every pattern is scanned, played
    or not, the same set that warning scans (`_highest_instrument_referenced`):
    the converter must not satisfy a reference it did not mean to."""
    taken = [p[k] for p in patterns for k in range(1, len(p), 4)
             if p[k] > written]
    return min(GT_MAX_INSTRUMENTS, min(taken) - 1) if taken \
        else GT_MAX_INSTRUMENTS


def _packed_patterns(tracks: List[List[int]], count: int) -> Set[int]:
    """The patterns gt2reloc marks `pattused` (greloc.c:200-218): those an
    orderlist names before its `$FF`, in a subtune whose three orderlists
    all have nonzero length. Every other pattern is dropped from the packed
    .sid, and an instrument named only there is not `instrused`
    (greloc.c:286-291)."""
    used: Set[int] = set()
    for g in range(0, len(tracks) - 2, 3):
        group = [t[:t.index(0xFF)] if 0xFF in t else list(t)
                 for t in tracks[g:g + 3]]
        if not all(group):
            continue
        for t in group:
            used.update(b for b in t if b < 0xD0 and b < count)
    return used


def legato_slip_decoy(patterns: List[List[int]],
                      tracks: Optional[List[List[int]]],
                      written: int,
                      number: int) -> Optional[Tuple[int, int, int]]:
    """A row that can carry gt2reloc's multispeed slip: (pattern, row,
    instrument it holds), or None.

    At -S2 and above greloc.c maps the instruments -- legato records last,
    in number order (:362-370) -- and only THEN bumps `numnohr` "for
    multispeed stability" (:811-815), so FIRSTLEGATOINSTR (:1134,
    `numnormal + numnohr + 1`) is one past the first legato record, and
    player.s `mt_nohr_legato` (`cmp #FIRSTLEGATOINSTR / bcc mt_skiphr`)
    gates that one record off at the fetch like a no-HR note. The packer is
    not ours to change, so the spelling hands it a record to slip on: a
    legato copy of the instrument a voice already holds, numbered below
    every real legato clone, named on a row where no note can play it.

    Such a record changes nothing either player does. Both read the
    instrument's class only at a NOTE fetch (gplay.c:930, player.s
    `mt_normalnote` -> `mt_nohr_legato`), and the row chosen is a rest
    (`GT_REST`, no note) whose next instrument byte comes before the next
    note in the same pattern, so no note is ever fetched holding it. On the
    rows it is latched, both players read only what a copy of the held
    record supplies unchanged: gatetimer (gplay.c:345 `& 0x3f`, player.s
    `mt_nonewpatt` loads `mt_insgatetimer`, which greloc.c:787 writes
    `& 0x3f`) and the vibrato parameter (gplay.c:408 `iptr->ptr[STBL]`;
    player.s reads `mt_insvibparam` per tick only under NOEFFECTS). The
    record is counted because greloc.c:291 marks any instrument a used
    pattern names, rest row or not.

    The row must be in a pattern greloc packs (`_packed_patterns`), with
    no instrument of its own; the instrument it holds is the last one an
    earlier row of the pattern names, else the one `_entry_instruments`
    settles every way in on, and must be a record already written
    (1..`written`); the extra column byte must still pack
    (`PACKED_PATTERN_LIMIT`), sized with the decoy's own `number`: greloc's
    packpattern drops an instrument byte equal to the last one the pattern
    named (greloc.c:1726-1744), so the next row's byte, redundant before,
    is emitted after the decoy -- the re-latch this spelling relies on.
    First such row in pattern-then-row order."""
    if not tracks:
        return None
    entry = _entry_instruments(tracks, patterns)
    for pn in sorted(_packed_patterns(tracks, len(patterns))):
        pat = patterns[pn]
        n = len(pat) // 4
        held = entry.get(pn, set())
        live = next(iter(held)) if len(held) == 1 else 0
        for r in range(n):
            k = 4 * r
            if pat[k] == 0xFF:
                break
            if pat[k + 1]:
                live = pat[k + 1]
                continue
            if pat[k] != GT_REST or not 1 <= live <= written:
                continue
            safe = False
            for q in range(r + 1, n):
                c = 4 * q
                if pat[c] == 0xFF:
                    break
                if pat[c + 1]:
                    safe = True
                    break
                if GT_FIRST_NOTE <= pat[c] <= GT_LAST_NOTE:
                    break
            if not safe:
                continue
            trial = list(pat)
            trial[k + 1] = number
            if packed_pattern_size(pattern_rows(trial)) > PACKED_PATTERN_LIMIT:
                continue
            return pn, r, live
    return None


class _PhasedKey(tuple):
    """A clone key `(inner key, tag)` for a row `row_kind` tagged: kept
    apart from the plain keys so a tagged row never shares a clone with an
    untagged one of the same instrument."""

    def __new__(cls, inner, tag):
        return super().__new__(cls, (inner, tag))


def _respell_on_clones(patterns: List[List[int]], rows: set,
                       tracks: Optional[List[List[int]]],
                       cloneable: Set[int], first_number: int,
                       last_number: int = 0, clear_command: bool = True,
                       uncloneable="no record to clone",
                       kind=None, refuse=None, row_kind=None):
    """`legato_tie_clones`' walk, shared with `free_note_variants`: each of
    `rows` names a clone of the instrument it plays, numbered from
    `first_number` per base, and the base is re-latched before anything
    inherits the clone (the rules and declines `legato_tie_clones` sets
    out). `clear_command` drops the row's command (the tie's
    `CMD_TONEPORTA 00`, which the clone replaces); a free note has no
    command of its own to drop and keeps whatever the column holds.
    `uncloneable` names the decline of a row whose instrument is not in
    `cloneable` -- a string, or a callable from that instrument to one --
    also of one entered with two instruments where NONE is and every one
    of them gives the same reason, since it declines for that whichever
    plays. `refuse(base, held)`, where given, may decline a cloneable row:
    it returns the reason, or None to take it. `kind(base, held)` -- `held`
    the instrument the channel holds just before the row, 0 where
    unsettled -- splits a base's clones
    by its value: one clone per (base, kind), keyed so in the returned map;
    None keys by base alone. `row_kind(pattern, row)`, where given, tags a
    row (None: untagged); a tagged row's key is a `_PhasedKey` of the key it
    would have had and its tag. Returns (patterns, {base or (base, kind):
    clone}, declined rows, {reason: count})."""
    last_number = last_number or GT_MAX_INSTRUMENTS
    entry = _entry_instruments(tracks, patterns) if tracks else {}
    successors = _pattern_successors(tracks, len(patterns)) if tracks else {}
    out = [list(p) for p in patterns]
    clone_of: dict = {}
    declined: set = set()
    why: dict = {}

    def decline(pn: int, r: int, reason: str) -> None:
        declined.add((pn, r))
        why[reason] = why.get(reason, 0) + 1

    def no_clone(base: int) -> str:
        return uncloneable(base) if callable(uncloneable) else uncloneable

    for pn, pat in enumerate(out):
        mine = sorted(r for p, r in rows if p == pn)
        if not mine:
            continue
        n = len(pat) // 4
        held = entry.get(pn, set())
        live = next(iter(held)) if len(held) == 1 else 0
        want = set(mine)
        for r in range(n):
            k = r * 4
            held_before = live
            if pat[k + 1]:
                live = pat[k + 1]
            if r not in want:
                continue
            base = live
            room = r + 1 < n and pat[k + 4] != 0xFF
            if not base:
                # Entered with two instruments none of which can be cloned,
                # all for one reason: whichever plays, the row declines for
                # that, so say so.
                reasons = ({no_clone(b) for b in held}
                           if len(held) > 1 and not held & cloneable else ())
                decline(pn, r, next(iter(reasons)) if len(reasons) == 1
                        else "entered with two instruments"
                        if len(held) > 1 else "instrument unsettled")
                continue
            if base not in cloneable:
                decline(pn, r, no_clone(base))
                continue
            reason = refuse(base, held_before) if refuse is not None else None
            if reason:
                decline(pn, r, reason)
                continue
            onward: List[int] = []
            if not room:
                if not tracks:
                    decline(pn, r, "last row, no orderlists")
                    continue
                need, reason = _successor_relatch(out, pn, base, entry,
                                                  successors)
                if need is None:
                    decline(pn, r, f"last row, {reason}")
                    continue
                onward = need
            # `live` is read from each row BEFORE its respell, so a tie chain
            # sees the base, not the clone the row before was given.
            key = base if kind is None else (base, kind(base, held_before))
            tag = row_kind(pn, r) if row_kind is not None else None
            if tag is not None:
                key = _PhasedKey(key, tag)
            if key not in clone_of:
                number = first_number + len(clone_of)
                if number > last_number:
                    decline(pn, r, "instrument numbers run out")
                    continue
                clone_of[key] = number
            pat[k + 1] = clone_of[key]
            if clear_command:
                pat[k + 2] = pat[k + 3] = 0
            if not room:
                for q in onward:
                    out[q][1] = base
                continue
            # Put the base back before anything inherits the clone: on the
            # next note, or on the next row where no note follows -- unless
            # a later row names an instrument first.
            relatch: Optional[int] = r + 1
            for q in range(r + 1, n):
                c = q * 4
                if pat[c] == 0xFF:
                    break
                if pat[c + 1]:
                    relatch = None
                    break
                if GT_FIRST_NOTE <= pat[c] <= GT_LAST_NOTE:
                    relatch = q
                    break
            if relatch is not None:
                pat[relatch * 4 + 1] = base
    return out, clone_of, declined, why


def free_note_skips_two_stage(sid: SidFile, det: Detection) -> bool:
    """True where a note whose byte carries bit 7 skips the two-stage
    attack: the legato-marker player (`legato_tie_family`) whose BMI on the
    flag jumps FORWARD over the read of the per-instrument frame counts
    (`det.two_stage_frames`, an absolute `LDA arr,X` / `LDA arr,Y` inside
    the skipped bytes).

    Auf_Wiedersehen_Monty, $E569 `LDA $EB2D / BMI $E5A3`: $E56E-$E5A0 write
    the pulse ($D402/$D403, the instruction `LEGATO_TIE_GATE_SHAPE` itself
    anchors on), the envelope ($D405/$D406), clear the sweep state and
    reload the drum counter $EB72 from `$EE0B,X` -- the frame-count array.
    A flagged note then finds the counter at 0 (it ran out on the previous
    note) and plays no attack frame, while $E5A3 still stores the record's
    waveform and the note re-attacks (C:/t/monty-v3-surplus-drum-ticks:
    NOPping the BMI adds exactly 30 noise frames in 60 s, one after each
    flagged note). Read off the code rather than assumed of the family: a
    player whose skipped block does not hold that read restarts its attack
    on every note, flag or not, and is left alone.

    Measured beyond Monty (C:/t/monty-bit7-note-skips-drum-and-pulse/r2,
    siddump-rt, presets): ACE_II (-S3, `$E180 BMI $E1B7` over the
    `$E627,X` reload, `DEC $E584,X` its consumers) and Deep_Strike (-S3)
    play neither the attack nor the pulse reset on a flagged note, and the
    variant matches both frame for frame; Sigma_Seven's `$11` attack frames
    136 -> 120 and Sanxion sub 0's 40 -> 32 land on the original's 120 and
    32. NOT modelled: the counter is assumed run out (a flagged note after
    a note shorter than its own attack would finish that attack), and the
    variant's envelope is its record's, where the original keeps the
    previous note's (the same record on every Monty row it takes)."""
    if (not det.effect_two_stage or det.two_stage_frames < 0
            or not legato_tie_family(sid, det)):
        return False
    data = sid.data
    gate = search_file(data, LEGATO_TIE_GATE_SHAPE)
    rel = data[gate + 4]
    if rel >= 0x80:
        return False                  # a backward branch skips nothing
    want = sid.to_address(det.two_stage_frames)
    end = min(gate + 5 + rel, len(data))
    return any(data[k] in (0xBD, 0xB9)
               and data[k + 1] | (data[k + 2] << 8) == want
               for k in range(gate + 5, end - 2))


def free_note_rows(patterns: List[List[int]], bit7: dict) -> set:
    """(pattern, row) of every note row whose note byte carried bit 7
    (`note_bit7_rows`) and that restarts its instrument in Goattracker:
    a row with `CMD_TONEPORTA` does not (gplay.c, `newcommand !=
    CMD_TONEPORTA` around the whole instrument init), and a tie landing is
    already that -- legato, which is what a flagged note after a held gate
    is in the original too (`legato_tie_rows` takes the unflagged ones)."""
    rows = set()
    for pn, pat in enumerate(patterns):
        flags = bit7.get(pn)
        if not flags:
            continue
        for r in flags:
            k = 4 * r
            if (k + 3 < len(pat) and GT_FIRST_NOTE <= pat[k] <= GT_LAST_NOTE
                    and pat[k + 2] != CMD_TONEPORTA):
                rows.add((pn, r))
    return rows


def free_note_attack_bits(sid: SidFile, det: Detection) -> Optional[int]:
    """The effect-byte bits under which the player reads the frame counter a
    flagged note leaves unloaded -- $04, $40 or both -- or None where that
    is not read off the code, or a reader sits behind any other bit.

    The block `free_note_skips_two_stage` finds pushes the frame count last,
    so its first `PLA / STA counter,X` stores the counter (Lightforce $F226
    `STA $F5FC,X`). Every `LDA counter,X` in the file must sit behind a guard
    on the record's effect byte (record +7, copied to a cell by `LDA
    instr+7,Y / STA cell`): `LDA cell / AND #bits / BEQ` (the two-stage
    waveform, $04, Lightforce $F414) or `BIT cell / BVC` (the fixed attack
    pitch, $40, Lightforce $F4A1). Then the counter drives nothing but those
    two stages, and `free_note_record_has_attack` accounts for every one our
    wavetable writes -- so a record it says has none plays, on a flagged
    note, exactly its full start without the pulse reseed
    (`free_note_variants`' pulse-only variant). Read at 6e467ff plus the
    cycle-5 merge: all 34 corpus files `free_note_skips_two_stage` accepts
    resolve to $44, or to $04 alone (Chain_Reaction, Flash_Gordon,
    Kings_of_the_Beach_ingame, Thanatos, W_A_R, W_A_R_Preview, Zoolook)."""
    if not free_note_skips_two_stage(sid, det):
        return None
    data = sid.data
    gate = search_file(data, LEGATO_TIE_GATE_SHAPE)
    end = min(gate + 5 + data[gate + 4], len(data))
    k = data.find(b"\x68\x9D", gate + 5, end)
    if k < 0 or k + 4 > end:
        return None
    counter = data[k + 2:k + 4]
    fx_at = sid.to_address(det.instr_start + 7)
    fx_load = (bytes((0xB9, fx_at & 0xFF, fx_at >> 8)),
               bytes((0xBD, fx_at & 0xFF, fx_at >> 8)))
    bits = 0
    at = data.find(b"\xBD" + counter)
    if at < 0:
        return None
    while at >= 0:
        if at >= 7 and data[at - 4] == 0x29 and data[at - 2] == 0xF0:
            cell = data[at - 6:at - 4] if data[at - 7] == 0xAD else None
            bits |= data[at - 3]
        elif at >= 5 and data[at - 5] == 0x2C and data[at - 2] == 0x50:
            cell = data[at - 4:at - 2]
            bits |= 0x40
        else:
            return None
        if cell is None or not any(
                data.find(load + b"\x8D" + cell) >= 0 for load in fx_load):
            return None
        at = data.find(b"\xBD" + counter, at + 1)
    return bits if not bits & ~0x44 else None


def free_note_record_has_attack(sid: SidFile, det: Detection,
                                record: int) -> bool:
    """Record `record`'s full start plays a counter-driven attack -- one a
    flagged note skips in the original: its effect byte's bit 2 set, and a
    nonzero attack waveform and frame count (the two-stage block, the record
    half of `free_note_wave_start`'s test, readable before any wavetable is
    laid out); or, on a player with the bit-$80 drum, bits $80 and $40 and
    a nonzero frame count (the drum's fixed-pitch prologue, which
    `_sfx_drum_entries` plays once per note on the same counter).

    The ONE definition both free-note respells read. A record the player's
    counter also drives but our wavetable writes nothing for counts as none:
    $04 with attack waveform 0 (`_two_stage_entries` returns None). Its full
    start already plays no attack, so a pulse-only variant drops nothing a
    flagged note keeps. No corpus row the free-note pass sees plays one
    (C:/t/free-note-pulse-only-variant/attack_rows.py, presets, at 6e467ff
    plus the cycle-5 merge).

    **A record that is exactly $40 now counts as having an attack**
    (`fixed_attack_only`): until the wavetable emitted its fixed pitch
    (Lightforce record 6, Knucklebusters 13) its full start played none, and
    this said so. It plays one now, so a flagged note on it must not take the
    full start with only the pulse dropped; `free_note_wave_start` returns 0
    for it (it has no `$04` second stage to enter past) and the row declines
    "attack the wavetable cannot skip". No corpus row the free-note pass sees
    plays one, so no byte moves on that account
    (tests/test_fixed_attack_only.py)."""
    data = sid.data
    base = det.instr_start + record * det.instr_stride
    at = det.two_stage_wave + record * det.instr_stride
    fr = det.two_stage_frames + record * det.instr_stride
    if (record < 0 or det.instr_start < 0 or det.two_stage_wave < 0
            or max(base + 7, at, fr) >= len(data) or not data[fr]):
        return False
    fx = data[base + 7]
    if fx & 0x04 and data[at]:
        return True
    if fixed_attack_only(sid, det, record) is not None:
        return True
    return bool(det.sfx_pitch >= 0 and det.effect_bit40
                and fx & 0xC0 == 0xC0)


def free_note_split_rows(patterns: List[List[int]], rows: set,
                         tracks: List[List[int]], skippable: Set[int]) -> set:
    """The `free_note_rows` worth an `entry_instrument_split`: those whose
    instrument could be one of `skippable` (the GT numbers whose record
    `free_note_record_has_attack`). A row before its pattern's first named
    instrument can be any instrument the pattern is entered with
    (`_entry_instruments`); a later one plays the last instrument named
    above it. A row that can only play records with no attack is left
    out: there it can at most take a pulse-only variant, which this split
    is not extended to (`free_note_variants`)."""
    entry = _entry_instruments(tracks, patterns)
    out = set()
    for pn, r in rows:
        if pn >= len(patterns):
            continue
        pat = patterns[pn]
        live = 0
        for q in range(min(r + 1, len(pat) // 4)):
            if pat[4 * q] == 0xFF:
                break
            if pat[4 * q + 1]:
                live = pat[4 * q + 1]
        can = {live} if live else entry.get(pn, set())
        if can & skippable:
            out.add((pn, r))
    return out


def free_note_wave_start(sid: SidFile, det: Detection, record: int,
                         wave_entries: List[tuple], start: int) -> int:
    """The wavetable row of record `record`'s SECOND stage, in the two-stage
    block that starts at row `start` (1-based, the instrument's byte 2); 0
    where the block is not one this can skip into.

    `_two_stage_entries` ends every block that does not hold its attack
    pitch with `[second, $FF] / [$00, $00]`: the record's own waveform at
    the played note, then stop -- lead, attack and any fixed-pitch hold all
    come before it. A free note (`free_note_skips_two_stage`) plays exactly
    that tail from its first frame. Checked on the finished entries, not
    re-derived: the first jump after `start` must be a stop, the entry
    before it the record's second-stage waveform at relative note 0, and
    the record's attack byte must stand somewhere ahead of it -- otherwise
    there is no attack in the block to skip (pitch-seq, a held attack that
    loops, another emitter's block), and 0 is returned."""
    if start <= 0 or not free_note_record_has_attack(sid, det, record):
        return 0
    data = sid.data
    base = det.instr_start + record * det.instr_stride
    at = det.two_stage_wave + record * det.instr_stride
    if not data[base + 7] & 0x04:
        return 0                      # the drum's prologue: no second stage
    wave = data[base + 2]
    second = _second_stage_base(wave)
    second |= wave & 0x01
    block = wave_entries[start - 1:start - 1 + _gw_constants.GT_MAX_TABLELEN]
    stop = next((k for k, (left, _r) in enumerate(block)
                 if left == GT_WAVE_JUMP), None)
    if stop is None or stop < 2 or block[stop][1] != 0x00:
        return 0
    if block[stop - 1] != (second, 0x00):
        return 0
    if data[at] not in (left for left, _r in block[:stop - 1]):
        return 0
    return start + stop - 1


def free_note_variants(patterns: List[List[int]], rows: set,
                       tracks: Optional[List[List[int]]],
                       starts: dict, first_number: int,
                       last_number: int = 0, log=None,
                       pulse_only: Set[int] = frozenset(),
                       no_variant: Optional[dict] = None,
                       same_pulse: Optional[dict] = None):
    """`_free_note_variants`, the pass itself (see there)."""
    return _free_note_variants(patterns, rows, tracks, starts, first_number,
                               last_number, log, pulse_only, no_variant,
                               same_pulse)


def free_note_has_work(patterns: List[List[int]], rows: set,
                       tracks: Optional[List[List[int]]],
                       starts: dict, first_number: int,
                       pulse_only: Set[int] = frozenset()) -> bool:
    """Whether `free_note_variants` would respell any of `rows` onto a
    variant -- not the pass's public name, so it is no call of the pass."""
    return bool(_free_note_variants(patterns, rows, tracks, starts,
                                    first_number, 0, None, pulse_only)[1])


def _free_note_variants(patterns: List[List[int]], rows: set,
                        tracks: Optional[List[List[int]]],
                        starts: dict, first_number: int,
                        last_number: int = 0, log=None,
                        pulse_only: Set[int] = frozenset(),
                        no_variant: Optional[dict] = None,
                        same_pulse: Optional[dict] = None):
    """Respell each of `rows` (`free_note_rows`) on a variant of the
    instrument it plays whose wavetable starts at the second stage
    (`starts`: GT number -> `free_note_wave_start`) and whose pulse pointer
    is 0, so the note neither plays the attack nor reseeds the pulse
    (gplay.c's `if (iptr->ptr[PTBL])`, player.s `mt_inspulseptr` "if
    nonzero": the running pulse program carries on, as the original's sweep
    does). Same walk, re-latch and declines as `legato_tie_clones`
    (`_respell_on_clones`), except that the row keeps its command.

    `pulse_only` are the numbers in `starts` whose record has no attack
    (`free_note_record_has_attack` False; `starts` holds its own wavetable
    start): the variant only drops the pulse pointer. The skipped block is
    the same whatever the record holds, so the original still keeps the
    running width there -- but sweeps it with the NEW record's rate and
    bounds, read through the record each frame (Lightforce $F329-$F387),
    where pointer 0 carries on the previous INSTRUMENT's pulse program. The
    two agree only where that is the same record, so a pulse-only row is
    taken only where the channel holds its own instrument just before it:
    "follows another instrument" otherwise, "follows an unsettled
    instrument" where that is not known. `no_variant` maps a number
    outside `starts` to the reason its rows decline (default "no two-stage
    attack to skip"). `same_pulse` maps a clone's number to the base whose
    pulse pointer it carries unchanged (a legato clone of the base): a
    channel holding the clone runs the base's own pulse program, so the
    pulse-only test reads it as holding the base.
    Returns (patterns, [(instrument, variant number)], declined)."""
    reasons = no_variant or {}
    same = same_pulse or {}

    def refuse(base: int, held: int) -> Optional[str]:
        held = same.get(held, held)
        if base not in pulse_only or held == same.get(base, base):
            return None
        return ("follows another instrument" if held
                else "follows an unsettled instrument")

    out, clone_of, declined, why = _respell_on_clones(
        patterns, rows, tracks, set(starts), first_number, last_number,
        clear_command=False,
        uncloneable=lambda b: reasons.get(b, "no two-stage attack to skip"),
        refuse=refuse)
    variants = sorted(((b, c) for b, c in clone_of.items()),
                      key=lambda bc: bc[1])
    only = sum(b in pulse_only for b, _c in variants)
    if log is not None and (variants or declined):
        log(f"Free note (bit 7).......: "
            f"{len(rows) - len(declined)} flagged note row(s) on "
            f"{len(variants)} variant(s) with no attack stage and no pulse "
            "reset"
            + (f" ({only} pulse-only: the record has no attack)"
               if only else "")
            + (f", {len(declined)} kept the full start ("
               + "; ".join(f"{c} {w}" for w, c in sorted(why.items())) + ")"
               if declined else ""))
    return out, variants, declined


def _envelope_flow(patterns: List[List[int]], tracks: List[List[int]],
                   envelopes: dict, targets: set, hold: set) -> dict:
    """(pattern, row) of each of `targets` -> the set of `(held instrument,
    envelope pair)` the channel has just before that row, over every
    orderlist in play order (`_entry_instruments`' walk and laps).

    The pair on the chip is NOT the last instrument a row named. A note row
    loads its instrument's pair unless it carries `CMD_TONEPORTA`
    (gplay.c:354 around :397, player.s:833-835), so a tie that names an
    instrument latches it without loading it, and `CMD_SETAD` /
    `CMD_SETSR` rewrite one half. `envelopes` maps an instrument number to
    its `(ad, sr)`; a pair is None where the walk cannot know it (the tune's
    first note has not been played, an instrument with no record, a half
    written over an unknown one). Rows in `hold` load nothing (the caller
    respells them to carry the pair)."""
    seen: dict = {}
    for ti, track in enumerate(_lapped_tracks(tracks)):
        live, pair = _track_start(None, ti), None
        repeat, operand = 1, False
        for b in track:
            if operand:
                operand = False
                continue
            if b == 0xFF:
                operand = True
                continue
            if 0xE0 <= b < 0xFF:
                continue
            if 0xD0 <= b < 0xE0:
                repeat = b - 0xD0 + 1
                continue
            if b >= len(patterns):
                continue
            pat = patterns[b]
            for _ in range(repeat):
                for r in range(len(pat) // 4):
                    k = r * 4
                    note, ins, cmd, data = pat[k:k + 4]
                    if note == 0xFF:
                        break
                    if ins:
                        live = ins
                    if (b, r) in targets:
                        seen.setdefault((b, r), set()).add((live, pair))
                    if (GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                            and cmd != CMD_TONEPORTA and (b, r) not in hold):
                        pair = envelopes.get(live)
                    if cmd == CMD_SETAD:
                        pair = (data, pair[1]) if pair else None
                    elif cmd == CMD_SETSR:
                        pair = (pair[0], data) if pair else None
            repeat = 1
    return seen


def _drop_tie_writes(patterns: List[List[int]],
                     tracks: List[List[int]], envelopes: dict, ties: set):
    """The `CMD_SETSR` / `CMD_SETAD` rows `_tied_instrument_envelopes` put
    beside each of `ties` (flagged tie rows, `flagged_tie_rows`), cleared
    where some way into them holds a pair that write would change.
    Returns (patterns, rows cleared).

    The pass writes the tie's new instrument's pair, which is right for a
    player that reloads it on every tie and a no-op where the chip already
    holds it. A flagged tie loads nothing in the original, so after a
    declined free note that kept an earlier pair the write loads the named
    instrument's over it (Flash_Gordon pattern $47 row 4: `$2C9C` over the
    held `$366C`, 2162 frames of the one 52 s note). The row keeps its
    instrument column (a latch, as the pass wrote it) and loses the
    command: made here, after `_vibrato_command_pass`, it frees no hold
    row for another pass to fill (the same drop before it moved
    Chain_Reaction's aud -0.47 pp, where the write was a no-op). The walk is
    repeated with the rows already cleared, whose downstream pair is then
    the held one."""
    out = [list(p) for p in patterns]
    cand: dict = {}
    for pn, r in ties:
        pat = out[pn]
        pair = envelopes.get(pat[4 * r + 1])
        if pair is None:
            continue
        for q in range(max(r - 1, 0), min(r + 3, len(pat) // 4)):
            k = q * 4
            if q != r and pat[k + 2] == CMD_SETAD and pat[k + 3] == pair[0]:
                cand[(pn, q)] = 0
            elif q != r and pat[k + 2] == CMD_SETSR and pat[k + 3] == pair[1]:
                cand[(pn, q)] = 1
    done: set = set()
    for _ in range(16):
        seen = _envelope_flow(out, tracks, envelopes, set(cand), set())
        step = 0
        for (pn, q), half in list(cand.items()):
            k = q * 4
            if any(pair is not None and pair[half] != out[pn][k + 3]
                   for _live, pair in seen.get((pn, q), ())):
                out[pn][k + 2] = out[pn][k + 3] = 0
                del cand[(pn, q)]
                done.add((pn, q))
                step += 1
        if not step:
            break
    return out, len(done)


def declined_free_note_clones(patterns: List[List[int]], declined: set,
                              tracks: Optional[List[List[int]]],
                              envelopes: dict, first_number: int,
                              last_number: int = 0, log=None,
                              ties: Optional[set] = None):
    """The rows `free_note_variants` declined, respelled onto a clone of the
    instrument they play that carries the envelope pair the channel already
    holds there. Returns (patterns, [(base, clone number, pair)], count).

    A note whose byte has bit 7 set skips the player's envelope write along
    with the pulse and the attack (Flash_Gordon `$1145 LDA $1545 / BMI
    $117F`), so the chip keeps the pair the last note that DID load one left.
    The variant (`_free_note_variants`) cannot respell a record whose attack
    the wavetable cannot skip, and the full start it falls back on loads the
    record's own pair: Flash_Gordon voice 2's last note, 51.8 s, held `$366C`
    in the original and sounded `$2C9C` here (`adsr` 0.954, voice 2 0.862,
    all 2592 mismatching frames that one note). The wavetable and pulse are
    still the record's own -- this takes only the half of the free note a
    record's bytes can carry, the envelope, by naming a clone whose AD/SR
    are the held pair (`_envelope_flow`, keyed per (base, pair)).

    A row is taken only where every orderlist way into it agrees on the
    pair; one whose held pair is already its record's own needs no clone. A
    declined row left alone loads its record's pair, which later rows see, so
    the walk is repeated with the rows not taken removed from `hold` until the
    taken set is stable."""
    if not tracks or not declined:
        return patterns, [], 0
    take = set(declined)
    while True:
        seen = _envelope_flow(patterns, tracks, envelopes, set(declined),
                              take)
        rows, same = set(), set()
        tag: dict = {}
        for rc, states in seen.items():
            if rc not in take or len(states) != 1:
                continue
            live, pair = next(iter(states))
            if not live or pair is None:
                continue
            if pair == envelopes.get(live):
                same.add(rc)
                continue
            rows.add(rc)
            tag[rc] = pair
        out, clone_of, left, _why = _respell_on_clones(
            patterns, rows, tracks, set(envelopes), first_number,
            last_number, clear_command=False,
            uncloneable="no record to clone",
            row_kind=lambda pn, r: tag.get((pn, r)))
        keep = (rows - left) | same
        if keep == take:
            break
        take = keep
    clones = [(key[0], number, key[1]) for key, number
              in sorted(clone_of.items(), key=lambda kv: kv[1])]
    fixed = 0
    if clones and ties:
        known = dict(envelopes)
        known.update((number, pair) for _b, number, pair in clones)
        out, fixed = _drop_tie_writes(out, tracks, known, ties)
    if log is not None and clones:
        log(f"Held envelope...........: {len(rows) - len(left)} declined "
            f"flagged row(s) on {len(clones)} clone(s) keeping the held "
            "envelope"
            + (f", {fixed} flagged-tie envelope write(s) dropped"
               if fixed else ""))
    return out, clones, len(rows) - len(left)


def _wide_entry(entry: tuple, quarters: int) -> tuple:
    """`entry` (a note-relative `(0x80 | cmp, rshift)`) made `quarters`
    quarter-octaves deeper: the whole octaves come off the shift, and the
    remainder scales the swing `(cmp + 2) * speed` through `cmp`.

    The swing of a note-relative vibrato is `(cmp + 2) * (interval >> rshift)`
    and Goattracker can only halve the interval, so a factor between two
    powers of two is split: shift for the octaves, and `cmp + 2` for the rest
    of the factor (in `[1, 2)`). That costs the period the same factor
    -- `2 * cmp + 4` calls -- which the instrument entry had matched to the
    original's, and is the price of the amplitude; the other split, up to the
    next octave and a shorter `cmp`, would cost the period the same in the
    other direction.
    """
    left, right = entry
    cmp_value = left & 0x7F
    scaled = round((cmp_value + 2) * 2 ** ((quarters % 4) / 4)) - 2
    return ((left & 0x80) | min(0x7F, max(0, scaled)),
            max(0, right - quarters // 4))


def _depth_mark() -> int:
    from ..patterns import STORED_DEPTH_MARK
    return STORED_DEPTH_MARK


def strip_depth_marks(patterns: List[List[int]]) -> int:
    """Clear every `patterns.STORED_DEPTH_MARK` row `_vibrato_command_pass`
    did not consume: the decoder marks a `$68` note's rows whatever the
    options, and the mark is no command Goattracker can run."""
    from ..patterns import STORED_DEPTH_MARK
    n = 0
    for pat in patterns:
        for i in range(0, len(pat) - 3, 4):
            if pat[i + 2] == CMD_VIBRATO and pat[i + 3] >= STORED_DEPTH_MARK:
                pat[i + 2] = pat[i + 3] = 0
                n += 1
    return n


def _wobble_clone(det: Detection, patterns, tracks, nx, pred, carry) -> None:
    """Under `wobble_copy_depth`: a note-free pattern `nx` that follows notes
    handing on DIFFERENT wide-vibrato indices (a waveform-state copy sized on
    its own pitch, `stored_wave.depth_quarters`) is cloned per index: the
    first-seen index keeps `nx`, each other gets an appended copy that the
    orderlist positions after that predecessor are rewritten to name. Without
    this the disagreement drops the carry and the stale note's sweep ends at
    the pattern boundary."""
    if not getattr(det, "wobble_copy_depth", False):
        return
    vals = {carry.get(p) for p in pred[nx]}
    if None in vals or len(vals) < 2:
        return
    pat = patterns[nx]
    if any(GT_FIRST_NOTE <= pat[r] <= GT_LAST_NOTE
           for r in range(0, len(pat) - 3, 4)):
        return
    clones: dict = {}
    first = None
    for track in tracks:
        prev = None
        for k, b in enumerate(track):
            if b == 0xFF:
                break
            if 0xD0 <= b < 0xFF or b >= len(patterns):
                continue
            if b == nx and prev is not None and carry.get(prev) is not None:
                c = carry[prev]
                if first is None:
                    first = c
                if c != first:
                    if c not in clones:
                        copy = list(patterns[nx])
                        patterns.append(copy)
                        clones[c] = len(patterns) - 1
                    track[k] = clones[c]
            prev = b
    if first is None:
        return
    for c, n in list(clones.items()) + [(first, nx)]:
        pt = patterns[n]
        for r in range(0, len(pt) - 3, 4):
            if pt[r + 2] == 0:
                pt[r + 2] = CMD_VIBRATO
                pt[r + 3] = c
    carry[nx] = first


# The global-triangle gate is read per EVENT, a rest included
# (`_vibrato_command_pass`, "A short REST is damped too"). The seam the test
# turns off.
REST_EVENT_GATE = True

# The files whose fetch and gate bytes were READ for that rule, by PSID
# title as `rest_ring.CHAINS_WITH_NOTE_RISE` is. A constant from one player
# is about one player: forced on the other 21 files the pass reaches
# (C:/t/arm-bob-fable/ab26.md, -t 180 --sound, v0.5.731 + this change,
# historical) it reads both ways -- Commodore_64_Music_Examples `travel`
# 1.114 -> 0.987 and `aud` .96777 -> .96824, Confuzion `tiefr` .7633 ->
# .7745, but Gremlins `aud` .94059 -> .93990 and `bend` .936 -> .898 -- so a
# file joins this set when its own bytes say the rest's status is the one
# the gate compares.
REST_GATE_VERIFIED = frozenset({"Battle of Britain"})


def _vibrato_command_pass(det: Detection, patterns: List[List[int]],
                          vib_ptrs: dict, lead: int, log=None,
                          tracks: Optional[List[List[int]]] = None,
                          table: Optional[List[tuple]] = None,
                          rest_events: bool = False) -> dict:
    """Move the global-triangle dialect's vibrato from the instrument to the
    pattern rows, which is the only way to express its per-note length gate.

    The player gates vibrato on the note's own stored duration and nothing
    else (§ 7.aaa, and _vibrato_delay for the disassembly):

        BD EF 14  LDA $14EF,X / AND #$1F / CMP #$08 / BCC out

    A Goattracker *instrument* cannot say that, because `vibdelay` is per
    instrument, so v0.5.198 measured the two ways of approximating it with one
    number and shipped the less-bad one: `vibdelay 8` suppresses short notes
    correctly and starts long ones 10 frames late. This is the exact form
    instead, and it works because of where gplay.c puts the delay countdown:

        case CMD_DONOTHING:
        if ((!cptr->cmddata) || (!cptr->vibdelay)) break;
        if (cptr->vibdelay > 1) { cptr->vibdelay--; break; }
        case CMD_VIBRATO:                      // <-- fallthrough target
        ...oscillate...

    The countdown lives *inside* `case CMD_DONOTHING`. A row carrying
    `CMD_VIBRATO` enters at the second label and never sees it, so a commanded
    vibrato runs from the note's first call whatever `vibdelay` holds. Set the
    instrument's `ptr[STBL]` to 0 and an *uncommanded* note takes the
    `!cmddata` break and gets nothing at all. Between them: vibrato on exactly
    the notes the player vibrates, starting where the player starts it.

    Three properties of the row stream make this a pass rather than a rewrite:

    * **The gate needs no unit conversion.** `_build_raw_pattern` emits `wait`
      hold rows after each note and `wait = b1 & 0x1F` is the identical
      expression to the player's `AND #$1F`, so a note occupies `wait + 1`
      rows and `wait >= 8` is exactly `rows > TRIANGLE_VIBRATO_GATE`. Nothing
      here depends on frames per row, on the tempo, or on the multiplier --
      which is why this is the one rate-like quantity in the file that is *not*
      scaled (contrast build_speed_table, _drum_speed, _wave_hold_byte).
    * **Hold rows already carry the note row's command** (`events += [GT_NO_NOTE,
      0x00, cmd1, cmd2]`), and an empty row would otherwise reset `cmddata`
      back to the instrument's zeroed pointer and stop the oscillation
      mid-note, so the command has to be on every row of the note -- and
      writing it there matches what the decoder does with a portamento.
    * **`$BD` is "no new note", not a rest.** gplay.c:925 only assigns
      `newnote` for `<= LASTNOTE`, so a `$BD` row continues the note and is
      safe to treat as part of its block.

    **A short note is damped explicitly, and the instrument keeps its pointer.**
    `$04 00` gives `cmddata = 0`, which still enters `case CMD_VIBRATO` but with
    `cmpvalue` and `speed` both 0, so it adds nothing to the frequency -- a
    suppression that costs no extra state and, unlike zeroing `ptr[STBL]`,
    applies per note. Keeping the pointer then means a note this pass *cannot*
    reach falls back to the v0.5.198 approximation rather than losing its
    vibrato outright. Measured over the 25 files and 2487 notes of § 7.kkk,
    the three combinations separate cleanly:

        variant                    agree   miss  invent   onset (median)
        instrument vibdelay 8      85.5%    153     207              +10
        command, ptr[STBL] = 0     88.9%    212      63               +0
        command, pointer kept      85.6%    152     207               +0

    Zeroing the pointer removes 144 spurious vibratos -- notes lasting more
    than 8 *calls* whose player duration is under 8 *frames*, which a delay
    cannot distinguish and this gate can -- but costs 60 notes that qualify and
    could not be commanded. Damping short notes explicitly gets both, which is
    what this function does.

    **The threshold is the file's own `CMP`, not TRIANGLE_VIBRATO_GATE.** Those
    three rows were all measured against the assumed 8, and on Commando that
    damped 695 of 705 notes and vibrated 10 -- the constant was read from one
    player and 5 of the 25 compare against something else (Commando 6, then 5,
    4, 4, 2; detect._find_triangle_gate). With its own 6 the file vibrates 50
    notes and scores 100.0% where the instrument delay scored 97.8%, and the
    arithmetic is checkable rather than fitted: `wait >= 6` selects the 24- and
    30-frame notes, of which GT 1 has 27 + 4 = 31, exactly the 31 notes the
    original is measured to vibrate. Corpus-wide, with the right threshold:

        delay, gate 8 (v0.5.198)   85.5%   miss 153   invent 207   onset +10
        delay, per-file gate       78.9%   miss 109   invent 417   onset +10
        command + damp             92.1%   miss 129   invent  68   onset  +0

    -- better on *both* axes than either delay, which no single `vibdelay` could
    manage, and better on 6 files than the middle row is on any. The second row
    is the warning: the per-file gate is an improvement here and a regression as
    a plain delay. See `_vibrato_delay`.

    **The live instrument is carried across the orderlist.** Before any row
    of a pattern names an instrument, the channel holds what the orderlists
    carried INTO it (`_entry_instruments`, the walk `_tied_instrument_envelopes`
    already uses, and the state `fidelity.triangle_gate_records` and
    `patterns._entry_instruments` carry for the same reason: the instrument
    register is sticky in both players, gplay.c:914) -- taken only when every
    orderlist entry into the pattern agrees. A per-pattern reset was the
    whole of Commodore_64_Music_Examples' vibrato: its long notes sit in
    patterns that name no instrument, and the log read `0 note(s) vibrated,
    512 damped by length, 43 with the column in use, 31 on an unnamed
    instrument` while the original oscillates on all nine vibrato records.

    Skipped, and counted rather than silently dropped: a note whose command
    column is already spoken for (a portamento or a tempo change -- one column
    per row, and the slide is the more audible of the two), and a *qualifying*
    note whose live instrument is not known because no row has named one yet in
    this pattern and the orderlists do not settle it (no `tracks`, or two
    entries disagreeing). A short note needs no index to damp, so an unnamed
    instrument does not stop it.

    **A long note on a KNOWN instrument with no vibrato record is neither.**
    Its instrument is named; `_vibrato_layout` gave it no entry (most often
    a zero shift byte, the player's own `BEQ past` in
    `_triangle_vibrato_entry`), so there is no depth to command.
    It is counted on its own (`plain`), never as unnamed: lumping it in
    told Commodore_64_Music_Examples' reader three of its 16 "unnamed"
    notes were unresolved when they sit on instrument 04, whose shift byte
    is $00. Like the unnamed ones it is written nothing, so the split moves
    only the log.

    **A SHORT note on a known instrument with no vibrato record is not
    damped either.** The damp cancels the instrument's own pointer, and
    this instrument has none (pointer 0: the player's `!cmddata` break
    already gives it nothing), so `$04 00` only took the command column --
    C64ME instrument 04, Rasputin's plain instruments. It is counted as
    `plain_short` and the column left free. An UNNAMED instrument
    (`live == 0`) still damps, because it may carry a pointer this pass
    cannot see. Measured over the shipped presets: 25 files move, every
    differing byte a `$04` -> `$00` command byte, no fidelity column moves.

    **A short REST is damped too** (`rest_events`, which `build_sng` sets
    for the files of `REST_GATE_VERIFIED`; `REST_EVENT_GATE` is the test's
    seam). The byte the gate reads is the CURRENT event's status, and the
    fetch stores it before it asks whether the event is a rest
    (Battle_of_Britain):

        806A  B1 FD     LDA ($FD),Y
        806C  9D F3 83  STA $83F3,X    ; every event, the rest included
        ...
        8077  2C 00 84  BIT $8400
        807A  70 44     BVS $80C0      ; bit 6: a rest, no note read
        ...
        818F  BD F3 83  LDA $83F3,X / AND #$1F / CMP #$08 / BCC plain

    so a rest shorter than the gate rewrites the plain note pitch on every
    frame, whatever the note before it did. This pass used to step over a
    KEYOFF row and its hold rows; their empty command column hands the
    instrument's own pointer back (gplay.c:406-409) and the oscillator ran
    through every short rest of a vibrato record: Battle_of_Britain voices
    0 and 1, `20DC` held for the four frames after the gate drops against
    our `20BE 20CD 20EB 20FA`. A KEYOFF row and its hold rows are an event
    of their own here, as in `_duration_gate_pass`; only the SHORT ones are
    commanded, and only where the pattern still packs. A long rest keeps
    its empty column and with it the instrument's pointer -- the original
    oscillates there. Same instrument rule as a short note.

    **A short event the 94-row slicing cut in two is short in both halves.**
    The rows a pattern opens on, before its first note or KEYOFF, are hold
    rows of the event the pattern before it ended on, and they were nobody's
    block: an eight-row note cut four and four was damped in the first
    pattern and oscillated on the instrument's pointer in the second
    (Battle_of_Britain `1D46` held for 16 frames against our `1D60 1D53
    1D39 ..` on the last eight). They take the damp where EVERY pattern that
    can precede this one (`_pattern_successors`) ends on a short event this
    pass could damp and the two halves together are still no longer than
    the gate. A long event's halves are left as they were.
    """
    gate = det.triangle_gate or TRIANGLE_VIBRATO_GATE
    by_slot = {rec + 1 + lead: idx for rec, (idx, _delay) in vib_ptrs.items()}
    placed = damped = busy = unknown = plain = plain_short = 0
    rest_damped = rest_over = lead_damped = 0
    rest_events = rest_events and REST_EVENT_GATE
    # pattern -> (rows, dampable) of the event still running at its end
    tail: dict = {}
    entry = _entry_instruments(tracks, patterns) if tracks else {}
    # Pattern number -> the wide-vibrato index its last block hands on
    # (see the stale-note extension below).
    carry: dict = {}
    for pn, pat in enumerate(patterns):
        held = entry.get(pn, set())
        live = next(iter(held)) if len(held) == 1 else 0
        i = 0
        while i + 3 < len(pat):
            note, instr = pat[i], pat[i + 1]
            if instr:
                live = instr
            if note == GT_KEYOFF and rest_events:
                end = i + 4
                while (end + 3 < len(pat) and pat[end] == GT_REST
                       and (pat[end + 1] == 0
                            or (pat[end + 1] == live
                                and pat[end + 2] == CMD_SETSR))):
                    end += 4
                free = [row for row in range(i, end, 4) if pat[row + 2] == 0]
                if ((end - i) // 4 <= gate and free
                        and (not live or live in by_slot)):
                    trial = list(pat)
                    for row in free:
                        trial[row + 2] = CMD_VIBRATO
                        trial[row + 3] = 0
                    if (packed_pattern_size(pattern_rows(trial))
                            > PACKED_PATTERN_LIMIT):
                        rest_over += 1
                    else:
                        pat[:] = trial
                        rest_damped += 1
                if end + 3 >= len(pat) or pat[end] == 0xFF:
                    tail[pn] = ((end - i) // 4, not live or live in by_slot)
                i = end
                continue
            if not GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                i += 4
                continue
            end = i + 4
            # `_tied_instrument_envelopes`' SR row after a tie names the
            # instrument already live -- a re-latch, gplay.c:912 storing the
            # same value -- and changes nothing for the player, so it is
            # part of the note's block. Only that row: a rest naming the
            # live instrument by other means is an event of its own.
            while (end + 3 < len(pat) and pat[end] == GT_REST
                   and (pat[end + 1] == 0
                        or (pat[end + 1] == live
                            and pat[end + 2] == CMD_SETSR))):
                end += 4
            # A `$68` note's mark (`stored_wave.sweep_depths`): the
            # quarter-octaves its sweep is wider than the table interval.
            # Taken off the note's first hold row here; the entry is
            # derived below.
            extra = 0
            if (end > i + 4 and pat[i + 6] == CMD_VIBRATO
                    and pat[i + 7] >= _depth_mark()):
                extra = pat[i + 7] - _depth_mark()
                pat[i + 6] = pat[i + 7] = 0
            if (rest_events
                    and (end + 3 >= len(pat) or pat[end] == 0xFF)):
                tail[pn] = ((end - i) // 4, not live or live in by_slot)
            index = 0
            if (end - i) // 4 > gate:
                index = by_slot.get(live, -1)
                if extra and index > 0 and table is not None:
                    wide = _wide_entry(table[index - 1], extra)
                    if wide not in table:
                        table.append(wide)
                    index = table.index(wide) + 1
            elif live and live not in by_slot:
                # A short note on a KNOWN instrument with no vibrato record:
                # the instrument's own pointer is 0, so the player's
                # `!cmddata` break already gives it nothing and the damp
                # would only take the command column. Only an unnamed
                # instrument (`live == 0`) may still carry a pointer this
                # pass cannot see, which is what the damp is for.
                index = -2
            if index == -2:
                plain_short += 1
            elif index < 0:
                if live:
                    plain += 1
                else:
                    unknown += 1
            else:
                # Only the free rows, so a portamento or a tempo change keeps
                # the column -- and a note whose *own* row is taken still gets
                # the vibrato on the rest of its block rather than none at all.
                # A tie emits CMD_TONEPORTA on the landing row (patterns.py),
                # and the original starts oscillating a frame or two into that
                # note, so filling from the next row is also what it does.
                for row in range(i, end, 4):
                    if pat[row + 2] == 0:
                        pat[row + 2] = CMD_VIBRATO
                        pat[row + 3] = index
                if pat[i + 2] != CMD_VIBRATO:
                    busy += 1
                elif index:
                    placed += 1
                else:
                    damped += 1
                if extra and index > 0:
                    # The player keeps the note byte the sweep reads
                    # (`$1767,X`) through the bit-6 events that follow, so
                    # the wide vibrato runs on until the next note.
                    while (end + 3 < len(pat)
                           and not GT_FIRST_NOTE <= pat[end] <= GT_LAST_NOTE):
                        if pat[end + 2] == 0:
                            pat[end + 2] = CMD_VIBRATO
                            pat[end + 3] = index
                        end += 4
                    if end + 3 >= len(pat):
                        carry[pn] = index
            i = end
    if carry and tracks:
        # A pattern split at the row limit continues the stale-note
        # sweep: its leading rows up to the first note take the index when
        # EVERY pattern that can precede it hands the same one on.
        succ = _pattern_successors(tracks, len(patterns))
        pred: dict = {}
        for a, bs in succ.items():
            for b in bs:
                pred.setdefault(b, set()).add(a)
        work = list(carry)
        while work:
            pn = work.pop()
            for nx in succ.get(pn, ()):
                if nx in carry:
                    continue
                if {carry.get(p) for p in pred[nx]} != {carry[pn]}:
                    _wobble_clone(det, patterns, tracks, nx, pred, carry)
                    continue
                pat, r = patterns[nx], 0
                while (r + 3 < len(pat)
                       and not GT_FIRST_NOTE <= pat[r] <= GT_LAST_NOTE):
                    if pat[r + 2] == 0:
                        pat[r + 2] = CMD_VIBRATO
                        pat[r + 3] = carry[pn]
                    r += 4
                if r + 3 >= len(pat):
                    carry[nx] = carry[pn]
                    work.append(nx)
    if tail and tracks:
        before: dict = {}
        for a, bs in _pattern_successors(tracks, len(patterns)).items():
            for b in bs:
                before.setdefault(b, set()).add(a)
        for pn, pat in enumerate(patterns):
            lead_rows = 0
            while (lead_rows * 4 + 3 < len(pat)
                   and pat[lead_rows * 4] == GT_REST
                   and pat[lead_rows * 4 + 1] == 0):
                lead_rows += 1
            free = [r * 4 for r in range(lead_rows) if pat[r * 4 + 2] == 0]
            if (not free or not before.get(pn)
                    or lead_rows * 4 + 3 >= len(pat)
                    or pat[lead_rows * 4] == 0xFF
                    or any(tail.get(p) is None or not tail[p][1]
                           or tail[p][0] + lead_rows > gate
                           for p in before[pn])):
                continue
            trial = list(pat)
            for row in free:
                trial[row + 2] = CMD_VIBRATO
                trial[row + 3] = 0
            if (packed_pattern_size(pattern_rows(trial))
                    > PACKED_PATTERN_LIMIT):
                rest_over += 1
            else:
                pat[:] = trial
                lead_damped += 1
    if log and (placed or damped):
        log(f"Vibrato command.........: {placed} note(s) vibrated, "
            f"{damped} damped by length"
            + (f", {busy} with the column in use" if busy else "")
            + (f", {unknown} with no instrument resolved in the pattern "
               "(commanded nothing; they keep the instrument's own pointer)"
               if unknown else "")
            + (f", {plain} long on an instrument with no vibrato"
               if plain else "")
            + (f", {plain_short} short on an instrument with no vibrato "
               "left free" if plain_short else "")
            + (f", {rest_damped} rest(s) shorter than the gate damped"
               if rest_damped else "")
            + (f", {lead_damped} short event(s) damped on past the pattern "
               "they were cut in" if lead_damped else "")
            + (f", {rest_over} short rest(s) over the packed pattern size"
               if rest_over else ""))
    return vib_ptrs


def _duration_gate_pass(det: Detection, patterns: List[List[int]],
                        vib_ptrs: dict, lead: int, log=None,
                        tracks: Optional[List[List[int]]] = None) -> int:
    """`CMD_VIBRATO 00` on every row of an EVENT too short for the classic
    vibrato's duration gate, so the instrument's own vibrato cannot move it.

    **The gate is a threshold on the event, not a delay**
    (`detect.VibratoGate` form "duration", 25 corpus files). The classic loop
    reads the event's stored length and branches over the frequency store
    when it is below the operand:

        B25A  29 1F     AND #$1F       ; the status byte's duration field
        B25C  C9 03     CMP #$03
        B25E  90 20     BCC out        ; duration < 3 -> never vibrates

    `wait = status & $1F` is what `_build_raw_pattern` turns into hold rows,
    so an event occupies `wait + 1` rows and is gated off when
    `rows <= gate`, with nothing here depending on the frame rate. A
    `vibdelay` cannot say it (Sanxion `vib` .887 -> .872 as a plain delay,
    `_classic_gate_delay`): it postpones the long notes without silencing the
    short ones. A row carrying `CMD_VIBRATO` with a zero parameter can: the
    oscillator then adds a speed of 0 (the same damp `_vibrato_command_pass`
    uses), and unlike zeroing the instrument's pointer it applies to one
    event and leaves the instrument's own vibrato on the long ones.

    **The gate is read per EVENT, a rest included.** The player compares the
    length of whatever event is current, so a rest shorter than the gate
    freezes a vibrato the note before it started, and a long rest oscillates
    around a short note's pitch (`_held_to_attack`). A KEYOFF row and its
    hold rows are therefore their own event here. Only the short events are
    commanded: a long one keeps the instrument's pointer, which the hold
    rows' empty command column hands back (gplay.c:406-409), so it is the
    long events the original oscillates on that keep their bytes.

    Which instrument is live decides everything: only a record that HAS a
    vibrato (`vib_ptrs`) is damped, a known instrument without one is left
    alone (its pointer is 0 already) and an instrument that cannot be
    resolved (no row in the pattern names it and the orderlists disagree,
    `_entry_instruments`) is left alone and counted -- the triangle pass
    damps those, but there a wrong damp costs one length gate and here it
    would cost a record whose gate may differ (`VibratoGate.gate_for`).

    Written only into free command columns, so a portamento, a tempo change
    or a wavetable command keeps its row (`busy`, counted); and only where
    the pattern still packs (`over`). Patterns are COPIES when changed.
    Returns the number of events damped.
    """
    vg = det.vibrato_gate
    if (vg is None or vg.form != "duration" or not vib_ptrs
            or det.vibrato_offset is None):
        return 0
    gate_of = {}
    for rec in vib_ptrs:
        g = vg.gate_for(rec)
        if g is not None:
            gate_of[rec + 1 + lead] = g
    if not gate_of:
        return 0
    entry = _entry_instruments(tracks, patterns) if tracks else {}
    damped = busy = unknown = over = long_ = 0
    for pn, pat in enumerate(patterns):
        held = entry.get(pn, set())
        live = next(iter(held)) if len(held) == 1 else 0
        cur = pat
        copy = False
        i = 0
        while i + 3 < len(cur):
            note, instr = cur[i], cur[i + 1]
            if instr:
                live = instr
            if not (GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                    or note == GT_KEYOFF):
                i += 4
                continue
            end = i + 4
            while (end + 3 < len(cur) and cur[end] == GT_REST
                   and (cur[end + 1] == 0
                        or (cur[end + 1] == live
                            and cur[end + 2] == CMD_SETSR))):
                end += 4
            gate = gate_of.get(live)
            if gate is None:
                if not live and (end - i) // 4 <= max(gate_of.values()):
                    unknown += 1
                i = end
                continue
            if (end - i) // 4 > gate:
                long_ += 1
                i = end
                continue
            trial = list(cur)
            free = [row for row in range(i, end, 4) if trial[row + 2] == 0]
            if not free:
                busy += 1
                i = end
                continue
            for row in free:
                trial[row + 2] = CMD_VIBRATO
                trial[row + 3] = 0
            if packed_pattern_size(pattern_rows(trial)) > PACKED_PATTERN_LIMIT:
                over += 1
            else:
                cur = trial
                copy = True
                damped += 1
            i = end
        if copy:
            patterns[pn] = cur
    if log and (damped or busy or unknown or over):
        log(f"Duration gate...........: {damped} event(s) shorter than the "
            f"vibrato's duration gate damped, {long_} long enough left to "
            "the instrument"
            + (f", {busy} with the column in use" if busy else "")
            + (f", {unknown} on an instrument not resolved" if unknown else "")
            + (f", {over} over the packed pattern size" if over else ""))
    return damped


def _attack_hold_records(sid: SidFile, det: Detection, instr_used: int,
                         lead: int, effects: bool, two_stage: bool) -> list:
    """Records whose fixed attack pitch the player holds on SOME notes only.

    The handler hands the frequency to the vibrato after the countdown
    (`_fixed_pitch_yield_field`) and the vibrato is a duration-gated one
    (`detect.VibratoGate` form "duration"): a note at least `gate` long
    vibrates from the note's own pitch, and a shorter one is never written
    again, so it keeps the attack pitch to its end. Sanxion's record 13
    (`$44`, +5 = `$10`): 87 short notes in 100 s hold C#6 from N+1 to the
    next attack in the original, and 17 long ones vibrate around the note
    from N+2. One wavetable cannot say both, so the record keeps its own
    program (the restore, right for the long notes) and these get a second
    one for `_attack_hold_pass` to point the short notes at.

    Only `$44` records without `$80`, and records that are exactly `$40`
    (`fixed_attack_only`, Lightforce 6): the two-stage path is the one that
    emits the fixed pitch on such a record (`_wavetable_entries`), and
    `_wavetable_layout` drops any record whose held block comes out the same.
    """
    vg = det.vibrato_gate
    if (not effects or not two_stage or not det.effect_bit40
            or det.vibrato_offset is None or vg is None
            or vg.form != "duration" or vg.gate is None):
        return []
    if _fixed_pitch_yield_field(sid, det) != det.vibrato_offset:
        return []
    out = []
    for i in range(max(instr_used - lead, 0)):
        base = det.instr_start + i * det.instr_stride
        if base + 7 >= len(sid.data):
            break
        effect = sid.data[base + 7]
        if not sid.data[base + det.vibrato_offset]:
            continue
        if ((effect & 0x44) == 0x44 and not effect & EFFECT_SFX_DRUM_MASK
                or fixed_attack_only(sid, det, i) is not None):
            out.append(i)
    return out


def _successor_heads(tracks: List[List[int]],
                     patterns: List[List[int]]) -> dict:
    """Pattern number -> the first rows the orderlists play right after it.

    Walked like `_entry_instruments` (repeats honoured, transposes skipped).
    The last pattern before an orderlist's `$FF` gets `None`: the restart
    target is an operand this walk does not follow, so what plays next is
    not known here.
    """
    heads: dict = {}
    for track in tracks:
        seq, repeat = [], 1
        for b in track:
            if b == 0xFF:
                break
            if 0xE0 <= b < 0xFF:
                continue
            if 0xD0 <= b < 0xE0:
                repeat = b - 0xD0 + 1
                continue
            if b < len(patterns):
                seq += [b] * repeat
            repeat = 1
        for a, b in zip(seq, seq[1:]):
            heads.setdefault(a, set()).add(tuple(patterns[b][:4]))
        if seq:
            heads.setdefault(seq[-1], set()).add(None)
    return heads


def _held_to_attack(pat: List[int], end: int, gate: int,
                    heads: set) -> bool:
    """Whether a short note whose block ends at row offset `end` keeps the
    attack pitch until a new note's attack writes over it.

    The player writes nothing after the fixed pitch on such a record except
    its vibrato, and the vibrato's gate is read PER EVENT -- a rest included.
    So the hold lasts across every following event no longer than `gate`
    rows and ends at the first that is longer, where the vibrato starts on
    the old note's pitch: Sanxion's voice 3 at 4405, a 6-frame note then a
    long rest, holds C#6 for seven frames and then vibrates around the note
    (`$1A13`) through the release; a hold here kept C#6 under Goattracker's
    vibrato for the other 46 frames (C:/t/sanxion-c-sharp-6-hold,
    2026-10-01). True only where the walk reaches a new note that is not a
    tie's landing (`CMD_TONEPORTA`); a rest row the block stopped on because
    it carries something (a tied instrument change) is a continuation, and
    False. Across the pattern's end every successor's first row must say so
    (`_successor_heads`), and an unknown successor is False.
    """
    while True:
        if end + 3 >= len(pat) or pat[end] == 0xFF:
            return bool(heads) and all(
                h is not None and GT_FIRST_NOTE <= h[0] <= GT_LAST_NOTE
                and h[2] != CMD_TONEPORTA for h in heads)
        row = pat[end]
        if GT_FIRST_NOTE <= row <= GT_LAST_NOTE:
            return pat[end + 2] != CMD_TONEPORTA
        if row == GT_REST:
            return False
        nxt = end + 4
        while nxt + 3 < len(pat) and pat[nxt] == GT_REST and not pat[nxt + 1]:
            nxt += 4
        if (nxt - end) // 4 > gate:
            return False
        end = nxt


def _attack_hold_pass(patterns: List[List[int]], targets: dict, gate: int,
                      tracks: Optional[List[List[int]]] = None,
                      log=None, used: Optional[set] = None) -> List[List[int]]:
    """`CMD_SETWAVEPTR` to the held-attack program on each note of a
    `targets` instrument SHORTER than the vibrato's duration gate.

    `targets` maps a Goattracker instrument number to the wavetable row of
    its `_attack_hold_records` program. The test is the one
    `_vibrato_command_pass` makes for the same kind of gate -- a note
    occupies `wait + 1` rows and `wait` is the player's own `AND #$1F`
    duration -- turned round: rows `<= gate` is a note the player never
    vibrates, so the attack pitch is all it ever writes after the note.

    The note keeps the instrument's own program wherever this cannot place
    the command, which is what every note had before; counted, not dropped
    silently:

    * **busy**: the note row's own command column is taken. The row BEFORE
      it is not read: `CMD_SETWAVEPTR` leaves the running effect alone
      (gplay.c `case CMD_SETWAVEPTR`; player.s `mt_tick0_8`), but on a note
      row nothing is left to carry -- new-note init zeroes it first on every
      note (gplay.c `cptr->command = 0` with `cmddata` back to the
      instrument's vibrato; player.s `mt_newnoteinit`, `sta mt_chnfx,x
      ;Reset effect` and `mt_chnparam` from `mt_insvibparam`), which is the
      state `CMD_DONOTHING` (`mt_tick0_0`) would have left. So the pointer
      on a note row changes the wave pointer and nothing else, whatever the
      row before says, and row 0 is placed like any other row. Row 0 is
      also the row a subtune's `CMD_SETTEMPO` owns, but `apply_tempos` has
      written it by now (convert.py, before `build_sng`), so an occupied
      column is busy here and a free one costs no subtune its clock -- and
      `CMD_SETWAVEPTR` is in `patterns.TEMPO_OVERWRITABLE` in any case.
    * **unknown**: no row of this pattern has named the instrument yet and
      the orderlists enter the pattern holding more than one
      (`_entry_instruments`; Sanxion names the instrument once and carries
      it across patterns, so without the walk 59 of the 61 short notes went
      here).
    * **tied**: nothing says the next write is a new attack
      (`_held_to_attack`).
    * **over**: the command would pack the pattern past
      `PACKED_PATTERN_LIMIT` (greloc.c packpattern).

    Changed patterns are COPIES, as in `budget_pulse_phase_commands`.
    `used`, where given, collects the instrument numbers that got at least
    one command: `build_sng` runs this once before the wavetable is laid
    out, so a held program no note would point at is never written.
    """
    if not targets:
        return patterns
    entry = _entry_instruments(tracks, patterns) if tracks else {}
    heads = _successor_heads(tracks, patterns) if tracks else {}
    out: List[List[int]] = []
    placed = busy = unknown = over = tied = 0
    for number, pat in enumerate(patterns):
        copy = None
        held = entry.get(number, ())
        live = next(iter(held)) if len(held) == 1 else 0
        ambiguous = len(held) > 1 and any(h in targets for h in held)
        i = 0
        while i + 3 < len(pat):
            note, instr = pat[i], pat[i + 1]
            if instr:
                live = instr
            if not GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                i += 4
                continue
            end = i + 4
            while (end + 3 < len(pat) and pat[end] == GT_REST
                   and (pat[end + 1] == 0
                        or (pat[end + 1] == live
                            and pat[end + 2] == CMD_SETSR))):
                end += 4
            if (end - i) // 4 > gate:
                i = end
                continue
            if live not in targets:
                unknown += 1 if not live and ambiguous else 0
                i = end
                continue
            if not _held_to_attack(pat, end, gate, heads.get(number, {None})):
                tied += 1
                i = end
                continue
            cur = copy if copy is not None else pat
            if cur[i + 2] or cur[i + 3]:
                busy += 1
                i = end
                continue
            trial = list(cur)
            trial[i + 2] = CMD_SETWAVEPTR
            trial[i + 3] = targets[live] & 0xFF
            if packed_pattern_size(pattern_rows(trial)) > PACKED_PATTERN_LIMIT:
                over += 1
            else:
                copy = trial
                placed += 1
                if used is not None:
                    used.add(live)
            i = end
        out.append(pat if copy is None else copy)
    if log and (placed or busy or unknown or over or tied):
        log(f"Attack pitch held.......: {placed} short note(s) keep the $40 "
            f"pitch (vibrato gate {gate})"
            + (f", {busy} with the column in use" if busy else "")
            + (f", {tied} running on past their block" if tied else "")
            + (f", {unknown} short note(s) of an instrument not yet named "
               "in their pattern" if unknown else "")
            + (f", {over} over the pack limit" if over else ""))
    return out


# --- A slide frame a note ends on: the second program for those notes ----------
#
# A written firstwave inherits the pitch the previous note left (see
# `wave_program._wave_program_entries`, `spans`). `_cut_share` declined the
# quantised first slide frame of a record for EVERY note of it as soon as one
# played note ended there -- Auf_Wiedersehen_Monty's record 4, nine 3-frame
# notes in ~600 -- which cost every longer note the frame's travel gain
# (travel_ratio 0.9344 -> 0.9308). `cut_note_plan` splits the record in two
# programs instead: the main block keeps the frame (`keep_slide`), a second
# one declines it, and `_cut_note_pass` points the notes that can end on it at
# the second. A record is split only when every such note takes the pointer.


def _cut_durations(spans: Optional[dict], frames: list,
                   row_calls: int) -> set:
    """The note lengths in rows, among `spans`, whose last play call falls in
    one of the declined `frames` ((first, last) call ranges)."""
    if not spans or row_calls <= 0:
        return set()
    return {rows for rows in spans
            if any(a <= rows * row_calls - 1 <= b for a, b in frames)}


def _cut_note_pass(patterns: List[List[int]], targets: dict,
                   tracks: Optional[List[List[int]]] = None,
                   log=None, stats: Optional[dict] = None
                   ) -> List[List[int]]:
    """`CMD_SETWAVEPTR` to the declining program on each note of a `targets`
    instrument that can end on its declined slide frame.

    `targets` maps a Goattracker instrument number to `(wavetable row of its
    second program, durations in rows to point)` -- the durations
    `_cut_durations` read off the played-note histogram. A note's length is
    read the way `_attack_hold_pass` reads it (its row plus the rests that
    carry nothing). A note whose block runs to the pattern's end has a length
    this pattern cannot say, so it is pointed whenever it is no longer than
    the longest duration: too many pointers cost nothing but a command byte,
    too few a mis-named attack.

    Counted per instrument into `stats` ({number: {"placed": n, "missed": n}})
    -- `missed` is a note that wanted the pointer and could not have it (the
    command column busy, the pattern past the pack limit, the instrument not
    yet named), which `build_sng` reads as "do not split this record".
    Changed patterns are COPIES.
    """
    if not targets:
        return patterns
    entry = _entry_instruments(tracks, patterns) if tracks else {}
    out: List[List[int]] = []
    for number, pat in enumerate(patterns):
        copy = None
        held = entry.get(number, ())
        live = next(iter(held)) if len(held) == 1 else 0
        ambiguous = len(held) > 1 and any(h in targets for h in held)
        i = 0
        while i + 3 < len(pat):
            note, instr = pat[i], pat[i + 1]
            if instr:
                live = instr
            if not GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                i += 4
                continue
            end = i + 4
            while (end + 3 < len(pat) and pat[end] == GT_REST
                   and (pat[end + 1] == 0
                        or (pat[end + 1] == live
                            and pat[end + 2] == CMD_SETSR))):
                end += 4
            rows = (end - i) // 4
            open_end = end + 3 >= len(pat) or pat[end] == 0xFF
            names = [live] if live else (list(held) if ambiguous else [])
            wanted = [n for n in names if n in targets
                      and (rows <= max(targets[n][1], default=-1) if open_end
                           else rows in targets[n][1])]
            if wanted:
                ok = bool(live) and live in wanted
                cur = copy if copy is not None else pat
                if ok and (cur[i + 2] or cur[i + 3]):
                    ok = False
                if ok:
                    trial = list(cur)
                    trial[i + 2] = CMD_SETWAVEPTR
                    trial[i + 3] = targets[live][0] & 0xFF
                    if (packed_pattern_size(pattern_rows(trial))
                            > PACKED_PATTERN_LIMIT):
                        ok = False
                    else:
                        copy = trial
                for n in (wanted if not ok else [live]):
                    if stats is not None:
                        st = stats.setdefault(n, {"placed": 0, "missed": 0})
                        st["placed" if ok else "missed"] += 1
            i = end
        out.append(pat if copy is None else copy)
    if log and stats:
        log("Cut-note programs.....: "
            + ", ".join(f"{n:02X}: {st['placed']} note(s) pointed"
                        + (f", {st['missed']} missed" if st["missed"] else "")
                        for n, st in sorted(stats.items())))
    return out


# --- Past-table drum: a `$0000` note whose wave program still sounds ----------
#
# `patterns.past_table_rests` reads a note byte that indexes past the player's
# frequency table onto a constant `$0000` cell, and the decoder emits it as a
# KEYOFF -- the only KEYOFF it ever writes WITH an instrument column (the
# `rest_keyoff` rest, the pre-instrument silencing and the end-of-tune parks
# all write `00` there). But the original's event is an ordinary note-on at
# frequency `$0000`: the gate rises, the pulse reseeds and the instrument's
# wave program runs, and any frame of that program that sets an ABSOLUTE
# pitch is heard whatever the note was. Sanxion's record 0 is `41 / 81 at
# absolute B-5 / 41 / stop`: siddump's third voice shows `0000 C-0 41` then
# `41B8 (B-5 C7) 81` at each of the six drum patterns' row 20, 41 times in
# 100 s (frame 645 first), and the KEYOFF sounded none of them
# (C:/t/sanxion-noise-drum, 2026-10-02).
#
# Goattracker cannot play a frequency of `$0000` from a note, but it does not
# need to: every frame the note's pitch reaches is DC in the original, so a
# variant of the instrument whose pitched frames are test-bit silence and
# whose absolute frames are kept says the same thing with any note. The
# variant is a CLONE RECORD (envelope, pulse, filter, vibrato, gate timer and
# firstwave all the record's -- the note-on reseeds the pulse exactly as the
# original's does) with its own wavetable block.

def _past_table_drum_block(entries: List[tuple],
                           start: int) -> Optional[List[tuple]]:
    """The record's wave program at row `start` with every frame the NOTE
    pitches turned to test-bit silence; or None. It stops (`$FF 00`), so it
    reads the same wherever it is placed.

    Walked frame by frame like `gplay.c` WAVEEXEC (:515-725): a waveform
    byte latches (`$E0`-`$EF` its low nibble), a delay or `$00` keeps the
    latched one, the right side writes the note's frequency below `$80`, an
    absolute one above it, and `$80` keeps whichever was last written. A
    frame whose latched waveform selects an oscillator without the test bit
    is AUDIBLE; an audible frame on the note's own pitch becomes the test
    bit with the frame's gate bit kept (`$09` for `$41`, so the envelope runs
    exactly as the original's gate does), and an audible frame on an
    absolute pitch is kept. None -- the instrument keeps the KEYOFF -- where:

    * no audible absolute frame survives: the variant would be silence,
      which is what the KEYOFF already says;
    * a delay (or `$00`) entry would need its waveform changed, which only a
      waveform byte can do and which would drop the delay;
    * the program loops (`$FF` to a non-zero row) -- a second pass through
      the loop can enter with a different pitch, and this walks once;
    * nothing stops it within the table.
    """
    out: List[tuple] = []
    wave: Optional[int] = None
    absolute = False
    kept = False
    row = start
    while 1 <= row <= len(entries) and len(out) < _gw_constants.GT_MAX_TABLELEN:
        left, right = entries[row - 1]
        if left == GT_WAVE_JUMP:
            if right:
                return None
            out.append((left, right))
            return out if kept else None
        if GT_WAVE_FIRST_CMD <= left <= GT_WAVE_LAST_CMD:
            out.append((left, right))
            row += 1
            continue
        if left > GT_WAVE_LAST_DELAY:
            wave = left if left < WAVE_SILENT_BASE else left & 0x0F
        if right != GT_WAVE_NO_NOTE:
            absolute = right > GT_WAVE_NO_NOTE
        audible = (wave is not None and wave & 0xF0
                   and not wave & WAVE_TEST_BIT)
        if audible and not absolute:
            if left <= GT_WAVE_LAST_DELAY:
                return None
            wave = WAVE_TEST_BIT | (wave & WAVE_GATE_BIT)
            left = _wave_byte(wave)
        elif audible:
            kept = True
        out.append((left, right))
        row += 1
    return None


def _orderlist_min_transpose(tracks: List[List[int]]) -> dict:
    """Pattern number -> the lowest orderlist transpose any track plays it
    under (0 or below). `$E0`-`$FE` set the channel's transpose to
    `byte - $F0` (gcommon.h TRANSDOWN/TRANSUP, gplay.c:977-979) and it holds
    until the next one, so the walk carries it; the restart is not followed,
    and a transpose set before the restart point is carried into the rest
    of the track, which can only lower the minimum."""
    low: dict = {}
    for track in tracks:
        trans = 0
        for b in track:
            if b == 0xFF:
                break
            if 0xE0 <= b < 0xFF:
                trans = b - 0xF0
                continue
            if 0xD0 <= b < 0xE0:
                continue
            low[b] = min(low.get(b, 0), trans)
    return low


def past_table_drum_plan(sid: SidFile, det: Detection,
                         patterns: List[List[int]],
                         tracks: List[List[int]],
                         wave_entries: List[tuple], wave_starts: List[int],
                         lead: int, instr_used: int, first_number: int,
                         log=None) -> tuple:
    """(patterns, variants): each past-table rest row on an instrument whose
    wave program sounds an absolute-pitch frame, re-emitted as a note on a
    variant of that instrument (`_past_table_drum_block`).

    `variants` is a list of (record GT number, variant GT number, block),
    variant numbers counting up from `first_number`; the caller appends each
    block to the wavetable and each clone record after the others. A row
    is a KEYOFF carrying a written instrument's number, in a file where
    `patterns.past_table_rests` reads anything at all -- nothing else
    emits that shape, and a file with no past-table rest byte is returned
    untouched, so the reach is exactly the rule's.

    The note is C-0 lifted by the lowest orderlist transpose that plays the
    pattern (`_orderlist_min_transpose`), so it is a real note however the
    pattern is transposed; which note it is does not matter, because every
    frame it pitches is test-bit silence. C-0 is also what siddump names the
    original's `$0000`.

    The variant's number latches for the voice (gplay.c:912-913), so the
    record must be named again before the voice's next note: the first row
    after the drum that carries an instrument must come before -- or be --
    the next note, or that note gets the record's number written into its
    instrument column. A drum with no such row left in its pattern keeps
    the KEYOFF (`unlatched`), as does a row whose pattern would pack past
    `PACKED_PATTERN_LIMIT` (`over`). Changed patterns are COPIES.
    """
    from ..patterns import past_table_rests
    if not past_table_rests(sid, det):
        return patterns, []
    rows = [(n, k) for n, pat in enumerate(patterns)
            for k in range(0, len(pat) - 3, 4)
            if pat[k] == GT_KEYOFF and lead < pat[k + 1] <= instr_used]
    if not rows:
        return patterns, []
    variants: List[tuple] = []
    number: dict = {}
    room = _gw_constants.GT_MAX_TABLELEN - len(wave_entries)
    # A variant numbered onto a dangling reference would satisfy it
    # (`clone_number_ceiling`).
    top = min(TEMPO_DUTY_MAX_CLONE,
              clone_number_ceiling(patterns, first_number - 1))
    declined: List[int] = []
    for record in sorted({patterns[n][k + 1] for n, k in rows}):
        vnum = first_number + len(variants)
        block = (_past_table_drum_block(wave_entries, wave_starts[record - 1])
                 if record - 1 < len(wave_starts) else None)
        if (block is None or len(block) > room
                or vnum > top):
            declined.append(record)
            continue
        room -= len(block)
        number[record] = vnum
        variants.append((record, vnum, block))
    low = _orderlist_min_transpose(tracks)
    out = [list(p) for p in patterns]
    placed = unlatched = over = 0
    for n, k in rows:
        pat = out[n]
        record = pat[k + 1]
        if record not in number:
            continue
        trial = list(pat)
        trial[k] = GT_FIRST_NOTE - low.get(n, 0)
        trial[k + 1] = number[record]
        latch = None
        for j in range(k + 4, len(trial) - 3, 4):
            if trial[j] == 0xFF:
                break
            if trial[j + 1]:
                latch = j
                break
            if GT_FIRST_NOTE <= trial[j] <= GT_LAST_NOTE:
                trial[j + 1] = record
                latch = j
                break
        if latch is None or trial[k] > GT_LAST_NOTE:
            unlatched += 1
            continue
        if packed_pattern_size(pattern_rows(trial)) > PACKED_PATTERN_LIMIT:
            over += 1
            continue
        out[n] = trial
        placed += 1
    used = {r for r in number if any(
        out[n][k + 1] == number[r] for n, k in rows)}
    if len(used) != len(variants):
        # A variant no row kept is never written: renumber what is left.
        keep = [(r, v, b) for r, v, b in variants if r in used]
        remap = {v: first_number + i for i, (_, v, _) in enumerate(keep)}
        for n, k in rows:
            if out[n][k + 1] in remap:
                out[n][k + 1] = remap[out[n][k + 1]]
        variants = [(r, remap[v], b) for r, v, b in keep]
    out = [patterns[i] if out[i] == patterns[i] else out[i]
           for i in range(len(out))]
    if log and (placed or unlatched or over or declined):
        log(f"Past-table drum.........: {placed} $0000 note(s) sound their "
            f"absolute-pitch frame on {len(variants)} variant instrument(s)"
            + (f", {unlatched} with no row to name the record again"
               if unlatched else "")
            + (f", {over} over the pack limit" if over else "")
            + (f"; record(s) {', '.join(f'${r:02X}' for r in declined)} "
               "keep the KEYOFF (no absolute frame, or no room)"
               if declined else ""))
    return out, variants


def _expanding_vibrato_counter(sid: SidFile, det: Detection) -> Optional[int]:
    """Address of the frame counter the vibrato step grows with, or None.

    None for the static family and for anything that does not check out:
    the note table the loop reads must be the one `find_freq_table`
    validated (the same operand, so the intervals below are the player's
    own), and the counter must be one the player increments somewhere
    (`INC abs,X` / `INC zp,X`) -- a routine adding something it never
    counts up is not this mechanism, whatever its opcodes say.
    """
    if det.vibrato_offset is None or det.freq_table is None:
        return None
    data = sid.data
    for shape in EXPANDING_VIBRATO_SHAPES:
        at = search_file(data, shape)
        if at < 0:
            continue
        table = data[at + EXPANDING_VIBRATO_TABLE_AT] \
            | (data[at + EXPANDING_VIBRATO_TABLE_AT + 1] << 8)
        if table != det.freq_table.addr:
            continue
        zero_page = data[at + EXPANDING_VIBRATO_COUNTER_AT] == 0x75
        if zero_page:
            counter = data[at + EXPANDING_VIBRATO_COUNTER_AT + 1]
            inc = "F6 %02X" % counter
        else:
            counter = data[at + EXPANDING_VIBRATO_COUNTER_AT + 1] \
                | (data[at + EXPANDING_VIBRATO_COUNTER_AT + 2] << 8)
            inc = "FE %02X %02X" % (counter & 0xFF, counter >> 8)
        if search_file(data, inc) < 0:
            continue
        return counter
    return None


def _expanding_vibrato_step(hi: int, lo: int, age: int, shift: int) -> int:
    """The player's per-frame step `age` frames into a note, in SID units.

    `hi:lo` is `freq(note) - freq(note - 1)` from the player's own table.
    The carry into the ADC is the SBC's, set because the interval is
    positive, so the high byte becomes `hi + age + 1`; the `LSR A` before
    the shift loop halves it with bit 0 falling off the end rather than
    into the low byte; and the loop then shifts the 16-bit pair `shift`
    times. Eight-bit arithmetic throughout: a note held past 255 frames
    wraps, as the counter does.
    """
    a = ((hi + age + 1) & 0xFF) >> 1
    return ((a << 8) | (lo & 0xFF)) >> shift


def _player_interval(sid: SidFile, det: Detection,
                     gt_note: int) -> Optional[Tuple[int, int]]:
    """`(hi, lo)` of the player's semitone interval below Goattracker note
    index `gt_note`, read from its own table; None off the table's end.

    `FreqTable.shift` is what a player note is offset by to name the same
    pitch in Goattracker, so the player's entry is `gt_note - shift`, and the
    loop reads that entry and the one below it.
    """
    ft = det.freq_table
    if ft is None:
        return None
    n = gt_note - ft.shift
    if n < max(1, ft.start + 1) or n >= ft.length:
        return None
    off = sid.to_offset(ft.addr) + 2 * n
    if off - 2 < 0 or off + 1 >= len(sid.data):
        return None
    d = sid.data
    here = d[off] | (d[off + 1] << 8)
    below = d[off - 2] | (d[off - 1] << 8)
    if here <= below:
        return None
    ivl = here - below
    return ivl >> 8, ivl & 0xFF


def _expanding_vibrato_level(target: float, gt_note: int, cmp_value: int,
                             base: int) -> int:
    """The note-relative shift whose swing is nearest `target` in log space.

    Goattracker's peak-to-peak is `(cmp + 2)` steps of `interval >> shift`,
    the interval being the one ABOVE the note (player.s `mt_calculatedspeed`
    reads `freqtbl+1 - freqtbl`). Compared in log space because 2.0x and
    0.5x are the same size of wrong (CLAUDE.md); ties go to the shallower
    entry, which is the instrument's own level wherever that is a candidate.
    """
    ivl = _note_freq(gt_note + 1) - _note_freq(gt_note)
    if target <= 0 or ivl <= 0:
        return base
    best, err = base, None
    for s in range(GT_MAX_VIB_SHIFT, -1, -1):     # shallowest first
        step = ivl >> s
        if step <= 0:
            continue
        e = abs(math.log((cmp_value + 2) * step) - math.log(target))
        if err is None or e < err - 1e-9:
            best, err = s, e
    return best


# The absolute speeds `_expanding_vibrato_loop_entry` may choose: a quarter
# of an octave apart, so a row's swing is within 2**(1/8) (9%) of the one it
# asks for, and the speed table gains at most this many entries per `cmp`.
EXPANDING_VIBRATO_ABS_SPEEDS = tuple(sorted({
    min(0xFF, round(2 ** (j / 4))) for j in range(0, 33)}))


def _expanding_vibrato_loop_entry(target: float, gt_note: int,
                                  cmp_value: int, base: int) -> tuple:
    """The speed-table entry, `cmp` fixed, whose swing is nearest `target`
    in log space: a note-relative shift or an absolute speed.

    Goattracker's peak-to-peak is `(cmp + 2) * speed` either way. A
    note-relative entry (`ltable >= $80`) takes `speed = interval >> shift`
    (`mt_calculatedspeed`), so its choices are an octave apart and stop at
    the whole interval; an absolute one (`ltable < $80`) takes the right
    byte itself (player.s `mt_effect_4` clears the high byte, gplay.c:787),
    1..255 per call. **The player's step is not proportional to the
    interval**: its age term adds to the HIGH byte of the interval before
    the shift (`_expanding_vibrato_step`), so on a low note it dwarfs the
    interval -- Mega_Apocalypse `$09B7` at `$0B9E` swings 1634 units
    peak-to-peak by frame 54, nine of its intervals, where the deepest
    note-relative entry at `cmp 2` is four. Absolute speeds come from
    `EXPANDING_VIBRATO_ABS_SPEEDS`; ties go to the note-relative entry,
    and between those to the shallower, as `_expanding_vibrato_level`'s do.
    """
    ivl = _note_freq(gt_note + 1) - _note_freq(gt_note)
    if target <= 0 or ivl <= 0:
        return (SPEED_NOTE_RELATIVE | cmp_value, base)
    n = cmp_value + 2
    best, err = None, None
    cands = [((SPEED_NOTE_RELATIVE | cmp_value, s), ivl >> s)
             for s in range(GT_MAX_VIB_SHIFT, -1, -1)]
    cands += [((cmp_value, v), v) for v in EXPANDING_VIBRATO_ABS_SPEEDS]
    for entry, speed in cands:
        if speed <= 0:
            continue
        e = abs(math.log(n * speed) - math.log(target))
        if err is None or e < err - 1e-9:
            best, err = entry, e
    return best


def _expanding_vibrato_gate(det: Detection, record: int) -> int:
    """First note age, in the player's frames, whose swing record `record`
    stores; 0 where no counter gate was read.

    The swell routine runs its triangle and computes the age-grown step on
    every frame, and only then compares the age against the gate and skips
    the store below it -- Mega_Apocalypse:

        4C2F  B9 A8 54  LDA $54A8,Y   ; the gate, per instrument...
        4C32  8D B1 4C  STA $4CB1     ; ...into the operand of
        4CAE  B5 BC     LDA $BC,X     ; the age (the counter `ADC $BC,X`
        4CB0  C9 13     CMP #$13      ;   at $4C7E grows the step with)
        4CB2  90 1D     BCC $4CD1     ; age < gate: no frequency store

    so a note sounds its own pitch until the gate and its swell from there.
    Only the counter form is a delay; a duration threshold, an UNREAD
    operand and an unknown record impose nothing here (`VibratoGate.gate_for`).
    """
    vg = det.vibrato_gate
    if vg is None or vg.form != "counter":
        return 0
    return vg.gate_for(record) or 0


def _expanding_vibrato_records(sid: SidFile, det: Detection, vib_ptrs: dict,
                               speed_table: List[tuple]) -> dict:
    """`record -> (bound, shift, cmp, base shift)` for every record
    `_expanding_vibrato_pass` writes hold rows for: a nonzero bound in the
    record's vibrato byte and a note-relative instrument speed entry. Split
    out so `_free_gate_calls` asks the pass's own question."""
    data = sid.data
    out: dict = {}
    if det.vibrato_offset is None:
        return out
    for rec, (idx, _delay) in vib_ptrs.items():
        base = det.instr_start + rec * det.instr_stride + det.vibrato_offset
        if not 1 <= idx <= len(speed_table) or base >= len(data):
            continue
        byte = data[base]
        bound = (byte & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT
        if not bound:
            continue
        left, right = speed_table[idx - 1]
        if not left & SPEED_NOTE_RELATIVE:
            continue
        out[rec] = (bound, byte & VIBRATO_SHIFT_MASK,
                    left & ~SPEED_NOTE_RELATIVE, right)
    return out


def _expanding_vibrato_pass(sid: SidFile, det: Detection,
                            tracks: List[List[int]],
                            patterns: List[List[int]], vib_ptrs: dict,
                            speed_table: List[tuple], lead: int,
                            multiplier: int, row_calls: int,
                            instr_row_calls: Optional[dict] = None,
                            log=None) -> int:
    """Write the age-growing depth onto the rows after a note, as `4xy`.

    Walked along the orderlists, not pattern by pattern, because the age is
    the player's and not the pattern's: the counter is zeroed by a note
    fetch and by nothing else, so a swell runs on through the key-off, the
    rest rows after it, and the pattern boundary -- BMX_Kidz's longest
    $0878 note gates off at frame 9, silences its envelope at 12 and is
    still widening 417 frames later, two patterns on, and a hundred of the
    original's 305 measured cycles are in that one tail. Each row after the
    note row covers `row_calls / multiplier` frames of age; the original's
    swing over them is `bound * step(age)` averaged across the row, and the
    row wants the speed-table entry (the instrument's own `cmp`, the shift
    from `_expanding_vibrato_level`) whose swing is nearest. Rows still at
    the instrument's own level want nothing until the first row that is
    not -- after which every row of the block wants a command, because an
    empty command column resets the channel to the instrument's pointer
    (gplay.c's CMD_DONOTHING case) and the level would fall back to the
    shallowest step mid-swell.

    **No row starting below the record's gate is commanded**
    (`_expanding_vibrato_gate`). A `4xy` runs the oscillator from its row's
    first call whatever `vibdelay` says, so before the gate was read every
    swell started on the first row after the note: Mega_Apocalypse records
    3 and 10 (gates 6 and 12, 3-frame rows) first moved at frame 3 where
    the original moves at 6..8 and 12..13, and notes shorter than the gate
    -- still in the original -- wobbled. Measured (siddump, -t 180,
    presets, v0.5.510 + the cycle merge), first move after the attack:
    `$09B7` original {6: 61, 7: 29, 8: 2, none: 117}, before {3: 150, 6:
    22, none: 32}, after {6: 89, none: 115}; `$00B9` original {12: 44, 13:
    21, none: 25}, before {3: 89}, after {12: 64, none: 25}. Onset only:
    bend and reversals moved apart (docs/H2G-CONVERSION-METHOD.md 7.ffffff).

    **Patterns are global and orderlists are per subtune** (CLAUDE.md), so
    a row is written only when every orderlist context that reaches it
    wants the same entry: a pattern that voice 1 plays on the swelling
    instrument and voice 2 on a plain one gets no command on the rows the
    two disagree about, since a `4xy` vibrates whatever instrument is
    sounding. Two passes for that reason -- collect what each context
    wants per (pattern, row), then write the unanimous rows into free
    columns. The note row itself is never commanded: the instrument's
    `vibdelay` keeps the oscillator off the attack frame (`_vibrato_delay`),
    which is what keeps the note's name intact for siddump and the melody
    column, and the first frames are at the instrument's level anyway.

    An orderlist transpose is applied to the note before the interval is
    read (the age term is pitch-independent, the interval is not); a repeat
    replays the pattern with the age running on, as the player's would. The
    row length is the instrument's shortest (`instr_row_calls`, else the
    file's), which under-counts the age in a slower subtune. Skipped and
    counted: rows the contexts disagree on, rows whose command column is
    taken (one column per row, and a portamento or a tempo change is the
    more audible loss), notes off the player's table, and a full speed
    table. Returns the number of rows written.

    **What the columns say, and what they cannot** (v0.5.487 tree, -t 180,
    presets, the five files): `depth` 0.195 -> 0.393 on BMX_Kidz, 0.06 ->
    0.43 Arcade_Classics, 0.07 -> 0.89 Mega_Apocalypse, 0.12 -> 0.49
    Ricochet, 0.15 -> 0.67 Skate_or_Die_intro, and `bend` toward 1.0 on all
    five (0.44 -> 1.05, 0.51 -> 1.17, 0.33 -> 0.79, 0.28 -> 0.83, 0.21 ->
    0.27). Two things bound `depth` short of 1.0 and neither is a knob
    here. Goattracker's deepest note-relative step is the whole interval,
    so a swing the original grows past three semitones saturates at
    `(cmp + 2)` intervals; and the column measures every cycle to the next
    attack, so on BMX_Kidz 248 of the original's 305 cycles are in tails
    whose envelope the rest has already zeroed (57 cycles sound), and the
    longest of those tails runs into a rest pattern every voice shares,
    where the orderlists disagree and nothing can be written. Over the 57
    audible cycles the ratio reads 0.62 before and 1.22 after -- the
    power-of-two rounding's own floor. **Arcade_Classics's `melody` reads
    99% -> 92% and it is the naming artefact the harness documents**, not
    a wrong note: both sides' attack frames still carry the PREVIOUS note's
    swinging pitch (the original's for four frames, ours for one), and a
    deeper swing there renames it. Naming every attack from five frames in
    instead, base and this read identically against the original -- 0.995,
    0.998, 0.994 per voice on that file -- and the attack counts are
    unchanged (1032 / 1030).
    """
    if not vib_ptrs or row_calls < 1:
        return 0
    by_slot, gate_of, choose, _ties = _expanding_vibrato_setup(
        sid, det, vib_ptrs, speed_table, lead, multiplier, False)
    if not by_slot:
        return 0
    wants, _where, off_table = _expanding_vibrato_wants(
        sid, det, tracks, patterns, by_slot, gate_of, multiplier, row_calls,
        instr_row_calls, choose)
    written = busy = disagree = full = 0
    touched: set = set()
    for (b, r), entries in sorted(wants.items()):
        if len(entries) != 1 or None in entries:
            if entries != {None}:
                disagree += 1
            continue
        pat = patterns[b]
        if pat[r + 2] != 0:
            busy += 1
            continue
        idx = _speed_index(speed_table, next(iter(entries)))
        if not idx:
            full += 1
            continue
        pat[r + 2] = CMD_VIBRATO
        pat[r + 3] = idx
        written += 1
        touched.add(b)
    if log and (written or busy or disagree or off_table or full):
        log(f"Expanding vibrato.......: {written} row(s) in {len(touched)} "
            f"pattern(s)"
            + (f", {busy} with the column in use" if busy else "")
            + (f", {disagree} the orderlists disagree on" if disagree else "")
            + (f", {off_table} note(s) off the table" if off_table else "")
            + (f", {full} with the speed table full" if full else ""))
    return written


def _expanding_vibrato_slots(sid: SidFile, det: Detection, vib_ptrs: dict,
                             speed_table: List[tuple], lead: int) -> tuple:
    """`(by_slot, gate_of)`: `_expanding_vibrato_records` keyed by
    Goattracker instrument number, and each one's counter gate."""
    by_slot: dict = {}
    gate_of: dict = {}      # slot -> first age the player stores the swing
    for rec, entry in _expanding_vibrato_records(sid, det, vib_ptrs,
                                                 speed_table).items():
        by_slot[rec + 1 + lead] = entry
        gate_of[rec + 1 + lead] = _expanding_vibrato_gate(det, rec)
    return by_slot, gate_of


def _expanding_vibrato_setup(sid: SidFile, det: Detection, vib_ptrs: dict,
                             speed_table: List[tuple], lead: int,
                             multiplier: int, loops: bool) -> tuple:
    """`(by_slot, gate_of, choose, ties_end)`: what `_expanding_vibrato_wants`
    is given by `_expanding_vibrato_pass` (the `4xy` rows) or, with `loops`,
    by `_expanding_vibrato_loops` (the wavetable ones, which are not walked
    with a gate of their own and mark the tie-ended blocks). Shared with
    `expanding_vibrato_split`, which must ask the walk the same question the
    pass will."""
    mult = max(1, multiplier)
    by_slot, gate_of = _expanding_vibrato_slots(sid, det, vib_ptrs,
                                                speed_table, lead)
    if loops:
        def choose(block, ages):
            bound, shift, _cmp, base, hi, lo, _frames, gt_note = block[:8]
            cmp_loop = min(0x7F, max(0, bound * mult - VIBRATO_CMP_BIAS))
            swinging = ([a for a in ages if a >= gate_of[block[10]]]
                        or list(ages))
            target = bound * sum(
                _expanding_vibrato_step(hi, lo, a, shift)
                for a in swinging) / len(swinging)
            return _expanding_vibrato_loop_entry(target, gt_note, cmp_loop,
                                                 base)
        return by_slot, {s: 0 for s in by_slot}, choose, True

    def choose(block, ages):
        (bound, shift, cmp_value, base, hi, lo, frames, gt_note,
         k, on) = block[:10]
        target = bound * sum(
            _expanding_vibrato_step(hi, lo, a, shift)
            for a in ages) / len(ages)
        level = _expanding_vibrato_level(target, gt_note, cmp_value, base)
        if level == base and not on:
            return None
        block[9] = True
        return (SPEED_NOTE_RELATIVE | cmp_value, level)
    return by_slot, gate_of, choose, False


def _expanding_vibrato_wants(sid: SidFile, det: Detection,
                             tracks: List[List[int]],
                             patterns: List[List[int]], by_slot: dict,
                             gate_of: dict, multiplier: int, row_calls: int,
                             instr_row_calls: Optional[dict],
                             choose, ties_end: bool = False,
                             visits: Optional[dict] = None,
                             triangle: Optional[dict] = None) -> tuple:
    """`(wants, where, off_table)`: the orderlist walk of
    `_expanding_vibrato_pass`, shared with `_expanding_vibrato_loops`.

    `wants` is `(pattern, row) -> the set of what each context reaching it
    wants`, None being "nothing" -- the note rows, rows past a block's end,
    rows below the gate, and whatever `choose(block, ages)` declines for a
    hold row at or past it. `where` is `(pattern, row) -> {(slot, k)}`, the
    instrument and the row's place after its note (k = 1 is the first hold
    row) for every context that wanted something there. `off_table` counts
    the notes whose interval is off the player's table.

    With `ties_end`, a block ended by a tie -- a note row carrying
    `CMD_TONEPORTA`, the one note that does not re-point the wavetable
    (gplay.c:352, player.s `mt_newnoteinit`) -- has every row it wanted
    marked `TIE` as well, so no row of it is unanimous: a wavetable loop
    entered there would run on under the tie, and a wavetable command
    keeps the voice off the continuous effects, the portamento included.

    With `visits` (a dict, filled), `visits[(track index, orderlist
    position)]` is what `wants` holds, kept per POSITION: `{(pattern, row):
    the set of what that position's visits want there}`. The same walk, the
    same marks -- `wants` is exactly the union of the positions' sets -- so
    `expanding_vibrato_clones` can tell which positions disagree.
    """
    mult = max(1, multiplier)
    wants: dict = {}
    where: dict = {}
    off_table = 0

    def put(vis, key, what) -> None:
        wants.setdefault(key, set()).add(what)
        if vis is not None:
            vis.setdefault(key, set()).add(what)

    def want_row(vis, key, what, slot, k, mine) -> None:
        put(vis, key, what)
        if what is not None:
            where.setdefault(key, set()).add((slot, k))
            mine.append((vis, key))

    def flush(block, mine) -> None:
        # A block that ended before its gate: its held rows want what the
        # walk would have given them without the phase plan.
        if block is not None and len(block) > 11:
            for vis_, key_, k_, what_ in block[11]:
                want_row(vis_, key_, what_, block[10], k_, mine)
            block[11] = []

    for ti, track in enumerate(tracks):
        live, transpose, repeat, operand = 0, 0, 1, False
        block = None        # (bound, shift, cmp, base, hi, lo, frames, k, on)
        mine: list = []     # (visit, row) the current block wanted something on
        tri = [0, 0, 0, 0]  # the player's (position, direction), now and
        #                     one frame before (`swell_phase`)
        fetched = None      # whether the row before was a fetch, None at start
        for pos, b in enumerate(track):
            if operand:                  # $FF's restart position
                operand = False
                continue
            if b == 0xFF:                # patterns.GT_ORDER_RESTART
                operand = True
                continue
            if 0xE0 <= b < 0xFF:         # patterns.GT_TRANSPOSE_DOWN/UP
                transpose = b - 0xF0
                continue
            if 0xD0 <= b < 0xE0:         # patterns.GT_REPEAT: the NEXT entry
                repeat = b - 0xD0 + 1
                continue
            if b >= len(patterns):
                continue
            pat = patterns[b]
            vis = (visits.setdefault((ti, pos), {})
                   if visits is not None else None)
            for _ in range(repeat):
                for r in range(0, len(pat) - 3, 4):
                    note, instr = pat[r], pat[r + 1]
                    if note == 0xFF:     # ENDPATT, patterns.GT_END_PATTERN
                        break
                    key = (b, r)
                    if triangle is not None:
                        # The row before, now that `live` is what it held:
                        # every frame but a fetch's steps the triangle.
                        if fetched is not None:
                            byte = triangle["bytes"].get(live, 0)
                            if byte:
                                rows_f = max(1, ((instr_row_calls or {}).get(
                                    live) or row_calls) // mult)
                                bnd = ((byte & VIBRATO_BOUND_MASK)
                                       >> VIBRATO_BOUND_SHIFT)
                                for f in range(int(fetched), rows_f):
                                    tri[2], tri[3] = tri[0], tri[1]
                                    tri[0], tri[1] = _gw_swell_phase.triangle_step(
                                        tri[0], tri[1], bnd)
                        fetched = (GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                                   or note == GT_KEYOFF)
                    if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                        flush(block, mine)
                        if instr:
                            live = instr
                        if ties_end and pat[r + 2] == CMD_TONEPORTA:
                            for at_vis, at in mine:
                                put(at_vis, at, EXPANDING_VIBRATO_TIE)
                        mine = []
                        block = None
                        put(vis, key, None)
                        if live not in by_slot:
                            continue
                        bound, shift, cmp_value, base = by_slot[live]
                        gt_note = note - GT_FIRST_NOTE + transpose
                        ivl = _player_interval(sid, det, gt_note)
                        if ivl is None:
                            off_table += 1
                            continue
                        frames = max(1, ((instr_row_calls or {}).get(live)
                                         or row_calls) // mult)
                        block = [bound, shift, cmp_value, base, ivl[0],
                                 ivl[1], frames, gt_note, 0, False, live, []]
                        continue
                    continues = (
                        (note == GT_REST and (instr == 0 or (
                            instr == live and pat[r + 2] == CMD_SETSR)))
                        or (note == GT_KEYOFF and instr in (0, live)))
                    if not continues or block is None:
                        flush(block, mine)
                        if instr:
                            live = instr
                        # `mine` runs on: a loop entered before this row
                        # is still running, and only a note re-points it.
                        block = None
                        put(vis, key, None)
                        continue
                    block[8] += 1
                    (bound, shift, cmp_value, base, hi, lo, frames, gt_note,
                     k, on) = block[:10]
                    ages = range(k * frames, (k + 1) * frames)
                    if k * frames < gate_of[live]:
                        # Below the gate the player stores no swing at all;
                        # a row the gate falls inside is left to the
                        # instrument's own vibdelay, which `_classic_gate_
                        # refine` already starts on the gate's frame.
                        put(vis, key, None)
                        continue
                    want = choose(block, ages)
                    slot = block[10]
                    gate = (triangle["gate"].get(slot)
                            if triangle is not None else None)
                    if gate is None or want is None:
                        want_row(vis, key, want, slot, k, mine)
                        continue
                    if k * frames < gate:
                        # Held until the gate row says which one phases.
                        block[11].append((vis, key, k, want))
                        continue
                    if k * frames == gate:
                        want = _swell_gate_plan(
                            block, want, tri, gate, frames,
                            triangle["quiet"].get(slot, 0),
                            lambda v, kk, w: want_row(v, kk[0], w, slot,
                                                      kk[1], mine))
                        block.append([want if want[0] != SWELL_PREFIXED
                                      else want[2],
                                      _swell_zero_boundaries(
                                          block[0], tri, frames,
                                          triangle["attack"].get(slot, 1))])
                    elif len(block) > 12:
                        want = _swell_row_plan(
                            block, want,
                            (tri[2], tri[3]) if triangle["attack"].get(
                                slot, 1) else (tri[0], tri[1]))
                    want_row(vis, key, want, slot, k, mine)
            repeat = 1
        flush(block, mine)
    return wants, where, off_table


def _swell_gate_plan(block: list, want, tri: list, gate: int, frames: int,
                     quiet_from: int, emit):
    """The gate row's want under the phase plan (`swell_phase`), the held
    rows before it emitted with the phaser on the one `plan_gate` picks.

    `block[11]` is the held rows, `(visit, key, k, want)`; a row can be a
    phaser only where the instrument's own program has stopped by its first
    call (`quiet_from`, `_expanding_vibrato_remainder` is empty there). The
    phaser's `m` `00 00` steps start the row; the zero-speed `F4`s run from
    there to the gate row, so `gate - (k * frames + m)` of them are quiet
    calls before it."""
    bound = block[0]
    held = block[11]
    block[11] = []
    options: dict = {}
    for i, (_vis, _key, k, _w) in enumerate(held):
        if k * frames < quiet_from:
            continue
        for m in range(1, frames + 1):
            options.setdefault(gate - (k * frames + m), (i, m))
    cmp_value = want[0] & ~SPEED_NOTE_RELATIVE      # the loop's own `cmp`
    plan = (_gw_swell_phase.plan_gate(bound, cmp_value, tri[0], tri[1], options)
            if options and bound >= 2 else None)
    for i, (vis, key, k, w) in enumerate(held):
        if plan is not None and options[plan[0]][0] == i:
            w = (SWELL_PHASER, options[plan[0]][1], cmp_value)
        emit(vis, (key, k), w)
    if plan is None:
        return want
    return (SWELL_PREFIXED, plan[1], want) if plan[1] else want


def _swell_zero_boundaries(bound: int, tri: list, frames: int,
                           attack: int) -> bool:
    """Whether a row after the gate ever starts just after a frame the
    triangle is on the note, from its state at the gate row (`tri`, after
    the frame before the gate): rows are `frames` apart and a row's first
    call is frame `k * frames - attack`. Where one does, `_swell_row_plan`
    re-speeds there alone and needs no re-anchoring block."""
    offs = _gw_swell_phase.player_offsets(bound, tri[0], tri[1],
                                    4 * bound * frames + frames)
    # offs[i] is frame (gate - 1) + 1 + i; the frame before row kg + j's
    # first call is (gate - 1) + j * frames - attack.
    return any(offs[j * frames - attack - 1] == 0
               for j in range(1, 2 * bound + 1)
               if 0 <= j * frames - attack - 1 < len(offs))


def _swell_row_plan(block: list, want, before: tuple):
    """A hold row after the gate under the phase plan: its want, given the
    player's triangle `before` -- `(position, direction)` after the frame
    before the row's first call.

    Goattracker's vibrato accumulates `freq` (gplay.c `cptr->freq +=
    speed`), so a new speed taken while the triangle is `n` steps off the
    note moves the centre by `n` times the difference, for good. Mega's
    `$00B9` grows its step on every frame and rows are three frames, so
    re-speeding every row walked the centre off the note. A row therefore
    takes its new speed only where that costs nothing:

    * the frame before is ON the note (`n = 0`): the speed alone;
    * the frame before is one step below it and the triangle rising, so
      the row's first frame is the note again: re-anchored -- `00 00`
      (the note, `vibtime` 0) and, on an odd bound, one `F1` of the new
      speed, the state `swell_phase.plan_gate` shows the loop matches the
      player from;
    * anywhere else the row keeps the loop the row before had.

    The re-anchoring costs a wavetable block per speed, so it is used only
    on a note whose rows never start just after the note
    (`_swell_zero_boundaries`): a third of Mega's lead.

    Every phase class of a period meets one of the first two once a
    period, so the depth still grows once a period."""
    bound = block[0]
    n = before[0] - (bound >> 1)
    if n == 0:
        block[12][0] = want
        return want
    if n == -1 and not before[1] & 0x80 and not block[12][1]:
        block[12][0] = want
        return (SWELL_PREFIXED, "HU" if bound & 1 else "H", want)
    return block[12][0]


# The kinds of want the phase plan adds (`_swell_gate_plan`): a phaser,
# `(SWELL_PHASER, m, cmp)`, and a gate row, `(SWELL_PREFIXED, prefix, entry)`.
SWELL_PHASER = "phaser"
SWELL_PREFIXED = "prefixed"


# What `_expanding_vibrato_wants(ties_end=True)` adds to a row whose block a
# tie ends: never a speed entry, so the row is never unanimous.
EXPANDING_VIBRATO_TIE = "tie"


def _expanding_vibrato_unanimous(entries: set) -> bool:
    """Whether a row's `wants` set lets a pass write it (or leaves it alone
    because nothing is wanted): one entry, not None -- or only None. A tie
    mark always arrives beside the entry it voids, so it never stands alone."""
    return entries == {None} or (len(entries) == 1 and None not in entries)


def expanding_vibrato_split(sid: SidFile, det: Detection,
                            tracks: List[List[int]],
                            patterns: List[List[int]], vib_ptrs: dict,
                            speed_table: List[tuple], lead: int,
                            multiplier: int, row_calls: int,
                            instr_row_calls: Optional[dict] = None,
                            loops: bool = False,
                            limit: int = _SONG_MAX_PATTERNS,
                            wave_entries: Optional[List[tuple]] = None,
                            wave_starts: Optional[List[int]] = None,
                            swell_phase: bool = True,
                            no_test_restart: bool = False,
                            real_firstwave_instruments: tuple = (),
                            log=None) -> tuple:
    """`(tracks, patterns, {copy: source})`: each pattern the swell's rows
    are wanted on by some orderlist positions and not by others, copied once
    per distinct set of rows its positions want, the positions repointed.
    The arguments are not touched; `loops` asks the question of
    `_expanding_vibrato_loops` (the wavetable rows) instead of
    `_expanding_vibrato_pass`'s `4xy`.

    **Patterns are global and orderlists are per subtune**, and a pass
    writes a row only where every position that reaches it wants the same
    entry, because a `4xy` or a wavetable loop shakes whatever instrument
    is sounding. Mega_Apocalypse pattern $0F is eighty hold rows of rests
    after notes that name no instrument: voice 1 enters it holding slot 4
    (`$09B7`, a swell) and voice 3 holding 1 or 2 (plain), so the two never
    agreed and the long low notes of slot 4 kept the instrument's own
    shallow level -- swinging 22 units against the original's 1634. A
    copy per distinct want set lets the swelling positions have the rows
    and leaves the plain ones the pattern they always played. Nothing
    anyone hears changes where nothing is written: a copy is byte-identical
    until a pass writes into it.

    The want sets are read per position by the pass's own walk
    (`_expanding_vibrato_wants(visits=)`) -- the same question, so what a
    pass finds unanimous after the split is exactly what the split made
    unanimous. That walk is one lap: a position the restart re-enters
    holding another instrument is not asked, in the passes or here (the
    32 rows Arcade_Classics and Ricochet would read differently lapped;
    Mega_Apocalypse and BMX_Kidz read none). Positions whose sets are equal
    share a copy; those that want nothing at all stay on the source, else
    the largest group does. A pattern whose copies would take the song past
    `limit` (MAX_PATT) is left whole, and counted."""
    if not vib_ptrs or row_calls < 1 or (loops and max(1, multiplier) != 1):
        return tracks, patterns, {}
    by_slot, gate_of, choose, ties_end = _expanding_vibrato_setup(
        sid, det, vib_ptrs, speed_table, lead, multiplier, loops)
    if not by_slot:
        return tracks, patterns, {}
    visits: dict = {}       # (track, position) -> {(pattern, row): wants}
    # The loops' phase plan, asked here too so that a pattern whose plays
    # meet the triangle in different phases is copied once per phase.
    triangle = (_swell_phase_model(sid, det, by_slot, lead, multiplier,
                                   row_calls, instr_row_calls, wave_entries,
                                   wave_starts, no_test_restart,
                                   tuple(real_firstwave_instruments))
                if loops and swell_phase and wave_entries is not None
                and wave_starts is not None else None)
    wants, _where, _off = _expanding_vibrato_wants(
        sid, det, tracks, patterns, by_slot, gate_of,
        multiplier, row_calls, instr_row_calls, choose, ties_end=ties_end,
        visits=visits, triangle=triangle)
    split = {b for (b, _r), e in wants.items()
             if not _expanding_vibrato_unanimous(e)}
    if not split:
        return tracks, patterns, {}
    at_pos = visits

    def wanted(sig: frozenset) -> bool:
        return any(x not in (None, EXPANDING_VIBRATO_TIE)
                   for _key, entries in sig for x in entries)

    new_tracks = [list(t) for t in tracks]
    new_patterns = list(patterns)
    copies: dict = {}
    full = 0
    for b in sorted(split):
        groups: dict = {}
        idle: list = []
        for (ti, at), seen in sorted(at_pos.items()):
            if tracks[ti][at] != b:
                continue
            sig = frozenset((key, frozenset(entries))
                            for key, entries in seen.items())
            if wanted(sig):
                groups.setdefault(sig, []).append((ti, at))
            else:
                idle.append((ti, at))
        if not groups:
            continue
        if idle:
            moved = list(groups.values())
        else:
            stays = max(groups, key=lambda g: (len(groups[g]),
                                               -min(groups[g])[0],
                                               -min(groups[g])[1]))
            moved = [v for g, v in groups.items() if g != stays]
        if not moved:
            continue
        if len(new_patterns) + len(moved) > limit:
            full += len(moved)
            continue
        for members in moved:
            copy = len(new_patterns)
            new_patterns.append(list(patterns[b]))
            copies[copy] = b
            for ti, at in members:
                new_tracks[ti][at] = copy
    if log is not None and (copies or full):
        log(f"Swell pattern split.....: {len(copies)} pattern cop(ies) of "
            + (", ".join(f"{p:02X}" for p in sorted(set(copies.values())))
               or "none")
            + ", one per set of rows the orderlist positions want"
            + (f"; {full} left whole, the pattern table full" if full else ""))
    return new_tracks, new_patterns, copies



def _expanding_vibrato_remainder(entries: List[tuple], ptr: int,
                                 call: int) -> Optional[tuple]:
    """The steps of the program at `ptr` (1-based) not yet read by `call`,
    or None where the program never stops.

    Walked as `vibrato._step_calls` walks it (the note's call 0 runs no
    wavetable, a delay step is read on its last call). A `CMD_SETWAVEPTR`
    on the row starting at `call` is taken on that call's tick 0, before
    the wavetable runs (gplay.c:437 then WAVEEXEC; player.s `mt_tick0_8`,
    "FX, and wavetable afterwards"), so the step the program would have
    read on `call` is the first one the pointer would skip. A program
    ending in a jump anywhere but 0 loops and has no end to hand over at.
    """
    if not ptr:
        return ()
    if not 0 < ptr <= len(entries):
        return None
    span: List[int] = []
    j = ptr - 1
    while j < len(entries) and entries[j][0] != GT_WAVE_JUMP:
        span.append(j)
        j += 1
    if j >= len(entries) or entries[j][1] != 0:
        return None
    # The program's own walk over calls 1 .. call - 1.
    read: set = set()
    wavetime, at = 0, ptr
    for _c in range(1, call):
        if not 0 < at <= len(entries) or entries[at - 1][0] == GT_WAVE_JUMP:
            break
        wave = entries[at - 1][0]
        if wave <= GT_WAVE_LAST_DELAY and wavetime != wave:
            wavetime += 1
            continue
        wavetime = 0
        read.add(at - 1)
        at += 1
    return tuple(tuple(entries[i]) for i in span if i not in read)


def _expanding_vibrato_loop_swing(entry: tuple, gt_note: int) -> float:
    """Peak-to-peak of one loop entry on a note, `(cmp + 2) * speed`: a
    note-relative entry's speed is the interval shifted, an absolute one's
    is the byte itself (`_expanding_vibrato_loop_entry`)."""
    cmp_value = entry[0] & ~SPEED_NOTE_RELATIVE
    if entry[0] & SPEED_NOTE_RELATIVE:
        speed = _note_freq(gt_note + 1) - _note_freq(gt_note) >> entry[1]
    else:
        speed = entry[1]
    return (cmp_value + 2) * max(1, speed)


def _expanding_vibrato_loop_cost(keys) -> int:
    """Wavetable entries the loops `(remainder, entry)` in `keys` take.

    A loop is `F4 idx / FF -> F4`: two entries, and the F4 entry is the one
    every pointer to that speed lands on. A row behind a remainder does not
    need a loop of its own: its block is the remainder and ONE jump to the
    F4 entry of the speed's loop, which the jump reaches on the call after
    the remainder's last step exactly as the loop's own `FF` would
    (gplay.c:709-712 follows a jump the moment the pointer steps onto it).
    So a speed with only a bare loop costs 2; a speed with remainders costs
    each block `len(remainder) + 1` and the one F4/FF pair, which the first
    block carries (and a bare loop of that speed then costs nothing)."""
    by_entry: dict = {}
    for rest, entry in keys:
        by_entry.setdefault(entry, []).append(rest)
    total = 0
    for rests in by_entry.values():
        behind = [r for r in rests if r]
        total += (sum(len(r) + 1 for r in behind) + 1) if behind else 2
    return total


def _expanding_vibrato_loop_share(plan: list, room: int,
                                  pinned=frozenset()) -> tuple:
    """`(alias, merged, off)`: which swing loops share a block when the
    wavetable has `room` entries for them and the rows in `plan`
    (`(pattern, row, remainder, entry, notes)`) would take more
    (`_expanding_vibrato_loop_cost`).

    Mega_Apocalypse with its pattern 15 split wants 56 of them and the rest
    of the table is spoken for. While the blocks do not fit, the loop whose
    rows lose the least moves them onto another loop with the SAME
    remainder -- the cost of a row is how far, in log space, its swing lands
    from the one `_expanding_vibrato_loop_entry` chose, taken on the row's
    own notes -- per entry freed. `alias` maps `(remainder, entry)` of a
    loop given up to the one that took its rows (followed to the end);
    empty where everything fits, which leaves the rows exactly as they
    were. `off` is the mean relative change in swing over the rows moved. A
    row's notes are the notes its entry was chosen on anywhere in the
    walk."""
    groups: dict = {}
    for _b, _r, rest, entry, notes in plan:
        groups.setdefault((rest, entry), []).append((entry, notes))

    def cost(rows, entry):
        total = 0.0
        for own, notes in rows:
            total += sum(abs(math.log(_expanding_vibrato_loop_swing(entry, n))
                             - math.log(_expanding_vibrato_loop_swing(own, n)))
                         for n in notes) / max(1, len(notes))
        return total

    alias: dict = {}
    if _expanding_vibrato_loop_cost(groups) <= room:
        return alias, 0, 0.0
    held = {k: list(v) for k, v in groups.items()}
    while _expanding_vibrato_loop_cost(held) > room:
        whole = _expanding_vibrato_loop_cost(held)
        best = None
        for i in held:
            if i in pinned:
                continue        # its remainder names its own speed
            freed = whole - _expanding_vibrato_loop_cost(
                [k for k in held if k != i])
            if freed <= 0:
                continue
            here = cost(held[i], i[1])
            for j in held:
                if j == i or j[0] != i[0]:
                    continue
                score = (cost(held[i], j[1]) - here) / freed
                if best is None or score < best[0]:
                    best = (score, i, j)
        if best is None:
            break
        _score, i, j = best
        held[j] += held.pop(i)
        alias[i] = j
    for k in list(alias):
        while alias[k] in alias:
            alias[k] = alias[alias[k]]
    moved = [(own, notes, k) for k, rows in held.items()
             for own, notes in rows if own != k[1]]
    change = [abs(_expanding_vibrato_loop_swing(k[1], n)
                  / _expanding_vibrato_loop_swing(own, n) - 1)
              for own, notes, k in moved for n in notes]
    return alias, len(alias), (sum(change) / len(change) if change else 0.0)


def _expanding_vibrato_loops(sid: SidFile, det: Detection,
                             tracks: List[List[int]],
                             patterns: List[List[int]], vib_ptrs: dict,
                             speed_table: List[tuple], lead: int,
                             multiplier: int, row_calls: int,
                             wave_entries: List[tuple],
                             wave_starts: List[int],
                             instr_row_calls: Optional[dict] = None,
                             no_test_restart: bool = False,
                             real_firstwave_instruments: tuple = (),
                             swell_phase: bool = True,
                             log=None) -> tuple:
    """`(wave_entries, converted)`: the swell's hold rows moved off the
    command column's oscillator onto a wavetable one that runs on EVERY
    play call -- `CMD_SETWAVEPTR` into an `F4 idx / FF -> F4` loop.

    **A `4xy` row moves the pitch on two calls in three.** The packed
    player skips every continuous effect on a row's tick 0 (player.s
    `mt_wavedone`, `REALTIMEOPTIMIZATION`; gplay.c:731), which
    `_classic_vibrato_entry` pays for by shortening `cmp`. On the swell
    the cost is the shape. Mega_Apocalypse, siddump from the attack, `-t
    180`, presets, v0.5.511 + the cycle-2 merge: `$00B9` (bound 3, a
    6-frame period) original `... 246 123 0 -139 0 155 342 171 0`, every
    frame moving; ours `... 236 0 0 -236 0 0 236`, `cmp 0` (`+ - - +`)
    with every third call held. `$09B7` (bound 4, 8 frames) ours `cmp 1`,
    stretched to 9. A wavetable vibrato command runs on tick 0 as well:
    `mt_execwavecmd` jumps to `mt_setspeedparam` past the `mt_chncounter`
    test, and gplay.c's WAVEEXEC executes it whatever `tick` is. So a loop
    steps the triangle on every call, and its `cmp` is the player's own,
    nothing taken off: `cmp = bound * multiplier - VIBRATO_CMP_BIAS`, a
    half-period of `bound` frames and a peak-to-peak `(cmp + 2) * speed`
    of `bound` speeds, the original's `bound * step`. Each row's entry is
    chosen against that `cmp` (`_expanding_vibrato_loop_entry`, which may
    take an absolute speed: the player's step is not proportional to the
    interval).

    **Rows.** A loop holds until the next note re-points the wavetable
    (gplay.c:355; an empty command column does not touch it), so every row
    from the gate on is pointed and a row the contexts disagree on keeps
    the level before it. A row wholly before the gate's call
    (`_counter_gate_call`, the call `vibdelay` is put on) is left; the
    row the gate's call falls inside points at the loop behind one delay
    step, `value + 1` calls with the effects -- and `vibdelay`, not yet
    spent -- still running (gplay.c:697-704), so the first step is on the
    gate's call. A row whose call would still read the instrument's
    program gets the rest of it first (`_expanding_vibrato_remainder`):
    records 12 and 15 (gate 1) reach their first hold row on the program's
    last `/00`, the re-pitch `_free_gate_calls` keeps as the swell's
    reset, and a pointer that skipped it would skip a gate-off as well. A
    program that loops is declined, and so is every row of a block a tie
    ends (`_expanding_vibrato_wants`' `ties_end`): a tie does not re-point
    the wavetable, and a loop running on under it holds the voice off the
    portamento. Converted only where the row holds the pass's own `4xy` or
    nothing; everything declined keeps what `_expanding_vibrato_pass`
    wrote, and is counted in the log line.

    **Measured** (the same trace): `$00B9` from the gate `128 0 -152 -304
    -152 29 210 29 -186 -401`, `$09B7` `74 148 57 -34 -125 -253 -125 3 151
    299`, each moving on every frame with the original's period; the
    first move is on the frames it was on before (`$09B7` {6: 89}, `$00B9`
    {12: 64}). Within-note travel (steps under an eighth of the pitch)
    `$00B9` 425054 -> 545426 against the original's 535024, `depth`
    amplitude 0.976 -> 1.068 and coverage 0.698 -> 1.014, reversals 731 ->
    731 (original 709); `$09B7` reversals 204 -> 211 (258), its notes on
    pattern 15 still unpointed, the orderlists disagreeing on them.
    `bend` moves AWAY, 0.835 -> 1.570: it sums only the frames siddump
    prints as `(+ xxxx)`, and the original's swing, lopsided upward by
    half a step on an odd bound, lands on neighbouring notes' frequencies
    and prints as ties -- `$00B9` 542 such frames for 535024 units of
    travel, ours 562 for 545426.

    -S1 only. At -S2 the loop steps twice a frame, and a turn that lands
    between a frame's two calls reads as a frame with no movement and an
    extremum one speed short: Skate_or_Die_intro `$0AD9` (held) went from
    amplitude 0.95, coverage 1.01 to 0.73, 0.82. Aligning the first step
    and every segment to the frame is not derived here. GTS5 only, as
    `skydive_plan`: the wavetable names speed-table rows, which a GTS2
    file does not store.
    """
    if not vib_ptrs or row_calls < 1 or max(1, multiplier) != 1:
        return wave_entries, 0
    by_slot, _walk_gates, choose, ties_end = _expanding_vibrato_setup(
        sid, det, vib_ptrs, speed_table, lead, multiplier, True)
    if not by_slot:
        return wave_entries, 0
    mult = max(1, multiplier)
    # The call each slot's gate opens on, attack call included -- where
    # `_classic_gate_refine` puts `vibdelay` (`_counter_gate_call`); None
    # without a counter gate. The walk is given no gate of its own: the
    # row the gate call falls inside is commanded too, behind a delay.
    gate_call: dict = {}
    for slot in by_slot:
        real = no_test_restart or slot in real_firstwave_instruments
        gate_call[slot] = _counter_gate_call(det, mult, 0 if real else 1,
                                             slot - lead - 1)

    # The notes each entry was chosen on, for `_expanding_vibrato_loop_share`:
    # a note-relative entry swings as far as its note's interval.
    seen: dict = {}
    pick = choose

    def choose(block, ages):
        entry = pick(block, ages)
        if entry is not None:
            seen.setdefault(entry, set()).add(block[7])
        return entry

    triangle = _swell_phase_model(
        sid, det, by_slot, lead, multiplier, row_calls, instr_row_calls,
        wave_entries, wave_starts, no_test_restart,
        tuple(real_firstwave_instruments)) if swell_phase else None
    wants, where, _off = _expanding_vibrato_wants(
        sid, det, tracks, patterns, by_slot, _walk_gates,
        multiplier, row_calls, instr_row_calls, choose, ties_end=ties_end,
        triangle=triangle)
    out = list(wave_entries)
    pinned: set = set()     # (remainder, entry) the loop share must not move
    phased = prefixed = 0
    starts: dict = {}           # (remainder, speed index) -> loop start
    converted = taken = disagree = looping = full = early = tied = 0
    plan: list = []     # (pattern, row, remainder, entry, notes) per row
    for (b, r), entries in sorted(wants.items()):
        if EXPANDING_VIBRATO_TIE in entries:
            tied += 1
            continue
        if len(entries) != 1 or None in entries:
            if entries != {None}:
                disagree += 1
            continue
        pat = patterns[b]
        if not (pat[r + 2] == CMD_VIBRATO
                or (pat[r + 2] == 0 and pat[r + 3] == 0)):
            taken += 1
            continue
        entry = next(iter(entries))
        kind = entry[0] if isinstance(entry[0], str) else None
        rests = set()
        soon = False
        for slot, k in where.get((b, r), ()):
            calls = (instr_row_calls or {}).get(slot) or row_calls
            first, gate = k * calls, gate_call[slot]
            ptr = (wave_starts[slot - 1]
                   if 0 < slot <= len(wave_starts) else 0)
            rest = _expanding_vibrato_remainder(out, ptr, first)
            if kind == SWELL_PHASER:
                # Before the gate by construction, on a stopped program.
                rest = ((0x00, 0x00),) * entry[1] if rest == () else None
            elif gate is not None and first + calls <= gate:
                soon = True          # the whole row is before the gate
            elif gate is not None and first < gate and rest is not None:
                # The gate's call is inside the row: a delay step spans
                # `value + 1` calls (gplay.c:697-704) with the effects,
                # and `vibdelay`, still pending, so the loop's first step
                # lands on the gate's call. Not after a program's
                # remainder, whose own steps have lengths of their own.
                delay = gate - first - 1
                rest = (((delay, GT_WAVE_NO_NOTE),)
                        if not rest and delay <= GT_WAVE_LAST_DELAY
                        else None)
            rests.add(rest)
        if soon:
            early += 1
            continue
        if None in rests or len(rests) != 1:
            looping += None in rests
            disagree += None not in rests
            continue
        rest = next(iter(rests))
        if kind == SWELL_PHASER:
            entry = (entry[2], 0)        # zero speed: `vibtime` steps alone
            pinned.add((rest, entry))
            phased += 1
        elif kind == SWELL_PREFIXED:
            entry, steps = entry[2], _swell_prefix_steps(entry[1], entry[2],
                                                         speed_table)
            if steps is not None:
                rest = tuple(rest) + steps
                pinned.add((rest, entry))
                prefixed += 1
        plan.append((b, r, rest, entry,
                     tuple(sorted(seen.get(entry, ())))))
    # Where the loops would not all fit, the rows of the least-used swing
    # go onto the nearest loop of the same remainder that does.
    alias, shared, off = _expanding_vibrato_loop_share(
        plan, GT_MAX_TABLELEN - len(out), pinned)
    # Each row's (remainder, speed index) once the sharing is applied.
    moved = 0
    rows: list = []
    for b, r, rest, entry, _notes in plan:
        if (rest, entry) in alias:
            moved += 1
            entry = alias[(rest, entry)][1]
        rows.append((b, r, rest, _speed_index(speed_table, entry)))
    # One F4/FF pair per speed; a remainder's block ends in a jump onto it
    # (`_expanding_vibrato_loop_cost`), so the first block of a speed
    # carries the pair, a remainder's before a bare one when there is any.
    order: dict = {}
    for _b, _r, rest, idx in rows:
        if idx:
            order.setdefault(idx, {}).setdefault(rest, None)
    loop_at: dict = {}      # speed index -> the F4 entry (1-based)
    for idx, rests in order.items():
        for rest in sorted(rests, key=lambda x: not x):
            if not rest and idx in loop_at:
                starts[(rest, idx)] = loop_at[idx]
                continue
            if idx in loop_at:
                block = list(rest) + [(GT_WAVE_JUMP, loop_at[idx])]
            else:
                block = list(rest) + [(WAVECMD_BASE + CMD_VIBRATO, idx),
                                      (GT_WAVE_JUMP,
                                       len(out) + len(rest) + 1)]
            if len(out) + len(block) > GT_MAX_TABLELEN:
                starts[(rest, idx)] = None
                continue
            first = len(out) + 1
            loop_at.setdefault(idx, len(out) + len(rest) + 1)
            starts[(rest, idx)] = first if rest else loop_at[idx]
            out += block
    for b, r, rest, idx in rows:
        start = starts.get((rest, idx)) if idx else None
        if start is None:
            full += 1
            continue
        pat = patterns[b]
        pat[r + 2] = CMD_SETWAVEPTR
        pat[r + 3] = start
        converted += 1
    if log and (converted or taken or disagree or looping or full or early
                or tied):
        log(f"Expanding vibrato loops.: {converted} row(s) on "
            f"{sum(v is not None for v in starts.values())} wavetable loop(s)"
            + (f", {taken} with the column in use" if taken else "")
            + (f", {disagree} the contexts disagree on" if disagree else "")
            + (f", {looping} on a looping program or a long delay"
               if looping else "")
            + (f", {early} before the gate's call" if early else "")
            + (f", {tied} in a block a tie ends" if tied else "")
            + (f", {moved} on the nearest loop that fits ({shared} swing(s) "
               f"merged, mean {off * 100:.0f}% off in size)" if moved else "")
            + (f", {full} with a table full" if full else "")
            + (f"; {phased} phaser row(s), {prefixed} gate prefix(es) "
               "on the player's triangle" if phased or prefixed else ""))
    return out, converted


def _swell_prefix_steps(prefix: str, entry: tuple,
                        speed_table: List[tuple]) -> Optional[tuple]:
    """The wavetable steps of a gate-row prefix (`swell_phase`): `U`/`D`
    a portamento of the loop's own speed, `S` a zero-speed `F4`. A
    note-relative entry is its own portamento speed (gplay.c's CMD_PORTAUP
    takes `speed >= $8000` as the interval shifted by the right byte, the
    vibrato's reading); an absolute one is `(0, speed)`, since a portamento
    reads the left byte as the speed's high byte. None with the speed
    table full."""
    left, right = entry
    porta = entry if left & SPEED_NOTE_RELATIVE else (0, right)
    out = []
    for step in prefix:
        if step == "H":
            out.append((0x00, 0x00))     # the note: `vibtime` 0, gplay.c:731
            continue
        if step in "UD":
            idx = _speed_index(speed_table, porta)
            cmd = WAVECMD_PORTAUP if step == "U" else WAVECMD_PORTADOWN
        else:
            idx = _speed_index(speed_table,
                               (left & ~SPEED_NOTE_RELATIVE, 0))
            cmd = WAVECMD_BASE + CMD_VIBRATO
        if not idx:
            return None
        out.append((cmd, idx))
    return tuple(out)


def _swell_phase_model(sid: SidFile, det: Detection, by_slot: dict,
                       lead: int, multiplier: int, row_calls: int,
                       instr_row_calls: Optional[dict],
                       wave_entries: List[tuple],
                       wave_starts: List[int],
                       no_test_restart: bool = False,
                       real_firstwave_instruments: tuple = ()
                       ) -> Optional[dict]:
    """What `_expanding_vibrato_wants` needs to run the player's triangle
    (`swell_phase`), or None where the player does not step it that way or
    the song packs above -S1: `bytes`, every slot's vibrato byte (a zero
    byte stops the triangle, `$4C38 BNE`); `gate`, the counter gate of each
    swelling slot whose gate is a whole number of rows past its note,
    with at least two rows before it; `quiet`, the first call each such
    slot's own program has stopped by (`_expanding_vibrato_remainder`)."""
    if (sid is None or det is None or max(1, multiplier) != 1
            or det.vibrato_offset is None
            or not _gw_swell_phase.swell_triangle(sid.data)):
        return None
    data = sid.data
    out: dict = {"bytes": {}, "gate": {}, "quiet": {}, "attack": {}}
    for slot in range(lead + 1, GT_MAX_INSTRUMENTS + 1):
        rec = slot - 1 - lead
        at = det.instr_start + rec * det.instr_stride + det.vibrato_offset
        if 0 <= at < len(data) and rec < max(det.instr_used, 0):
            out["bytes"][slot] = data[at]
    for slot in by_slot:
        frames = max(1, ((instr_row_calls or {}).get(slot) or row_calls))
        gate = _expanding_vibrato_gate(det, slot - lead - 1)
        ptr = wave_starts[slot - 1] if 0 < slot <= len(wave_starts) else 0
        quiet = next((c for c in range(1, gate + 1)
                      if _expanding_vibrato_remainder(wave_entries, ptr, c)
                      == ()), None)
        if gate < 2 * frames or gate % frames or quiet is None:
            continue
        out["gate"][slot] = gate
        out["quiet"][slot] = quiet
        # The call the note's audible attack is on (`_counter_gate_call`):
        # a row's first call is then frame `k * frames - attack`.
        out["attack"][slot] = (0 if no_test_restart
                               or slot in real_firstwave_instruments else 1)
    return out if out["gate"] else None

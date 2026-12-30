"""Pattern conversion (port of GoatConvertPattern, h2g.frm:818-1097).

Two passes, matching the original:
 1. Decode each Hubbard pattern into a flat Goattracker-style event stream
    (4 bytes per row: note, instrument, command, command-value).
 2. Slice event streams longer than Goattracker's 94-row (376-byte) pattern
    limit into multiple patterns, and re-index every track's pattern-number
    references accordingly.

See `_slice_pattern` docstring for how the VB original's slicing loop
(which iterates one index past the real data, relying on implicit
zero-initialized arrays) was proven equivalent to plain chunking.
"""
from __future__ import annotations

from bisect import bisect_right
from fractions import Fraction
from functools import lru_cache
from math import gcd, log2
from typing import Dict, List, Optional, Set, Tuple

from .detect import (Detection, SLIDE_HIGH_FIRST_DOWN, instr_transpose_table,
                     SLIDE_HIGH_FIRST_MASK)
from .goatwriter import (CMD_SETTEMPO, CMD_SETWAVEPTR, PulseVoiceCell,
                         TEMPO_FASTEST_STEADY, hold_direction, hold_steps,
                         fd_gate_frames, hold_wait, restarted_gate_calls)
from .search import search_file
from .cmd_chord import chord_arp
from .goatwriter.constants import MAX_TRACK_LEN
from .sidfile import SidFile

# Rows per pattern to slice at. The original VB6 tool used 94, the limit of the
# Goattracker of its day; v2.32 raised MAX_PATTROWS to 128 (confirmed in
# goattracker2 src/gcommon.h and readme.txt). 94 stays the default because it is
# what the byte-exact Commando fixture encodes -- see convert(max_rows=...).
GT_DEFAULT_ROWS = 94
GT_MAX_ROWS = 128  # == MAX_PATTROWS in gcommon.h

GT_MAX_PATTERN_LEN = GT_DEFAULT_ROWS * 4  # 376 bytes
# gcommon.h calls $BD "REST", but in a pattern's note column it is a no-op:
# gplay.c:908-941 tests KEYOFF ($BE), KEYON ($BF) and <= LASTNOTE ($BC), and
# $BD matches none of them, so the row leaves the gate and the note untouched.
# Silencing a voice is $BE, which clears cptr->gate.
GT_NO_NOTE = 0xBD
GT_KEYOFF = 0xBE
GT_REST = 0xBD

# **Which commands survive into a hold row.** An event with wait W occupies
# W+1 rows, and a Goattracker command byte is executed on the row it appears
# on -- so a *continuous* effect has to be repeated on every one of them,
# which is how a portamento keeps stepping (gplay.c:740 re-reads the speed
# each tick), while a *one-shot* effect must appear once or a single intent
# becomes W+1 of them.
#
# Only three commands are emitted from here: CMD_PORTAUP (1) and
# CMD_PORTADOWN (2), which are continuous, and CMD_TONEPORTA (3), which is
# not -- with parameter 0 it assigns `freq = targetfreq` in one call
# (gplay.c:811), and repeating it would re-assign the same value on every
# hold row. CMD_SETTEMPO reaches patterns through `apply_tempo` and never
# this loop.
#
# A set rather than the `if cmd1 == 3` this replaces, because **the default
# of the hold loop is repeat** and a one-shot command added later inherits
# that silently. v0.5.284's CMD_SETWAVE experiment did exactly that: 61 rows
# were designed and 673 command bytes were written, so its corpus A/B
# measured something other than the change it described, and the -43pp it
# produced was attributed to a mechanism that occurs nowhere in the affected
# files (H2G-CONVERSION-METHOD.md sections 7.ooooo and 7.ppppp). Anything
# added here that acts once belongs in this set.
CMD_SETWAVE = 7                 # gcommon.h:11
# Test bit set, no waveform selected: the value IK+'s player parks in the
# voice's stored waveform on a bit-6 rest. `$18` would also be silent to the
# ear but is class `$10` to every register column and stays above the `$10`
# siddump needs to name the next attack, which is why v0.5.282's `$18`
# attempt moved no column on any file.
REST_SILENT_WAVE = 0x08
# gcommon.h:10. Writes one byte to $D406 on the row it appears and nothing
# afterwards (gplay.c:428-430, player.s:209-213), and the next note's
# instrument load overwrites it (gplay.c:398, player.s:882-884) -- so it is
# self-restoring, exactly like the player's own write. That is what makes it
# the right spelling for a rest that hard-silences: see
# detect._find_rest_silence_envelope.
CMD_SETSR = 6
# A `$68` note past the table sweeps wider than the table's own interval
# (`stored_wave.sweep_depths`). The decoder marks its rows with
# `CMD_VIBRATO, STORED_DEPTH_MARK + quarter-octaves` on the note's own row;
# `_vibrato_command_pass` turns the mark into a speed-table index and
# `strip_depth_marks` removes what it left. A real index never reaches it.
STORED_DEPTH_MARK = 0xE0
# gcommon.h:9, the other half of the pair. Emitted only on a bit-6 rest's
# first hold row -- see decode_entry for why the delay is inaudible.
CMD_SETAD = 5
ONE_SHOT_COMMANDS = frozenset({3, CMD_SETWAVE, CMD_SETSR, CMD_SETWAVEPTR})
# Commands a subtune's `CMD_SETTEMPO` may overwrite on row 0 of an entry
# pattern. **A whole subtune's clock outranks any of them**, and that is not
# a preference: `apply_tempo`/`apply_tempos` skip a pattern whose command
# column is taken, so a row-0 command silently costs the subtune its tempo
# and it plays at Goattracker's default 6. `_apply_boundary_ties` was
# measured losing Star_Paws two of three tempo writes that way (`drift`
# -111 -> +1667, all three voices down three quarters of their attacks),
# and a `CMD_SETSR` rest added here without this entry reproduced it across
# **12 of 19 files** -- ACE_II `drift` 0.00 -> 1250, Ricochet -7.81 ->
# 1976.54, mean melody -47pp. Anything new that can land on row 0 belongs
# in this set, not merely in ONE_SHOT_COMMANDS.
#
# DELIBERATELY IN NEITHER SET: `goatwriter.CMD_SETFILTERCTRL` (B) and
# `CMD_SETFILTERPTR` (A), which `ilv_filter_routing_plan` writes. Both are
# one-shot, but neither reaches the hold loop this module runs -- they are
# written in `build_sng`, after the decoder and after `apply_tempos` -- and
# neither can land on row 0: the plan refuses pattern row 0 outright (the
# subtune's clock, above), so a CMD_SETTEMPO never meets one to overwrite.
# `tests/test_filter.py` asserts no emitted A/B sits on a row 0.
#
# ALSO IN NEITHER SET: `CMD_SETMASTERVOL` (D, `master_volume`), by the same
# route. `apply_master_volume` runs in `build_sng`, after `apply_tempos`, and
# EXCEPTION TO "row 0 belongs to the clock": it does write row 0, but only of
# a voice >= 1 entry pattern that is no subtune's voice-0 entry pattern and
# whose command column is free, so a CMD_SETTEMPO is never displaced or
# skipped for it. `tests/test_master_volume.py` pins this.
TEMPO_OVERWRITABLE = frozenset({0, CMD_SETWAVE, CMD_SETSR, CMD_SETWAVEPTR})
# gcommon.h FIRSTNOTE/LASTNOTE: the whole note column, C-0 to G#7. Every other
# value in that column ($BD-$BF, $FF) is a marker, not a pitch.
GT_FIRSTNOTE = 0x60
GT_LASTNOTE = 0xBC
MAX_PATTERNS = 0xD0

# Goattracker orderlist byte ranges: $00-$CF pattern number, $D0-$FE command
# (repeat / transpose, no operand), $FF restart -- the only one that takes an
# operand, the restart position, which follows it.
GT_ORDER_RESTART = 0xFF

# Orderlist REPEAT, gcommon.h: $D0-$DF. gplay.c:983 loads `repeat = value -
# REPEAT`, then reads the pattern *without advancing* while repeat counts down
# (:988), so $D0+n plays the following pattern n+1 times. $D0 itself is a no-op
# the packed-player exporter discards outright (greloc.c:680), and that same
# code requires a pattern number to follow immediately (:683) -- both honoured
# here.
GT_REPEAT = 0xD0
GT_TRANSPOSE_DOWN = 0xE0        # TRANSDOWN: first byte past the repeat range
GT_TRANSPOSE_UP = 0xF0          # TRANSUP
GT_MAX_REPEAT_RUN = 16          # $DF -> repeat 15 -> 16 plays
# Below this a run costs the same packed as unpacked (2 bytes either way for a
# run of 2), so leave it alone rather than emit a construct for nothing.
GT_MIN_REPEAT_RUN = 3

# A minimal, valid orderlist: play pattern 0, then restart at position 0. Used
# for a subtune that cannot be represented -- an unusable pointer, or one whose
# orderlist will not fit. tracks.py imports it so both reasons produce the same
# shape, which is one Goattracker is known to load.
DEFAULT_TRACK = [0x00, 0xFF, 0x00]

GT_END_PATTERN = 0xFF          # ENDPATT: note-column value marking a pattern's end
GT_END_ROW = [GT_END_PATTERN, 0x00, 0x00, 0x00]

# Commands whose data byte is a *packed value* in a GTS2 file but a **1-based
# index into the speed table** everywhere else (gcommon.h: CMD_PORTAUP 1,
# CMD_PORTADOWN 2, CMD_TONEPORTA 3). gplay.c:740 reads the speed as
# `(ltable[STBL][cmddata-1] << 8) | rtable[STBL][cmddata-1]`, so a raw value
# left in that column indexes whatever the speed table holds at that position
# -- and this writer emitted an *empty* speed table, which meant every
# portamento command it wrote was silently inert in a GTS5 file. GTS2 files
# escaped it because the loader converts the column itself (gsong.c:311-321).
#
# CMD_SETTEMPO (15) is deliberately absent: gplay.c:494 uses its value
# directly and never consults the table.
GT_SPEEDTABLE_COMMANDS = (1, 2, 3)

# gcommon.h's CMD_TONEPORTA. With a parameter of 0 it is Goattracker's only
# way of saying "this row changes the pitch and does not attack" -- see the
# tie block in _build_raw_pattern and _apply_boundary_ties.
CMD_TONEPORTA = 3
CMD_SETPULSEPTR = 9

# Lowest byte value that is a *command* rather than a pattern number, used to
# read a track that convert_tracks has produced but reindex_tracks has not yet
# renumbered. Such a track is still in Hubbard numbering, and which byte values
# are commands depends on the player dialect -- so the Goattracker range
# ($D0-$FF) is the wrong answer for most of them. See command_floor().
GT_COMMAND_FLOOR = MAX_PATTERNS


def command_floor(version: int, fd_transpose: bool = False) -> int:
    """Lowest byte a version-`version` orderlist uses as a command.

    _build_track leaves each dialect's pattern numbers as it found them and
    translates only that dialect's own commands into Goattracker ones, so the
    boundary moves with the version:

        0, 1, 3, 4   no command but $FF -- every other byte, up to $FD, is a
                     Hubbard pattern number
        5            likewise, and it does not even test $FE
        2, 6, 7, 8   transposes emitted as $F0-$FE; pattern numbers are <= $7F
                     because the player reads bit 7 as a command flag
        9            $FE is the only marker it has (loop to start), so $FD is
                     still a pattern number
        11           version 0's reader, but the command-table engine's `$85 nn`
                     pattern transpose is lifted into the orderlist as $E0-$FE
                     (tracks._build_track, detect._cmdtable_transpose), so the
                     floor is Goattracker's own transpose range

    Reading a version-0 track with Goattracker's own $D0 boundary silently
    reinterprets pattern numbers $D0-$FD as repeat and transpose commands. That
    is wrong twice over: the pattern reference is lost, and a command that was
    never in the tune is inserted. 146 such bytes occur across 7 corpus files.

    `fd_transpose` is `Detection.track_fd_transpose`: version 0's reader in
    the six ILV players whose `$FD nn` is a two-byte per-voice transpose
    (detect.py's last-in-chain probe). _build_track lifts it into the
    orderlist as $E0-$FE -- the operand is signed, so this is version 11's
    range rather than the version 2/6/7/8 dialects' unsigned $F0-$FE -- and
    the floor has to admit it or reindex_tracks drops every byte as a
    dangling pattern reference. Which it did: 80 transpose bytes emitted
    across the six files at v0.5.487 and none reaching the .sng. Keyed on
    the flag rather than on a new version number because the flag is the
    thing that makes _build_track emit the byte; a version that could be set
    without the flag would admit a range nothing writes.

    Post-reindex tracks are a different thing entirely -- they are in
    Goattracker numbering, where $D0-$FF really are commands, and callers
    reading those should use GT_COMMAND_FLOOR.
    """
    if version in (2, 6, 7, 8):
        floor = GT_TRANSPOSE_UP
    elif version == 11:
        floor = GT_TRANSPOSE_DOWN
    elif version == 9:
        floor = 0xFE
    else:
        floor = GT_ORDER_RESTART
    if fd_transpose:
        floor = min(floor, GT_TRANSPOSE_DOWN)
    return floor


ERROR_PATTERN = [0xBD, 0x00, 0x00, 0x00, 0xFF, 0x00, 0x00, 0x00]


class ConversionAbort(Exception):
    pass


# Distinct slide steps a file may carry. A pattern data column is one byte and
# 0 means "no parameter", so 255 indices are available -- the same ceiling
# MAX_TABLELEN puts on the speed table those indices name.
MAX_SLIDE_STEPS = 0xFF


def _step_index(steps: List[int], speed: int) -> int:
    """1-based index of `speed` in `steps`, appending it if new.

    The pattern column cannot hold a 16-bit step, so for a GTS5 file it holds
    an *index* into the file's own list of distinct steps instead of a packed
    value -- which is what build_speed_table would overwrite it with anyway.
    That removes both ends of the packing error at once: `min(step // 4, 0xFF)`
    saturated every step above 1020 (2189 of the corpus's 5566 portamento
    parameters before the dialect fix) and rounded every step below 4 to zero,
    which reads as no parameter at all.

    Past 255 distinct steps the nearest one already listed is reused. No corpus
    file comes close, and reusing a neighbour is a slide a fraction off rather
    than a column that means something else entirely.
    """
    if not speed:
        return 0
    try:
        return steps.index(speed) + 1
    except ValueError:
        pass
    if len(steps) < MAX_SLIDE_STEPS:
        steps.append(speed)
        return len(steps)
    nearest = min(range(len(steps)), key=lambda k: abs(steps[k] - speed))
    return nearest + 1


def _instrument_mask(stride: int) -> int:
    """How many bits of a pattern's instrument byte the PLAYER actually keeps.

    The players do not mask; they SHIFT. A stride-8 record is reached with
    `LDA cell,X / ASL A / ASL A / ASL A / TAX` (Mega_Apocalypse $4BA2), and
    three shifts of an eight-bit accumulator discard bits 5, 6 and 7 before
    the multiply -- so the surviving index is `byte & 0x1F`, not `& 0x7F`.
    Byte `$41` indexes record **1**, not 65. A 16-byte record shifts four
    times and keeps `& 0x0F`.

    **Derived from the stride, and that is equivalent to counting the ASLs --
    measured, not assumed.** Over the corpus: 80 non-interleaved files read a
    stride of 8 and 9 read 16, and exactly 9 carry the four-ASL shape
    `0A 0A 0A 0A AA` while the rest carry the three-ASL `0A 0A 0A AA`. The
    only six files where the shapes are absent are the six that are not
    Hubbard players at all (Casio_Extended, Dont_Step_on_My_Wire,
    Era_of_Eidolon, Robs_Life, Task_Force, Up_up_and_Away), and those convert
    on no path. So stride and shift count agree on every file this is asked
    about, and the stride is the cheaper of the two to read.

    A stride that is not a power of two has no shift sequence behind it, so
    the historical `0x7F` is kept for it rather than inventing a mask.
    """
    if stride > 0 and stride & (stride - 1) == 0:
        return 0xFF >> (stride.bit_length() - 1)
    return 0x7F


# Every documented 6502 opcode that carries a 16-bit absolute operand -- abs,
# abs,X, abs,Y, `JMP (ind)` -- so a scan for "does any instruction name this
# address" can be a flat three-byte walk. Data that happens to look like one
# is counted too, which errs toward declining a cell, never toward resting on
# a cell the player writes.
_ABS_OPERAND_OPCODES = frozenset((
    0x0D, 0x0E, 0x20, 0x2C, 0x2D, 0x2E, 0x4C, 0x4D, 0x4E, 0x6C, 0x6D, 0x6E,
    0x8C, 0x8D, 0x8E, 0xAC, 0xAD, 0xAE, 0xCC, 0xCD, 0xCE, 0xEC, 0xED, 0xEE,
    0x1D, 0x1E, 0x3D, 0x3E, 0x5D, 0x5E, 0x7D, 0x7E, 0x9D, 0xBC, 0xBD, 0xDD,
    0xDE, 0xFD, 0xFE,
    0x19, 0x39, 0x59, 0x79, 0x99, 0xB9, 0xBE, 0xD9, 0xF9,
))


@lru_cache(maxsize=8)
def _absolute_operands(data: bytes) -> frozenset:
    """Every C64 address some three-byte absolute-operand shape in `data`
    names. One walk per file: `decode_entry` asks once per pattern, and
    `bytes` caches its own hash, so the memo costs nothing to key."""
    return frozenset(data[i + 1] | (data[i + 2] << 8)
                     for i in range(len(data) - 2)
                     if data[i] in _ABS_OPERAND_OPCODES)


def _absolute_references(data: bytes, lo: int, hi: int) -> int:
    """How many addresses in `lo..hi` inclusive (C64 addresses) some
    three-byte absolute-operand shape in `data` names."""
    named = _absolute_operands(data)
    return sum(1 for a in range(lo, hi + 1) if a in named)


def _wrap_note(byte: int) -> int:
    """The frequency-table entry a classic player's note fetch reads for a
    pattern note byte: `((byte << 1) & $FF) >> 1`, the low seven bits.

    The fetch is `ASL / TAY / LDA freqtbl,Y`, an 8-bit shift with no `ROL`
    after it, so bit 7 leaves through the carry and a byte at or above `$80`
    indexes the table from the top again -- `$B2` is entry 50, `$CA` entry
    74, `$E0` entry 96 (past a 96-entry table, exactly as `$60` is). Spelled
    as the shift rather than as `& 0x7F` because the shift is what the
    player does and the mask is only its consequence; the two are the same
    number for every byte. Named so that every reader of a classic note
    byte calls the same arithmetic (`_build_raw_pattern` is the one today),
    and so a test can stand it down to read the pre-wrap clamp.
    """
    return ((byte << 1) & 0xFF) >> 1


def past_table_rests(sid: SidFile, det: Detection) -> frozenset:
    """Note bytes that index PAST the player's frequency table onto a cell the
    original sounds as silence -- the bytes the clamp below must NOT turn into
    a note.

    The note fetch is `ASL / TAY / LDA freqtbl,Y` with no bound, so a byte at
    or above `FreqTable.length` loads whatever two bytes follow the table
    (see the clamp's own census: 24 corpus files do this). What the original
    then sounds is the value in that cell. Commando's `$68` lands on a
    per-voice stored-waveform cell and sounds B-5, which is a note. Sanxion's
    `$60` lands on `$B50D`/`$B50E` -- two of the three zero bytes between its
    table and its next data -- and sounds frequency `$0000` with the gate on.
    RETRACTED (found wrong at v0.5.491, e362bd6): this docstring previously
    claimed the original "sounds as silence" and that "siddump shows
    `0000 C-0` on voice 2 at every one of them." Measured instead: instrument
    01's frame 1 is a noise burst at `41B8/81` on siddump's THIRD voice
    (channel 3, not 2), and it is audible -- 41 hits in 100 s. The frequency
    is `$0000` and the oscillator does not advance, but the noise waveform's
    pulse frames are not DC silence. Clamped to index 92 that event is a
    G#7 pulse for two frames, and it is audible.

    So the KEYOFF this set produces is not the last word: the decoder keeps
    the event's instrument column on it (the only KEYOFF it writes with
    one), and `goatwriter.past_table_drum_plan` re-emits each such row whose
    instrument's wave program sounds an absolute-pitch frame as a note on a
    variant of that instrument -- pitched frames test-bit silent, the
    absolute frame kept. Sanxion's six drum rows are that case.

    A byte qualifies as a rest on two conditions, both read statically:

    * the two bytes it lands on are **$00 $00 in the file**, and
    * **no instruction names the cell** -- no absolute-operand opcode in the
      file has an operand in `cell-2 .. cell+1`, which covers a direct
      reference to either byte and a per-voice `base,X` with X up to 2.

    The second is what separates a constant from a variable that is zero at
    load time: Commando's cell is written by `$515A STA $54F8,X` and would
    not pass it. A cell nothing names keeps its load-time value for the
    life of the tune, so the trace and the file agree, which is the whole
    claim. Bytes at or above `$80` are not considered: the eight-bit `ASL`
    wraps them back into the table (`2*idx & $FF`), and `_build_raw_pattern`
    applies that wrap (`_wrap_note`) BEFORE consulting this set, so the byte
    it looks up here is already below `$80`.

    Keyed on the RAW note byte -- the value the player shifts -- before
    `note_base`, since `note_base` is a Goattracker-side correction and the
    player indexes with the byte as written.
    """
    ft = det.freq_table
    if ft is None:
        return frozenset()
    data = sid.data
    base = sid.to_offset(ft.addr)
    out = set()
    for n in range(ft.length, 0x80):
        cell = base + 2 * n
        if cell < 0 or cell + 1 >= len(data):
            break
        if data[cell] or data[cell + 1]:
            continue
        addr = ft.addr + 2 * n
        if _absolute_references(data, addr - 2, addr + 1):
            continue
        out.add(n)
    return frozenset(out)


# The subset of `_ABS_OPERAND_OPCODES` that WRITES its operand address:
# STA/STX/STY abs, STA abs,X / abs,Y, and the read-modify-write group
# (ASL/LSR/ROL/ROR/INC/DEC abs and abs,X). Every other absolute-operand
# shape only reads the cell, and a cell that is only ever read keeps its
# load-time value -- which is the whole claim `past_table_notes` rests on.
_ABS_WRITER_OPCODES = frozenset((
    0x8C, 0x8D, 0x8E, 0x99, 0x9D,
    0x0E, 0x1E, 0x2E, 0x3E, 0x4E, 0x5E, 0x6E, 0x7E,
    0xCE, 0xDE, 0xEE, 0xFE,
))


@lru_cache(maxsize=8)
def _absolute_writes(data: bytes) -> frozenset:
    """Every C64 address some three-byte absolute-operand WRITER shape in
    `data` names -- `_absolute_operands` restricted to the opcodes that
    store. Data that happens to look like a store is counted too, which
    errs toward declining a cell (and so toward the clamp), never toward
    sounding a constant the player overwrites."""
    return frozenset(data[i + 1] | (data[i + 2] << 8)
                     for i in range(len(data) - 2)
                     if data[i] in _ABS_WRITER_OPCODES)


def _absolute_writers(data: bytes, lo: int, hi: int) -> int:
    """How many addresses in `lo..hi` inclusive (C64 addresses) some
    three-byte absolute-operand WRITER shape in `data` names."""
    named = _absolute_writes(data)
    return sum(1 for a in range(lo, hi + 1) if a in named)


def past_table_notes(sid: SidFile, det: Detection) -> Dict[int, int]:
    """Note bytes that index PAST the player's frequency table onto a cell
    the original sounds as a constant PITCH -- mapped to the table entry
    nearest that pitch, so the clamp below emits the note the original
    plays instead of G#7.

    The sibling of `past_table_rests`, and the other half of the same
    reading: the note fetch is `ASL / TAY / LDA freqtbl,Y` with no bound, so
    a byte at or above `FreqTable.length` loads the two bytes that follow
    the table. Where those are a constant `$0000` the original rests
    (`past_table_rests`); where they are a constant that is NOT zero the
    original sounds it. In Proteus, Warhawk and Thing_on_a_Spring the byte
    `$60` lands exactly on the player's per-voice offset table `00 07 0E`,
    which sits right after the frequency table and is read with
    `LDA offsets,X` and written by nothing -- so the original sounds
    frequency `$0700`, 23 cents above its own entry 32 (G#2), on every one
    of those events; siddump shows `0700 G#2` at each. Clamped to index 92
    that event is a G#7, five octaves out.

    A byte qualifies on two conditions, both read statically:

    * the two bytes it lands on are **not both zero** in the file (that is
      the rest rule's case, and it is checked first), and
    * **no writer names the cell** -- no absolute-operand STORE or
      read-modify-write opcode (`_ABS_WRITER_OPCODES`) in the file has an
      operand in `cell-2 .. cell+1`, covering a direct store to either byte
      and a per-voice `base,X` with X up to 2.

    This is a WEAKER constancy test than the rest rule's, deliberately: a
    cell the player only LOADS is still a constant, and the offset table is
    loaded by design. Commando's `$68` cell (`$54F8`, written by `$515A STA
    $54F8,X`) fails it exactly as it fails the rest rule's, so the fixture
    is untouched. What neither rule can see is an indirect store through a
    zero-page pointer -- `STA (zp),Y` names no absolute address -- which is
    the same blindness the rest rule carries and is stated there.

    The value is placed against the player's OWN table, not against
    Goattracker's: the entry whose frequency is nearest the cell's in log
    space is the note the original's other voices would call it, and
    `note_base` then applies to it exactly as to a byte read from inside
    the table. Keyed on the RAW note byte, like `rest_notes`, and bytes at
    or above `$80` are not considered for the same reason: `_wrap_note` has
    already folded them by the time `_build_raw_pattern` looks one up here.
    """
    ft = det.freq_table
    if ft is None:
        return {}
    data = sid.data
    base = sid.to_offset(ft.addr)
    table = [data[base + 2 * i] | (data[base + 2 * i + 1] << 8)
             for i in range(ft.length)
             if 0 <= base + 2 * i and base + 2 * i + 1 < len(data)]
    if len(table) != ft.length or not any(table):
        return {}
    out: Dict[int, int] = {}
    for n in range(ft.length, 0x80):
        cell = base + 2 * n
        if cell < 0 or cell + 1 >= len(data):
            break
        value = data[cell] | (data[cell + 1] << 8)
        if value == 0:
            continue
        addr = ft.addr + 2 * n
        if _absolute_writers(data, addr - 2, addr + 1):
            continue
        out[n] = min(range(ft.length),
                     key=lambda i: abs(log2(max(table[i], 1) / value)))
    return out


# Writers of a past-table landing cell that are READ OUT OF THE PLAYER as
# dormant during music, keyed by PSID name and raw note byte:
#     {name: {byte: (guard, writer addresses)}}
# `past_table_notes` declines a cell any absolute writer names, reachable or
# not, and it cannot tell a sequencer counter from a sound-effect engine's
# state that music never arms -- that needs reachability, which no static
# rule here has. So the reading is recorded as data, per player, and
# `tests/test_sfx_dormant_cell.py` re-derives every claim in it from the
# file's bytes.
#
# Crazy_Comets: `$7F` (Y = `$FE` at `$50E5 ASL / TAY / LDA $540F,Y`) lands
# on `$550D`/`$550E`, `03 20` in the file = `$2003`. Its only writers --
# `$53A1 DEC $550D`, `$53AB STA $550D`, `$551C STA $550D`, `$553B STA $550E`
# -- are the SFX engine's: the first two sit behind `$5396 BIT $550A / BPL
# / RTS`, the other two in the SFX start `$5514`, whose one caller `$539E
# JSR $5514` is behind the same guard. `$550A` is `$FF` in the file and only
# init with A >= 2 (`$6100 CMP #$02 / BCS`, an SFX subtune) clears its bit 7
# (`$60DE ORA #$40 / STA $550A`), so during music subtunes 0 and 1 the cell
# keeps its load-time `$2003` -- nearest entry 59 (`$20DC`, B-4), which
# `$2003` sits 45 cents below. Measured 2026-10-04, 600 s siddump of
# subtune 0 under presets: the original writes `$2003` at 10 note onsets on
# voice 0 and 2 on voice 2 (none on voice 1), and the conversion's B-4
# starts 7 frames after each one -- the tune's startup lag, the same offset
# as the note before -- where it used to write the clamp's G#7 (`$DD0E`,
# 164 + 96 frames, now 0). Between its `$2003` frames the original writes
# `$9001 $C800 $9001 $5802`, an excursion this reading does not model.
SFX_DORMANT_CELLS: Dict[str, Dict[int, Tuple[int, frozenset]]] = {
    "Crazy Comets": {
        0x7F: (0x550A, frozenset({0x53A1, 0x53AB, 0x551C, 0x553B})),
    },
}

# Non-indexed writers touch exactly the address they name; indexed ones
# (`abs,X` / `abs,Y`) reach up to two bytes on, as in `past_table_notes`.
_ABS_INDEXED_WRITER_OPCODES = frozenset((
    0x99, 0x9D, 0x1E, 0x3E, 0x5E, 0x7E, 0xDE, 0xFE))


def cell_writer_sites(sid: SidFile, addr: int) -> frozenset:
    """C64 addresses of every three-byte writer shape in the file that can
    store to `addr` or `addr + 1`: a non-indexed writer naming either byte,
    or an indexed one naming `addr - 2 .. addr + 1`. Data that looks like a
    store is counted too, which errs toward declining."""
    data = sid.data
    sites = set()
    for i in range(len(data) - 2):
        op = data[i]
        if op not in _ABS_WRITER_OPCODES:
            continue
        a = data[i + 1] | (data[i + 2] << 8)
        lo = addr - 2 if op in _ABS_INDEXED_WRITER_OPCODES else addr
        if lo <= a <= addr + 1:
            sites.add(sid.to_address(i))
    return frozenset(sites)


def sfx_dormant_notes(sid: SidFile, det: Detection) -> Dict[int, int]:
    """`past_table_notes` for the cells `SFX_DORMANT_CELLS` records: a
    past-table byte whose landing cell is written ONLY by writers read as
    dormant during music sounds the cell's load-time value, mapped to the
    nearest entry of the player's own table exactly as `past_table_notes`
    maps a cell nothing writes.

    The record is re-checked against the file, and a byte is declined (left
    to the clamp) unless all of these hold: the byte is past the table and
    below `$80`; the cell is not `$0000`; the guard byte has bit 7 set in the
    file (the SFX engine is off at load); and the cell's writer sites
    (`cell_writer_sites`) are EXACTLY the recorded ones -- a writer the
    reading did not account for, or a recorded one gone, means a different
    player image and the reading does not apply."""
    record = SFX_DORMANT_CELLS.get(sid.name)
    ft = det.freq_table
    if not record or ft is None:
        return {}
    data = sid.data
    base = sid.to_offset(ft.addr)
    table = [data[base + 2 * i] | (data[base + 2 * i + 1] << 8)
             for i in range(ft.length)
             if 0 <= base + 2 * i and base + 2 * i + 1 < len(data)]
    if len(table) != ft.length or not any(table):
        return {}
    out: Dict[int, int] = {}
    for n, (guard, writers) in record.items():
        if not ft.length <= n < 0x80:
            continue
        cell = base + 2 * n
        g = sid.to_offset(guard)
        if cell < 0 or cell + 1 >= len(data) or not 0 <= g < len(data):
            continue
        value = data[cell] | (data[cell + 1] << 8)
        if value == 0 or not data[g] & 0x80:
            continue
        if cell_writer_sites(sid, ft.addr + 2 * n) != writers:
            continue
        out[n] = min(range(ft.length),
                     key=lambda i: abs(log2(max(table[i], 1) / value)))
    return out


# A past-table landing cell that the player WRITES, but writes the same value
# every time the byte is fetched, recorded as the measured pitch:
#     {name: {byte: (pitch, writer addresses)}}
# `past_table_notes` declines such a cell (a writer names it) and
# `SFX_DORMANT_CELLS` needs the writers to be dormant, so the third reading is
# recorded as data, per player, and `tests/test_player_cell_pitch.py`
# re-derives every claim in it from the file's bytes and from siddump.
#
# The Last V8 (both rips): the pattern `$12` (`$89F9`) is `BF 0D 7C 7F...` --
# instrument `$0D` (wave `$17`, record +5 = 1, skydive) on the byte `$7C`
# (Y = `$F8`, `$843B + $F8 = $8533`). The cell is two scratch variables, not
# a table entry: `$8533` is the effect byte `$81BD STA` copies from the
# instrument record being run and `$8534` the pulse step `$8272 STA` leaves
# (`$851A & $E0`). siddump of subtune 0 (watching `$850E,X` for a past-table
# byte): the byte is fetched at frames 6400, 13312, 20224 and 27136 (the
# song's 6912-frame loop) and `$8533/$8534` are `01 60` at each, so the
# original starts the note at `$6001`; the C128 rip does the same at 6401 and
# 13313. Subtunes 1 and 2 never fetch a byte at or above `$60`. The clamp
# sounded G#7 (`$DD0E`) -- 14 semitones over the original. After the fetch
# the player sweeps the voice (vibrato delta `(next - base) >> 2` with `next`
# the frame counter, a triangle 0..3, so `60 88 B0 D8` high bytes) and the
# skydive falls from the `$60`; the nearest entry (78, `$6270`) puts the note
# in the right octave and no more than that.
PLAYER_CELL_PITCH: Dict[str, Dict[int, Tuple[int, frozenset]]] = {
    "The Last V8": {0x7C: (0x6001, frozenset({0x81BD, 0x8272}))},
    "The Last V8 (C128 version)": {
        0x7C: (0x6001, frozenset({0x81BD, 0x8272}))},
}


def player_cell_notes(sid: SidFile, det: Detection) -> Dict[int, int]:
    """`past_table_notes` for the cells `PLAYER_CELL_PITCH` records: a
    past-table byte whose landing cell the player writes, measured to hold one
    pitch at every fetch, is re-read as the nearest entry of the player's own
    table to that pitch.

    The record is re-checked against the file, and a byte is declined (left
    to the clamp) unless the byte is past the table and below `$80`, and the
    cell's writer sites (`cell_writer_sites`) are EXACTLY the recorded ones --
    a writer the measurement did not account for, or a recorded one gone,
    means a different player image."""
    record = PLAYER_CELL_PITCH.get(sid.name)
    ft = det.freq_table
    if not record or ft is None:
        return {}
    data = sid.data
    base = sid.to_offset(ft.addr)
    table = [data[base + 2 * i] | (data[base + 2 * i + 1] << 8)
             for i in range(ft.length)
             if 0 <= base + 2 * i and base + 2 * i + 1 < len(data)]
    if len(table) != ft.length or not any(table):
        return {}
    out: Dict[int, int] = {}
    for n, (pitch, writers) in record.items():
        if not ft.length <= n < 0x80 or pitch <= 0:
            continue
        if cell_writer_sites(sid, ft.addr + 2 * n) != writers:
            continue
        out[n] = min(range(ft.length),
                     key=lambda i: abs(log2(max(table[i], 1) / pitch)))
    return out


def player_cell_pitch(sid: SidFile, det: Detection, index: int
                      ) -> Optional[int]:
    """The measured pitch `PLAYER_CELL_PITCH` records for a note that
    `player_cell_notes` put at the player's table entry `index`, or None.

    The skydive's fall is measured from the pitch the original STARTS the
    note at, and for such a note that is the recorded cell, not the entry the
    byte was rounded to (`goatwriter.skydive.window_vibrato`). The reverse
    lookup is by entry, so it holds only while no genuine pattern byte lands
    on the same entry of a skydive record (`tests/test_player_cell_pitch.py`
    counts the windows)."""
    record = PLAYER_CELL_PITCH.get(sid.name)
    if not record:
        return None
    for n, entry in player_cell_notes(sid, det).items():
        if entry == index:
            return record[n][0]
    return None


def _build_raw_pattern(data: bytes, addr: int,
                       slide_operand: bool = False,
                       note_flag: bool = False,
                       status_bit6: bool = False,
                       rest_instrument: bool = False,
                       instr_base: int = 2,
                       span: Optional[List[int]] = None,
                       note_base: int = 0,
                       slide_high_first: bool = False,
                       steps: Optional[List[int]] = None,
                       tie: bool = False,
                       gate_hold: bool = False,
                       rest_keyoff: bool = False,
                       rest_wave: bool = False,
                       rest_envelope: bool = False,
                       rest_ring: bool = False,
                       rest_wave_exempt: frozenset = frozenset(),
                       rest_entry_record: Optional[int] = None,
                       record_exit: Optional[List[tuple]] = None,
                       exits_tied: Optional[List[bool]] = None,
                       instr_mask: int = 0x7F,
                       rest_notes: frozenset = frozenset(),
                       const_notes: Optional[Dict[int, int]] = None,
                       instr_transpose: Optional[bytes] = None,
                       entry_transpose: int = 0,
                       transpose_exit: Optional[List[tuple]] = None,
                       free_rows: Optional[List[int]] = None,
                       event_log: Optional[List[tuple]] = None,
                       wave_notes: Optional[Dict[int, int]] = None,
                       event_rows: Optional[List[int]] = None,
                       gate_clear_records: frozenset = frozenset(),
                       legato_bit7: bool = False,
                       top_rows: Optional[Dict[int, int]] = None,
                       event_span: Optional[List[tuple]] = None,
                       wave_depth: Optional[Dict[int, int]] = None,
                       status_continue: bool = False,
                       stored_steps: bool = False
                       ) -> Optional[List[int]]:
    """Flat event stream for one Hubbard pattern, or None if out of range.

    slide_operand says the player fetches a *second* byte after a `>= $80`
    command operand -- the high half of a 16-bit pitch-slide step. See
    detect.SLIDE_OPERAND_SHAPE. It is off by default because 54 of 95 corpus
    players do not have that fetch, and reading a byte they never read
    desynchronises the rest of the pattern.

    slide_high_first says that in *this* player the fetched byte is the step's
    LOW half and the operand carries the high half -- a second dialect behind
    the same fetch shape, in 22 corpus files. Read the wrong way round the step
    comes out about 256x too large; see detect.SLIDE_HIGH_FIRST_SHAPE. It has
    no effect unless slide_operand is set, since without the fetch there is no
    second byte to assign.

    status_bit6 says the player tests bit 6 of the status byte first and
    alone (`BIT status / BVS`, detect.STATUS_BIT6_SHAPE), branching past the
    operand read AND the note read -- so a $C0-$FE status byte consumes only
    itself, where the bit-7-first reading below consumes three bytes. Off by
    default: the byte-exact Commando fixture encodes the old reading.

    `span`, when given a list, receives the number of bytes the decode
    consumed (terminator included) -- which file bytes an entry would claim
    as pattern data. Nothing is appended when the decode fails. Its one
    caller, phantom_patterns, went with --reject-phantoms at v0.5.511; the
    parameter is kept for the next caller that needs an entry's extent.

    `gate_hold` says this player's note-end gate-off sits behind
    `LDA counter,X / BNE` on the *hold* path of a `DEC counter,X / BMI
    fetch-next` sequencer, so an event whose `wait` field is zero never
    reaches it and ties into the next note. See detect.find_gate_hold and the
    `pending_tie` assignment below; it does nothing unless `tie` is also set.

    `rest_wave_exempt` is the set of instrument RECORDS after which a bit-6
    rest does not park `$08` under `rest_wave`: the records whose waveform
    the player re-stores every frame, so the park would not last
    (`detect.rest_wave_rewrite_records`). `rest_entry_record` is the record
    standing when the pattern starts, carried in from the voice's previous
    pattern (`tracks.rest_entry_records`), for a rest that comes before the
    pattern names an instrument; None parks as ever. `record_exit`, when
    given a list, receives one `(rests before the first named instrument,
    record standing at the end or None)` tuple -- the walk's input.

    `exits_tied`, when given a list, receives one bool: whether the decode
    ended with `pending_tie` set -- that is, whether the player would carry
    the open gate out of this pattern and into whatever the orderlist plays
    next. Nothing is appended when the decode fails. It is an out-parameter
    rather than a second return value so that no caller has to change, and it
    changes no byte of the event stream. See `boundary_ties`.

    `free_rows`, when given a list, receives the row index (in this event
    stream, hold rows counted) of every note whose note byte carried BIT 7
    under `note_flag` -- read BEFORE the `AND #$7F` below throws it away.
    The players that test that bit (`LDA note / BMI`, Saboteur_II $F162)
    skip the note-start path on it: no pulse reseed, no ADSR write, so the
    note free-runs on whatever the voice's pulse accumulator holds
    (goatwriter.PulseBoundsSim). Everywhere else in this decoder the bit is
    dropped and the note kept, and it still is; this is the side channel
    that lets `collect_pulse_phases` tell a reseeding note from a
    free-running one, since a Goattracker row has no bit to carry it in.
    It travels exactly as `exits_tied` does -- an out-parameter that changes
    no byte of the stream -- and is empty for a player without `note_flag`,
    where bit 7 is pitch (see the wrap below) and not a flag.

    `legato_bit7` lets `free_rows` collect bit-7 notes WITHOUT `note_flag`: for
    a player that tests the bit (Mega_Apocalypse `$4BB3 BMI`, which skips the
    instrument start and with it the per-voice frame counter's reset) but
    whose store `detect.note_flag` does not spell. Pure bookkeeping: the bytes
    of the event stream are the same either way, because the frequency lookup
    drops bit 7 itself (the wrap below).

    `note_base` shifts every note byte before it becomes a Goattracker note,
    for the player whose frequency table does not start where Goattracker's
    does (detect.Detection.note_base). Zero for all but one corpus file.

    `rest_notes` is the set of raw note bytes that index past the player's
    frequency table onto a constant `$0000` cell -- see `past_table_rests`.
    Such a byte is emitted as a KEYOFF instead of being clamped to index 92,
    because that is what the original sounds there: nothing. Empty by
    default, which is the clamp's historical behaviour.

    `const_notes` maps a raw note byte that indexes past the table onto a
    constant NON-zero cell to the table entry nearest the pitch that cell
    holds -- see `past_table_notes`. Such a byte is re-read as that entry
    before the clamp, so the original's G#2 (Proteus, Warhawk,
    Thing_on_a_Spring: `$60` on the `00 07 0E` offset table) is emitted as
    G#2 rather than the clamp's G#7. `rest_notes` is consulted first: a
    zero cell is a rest, not a note. None by default, which is the clamp.

    `instr_transpose` is the player's static per-instrument note-transpose
    table (detect.Detection.instr_transpose; one corpus file, Food_Feud).
    The player reads `table[instrument]` at every instrument byte into a
    per-voice cell and adds that cell to EVERY note byte before the frequency
    lookup (`AND #$7F / CLC / ADC cell,X / ASL / TAY`), so the offset is
    applied here, at the same seam, to every note from the instrument change
    on -- exactly where the player applies it. It is NOT an orderlist
    transpose: the voice's orderlist carries nothing for it, and the
    instrument operand is what changes the octave.

    `entry_transpose` is the cell's value when the pattern STARTS -- carried
    in from whatever the voice played before, so a pattern that sounds notes
    before naming an instrument sounds them under it. Only
    tracks.instrument_transposes knows it, since it needs the orderlist;
    0 for a pattern that names an instrument first, where it cannot matter.

    `transpose_exit`, when given a list, receives one `(notes_before, exit)`
    tuple: how many notes sounded before the pattern's first instrument
    byte (0 means the entry value is irrelevant), and the cell's value at
    the pattern's end, or None where the pattern named no instrument and
    the entry value carries through. Nothing is appended when the decode
    fails.

    `event_log`, when given a list, receives one `(wait, record, entry)`
    tuple per event, in order: the event's `wait` field, the instrument
    RECORD its operand named (`b2 & instr_mask`, before `instr_base`) or
    None, and the frequency-table entry its note fetch reads (after the
    transpose and `_wrap_note`, before any rest/constant/clamp reading) or
    None for an event that fetches no note. The terminator is not an event.
    Like `exits_tied` it changes no byte of the stream; it is what
    `stored_wave.stored_wave_notes` walks the orderlists with.

    `wave_notes` maps an event's ORDINAL in this pattern (the index its tuple
    would have in `event_log`) to the table entry the original sounds there,
    for a note byte that lands past the table on the per-voice
    stored-waveform cells -- a pitch only the orderlist walk can know, since
    it is what the OTHER voices hold at that moment. See
    `stored_wave.stored_wave_notes`. Consulted before `rest_notes` and
    `const_notes`; an event not in it reads exactly as before.

    `event_rows`, when given a list, receives the row index (in this event
    stream, hold rows counted) of EVERY event's first row -- the rows on
    which the player fetched from the pattern, as opposed to the `wait`
    hold rows it only counted down. A Goattracker row cannot say which it
    is: a no-note event that names no instrument decodes to `$BD 00`
    with the command its hold rows repeat, byte for byte a hold row. The
    triangle pulse walk needs the difference, since that player spends
    its fetch tick without stepping the sweep (`collect_pulse_phases`).
    The terminator is not an event. Like `free_rows` it is an
    out-parameter that changes no byte of the stream.

    `gate_clear_records` is the set of instrument RECORDS whose waveform
    byte (+2) has the gate bit clear (`record_gate_clear`). The classic
    fetch writes that byte to `$D404` on every event, tied or not
    (Chimera `$C315 LDA $C664,X / AND $C640 / STA $D404,Y`; Commando
    `$5133`), so such an event closes the gate itself: it is not a tie
    target, and the note after it attacks. See the `tie` block below.
    Empty by default, which is the old reading: every tie kept.
    """
    if addr <= 1 or addr >= len(data):
        return None

    events: List[int] = []
    # The record the voice's last named instrument byte selected, or None
    # before this pattern names one (the carried-in instrument is not known
    # here, so a pattern's opening events keep the old tie reading).
    cur_record = None
    # The record a bit-6 rest finds standing (`rest_wave_exempt`): the
    # pattern's own last named instrument, else the one carried in.
    rest_record = rest_entry_record
    rests_unnamed = 0
    g_instrument = 0
    i2 = 0
    # Events decoded so far, terminator excluded: the key `wave_notes` uses.
    ordinal = 0
    # The voice's standing note offset under `instr_transpose`; see above.
    transpose = entry_transpose if instr_transpose is not None else 0
    notes_before_instr = 0
    named_instr = False
    # Set by an event whose status bit 5 is clear-gate-suppressed; consumed by
    # the next event that carries a note. See the `tie` block below.
    pending_tie = False
    # A bit-6 rest entered with its envelope still sounding (`pending_tie`,
    # the pattern's first event, or a rest before it that rang) that does
    # NOT cut at its end -- status bit 5, or a `wait` of 0 that never reaches
    # `counter == 0` -- leaves the release ringing into the next event. A
    # rest that follows it is entered ringing the same way, so its own cut
    # is marked (`goatwriter.rest_ring` rings the whole chain from its first
    # KEYOFF). Kentilla `37 77 77 57`: tied note, two bit-5 rests that ring
    # the record's SR $5F, and the cut on the last rest's final tick.
    ring_chain = False

    while True:
        if addr + i2 <= 1 or addr + i2 >= len(data):
            return None

        g_note = GT_NO_NOTE
        cmd1 = 0
        cmd2 = 0
        # (command, data) for this event's FIRST row alone, where it differs
        # from the one its hold rows repeat: a tied slide (see `row0_cmd`
        # below). None means row 0 carries `cmd1`/`cmd2` like every other row.
        row0_cmd = None
        # This event's note byte landed on a silent cell past the table and
        # was emitted as a rest -- see `rest_notes` and the clamp below.
        past_rest = False
        # (command, data) for the event's FIRST hold row, where it needs one
        # of its own rather than the repeat of `cmd1` the loop below writes.
        # One (cmd, value) per HOLD row of a bit-6 event, in order.
        # A list rather than a single slot because a rest can owe
        # THREE writes -- see the rest branch below -- and a row has
        # one command column.
        hold_cmds: list = []
        # The combined rest's SETWAVE is row 0's one-shot: the data byte it
        # leaves behind would print on the filler hold rows as `00 $08`.
        scrub_cmd2 = False
        # For `event_log`: the instrument record this event's operand named,
        # and the table entry its note fetch reads.
        log_record = None
        log_entry = None
        log_note_at = None
        b1 = data[addr + i2]
        ring_chain_next = False

        if b1 == 0xFF:
            if (rest_ring and pending_tie and len(events) >= 4
                    and events[-4:-1] == [GT_NO_NOTE, 0x00, 0x00]
                    and events[-1] == 0x00):
                # The pattern ends on a tied note's hold row: the gate is
                # still open, and a rest that opens whatever plays next is
                # entered with it open. This row is where that rest's ring is
                # written (`goatwriter.rest_ring`), and says nothing else.
                events[-2:] = [CMD_SETSR, 0x00]
            events += [0xFF, 0x00, 0x00, 0x00]
            if span is not None:
                span.append(i2 + 1)
            if exits_tied is not None:
                exits_tied.append(pending_tie)
            if transpose_exit is not None:
                transpose_exit.append((notes_before_instr,
                                       transpose if named_instr else None))
            if record_exit is not None:
                record_exit.append((rests_unnamed,
                                    rest_record if named_instr else None))
            break

        get_next = b1 & 0x80
        no_note = b1 & 0x40
        no_adsr = b1 & 0x20
        wait = b1 & 0x1F

        # In the players with the BIT/BVS shape, bit 6 is tested *first* and
        # on its own -- Commando $50CF `BIT status / BVS $5118` jumps past the
        # operand read AND the note read whatever bit 7 says, so a status byte
        # of $C0-$FE consumes nothing but itself where the `get_next` /
        # `get_next or not no_note` reads below consume three bytes. Zeroing
        # get_next reproduces that skip: no operand is read, and the note
        # condition reduces to `not no_note`, which bit 6 has already denied.
        # The low 5 bits still count -- the player stores the wait before the
        # BVS -- and the event emits its hold rows like any other no-note one.
        # **A `$60`-class status byte is NOT a rest in a player that tests
        # `status & $60 == $60` before the bit-6 branch** (Delta $BECA, see
        # detect.STATUS_CONTINUE_SHAPE): it only reloads the counter and
        # advances the cursor. The voice keeps its note, its waveform and its
        # open gate, and bit 5 keeps the gate open at the counter's end. Delta
        # voice 0 plays `37 <note> 77` as one held note of two events; reading
        # the `77` as a bit-6 rest closed the gate for its whole length
        # (subtune 12: 17 runs of 32-122 gate-off frames, `gate` 85%).
        continues = bool(status_continue and (b1 & 0x60) == 0x60)
        if continues:
            get_next = 0
        elif status_bit6 and no_note:
            get_next = 0
            # ...and a bit-6 event is a **rest**: the voice is released for
            # its duration in every player with the shape. `KEYOFF` is the
            # only row this format has that ends a note without starting one,
            # and the instrument column goes with it, since the event reads
            # no operand and can carry no instrument change.
            #
            # **Not gated on the branch writing a silencing value**, which is
            # what v0.5.269 did and what kept this to 19 files. 21 of the 61
            # players cut the voice in the branch itself -- the testbit into
            # the stored waveform (IK+ `$E138`), or the envelope pair zeroed
            # (Ricochet `$914A`) -- and the other 40 reach the same state by
            # the ordinary end-of-note path a frame earlier. The branch was
            # read; what it *means* for the gate was inferred from it, and
            # the trace says the gate is off across the rest either way.
            # Forced on for those 40 and measured against the `gate` column:
            # **26 up, 0 down, 14 unchanged**, with `melody` and `retrig`
            # unmoved on every one -- Battle of Britain 21 -> 90%, Gremlins
            # 25 -> 89%, Thrust 47 -> 87%. See H2G-CONVERSION-METHOD.md
            # section 7.ggggg.
            if rest_keyoff:
                g_note = GT_KEYOFF
                g_instrument = 0
            # A KEYOFF clears the *gate* and nothing else (`wave & gate`,
            # gplay.c:951), so the waveform stays latched at whatever the
            # wavetable last wrote. The testbit family's player parks `$08`
            # in the voice's stored waveform instead -- test bit, no waveform
            # selected, silence. CMD_SETWAVE is the only row-level way to
            # write a waveform with no note (gplay.c:433).
            #
            # It survives the frame here because our tables *stop*: `$FF 00`
            # zeroes `ptr[WTBL]` (gplay.c:711) and WAVEEXEC is guarded on that
            # pointer, so nothing overwrites `cptr->wave` afterwards. Checked
            # on the conversions rather than assumed -- IK+ ends 26 of 26
            # tables that way, Auf Wiedersehen Monty 24 of 24. Where a table
            # *loops*, WAVEEXEC runs every frame at gplay.c:525 and would
            # clobber this within the frame; that is why the claim is about
            # these files and not about the format.
            # A rest on such an instrument is repointed afterwards instead:
            # `goatwriter.rest_park` swaps this row's CMD_SETWAVE for a
            # CMD_SETWAVEPTR to a shared `E8 80 / FF 00` program (the table
            # has to be laid out first, so it is decided at build time).
            # BOTH FAMILIES AT ONCE, ordered by audibility. Until
            # v0.5.453 this was `if rest_wave: ... elif rest_envelope: ...`,
            # so a conversion asking for both got the waveform park and the
            # envelope write was dropped WITHOUT a word -- measured
            # byte-identical to wave-only on ACE_II, Monty, Thundercats and
            # Shockway_Rider. The two are not alternatives: one parks a
            # waveform and the other stops the envelope, and the player does
            # both on the same rest.
            #
            # A row has ONE command column, so the schedule spends row 0 on
            # the audible write and the hold rows on the rest, which is the
            # mechanism the AD half already used:
            #
            #     row 0        CMD_SETSR $00   the release rate the ring-out
            #                                  plays at -- the audible one
            #     hold row 0   CMD_SETWAVE     the parked waveform
            #     hold row 1   CMD_SETAD $00   inaudible across a rest
            #
            # A `wait` too short to hold them all drops from the END, so the
            # audible write is never the one displaced. With only one option
            # set the emission is UNCHANGED, which is what keeps every
            # shipped conversion byte-identical.
            if not named_instr:
                rests_unnamed += 1
            park_wave = rest_wave and rest_record not in rest_wave_exempt
            if park_wave and rest_envelope and rest_keyoff:
                cmd1, cmd2 = CMD_SETWAVE, REST_SILENT_WAVE
                hold_cmds = [(CMD_SETSR, 0x00)]
                scrub_cmd2 = True
            elif park_wave:
                cmd1, cmd2 = CMD_SETWAVE, REST_SILENT_WAVE
            # ...and the half of that branch **both** families share: the
            # envelope pair is zeroed, so the note that was sounding stops
            # dead rather than releasing at the record's own rate. A KEYOFF
            # cannot say that -- it clears the gate and the release nibble
            # then plays out. ACE_II's two lead instruments carry release 9
            # (~750ms) and ring through 575 of its voice-1 frames where the
            # original's ADSR reads $0000, which is 31% of the trace and the
            # whole of that voice's shortfall.
            #
            # `CMD_SETSR $00` is the write, not `--cut-release`'s zeroed
            # nibble: this player zeroes the pair **only here**, and a plain
            # note end merely clears the gate ($E1E6 `LDA #$FE` into the mask
            # ANDed at $E464), so the release does sound there and destroying
            # it in the instrument would be wrong. See
            # detect._find_rest_silence_envelope for the routine and for why
            # the population is all 21 `rest_silences` files, not the 4 the
            # `"envelope"` name suggests.
            #
            # Only the SR half is emitted. A row has one command column, and
            # AD governs nothing while the gate is off -- the next note
            # reloads both from the instrument anyway (gplay.c:397-398,
            # player.s:882-892), which is also what makes this self-restoring
            # exactly as the player's own write is.
            elif rest_envelope and rest_keyoff:
                # Gated on `rest_keyoff` because the two writes are one
                # act in the player: it clears the gate on the same
                # call it zeroes the pair. A sustain of 0 on a voice
                # whose gate is still OPEN silences a note that should
                # still be sounding -- the opposite defect, and a worse
                # one. Nothing in `presets.json` turns `rest_keyoff`
                # off today, which is exactly why the guard is here
                # rather than left to the caller.
                cmd1, cmd2 = CMD_SETSR, 0x00
                # The AD half goes on the event's first HOLD row, because a
                # row has one command column and the two writes cannot share
                # it. That is a one-row delay on a register which, across a
                # rest, is **inaudible**: $D405 shapes only a rising envelope,
                # the gate is off for the whole rest, and the next note
                # reloads it from the instrument before it gates on
                # (gplay.c:397, player.s:892 `lda mt_insad-1,y`) -- a bit-6
                # event never carries `pending_tie`, so that next note really
                # does attack. The SR half keeps row 0 because it is the
                # audible one: it is the release rate the ring-out plays at.
                #
                # It is also what lets a trace *see* the fix. `adsr_compare`
                # compares the whole 16-bit pair and drops frames both sides
                # read as $0000, so emitting SR alone leaves ACE_II's 575 rest
                # frames reading $0800 against $0000 -- still a disagreement,
                # and the column reported the change as a no-op. With both,
                # those frames leave the denominator because we now hold what
                # the original holds.
                #
                # A `wait` of 0 has no hold row, so such a rest gets the SR
                # write only. That is the right half to keep, and the AD is
                # dropped rather than displacing it.
                hold_cmds = [(CMD_SETAD, 0x00)]
            # **The cut at the END of a rest** (`goatwriter.rest_ring`). A
            # classic player that cuts the envelope when a note ends (Las
            # Vegas `$518B`: `counter == 0` -> gate off, `STA $D405/$D406`
            # = 0) does it for a rest too -- but a rest dropped its gate at
            # its START (the `BVS` branch shuts the mask), and the fall
            # through the common path re-wrote the instrument's AD/SR, so
            # the release SOUNDS from the start of the rest to the tick
            # before its last. Las Vegas voice 1, event `$43` (wait 3):
            # gate off at frame 301, SR `$0C` held, `$0000` at 312.
            # `$20` in the status byte skips the cut, so such a rest is never
            # zeroed, and `wait` 0 never reaches `counter == 0` after the
            # decrement. This row marks WHERE the cut falls (the last hold
            # row: `counter == 0` is reached `wait` ticks in) and nothing
            # else: the pass needs the held instrument to say what rings
            # before it, and takes the marker out again where it cannot.
            #
            # **Only where the gate is still OPEN at the rest's start**: the
            # note before it was tied (`pending_tie`), or this is the
            # pattern's first event and `goatwriter.rest_ring` asks the
            # orderlists whether the pattern before it left the gate open. A
            # rest after an ordinary note enters a gate that note's own end
            # shut and a pair it zeroed (Las Vegas 237 -> 241: ADSR `0A0C`
            # re-written into a released envelope at zero), and nothing rings.
            elif (rest_ring and rest_keyoff and wait and not no_adsr
                    and (pending_tie or ordinal == 0 or ring_chain)):
                hold_cmds = [(0, 0)] * (wait - 1) + [(CMD_SETSR, 0x00)]
            ring_chain_next = bool(
                rest_ring and rest_keyoff and not park_wave
                and not rest_envelope
                and (pending_tie or ordinal == 0 or ring_chain)
                and (no_adsr or not wait))

        if get_next:
            i2 += 1
            b2 = data[addr + i2]
            # **Status bit 5 does nothing to the event that carries it.** The
            # VB6 original (h2g.frm:927-933) read it as "NoRelease ... doesn't
            # set new ADSR values" and, when bit 7 was also set and the two
            # instruments last named happened to be equal (`gOLDInstrument1 =
            # gOLDInstrument2`, a history the player keeps nowhere), wrote
            # `CMD_TONEPORTA 0` on THIS event -- and the port kept that branch
            # here through v0.5.487. The player's own fetch does not consult the
            # bit. Commando reads the status byte at $50C2 and tests bit 6
            # ($50CF `BIT $5502 / BVS`) and bit 7 ($50DA `BPL`) only; then, for
            # every event that is not a rest, it writes the frequency ($5106,
            # $510F), the waveform with the gate ON ($5136 `AND $5501`, the
            # mask being $FF unless the rest branch DEC'd it, then $5139 `STA
            # $D404,Y`), and the record's ADSR pair ($514B `STA $D405,Y`,
            # $5151 `STA $D406,Y`). A bit-5 event's attack, envelope and gate
            # are written exactly as any other event's. IK_plus is the same
            # routine at $E0EE/$E0F9 and $E160-$E17B. The one place a classic
            # player tests the bit is the hold path at the note's END:
            #
            #     517F  BD F5 54  LDA $54F5,X    ; the event's status byte
            #     5182  29 20     AND #$20
            #     5184  D0 15     BNE $519B      ; bit 5 set -> keep the gate
            #     5186  BD F2 54  LDA $54F2,X    ; the row counter
            #     5189  D0 10     BNE $519B      ; not the last frame yet
            #     518B  BD F8 54  LDA $54F8,X / AND #$FE / STA $D404,Y ; gate off
            #     5193  A9 00     LDA #$00 / STA $D405,Y / STA $D406,Y
            #
            # (IK_plus $E1B8-$E1C6, the same five instructions into its gate
            # mask $E5E0,X). So the bit means "do not close the gate when this
            # note ends", and the note it ties is the NEXT one -- which is what
            # the `tie` block below writes, on the next note, from
            # `pending_tie`. A census of every `AND #$20` in the 95 corpus
            # files at v0.5.487 (dis6502.find_all, the load before and the
            # branch after each): every classic-grammar player has exactly
            # one status-byte test
            # and it is this hold-path shape (`detect.GATE_HOLD_SHAPE`); the
            # other sites are the instrument filter bit (`FILTER_SHAPE`) and
            # the digi/ILV engines, which `_build_raw_pattern` never reads.
            #
            # The VB6 row therefore silenced an attack the original sounds
            # whenever the event before it had no bit 5, and it never tied
            # the note that IS tied. At v0.5.487 defaults it reached 19 corpus
            # files (279 note rows, IK_plus pattern 29 among them) and Commando's
            # fixture not at all; under the presets' `tie=True` every one of
            # those rows either coincided with a tie the block below writes
            # anyway or was wrong. The branch is gone; nothing replaces it,
            # because the correct spelling already exists and is opt-in.
            if b2 & 0x80:
                # Bit 0 is the direction, and it is the player's own test:
                # Warhawk $132D does `AND #$01 / BEQ add`, so a clear bit adds
                # to the frequency (CMD_PORTAUP, 1) and a set bit subtracts
                # (CMD_PORTADOWN, 2). The two comments below have always been
                # the wrong way round; the values they emit are right.
                if (b2 & 1) == 0:
                    cmd1, g_instrument = 1, 0  # pitch down
                else:
                    cmd1, g_instrument = 2, 0  # pitch up
                cmd2 = (b2 & 0x7F) // 4
                if slide_operand:
                    # The step is 16-bit and split across these two bytes --
                    # but which byte is which half depends on the player, and
                    # the two dialects share one fetch shape. See
                    # detect.SLIDE_HIGH_FIRST_SHAPE for both routines.
                    #
                    # Goattracker's own portamento parameter is the 16-bit
                    # speed divided by four (gtable.c:881, MST_PORTAMENTO:
                    # `l = (data << 2) >> 8, r = (data << 2) & 0xff`), so
                    # emit that and let build_speed_table encode it.
                    i2 += 1
                    if addr + i2 >= len(data):
                        return None
                    if slide_high_first:
                        # Flash Gordon $12EB: the operand's low 6 bits are the
                        # step's HIGH half (self-modified into an immediate)
                        # and the fetched byte is its low half. Direction is a
                        # threshold, not a bit: `CMP #$BF / BCC` adds below it.
                        speed = ((b2 & SLIDE_HIGH_FIRST_MASK) << 8) \
                            | data[addr + i2]
                        cmd1 = 2 if b2 >= SLIDE_HIGH_FIRST_DOWN else 1
                    else:
                        # Warhawk $1320: this byte is the low half (masked
                        # $7E -- bit 0 is the direction flag, bit 7 the command
                        # flag) and the *next* byte is the high half.
                        speed = (data[addr + i2] << 8) | (b2 & 0x7E)
                    if steps is not None:
                        cmd2 = _step_index(steps, speed)
                    else:
                        cmd2 = min(speed // 4, 0xFF)
            else:
                g_instrument = (b2 & instr_mask) + instr_base
                log_record = b2 & instr_mask
                cur_record = log_record
                rest_record = log_record
                named_instr = True
                if instr_transpose is not None:
                    # `LDA table,X` with X = the operand the player stored;
                    # an operand past the table reads whatever follows it,
                    # which no corpus file does, so it is taken as 0.
                    rec = b2 & instr_mask
                    transpose = (instr_transpose[rec]
                                 if rec < len(instr_transpose) else 0)

        # This event's note byte carried bit 7 under `note_flag` -- see
        # `free_rows` in the docstring. Read here, before the mask below.
        free_note = False
        if get_next or not no_note:
            i2 += 1
            log_note_at = i2
            g_note = data[addr + i2]
            free_note = bool((note_flag or legato_bit7) and g_note & 0x80)
            # **THE LOOKUP IS EIGHT BITS WIDE, SO A BYTE AT OR ABOVE $80 WRAPS
            # INTO THE TABLE.** Every classic player indexes its frequency
            # table with `ASL / TAY / LDA freqtbl,Y` (or `TAX`/`,X`) --
            # `sidfile._freq_table_sites` finds no other idiom, and
            # tests/test_past_table_bytes.py checks the shape is in every
            # classic-dialect corpus file at its own table address. The ASL
            # is an 8-bit shift with no ROL after it, so bit 7 of the note
            # goes into the carry and is lost: Y = (2 * note) & $FF, and the
            # entry read is `((note << 1) & $FF) >> 1` -- the low seven bits.
            # The players that add a transpose do so BEFORE the shift
            # (`CLC / ADC transpose,X / ASL / TAY`), so the entry is really
            # `((note + transpose) << 1) & $FF >> 1`; the transpose is
            # Goattracker's orderlist's job and is added to the emitted note
            # at play time, which agrees with the player wherever
            # `(note & $7F) + transpose` stays below 128 -- everywhere a
            # note can be heard.
            #
            # Mega_Apocalypse is the measured case: its pattern bytes `$B2`
            # and `$CA` are read at `$4B75 LDA ($FA),Y / STA $5001 / AND #$7F
            # / CLC / ADC $5222,X / STA $B9,X / ASL / TAY / LDA $4E89,Y` --
            # bit 7 stored as a flag, the rest transposed and shifted -- so
            # they are entries 50 and 74 (D-4, D-6), and 62 (D-5) where the
            # orderlist transposes +12. The clamp below made every one of
            # them G#7, because `detect`'s `note_flag` spellings anchor the
            # store as `9D` abs,X and this player stores to zero page (`95`),
            # which is the addressing-mode lesson from CLAUDE.md: a near-miss
            # search never finds the other spelling. The wrap does not need
            # the flag: where the player masks with `AND #$7F` (`note_flag`,
            # the legato-marker players -- Delta, Sanxion, W.A.R., Zoolook,
            # Auf Wiedersehen Monty) and where it does not, the shift throws
            # the same bit away, so `note_flag`'s mask below is redundant
            # with the wrap and is kept as the record of what those players
            # do.
            # Goattracker has no tie, so the flag is dropped and the note is
            # kept -- the player still re-gates, so the attack is real.
            #
            # Applied FIRST, before `rest_notes`, `const_notes` and the
            # clamp, because those are keyed on the entry the player reads
            # and the player reads the wrapped one: a `$E0` lands on entry
            # 96 exactly as a `$60` does, and `past_table_rests` /
            # `past_table_notes` stop at `$80` for that reason.
            if note_flag:
                # The player's own `AND #$7F`, kept as written so that the
                # wrap below stood down (its test does that) reads exactly
                # what this decoder read before the wrap existed.
                g_note &= 0x7F
            if not named_instr:
                notes_before_instr += 1
            if transpose:
                # The instrument-indexed transpose, added where the player
                # adds it: after its own `AND #$7F` and BEFORE the shift, so
                # the sum wraps into the table exactly as `ADC cell,X / ASL
                # / TAY` does (an 8-bit add, then bit 7 lost).
                g_note = ((g_note & 0x7F) + transpose) & 0xFF
            g_note = _wrap_note(g_note)
            log_entry = g_note
            # A byte landing on the per-voice STORED-WAVEFORM cells past the
            # table sounds what the other voices hold at this moment, which
            # `stored_wave.stored_wave_notes` read by walking the orderlists.
            # It is replaced by that entry here, before the rest/constant
            # readings and the clamp, and then takes the ordinary path. An
            # event the walk could not settle is not in the map and is
            # clamped exactly as before. Commando is held out of the walk
            # (`stored_wave.HELD`), so its fixture never reaches this line.
            if wave_notes and ordinal in wave_notes:
                g_note = wave_notes[ordinal]
                # **The wavetable's relative steps are added to the byte the
                # PLAYER indexes, not to this stand-in** (`stored_wave_steps`).
                # The row's note column holds the entry nearest the stored
                # cells' frequency, but the player's arpeggio step reads
                # `table[index - nibble]` from the byte itself (Proteus `$0BEB
                # SBC nibble` on `$68`): a relative step `-15` that lands on
                # entry 56 from the stand-in 71 lands on entry 89 from 104.
                # `top_rows` carries the difference NEGATIVE, which
                # `past_table_wave` reads as a stored-wave row (a top row's
                # entries above 92 are positive).
                if (stored_steps and top_rows is not None
                        and 0 < g_note < 0x5C and log_entry > g_note):
                    top_rows[len(events) // 4] = g_note - log_entry
            # **THE CLAMP IS RIGHT FOR EVERY BYTE BUT ONE, AND THE ONE IS
            # NOTE 104 ON COMMANDO -- PRICED AT v0.5.461 AND BLOCKED ONLY BY
            # THE BYTE-EXACT FIXTURE.** (Since 2026-10-02 the other nine
            # `$68` files are read by `wave_notes` above; Commando is held.)
            #
            # Goattracker's note column tops out at index 92, so a byte above
            # it has nowhere to go. For $5D and $5F -- A-7 and B-7, real
            # entries in Commando's 96-entry table -- clamping is the only
            # available answer. For **$68 = 104 it is a 21-semitone error**,
            # and the mechanism was read out of the player rather than
            # guessed (runs.jsonl, `commando-voice-1-plays-g-sharp-7...`):
            # the note fetch is `$50EE LDA ($5F),Y / $50F3 ASL A / $50F4 TAY`
            # -- Y = 2 * note, no transpose -- so 104 reads sixteen bytes past
            # the table at $5428 and lands on `$54F8`/`$54F9`, which are the
            # per-voice STORED WAVEFORM cells (`$515A STA $54F8,X`, from the
            # instrument record's +2). Commando's voice-1 waveform is `$41`,
            # so the sounded frequency is about `$4100`, nearest table entry
            # **71 = B-5** -- and that is what the original plays, 95 times.
            # The one occurrence of entry 59 is `$21` in the same cell, an
            # octave down by arithmetic rather than by transposition.
            #
            # **THE FAITHFUL EMISSION AND ITS PRICE, BOTH MEASURED.** Mapping
            # the byte 104 to index 71 here (and nothing else) gives, on the
            # corpus rip at `-t 180`:
            #
            #     melody    0.9722 -> 0.9934      sequence  0.9503 -> 0.9948
            #     pitch_jaccard, our_attacks (2410), bend_ratio: UNCHANGED
            #
            # and on the byte-exact fixture: **25 bytes differ, every one
            # `$BC -> $A7`**, the file length unchanged -- GT_LASTNOTE giving
            # way to B-5 on 25 note-column slots. The whole suite goes from 1
            # failure (an unrelated artefact staleness) to **33**, and the 32
            # new ones are byte-exactness tests across 18 files.
            #
            # **SO IT IS NOT SHIPPED, AND THAT IS A HUMAN DECISION RATHER THAN
            # A TECHNICAL ONE**: `Commando.sng` is the project's only fidelity
            # anchor and re-cutting it is deliberate work
            # (`any-commando-pitch-fix-requires-recutting-the-byte-exact-
            # fixture`). What is emitted here is not defensible as *correct* --
            # it is 21 semitones out on 110 of voice 1's notes in the corpus
            # rip -- only as *unchanged*.
            #
            # **COMMANDO IS NOT SPECIAL. CENSUS RE-TAKEN AT 24b9f1d, preset
            # options, over the 89 corpus songs in `presets.json`, by
            # instrumenting THIS line and recording every byte it clamped
            # AND WHICH PHASE clamped it** (`C:/t/trace-what-lies-past-the-
            # tab/census_retake.json`, `n` emitted / `n_other_phase` phantom).
            # The first census, at 5a2fa2d, read 698 events over 34 files with
            # 24 past their table: RETRACTED -- 698 = 207 emitted + 491 from
            # the `phantom_patterns` phase, which walks EVERY table entry,
            # orderlist-named or not, so it double-counted each emitted
            # pattern and counted unreferenced entries. Emitted-only:
            #
            #   26 files clamp in an emitted pattern, 207 clamp events
            #   16 of them clamp a byte PAST THEIR OWN TABLE that an
            #      orderlist reaches                             (102 events)
            #   34 files clamp in SOME phase and 24 past the table in some
            #      phase -- the phantom walk's population, not the tune's
            #    1 clamps a MARKER, not a pitch                 (Action_Biker, $FF)
            #
            # The split is exact and it is the one that matters, because the
            # two halves have different answers. Every corpus table is 96
            # entries (`FreqTable.length` is 96 on all 34; `shift` is 0 or -1),
            # and `sidfile.FreqTable`'s own docstring says to "read `length`
            # to bound an index into the table". So:
            #
            #  * **$5C-$5F are REAL entries 92-95** that Goattracker's note
            #    column cannot name, since it stops at index 92. The column
            #    clamps (below), but the WAVETABLE can name them: a relative
            #    step adds to the note and an absolute one names it, up to
            #    95. `top_rows` records the rows, and `past_table_wave`
            #    points each at a copy of its wave program pinned to the
            #    entry (Spellbound's sweep top, `$FD2E` in the original,
            #    played `$DD0E`, 2.3 semitones low). The nine files are
            #    Kentilla, Spellbound, Wiz, Master_of_Magic,
            #    Las_Vegas_Video_Poker, International_Karate, Nineteen,
            #    Star_Paws, W_A_R_Preview.
            #  * **$60 and above index PAST the 96-entry table**, so what the
            #    ORIGINAL sounds is whatever bytes follow it -- the
            #    Commando-shaped case, where $68 landed on the stored-waveform
            #    cells and sounded B-5. Each such byte is a separate reading
            #    of a separate player and none of the other 23 files has been
            #    read the way Commando was.
            #
            # WORST FIRST, by REACHED past-the-table clamp count (the
            # emitted phase, entries an orderlist names):
            #   Commando 25 ($68)          Proteus 12 / Warhawk 12 /
            #   Thing_on_a_Spring 12 ($60)  Gerry_the_Germ 11
            #   Geoff_Capes 6              Sanxion 6 ($60)
            #   W_A_R 5   Gremlins 4   Crazy_Comets 2   Mega_Apocalypse 2
            #   Devils_Galop, Last_V8 x2, Monty_on_the_Run, Phantoms 1 each
            # The first census's worst five -- Ricochet 71, BMX_Kidz 49,
            # Skate_or_Die_intro 33, Arcade_Classics 31, Kings_of_the_Beach
            # 10 -- are ALL in unreferenced entries the phantom walk counted
            # and no orderlist plays; they are not in this list at all.
            # Kentilla (30) and Spellbound are the largest files that clamp
            # NOTHING past their table -- both are pure range limit.
            #
            # **$68 RECURS ACROSS SEVEN UNRELATED FILES** -- Commando,
            # Crazy_Comets, Devils_Galop, Monty_on_the_Run,
            # Phantoms_of_the_Asteroid, Gremlins, Geoff_Capes -- which is a
            # lead rather than a result: the same byte past the same-sized
            # table in seven players may or may not land on the same kind of
            # cell, and only Commando's has been traced. A constant read from
            # one player is a constant about one player.
            #
            # **RESOLVED FOR THE NINE, HELD FOR COMMANDO (2026-10-02).** All
            # ten players with a reached `$68` land on the same kind of cell
            # -- the per-voice stored-waveform array, lo = voice 0's, hi =
            # voice 1's -- and none on a constant: the pitch is what those two
            # voices hold at the fetch, so it differs per play (Crazy_Comets
            # C-4, Phantoms D#4, Monty/Devils_Galop B-6, mostly B-5).
            # `stored_wave.stored_wave_notes` walks the orderlists in time and
            # supplies it per event as `wave_notes`, applied above beside the
            # wrap. Every predicted frequency was found on the predicted voice
            # in a 900 s siddump of all ten. Commando is held by name
            # (`stored_wave.HELD`, human decision) so the fixture keeps the
            # clamp's G#7 here until the note-104 listen reopens it.
            #
            # NOTHING IS CHANGED BY THIS CENSUS. It bounds the Commando
            # decision -- re-cutting the fixture would be about 1 of 16 files
            # whose orderlist reaches a past-table byte (the v0.5.480 commit
            # message's "1 of 24" counted the phantom walk's population, and
            # is retracted in `docs/LESSONS.md`), not about a one-off -- and
            # it names the other 15 so the next reading starts from a list
            # instead of a file. (`census_retake.json` above carries the
            # per-file byte sets and which phase reached them; the older
            # `C:/t/census-which-corpus-files-cl/clamp_classified.json` is
            # the retracted first take. Re-derive rather than re-quote.)
            #
            # **ONE OF THE 23 HAS NOW BEEN READ, AND IT IS THE OPPOSITE CASE
            # FROM COMMANDO.** Sanxion's `$60` lands on `$B50D`/`$B50E`, which
            # are `$00 $00` in the file and named by no instruction, so the
            # original writes frequency `$0000` with the gate on -- a drum
            # whose pulse frames are DC -- where the clamp sounded a G#7
            # pulse. `rest_notes` (`past_table_rests`) is that reading made
            # a rule: a byte past the table whose landing cell is a constant
            # `$0000` is a rest, and a KEYOFF is the row that says so. It is
            # checked BEFORE the clamp because the clamp is what it replaces,
            # and it is keyed on the raw byte because the raw byte is what
            # the player shifts. Commando's `$68` does not qualify (its cell
            # is written at `$515A`), so the fixture is untouched.
            if g_note in rest_notes:
                g_note = GT_KEYOFF
                past_rest = True
            else:
                # The other half of the same reading (`past_table_notes`):
                # a past-table byte on a constant NON-zero cell sounds
                # that cell's pitch, so it is re-read as the nearest table
                # entry and then takes the ordinary path below -- the
                # clamp (still needed for an entry 92-95) and `note_base`.
                # Proteus/Warhawk/Thing_on_a_Spring's `$60` lands on the
                # `00 07 0E` offset table and becomes entry 32, G#2.
                if const_notes and g_note in const_notes:
                    g_note = const_notes[g_note]
                if g_note >= 0x5C:
                    # Entries 93-95 are real and the note column stops at
                    # 92: `top_rows` records by how many, and
                    # `past_table_wave` plays the difference from the
                    # wavetable.
                    if (top_rows is not None and 0x5C < g_note <= 0x5F
                            and g_note + note_base < 96):
                        top_rows[len(events) // 4] = g_note - 0x5C
                    g_note = 0x5C
                # A shifted table can push the lowest byte below its own
                # entry 0; that entry holds $0000 in the one player this
                # applies to, so the player sounds no pitch there at all.
                # Goattracker's bottom note is 16 Hz and equally inaudible,
                # which is what the byte already produced before the shift
                # existed.
                g_note = max(0, g_note + note_base) + 0x60

        resc_instr = -1
        # `instr_base > 1` is not a style check: the placeholder trick points a
        # dummy note at instrument 1, and under --compact-instruments slot 1
        # holds the player's record 0, so pointing at it would sound a real
        # instrument instead of silence. With no empty slot there is nothing to
        # aim at, and carrying the change on the rest is the only correct form.
        if (not rest_instrument and instr_base > 1
                and g_note == GT_NO_NOTE and g_instrument != 0):
            g_note = 0x60
            resc_instr = g_instrument
            g_instrument = 1
        # An instrument change landing on a rest needs no note to carry it.
        # gplay.c:912-914 latches the column whenever it is non-zero, *before*
        # and independently of the note test:
        #
        #     newnote = pattern[pattnum][pattptr];
        #     if (pattern[pattnum][pattptr+1])
        #       cptr->instr = pattern[pattnum][pattptr+1];
        #
        # so a $BD rest row carrying an instrument number latches it and sounds
        # nothing. This used to emit a C-0 on instrument 1 instead -- the
        # hardcoded Clear Voice, whose record is all-zero ADSR with the testbit
        # set, i.e. a click and a retrigger of whatever was sounding. 1422 rows
        # across 64 corpus files did that, and it is audible: found by ear on
        # Commando, not by any dimension of FIDELITY.md.

        # An event lasts wait+1 frames, so it always emits at least its own row.
        # The player holds a fetched event until a per-voice counter loaded with
        # `wait` underflows -- Commando's is $54F2,X, sequenced by
        #     $5078  DEC $54F2,X
        #     $507B  BMI  fetch-next-event
        # DEC/BMI means the counter must pass below zero, so wait==0 is a
        # legitimate one-frame event, not a no-op.
        #
        # The VB6 original wrapped this whole block in `If nWait >= 1` (h2g.frm
        # :984) and so dropped every one-frame event, shortening the pattern and
        # drifting the voice against the other two for the rest of it. The inner
        # `If nWait >= 1` guarding only the hold-rows (h2g.frm:996) is the one
        # that belongs; the outer was the mistake. Corpus-wide the guard
        # discarded 2562 events across 43 files -- Chimera's pattern $6 is 96
        # consecutive one-frame events and came out completely empty.
        #
        # **AN EVENT WHOSE RECORD'S WAVEFORM HAS THE GATE CLEAR IS NOT A TIE,
        # AND IT ENDS THE ONE BEFORE IT.** A tie is the player NOT closing the
        # gate at the previous note's end; it says nothing about the gate the
        # fetch itself writes. The classic fetch stores the record's waveform
        # into `$D404` on every event (Chimera `$C315 LDA $C664,X / AND $C640
        # / STA $D404,Y`, no bit-5 or counter test on that path), so a record
        # whose byte is `$10` shuts the gate on its own fetch frame, and the
        # next note -- gate set -- attacks. Chimera's record 8 (`$10`, ADSR
        # `$BF05`) closes every six-row group of its wait-0 arpeggio chains
        # this way: siddump of subtune 0, voice 1, `$10`/`$BF05` at 5615,
        # 5633, ... and `$11`/`$BF00` three frames later, 49 regates in
        # frames 5618-5888, 6194-6464, 8210-8354 and 8498-8624 (all 18
        # frames apart). Read as ties, the 40-row chains (patterns 13/15/3F,
        # 3D/3E x16) carried none of them. `free_note` keeps the old reading:
        # that bit skips the note-start path, and with it, in the players
        # that test it, the write this rule rests on.
        gate_closes = (cur_record is not None and not free_note
                       and cur_record in gate_clear_records)
        if (tie and pending_tie and cmd1 == 0 and not gate_closes
                and g_note != GT_NO_NOTE):
            # The *previous* event carried status bit 5, so the player never
            # closed the gate at its end (Commando $517F) and this note arrives
            # with the gate still open -- a frequency change and no attack.
            # `CMD_TONEPORTA` with parameter 0 is that, exactly: gplay.c:811
            # assigns `freq = targetfreq` in one call, gplay.c:930 skips the
            # hard-restart gate-off *because* the command is TONEPORTA, and
            # gplay.c:355 skips the firstwave testbit for the same reason. It
            # also zeroes `vibtime`, so the vibrato restarts on the landing --
            # which is what the original does at the end of a slide.
            #
            # **The spelling carries more than "no attack", and one of the
            # extras can raise a file's attack count.** The packed player
            # answers `CMD_TONEPORTA` with "no gateoff" (player.s:1298-1301,
            # `lda mt_chnnewfx,x / cmp #TONEPORTA / beq mt_rest`), so a tied
            # row skips the hard restart *and* the `firstwave` call after it.
            # On a **3-call row** those two are the whole row -- 2 calls of
            # `_hard_restart_ticks` plus 1 of `$09`, the testbit that outputs
            # nothing -- so an *untied* one-row note there is inaudible, and
            # tying it is what lets it be heard. Nineteen's voice 0 went 69
            # attacks -> 74 on that alone when `gate_hold` landed, and reads
            # as a `melody` regression while being the conversion recovering
            # notes it had swallowed. 38 of the 83 convertible corpus files
            # carry such a row, so this is a short-row property and not a
            # player dialect: see tests/test_row_budget.py, and do not gate
            # the tie on the files it happens to show up in.
            cmd1, cmd2 = 3, 0x00
        elif (tie and pending_tie and cmd1 in (1, 2) and wait >= 1
                and not gate_closes and g_note != GT_NO_NOTE):
            # **A SLIDE EVENT THAT FOLLOWS A TIED NOTE IS A TIE TOO, AND IT
            # USED TO RE-STRIKE.** The slide event (`status, $8x operand,
            # note`) carries a note byte, and the previous event's bit 5 left
            # the gate open, so the player writes that note's frequency into
            # an open gate -- no attack, exactly the case above. The `cmd1 ==
            # 0` guard above handed the command column to the slide and left
            # the note to attack: One_Man_and_his_Droid voice 0 strikes A#3
            # at frame 9735 AND AGAIN at 9751 where the original strikes it
            # once at 9728 and slides (attack index 856-857; the voice's next
            # note C-4 is struck twice the same way), and the same row
            # repeats every 128 frames. A row has ONE command, so the two
            # claimants are split across rows: row 0 ties (`CMD_TONEPORTA 0`,
            # no attack, no hard restart) and the HOLD rows carry the slide,
            # which is also where One_Man's player puts it (fetch frame 9744,
            # first slide step 9745: measured on that one file, 2026-10-05,
            # historical). A `wait` of 0 has no hold row to carry the slide;
            # that case keeps the old reading, which is why the guard says
            # `wait >= 1` -- INFERRED from the one-file timing above, not
            # measured on an event of its own.
            row0_cmd = (3, 0x00)
        # ...and so does an event whose `wait` field is **zero**, for a
        # different reason in the same routine. The players sequence a note's
        # end as
        #
        #     09E4  DEC counter,X      ; counter = status & $1F, written at
        #     09E7  BMI fetch-next     ;   fetch time ($0A35 in Human_Race)
        #     09E9  JMP hold-path      ; -> the gate-off test at $0AD3
        #
        # and the gate-off test lives on the **hold** path only:
        #
        #     0AD6  LDA status,X / AND #$20 / BNE skip   ; bit 5 -- the tie above
        #     0ADD  LDA counter,X        / BNE skip      ; not the last frame
        #     0AE2  LDA wave,X / AND #$FE / STA $D404,Y  ; gate off
        #
        # A `wait` of 0 loads the counter with 0, so the very first DEC
        # underflows, `BMI` is taken, and the hold path -- and with it the
        # only gate-off this player performs at a note's end -- is never
        # executed at all. The next note therefore arrives with the gate
        # still open: a frequency change and no attack, exactly what bit 5
        # produces deliberately. Human_Race's voice 1 is 414 such rows and
        # sounded 452 attacks against the original's 48.
        #
        # Whether the *player* ties there is a property of the player and not
        # of this byte -- see detect.find_gate_hold, which reads the one
        # branch target that decides it, and note that `gate_hold` is what
        # keeps Saboteur_II out. This condition is not that test.
        #
        # A **bit-6 event is excluded, and from BOTH halves** -- a bit-6 event
        # is a rest, and the rest branch closes the gate on its own, off the
        # counter path entirely: Human_Race `$0A7C DEC $0DBC` (the mask ANDed
        # into $D404 at $0A95), Saboteur_II `$F13C DEC $F566,X` (ANDed in at
        # $F465). The idiom is the same in every player that has it and it is
        # worth reading once in full, here Battle of Britain:
        #
        #     8065  A9 FF     LDA #$FF        ; the gate mask, reloaded on
        #     8067  8D FF 83  STA $83FF       ;   every fetch frame
        #     806A  B1 FD     LDA ($FD),Y     ; the status byte
        #     ...
        #     8077  2C 00 84  BIT $8400       ; bit 6
        #     807A  70 44     BVS $80C0       ;   set -> the rest branch
        #     80C0  CE FF 83  DEC $83FF       ; $FF -> $FE
        #     80D6  BD 22 84  LDA $8422,X     ; the voice's waveform
        #     80D9  2D FF 83  AND $83FF       ;   with bit 0 cleared
        #     80DC  99 04 D4  STA $D404,Y     ; gate OFF
        #
        # Devils Galop is the same routine at $1399/$13BA/$13FA/$141B. The
        # `AND` is unconditional: nothing on that path consults bit 5, so a
        # rest ends with the gate shut **whatever the status byte's bit 5
        # says**, and the next note really does attack.
        #
        # Excluding it from the zero-`wait` half alone is byte-inert on all 83
        # convertible corpus files (measured by flipping it and hashing every
        # conversion), which is why this read as settled. It is not: a rest
        # carrying bit 5 as well -- `$7F`, the byte four of these players end a
        # pattern on -- set `pending_tie` through `no_adsr`, and
        # `_apply_boundary_ties` then tied the next pattern's opening note into
        # a gate the rest had already closed. Battle of Britain, Devils Galop,
        # Crazy Comets and Monty on the Run each lost a handful of real attacks
        # that way at v0.5.339 (`retrig` 0.988/0.995/0.995/0.996 against 1.000
        # with the carry suppressed). The rest is not a note whose end can be
        # held open; it is the thing that ends the note before it.
        #
        # Kept pinned by tests/test_gate_hold.py and tests/test_wait0_tie.py so
        # a file that exercises either half cannot quietly get the other
        # reading. It was briefly believed to be what spared Saboteur_II. It is
        # not: with it in place Saboteur_II still fell from melody 98% to 69%
        # until `gate_hold` excluded the file outright.
        #
        # A past-table rest (`rest_notes`) is excluded on the same footing:
        # its KEYOFF closed the gate, and a TONEPORTA into a closed gate is a
        # note nobody hears. The original's next note there arrives on an
        # envelope that ran its attack over silent DC frames; ours attacks.
        pending_tie = tie and not no_note and not past_rest \
            and not gate_closes and (
                bool(no_adsr) or (wait == 0 and gate_hold))
        if continues:
            # The gate mask was reloaded to $FF at the fetch and bit 5 skips
            # the end-of-note close: the next note arrives on an open gate.
            pending_tie = tie and not gate_closes
        ring_chain = ring_chain_next
        if (free_rows is not None and free_note
                and GT_FIRSTNOTE <= g_note <= GT_LASTNOTE):
            free_rows.append(len(events) // 4)
        if event_rows is not None:
            event_rows.append(len(events) // 4)
        # The mark sits on the note's FIRST HOLD row alone: row 0 is where
        # the pulse-phase and tempo passes look for a free command column,
        # and the later hold rows are where the envelope passes write.
        if (wave_depth and ordinal in wave_depth and cmd1 == 0 and wait
                and not hold_cmds and not past_rest
                and GT_FIRSTNOTE <= g_note <= GT_LASTNOTE):
            hold_cmds = [(4, STORED_DEPTH_MARK + wave_depth[ordinal])]
        events += [g_note, g_instrument, *(row0_cmd or (cmd1, cmd2))]
        if event_log is not None:
            event_log.append((wait, log_record, log_entry))
        if event_span is not None:
            event_span.append((log_note_at, i2 + 1))
        ordinal += 1
        if cmd1 in ONE_SHOT_COMMANDS:
            cmd1 = 0
            if scrub_cmd2:
                cmd2 = 0
        for h in range(wait):
            if h < len(hold_cmds):
                events += [GT_NO_NOTE, 0x00, hold_cmds[h][0], hold_cmds[h][1]]
                continue
            events += [GT_NO_NOTE, 0x00, cmd1, cmd2]

        if resc_instr != -1:
            g_instrument = resc_instr

        i2 += 1

    return events


# --- The "digi" engine's pattern grammar -----------------------------------
#
# A different encoding from the classic players', read at Off the Cuff $1104:
#
#     1104  B1 FA     LDA (patt),Y
#     1106  10 4E     BPL $1156        ; < $80 -> a note
#     1109  29 40     AND #$40
#     110B  F0 0D     BEQ $111A        ; bit 6 clear -> a command
#     110E  9D 4E 16  STA $164E,X      ; bit 6 set -> duration prefix,
#     1111  29 1F     AND #$1F         ;   wait = b & $1F, and it is *sticky*:
#     1116  C8 4C..   INY / JMP $1104  ;   fetch the next byte for the note
#     111B  C9 80     CMP #$80 -> one operand  (instrument, $165A,X)
#     111F  C9 82     CMP #$82 -> two operands ($167B,X / $1678,X)
#     1123  C9 83     CMP #$83 -> two operands ($1681,X / $1684,X)
#
# and the note path at $1156 reads the *following* byte to find the end:
#
#     1158  B1 FA     LDA (patt),Y     ; peek past the note
#     115A  C9 81     CMP #$81
#     115E  A0 00     LDY #$00         ; end of pattern: rewind
#     1160  FE 42 16  INC $1642,X      ; ...and step the orderlist
#     1168  C9 60     CMP #$60         ; $60 is a rest, not a note
#     116D  7D A0 16  ADC $16A0,X      ; note + orderlist transpose
#     1173  0A A8     ASL / TAY        ; ...into a 2-byte-per-note frequency table
#
# So $81 never appears at the fetch point -- it is only ever seen as the
# lookahead after a note. A duration of W holds for W+1 frames, the same
# DEC/BMI convention as the classic players ($10A2).
DIGI_DURATION = 0xC0        # bit 7 and bit 6 set
DIGI_END = 0x81
DIGI_SET_INSTRUMENT = 0x80
# Bit 5 of a $C0-$FF duration byte is the player's no-release flag (see
# `_build_raw_pattern_digi`).
DIGI_TIE = 0x20
# The two readers of that flag, as they stand in Pygmies_Revenge ($11FE and
# $1190). Both are present in all nine digi corpus files, with the flag's cell
# at the same address in each (`digi_tie_family` checks that). Wildcards take
# the cell addresses, which differ per file.
#
#     11FE  BD 4E 16  LDA $164E,X      ; the event's duration byte...
#     1201  9D 51 16  STA $1651,X      ; ...latched into the flag cell
#     1204  29 20     AND #$20
#     1206  D0 0A     BNE $1212        ; bit 5 -> do not close the gate
#     1208  BD 48 16  LDA $1648,X      ; the row counter
#     120B  D0 05     BNE $1212        ; not the last frame
#     120D  A9 FE     LDA #$FE
#     120F  9D 5D 16  STA $165D,X      ; gate mask: the gate closes
#
#     1190  BD 51 16  LDA $1651,X      ; the PREVIOUS event's latched byte
#     1193  29 20     AND #$20
#     1195  8D 89 16  STA $1689
#     ...
#     11A9  AD 89 16  LDA $1689
#     11AC  D0 3B     BNE $11E9        ; bit 5 -> the note start (pulse, AD,
#                                      ;   SR) is skipped
DIGI_TIE_HOLD_SHAPE = ("BD ?? ?? 9D ?? ?? 29 20 D0 ?? BD ?? ?? D0 ?? "
                       "A9 FE 9D ?? ??")
DIGI_TIE_START_SHAPE = ("BD ?? ?? 29 20 8D ?? ?? BD ?? ?? 8E ?? ?? "
                        "0A 0A 0A 0A AA")
DIGI_TWO_OPERAND = (0x82, 0x83)
# $82 is a 16-bit pitch slide added to the voice frequency every frame. Off the
# Cuff's handler stores the two operands ($1133) and its consumer ($134C) adds
# them:
#
#     1133  C8 B1 FA  INY / LDA (patt),Y
#     1136  9D 7B 16  STA slidehi,X      ; FIRST operand is the HIGH half
#     1139  C8 B1 FA  INY / LDA (patt),Y
#     113C  9D 78 16  STA slidelo,X      ; second is the low half
#     1140  DE 7E 16  DEC gate,X         ; 0 -> $FF, i.e. "slide running"
#
#     134C  BD 7E 16  LDA gate,X / BEQ out
#     1351  18        CLC
#     1352  BD 75 16  LDA freqlo,X / ADC slidelo,X / STA freqlo,X
#     135B  BD 72 16  LDA freqhi,X / ADC slidehi,X / STA freqhi,X
#
# One `CLC / ADC` pair, so the step is *signed*: a high byte of $80 or above
# slides down. All nine digi files carry both shapes. The gate is cleared at
# every note start ($10F4-$10F6), so the slide runs for the whole EVENT.
#
# **This used to read "which is also what Goattracker does with a channel's
# command (gplay.c:351), so the two persist alike", and that is wrong.** It
# conflates the player's gate, which persists until the next note, with a
# Goattracker command byte, which executes on the row it appears on and
# nowhere else -- see the module header on `ONE_SHOT_COMMANDS`, and the ILV
# decoder, which was given the repeat at v0.5.454 for this reason. The two do
# NOT persist alike, and the emission repeats the command on the event's hold
# rows to make them.
#
# $83 sets a vibrato, in the same $78-bound/$07-shift format the classic
# players use, overriding the instrument's own byte for the rest of the note
# (Off the Cuff $1229, falling back to $1704,Y at $123F). Not translated: the
# instrument-level vibrato --vibrato already emits covers the common case, and
# Goattracker's CMD_VIBRATO would have to displace the slide in the one command
# column a row has.
DIGI_SLIDE = 0x82
DIGI_VIBRATO = 0x83
DIGI_REST = 0x60
DIGI_MAX_NOTE = 0x5C        # same ceiling the classic decoder clamps to


@lru_cache(maxsize=None)
def digi_tie_family(data: bytes) -> bool:
    """True where the player carries the digi engine's no-release flag.

    Both `DIGI_TIE_HOLD_SHAPE` (bit 5 keeps the gate open at the note's end)
    and `DIGI_TIE_START_SHAPE` (the next note skips its start) must be there,
    and the cell the first one latches the byte into must be the cell the
    second one reads. Nine of nine digi corpus files pass; a player that fails
    keeps the old reading, which drops the flag.
    """
    hold = search_file(data, DIGI_TIE_HOLD_SHAPE)
    start = search_file(data, DIGI_TIE_START_SHAPE)
    if hold < 0 or start < 0:
        return False
    return data[hold + 4:hold + 6] == data[start + 1:start + 3]


def _digi_command(pending: tuple, steps: Optional[List[int]]) -> tuple:
    """(command, data) columns for a decoded $82 slide.

    Packed exactly as the classic decoder packs its own: an index into `steps`
    where the caller is collecting them at full 16-bit width, and otherwise the
    old `step // 4` byte, which a GTS2 loader multiplies back (gsong.c:311-321).
    """
    cmd, step = pending
    if steps is not None:
        return cmd, _step_index(steps, step)
    return cmd, min(step // 4, 0xFF)


def _build_raw_pattern_digi(data: bytes, addr: int,
                            note_base: int = 0,
                            slides: bool = False,
                            steps: Optional[List[int]] = None,
                            instr_base: int = 2,
                            tie: bool = False,
                            exits_tied: Optional[List[bool]] = None,
                            ) -> Optional[List[int]]:
    """Flat event stream for one digi-engine pattern, or None if out of range.

    With `slides`, effect $82 becomes a portamento: its two operands are the
    high and low halves of a signed 16-bit per-frame step (see DIGI_SLIDE), and
    it is attached to the next row this decoder emits -- which is where the
    player starts it, since a command byte is read between one note's rows and
    the next's. Off by default like the classic decoder's slide reading.

    Effect $83 is parsed for its length and not translated; see DIGI_VIBRATO.
    Notes, instruments and timing are complete either way, and dropping an
    effect leaves a note playing plainly rather than corrupting the stream.

    With `tie` (and only on a player `digi_tie_family` recognises), bit 5 of an
    event's duration byte (`DIGI_TIE`) ties it into the note after it: the
    player does not close the gate at its end ($1204 `BNE`) and the next note
    start skips pulse, AD and SR ($11AC `BNE`), so that note is a frequency
    change with no attack -- `CMD_TONEPORTA 00`. Dropped until this was read,
    Pygmies_Revenge voice 0 struck 302 attacks in 180 s against the original's
    233, the surplus being the notes the original ties (A-2 -> B-2 -> C-3 and
    the like); the same read moves After_8, Mr_Meaner, Off_the_Cuff, Rikky and
    Rock_Tells_the_Tale, whose voice-0 surplus was 129, 102, 96, 62 and 175
    (all at -t 180, measured at 4c9dab5; historical).
    The byte is sticky like the wait, and the flag is latched on a HOLD frame
    ($11FE runs only there), so an event with `wait` 0 neither ties nor keeps
    the gate: left as the old reading, which is also all that was measured. A
    rest closes the gate on its own ($1184), so nothing ties across one.
    `exits_tied` gets the state the pattern ends in, for `_apply_boundary_ties`.
    A tied row's command column is taken, so a slide on the same event keeps
    its HOLD rows (the classic decoder's split) and, with no hold row, wins.
    """
    if addr <= 1 or addr >= len(data):
        return None

    events: List[int] = []
    instrument = 0
    wait = 0
    dur = 0                 # the sticky duration byte ($164E,X), bit 5 and all
    pending: Optional[tuple] = None
    pending_tie = False     # the event before left the gate open (see below)

    while True:
        if addr <= 1 or addr >= len(data):
            return None
        b = data[addr]

        if b == DIGI_END:
            events += [GT_END_PATTERN, 0x00, 0x00, 0x00]
            if exits_tied is not None:
                exits_tied.append(pending_tie)
            break
        if b >= DIGI_DURATION:
            wait = b & 0x1F
            dur = b
            addr += 1
            continue
        if b == DIGI_SET_INSTRUMENT:
            if addr + 1 >= len(data):
                return None
            # +2 for the same reason the classic decoder adds it: Goattracker
            # instrument 1 is the empty "Clear Voice" slot, so the player's
            # record 0 is written as instrument 2.
            instrument = data[addr + 1] + instr_base
            addr += 2
            continue
        if b in DIGI_TWO_OPERAND:
            if addr + 2 >= len(data):
                return None
            if b == DIGI_SLIDE and slides:
                # First operand high, second low, and the pair is signed: the
                # player has one CLC/ADC and no direction test.
                step = (data[addr + 1] << 8) | data[addr + 2]
                if step >= 0x8000:
                    pending = (2, 0x10000 - step)   # CMD_PORTADOWN
                else:
                    pending = (1, step)             # CMD_PORTAUP
            addr += 3
            continue
        if b >= 0x80:
            # $84-$BF reach a `BNE` back to the fetch with no INY, i.e. the
            # player would spin forever. Real data never contains one, so this
            # means the pointer is not at a pattern.
            return None

        cmd = _digi_command(pending, steps) if pending is not None else None
        tied = (tie and pending_tie and b != DIGI_REST
                and (cmd is None or wait >= 1))
        if b == DIGI_REST:
            # The player's rest closes the gate: $1184 does DEC $165D,X, taking
            # the mask just set to $FF at $10FF down to $FE -- the same value
            # its end-of-note release path writes. $165D,X is ANDed into the
            # $D404 write at $148D, so bit 0 (GATE) is cleared. A hold row
            # ($BD) would sustain the previous note instead.
            events += [GT_KEYOFF, 0x00, 0x00, 0x00]
        else:
            # Checked for the classic path's `_wrap_note` (the 8-bit ASL
            # folding a byte >= $80 into the table): NOT NEEDED HERE. Every
            # byte at or above `$80` was dispatched above -- a two-operand
            # command, or the `return None` for the values that spin the
            # player -- so `b` is `$00-$7F` on this line and the wrap is the
            # identity on it. The clamp is a range limit for `$5D-$7F` only.
            note = max(0, min(b, DIGI_MAX_NOTE) + note_base) + 0x60
            events += [note, instrument, 0x00, 0x00]
        if cmd is not None:
            events[-2], events[-1] = cmd
        if tied:
            # **A slide event that follows a tied note keeps the slide on its
            # HOLD rows** (`wait >= 1` above): row 0 ties, as the classic
            # decoder splits the one command column.
            events[-2], events[-1] = CMD_TONEPORTA, 0x00
        for _ in range(wait):
            events += [GT_NO_NOTE, 0x00, 0x00, 0x00]
            if cmd is not None:
                # **Repeated on every hold row, exactly as the ILV decoder
                # does** (v0.5.454). A Goattracker command byte executes on the
                # row it appears on and nowhere else -- the module header on
                # `ONE_SHOT_COMMANDS` -- and `CMD_PORTAUP`/`CMD_PORTADOWN` are
                # continuous, so one row of command is one row of slide. The
                # player's is not: $134C adds the step on EVERY frame while
                # `gate,X` is set, and that gate is cleared only at the next
                # NOTE START ($10F4-$10F6), so a slide runs for its whole
                # event -- its hold rows included. Attached to the note row
                # alone it stopped after one row, and 6 of the 9 digi files
                # place hold rows immediately after their slides.
                events[-2], events[-1] = cmd
        pending = None
        addr += 1
        # The next note arrives with the gate still open only when THIS event
        # is a note with bit 5 on its duration byte and a hold frame of its
        # own to latch it on (`wait >= 1`).
        pending_tie = bool(tie and b != DIGI_REST and wait >= 1
                           and dur & DIGI_TIE)

        # The terminator is only ever read as the byte after a note.
        if addr < len(data) and data[addr] == DIGI_END:
            events += [GT_END_PATTERN, 0x00, 0x00, 0x00]
            if exits_tied is not None:
                exits_tied.append(pending_tie)
            break

    return events


# --- The "command table" engine's pattern grammar ---------------------------
#
# Chicken Song $10A0 / Hollywood or Bust $04A9; see detect._detect_cmdtable
# for the disassembly this is read from.
#
#   b >= $80   a command. b & $0F indexes a jump table of handlers, each of
#              which consumes a fixed number of operand bytes and returns to
#              the fetch point without consuming a duration. One of them sets
#              the instrument.
#   b <  $80   a note event lasting durations[b & $1F] frames -- an index
#              into a table, not a frame count.
#              bit 6 set -> no note byte follows (the event is a hold)
#              bit 6 clear -> a note byte follows; its bit 7 is a legato flag
#              that the player masks off (`AND #$7F`) before the frequency
#              lookup, and its low 7 bits are the note.
#   $FF        end of pattern -- and, exactly as in the digi engine, it is
#              only ever *peeked* ($1169: INC pos / LDA (patt),Y / CMP #$FF),
#              never fetched, so a decoder that only tests fetched bytes runs
#              past the end of every pattern.
#
# A duration D is D frames, not D+1: $105C tests the counter for zero
# *before* the fetch and $141C decrements it at the end of each frame's
# per-voice pass, so the DEC/BMI reasoning of the classic players (§5) does
# not apply here.
CMDTABLE_MAX_NOTE = 0x5C


# --- The interleaved-table engine's pattern grammar ------------------------
#
# A FOURTH grammar, carried by the six files `_detect_interleaved_classic`
# rescues (Go_Go_Dash, Lion_Heart, Pacific_Coast, Radio_ACE, Sun_Never_Shines,
# Lakers_vs_Celtics). It is the mirror image of the classic reader: there bit 7
# on a status byte means "an operand follows" and a note byte always follows;
# here bit 7 SET is a COMMAND and bit 7 CLEAR is the note itself. Read under
# the classic grammar these patterns come out at 945-5927 rows with a quarter
# of them undecodable, which is why the six aborted on the pattern count
# rather than converting wrongly.
#
# Transcribed from Lion_Heart's reader at $116C:
#
#     116C  B1 FA     LDA (patt),Y
#     116E  30 03     BMI $1173        ; >= $80 -> command or duration
#     1170  4C 24 12  JMP $1224        ; <  $80 -> a note event
#     1173  48        PHA
#     1174  29 40     AND #$40         ; bit 6 splits the two high families
#     1176  F0 15     BEQ $118D        ; $80-$BF -> the command dispatch
#     1178  68        PLA              ; $C0-$FF -> a DURATION byte
#     1179  9D 3D 1A  STA $1A3D,X
#     117C  29 20     AND #$20         ;   bit 5 is a separate per-voice flag
#     117E  9D 94 01  STA $0194,X
#     1184  29 1F     AND #$1F         ;   low five bits are the wait
#     1186  9D 3A 1A  STA $1A3A,X
#     1189  C8        INY              ;   ...and it emits NO row of its own
#     118A  4C 6C 11  JMP $116C
#
# THE DURATION IS THE CLASSIC ONE. Its counter is sequenced by
# `$10F9 DEC $1A37,X / $10FC BMI`, the same DEC/BMI shape `_build_raw_pattern`
# documents for Commando's `$54F2,X`, so an event lasts wait+1 rows: its own
# row plus `wait` holds.
#
# `$60` IS A REST, not a note. The note path tests it twice -- `$1238 CMP #$60`
# in the lookahead and `$1264 CMP #$60 / BEQ $129D` on the note itself -- and
# the branch decrements the voice's own counter rather than sounding anything.
# It is one past the frequency table's 96 entries, which is what makes it
# available as a marker.
#
# `$81` ENDS THE PATTERN and is NOT in the command dispatch. The player only
# ever meets it as the byte AFTER a note, where the lookahead at `$1228 CMP #$81`
# does `LDY #$00 / INC $1A31,X` -- reset the pattern cursor, advance the
# orderlist. Scanning for it at the top of the loop is equivalent on
# well-formed data (a pattern always sounds a note before it ends) and is what
# this decoder does; reaching it any other way would spin the player, since the
# dispatch below has no arm for it.
ILV_END = 0x81
ILV_REST = 0x60
ILV_MAX_NOTE = 0x5C          # the same GT ceiling the classic decoder clamps to

# `$80-$BF`, dispatched at $118D-$11AE on the EXACT value, with the operand
# count read from each handler's own INY count. Getting one of these wrong
# desynchronises everything after it, which is why they are a table rather
# than a rule.
#
#   $80 nn      instrument       -> $1A49,X   ($1204)
#
# **AND THE NUMBER `$80` CARRIES ROUTINELY EXCEEDS THE INSTRUMENT TABLE THIS
# CONVERTER WRITES -- 1768 of Go_Go_Dash's 2456 notes, 72%, which is the whole
# of its 36% melody. The cause is in `detect`, not here.** `detect()` counts
# the instrument table by walking `instr_start + 2 + n * instr_stride` while
# the byte is in `WAVEFORMS` -- and it does that BEFORE
# `_detect_interleaved_classic` sets `instr_stride = 16`, so all six of these
# files count 16-byte records at a stride of 8. The comment beside that
# assignment already says what goes wrong when the stride is 8 ("every record
# after the first is read from the middle of its predecessor"); the count was
# simply never re-taken. Censused over the corpus at 64c795b: 15 files have
# `instr_stride == 16`, and **exactly the six interleaved-classic ones** have
# an `instr_used` that disagrees with a recount at 16 --
#
#     Go_Go_Dash        3 counted,  18 at stride 16   1768 notes dangling
#     Radio_ACE         9 counted,  17 at stride 16    529 notes dangling
#     Lakers_vs_Celtics 13 counted, 17 at stride 16     85 notes dangling
#     Lion_Heart        27 counted, 17 at stride 16      0 (over-counts)
#     Pacific_Coast     25 counted, 18 at stride 16      0 (over-counts)
#     Sun_Never_Shines  11 counted, 18 at stride 16      0 (under, unreached)
#
# -- while the nine digi files, whose chain sets the stride before the walk,
# all agree with their own recount. Note the defect cuts both ways: an
# under-count silences notes (a Goattracker instrument past the table sounds
# nothing) and an over-count writes records out of whatever follows the table.
# Pinned by `tests/test_interleaved_classic.py`'s strict xfail, which XPASSes
# the moment the count is re-taken.
#   $82 nn mm   PORTAMENTO       -> $1AB5,X / $1AB2,X, and DEC $1AB8,X ($1211)
#   $83 nn                       -> $1A55,X, zeroes $1A58,X            ($11F0)
#   $84                          -> $1A86 = 1                          ($11E7)
#   $86 nn                       -> $1A5B,X, sets $1A62                ($11C5)
#   $87 nn mm                    -> $1A74,X / $1A71,X                  ($11B0)
#   $88                          -> $1A64 = 1                          ($11DE)
#   $89 nn                       -> $1A66 (global)                     ($11D4)
#
# $80 and $82 are translated. The rest are effects, and dropping one leaves
# its note playing plainly -- but ONLY because the operand counts here are
# exact, so the stream stays in step.
#
# **$82 IS A PORTAMENTO, read end to end out of Lion_Heart rather than guessed
# from its shape.** The handler stores its first operand to `$1AB5,X` and its
# second to `$1AB2,X`, and the frame routine at $1663 adds that pair into a
# per-voice 16-bit accumulator whenever the counter `$1AB8,X` is non-zero:
#
#     1663  BD B8 1A  LDA $1AB8,X      ; the counter the command DECs from 0
#     1666  F0 13     BEQ $167B        ;   ...to $FF, i.e. "running"
#     1668  18        CLC
#     1669  BD B2 1A  LDA $1AB2,X      ; step low
#     166C  7D BB 1A  ADC $1ABB,X
#     166F  9D BB 1A  STA $1ABB,X      ; accumulator low
#     1672  BD B5 1A  LDA $1AB5,X      ; step high
#     1675  7D BE 1A  ADC $1ABE,X
#     1678  9D BE 1A  STA $1ABE,X      ; accumulator high
#
# and the accumulator is added to the note's own table frequency on the way to
# the chip -- $1461-$1476 for the ordinary path and $17A0-$17CC for the other,
# which ends `STA $D401` / `STA $D400`. So it is a per-frame 16-bit frequency
# delta, exactly the digi engine's `$82` (DIGI_SLIDE): first operand HIGH,
# second LOW, and **signed**, because the add is one CLC/ADC pair with no
# direction test anywhere.
#
# **IT IS PER EVENT, WHICH IS WHAT DECIDES THE EMISSION.** $1147-$114F zeroes
# `$1AB8`, `$1ABB` and `$1ABE` (and the five effect flags after them) at the
# top of every pattern-byte fetch pass, i.e. once per event, BEFORE the
# command loop at $116C reads the bytes that set them. So a `$82` belongs to
# the one event that follows it and dies with it. A Goattracker command byte
# is executed only on the row it appears on (see the header comment on
# `ONE_SHOT_COMMANDS`), so the faithful spelling is: repeat CMD_PORTAUP /
# CMD_PORTADOWN on the event's own row AND on each of its `wait` hold rows,
# and emit nothing on the next event's rows -- which reproduces the player's
# reset for free rather than needing a stop command.
# **`$83 nn` IS A SEMITONE ARPEGGIO, AND IT IS PER NOTE** -- read out of
# Lion_Heart's player at v0.5.457, and the per-note half is the fact the whole
# emission turns on. `$11F1` is the handler: `LDA ($FA),Y / STA $1A55,X`, then
# `LDA #$00 / STA $1A58,X` clearing the step counter, then `LDA #$01 / STA
# $1A61` arming it. `$1388` is the NOTE-START path, which clears `$1A58,X` at
# `$1397` and then reads that flag -- `$139A LDA $1A61 / BNE $13A4` keeps the
# arpeggio, else `$139F LDA #$00 / STA $1A55,X` clears it. So the counter
# restarts at every note and the command arms the note that FOLLOWS it.
#
# CLAUDE.md's rule is that a mechanism driven by a GLOBAL counter cannot go in
# a per-note wavetable (bit $10's arpeggio is the standing example). **That
# prohibition does not apply here**, and saying so is half the point of this
# comment: a Goattracker wavetable restarts at every note, which is exactly
# what this player does.
#
# THE CYCLE, from $1400-$1446: offset 0 on step 0, the operand's HIGH nibble on
# step 1, its LOW nibble on step 2, then wrap -- and at step 2 `$1431 LDA
# $1A55,X / AND #$0F / BNE` resets immediately when the low nibble is zero, so a
# `$x0` operand is a TWO-step trill. `$1448 LDA $1A46,X / CLC / ADC $1A4F,X /
# CMP #$60` adds the offset to the NOTE BYTE before the note-table lookup, so
# the unit is SEMITONES, not frequency -- which is also why `bend` cannot see
# this: siddump NAMES a semitone step as a note rather than printing a bend.
# The columns to watch are `vib` and `depth`.
#
# **WHY IT IS A COMMAND AND NOT AN INSTRUMENT'S WAVETABLE.** Censused over the
# six ilv files at v0.5.457: 662 occurrences, and the operand is a property of
# the NOTE rather than of the instrument -- Radio_ACE's instrument 8 alone
# carries six different operands, Lakers' instrument 11 seven. Baking one into
# the instrument would arpeggiate every note it plays, and every arpeggiated
# instrument but one also plays notes the player leaves straight (Radio_ACE
# instr 5: 8 armed against 263 straight). That is the shape of the Thundercats
# regression CLAUDE.md records. So it needs a per-note route, and
# `CMD_SETWAVEPTR` is the one Goattracker has.
#
# **THE COMMAND COLUMN IS FREE, MEASURED RATHER THAN ASSUMED.** A Goattracker
# row carries ONE command and `$82` already ships as CMD_PORTAUP/PORTADOWN on
# this engine. Over all 7742 events of the six files: 390 carry `$82`, 646 carry
# `$83`, and **not one carries both**. The only overlap in the family is
# `$83`+`$87` on 16 events, and `$87` is not emitted. Where a slide does claim
# the column the arpeggio is declined rather than displacing it -- the slide is
# measured and shipped, this is new.
# **AND THE `$C0`-`$FF` DURATION BYTE'S BIT `$20` IS A TIE FLAG -- READ OUT OF
# THE PLAYER AT v0.5.461, AND IT IS WHAT THE ATTACK SURPLUS IS MADE OF.**
# `wait = b & 0x1F` below keeps five bits of that byte and drops this one. The
# player keeps both, in Radio_ACE's own bytes (Lakers spells the same code at
# $1180 with its tables $28 higher; the other four are byte-identical here):
#
#     1174  29 40     AND #$40         ; $C0-$FF -> duration
#     1176  F0 15     BEQ $118D
#     1178  68        PLA
#     1179  9D 3D 1A  STA $1A3D,X      ; the WHOLE byte, per voice
#     117C  29 20     AND #$20
#     117E  9D 94 01  STA $0194,X      ; a DECOY -- nothing reads $0190-$0198
#     1181  BD 3D 1A  LDA $1A3D,X
#     1184  29 1F     AND #$1F         ; the wait, which is all we read
#     1186  9D 3A 1A  STA $1A3A,X
#
# and then, on the way to the note:
#
#     13D0  BD 3D 1A  LDA $1A3D,X      ; the saved byte...
#     13D3  9D 40 1A  STA $1A40,X      ; ...into the current-event cell
#     12A9  BD 40 1A  LDA $1A40,X      ; the NOTE path reads it
#     12AC  29 20     AND #$20
#     12C4  F0 03     BEQ $12C9        ; clear -> the note starts normally
#     12C6  4C B5 13  JMP $13B5        ; SET  -> the note-start block is SKIPPED
#
# $12C9-$13B4 is the block that writes the pulse pair, the ADSR and the gate
# and resets the tables. Skipping it is exactly Goattracker's
# `CMD_TONEPORTA` with a parameter of 0 -- "this row changes the pitch and
# does not attack", the tie block `_build_raw_pattern` already has for the
# classic engine and this grammar does not.
#
# **MEASURED, PER VOICE, FROM THE FRAMES RATHER THAN FROM A TIE COUNT** (the
# tie *metric* is pitch movement under a held note and does not conserve:
# attacks+ties was the wrong lead). Each of our attacks was matched against
# the original's at `-t 180` through the harness's own subtune, multiplier and
# startup-lag resolution, and classified by what the original does there:
#
#     file               voice  orig  ours   in a TIE row   on a slide   we miss
#     Radio_ACE            1     300   501       173             4          0
#     Go_Go_Dash           2     386   663       246            25          0
#     Lakers_vs_Celtics    2     235   300        62             3         10
#     Pacific_Coast        2     746   801        48             7          0
#     Lion_Heart           0     904   900        87             6         97
#
# The surplus is ONE VOICE per file and it is almost entirely tie rows; every
# other voice matches within a handful (Pacific_Coast voice 0 is 1480 against
# 1479, Go_Go_Dash voice 1 is 1188 against 1188 with ZERO tie rows). We miss
# none of the original's attacks on four of the five, so the surplus is
# additive rather than a re-phrasing.
#
# The flag's own census, over every pattern each table names: **Radio_ACE 324
# of 1611 notes (20.1%), Go_Go_Dash 262 of 1598, Lion_Heart 126 of 903,
# Pacific_Coast 56 of 1202, Lakers_vs_Celtics 43 of 619** -- and in all five
# the flagged-duration count equals the flagged-note count exactly, so a
# flagged byte governs one note rather than a run.
#
# EMITTED since v0.5.580 as `CMD_TONEPORTA 0` on the NEXT note (the flag of the
# duration byte before note N governs N+1; a rest consumes it; row 0 is never
# tied). Precedence on the shared command column: `$82` slide, then an armed
# `$83` arpeggio, then the tie. Corpus byte-hash under presets: the six ILV
# files move (the five above and Sun_Never_Shines), nothing else; at -t 60
# melody Go_Go_Dash .950 -> .999, Radio_ACE .945 -> .974, Sun_Never_Shines
# .884 -> .911, Lakers .887 -> .919, Lion_Heart .900 -> .929, Pacific_Coast
# .976 -> .983. See tests/test_ilv_tie.py.
ILV_ARP = 0x83
ILV_NOFILTER = 0x84            # see _build_raw_pattern_ilv's `skip_rows`
ILV_STARTCUT = 0x87            # `$87 nn mm`: the next note's start cutoff


class IlvArps(list):
    """The `arps` collector, plus what decides which notes feed it.

    A list of the distinct `(record, operand)` pairs, as before. `commands`
    says whether a `$83 nn` event arms the next note (`--arpeggio`);
    `defaults` is `{record: operand}` from record byte +10 (`--arpeggio-default`,
    see ilv_arp_default.py): a note with NO `$83` before it arpeggiates with
    its record's own operand, which the player copies into the same cell at
    every note start ($139F LDA #imm patched from +10 / STA $1A55,X). An
    explicit `$83 00` cancels the default, as it does in the player ($1A61 is
    set, so the +10 copy is skipped).
    """

    def __init__(self, commands: bool = True, defaults=None,
                 start_cutoff=None):
        super().__init__()
        self.commands = commands
        self.defaults = dict(defaults or {})
        # Records whose notes ALL start on a `$87 nn mm`
        # (`filters.ilv_start_cutoff_command_records`): the note's own row
        # carries the cutoff in its data byte (a marker; see the decoder).
        self.start_cutoff = frozenset(start_cutoff or ())

ILV_SLIDE = 0x82
ILV_TIE = 0x20                  # of a $C0-$FF duration byte; see above
ILV_NO_RESEED = 0x88            # no operand: $1A64 = 1, the note keeps its pulse
# A tied note that also carries a `$82` slide: tie on the row, slide on the
# hold rows (see _build_raw_pattern_ilv). False restores the slide-wins row.
TIE_UNDER_SLIDE = True
# A one-row note's gate-off never fires in the player, so the next note is a
# pitch change with no new gate edge (Lion_Heart f5149). False restores.
ONEROW_TIE = True
ILV_COMMAND_OPERANDS = {0x80: 1, ILV_SLIDE: 2, 0x83: 1, 0x84: 0,
                        0x86: 1, 0x87: 2, 0x88: 0, 0x89: 1}


def _build_raw_pattern_ilv(data: bytes, addr: int,
                           note_base: int = 0,
                           instr_base: int = 2,
                           span: Optional[List[int]] = None,
                           slides: bool = False,
                           steps: Optional[List[int]] = None,
                           arps: Optional[List[tuple]] = None,
                           tie: bool = False,
                           exits_tied: Optional[List[bool]] = None,
                           skip_rows: Optional[List[int]] = None,
                           free_rows: Optional[List[int]] = None,
                           ) -> Optional[List[int]]:
    """Flat event stream for one interleaved-engine pattern, or None.

    With `skip_rows` (a list the caller owns), the row of every note that
    follows a `$84` is appended: the player's `$11E7 LDA #$01 / STA $1A86`
    makes the note-start loader skip its filter-program load (`$1324 BNE
    $1389`), so a running sweep carries on through that note instead of
    restarting. See `goatwriter.ilv_filter_resume`.

    With `free_rows` given (a list the caller owns), it receives the row of
    every note whose pulse accumulator the player does NOT reseed from the
    record at the note start: an event carrying command `$88` (`$11DE`
    `STA $1A64`, which `$12C9 LDA $1A64 / BNE $12E8` skips the two
    `$D402/$D403` stores on), and, under `tie`, a note the previous
    duration byte tied (`$12C1 LDA $1AC3 / BEQ / JMP $13B5` skips the whole
    instrument load). The same meaning the classic decoder's `free_rows`
    carries for a bit-7 note, so `collect_pulse_phases` reads both alike.

    With `tie`, the duration byte's `ILV_TIE` bit becomes `CMD_TONEPORTA 0`
    on the next note (opt-in like every tie emitter:
    tests/test_hold_rows.py::test_no_note_row_is_tied_unless_tie_is_on).

    Returns None rather than guessing on an unrecognised `$80-$BF` byte: the
    player's own dispatch falls through `$11AE BNE $116C` with no INY there
    and would spin, so such a byte means the decode has lost the stream and a
    skip would invent music.

    With `slides`, command `$82` becomes a portamento -- see ILV_SLIDE for the
    routine it is read from. It is attached to the event that follows it and
    repeated on that event's hold rows, because the player clears the step at
    every fetch and a Goattracker command runs only on its own row; the two
    facts cancel, so no stop command is needed. Off by default like every
    other decoder's slide reading, and `presets.json`'s `always` block turns
    it on.

    With `arps` given (a list the caller owns), command `$83` becomes a
    `CMD_SETWAVEPTR` on the row of the note it arms -- see ILV_ARP. Each
    distinct `(record, operand)` pair is appended to `arps` and the emitted
    operand is its **1-based index in that list, not a wavetable row**: the
    row is not known until the table is laid out, so `goatwriter.build_sng`
    remaps it there. That is the same shape as `steps` and the speed table,
    one stage later. An index the layout could not place is cleared rather
    than left pointing at whatever happens to sit at that row.
    """
    if addr <= 1 or addr >= len(data):
        return None

    events: List[int] = []
    instrument = 0
    record: Optional[int] = None    # the raw record index, the key `arps` uses
    wait = 0
    i2 = 0
    pending: Optional[tuple] = None
    armed: Optional[int] = None     # a `$83` operand waiting for its note
    cutoff_at: Optional[int] = None  # a `$87` start cutoff waiting for its note
    start_cutoff = getattr(arps, 'start_cutoff', ())
    tieflag = False                 # the last duration byte's `ILV_TIE`
    nexttie = False                 # that flag, carried to the NEXT note
    nofilter = False                # a `$84` waiting for its event
    startcut: Optional[int] = None  # a `$87`'s high byte waiting for its event
    durtie = False                  # `nexttie` without the one-row tie
    noreseed = False                # a `$88` waiting for its note

    while True:
        if addr + i2 <= 1 or addr + i2 >= len(data):
            return None
        b = data[addr + i2]

        if b == ILV_END:
            events += [GT_END_PATTERN, 0x00, 0x00, 0x00]
            if span is not None:
                span.append(i2 + 1)
            if exits_tied is not None:
                # The player's no-attack flag is per voice and an `$81` is an
                # orderlist fetch, not an event, so the next pattern's first
                # note inherits it. See _apply_boundary_ties.
                exits_tied.append(nexttie and tie)
            return events

        if b >= 0xC0:                       # duration; emits no row
            # `& 0x1F` is the wait. Bit `ILV_TIE` of this same byte is the
            # player's no-attack flag; it is emitted as `CMD_TONEPORTA 0`
            # on the NEXT note -- see the block above and `nexttie` below.
            wait = b & 0x1F
            tieflag = bool(b & ILV_TIE)
            i2 += 1
            continue

        if b >= 0x80:                       # command
            n = ILV_COMMAND_OPERANDS.get(b)
            if n is None:
                return None
            if addr + i2 + n >= len(data):
                return None
            if b == 0x80:
                record = data[addr + i2 + 1]
                instrument = record + instr_base
            elif b == ILV_NOFILTER:
                nofilter = True
            elif b == ILV_STARTCUT:
                startcut = data[addr + i2 + 1]
                if start_cutoff:
                    # `ilv_start_cutoff`: the same `$87 nn mm`, read for the
                    # per-note command instead of `ilv_filter_resume`'s rows.
                    cutoff_at = startcut
            elif (b == ILV_ARP and arps is not None
                  and getattr(arps, 'commands', True)):
                # Armed for the note that FOLLOWS, and dropped if none does:
                # the player's own flag is cleared at the next note start.
                armed = data[addr + i2 + 1]
            elif b == ILV_NO_RESEED:
                noreseed = True
            elif b == ILV_SLIDE and slides:
                # First operand high, second low, and the pair is signed: the
                # player has one CLC/ADC and no direction test.
                step = (data[addr + i2 + 1] << 8) | data[addr + i2 + 2]
                if step >= 0x8000:
                    pending = (2, 0x10000 - step)   # CMD_PORTADOWN
                else:
                    pending = (1, step)             # CMD_PORTAUP
            i2 += 1 + n
            continue

        if b == ILV_REST:
            events += [GT_KEYOFF, 0x00, 0x00, 0x00]
        else:
            # Checked for the classic path's `_wrap_note`: NOT NEEDED HERE.
            # `$C0-$FF` is a duration and `$80-$BF` a command, both dispatched
            # above, so `b` is `$00-$7F` on this line and the 8-bit ASL wrap
            # is the identity on it. The clamp is a range limit for `$5D-$7F`.
            note = max(0, min(b, ILV_MAX_NOTE) + note_base) + 0x60
            events += [note, instrument, 0x00, 0x00]
        row = len(events) - 4
        if nofilter and b != ILV_REST and skip_rows is not None:
            skip_rows.append(row // 4)
        elif startcut is not None and b != ILV_REST and skip_rows is not None:
            # `(row, high byte)`: a `$87` note still loads its record's
            # program but starts it at this cutoff (`$1335 LDA $1A63`).
            skip_rows.append((row // 4, startcut))
        # The player clears the flag at every event fetch (`$1152`), a rest
        # included: it belongs to the one event that follows it.
        nofilter = False
        startcut = None
        if free_rows is not None and b != ILV_REST and (
                noreseed or (tie and durtie)):
            free_rows.append(row // 4)
        operand = armed
        if (operand is None and arps is not None and record is not None
                and b != ILV_REST):
            # No `$83` this event: the player copies the record's +10 byte
            # into the arpeggio cell at the note start (ilv_arp_default).
            operand = getattr(arps, 'defaults', {}).get(record)
        cmd = _digi_command(pending, steps) if pending is not None else None
        # Precedence on the one command column: the `$82` slide first, then
        # the `$83` arpeggio when it is on and armed, then the tie. Measured
        # both ways at -t 60: only Lion_Heart differs (presets turn
        # `arpeggio` on there alone), melody .930 tie-first vs .929
        # arpeggio-first; tie-first dropped 3 shipped arpeggio rows there and
        # in Sun_Never_Shines, so the shipped option is not displaced. The
        # tie is carried one note: the flag of the duration byte before note
        # N governs note N+1, and a rest consumes it without a row to put it
        # on. A tie never reaches row 0 of a pattern: `nexttie` starts False.
        tie_cmd = None
        hold_cmd = cmd              # what the hold rows repeat
        if (tie and nexttie and b != ILV_REST
                and not (armed and arps is not None and record is not None)):
            if cmd is None:
                tie_cmd = cmd = (CMD_TONEPORTA, 0)
            elif TIE_UNDER_SLIDE and wait > 0:
                # A tied note under a `$82` slide: the note row carries the
                # tie (a slide there re-strikes a note the player does not)
                # and its hold rows carry the slide. A one-row note has no
                # hold row, so there the slide keeps the row.
                tie_cmd = cmd = (CMD_TONEPORTA, 0)
        nexttie = tieflag or (ONEROW_TIE and wait == 0 and b != ILV_REST)
        durtie = tieflag
        noreseed = False
        tieflag = False
        if cmd is not None:
            events[-2], events[-1] = cmd
        elif (operand and arps is not None and record is not None
              and b != ILV_REST):
            # One-shot: it points the wavetable at the arpeggio block, and the
            # block loops for as long as the note is held, exactly as the
            # player's counter does. So it belongs on the note's own row and
            # NOT on its hold rows -- the opposite of the continuous `$82`
            # immediately above, which has to be repeated on every one.
            key = (record, operand)
            if key not in arps:
                arps.append(key)
            events[row + 2] = CMD_SETWAVEPTR
            events[row + 3] = arps.index(key) + 1
        if (cutoff_at and b != ILV_REST and record in start_cutoff
                and not events[row + 2]):
            # A MARKER, not a command: the cutoff rides in the DATA byte of a
            # row whose command is still 0, so every pass that fills a free
            # command column (the routing's `B`, the tie, the tempo) sees the
            # column as free and, writing both bytes, displaces it.
            # `goatwriter.filters.finalize_start_cutoffs` turns what is left
            # into `CMD_SETFILTERCUTOFF` as the last act of `build_sng`.
            # Lowest precedence also against the slide, the arpeggio and the
            # tie, which hold the column here. One-shot: no hold row.
            events[row + 3] = cutoff_at
        cutoff_at = None            # the player clears `$1A63` per event
        armed = None
        for _ in range(wait):
            events += [GT_NO_NOTE, 0x00, 0x00, 0x00]
            if hold_cmd is not None:
                # Continuous, so it is repeated rather than held: gplay.c
                # executes a command on the row it appears on and nowhere
                # else. The player's own step lasts exactly this event.
                # The tie is one-shot (ONE_SHOT_COMMANDS) and is not.
                events[-2], events[-1] = hold_cmd
        pending = None
        i2 += 1


def _build_raw_pattern_cmdtable(data: bytes, addr: int, durations: int,
                                operands, instr_cmd: int,
                                frames_per_row: int = 1,
                                collect: Optional[Set[int]] = None,
                                note_base: int = 0,
                                slides: bool = False,
                                slide_cmd: int = -1,
                                slide_mask: int = 0x3F,
                                steps: Optional[List[int]] = None,
                                instr_base: int = 2,
                                arps: Optional[List[tuple]] = None,
                                chords: Optional[Dict[int, tuple]] = None,
                                top_rows: Optional[Dict[int, int]] = None,
                                rest_keyoff: bool = False,
                                tie: bool = False,
                                exits_tied: Optional[List[bool]] = None,
                                ) -> Optional[List[int]]:
    """Flat event stream for one command-table pattern, or None if unusable.

    With `rest_keyoff`, the first row of a rest event (bit 6) after a note
    that releases is a `GT_KEYOFF`. Hollywood or Bust `$0599 LDA $0974,X /
    BMI / LDA $0971,X / CMP #$02 / ... AND #$FE / STA $D404`: EVERY event
    clears the gate when its duration counter reaches 2, unless it is a note
    whose bit 7 (legato) is set -- so a note followed by a rest releases two
    frames before the REST begins, and the rows holding the rest must not
    hold the gate. Until then a rest was a plain hold: the gate rode to the
    next note's hard restart (12 notes of 3251 on voice 1 of subtune 2, the
    original `o14>u2 s+12` runs, all of the song's gate misses).

    With `tie`, a note that follows a legato one with no rest between is a
    `CMD_TONEPORTA` 0 row: the gate-off is skipped for the whole of the note
    whose bit 7 is set (Chicken Song `$1182 LDA $1593,X / BMI`), so the next
    fetch writes the record's waveform over a gate that is still open and
    strikes nothing. A rest's own fetch rewrites `$1593,X` without the bit, so
    the gate closes at ITS end and the note after it does attack.

    With `arps` and `chords` (`{event ordinal: (offsets, voice, record, intro, frames)}`,
    from `cmd_chord.chord_note_cycles` via `det.cmd_chord_notes`), a chorded
    note is written at the pitch the original sounds on its fetch frame and
    carries a `CMD_SETWAVEPTR` naming a `(record, ChordArp)` pair -- the
    interleaved `$83` route, resolved by `goatwriter.build_sng`. See
    h2g/cmd_chord.py for the player code. A row whose command column a slide
    already holds keeps the slide and plays the note plain.

    With `collect` given, the durations the pattern uses are added to it and
    the returned stream is ignored -- that pre-pass is how frames_per_row is
    derived (see cmdtable_frames_per_row).

    With `slides` and a `slide_cmd` from detection, that command becomes a
    portamento: its first operand is the step's low half, its second carries
    the high half under `slide_mask` and the direction in bit 7. Its third
    operand is a per-voice onset delay in frames, which Goattracker has no way
    to express and which is therefore read and dropped -- the one
    approximation here. See detect.CMDTABLE_SLIDE_SHAPE.
    """
    if addr <= 1 or addr >= len(data):
        return None

    events: List[int] = []
    instrument = 0
    record: Optional[int] = None
    pending: Optional[tuple] = None
    ordinal = 0                 # events in fetch order, cmd_chord's key
    legato = False              # the last note's bit 7: no release at its end
    pending_tie = False         # ... and no rest has come between

    for _ in range(20000):
        if addr <= 1 or addr >= len(data):
            return None
        b = data[addr]
        if b == GT_END_PATTERN:
            # Only reachable on a malformed pattern -- a well-formed one ends
            # at the peek below -- but ending here beats reading $FF as
            # command $F, which indexes past a jump table of six entries.
            events += [GT_END_PATTERN, 0x00, 0x00, 0x00]
            break

        if b & 0x80:
            c = b & 0x0F
            if c >= len(operands):
                return None
            if addr + operands[c] >= len(data):
                return None
            if c == instr_cmd:
                # +2 for the same reason every other decoder here adds it:
                # Goattracker instrument 1 is the empty "Clear Voice" slot.
                instrument = data[addr + 1] + instr_base
                record = data[addr + 1]
            elif c == slide_cmd and slides and operands[c] >= 2:
                lo, d2 = data[addr + 1], data[addr + 2]
                step = ((d2 & slide_mask) << 8) | lo
                # `LDA dir,X / BPL up`: bit 7 clear adds, set subtracts.
                pending = ((2 if d2 & 0x80 else 1), step)
            addr += 1 + operands[c]
            continue

        di = durations + (b & 0x1F)
        if not 0 <= di < len(data):
            return None
        frames = data[di]
        if frames < 1:
            return None
        if collect is not None:
            collect.add(frames)
        rows = max(1, frames // frames_per_row)
        chord = (chords or {}).get(ordinal) if arps is not None else None
        ordinal += 1
        if b & 0x40:
            events += [GT_KEYOFF if rest_keyoff and not legato
                       else GT_NO_NOTE, 0x00, 0x00, 0x00]
            addr += 1
            tied, pending_tie = False, False
        else:
            if addr + 1 >= len(data):
                return None
            legato = bool(data[addr + 1] & 0x80)
            tied, pending_tie = tie and pending_tie, legato
            # Checked for the classic path's `_wrap_note`: ALREADY APPLIED,
            # in the mask spelling. This player's bit 7 is a legato flag it
            # strips with `AND #$7F` before the lookup (the grammar block
            # above), and `b & 0x7F == ((b << 1) & 0xFF) >> 1` for every
            # byte, so the wrap and the mask are one number here.
            raw = data[addr + 1] & 0x7F
            arp = None
            if chord is not None and pending is None:
                cycle, _voice, held, intro, intro_frames = chord
                # The record the voice holds: this pattern's, or the one the
                # walk saw an earlier pattern leave (`instr 00` keeps it).
                owner = record if record is not None else held
                lifted = raw + cycle[0]
                if owner is not None and 0 <= lifted <= CMDTABLE_MAX_NOTE:
                    arp = chord_arp(cycle, intro, intro_frames)
                    if arp is not None and ((owner, arp) not in arps
                                            and len(arps) >= 0xFF):
                        arp = None      # the operand is one byte
                    if arp is not None:
                        raw = lifted
            # Entries 93-95 are real in the player's table and the note
            # column stops at 92: `top_rows` records by how many, exactly as
            # the classic decoder does, and `past_table_wave` plays the
            # difference from the wavetable. Hollywood_or_Bust's snare
            # (record 10) plays A-7, `$5D`, which the clamp sounded as G#7.
            if (top_rows is not None and arp is None
                    and CMDTABLE_MAX_NOTE < raw <= 0x5F
                    and raw + note_base < 96):
                top_rows[len(events) // 4] = raw - CMDTABLE_MAX_NOTE
            note = max(0, min(raw, CMDTABLE_MAX_NOTE) + note_base) + 0x60
            events += [note, instrument, 0x00, 0x00]
            addr += 2
            if arp is not None:
                key = (owner, arp)
                if key not in arps:
                    arps.append(key)
                events[-2], events[-1] = CMD_SETWAVEPTR, arps.index(key) + 1
        if pending is not None:
            events[-2], events[-1] = _digi_command(pending, steps)
            pending = None
        elif tied and events[-2] == 0:
            events[-2], events[-1] = CMD_TONEPORTA, 0x00
        events += [GT_NO_NOTE, 0x00, 0x00, 0x00] * (rows - 1)

        if addr < len(data) and data[addr] == GT_END_PATTERN:
            if exits_tied is not None:
                exits_tied.append(tie and pending_tie)
            events += [GT_END_PATTERN, 0x00, 0x00, 0x00]
            break
    else:
        return None

    return events


def cmdtable_transposes(sid: SidFile, det: Detection,
                        log=None) -> Dict[int, Tuple[int, int]]:
    """Per pattern, the `$85 nn` transpose it assigns: {pattern: (entry, exit)}.

    `entry` is the value in effect for the pattern's first NOTE -- the last
    transpose command before it, or None when the pattern sounds its first
    note under whatever the voice carried in. `exit` is the value the pattern
    leaves in the cell, or None when it never writes it. Both are signed
    semitones (an 8-bit add in the player; Hollywood's $F4 is -12).

    Only patterns that use the command appear. A command AFTER the first
    note cannot be an orderlist transpose -- Goattracker applies one to the
    whole pattern -- so such a pattern is logged: its notes after the
    command are emitted under the entry value, and its exit value is still
    carried to the patterns after it. No corpus file has one (Chicken Song's
    pattern 31 puts the command after a single REST, which is not a note),
    so the log line is the census of a case this reader cannot express.
    """
    out: Dict[int, Tuple[int, int]] = {}
    if det.pattern_dialect != "cmdtable" or det.cmd_transpose < 0:
        return out
    data = sid.data
    operands = det.cmd_operands
    mid: List[int] = []
    for p in range(det.pattern_used + 1):
        if max(det.pattern_lo, det.pattern_hi) + p >= len(data):
            break
        addr = sid.to_offset(data[det.pattern_lo + p] | data[det.pattern_hi + p] << 8)
        if addr <= 1 or addr >= len(data):
            continue
        entry = exit_ = None
        notes = 0
        for _ in range(20000):
            if addr >= len(data):
                break
            b = data[addr]
            if b == GT_END_PATTERN:
                break
            if b & 0x80:
                c = b & 0x0F
                if c >= len(operands) or addr + operands[c] >= len(data):
                    break
                if c == det.cmd_transpose:
                    v = data[addr + 1]
                    v = v - 0x100 if v >= 0x80 else v
                    exit_ = v
                    if notes == 0:
                        entry = v
                    elif p not in mid:
                        mid.append(p)
                addr += 1 + operands[c]
                continue
            if b & 0x40:
                addr += 1           # a hold or rest: no note sounds
            else:
                notes += 1
                addr += 2
            if addr < len(data) and data[addr] == GT_END_PATTERN:
                break
        if exit_ is not None:
            out[p] = (entry, exit_)
    if log and out:
        log(f"Pattern transposes......: {len(out)} pattern(s) assign one ("
            + ", ".join(f"${p:X}:{v[1]:+d}" for p, v in sorted(out.items()))
            + ")")
    if log and mid:
        log(f"*** {len(mid)} PATTERN(S) TRANSPOSE AFTER THEIR FIRST NOTE, "
            "WHICH AN ORDERLIST TRANSPOSE CANNOT SAY -- NOTES AFTER IT ARE "
            "EMITTED UNDER THE ENTRY VALUE: "
            + ", ".join(f"${p:X}" for p in mid) + " ***")
    return out


def cmdtable_frames_per_row(sid: SidFile, det: Detection,
                            used: Optional[Set[int]] = None) -> int:
    """How many player calls one Goattracker row should last, for this tune.

    Every other dialect measures an event in frames and emits one row per
    frame, so a row is a frame. This engine measures events in a *duration
    table* whose entries are 6 12 24 36 72 48 96 18 (Chicken Song) and
    3 6 12 18 36 24 48 (Hollywood or Bust) -- so its shortest note is already
    three or six frames long, and one row per frame would make the tune three
    to six times longer than the .sng needs to be.

    That is not merely wasteful: Goattracker's fastest *steady* row is three
    calls (gplay.c:325 -- 0 and 1 are funktempo, not a rate), so a one-row-
    per-frame stream cannot play at one frame per row and the tune comes out
    three times too slow. Dividing the durations by their common factor and
    handing that factor to CMD_SETTEMPO plays them at exactly the right rate.
    Chicken Song's melody similarity goes from 47% to 98% on this alone.

    Only the durations the tune actually uses are divided: the table's length
    is not recorded anywhere, and reading past its end picks up the frequency
    table that follows it, whose bytes would destroy the common factor.
    Returns 1 when no usable factor exists, which leaves the old behaviour.
    """
    if det.pattern_dialect != "cmdtable":
        return 1
    data = sid.data
    seen: Set[int] = set()
    for i in range(det.pattern_used + 1):
        if used is not None and i not in used:
            continue
        lo_i, hi_i = det.pattern_lo + i, det.pattern_hi + i
        if min(lo_i, hi_i) < 0 or max(lo_i, hi_i) >= len(data):
            continue
        _build_raw_pattern_cmdtable(
            data, sid.to_offset(data[hi_i] * 256 + data[lo_i]),
            det.duration_table, det.cmd_operands, det.cmd_instrument,
            collect=seen)
    factor = 0
    for v in seen:
        factor = gcd(factor, v)
    # Goattracker reads a tempo under 2 as funktempo rather than a rate, and
    # CMD_SETTEMPO's value is 7 bits.
    return factor if 2 <= factor <= 0x7F else 1


def decode_entry(sid: SidFile, det: Detection, i: int,
                 slides: bool = False,
                 status_bit6: bool = False,
                 steps: Optional[List[int]] = None,
                 rest_instrument: bool = False,
                 instr_base: int = 2, tie: bool = False,
                 rest_keyoff: bool = False,
                 rest_wave: bool = False,
                 rest_envelope: bool = False,
                 rest_ring: bool = False,
                 exits_tied: Optional[List[bool]] = None,
                 arps: Optional[List[tuple]] = None,
                 transpose_exit: Optional[List[tuple]] = None,
                 free_rows: Optional[List[int]] = None,
                 event_log: Optional[List[tuple]] = None,
                 wave_notes: Optional[Dict[int, int]] = None,
                 event_rows: Optional[List[int]] = None,
                 top_rows: Optional[Dict[int, int]] = None,
                 record_exit: Optional[List[tuple]] = None,
                 entry_record: Optional[int] = None,
                 event_span: Optional[List[tuple]] = None,
                 skip_rows: Optional[List[int]] = None
                 ) -> Optional[List[int]]:
    """Decoded event stream for pattern-table entry `i`, or None if unusable.

    The dialect dispatch convert_patterns performs (as phantom_patterns did
    until v0.5.511), in one place, so a caller that needs a pattern's *contents* (rather than
    its place in the output) reads it under exactly the grammar the
    conversion will use. tracks.fold_transposes is such a caller: it has to
    know a pattern's highest note before deciding whether an octave can be
    folded into it, and reading that under a different grammar would answer a
    question about a file that is not being converted.

    `free_rows` is _build_raw_pattern's out-parameter of that name -- the
    rows whose note byte carried bit 7 under `note_flag`. Classic grammar
    only: the digi, ilv and cmdtable decoders read no such bit, so on those
    dialects the list stays empty and every note reseeds.

    `transpose_exit` is _build_raw_pattern's out-parameter of that name, for
    tracks.instrument_transposes -- the one caller that walks the orderlists
    to learn what `det.instr_entry_transposes` should say. The classic
    grammar is the only one with the mechanism, and the only one that fills
    the list.

    `event_span` is _build_raw_pattern's out-parameter of that name: per
    event, `(index of its note byte in the pattern data or None, index one
    past its last byte)` -- the value the player's per-voice read pointer
    holds at the note fetch and after the event. Classic grammar only.

    `event_rows` is _build_raw_pattern's out-parameter of that name, every
    event's first row. Classic grammar only, like `free_rows`; on the other
    dialects the list stays EMPTY, which does not mean "no event starts" --
    `convert_patterns` records such an entry as unknown (None).

    `skip_rows` is `_build_raw_pattern_ilv`'s out-parameter of that name, the
    rows of the notes a `$84` precedes. The interleaved dialect only.
    """
    data = sid.data
    step = i * det.table_stride
    lo_i, hi_i = det.pattern_lo + step, det.pattern_hi + step
    if min(lo_i, hi_i) < 0 or max(lo_i, hi_i) >= len(data):
        return None
    addr = sid.to_offset(data[hi_i] * 256 + data[lo_i])
    if det.pattern_dialect == "digi":
        return _build_raw_pattern_digi(data, addr, det.note_base,
                                       slides=slides, steps=steps,
                                       instr_base=instr_base,
                                       tie=tie and digi_tie_family(data),
                                       exits_tied=exits_tied)
    if det.pattern_dialect == "ilv":
        return _build_raw_pattern_ilv(data, addr, note_base=det.note_base,
                                      instr_base=instr_base,
                                      slides=slides, steps=steps, arps=arps,
                                      tie=tie, exits_tied=exits_tied,
                                      skip_rows=skip_rows,
                                      free_rows=free_rows)
    if det.pattern_dialect == "cmdtable":
        return _build_raw_pattern_cmdtable(
            data, addr, det.duration_table, det.cmd_operands,
            det.cmd_instrument, det.frames_per_row,
            note_base=det.note_base, slides=slides,
            slide_cmd=det.cmd_slide, slide_mask=det.cmd_slide_mask or 0x3F,
            steps=steps, instr_base=instr_base,
            arps=arps, chords=det.cmd_chord_notes.get(i),
            top_rows=top_rows, rest_keyoff=rest_keyoff,
            tie=tie, exits_tied=exits_tied)
    return _build_raw_pattern(data, addr, slides and det.slide_operand,
                              det.note_flag, status_bit6 and det.status_bit6,
                              status_continue=(status_bit6 and det.status_bit6
                                               and det.status_continue),
                              instr_mask=_instrument_mask(det.instr_stride),
                              rest_instrument=rest_instrument,
                              rest_keyoff=rest_keyoff,
                              rest_wave=rest_wave,
                              rest_envelope=rest_envelope, rest_ring=rest_ring,
                              rest_wave_exempt=det.rest_wave_exempt,
                              rest_entry_record=(entry_record if entry_record is not None
                                                 else det.rest_entry_records.get(i)),
                              record_exit=record_exit,
                              instr_base=instr_base,
                              note_base=det.note_base,
                              slide_high_first=det.slide_high_first,
                              steps=steps, tie=tie,
                              gate_hold=tie and det.gate_hold,
                              exits_tied=exits_tied,
                              rest_notes=past_table_rests(sid, det),
                              const_notes={**past_table_notes(sid, det),
                                           **sfx_dormant_notes(sid, det),
                                           **player_cell_notes(sid, det)},
                              instr_transpose=(
                                  instr_transpose_table(data, det)
                                  if det.instr_transpose >= 0 else None),
                              entry_transpose=det.instr_entry_transposes.get(i, 0),
                              transpose_exit=transpose_exit,
                              free_rows=free_rows,
                              event_log=event_log,
                              wave_notes=wave_notes,
                              event_rows=event_rows,
                              gate_clear_records=(record_gate_clear(sid, det)
                                                  if tie else frozenset()),
                              legato_bit7=det.counter_fall is not None,
                              top_rows=top_rows,
                              event_span=event_span,
                              wave_depth=_note_wave_depth(
                                  sid, det, i, wave_notes),
                              stored_steps=getattr(det, "stored_wave_steps",
                                                   False))


def _note_wave_depth(sid: SidFile, det: Detection, i: int,
                     wave_notes: Optional[Dict[int, int]]
                     ) -> Optional[Dict[int, int]]:
    """`det.stored_wave_depth[i]`, with a waveform-state copy that sounds
    another pitch than the one the depth was sized on (the pattern-wide
    majority) re-sized against ITS note's interval, plus
    `stored_wave.COPY_DEPTH_EXTRA` quarter-octaves (measured, see there).
    Under the `wobble_copy_depth` option; off, the entry's dict as before."""
    if not wave_notes:
        return None
    depth = (getattr(det, "stored_wave_depth", None) or {}).get(i)
    if not depth or not getattr(det, "wobble_copy_depth", False):
        return depth
    from .stored_wave import COPY_DEPTH_EXTRA, MAX_DEPTH_QUARTERS, depth_quarters
    means = getattr(det, "stored_wave_mean", None) or {}
    sized = (getattr(det, "stored_wave_sized", None) or {}).get(i, {})
    out = {}
    for o, q in depth.items():
        d = wave_notes.get(o)
        mean = means.get((i, o, d)) if d is not None else None
        if mean is not None and d != sized.get(o):
            own = depth_quarters(sid, det, d, mean)
            if own:
                q = min(own + COPY_DEPTH_EXTRA, MAX_DEPTH_QUARTERS)
        out[o] = q
    return out


def record_gate_clear(sid: SidFile, det: Detection) -> frozenset:
    """The instrument records whose waveform byte (+2) has the gate bit clear.

    Every record an operand can name (`_instrument_mask`), read where the
    player reads it, `instr_start + record * instr_stride + 2`: the fetch
    ANDs that byte into `$D404` whatever the table's real length, so a
    record past `instr_used` is what the player writes too. A record with no
    waveform selected (`& $F0` zero) is left out -- `$00`/`$08` is the
    silencing/testbit family's business (`rest_wave`), not a gate edge this
    rule should read. See `_build_raw_pattern`'s `gate_clear_records`.

    Empty unless the player's fetch is the block the rule rests on:
    `goatwriter.note_passes.classic_tie_restart_family` reads `LDA wave,X /
    AND mask / STA $D404,Y` behind a per-fetch `LDA #$FF / STA mask`, with
    no `AND #$20` between the status fetch and the store -- the waveform is
    written on every non-rest event, tied or not. A legato-marker player
    (`note_flag`) or any other block keeps every tie.
    """
    from .goatwriter.note_passes import classic_tie_restart_family
    data = sid.data
    if det.instr_start < 0 or classic_tie_restart_family(sid, det) is None:
        return frozenset()
    out = set()
    for rec in range(_instrument_mask(det.instr_stride) + 1):
        at = det.instr_start + rec * det.instr_stride + 2
        if at >= len(data):
            break
        wave = data[at]
        if wave & 0xF0 and not wave & 0x01:
            out.add(rec)
    return frozenset(out)


def pattern_top_note(events: List[int]) -> int:
    """Highest pitch in an event stream, or 0 if it sounds no note."""
    return max((events[k] for k in range(0, len(events), 4)
                if GT_FIRSTNOTE <= events[k] <= GT_LASTNOTE), default=0)


def lower_exempt_notes(events: List[int], exempt: frozenset, instr_base: int,
                       transpose: int) -> List[int]:
    """Copy of an event stream with the pitches of `exempt` records' notes
    lowered by `transpose`, which the orderlist then adds back. A note the
    shift would push out of the note range stays where it was."""
    out = list(events)
    for k in range(0, len(out) - 3, 4):
        if (GT_FIRSTNOTE <= out[k] <= GT_LASTNOTE
                and out[k + 1] - instr_base in exempt
                and GT_FIRSTNOTE <= out[k] - transpose <= GT_LASTNOTE):
            out[k] -= transpose
    return out


def shift_notes(events: List[int], semitones: int) -> List[int]:
    """Copy of an event stream with every pitch raised, markers untouched.

    Only the note column moves, and only where it holds a pitch: $BD (hold),
    $BE (key off) and $FF (end of pattern) are not notes and shifting them
    would turn one into another.
    """
    out = list(events)
    for k in range(0, len(out), 4):
        if GT_FIRSTNOTE <= out[k] <= GT_LASTNOTE:
            out[k] += semitones
    return out


def _slice_pattern(events: List[int], max_len: int = GT_MAX_PATTERN_LEN,
                   terminate: bool = False) -> List[List[int]]:
    """Chunk a flat event stream into <=max_len pieces.

    The VB original emitted a trailing empty slice when len(events) is an
    exact multiple of max_len, an extra zero-length pattern referenced by the
    track. It is NOT emitted here (see the comment at the tail): the packed
    player cannot play a pattern with no row.

    Only the *final* slice inherits the stream's ENDPATT row; non-final slices
    are max_len bytes of pure data. Goattracker does not trust the stored
    length -- countpatternlengths() (gsong.c) rescans for ENDPATT -- so an
    unterminated pattern's length is whatever clearpattern() left behind, which
    is ENDPATT only from row `defaultpatternlength` (64 by default) onward.
    Slicing at 94 therefore works by luck: 94 > 64. Raise the loader's default
    pattern length above the slice length and every sliced pattern silently
    grows trailing rows.

    `terminate=True` appends an explicit ENDPATT row to any slice lacking one,
    which is what Goattracker itself writes (savesong stores pattlen+1 rows,
    gsong.c:116) and makes the output self-describing. It is opt-in because it
    changes the bytes, and the byte-exact Commando fixture encodes the
    original tool's unterminated output.

    The "94 > 64" luck above runs out at `max_rows == GT_MAX_ROWS`: a real,
    unterminated slice that is exactly GT_MAX_ROWS (128) rows fills
    Goattracker's own pattern buffer to its declared capacity, leaving no
    row behind it for clearpattern()'s pre-fill to have survived on -- the
    rescan runs straight past the buffer into whatever memory follows,
    which on real hardware/VICE is several seconds of near-silence before it
    happens to find a byte that reads as ENDPATT (H2G-CONVERSION-METHOD.md
    §7.rr). Only reachable when `terminate` is false, since a terminated
    128-row slice gets its marker as row 129 -- still inside the buffer
    (MAX_PATTROWS*4+4 bytes, see the .sng layout section of the method doc).
    Shaving one row off keeps every *other* max_rows value's chunking
    unchanged: 127 was already safe by the same "row behind it" logic this
    docstring describes for 94.
    """
    if not terminate and max_len == GT_MAX_ROWS * 4:
        max_len -= 4
    slices = []
    pos = 0
    n = len(events)
    while n - pos >= max_len:
        slices.append(events[pos:pos + max_len])
        pos += max_len
    # A stream of exactly `max_len` rows plus its ENDPATT row leaves the ENDPATT
    # ALONE as the tail: a pattern of no musical row. The VB original wrote it
    # and referenced it from the track, and gplay.c skips it in no time, but
    # the PACKED player has no zero-row pattern: it reads the END byte ($00) as
    # an instrument change to instrument 0 (player.s `mt_getnewnote` tests
    # `FX` before it ever tests END, which it only peeks for AFTER a row) and
    # plays the bytes that follow as rows. Bangkok_Knights voice 0, pattern
    # $16 from 278.9 s: instrument 0 loads `mt_inswaveptr-1`, the byte before
    # the table, as its wavetable pointer and the voice plays drum-table
    # garbage to the end of the tune. The full slice before it ends where the
    # loader's own pre-filled ENDPATT is (the same rule every non-final slice
    # already rests on), so the lone tail adds nothing but the fault.
    tail = events[pos:n]
    if slices and tail == GT_END_ROW:
        tail = []
    if tail or not slices:
        slices.append(tail)
    if terminate:
        # A row is 4 bytes; s[-4] is the last row's note column. ENDPATT only
        # ever occurs as the stream's final row, so a non-final slice never
        # already ends with one -- the check just avoids doubling it up.
        slices = [s if (len(s) >= 4 and s[-4] == GT_END_PATTERN) else s + GT_END_ROW
                  for s in slices]
    return slices


def pattern_references(tracks: List[List[int]],
                       floor: int = GT_COMMAND_FLOOR) -> List[int]:
    """Every pattern number the orderlists name, in order, with repeats.

    Walks the orderlists exactly as reindex_tracks does: $FF (LOOPSONG) is
    followed by a restart *position*, which is a small number but not a pattern
    reference, and $D0-$FE are repeat/transpose commands with no operand.

    Occurrences rather than distinct values, because callers weighing how much
    of a track is nonsense need to count how often a bad reference is played,
    not how many different ones exist.

    `floor` is the lowest byte to treat as a command. It defaults to
    Goattracker's own $D0, which is right for a track that has already been
    reindexed; pass command_floor(version) for one that has not.
    """
    refs: List[int] = []
    for track in tracks:
        expect_operand = False
        for b in track:
            if expect_operand:
                expect_operand = False
            elif b == GT_ORDER_RESTART:
                expect_operand = True
            elif b < floor:
                refs.append(b)
    return refs


def referenced_patterns(tracks: List[List[int]],
                        floor: int = GT_COMMAND_FLOOR) -> Set[int]:
    """Distinct raw Hubbard pattern numbers that some track actually plays.

    det.pattern_used is inferred from the gap between the pattern LO and HI
    tables, so it counts every entry the table has room for -- not every entry
    the song plays. Several tunes carry large unplayed remainders (Dragon's
    Lair II references 71 of the 202 patterns it emits).
    """
    return set(pattern_references(tracks, floor))


def drop_unplayed_patterns(tracks: List[List[int]],
                           patterns: List[List[int]]
                           ) -> Tuple[List[List[int]], List[List[int]], List[int]]:
    """`(tracks, patterns, dropped)` with every pattern no finished orderlist
    names removed and the rest renumbered in order; `dropped` is the removed
    indices, ascending. Neither argument is touched: a caller that kept a
    reference (the triangle walk's own arguments, a test's capture) keeps
    the table the side tables it was handed are keyed to.

    `convert_patterns`' `used=` prune runs on the RAW orderlists, before the
    passes that rewrite them. Those passes (`reindex_tracks`' tempo, fraction
    and tie copies, `apply_pulse_phase`, `apply_initial_instruments`) repoint
    a position at a COPY appended past the table, so a source whose every
    position moved is left in the table unplayed, still costing a pattern
    number toward MAX_PATTERNS -- C64ME reached `build_sng` with 10 such.
    So the question is asked again, of the finished orderlists, and only
    where the caller asked for `prune`.

    **Why a new list and not an in-place edit.** The first attempt renumbered
    in place and failed 11 tests, none of them on the output: the walks
    (`collect_pulse_phases`, `inherit_event_rows`) run BEFORE this and were
    handed `event_rows` keyed by the OLD numbers, and a test that holds the
    table it passed the walk and the orderlists it snapshotted read them
    renumbered under it. Every per-pattern side table that is keyed by
    index -- `TrackIndex.event_rows`, `free_rows`, `exits_tied` -- is dead
    by here (nothing after this reads it); the one that survives into
    `build_sng` is `PatternList.note_bit7` / `decoded`, and it is rekeyed.

    Those dropped patterns that were DECODED ones are kept as
    `PatternList.ghosts` (note column, rows): `goatwriter.note_bit7_rows`
    attributes a pass's copy by matching its note column against the decoded
    patterns, and without them a copy of a dropped one lands on the one
    pattern left sharing its notes -- measured at 6e467ff on Thanatos,
    Star_Paws and Knucklebusters, where it turned restarted notes into ties.
    **Nothing is dropped if an orderlist names an index the table does not
    hold**: renumbering would make a dangling reference land on a real
    pattern, and no corpus file has one.
    """
    n = len(patterns)
    refs = set(pattern_references(tracks))
    if not refs or max(refs) >= n:
        return tracks, patterns, []
    drop = [i for i in range(n) if i not in refs]
    if not drop:
        return tracks, patterns, []
    remap: Dict[int, int] = {}
    for i in range(n):
        if i in refs:
            remap[i] = len(remap)
    out_tracks: List[List[int]] = []
    for track in tracks:
        new = list(track)
        expect_operand = False
        for at, b in enumerate(new):
            if expect_operand:
                expect_operand = False
            elif b == GT_ORDER_RESTART:
                expect_operand = True
            elif b < GT_COMMAND_FLOOR:
                new[at] = remap[b]
        out_tracks.append(new)
    kept = [patterns[i] for i in range(n) if i in refs]
    kept = _carry_filter_skip(patterns, kept, remap, drop)
    bit7 = getattr(patterns, "note_bit7", None)
    decoded = getattr(patterns, "decoded", None)
    if bit7 is None or decoded is None:
        return out_tracks, kept, drop
    out = PatternList(kept, {remap[i]: f for i, f in bit7.items()
                             if i in remap})
    out = _carry_filter_skip(patterns, out, remap, drop)
    out.decoded = sum(1 for i in remap if i < decoded)
    # A dropped DECODED pattern was a candidate in `note_bit7_rows`' match by
    # note column, so it is remembered there rather than letting its absence
    # attribute a copy to the one pattern left.
    out.ghosts = tuple(getattr(patterns, "ghosts", ())) + tuple(
        (tuple(patterns[i][4 * r] for r in range(len(patterns[i]) // 4)),
         bit7.get(i))
        for i in drop if i < decoded)
    return out_tracks, out, drop


def _carry_filter_skip(old: List[List[int]], new: List[List[int]],
                       remap: Dict[int, int], drop: List[int]):
    """`new`, the table `drop_unplayed_patterns` kept, with `old`'s
    `filter_skip` carried over: rekeyed, and the decoded patterns dropped
    left behind as `(note column, rows)` ghosts. `new` itself where `old`
    carries none."""
    skip = getattr(old, "filter_skip", None)
    if skip is None:
        return new
    decoded = getattr(old, "skip_decoded", 0)
    if not isinstance(new, (PatternList, SkipList)):
        new = SkipList(new)
    new.filter_skip = {remap[i]: f for i, f in skip.items() if i in remap}
    new.skip_decoded = sum(1 for i in remap if i < decoded)
    new.skip_ghosts = tuple(getattr(old, "skip_ghosts", ())) + tuple(
        (tuple(old[i][4 * r] for r in range(len(old[i]) // 4)), skip.get(i))
        for i in drop if i < decoded)
    return new


def _overlap(a_start: int, a_len: int, b_start: int, b_len: int) -> bool:
    return a_start < b_start + b_len and b_start < a_start + a_len


def _scaled_step(step: int, multiplier: int, row_calls: int = 0) -> tuple:
    """A 16-bit per-frame step as a per-call (hi, lo) speed-table entry.

    Never rounds down to zero: a step of nothing is a slide that does not move,
    which is further from the player than the slowest step the table can hold.
    Never reaches $8000 either -- a left side that high selects Goattracker's
    note-relative mode (gplay.c:539-547) and would mean something else
    entirely. Both bounds are reachable only with absurd inputs; they are here
    so that is a fact about the code rather than about the corpus.

    `row_calls` is the row length in play calls, and compensates the one call a
    slide loses every row. A row lasts `tempo + 1` calls (gplay.c:325) and the
    portamento does not run on one of them, so a step encoded at face value is
    delivered at `(row_calls - 1) / row_calls` of its intended rate -- measured
    at or below that ceiling in 13 of 13 files with enough steady runs to
    measure, and at `row_calls == 3`, the corpus's most common tempo, that
    discards a third of every bend. See H2G-CONVERSION-METHOD.md section 7.vv.

    Zero means "do not compensate", and so does 1. **2 compensates** since the
    2-call row became real: it was excluded as "funktempo rather than a rate
    (gplay.c:325)", and a CMD_FUNKTEMPO row on a `02 02` speed entry IS a
    2-call row (goatwriter.constants.CMD_FUNKTEMPO), whose slide runs on one
    call of two (player.s:982-987 skips continuous effects on tick 0 under
    REALTIMEOPTIMIZATION, which gt2reloc defaults on). Only that path passes
    2: `convert` reads a forced `--tempo 2` (CMD_SETTEMPO 2) as the 3 calls it
    plays.
    """
    v = min(max(1, round(_scaled_exact(step, multiplier, row_calls))), 0x7FFF)
    return (v >> 8) & 0xFF, v & 0xFF


def _scaled_exact(step: int, multiplier: int, row_calls: int = 0) -> float:
    """`_scaled_step`'s per-call step before it is rounded to an integer.

    A speed-table entry is a whole number of frequency units a call, and the
    player's step per frame divided by the call rate, plus the call a row
    loses, is generally not one: 4 a frame at -S2 on 4-call rows is 8/3 a
    call, which `_scaled_step` rounds to 3 (4.5 a frame, 12.5% fast).
    `SpeedTable.exact` keeps this value so a pass that lays a slide over many
    rows can spend the remainder (`goatwriter.rest_ring.dither_slide`)."""
    if row_calls >= 2:
        step = step * row_calls / (row_calls - 1)
    return step / max(1, multiplier)


class SpeedTable(list):
    """`build_speed_table`'s table, with each entry's unrounded per-call step
    in `exact` (same indices; `write_funktempo`'s later entries have none)."""

    def __init__(self, items=(), exact=()):
        super().__init__(items)
        self.exact: List[float] = list(exact)


def build_speed_table(patterns: List[List[int]],
                      multiplier: int = 1,
                      steps: Optional[List[int]] = None,
                      row_calls: int = 0) -> List[tuple]:
    """Encode every portamento parameter as a speed table, in place.

    Rewrites each speedtable-requiring command's data column to a 1-based
    index and returns the table as (left, right) pairs.

    The encoding is Goattracker's own, so a GTS5 file plays identically to the
    GTS2 file it was written from: `makespeedtable(v, MST_PORTAMENTO)` is
    `l = (v << 2) >> 8, r = (v << 2) & 0xff` (gtable.c:881-884), i.e. the
    16-bit frequency step is four times the stored value. gplay.c reassembles
    it as `(l << 8) | r`.

    `multiplier` is the gt2reloc -S factor the file will be packed at. The step
    the pattern decoder read is the *player's*, applied once per frame; a
    speed-table step is applied once per play call (gplay.c:748/758), so at -S2
    the same number slides twice as far per frame. Dividing here is what makes
    the emitted slide the player's slide -- and it is exact, because the table
    stores the 16-bit step rather than the pattern column's eighth of it.

    `row_calls` compensates the call a slide loses per row; see _scaled_step.
    It is one number for the whole file rather than one per pattern because 17
    of the 18 corpus files carrying several tempos play at least one pattern at
    two different ones, so a per-pattern value is ambiguous exactly where it
    would be needed. The caller passes the *largest* row length, which
    under-compensates a faster subtune rather than overshooting a slower one --
    and for the 65 of 83 files whose subtunes all share one tempo it is exact.

    The table cannot overflow: a data byte has 255 non-zero values and each
    distinct one costs one entry, which is exactly MAX_TABLELEN. Compensation
    cannot change that -- it is one monotone map applied to every value, so it
    can merge distinct steps but never split one.
    """
    m = max(1, multiplier)
    if steps is not None:
        # The decoder already wrote 1-based indices into the data column, so
        # the table is `steps` itself and no column needs rewriting. This is
        # the path that carries the step at full 16-bit width; see _step_index.
        return SpeedTable([_scaled_step(v, m, row_calls) for v in steps],
                          [_scaled_exact(v, m, row_calls) for v in steps])
    index: dict = {}
    table = SpeedTable()
    for pattern in patterns:
        for k in range(0, len(pattern), 4):
            cmd, value = pattern[k + 2], pattern[k + 3]
            # value 0 means "no parameter": gplay.c leaves cmddata 0 alone and
            # every command special-cases it, so it must stay 0 rather than
            # become index 1.
            if cmd not in GT_SPEEDTABLE_COMMANDS or not value:
                continue
            if value not in index:
                index[value] = len(table)
                # Never round down to zero: a step of nothing is a slide that
                # does not move, which is further from the player than the
                # slowest step the table can hold.
                table.append(_scaled_step(value * 4, m, row_calls))
                table.exact.append(_scaled_exact(value * 4, m, row_calls))
            pattern[k + 3] = index[value] + 1
    return table


def scale_portamento_data(patterns: List[List[int]], multiplier: int) -> int:
    """Divide every portamento parameter by `multiplier`, in place.

    The GTS2 counterpart of build_speed_table's division, for the same reason:
    a GTS2 file stores no speed table, and its loader rebuilds one from the
    pattern data column (gsong.c:311-321) as `value * 4`. So the column is the
    only place the rate can be scaled -- and unlike the speed table it holds an
    eighth of the step, which is why this rounds where build_speed_table does
    not. Returns the number of columns changed.

    Not called at -S1, where it would be the identity.
    """
    m = max(1, multiplier)
    changed = 0
    for pattern in patterns:
        for k in range(0, len(pattern), 4):
            cmd, value = pattern[k + 2], pattern[k + 3]
            if cmd not in GT_SPEEDTABLE_COMMANDS or not value:
                continue
            scaled = max(1, round(value / m))
            if scaled != value:
                pattern[k + 3] = scaled
                changed += 1
    return changed


def note_column(events: List[int]) -> tuple:
    """A pattern's note column with the ENDPATT rows at its end dropped: the
    key `convert_patterns` records `top_cols` under, and the one the
    finished song's patterns are looked up by."""
    col = [events[k] for k in range(0, len(events) - 3, 4)]
    while col and col[-1] == GT_END_PATTERN:
        col.pop()
    return tuple(col)


def _record_top(top_cols: dict, events: List[int],
                rows: Optional[Dict[int, int]], base: int, count: int) -> None:
    """Enter one slice (`count` data rows from raw row `base`) in `top_cols`.
    `rows` None says the slice's top rows are unknown (a transposed
    variant). A note column two slices share with different top rows, or
    one of them unknown while it holds a `GT_LASTNOTE`, is recorded None:
    nobody can say which rows are which, so none is touched."""
    col = note_column(events)
    if rows is None:
        value = None if GT_LASTNOTE in col else frozenset()
    else:
        value = frozenset((r - base, d) for r, d in rows.items()
                          if base <= r < base + count)
    if col in top_cols and top_cols[col] != value:
        value = None
    top_cols[col] = value


class PatternList(list):
    """`convert_patterns`' patterns, with each output pattern's bit-7 note
    rows attached for `goatwriter.legato_tie_clones`.

    A tie is spelled `CMD_TONEPORTA 00`, which skips Goattracker's whole new-
    note init (gplay.c:353-389). That is right only where the player skips
    its instrument start on the landing note too. In the legato-marker
    family (`note_flag`; `goatwriter.legato_tie_family`) the start is
    skipped by pitch-byte bit 7 and by nothing else -- status bit 5 only
    holds the gate open at the old note's end -- so whether a tie's landing
    restarts the instrument is a property of ITS note byte, and that byte's
    bit 7 is gone by the time the writer sees the row. `note_bit7[p]` is the
    set of rows of output pattern `p` whose note byte carried it, or None
    where `dedup` shared one output pattern between two sources that
    disagree (the dedup key is NOT changed for this, unlike
    `TrackIndex.free_rows`, so the bytes stay what they were; a None
    pattern keeps the old spelling). `decoded` is how many patterns this
    call produced: later passes append copies to the SAME list object
    (convert.py never rebinds it), and those are attributed by note column
    the way `inherit_free_rows` does.

    Only made where a tie is spelled and the decoder reads the flag; every
    other caller gets the plain list it always got.
    """

    def __init__(self, items=(), note_bit7=None):
        super().__init__(items)
        self.note_bit7: Dict[int, Optional[frozenset]] = dict(note_bit7 or {})
        self.decoded = len(self)
        # `(note column, bit-7 rows)` of decoded patterns dropped since; see
        # drop_unplayed_patterns.
        self.ghosts: tuple = ()


class SkipList(list):
    """The pattern list `convert_patterns` returns under `filter_skip`: the
    plain list, with `filter_skip` -- per pattern, the rows of the notes
    the player does not restart a filter program on (`ILV_NOFILTER`).

    Its own class and not a field of `PatternList`, because the presence of
    a `PatternList.note_bit7` is what switches the legato passes on, and an
    interleaved file has none. `skip_decoded` and `skip_ghosts` are
    `PatternList.decoded` / `ghosts` for this table: later passes append
    copies to the same object, which `goatwriter.skip_rows` attributes by
    note column, and `drop_unplayed_patterns` leaves the dropped ones'
    columns behind as ghosts."""

    def __init__(self, items=(), filter_skip=None):
        super().__init__(items)
        self.filter_skip: Dict[int, frozenset] = dict(filter_skip or {})
        self.skip_decoded = len(self)
        self.skip_ghosts: tuple = ()


def attach_filter_skip(patterns: List[List[int]],
                       skip: Dict[int, frozenset]) -> List[List[int]]:
    """The list with `skip` attached: `patterns` itself where it is a
    `PatternList` (its attributes are set in place, so `note_bit7` still
    reads as it did), else a `SkipList` of it."""
    if isinstance(patterns, PatternList):
        patterns.filter_skip = dict(skip)
        patterns.skip_decoded = len(patterns)
        patterns.skip_ghosts = ()
        return patterns
    return SkipList(patterns, skip)


class TrackIndex(list):
    """The per-entry slice lists, with each entry's exit tie state attached.

    `exits_tied[i]` says whether pattern-table entry `i`'s decode ended with
    `_build_raw_pattern`'s `pending_tie` set -- i.e. whether the player would
    carry an open gate out of that pattern and into whatever the orderlist
    plays next. It has to travel from `convert_patterns`, which is the only
    place a pattern's *bytes* are read, to `reindex_tracks`, which is the only
    place the *orderlist* and the sliced patterns are both in hand; a list
    subclass is what lets it do that without every caller in between having to
    grow a parameter for it. Same shape, and for the same reason, as
    fidelity.Trace hanging the global filter state off the three voices.

    A plain list is still a valid `track_index` -- `reindex_tracks` reads the
    attribute with `getattr`, so a caller that builds one by hand simply gets
    no boundary ties.

    `free_rows` is the other side channel, and it is keyed differently: by
    OUTPUT pattern index, not table entry, because its consumer
    (`collect_pulse_phases`) walks the finished orderlists over the sliced
    patterns. `free_rows[p]` is the set of rows of `new_patterns[p]` whose
    note byte carried bit 7 under `note_flag` (`_build_raw_pattern`'s
    `free_rows`), re-based to the slice. Filled only when `convert_patterns`
    is asked for it, and empty otherwise -- see `inherit_free_rows` for why
    the dedup key has to change when it is.

    `event_rows` is keyed the same way: `event_rows[p]` is the set of rows
    of `new_patterns[p]` on which an event STARTS (`_build_raw_pattern`'s
    `event_rows`), re-based to the slice -- the rest are hold rows. None
    where it is unknown: a non-classic dialect, or `dedup` sharing one
    output pattern between sources that disagree. Unlike `free_rows` the
    request does NOT change the dedup key (`PatternList.note_bit7`'s rule),
    so asking for it moves no byte; `inherit_event_rows` extends it to the
    later passes' copies.
    """

    def __init__(self, items=(), exits_tied=None, free_rows=None,
                 event_rows=None, wrap_tie=True):
        super().__init__(items)
        self.exits_tied: List[bool] = list(exits_tied or ())
        # False where the orderlist's wrap must not be tied (the interleaved
        # engine; see `_apply_wrap_tie` and `reindex_tracks`).
        self.wrap_tie = wrap_tie
        self.free_rows: Dict[int, frozenset] = dict(free_rows or {})
        self.event_rows: Dict[int, Optional[frozenset]] = dict(event_rows or {})


def _rebase_skip(entry_skip, base_row: int, data_rows: int) -> frozenset:
    """The `filter_skip` entries (a row, or `(row, start cutoff)` for a `$87`
    note) that fall in one slice, rebased to the slice's own row numbers."""
    out = set()
    for item in entry_skip:
        r = item[0] if isinstance(item, tuple) else item
        if base_row <= r < base_row + data_rows:
            out.add((r - base_row, item[1]) if isinstance(item, tuple)
                    else r - base_row)
    return frozenset(out)


def _filtered_skip_rows(sid: SidFile, det: Detection, events,
                        rows: List[int], instr_base: int) -> List[int]:
    """`rows` (the notes a `$84` precedes) narrowed to those on a record whose
    filter-enable bit is set: a `$84` before any other note skips a load that
    would not have happened, and the dedup key carries these rows, so keeping
    the others would split patterns for nothing and move bytes the option
    has no effect on (Pacific_Coast carries 300 of them before unfiltered
    records)."""
    filt = getattr(det, "ilv_filter", None)
    if not rows or filt is None or not events:
        return []
    from .detect import FILTER_ENABLE_BIT
    data = sid.data
    out = []
    for item in rows:
        r = item[0] if isinstance(item, tuple) else item
        if 4 * r + 1 >= len(events):
            continue
        rec = events[4 * r + 1] - instr_base
        at = det.instr_start + rec * det.instr_stride + filt.enable_off
        if rec >= 0 and 0 <= at < len(data) and data[at] & FILTER_ENABLE_BIT:
            out.append(item)
    return out


def convert_patterns(sid: SidFile, det: Detection, log,
                     max_rows: int = GT_DEFAULT_ROWS,
                     terminate_patterns: bool = False,
                     dedup: bool = False,
                     used: Optional[Set[int]] = None,
                     slides: bool = False,
                     status_bit6: bool = False,
                     variants: Optional[List[tuple]] = None,
                     steps: Optional[List[int]] = None,
                     arps: Optional[List[tuple]] = None,
                     rest_instrument: bool = False,
                     instr_base: int = 2, tie: bool = False,
                     rest_keyoff: bool = False,
                     rest_wave: bool = False,
                     rest_envelope: bool = False,
                     rest_ring: bool = False,
                     free_rows: bool = False,
                     wave_notes: Optional[Dict[int, Dict[int, int]]] = None,
                     wave_copies: Optional[List[tuple]] = None,
                     rest_copies: Optional[List[tuple]] = None,
                     exempt_copies: Optional[List[tuple]] = None,
                     event_rows: bool = False,
                     top_cols: Optional[dict] = None,
                     filter_skip: bool = False):
    """Decode, slice and (optionally) de-duplicate every pattern.

    `filter_skip` (interleaved dialect only) asks for `SkipList.filter_skip`:
    per output pattern, the rows of the notes a `$84` precedes -- the notes
    on which the player does not restart a record's filter program. The
    dedup key then carries the rows, so two patterns that differ only in
    them stay two. See `goatwriter.ilv_filter_resume`.

    `top_cols`, when given a dict, receives `note_column_top_rows`' record of
    the note rows that sounded an entry 93-95 (`_build_raw_pattern`'s
    `top_rows`), keyed by the slice's note column so that it survives the
    renumbering and copying the later passes do. Pure: no byte moves.

    `used` (from referenced_patterns) restricts output to the patterns some
    track plays. Unlike dedup this can rescue tunes that abort on
    MAX_PATTERNS, because the skipped patterns are never decoded or counted in
    the first place -- and unlike the orderlist optimisations it cannot change
    playback, since a pattern no orderlist names can never be reached.

    dedup makes identical slices share one Goattracker pattern. Hubbard tunes
    repeat heavily -- 12-21% of slices are byte-identical duplicates across the
    corpus -- so this is the difference between fitting under MAX_PATTERNS and
    aborting for several tunes. It is opt-in because it changes the output
    bytes, and the byte-exact Commando fixture encodes the original tool's
    un-deduplicated output.

    Note it cannot help the *orderlist* limit: sharing a pattern renumbers a
    track's entries without removing any, so track length is unchanged.

    `variants` (from tracks.fold_transposes) appends octave-shifted copies of
    existing entries, as `(source entry, octaves)` pairs. They extend the
    pattern table's numbering rather than replacing anything: variant j is
    entry `det.pattern_used + 1 + j`, which is the number the folded
    orderlists already reference. A source that `used` pruned is decoded here
    anyway -- the variant is played even when the unshifted original is not.

    `free_rows` asks for `TrackIndex.free_rows`: per output pattern, the rows
    whose note byte carried bit 7 under `note_flag` (`_build_raw_pattern`).
    A variant inherits its source's (shift_notes moves no row), and a slice
    owns the raw rows it was cut from, re-based to its own row 0. **With it
    on, `dedup` keys on (bytes, flags) rather than bytes alone**: two
    byte-identical slices can come from events whose bit-7 flags differ --
    the byte the flag lived in is gone -- and sharing one output pattern
    between them would give one of them the other's reseed rows. So the
    request can change the output where dedup would otherwise have shared
    such a pair, which is why it is opt-in and convert.py asks only where
    the walk that reads it (`collect_pulse_phases` on a bounds-engine file)
    is going to run.

    `wave_notes` is `stored_wave.stored_wave_notes`: per table entry, the
    pitch each past-table note byte landing on the stored-waveform cells
    sounds, read by walking the orderlists. Passed to the table entries
    only, not to the octave `variants` below: a variant exists because the
    orderlist transposes its source, and a transposed byte lands on a
    different cell, which the walk does not model (it declines any voice
    with a transpose). Empty on every file without such a landing.

    `wave_copies` is `stored_wave.stored_wave_copies`' second result: per
    group of orderlist positions whose waveform state sounds a stored-wave
    note differently from the pattern's majority, a `(source entry, notes)`
    copy the rewritten orderlists already name. Copy j is entry
    `det.pattern_used + 1 + len(variants) + j`, decoded from its SOURCE
    under the same grammar with its own `notes` as `wave_notes`. **A copy is
    dropped, not aborted on, where its slices would bring the output to
    MAX_PATTERNS**: its positions then play the source, the majority note --
    the pre-copy compromise, which costs a pitch, where the abort would cost
    the whole file.

    `exempt_copies` is `tracks.exempt_transpose_copies`' result: `(source
    entry, transpose)` copies numbered after the rest-state copies, each the
    source decoded again with the notes of `det.transpose_exempt` records
    lowered by `transpose` -- see `transpose_exempt.py`. A copy dropped at
    MAX_PATTERNS plays the source, like the others.

    `event_rows` asks for `TrackIndex.event_rows`: per output pattern, the
    rows on which an event starts, as opposed to its hold rows. A variant
    inherits its source's and a slice owns the raw rows it was cut from,
    exactly as for `free_rows`; but the dedup key is left alone, and a
    shared pattern whose sources disagree is recorded as None (unknown).
    Classic grammar only -- every other dialect's entries read None.
    """
    if not 1 <= max_rows <= GT_MAX_ROWS:
        raise ValueError(f"max_rows must be 1..{GT_MAX_ROWS}, got {max_rows}")
    max_len = max_rows * 4
    data = sid.data

    raw_patterns: List[Optional[List[int]]] = []
    # Entry -> "the decode ended with pending_tie set". Default False, which is
    # what every entry that is not decoded at all (pruned, phantom, out of
    # range) has to be: an ERROR_PATTERN carries no note and ties into nothing.
    exits: Dict[int, bool] = {}
    # Entry -> raw rows whose note byte carried bit 7 (only when asked for).
    free: Dict[int, List[int]] = {}
    # The same rows for `PatternList.note_bit7`: read wherever a tie is
    # spelled under the flag, whatever `free_rows` asked. The out-parameter
    # is pure -- `_build_raw_pattern` only appends to it -- so collecting it
    # moves no byte.
    want_bit7 = tie and (det.note_flag or det.counter_fall is not None)
    collect = free_rows or want_bit7
    # Entry -> raw rows on which an event starts, or None where unknown
    # (only when asked for; see `event_rows` in the docstring).
    starts: Dict[int, Optional[List[int]]] = {}
    want_ev = event_rows and det.pattern_dialect == "classic"
    # Entry -> {raw row: entries above 92}, or None where unknown (a
    # variant, or any dialect but the classic and command-table ones). Only when asked for.
    tops: Dict[int, Optional[Dict[int, int]]] = {}
    want_top = top_cols is not None and det.pattern_dialect in ("classic",
                                                               "cmdtable")
    want_skip = filter_skip and det.pattern_dialect == "ilv"
    skips: Dict[int, List[int]] = {}
    for i in range(det.pattern_used + 1):
        if used is not None and i not in used:
            # Not decoded at all: an unreferenced entry is often out-of-range
            # table padding, whose address diagnostics would be noise.
            raw_patterns.append(None)
            continue

        # pattern_used is inferred from the gap between the LO and HI tables, so
        # a misdetected table pair can claim more entries than the file holds.
        # Bounds-check the table index itself, not just the address it yields.
        step = i * det.table_stride
        lo_i, hi_i = det.pattern_lo + step, det.pattern_hi + step
        if min(lo_i, hi_i) < 0 or max(lo_i, hi_i) >= len(data):
            log(f"*** PATTERN ${i:X} TABLE INDEX OUT OF RANGE, CAN'T CONVERT ***")
            raw_patterns.append(list(ERROR_PATTERN))
            continue

        ex: List[bool] = []
        fr: List[int] = []
        ev: List[int] = []
        tr: Dict[int, int] = {}
        sk: List[int] = []
        events = decode_entry(sid, det, i, slides, status_bit6, steps,
                              rest_instrument, instr_base, tie=tie,
                              rest_keyoff=rest_keyoff,
                              rest_wave=rest_wave,
                              rest_envelope=rest_envelope, rest_ring=rest_ring, exits_tied=ex,
                              arps=arps,
                              free_rows=fr if collect else None,
                              wave_notes=(wave_notes or {}).get(i),
                              event_rows=ev if want_ev else None,
                              top_rows=tr if want_top else None,
                              skip_rows=sk if want_skip else None)
        exits[i] = bool(ex and ex[0])
        free[i] = fr
        skips[i] = _filtered_skip_rows(sid, det, events, sk, instr_base)
        tops[i] = tr if want_top else None
        starts[i] = ev if want_ev and events is not None else None
        if events is None:
            log(f"*** PATTERN ${i:X} ADDRESS OUT OF RANGE, CAN'T CONVERT ***")
            events = list(ERROR_PATTERN)
        raw_patterns.append(events)

    # Appended after the whole table, never inserted into it, so entry numbers
    # 0..pattern_used keep meaning what the orderlists say they mean.
    for src, octaves in (variants or ()):
        base = raw_patterns[src] if 0 <= src < len(raw_patterns) else None
        if base is None:
            ex = []
            fr = []
            ev = []
            sk = []
            # A variant is a transposition of a pattern the loop above
            # already decoded, so `arps` has already collected whatever it
            # arms; passing the list again would append the same pairs a
            # second time and index the second copies.
            #
            # Decoded under the SAME grammar the primary loop uses. Until
            # v0.5.485 this call omitted rest_instrument / instr_base /
            # rest_keyoff / rest_wave / rest_envelope, so a source the
            # orderlists never play directly (pruned above, decoded only
            # here for its octave variant) got the default instr_base
            # under --compact-instruments -- every instrument column off
            # by one -- and the legacy C-0 rest instead of KEYOFF.
            base = decode_entry(sid, det, src, slides, status_bit6,
                                steps, rest_instrument, instr_base,
                                tie=tie, rest_keyoff=rest_keyoff,
                                rest_wave=rest_wave,
                                rest_envelope=rest_envelope, rest_ring=rest_ring,
                                exits_tied=ex, arps=arps,
                                free_rows=fr if collect else None,
                                event_rows=ev if want_ev else None,
                                skip_rows=sk if want_skip else None)
            exits[src] = bool(ex and ex[0])
            free[src] = fr
            skips[src] = _filtered_skip_rows(sid, det, base, sk, instr_base)
            starts[src] = ev if want_ev and base is not None else None
        # A variant is the source's own event stream with its notes shifted, so
        # it ends on the source's status byte and leaves the gate exactly as
        # the source does -- and its bit-7 notes and its event starts are the
        # source's, row for row, since shift_notes moves no row.
        exits[len(raw_patterns)] = exits.get(src, False)
        free[len(raw_patterns)] = list(free.get(src, ()))
        skips[len(raw_patterns)] = list(skips.get(src, ()))
        tops[len(raw_patterns)] = None
        starts[len(raw_patterns)] = (None if base is None
                                     else starts.get(src))
        if base is None:
            log(f"*** PATTERN ${len(raw_patterns):X} (${src:X} +{12 * octaves}) "
                "ADDRESS OUT OF RANGE, CAN'T CONVERT ***")
            raw_patterns.append(list(ERROR_PATTERN))
        else:
            raw_patterns.append(shift_notes(base, 12 * octaves))

    # Waveform-state copies, after the variants (the order their numbers
    # were handed out in by stored_wave.stored_wave_copies). Each is its
    # source decoded again under the primary loop's grammar with the copy's
    # own stored-wave notes; `arps` and `steps` collect distinct values, so
    # passing them again re-finds what the source already added.
    copy_from: Dict[int, int] = {}
    # ...then the rest-state copies (`tracks.rest_entry_records`): the source
    # decoded again with the record its positions leave standing, and its own
    # waveform-state map if it has one.
    for src, notes, record in ([(s, m, None) for s, m in (wave_copies or ())]
                               + [(s, (wave_notes or {}).get(s), r)
                                  for s, r in (rest_copies or ())]):
        n = len(raw_patterns)
        copy_from[n] = src
        ex = []
        fr = []
        ev = []
        tr = {}
        sk = []
        events = decode_entry(sid, det, src, slides, status_bit6, steps,
                              rest_instrument, instr_base, tie=tie,
                              rest_keyoff=rest_keyoff,
                              rest_wave=rest_wave,
                              rest_envelope=rest_envelope, rest_ring=rest_ring, exits_tied=ex,
                              arps=arps,
                              free_rows=fr if collect else None,
                              wave_notes=notes, entry_record=record,
                              event_rows=ev if want_ev else None,
                              top_rows=tr if want_top else None,
                              skip_rows=sk if want_skip else None)
        exits[n] = bool(ex and ex[0])
        free[n] = fr
        skips[n] = _filtered_skip_rows(sid, det, events, sk, instr_base)
        tops[n] = tr if want_top else None
        starts[n] = ev if want_ev and events is not None else None
        if events is None:
            log(f"*** PATTERN ${n:X} (WAVEFORM-STATE COPY OF ${src:X}) "
                "ADDRESS OUT OF RANGE, CAN'T CONVERT ***")
            events = list(ERROR_PATTERN)
        raw_patterns.append(events)
    # ...then the untransposed-note copies (`tracks.exempt_transpose_copies`):
    # the source with the notes of the records the player does not transpose
    # lowered by the transpose its positions sit under.
    for src, transpose in (exempt_copies or ()):
        n = len(raw_patterns)
        copy_from[n] = src
        ex = []
        fr = []
        ev = []
        tr = {}
        sk = []
        events = decode_entry(sid, det, src, slides, status_bit6, steps,
                              rest_instrument, instr_base, tie=tie,
                              rest_keyoff=rest_keyoff,
                              rest_wave=rest_wave,
                              rest_envelope=rest_envelope, rest_ring=rest_ring, exits_tied=ex,
                              arps=arps,
                              free_rows=fr if collect else None,
                              wave_notes=(wave_notes or {}).get(src),
                              event_rows=ev if want_ev else None,
                              top_rows=tr if want_top else None,
                              skip_rows=sk if want_skip else None)
        exits[n] = bool(ex and ex[0])
        free[n] = fr
        skips[n] = _filtered_skip_rows(sid, det, events, sk, instr_base)
        tops[n] = tr if want_top else None
        starts[n] = ev if want_ev and events is not None else None
        if events is None:
            log(f"*** PATTERN ${n:X} (UNTRANSPOSED COPY OF ${src:X}) "
                "ADDRESS OUT OF RANGE, CAN'T CONVERT ***")
            events = list(ERROR_PATTERN)
        else:
            events = lower_exempt_notes(events, det.transpose_exempt,
                                        instr_base, transpose)
        raw_patterns.append(events)
    copies_dropped = 0

    new_patterns: List[List[int]] = []
    track_index: List[List[int]] = []
    seen: dict = {}          # pattern bytes -> index in new_patterns
    reused = 0

    pattern_free: Dict[int, frozenset] = {}
    pattern_skip: Dict[int, frozenset] = {}
    note_bit7: Dict[int, Optional[frozenset]] = {}
    pattern_starts: Dict[int, Optional[frozenset]] = {}

    for i, events in enumerate(raw_patterns):
        if events is None:
            # No track names this pattern, so its (empty) index list is never
            # consulted by reindex_tracks.
            track_index.append([])
            continue
        slices = _slice_pattern(events, max_len, terminate_patterns)
        indices: List[int] = []
        entry_free = free.get(i, ())
        entry_skip = skips.get(i, ()) if want_skip else ()
        if i in copy_from and len(new_patterns) + _new_slices(
                slices, entry_free, terminate_patterns, dedup, free_rows,
                seen, entry_skip if want_skip else None) >= MAX_PATTERNS:
            # The copy does not fit: its positions play the source.
            copies_dropped += 1
            track_index.append(list(track_index[copy_from[i]]))
            continue
        base_row = 0
        for k, s in enumerate(slices):
            # The raw rows this slice was cut from, re-based to its row 0.
            # `terminate` appended an ENDPATT row to a non-final slice, which
            # is not a raw row and must not advance the base.
            data_rows = len(s) // 4
            if terminate_patterns and k < len(slices) - 1:
                data_rows -= 1
            flags = frozenset(r - base_row for r in entry_free
                              if base_row <= r < base_row + data_rows)
            skip_flags = _rebase_skip(entry_skip, base_row, data_rows)
            entry_starts = starts.get(i)
            ev_rows = (None if entry_starts is None else
                       frozenset(r - base_row for r in entry_starts
                                 if base_row <= r < base_row + data_rows))
            if top_cols is not None:
                _record_top(top_cols, s, tops.get(i), base_row, data_rows)
            base_row += data_rows
            key = None
            if dedup:
                # `rest_ring` rows are an edit a pass finishes or takes out
                # again, and a pattern that differs only in them has always
                # been one pattern: key without them, and keep a marker only
                # where every source has it (`_merge_ring_markers`).
                kb = _ring_key(s) if rest_ring else bytes(s)
                key = (kb, flags) if free_rows else kb
                if want_skip:
                    key = (key, skip_flags)
            if key is not None and key in seen:
                idx = seen[key]
                reused += 1
                if rest_ring and new_patterns[idx] != s:
                    _merge_ring_markers(new_patterns[idx], s)
                if want_bit7 and note_bit7.get(idx) != flags:
                    note_bit7[idx] = None     # two sources disagree
                if event_rows and pattern_starts.get(idx) != ev_rows:
                    pattern_starts[idx] = None    # two sources disagree
            else:
                idx = len(new_patterns)
                new_patterns.append(s)
                if key is not None:
                    seen[key] = idx
                if free_rows:
                    pattern_free[idx] = flags
                if want_skip:
                    pattern_skip[idx] = skip_flags
                if want_bit7:
                    note_bit7[idx] = flags
                if event_rows:
                    pattern_starts[idx] = ev_rows
            indices.append(idx)
            if k < len(slices) - 1:
                # idx+1 equals len(new_patterns) when nothing is shared, so the
                # log is unchanged from the original in the non-dedup path.
                log(f"Extending Pattern: ${i:X} (${idx + 1:X})")
            if len(new_patterns) >= MAX_PATTERNS:
                raise ConversionAbort("TOO MANY NEW PATTERN CREATED, CAN'T EXPORT TO GOATTRACKER")
        track_index.append(indices)

    if used is not None:
        # Over the pattern *table*, not raw_patterns: appended variants are
        # extra outputs, not table entries that could have been pruned.
        total = det.pattern_used + 1
        pruned = sum(1 for p in raw_patterns[:total] if p is None)
        if pruned:
            log(f"Pruned {pruned} of {total} patterns "
                f"({100 * pruned // total}%) that no track plays")

    if copies_dropped:
        log(f"*** {copies_dropped} WAVEFORM-STATE PATTERN COP(IES) DROPPED AT "
            f"GOATTRACKER'S {MAX_PATTERNS} LIMIT: THEIR POSITIONS PLAY THE "
            "MAJORITY NOTE ***")

    if dedup and reused:
        total = len(new_patterns) + reused
        log(f"De-duplicated {reused} of {total} patterns "
            f"({100 * reused // total}%), {len(new_patterns)} remain")

    if want_bit7:
        new_patterns = PatternList(new_patterns, note_bit7)
    if want_skip:
        new_patterns = attach_filter_skip(new_patterns, pattern_skip)
    return new_patterns, TrackIndex(
        track_index,
        [exits.get(i, False) for i in range(len(raw_patterns))],
        pattern_free, pattern_starts,
        wrap_tie=det.pattern_dialect != "ilv")


def _ring_key(pattern: List[int]) -> bytes:
    """`pattern`'s bytes with every `CMD_SETSR $00` on an otherwise empty row
    (`goatwriter.rest_ring`'s markers) read as an empty row."""
    out = bytearray(pattern)
    for k in range(0, len(out) - 3, 4):
        if out[k] == 0xFF:
            break
        if (out[k] == GT_NO_NOTE and out[k + 1] == 0
                and out[k + 2] == CMD_SETSR and out[k + 3] == 0):
            out[k + 2] = 0
    return bytes(out)


def _merge_ring_markers(kept: List[int], other: List[int]) -> None:
    """Two sources share `kept` because they differ only in `rest_ring`
    markers: a marker stays only where both carry it, since the ring it asks
    for is a property of the source's own gate state."""
    for k in range(0, min(len(kept), len(other)) - 3, 4):
        if kept[k + 2] == CMD_SETSR and kept[k + 3] == 0 and not (
                other[k + 2] == CMD_SETSR and other[k + 3] == 0):
            kept[k + 2] = 0


def _new_slices(slices: List[List[int]], entry_free, terminate: bool,
                dedup: bool, free_rows: bool, seen: dict,
                entry_skip=None) -> int:
    """How many output patterns `convert_patterns`' slice loop would add
    for these slices: their distinct dedup keys not yet in `seen`, keyed
    exactly as that loop keys them, or every slice without dedup."""
    if not dedup:
        return len(slices)
    keys = set()
    base_row = 0
    for k, s in enumerate(slices):
        data_rows = len(s) // 4
        if terminate and k < len(slices) - 1:
            data_rows -= 1
        flags = frozenset(r - base_row for r in entry_free
                          if base_row <= r < base_row + data_rows)
        skip_flags = (None if entry_skip is None
                      else _rebase_skip(entry_skip, base_row, data_rows))
        base_row += data_rows
        key = (bytes(s), flags) if free_rows else bytes(s)
        if skip_flags is not None:
            key = (key, skip_flags)
        if key not in seen:
            keys.add(key)
    return len(keys)


def inherit_free_rows(patterns: List[List[int]], free_rows: Dict[int, frozenset],
                      log=None) -> Dict[int, frozenset]:
    """`TrackIndex.free_rows` extended to the patterns appended since.

    Between `convert_patterns` and the walk that reads the flags, half a
    dozen passes append COPIES of existing patterns -- the tempo pass
    (`apply_tempos`), the boundary ties (`_tie_step`), the initial- and
    pre-instrument copies in tracks.py -- and every one of them is
    `list(patterns[src])` with a column edited, none of them carrying a
    side channel. A copy the walk cannot attribute would have every note
    read as reseeding: no command, the record's own width -- today's
    output, so the failure is silent and per pattern.

    The copies are recovered by their NOTE COLUMN: none of those passes
    moves a note (they write the command, instrument or -- for a silenced
    row -- a KEYOFF over one), so a copy's note column is its source's.
    Adopted only where the match is UNIQUE in its flags: two originals with
    one note column and different bit-7 rows (the dedup hazard, where the
    byte the flag lived in is gone) leave a copy matching both unattributed,
    and logged, rather than given one of them at random. A pattern with no
    match -- a merged pattern, a silent park, a note silenced to KEYOFF --
    stays unattributed for the same reason.
    """
    out = dict(free_rows)
    by_notes: Dict[tuple, Set[frozenset]] = {}
    for idx, flags in free_rows.items():
        if idx < len(patterns):
            notes = tuple(patterns[idx][4 * r] for r in range(len(patterns[idx]) // 4))
            by_notes.setdefault(notes, set()).add(flags)
    ambiguous = 0
    for idx in range(len(patterns)):
        if idx in out:
            continue
        notes = tuple(patterns[idx][4 * r] for r in range(len(patterns[idx]) // 4))
        found = by_notes.get(notes)
        if not found:
            continue
        if len(found) == 1:
            out[idx] = next(iter(found))
        else:
            ambiguous += 1
    if log and ambiguous:
        log(f"Pulse phase.............: {ambiguous} pattern copy(ies) match "
            "two sources with different bit-7 rows; their notes all reseed")
    return out


def inherit_event_rows(patterns: List[List[int]],
                       event_rows: Dict[int, Optional[frozenset]],
                       log=None) -> Dict[int, frozenset]:
    """`TrackIndex.event_rows` extended to the patterns appended since, with
    the unknown (None) entries dropped.

    `inherit_free_rows`' rule and for its reason: the passes between
    `convert_patterns` and the walk append copies with a column edited and
    no side channel, and none of them moves a note, so a copy is attributed
    by its NOTE COLUMN -- only where that matches one known set. A note
    column shared with a source whose starts are unknown, or with two
    sources that disagree, leaves the copy unattributed, and the walk then
    reads that pattern by the bytes alone (`collect_pulse_phases`).
    """
    def notes(p):
        return tuple(p[4 * r] for r in range(len(p) // 4))

    by_notes: Dict[tuple, Set[Optional[frozenset]]] = {}
    for idx, rows in event_rows.items():
        if idx < len(patterns):
            by_notes.setdefault(notes(patterns[idx]), set()).add(rows)
    out = {idx: rows for idx, rows in event_rows.items() if rows is not None}
    ambiguous = 0
    for idx in range(len(patterns)):
        if idx in event_rows:
            continue
        found = by_notes.get(notes(patterns[idx]))
        if not found:
            continue
        if len(found) == 1 and None not in found:
            out[idx] = next(iter(found))
        else:
            ambiguous += 1
    if log and ambiguous:
        log(f"Pulse phase.............: {ambiguous} pattern copy(ies) match "
            "no single source's event starts; read by their bytes")
    return out


def pack_repeats(track: List[int],
                 literal: Optional[Set[int]] = None) -> List[int]:
    """Collapse runs of one repeated pattern into REPEAT commands.

    `literal` is a set of indices into `track`: a run holding one of them is
    written out step by step (`drum_held.literal_runs`: the visits of a repeat
    count share one pattern cell, so a run whose visits land on different
    clock residues cannot be spelled per visit while it is a repeat).

    Hubbard orderlists hold long runs of a single pattern -- a drum bar held
    under a melody, a sustained intro -- and pattern slicing multiplies them,
    since every slice of a repeated pattern repeats too. Goattracker can say
    "play the next pattern n+1 times" in two bytes, so a run of L costs
    ceil(L/16)*2 instead of L. That is the only lever on the 254-byte orderlist
    limit, which no other option touches: dedup renumbers entries without
    removing any, and pruning removes patterns, not orderlist positions.

    Runs shorter than GT_MIN_REPEAT_RUN are emitted literally -- packing them
    saves nothing and a repeat of 0 is a construct the exporter drops anyway.
    """
    out: List[int] = []
    i, n = 0, len(track)
    while i < n:
        b = track[i]
        if b == GT_ORDER_RESTART:
            # $FF and the restart position that follows it are copied as a
            # unit: the operand is an ordinary small number and must never be
            # mistaken for a pattern to repeat.
            out += track[i:i + 2]
            i += 2
            continue
        if b >= MAX_PATTERNS:
            out.append(b)   # repeat/transpose command, no operand
            i += 1
            continue

        run = 0
        while i + run < n and track[i + run] == b:
            run += 1
        if literal and any(j in literal for j in range(i, i + run)):
            out += [b] * run
            i += run
            continue
        i += run

        # Goattracker parses one orderlist step as [transpose][repeat][pattern]
        # (gplay.c:977-988), so a repeat may follow a transpose but never
        # another repeat -- the second would be read as the step's pattern
        # number. If the stream already ends in a repeat-range byte, the first
        # element of this run is that repeat's pattern and has to stay literal.
        # Such bytes are not ours: version 0/1/3 orderlists can carry Hubbard
        # pattern numbers in $D0-$FD, which reindex_tracks passes through
        # untouched. greloc.c:683 makes the same check when exporting.
        if out and GT_REPEAT <= out[-1] < GT_TRANSPOSE_DOWN:
            out.append(b)
            run -= 1

        # Greedy is optimal here: every group costs 2 bytes whatever its
        # length, so taking the largest possible group each time minimises the
        # count, and a leftover below the threshold is cheaper written out
        # (a run of 17 packs to $DF,P,P -- 3 bytes -- not two groups of 4).
        while run >= GT_MIN_REPEAT_RUN:
            take = min(run, GT_MAX_REPEAT_RUN)
            out += [GT_REPEAT + take - 1, b]
            run -= take
        out += [b] * run
    return out


def _merged_pattern(a: int, b: int, patterns: List[List[int]], max_rows: int,
                    cache: dict) -> Optional[int]:
    """Index of a pattern playing `a` then `b`, creating it if it will fit.

    The first part's ENDPATT row is dropped: Goattracker does not trust a
    pattern's stored length, it rescans the note column for ENDPATT
    (countpatternlengths, gsong.c), so an interior one would cut the merged
    pattern in half and the second part would never play.
    """
    key = (a, b)
    if key in cache:
        return cache[key]
    if a >= len(patterns) or b >= len(patterns):
        return None
    head, tail = patterns[a], patterns[b]
    if len(head) >= 4 and head[-4] == GT_END_PATTERN:
        head = head[:-4]
    if (len(head) + len(tail)) // 4 > max_rows:
        return None
    if len(patterns) >= MAX_PATTERNS:
        return None            # no room left in Goattracker's pattern table
    patterns.append(head + tail)
    cache[key] = len(patterns) - 1
    return cache[key]


def _merge_pass(track: List[int], patterns: List[List[int]], max_rows: int,
                cache: dict) -> List[int]:
    """One left-to-right sweep merging adjacent, distinct pattern references."""
    out: List[int] = []
    i, n = 0, len(track)
    while i < n:
        b = track[i]
        if b == GT_ORDER_RESTART:
            out += track[i:i + 2]
            i += 2
            continue
        if b >= MAX_PATTERNS:
            out.append(b)       # repeat/transpose command
            i += 1
            continue
        # Only a neighbouring pattern reference with nothing between them can
        # merge -- a transpose in between applies to the second alone.
        if i + 1 < n and track[i + 1] < MAX_PATTERNS and track[i + 1] != b:
            merged = _merged_pattern(b, track[i + 1], patterns, max_rows, cache)
            if merged is not None:
                out.append(merged)
                i += 2
                continue
        out.append(b)
        i += 1
    return out


def compact_orderlist(track: List[int], patterns: List[List[int]],
                      max_rows: int, pack: bool,
                      cache: Optional[dict] = None) -> List[int]:
    """Shorten one orderlist by merging patterns, or return it unchanged.

    Slicing splits long patterns and nothing puts short ones back together, so
    an orderlist can carry more entries than the music needs. Merging two
    consecutive patterns into one costs a pattern-table slot and saves an
    orderlist byte.

    Identical neighbours are deliberately never merged: a run of one repeated
    pattern is REPEAT packing's job, and it does it better. Knucklebusters'
    middle voice packs 261 bytes down to 56 precisely because it is such a run;
    merging those pairs first would make them distinct and cost ~224 bytes.
    That is why the two are costed together here rather than applied in
    sequence -- a merge is kept only if the *packed* result is shorter.
    """
    if cache is None:
        cache = {}
    best = pack_repeats(track) if pack else track
    current = track
    while len(best) >= MAX_TRACK_LEN:
        merged = _merge_pass(current, patterns, max_rows, cache)
        if merged == current:
            break                       # nothing left to merge
        candidate = pack_repeats(merged) if pack else merged
        if len(candidate) >= len(best):
            break                       # merging is not helping this track
        best, current = candidate, merged
    return best


# --- Splitting an over-long subtune ----------------------------------------
#
# A subtune whose orderlist will not fit can be cut into consecutive subtunes,
# each of which does. The cut is not free: Goattracker starts *every* voice at
# orderlist position 0 when a subtune begins, while the C64 player lets each
# voice loop its own orderlist independently. So at the seam the short voices
# jump back to the top of their figure, and unless the cut lands on a whole
# number of their loops, everything after it plays with the accompaniment
# offset against the melody -- a subtune that sounds wrong, which is the thing
# dropping was chosen to avoid.
#
# Hence the alignment constraint. Monty on the Run's subtune 11 is the case
# that motivates it: a 27657-row voice against two 194-row voices carrying 56
# notes each. Seven of its orderlist boundaries fall on exact multiples of 194
# and four of those fit, the largest at 251 entries -- 20176 rows, exactly 104
# loops, packing to 247 bytes. A greedy "largest prefix that fits" rule takes
# 254 bytes instead and lands mid-figure.
#
# Where the short voices are silent the constraint vanishes: silence has no
# phase, so any cut is exact. That is Gremlins' subtune 23.
MAX_SUBTUNE_PARTS = 16          # runaway guard; real splits need two or three


def _unpack_repeats(track: List[int]) -> List[int]:
    """Inverse of pack_repeats: one entry per pattern played."""
    out: List[int] = []
    i = 0
    while i < len(track):
        b = track[i]
        if b == GT_ORDER_RESTART:
            out += track[i:i + 2]
            i += 2
        elif GT_REPEAT <= b < GT_TRANSPOSE_DOWN and i + 1 < len(track):
            out += [track[i + 1]] * (b - GT_REPEAT + 1)
            i += 2
        else:
            out.append(b)
            i += 1
    return out


def _body_and_tail(track: List[int]):
    """Split a track into its orderlist entries and its restart pair."""
    if len(track) >= 2 and track[-2] == GT_ORDER_RESTART:
        return track[:-2], track[-2:]
    return list(track), [GT_ORDER_RESTART, 0x00]


def _voice_rows(body: List[int], patterns: List[List[int]]) -> int:
    return sum(len(patterns[b]) // 4
               for b in body if b < MAX_PATTERNS and b < len(patterns))


def _voice_sounds(body: List[int], patterns: List[List[int]]) -> bool:
    """True if any row of any pattern this voice plays carries a note."""
    for b in body:
        if b >= MAX_PATTERNS or b >= len(patterns):
            continue
        p = patterns[b]
        if any(GT_FIRSTNOTE <= p[k] <= GT_LASTNOTE for k in range(0, len(p), 4)):
            return True
    return False


def _cut_points(body: List[int], patterns: List[List[int]]):
    """(index, rows before it, transpose in effect) for every entry boundary."""
    points = []
    rows = 0
    trans = None
    for i, b in enumerate(body):
        if GT_TRANSPOSE_DOWN <= b < GT_ORDER_RESTART:
            trans = b
            continue
        points.append((i, rows, trans))
        if b < MAX_PATTERNS and b < len(patterns):
            rows += len(patterns[b]) // 4
    return points


def split_subtune(group: List[List[int]], patterns: List[List[int]],
                  pack: bool) -> Optional[List[List[List[int]]]]:
    """Cut one over-long subtune into consecutive subtunes, or return None.

    Returns a list of 3-voice groups to play in order. None means no cut both
    fits and keeps the other voices in phase, in which case the caller drops
    the subtune rather than emitting one that plays wrongly.
    """
    if len(group) != 3:
        return None
    bodies, tails = [], []
    for t in group:
        b, tail = _body_and_tail(_unpack_repeats(t))
        bodies.append(b)
        tails.append(tail)

    over = [v for v in range(3) if len(group[v]) >= MAX_TRACK_LEN]
    if len(over) != 1:
        # Two long voices would each need their own cut, and the two cuts would
        # have to coincide. Knucklebusters is the corpus case: 21349, 15939 and
        # 19501 rows, looping independently, with no boundary common to all.
        return None
    long_v = over[0]

    # The other voices loop; a cut must land on a whole number of those loops
    # or they restart out of phase. Silent voices impose nothing.
    period = 1
    for v in range(3):
        if v == long_v or not _voice_sounds(bodies[v], patterns):
            continue
        loop = _voice_rows(bodies[v], patterns)
        if loop:
            period = period * loop // gcd(period, loop)

    def fits(entries, tail):
        out = pack_repeats(entries + tail) if pack else entries + tail
        return len(out) < MAX_TRACK_LEN

    parts: List[List[List[int]]] = []
    body = bodies[long_v]
    while True:
        if fits(body, tails[long_v]):
            parts.append((body, tails[long_v]))
            break
        if len(parts) + 1 >= MAX_SUBTUNE_PARTS:
            return None
        best = None
        for i, rows, trans in _cut_points(body, patterns):
            if i == 0 or rows % period:
                continue
            if fits(body[:i], [GT_ORDER_RESTART, 0x00]):
                best = (i, trans)
        if best is None:
            return None
        i, trans = best
        parts.append((body[:i], [GT_ORDER_RESTART, 0x00]))
        # Goattracker resets a voice's transpose to 0 at the start of a
        # subtune (gplay.c:222), so whatever was in effect at the cut has to
        # be restated or the remainder plays at the wrong pitch.
        body = ([trans] if trans is not None else []) + body[i:]

    out: List[List[List[int]]] = []
    for entries, tail in parts:
        voices = []
        for v in range(3):
            raw = (entries + tail) if v == long_v else (bodies[v] + tails[v])
            voices.append(pack_repeats(raw) if pack else raw)
        if any(len(t) >= MAX_TRACK_LEN for t in voices):
            return None
        out.append(voices)
    return out


def _entry_reference(track: List[int]) -> int | None:
    """Index into `track` of the first byte that names a pattern, or None.

    The orderlist grammar, not a scan for a small byte: `$FF` is followed by a
    restart *position*, which is small and is not a pattern reference.
    """
    expect_operand = False
    for i, b in enumerate(track):
        if expect_operand:
            expect_operand = False
        elif b == GT_ORDER_RESTART:
            expect_operand = True
        elif b < GT_COMMAND_FLOOR:
            return i
    return None


def _regrid_order(track: List[int], n_patterns: int,
                  repeats: bool = True) -> List[int]:
    """One voice's orderlist as ONE ENTRY PER PLAY, for `regrid_tempos`' budget.

    **A PACKED REPEAT IS PLAYS, NOT A COMMAND.** By the time `regrid_tempos`
    runs, `pack_repeats` has already folded runs into `$D0+n, P` -- P played
    n+1 times (gplay.c:983-988) -- and without `full_debt` (always, through
    v0.5.513) the budget walk reads `$D0+n` as a non-pattern byte and P as ONE
    play. Both halves of the budget are then short: the debt a run raises
    (`d * rows` per play) is counted once, and a bought row in P is debited
    for one play and delivered n+1 times. Star_Paws (-S2, subtune 0, 256/127
    frames a row) is the file that found it: nine `$D2`/`$D3` runs hold 34 of
    voice 0's 96 plays and the walk saw 9, so it counted 4155 of 4676 rows and
    its debt per pass read 130.87 calls against a real 147.28 -- 16.4 calls,
    about 8 frames a pass, never charged (measured at 6e467ff).
    Transposes and the restart pair carry no play; the restart operand is
    skipped as before. `repeats=False` is the pre-fix walk, one entry per
    orderlist BYTE naming a pattern, which `regrid_full_debt=False` keeps so
    the files that adopted `--regrid` under it keep their bytes.
    """
    order: List[int] = []
    operand = False
    times = 1
    for entry in track:
        if operand:
            operand = False
        elif entry == GT_ORDER_RESTART:
            operand = True
        elif repeats and GT_REPEAT <= entry < GT_TRANSPOSE_DOWN:
            times = entry - GT_REPEAT + 1
        elif entry < GT_COMMAND_FLOOR:
            if entry < n_patterns:
                order += [entry] * times
            times = 1
    return order


def _regrid_spots(pattern: List[int], n: int, rows: int):
    """Where `regrid_tempos` places `n` compensating rows in one pattern.

    Returns `(placed, skipped)`: `placed` lists `(row, shifted)` for every pair
    that is actually written, in writing order, and `skipped` counts the spots
    no free pair could take. Simulated on a COPY so the budget can ask the
    same question the writer answers -- **a bought row the writer cannot place
    is, without `full_debt` (and was always, through v0.5.513), debited
    anyway**, so the debt it stood for vanishes.
    Star_Paws again: pattern 29 bought 6 rows and has one free pair, and
    patterns 58/61/62/64 bought one each with a command column full of
    `3XY 00` tie cells, 9 rows paid for and never delivered. Two spots that
    round onto the same row collapse to one (`dict.fromkeys`), which is the
    same loss in a quieter form; `placed` counts it too.
    """
    work = list(pattern)
    placed = []
    skipped = 0
    # Spread them: never row 0, and never the last row, whose restore
    # would land in whatever the orderlist plays next.
    spots = [max(1, min(rows - 3, round((i + 1) * rows / (n + 1))))
             for i in range(n)]
    for r in dict.fromkeys(spots):
        row, nxt = r * 4 + 2, (r + 1) * 4 + 2
        # ONE VOICE'S COLUMN IS THE WHOLE OF WHAT THIS GUARD OWES, and it
        # was proposed at v0.5.411 that it should consult voices 1 and 2
        # at the same row, since CMD_SETTEMPO lengthens all three. That
        # conflates two different things and is a category error.
        # Overwriting a command is this guard's job; the tempo reaching
        # the other voices is a TIMING effect, and no column-occupancy
        # test can address it -- v0.5.408 measured the command's mere
        # presence at 0.0pp on both casualties (base+0, column occupied
        # identically, row not lengthened), so the damage is the extra
        # CALL, which declining columns cannot prevent.
        # And there is nothing there to clobber: `exclusive` above admits
        # only patterns whose `where` is exactly {(k, 0)}, so voices 1 and
        # 2 never play a pattern this writes into. Checked over all 12
        # files that ship --regrid: 304 patterns written, and every one
        # has `where == {(k, 0)}`. (A first census said 2 of them leaked;
        # it was counting the byte AFTER GT_ORDER_RESTART as a pattern
        # reference, which the `operand` skip above exists to avoid.)
        # A positional guard would also be ill-defined: 169 of those 304
        # (55.6%) are replayed, Wiz's up to 14 times, so "what voices 1
        # and 2 are doing at the same row" has up to 14 answers -- and
        # answering it per position is the per-copy cost this schedule is
        # pattern-global to avoid.
        moved = False
        if (work[row] or work[nxt]
                or _inherits_continuous_effect(work, r)):
            # The column is spoken for, and an existing command is never
            # overwritten -- move to the nearest clean pair instead, see
            # `_shifted_regrid_spot`. An EMPTY pair directly behind a
            # 1XY-4XY (a tie's 3XY included) is spoken for too: the running
            # effect would carry the CMD_SETTEMPO through two more rows.
            r2 = _shifted_regrid_spot(work, r, rows)
            if r2 is None:
                # No clean pair anywhere. A run of identical 1XY/2XY cells
                # carries a pair without losing the slide, see below.
                r2 = _slide_covered_regrid_spot(work, r, rows)
            if r2 is None:
                skipped += 1             # no clean free pair in the pattern
                continue
            moved = True
            r = r2
            row, nxt = r * 4 + 2, (r + 1) * 4 + 2
        # The argument bytes are placeholders: every check above reads the
        # command byte only, so the copy answers exactly as the real pattern.
        work[row], work[row + 1] = CMD_SETTEMPO, 1
        work[nxt], work[nxt + 1] = CMD_SETTEMPO, 1
        placed.append((r, moved))
    return placed, skipped


def _loop_pattern(track: List[int]) -> int | None:
    """The one pattern an orderlist plays forever, or None.

    The shape is `[transposes / a repeat] p $FF x` with the restart position
    `x` at or before `p`'s own entry, so `p` (all its repeats) is the whole
    loop and nothing else in the track ever plays.
    """
    if len(track) < 3 or track[-2] != GT_ORDER_RESTART:
        return None
    body = track[:-2]
    refs = [i for i, b in enumerate(body) if b < GT_COMMAND_FLOOR]
    if len(refs) != 1:
        return None
    i = refs[0]
    # `$D0+n, p` is p played n+1 times: the restart may not land between them.
    start = i - 1 if i and GT_REPEAT <= body[i - 1] < GT_TRANSPOSE_DOWN else i
    if track[-1] > start:
        return None
    return body[i]


def _rotate_park_spots(pattern: List[int], spots, shift: int, rows: int):
    """`_regrid_spots`' rows moved `shift` rows on, round the usable rows.

    **WHICH ROW A PARKED PAIR TAKES IS A PHASE, NOT A DETAIL.** The pairs of a
    looping voice fire once per loop at fixed rows; the original's extra frame
    comes off a free-running counter. Evenly spread rows put Star_Paws' long
    rows 11 beats from the original's (`star-paws-regrid-park-hold`), so the
    64/65-frame split of its voice-0 lead notes fell the wrong way round and
    the modal length `hold` reads flipped to the 32-frame notes. Rotating the
    spread rows is the one free parameter; it is measured per song.

    The usable rows are 1..rows-3 (row 0 is the clock, the restore may not be
    the end marker). A rotated row that cannot take a pair goes to the nearest
    that can (`_shifted_regrid_spot`), and one that would crowd another pair
    is dropped, so the written count never exceeds `spots`'. Same shape as
    `_regrid_spots`' `placed`: `(row, shifted)`.
    """
    span = rows - 3
    out: List[int] = []
    for r, _moved in spots:
        want = (r - 1 + shift) % span + 1
        if not (pattern[want * 4 + 2] == 0
                and pattern[(want + 1) * 4 + 2] == 0
                and not _inherits_continuous_effect(pattern, want)):
            want = _shifted_regrid_spot(pattern, want, rows)
            if want is None:
                continue
        if any(abs(want - o) < 2 for o in out):
            continue
        out.append(want)
    return [(r, True) for r in out]


def _regrid_rows(pattern: List[int]) -> int:
    """The rows one play of `pattern` takes: everything before GT_END_PATTERN,
    which takes no time (gplay.c:917-919, player.s `mt_endpatt`)."""
    rows = len(pattern) // 4
    return next((r for r in range(rows) if pattern[r * 4] == GT_END_PATTERN),
                rows)


def _regrid_park(patterns: List[List[int]], tracks: List[List[int]], k: int,
                 base: int, d: float, multiplier: int,
                 shift: int = 0) -> tuple:
    """Pay the whole-call part of subtune `k`'s debt through ANOTHER VOICE.

    `CMD_SETTEMPO` under `$80` lengthens a row for all three channels, so a
    pair written into any voice's pattern pays voice 0's debt. A voice that
    loops ONE pattern forever (Star_Paws' voice 1: `$F0 00 $FF 00`, 65 rows)
    fires every pair in it once per loop, evenly, with no dependence on what
    voice 0 is playing. `n` pairs in an `L`-row loop deliver `n / L` calls a
    row, and the largest `n` that does not exceed the debt (`d * multiplier`
    calls a row) leaves a remainder the voice-0 schedule pays as before.
    The ledger then stays within `n` calls of zero instead of diving 15-24 calls
    behind a run of patterns with no free command pair.

    The pattern is CLONED for this track: another subtune may play the
    original and carries its own clock (Star_Paws' subtune 2 plays pattern 0
    too), so a pair written in place would be that subtune's tempo. Returns
    `(remaining d, rows written)`; `d` unchanged and 0 when no voice has a
    loop that takes a pair.
    """
    rate = d * multiplier
    best = None
    for v in (1, 2):
        ti = 3 * k + v
        if ti >= len(tracks):
            continue
        p = _loop_pattern(tracks[ti])
        if p is None or p >= len(patterns):
            continue
        rows = len(patterns[p]) // 4
        n = int(rate * rows + 1e-9)
        if n < 1:
            continue
        spots = _regrid_spots(patterns[p], n, rows)[0]
        if shift and spots:
            spots = _rotate_park_spots(patterns[p], spots, shift, rows)
        if spots and (best is None or len(spots) > len(best[3])):
            best = (ti, p, rows, spots)
    if best is None or len(patterns) >= MAX_PATTERNS:
        return d, 0
    ti, p, rows, spots = best
    clone = list(patterns[p])
    for r, _moved in spots:
        row, nxt = r * 4 + 2, (r + 1) * 4 + 2
        clone[row], clone[row + 1] = CMD_SETTEMPO, base + 1
        clone[nxt], clone[nxt + 1] = CMD_SETTEMPO, base
    patterns.append(clone)
    track = tracks[ti]
    track[[i for i, b in enumerate(track[:-2]) if b == p][0]] = len(patterns) - 1
    return d - len(spots) / rows / multiplier, len(spots)


def _is_rest_only(pattern: List[int]) -> bool:
    """Every row before the end marker is a rest or key-off with no
    instrument: the pattern a voice plays while it is silent."""
    for r in range(len(pattern) // 4):
        note, instr = pattern[r * 4], pattern[r * 4 + 1]
        if note == GT_END_PATTERN:
            return r > 0
        if note not in (GT_REST, GT_KEYOFF) or instr:
            return False
    return False


def _regrid_unshare_rest(patterns: List[List[int]], tracks: List[List[int]],
                         groups: int) -> int:
    """Give voice 0 of each subtune a private copy of a REST-ONLY pattern it
    shares with another voice (or subtune), so `regrid_tempos` can pay into it.

    `exclusive` admits only patterns voice 0 alone plays, because a pair
    written into a shared pattern fires once per voice. A rest pattern the
    three voices all open on is therefore never exclusive, and a long rest in
    voice 0 raises the fractional row's debt with nothing allowed to pay it
    (Nineteen's pattern 0: 32 rows played 31 times by voice 0, also by voices
    1 and 2). The copy is made only for the rest-only case, where it can add
    no sound; a note-bearing shared pattern is left to the budget's carry.
    A copy that nothing then writes into is identical to its original, so it
    is not made when the pattern budget is spent. Returns copies made.
    """
    made = 0
    for k in range(groups):
        ti = 3 * k
        if ti >= len(tracks):
            continue
        users: dict = {}
        for tj, track in enumerate(tracks):
            operand = False
            for entry in track:
                if operand:
                    operand = False
                elif entry == GT_ORDER_RESTART:
                    operand = True
                elif entry < GT_COMMAND_FLOOR:
                    users.setdefault(entry, set()).add(tj)
        track = tracks[ti]
        out: List[int] = []
        newpos: List[int] = []          # old orderlist index -> new index
        fixups: List[tuple] = []        # (index in out, old restart target)
        operand = False
        times = 1
        rep_at = None                   # old index of a pending repeat byte
        for i, entry in enumerate(track):
            newpos.append(len(out))
            if operand:
                operand = False
                fixups.append((len(out), entry))
                out.append(entry)
            elif entry == GT_ORDER_RESTART:
                operand = True
                out.append(entry)
            elif GT_REPEAT <= entry < GT_TRANSPOSE_DOWN:
                times = entry - GT_REPEAT + 1
                rep_at = i
                out.append(entry)
            elif (entry < GT_COMMAND_FLOOR and entry < len(patterns)
                  and users.get(entry) != {ti}
                  and _is_rest_only(patterns[entry])):
                n = times if rep_at == i - 1 else 1
                if len(patterns) >= MAX_PATTERNS:
                    n = 0
                elif len(patterns) + n > MAX_PATTERNS:
                    n = 1
                if n > 1:
                    # A REPEAT IS PLAYS, NOT ONE ENTRY. `$D5 P` plays P six
                    # times, and one copy of P is one pattern the per-play
                    # ledger prices at its FIRST play: a rest the voice opens
                    # the song on (Nineteen: `$D5` x pattern 0, 576 frames)
                    # affords nothing at any of the six, because the first
                    # has no debt. Unrolled, each play is its own copy priced
                    # at its own debt. The repeat byte is dropped and the old
                    # index it occupied now names the first copy.
                    del out[-1]
                    newpos[rep_at] = newpos[i] = len(out)
                    for _ in range(n):
                        patterns.append(list(patterns[entry]))
                        out.append(len(patterns) - 1)
                        made += 1
                elif n == 1:
                    # ONE COPY PER ORDERLIST ENTRY, not per pattern: the
                    # per-play ledger lets a pattern's count rise only to
                    # what the ledger affords at EVERY play from its first,
                    # so a copy played at the start of the song (no debt yet)
                    # and again 100 s later could buy nothing at all.
                    patterns.append(list(patterns[entry]))
                    out.append(len(patterns) - 1)
                    made += 1
                else:
                    out.append(entry)
                times, rep_at = 1, None
            else:
                if entry < GT_COMMAND_FLOOR:
                    times, rep_at = 1, None
                out.append(entry)
        if out != track:
            # `$FF x` names an orderlist POSITION, and every byte this
            # inserted or dropped before x moved it.
            newpos.append(len(out))
            for at, old in fixups:
                if old < len(newpos):
                    out[at] = newpos[old]
            track[:] = out
    return made


def regrid_tempos(patterns: List[List[int]], tracks: List[List[int]],
                  bases: List[int], deficits: List[float],
                  multiplier: int = 1, log=None,
                  full_debt: bool = False, per_play: bool = False,
                  prepay: int = 0, park: bool = False,
                  unshare_rest: bool = False,
                  park_shift: int = 0) -> int:
    """Spend the fractional part of a row the tempo cannot express.

    A Goattracker row is a whole number of play calls, so a player whose row
    is 384/127 = 3.0236 frames (Auf Wiedersehen Monty, subtune 0) is emitted
    at 3 and loses 0.0236 frames every row. Nothing about the music is wrong
    -- `--pace` reads the ratio as 1.000 over 436 gaps -- but the tune runs
    0.78% fast and the error INTEGRATES: 15 frames by 38 seconds, which is
    where a listener reported voice 2 entering early after a 12-second rest.
    A voice that never stops is inaudibly fast; a voice that re-enters is
    audibly early against the ones that did not.

    `effective_frames` already declines the exact row when its denominator
    exceeds MAX_ROW_DENOMINATOR, because 384/127 wants `-S127`. That refusal
    is right and this is the other half of it: **3 is the best rational
    approximation to 3.0236 at every denominator up to 10** (the next
    candidate, 31/10, is three times worse), so no tempo can fix this and the
    only repair is to give one row in 42 an extra call and take it back.

    THE COMPENSATION IS A PROPERTY OF THE PATTERN, NEVER OF THE ORDERLIST
    POSITION, and that is what makes it affordable. Goattracker's patterns are
    global -- 56 of Monty's 153 are played more than once -- so a per-position
    schedule would need a copy per phase, the cost that stopped the pulse-phase
    work. Choosing the rows from the pattern's own geometry means every
    occurrence behaves identically, which is what a global structure requires.

    Three refusals, each of which is a defect this repo has already shipped
    once:

    * **Row 0 is never taken.** It belongs to the subtune's clock
      (`TEMPO_OVERWRITABLE`), and a row-0 command silently costs a subtune its
      `CMD_SETTEMPO` -- three changes have been caught by that.
    * **The restore stays inside the pattern.** The row after a lengthened one
      must put the tempo back, and the row after the LAST row is whatever the
      orderlist plays next -- which is position-dependent, so the last row is
      never chosen.
    * **A pattern reached by subtunes with different clocks is left alone.**
      `CMD_SETTEMPO` under $80 sets all three channels, so the restore value
      would be wrong for the other subtune -- the v0.5.330 defect exactly.

    `deficits` is in FRAMES per row and the command counts CALLS, so a
    multispeed song needs `frames * multiplier` calls of compensation; below
    one whole call the pattern is skipped rather than rounded up.

    WHY THIS IS PER SONG AND NEVER A DEFAULT, measured at v0.5.407.
    One_on_One loses 37.0pp of melody and Sanxion 19.9pp, and the cause is
    now bounded from both sides:

    * **It is the EXTRA CALL, not the command.** Writing the same
      `CMD_SETTEMPO` pair with `base` instead of `base + 1` -- the column
      occupied identically, the row not lengthened -- costs **0.0pp on both
      files**, and each damaged voice's collapsed-note count returns exactly
      to its baseline (One_on_One v3 189, Sanxion v2 346). So nothing about
      placing the command is wrong.
    * **The damage is WRONG PITCHES, not extra attacks.** In the damaged
      voice the attack count *falls* slightly (One_on_One v3 375 -> 371)
      while the COLLAPSED count rises (189 -> 211 against the original's
      186). `melody` collapses consecutive duplicates, so a longer collapsed
      sequence means more adjacent notes now DIFFER -- notes being named as
      neighbouring semitones, which is what a per-call pitch generator
      sampled at a shifted phase produces. siddump names a note from the
      frequency on the frame the gate rises, so one extra call before that
      frame is enough.
    * **One voice per file, and NOT always voice 0's neighbours.** The guard
      above checks the command column of the pattern it writes into, which is
      voice 0's; `CMD_SETTEMPO` under $80 sets all three channels
      (gplay.c:494), so the lengthening reaches voices 1 and 2 where nothing
      looked. This bullet used to say "Never voice 0", inferred from two
      files; measured over all seven at v0.5.410, **Powerplay Hockey's damaged
      voice IS voice 0**. What does hold is that exactly one voice per file is
      damaged, and `--diagnose`'s worst-voice ratio is monotone in the file's
      loss: One_on_One v2 0.47 (-37.0pp), Sanxion v1 0.55 (-19.9pp), Wiz v1
      0.79 (+0.8pp), Powerplay v0 0.84 (-2.9pp), and Rikky, Sigma Seven and
      Arcade Classics all >= 0.97 (~0pp).

    TWO LEADS ARE DEAD, and one of them was this defect's own title.
    An "extended in-progress slide" is refuted: with `slides` off entirely
    the collapse is IDENTICAL (-37.0pp and -19.9pp, 189 -> 211 and
    346 -> 357), and `slides: False` demonstrably changes both files' bytes,
    so the arm is not vacuous. Three earlier hypotheses -- the funktempo
    restore value, over-delivery, and slide-heaviness -- are recorded dead in
    `runs.jsonl` under `regrid-melody-collapse-on-the-six-refused-files`.

    THEY DO SHARE ONE CAUSE, AND IT IS `--no-test-restart`. The paragraph
    this replaces said the opposite -- "the two files do not share one cause"
    -- on the strength of a vibrato A/B, and that reading was WRONG. It is
    corrected here rather than only in a commit message, because the wrong
    version is exactly the kind of sentence that gets quoted forward.

    Turning `no_test_restart` off removes the collapse on BOTH files, and the
    damaged voice lands on the original's own note count:

        Sanxion     -19.9pp -> **+0.2pp**   v2 collapsed 346 -> 343 (orig 344)
        One_on_One  -37.0pp -> **+0.5pp**   v3 collapsed 188 -> 186 (orig 186)

    Neither `slides`, `vibrato` nor `two_stage` moves Sanxion's -19.9pp by a
    tenth of a point. Vibrato DOES mask One_on_One's (-37.0 -> -0.2), which is
    what produced the wrong reading: it is a CO-FACTOR on that file, not the
    cause, and one A/B that happens to remove a symptom is not an attribution.

    The mechanism is the one this option is already documented for.
    `--no-test-restart` deletes the testbit frame, which is the only frame our
    conversions spend below $10, and siddump needs a frame below $10 to name an
    attack at all (siddump.c:434-437). So that option OWNS FRAME 0 -- and a
    compensating row moves the frame boundary underneath it. Nothing here is a
    pitch generator; it is two options contending for one frame, which is the
    Star Paws shape CLAUDE.md already records: when a forced option produces a
    COLLAPSE rather than a shortfall, suspect the combination before the
    mechanism.

    NECESSARY, NOT SUFFICIENT -- and that is the open question, which is also
    the Rikky question in its sharper form. **SEVEN** corpus files carry
    `no_test_restart` and are regrid-eligible, not six: Powerplay Hockey is
    the one this paragraph used to miss, and it ships `regrid: false` because
    it was never measured rather than because it was refused -- `--regrid` is
    not searchable by `fidelity_better`, so every adoption is hand-recorded
    and an unmeasured file is indistinguishable from a rejected one. Measured
    at v0.5.410 (melody, regrid off -> on): Arcade_Classics -0.01, Sigma_Seven
    -0.14, Rikky -0.79, Wiz **+0.84**, Powerplay **-2.87**, Sanxion -19.87,
    One_on_One -37.02. It is a continuum, and "four immune, two collapse" was
    an artefact of the missing seventh and of reading a per-FILE number: Wiz
    carries a voice at 0.79 while its file score improves.

    THREE CANDIDATE DISCRIMINATORS ARE DEAD, all measured at v0.5.410.
    **Dose**: compensating rows per 1000 song rows run Wiz 2.90, Arcade 3.73,
    Sigma_Seven 3.89, Sanxion 4.13, Powerplay 4.83, One_on_One 7.34, **Rikky
    13.18** -- Rikky takes the heaviest dose of all seven, 196 rows against
    One_on_One's 41, and is unharmed. **Per-call pitch movement**, at file
    level: Rikky has the most slides per attack (29.5) and is immune, while
    Sanxion has the FEWEST of everything (0.43 slides, 0.82 reversals, 48.5
    bend per attack) and collapses second-worst -- exactly backwards. **A
    harness subtune artefact**: the correspondence is the identity 0->0 and
    `startup_lag` is identical in both arms on all seven, so the two arms do
    compare the same music.

    AND THE TWO CASUALTIES DO NOT SHARE A PROXIMATE DAMAGE, though
    `no_test_restart` remains necessary for both. Sanxion's damaged voice has
    its pitches **97% the same** at ratio 0.55 -- spurious or missing note
    EVENTS, not misnaming -- where One_on_One's has pitches 40% the same and
    no constant shift beats it. Note also that `--regrid` moves our attack
    count toward the original's on all seven and exactly onto it on five,
    One_on_One included (543 -> 537 against 537) while its melody falls 37pp:
    the right notes, in the right number, with the wrong names.

    THE STANDING LEAD, unfalsified, is cross-voice pattern GEOMETRY. The
    compensation is chosen from voice 0's exclusive patterns and placed by
    voice 0's geometry, but the lengthening reaches all three channels -- so
    where the other voices share voice 0's pattern lengths it lands at a
    musically equivalent point, and where they do not it lands arbitrarily.
    Rikky's three voices are near-identical ([2,4,5,65,68,127] /
    [2,3,5,65,68,127] / [2,3,5,17,68,127]) and it absorbs 196 compensations;
    Sigma Seven's v0 and v1 are identical; One_on_One's damaged v2 is [17,65]
    against v0's [2,3,33,53,65,127] and is the worst. Falsify it by forcing
    compensation into a length-matched and a mismatched pattern on ONE file
    and seeing whether the effect follows the geometry rather than the file.
    Until then: do not adopt `--regrid` on a file carrying `no_test_restart`
    without measuring that file.

    **THE DISCRIMINATOR IS FOUND, AND IT IS NOT A PROPERTY OF THE FILE BUT OF
    WHAT `melody` SCORES** (v0.5.436). `melody` is a difflib ratio over the
    COLLAPSED attack sequence -- consecutive repeats removed, `compare()` at
    fidelity.py:828 -- so the cost of an attack being renamed depends entirely
    on its neighbours:

        inside a run   X X X  ->  X Y X   one collapsed note becomes THREE
        isolated       W X Y  ->  W Y Y   one substitution, possibly none

    So `--regrid` perturbs every file's attack grid, and that only costs
    anything where the perturbation SPLITS A RUN of repeated attacks. Measured
    as the collapsed-note count against the ORIGINAL's: without `--regrid`
    every file sits just above it (+2..+9), and with it the refused files'
    surplus GROWS while the adopted files' SHRINKS TOWARD ZERO --

        REFUSED   One_on_One +6 -> +24   Sanxion +6 -> +12   Powerplay +4 -> +6
        ADOPTED   Rikky +4 -> -1   Sigma_Seven +2 -> +1   Arcade +3 -> +1
                  Wiz +9 -> +3

    -- a separation by DIRECTION with no overlap, and the melody loss is
    monotone in the growth (+18 -> -37.0pp, +6 -> -19.9pp, +2 -> -2.9pp).
    Renames landing inside a run agree: 86 / 100 / 29 on the refused files
    against 4 / 14 / 10 / 4 on the adopted. This also explains why the RENAME
    RATE never separated them -- Wiz churns 127 renames and GAINS 0.8pp
    because its voice 0 alternates on 99% of consecutive pairs and has almost
    nothing to split, where One_on_One's voice 2 is 93 singles and 93 TRIPLES.
    It does not retire the cross-voice geometry lead above; geometry may well
    be what decides WHERE a compensation lands, and this says what it costs
    when it lands in a run.

    **THE POPULATION IS 17 REACHED / 5 REFUSED, NOT THE 18 / 6 THIS FILE AND
    CLAUDE.md BOTH RECORDED.** Re-measured at v0.5.436 by corpus byte-hash --
    convert every file on its shipped preset with `regrid` forced False and
    True, 83 of 83 converting -- `--regrid` moves 17 files, 12 are adopted,
    and the refusals are BMX_Kidz, IK_plus, One_on_One, Powerplay and Sanxion.
    Settled on that measurement, with `drift` from `fidelity.drift()`:

        IK_plus     melody 99.0 -> 99.4   surplus +6 -> -4   drift 8.85 -> 4.10
                    ADOPTED: the adopted signature on every column.
        BMX_Kidz    melody 100.0 -> 100.0 surplus +0 -> +0   drift -7.87 -> -7.87
                    REFUSED: the bytes move and NOTHING else does -- the drift
                    is identical to two decimals, so the compensation does not
                    reach this file's phase error at all. No upside to record.
        Sanxion     melody 96.6 -> 76.7   surplus +6 -> +12  drift 9.17 -> 4.42
                    REFUSED: drift more than halves and melody collapses 19.9pp
                    -- the option working as designed and destroying the score.
        One_on_One  melody 98.6 -> 61.6   surplus +6 -> +24  drift UNFITTABLE
                    REFUSED: with `--regrid` the offsets scatter 725 frames
                    about the fit over 2967, i.e. the two sides stop drifting
                    and start wandering; no rate describes them.
        Powerplay   melody 99.3 -> 96.4   surplus +4 -> +6   drift 7.90 -> 1.12
                    NOT SETTLED HERE -- a user adoption call carried by
                    `powerplay-regrid-refusal-rests-on-a-naming-artefact`.
                    Note for that decision: its drift improves SEVENFOLD.

    **A ROW GUARD FOR THE `--no-test-restart` CLASH IS REFUTED, measured at
    f0fd20c.** The proposal was to decline compensation on the rows where
    `--no-test-restart` owns frame 0. This schedule writes only into voice 0's
    exclusive patterns, so such a guard can inspect voice 0 and nothing else,
    and two counts close it: only **142 of 1107 lengthened rows (12.8%)** have
    a voice-0 note on the row after the lengthened one -- One_on_One 7 of 41,
    Sanxion 7 of 73, Powerplay 6 of 45 -- and the damaged voice is **v2** on
    One_on_One and **v1** on Sanxion, which no voice-0 test can see. Declining
    those rows would also cost the 13 adopters budget (Rikky 14 of 196) for a
    guard that cannot reach two of the three casualties. The cross-voice
    version is ill-defined for the reason the paragraph above gives.

    So the incompatibility is DOCUMENTED rather than guarded, and the
    discriminator is the collapsed-surplus DIRECTION below, which needs a
    trace. docs/OPTIONS.md § `--regrid` carries the whole account, including why no
    trace-free proxy exists.

    **`park` PAYS THE WHOLE CALLS THROUGH A LOOPING VOICE** (convert's
    `regrid_park`; off, every byte above is unchanged; `park_shift` rotates the
    rows its pairs take, see `_rotate_park_spots`). A voice whose orderlist
    is one pattern looped forever fires a pair in it once per loop, so it pays
    a steady `n / L` calls a row whatever voice 0 is playing; `_regrid_park`
    clones the pattern for that track and the budget above sees only what is
    left. Star_Paws (voice 1, 65 rows, 2 pairs): 2.047 of 2.047 calls owed per
    loop, the voice-0 remainder is 3.4 calls a pass, and the index-paired
    attack offset goes -12/+1 -> -1/+1 frames (measured at 5c5e0c0).
    """
    groups = len(tracks) // 3
    if groups != len(bases) or groups != len(deficits):
        raise ValueError(f"{groups} subtune(s) but {len(bases)} base(s) "
                         f"and {len(deficits)} deficit(s)")

    # Which subtunes reach each pattern, and therefore whose clock the
    # restore would have to name -- and how often each pattern is PLAYED,
    # which is the quantity the budget below is denominated in. A pattern
    # played five times delivers its compensation five times; budgeting it
    # once over-supplies by exactly that factor, which is how the first
    # version of this turned a 15-frame deficit into a 16-frame surplus.
    # **`plays` IS BUILT AND NEVER READ, AND THE DEFECT ITS OWN COMMENT
    # DESCRIBES IS THEREFORE LIVE** (found at v0.5.453, chasing BMX_Kidz).
    # The debt below accumulates PER ORDERLIST ENTRY, which is right -- every
    # play raises its own fraction. But it is spent with
    # `want[pat] = max(want.get(pat, 0), n)`, which writes `n` rows into the
    # PATTERN once, and a pattern is then PLAYED `plays[pat]` times. So the
    # delivery is `n * plays[pat]` while `acc` was debited about `n`.
    #
    # It bites in proportion to how CONCENTRATED a subtune's exclusive
    # patterns are and how often they replay. Measured -- debt in calls
    # against compensation actually delivered:
    #
    #     BMX_Kidz     46.28 ->  172   **3.72x**   4 patterns, plays 12/6/6/1
    #     After_8     179.95 ->  179     0.99x    34 patterns, plays mostly 1-3
    #     Monty       145.21 ->  163     1.12x    49 patterns
    #     Rikky       250.35 ->  251     1.00x    34 patterns
    #     Sanxion     142.64 ->  149     1.04x    28 patterns
    #
    # The twelve adopters land at 0.99-1.12x because they spread the
    # compensation over dozens of patterns played once or twice, so
    # `n * plays == n` to within rounding and nobody noticed. BMX_Kidz writes
    # into FOUR patterns played 12, 6, 6 and 1 times, and its drift goes
    # -7.81 -> **+44.88** at `-t 180` (at `-t 60` it reads -7.87 -> -7.87
    # unchanged, which is why this looked like "regrid moves the bytes and
    # not the drift" for two sessions -- the short window hid an
    # over-correction, not an absence).
    #
    # THE FIX IS NOT SHIPPED HERE and the reason is blast radius rather than
    # difficulty: debiting `n * plays[pat]`, or capping `n` so that
    # `n * plays[pat] <= acc`, changes the bytes of all 17 reached files --
    # including the 12 whose adoption was MEASURED under this arithmetic, so
    # every one of those decisions would need re-searching and both fidelity
    # artefacts regenerating. That wants a task declaring presets.json,
    # docs/FIDELITY.md and build/fidelity.json; see
    # `regrid-over-supplies-a-subtune-whose-exclusive-patterns-replay`.
    # `tests/test_regrid.py` carries an xfail(strict=True) for the correct
    # behaviour, so whoever fixes it is told to drop the marker.
    if unshare_rest:
        _regrid_unshare_rest(patterns, tracks, groups)
    reach: dict = {}
    where: dict = {}
    plays: dict = {}
    for k in range(groups):
        for ti in range(3 * k, 3 * k + 3):
            if ti >= len(tracks):
                continue
            operand = False
            for entry in tracks[ti]:
                if operand:
                    operand = False
                elif entry == GT_ORDER_RESTART:
                    operand = True
                elif entry < GT_COMMAND_FLOOR:
                    reach.setdefault(entry, set()).add(k)
                    where.setdefault(entry, set()).add((k, ti - 3 * k))
                    plays[entry] = plays.get(entry, 0) + 1

    # THE BUDGET IS PER SUBTUNE, over that subtune's own orderlist, and it
    # only spends patterns that subtune has to itself. A pattern several
    # subtunes play delivers its compensation inside every one of their
    # timelines, so budgeting it against its total play count over-supplies
    # whichever subtune plays it least -- measured on Monty, that turned a
    # 15-frame deficit into a 24-frame surplus, the same size of error in the
    # other direction. An exclusive pattern is the only one whose deliveries
    # a single subtune's debt can account for.
    plan: dict = {}
    parked = 0
    for k in range(groups):
        d = deficits[k]
        base = bases[k]
        if d <= 0:
            continue
        if park:
            # The whole calls a looping voice can carry, before voice 0 is
            # asked for any; see `_regrid_park`.
            d, n_parked = _regrid_park(patterns, tracks, k, base, d,
                                       multiplier, park_shift)
            parked += n_parked
            if d <= 0:
                continue
        # ONE VOICE ONLY. `CMD_SETTEMPO` under $80 sets all three channels
        # (gplay.c:494), so a compensating row placed in each of the three
        # voices' patterns lengthens the same row three times -- measured, a
        # 15-frame deficit became a 21-frame surplus, and the 2.4x is the
        # three voices minus what the occupied-column check declined. The
        # debt is one subtune's, so the schedule that pays it is one voice's.
        # `full_debt` budgets every PLAY (packed repeats expanded) and
        # charges only rows the writer places; without it the budget is the
        # one the -S1 adopters were measured under. See `_regrid_order`,
        # `_regrid_spots` and convert's `regrid_full_debt`.
        order = (_regrid_order(tracks[3 * k], len(patterns),
                               full_debt or per_play or prepay > 0)
                 if 3 * k < len(tracks) else [])
        if not order:
            continue
        # Exclusive to this subtune AND to this voice: a pattern voice 1 also
        # plays would deliver the same row twice inside one subtune.
        exclusive = {p for p in set(order)
                     if reach.get(p) == {k} and where.get(p) == {(k, 0)}}
        if per_play or prepay > 0:
            # Debited at the play that delivers it, over every play; see
            # `_regrid_per_play`. The walk below is left byte for byte.
            # `prepay` implies this walk, as `per_play` implies the full one.
            for pat, n in _regrid_per_play(patterns, order, exclusive,
                                           d * multiplier,
                                           prepay=prepay).items():
                plan[pat] = (base, n)
            continue
        # Error diffusion along the orderlist: every played row adds its own
        # fraction of a call to the debt, and only an exclusive pattern can
        # pay it. The debt a shared pattern raises is carried forward rather
        # than dropped, so the exclusive ones absorb the whole subtune's
        # deficit and the rate stays right on average.
        # **How often THIS subtune's voice 0 plays each pattern**, which is
        # the quantity the budget is denominated in. A row written into a
        # pattern fires once per PLAY, so `n` rows in a pattern played `p`
        # times deliver `n * p` calls of compensation -- and until v0.5.455
        # the debit was `n`, so a replayed pattern over-supplied by exactly
        # `p`. `plays` above counts every subtune and voice; this counts the
        # orderlist actually being budgeted, and for an `exclusive` pattern
        # (reach == {k} and where == {(k, 0)}) the two agree by construction.
        order_plays: dict = {}
        for pat in order:
            order_plays[pat] = order_plays.get(pat, 0) + 1
        acc = 0.0
        want: dict = {}
        placed: dict = {}
        for pat in order:
            rows = len(patterns[pat]) // 4
            acc += d * rows * multiplier
            # `rows` counts the GT_END_PATTERN row, so the last MUSICAL
            # row is rows - 2 and a lengthened row needs rows - 3 at the
            # latest: its restore must be a real row, not the end marker,
            # or the raised tempo leaks into whatever plays next.
            if pat in exclusive and acc >= 1.0 and rows >= 4:
                # **Buy rows for every play at once, and pay for every play.**
                # `prev` is what this pattern already carries, so only the
                # INCREMENT is charged -- which keeps the error diffusion the
                # comment above describes (a later visit can still raise the
                # count as the debt grows) while making delivery and debit the
                # same quantity. `int(acc / p)` is what the accumulator can
                # afford across all `p` plays; where it is 0 the row is simply
                # not bought yet and the debt carries forward, exactly as a
                # shared pattern's does.
                #
                # **Pay for what is PLACED, not for what is bought.** The
                # writer may decline a spot (command column full, no clean
                # pair to shift to) or collapse two spots onto one row, and a
                # debit for a row that is never written makes the debt it
                # stood for vanish -- the carry-forward above only works if
                # an unplaceable row leaves its debt in `acc`. `got` is what
                # the current buy places (`_regrid_spots`, the writer's own
                # placement on a copy); the largest buy whose increment the
                # accumulator can afford is taken, and nothing is charged if
                # no buy places more than `got`. Only under `full_debt`;
                # without it a buy is charged in full, placed or not.
                p = max(1, order_plays.get(pat, 1))
                prev = want.get(pat, 0)
                got = placed.get(pat, 0)
                afford = int(acc / p)
                top = min(prev + afford, max(1, (rows - 3) // 2))
                if not full_debt:
                    if top > prev:
                        want[pat] = top
                        acc -= (top - prev) * p
                    continue
                for n in range(top, prev, -1):
                    w = len(_regrid_spots(patterns[pat], n, rows)[0])
                    if got < w <= got + afford:
                        want[pat], placed[pat] = n, w
                        acc -= (w - got) * p
                        break
        for pat, n in want.items():
            plan[pat] = (base, n)

    written, skipped, shifted = parked, 0, 0
    for pat, (base, n) in plan.items():
        rows = len(patterns[pat]) // 4
        spots, skips = _regrid_spots(patterns[pat], n, rows)
        skipped += skips
        for r, moved in spots:
            shifted += moved
            row, nxt = r * 4 + 2, (r + 1) * 4 + 2
            patterns[pat][row], patterns[pat][row + 1] = CMD_SETTEMPO, base + 1
            patterns[pat][nxt], patterns[pat][nxt + 1] = CMD_SETTEMPO, base
            written += 1
    if log:
        log(f"Re-grid.................: {written} compensating row(s) in "
            f"{len(plan)} pattern(s) for a fractional row"
            + (f", {parked} of them in a looping voice's own pattern"
               if parked else "")
            + (f", {shifted} shifted off an occupied command column"
               if shifted else "")
            + (f", {skipped} skipped (command column in use)" if skipped else ""))
    return written


def _first_pass_rows(patterns: List[List[int]], track: List[int]) -> int:
    """Musical rows one pass of an orderlist plays, repeats expanded, up to
    its restart marker."""
    total = 0
    operand = False
    times = 1
    for entry in track:
        if operand:
            break
        if entry == GT_ORDER_RESTART:
            break
        if GT_REPEAT <= entry < GT_TRANSPOSE_DOWN:
            times = entry - GT_REPEAT + 1
        elif entry < GT_COMMAND_FLOOR and entry < len(patterns):
            rows = 0
            for r in range(len(patterns[entry]) // 4):
                if patterns[entry][r * 4] == GT_END_PATTERN:
                    break
                rows += 1
            total += rows * times
            times = 1
    return total


# A pair no row of its pattern can carry (every command column taken) is asked
# of the voice's next play instead of being dropped: a dropped pair leaves the
# subtune one frame early for good (Trans-Atlantic, five of them between frames
# 9380 and 11190, then five more each lap).
REGRID_CARRY_SKIPPED = True
# Where the clones pass `MAX_PATTERNS`, one clone of every pattern they leave
# unplayed is written over it (`_regrid_reuse`).
REGRID_REUSE_SLOTS = True
_OVER_BUDGET = 0x1000           # a clone's number until its slot is known


def _regrid_reuse(patterns: List[List[int]], tracks: List[List[int]],
                  over: List[tuple]) -> bool:
    """Number the clones `regrid_phase_tempos` made past the budget, `over`
    being `(source, body)` each and `_OVER_BUDGET + j` their places in the
    orderlists. A source no orderlist names any more gives its slot to its
    first clone: the same rows but for the command column, so every table
    keyed by pattern number still reads true. False, and nothing written,
    where that is still more than `MAX_PATTERNS`."""
    named = {b for t in tracks for b in t[:t.index(GT_ORDER_RESTART)
                                          if GT_ORDER_RESTART in t else None]}
    slot: List[int] = []
    taken: Set[int] = set()
    fresh = len(patterns)
    for source, _body in over:
        if source in named or source in taken:
            slot.append(fresh)
            fresh += 1
        else:
            slot.append(source)
            taken.add(source)
    if fresh > MAX_PATTERNS:
        return False
    for at, (_source, body) in zip(slot, over):
        if at < len(patterns):
            patterns[at] = body
        else:
            patterns.append(body)
    for t in tracks:
        t[:] = [slot[b - _OVER_BUDGET] if b >= _OVER_BUDGET else b for b in t]
    return True


def _schedule_period(sched: List[int], limit: int) -> Optional[int]:
    """The fewest rows after which `sched` repeats from its first row, or
    None where that is past `limit` or past half of what was asked for."""
    for p in range(1, min(limit, len(sched) // 2) + 1):
        if all(a == b for a, b in zip(sched, sched[p:])):
            return p
    return None


def _regrid_phase_park(patterns: List[List[int]], tracks: List[List[int]],
                       k: int, base: int, multiplier: int, schedule_of,
                       log=None) -> Optional[int]:
    """`regrid_phase` through a voice that loops ONE pattern (`regrid_park`
    and `regrid_phase` together): the long rows where the original puts them,
    for every pass. Returns the pairs written, or None to leave the subtune
    to the voice-0 walk.

    The looping voice plays the same rows again and again while the original's
    skip counter runs free, so its one pattern cannot say where a loop's long
    row is (`_regrid_park` spreads the pairs and picks a rotation). Its
    ORDERLIST can: one clone per distinct set of long rows, for as many loops
    as it takes the loop and the schedule to come round together, then
    restart. Star_Paws: the schedule repeats every 127 rows (two 3-frame rows
    under `DEC $B712 / BPL / LDA #$7F`), voice 1 loops 64 rows, so 127 loops
    are exact for ever, and tempo is global so they pay for all three voices.
    """
    for v in (1, 2):
        ti = 3 * k + v
        if ti >= len(tracks):
            continue
        track = tracks[ti]
        p = _loop_pattern(track)
        if p is None or p >= len(patterns):
            continue
        at = track.index(p)
        if at != len(track) - 3:
            continue
        head = at - 1 if at and GT_REPEAT <= track[at - 1] < GT_TRANSPOSE_DOWN else at
        total = len(patterns[p]) // 4
        loop = _regrid_rows(patterns[p])
        room = MAX_TRACK_LEN - head - 3
        if loop < 4 or room < 1:
            continue
        sched = schedule_of(k, 2 * loop * room)
        if not sched or min(sched) * multiplier != base:
            return None
        period = _schedule_period(sched, loop * room)
        if period is None:
            continue
        loops = next((n for n in range(1, room + 1) if n * loop % period == 0),
                     None)
        if loops is None:
            continue
        clones: dict = {}
        order: List[int] = []
        new: List[List[int]] = []
        carry: List[int] = []
        written = 0
        for i in range(loops):
            want = carry + [r for r in range(loop)
                            if sched[i * loop + r] * multiplier > base]
            carry = []
            work = list(patterns[p])
            placed = []
            for r0 in want:
                # Row 0 is the clock's and the restore stays inside the
                # pattern, so an edge row is asked one row in; only then is
                # the search for another one (which skips the row asked).
                r = max(1, min(r0, total - 3))
                if not (work[r * 4 + 2] == 0
                        and work[(r + 1) * 4 + 2] == 0
                        and not _inherits_continuous_effect(work, r)):
                    r = _shifted_regrid_spot(work, r, total)
                if r is None:
                    carry.append(0)
                    continue
                work[r * 4 + 2], work[r * 4 + 3] = (CMD_SETTEMPO,
                                                    base + multiplier)
                work[(r + 1) * 4 + 2], work[(r + 1) * 4 + 3] = CMD_SETTEMPO, base
                placed.append(r)
            written += len(placed)
            key = tuple(sorted(placed))
            if not key:
                order.append(p)
                continue
            if key not in clones:
                clones[key] = len(patterns) + len(new)
                new.append(work)
            order.append(clones[key])
        if carry or len(patterns) + len(new) > MAX_PATTERNS:
            continue
        patterns.extend(new)
        track[:] = track[:head] + order + [GT_ORDER_RESTART, head]
        if log:
            log(f"Re-grid (phase).........: {written} compensating row(s) in "
                f"{len(new)} cloned pattern(s) of voice {v + 1}'s "
                f"{loop}-row loop, {loops} loop(s) to the schedule's "
                f"{period}-row period")
        return written
    return None


def regrid_phase_tempos(patterns: List[List[int]], tracks: List[List[int]],
                        bases: List[int], schedule_of, log=None,
                        multiplier: int = 1, park: bool = False,
                        over: Optional[List[tuple]] = None,
                        unpaired: Optional[List[int]] = None,
                        near_slide: bool = False) -> tuple:
    """`regrid` with the extra frames on the ROWS THE ORIGINAL PUT THEM ON.

    `regrid_tempos` spends a fractional row's debt as `n` evenly spread pairs
    in every pattern, which keeps the RATE and gives up the PHASE: the
    original's extra frame comes off a free-running counter (IK+: an outer
    gate of 113 calls, `goatwriter.step_durations`), so the row that takes it
    depends on where in the song a pattern is played, and a pattern played at
    four different phases needs four different pairs. Measured on IK_plus
    over 180 s, voice 0's 60 plays of 15 patterns have 2-4 distinct sets of
    lengthened rows per pattern (pattern 0: 7 sets in 23 plays), so any
    pattern-global schedule leaves voice 0 and voice 1 attacks scattered
    -5..+1 frames from the original's (voice 1: 274 of 975 exact) and with
    them every voice-2 SFX drum tick riding a row start.

    `schedule_of(k, rows)` is subtune `k`'s frames per row for its first
    `rows` rows (or None to leave the subtune to `regrid_tempos`). Voice 0's
    orderlist is
    walked play by play; the plays whose rows include a lengthened one get
    their own CLONE of the pattern with the pair on that row (or on the
    nearest clean pair, `_shifted_regrid_spot`, when the command column there
    is in use), identical plays share a clone, and a `$Dn P` repeat is
    unrolled only where its plays differ. Tempo is global, so one voice's
    column pays for all three, and a private clone cannot double-deliver the
    way a shared pattern would. The walk stops at the restart marker: the
    second pass of a looping song starts at another phase and is left as
    the first pass wrote it. Returns `(pairs written, subtunes handled)`;
    `unpaired` receives the plays left without their pair.

    `near_slide`: a pair whose own row holds a command goes inside the run of
    slide cells there (`_slide_covered_regrid_spot`) where that is nearer than
    the clean spot, not only where there is no clean one: the slide runs on
    through it, and every row between the place and the clean spot starts a
    frame off the original's.

    **Past the budget the clock comes first.** A play whose clone does not
    fit under `MAX_PATTERNS` used to keep the plain pattern, and each one left
    the subtune a frame early for good: Auf_Wiedersehen_Monty wants 89 clones
    on 155 patterns, had room for 53, and lost 58 of its 139 pairs from
    minute three on. 40 of its 50 sources are then named by nothing, so the
    walk is done again with the clones collected in `over` and
    `_regrid_reuse` writes one clone of each such source over it: 204
    patterns, every pair played. A song whose clones fit never gets there.

    **A ROW IS A NUMBER OF CALLS AND THE SCHEDULE IS IN FRAMES.** At
    `multiplier` calls a frame the lengthened row is `base + multiplier`
    calls, and a row is lengthened where its frames times `multiplier` pass
    `base`. Star_Paws (-S2, two-frame rows under an outer gate of 128) has
    3-frame rows at 2, 65, 129, 192 ...: 6 calls among 4s. Above 1x a subtune
    whose `base` is not `multiplier` times its shortest row is left to
    `regrid_tempos`, since no row of it would be the steady one.
    """
    before = [list(t) for t in tracks]
    had = len(patterns)
    lost = 0                         # plays left without their pair
    said: List[str] = []
    tell, log = log, said.append
    written = shifted = skipped = made = carried = parked = 0
    done = []
    for k in range(len(bases)):
        ti = 3 * k
        if ti >= len(tracks):
            continue
        if park and schedule_of(k, 1):
            got = _regrid_phase_park(patterns, tracks, k, bases[k],
                                     multiplier, schedule_of, log)
            if got is not None:
                parked += got
                done.append(k)
                continue
        need = _first_pass_rows(patterns, tracks[ti])
        sched = schedule_of(k, need) if need else None
        if not sched:
            continue
        base = bases[k]
        if multiplier > 1 and min(sched) * multiplier != base:
            continue
        long = base + multiplier
        track = tracks[ti]
        out: List[int] = []
        newpos: List[int] = []
        fixups: List[tuple] = []
        clones: dict = {}
        operand = False
        times = 1
        rep_at = None
        row = 0
        stop = False
        extra_patterns = 0
        carry: List[int] = []
        for i, entry in enumerate(track):
            newpos.append(len(out))
            if operand:
                operand = False
                fixups.append((len(out), entry))
                out.append(entry)
            elif stop:
                out.append(entry)
            elif entry == GT_ORDER_RESTART:
                operand = True
                stop = True
                out.append(entry)
            elif GT_REPEAT <= entry < GT_TRANSPOSE_DOWN:
                times = entry - GT_REPEAT + 1
                rep_at = i
            elif entry < GT_COMMAND_FLOOR and entry < len(patterns):
                n = times if rep_at == i - 1 else 1
                total_rows = len(patterns[entry]) // 4
                musical = 0
                for r in range(total_rows):
                    if patterns[entry][r * 4] == GT_END_PATTERN:
                        break
                    musical += 1
                chosen: List[int] = []
                for _ in range(n):
                    req = [r for r in range(musical)
                           if row + r < len(sched)
                           and sched[row + r] * multiplier > base]
                    if carry:
                        # A lengthened row that fell on a pattern too short
                        # to hold a pair (I_Ball's one-row connector, pattern
                        # 8) is asked of the NEXT play, at its first row the
                        # guards allow, rather than dropped: a dropped pair
                        # is one frame the row grid never gets back.
                        req = req + [max(g - row, 0) for g in carry]
                        carry = []
                    short = req and musical < 4
                    if short:
                        carry = [row + r for r in req]
                    row += musical
                    placed = []
                    if req and musical >= 4:
                        work = list(patterns[entry])
                        for r in req:
                            r0 = r
                            if not (1 <= r <= total_rows - 3
                                    and work[r * 4 + 2] == 0
                                    and work[(r + 1) * 4 + 2] == 0
                                    and not _inherits_continuous_effect(work, r)):
                                r = _shifted_regrid_spot(work, r, total_rows)
                                if r is not None and near_slide:
                                    # A slide's own row at the place is
                                    # nearer the clock than a clean one off it.
                                    s = _slide_covered_regrid_spot(
                                        work, r0, total_rows)
                                    if s is not None and (abs(s - r0)
                                                          < abs(r - r0)):
                                        r = s
                                if r is None:
                                    r = _slide_covered_regrid_spot(
                                        work, r0, total_rows)
                                if r is None and REGRID_CARRY_SKIPPED:
                                    carry.append(row - musical + r0)
                                    carried += 1
                                    continue
                                if r is None:
                                    skipped += 1
                                    continue
                            shifted += r != r0
                            work[r * 4 + 2], work[r * 4 + 3] = CMD_SETTEMPO, 1
                            work[(r + 1) * 4 + 2], work[(r + 1) * 4 + 3] = (
                                CMD_SETTEMPO, 1)
                            placed.append(r)
                    key = (entry, tuple(sorted(placed)))
                    if not placed:
                        chosen.append(entry)
                    elif key in clones:
                        chosen.append(clones[key])
                    elif over is not None or len(patterns) < MAX_PATTERNS:
                        clone = list(patterns[entry])
                        for r in key[1]:
                            clone[r * 4 + 2], clone[r * 4 + 3] = (
                                CMD_SETTEMPO, long)
                            clone[(r + 1) * 4 + 2], clone[(r + 1) * 4 + 3] = (
                                CMD_SETTEMPO, base)
                        if over is None:
                            patterns.append(clone)
                            clones[key] = len(patterns) - 1
                        else:
                            over.append((entry, clone))
                            clones[key] = _OVER_BUDGET + len(over) - 1
                        chosen.append(clones[key])
                        written += len(key[1])
                        made += 1
                    else:
                        chosen.append(entry)
                        extra_patterns += 1
                if rep_at == i - 1:
                    newpos[rep_at] = len(out)
                    newpos[i] = len(out)
                if n > 1 and len(set(chosen)) == 1:
                    out.append(GT_REPEAT + n - 1)
                    out.append(chosen[0])
                else:
                    out.extend(chosen)
                times, rep_at = 1, None
            else:
                out.append(entry)
        if len(out) >= MAX_TRACK_LEN:
            if log:
                log(f"Re-grid (phase).........: subtune {k} orderlist would be "
                    f"{len(out)} bytes -- left to the pattern-global schedule")
            continue
        newpos.append(len(out))
        for at, old in fixups:
            if old < len(newpos):
                out[at] = newpos[old]
        track[:] = out
        done.append(k)
        lost += extra_patterns
        if log and extra_patterns:
            log(f"Re-grid (phase).........: {extra_patterns} play(s) past the "
                f"pattern budget left without their pair")
    if log and (written or not parked):
        log(f"Re-grid (phase).........: {written} compensating row(s) in "
            f"{made} cloned pattern(s) at the original's own rows"
            + (f", {shifted} shifted off an occupied command column"
               if shifted else "")
            + (f", {skipped} skipped (command column in use)" if skipped else "")
            + (f", {carried} asked of the next play (command column in use)"
               if carried else ""))
    if lost and REGRID_REUSE_SLOTS:
        capped = [list(t) for t in tracks]
        clones_ = patterns[had:]
        del patterns[had:]
        for t, old in zip(tracks, before):
            t[:] = old
        lines: List[str] = []
        extra: List[tuple] = []
        got = regrid_phase_tempos(patterns, tracks, bases, schedule_of,
                                  lines.append, multiplier, park, extra,
                                  near_slide=near_slide)
        if _regrid_reuse(patterns, tracks, extra):
            said = lines + [
                f"Re-grid (phase).........: {had + len(extra) - len(patterns)}"
                f" of them written over a pattern nothing else plays, "
                f"{len(patterns)} patterns"]
            (written, done), parked = got, 0
            lost = 0
        else:
            patterns += clones_
            for t, old in zip(tracks, capped):
                t[:] = old
    for line in said if tell else ():
        tell(line)
    if unpaired is not None:
        unpaired.append(lost)
    return written + parked, done


def first_rows_tempos(patterns: List[List[int]], tracks: List[List[int]],
                      k: int, base: int, deltas: dict, log=None) -> int:
    """Give subtune `k`'s first rows the lengths the original's gate gives
    them (`goatwriter.call_phase.first_row_deltas`).

    `deltas` is `{row: calls to add}` for rows of voice 0's FIRST pattern play.
    That play gets its own CLONE of the pattern -- a pattern the orderlist
    plays again, or another subtune shares, must keep the steady rows -- with
    `CMD_SETTEMPO base + delta` on each named row and `base` on the row after
    the last of a run. Row 0 already carries the subtune's `CMD_SETTEMPO base`
    (`apply_tempos`) and its data is replaced; any other row needs a free
    command column and no running 1XY-4XY to cancel, and a row that cannot be
    written declines the WHOLE subtune rather than half of a correction (a
    first row lengthened without its restore would lengthen every row after
    it). Declined too where the first pattern is under a `$Dn` repeat or the
    rows run past its musical end. Returns the rows written.
    """
    ti = 3 * k
    if ti >= len(tracks) or not deltas:
        return 0
    track = tracks[ti]
    at = next((i for i, e in enumerate(track)
               if e == GT_ORDER_RESTART or e < GT_COMMAND_FLOOR
               or GT_REPEAT <= e < GT_TRANSPOSE_DOWN), None)
    if at is None or track[at] >= GT_COMMAND_FLOOR or track[at] >= len(patterns):
        return 0
    if at > 0 and GT_REPEAT <= track[at - 1] < GT_TRANSPOSE_DOWN:
        return 0
    entry = track[at]
    work = list(patterns[entry])
    total = len(work) // 4
    musical = next((r for r in range(total) if work[r * 4] == GT_END_PATTERN),
                   total)
    last = max(deltas)
    if last + 1 >= musical or len(patterns) >= MAX_PATTERNS:
        return 0
    cur = base
    wrote = 0
    for r in range(min(deltas), last + 2):
        want = base + deltas.get(r, 0)
        if want == cur and r != 0:
            continue
        if r == 0:
            if work[2] != CMD_SETTEMPO:
                return 0
        elif work[r * 4 + 2] != 0 or _inherits_continuous_effect(work, r):
            return 0
        work[r * 4 + 2], work[r * 4 + 3] = CMD_SETTEMPO, want
        cur = want
        wrote += 1
    patterns.append(work)
    track[at] = len(patterns) - 1
    if log:
        log(f"First rows..............: subtune {k} rows "
            f"{sorted(deltas)} {sorted(set(deltas.values()))} call(s) in "
            f"cloned pattern {len(patterns) - 1} (the gate's power-on phase)")
    return wrote


# Moves `_regrid_per_play`'s repair may apply before it stops: each one lowers a
# pattern and re-spends the room, and the Star_Paws case needs 12 of them.
_REPAIR_ITERATIONS = 64

# `_regrid_per_play`'s prepay search: troughs it may lift, and the most window
# starts and lift sizes it tries per trough (each try is one greedy pass).
_PREPAY_TROUGHS = 4
_PREPAY_GRID = 24


def _regrid_per_play(patterns: List[List[int]], order: List[int],
                     exclusive: set, owed_per_row: float,
                     repair: bool = True, prepay: float = 0.0) -> dict:
    """`regrid_per_play`'s schedule, `{pattern: n}` for one subtune's voice 0.

    **A ROW IS DEBITED AT THE PLAY THAT DELIVERS IT.** The budget walk in
    `regrid_tempos` charges a pattern for all `p` of its plays at the visit
    that buys the row, but a pattern's bytes are global, so the timeline it
    walks is not the song's. The `p - 1` later deliveries are paid before
    they happen, so the walk withholds rows elsewhere and the song runs early
    until they arrive. And a count raised on a later visit is delivered at
    the EARLIER plays too, which the walk has already passed, so the song
    runs late until the debt catches up. Measured at 39b5de2 under presets
    with `regrid_full_debt` (calls delivered minus owed along voice 0, row by
    row, one pass), the late excursion peaks at Bangkok_Knights +16.90,
    Nineteen +5.27 and Auf_Wiedersehen_Monty +2.46 calls.

    Here the voice-0 orderlist, every play expanded (`_regrid_order` with
    repeats), is one ledger: `delivered - owed` after each play, with every
    row booked at every play that fires it. The plays are walked in order.
    At each play of an exclusive pattern its count may rise by the largest
    increment that keeps the ledger at or below zero AT EVERY PLAY from the
    pattern's first play on. That includes past plays, because they deliver
    the raised count as well. So at a play boundary the conversion is never
    late against its own debt (those three peaks become +0.63, +0.50 and
    +0.54, all of it inside a pattern). A debt nothing can pay under that
    rule carries forward. As under `regrid_full_debt`, only rows the writer
    places are booked (`_regrid_spots` on a copy), and the pattern's geometry
    caps the count.

    **THE FORWARD PASS IS GREEDY, AND THAT COST SOME FILES THEIR DEBT.** A
    pattern that buys at one visit and replays a few plays later can pay the
    backlog twice over at the replay. After that, the patterns first played in
    between have no room left at that point, and the debt after it has
    nowhere to go. Star_Paws (-S2, `regrid` forced) was paid 135 of the
    147.28 calls a pass owes, against 147 under `regrid_full_debt`: patterns
    33-38 play twice in a row, and pattern 33's second play is what shut out
    34-38. Single-pattern least-squares moves found nothing, and neither did
    capping one pattern and re-running the pass (the shortfall only moved
    to the next pattern). What does find it is a pair move: **lower one
    pattern, then re-spend its room on the others** -- see the repair below.
    It runs only where the pass ends a call or more short, so a file the pass
    already pays within a call is byte for byte what it was. `repair=False`
    is the bare pass, kept so a test can show the difference.

    **`prepay` LIFTS THE CEILING ABOVE ZERO** (convert's `regrid_prepay`, in
    calls; 0 is everything above, byte for byte). At or below zero the ledger
    is one-sided: never late, so early on average, and a run of plays with no
    free command pair (Star_Paws' patterns 57-64) dives it with nothing to
    pay until the pattern after. With `prepay` the ceiling is `prepay` at
    every boundary but the last, so one pass still never delivers more than
    it owes, and the deepest trough is prepaid over a window; see the comment
    at the search.
    """
    owed = 0.0
    start: List[float] = []
    plays_at: dict = {}
    for i, pat in enumerate(order):
        owed += owed_per_row * (len(patterns[pat]) // 4)
        start.append(-owed)
        plays_at.setdefault(pat, []).append(i)
    # The ledger's ceiling: 0 at every play boundary, or `prepay` calls at every
    # boundary but the last. The last stays at 0 so the pass as a whole never
    # delivers more than it owes -- a looped song would otherwise integrate the
    # surplus. `prepay=0` is the original rule, byte for byte.
    ceil: List[float] = [float(prepay)] * len(order)
    if ceil:
        ceil[-1] = 0.0

    def fired(idx: List[int]):
        """(play s, plays of the pattern up to and including s), for every s
        from the pattern's first play on."""
        k = 0
        for s in range(idx[0], len(order)):
            while k < len(idx) and idx[k] <= s:
                k += 1
            yield s, k

    spots_of: dict = {}

    def placed_rows(pat: int, n: int, rows: int) -> int:
        key = (pat, n)
        if key not in spots_of:
            spots_of[key] = len(_regrid_spots(patterns[pat], n, rows)[0])
        return spots_of[key]

    def greedy(ceil: List[float]):
        """The forward pass under `ceil`: `(ledger, want, placed)`."""
        ledger = list(start)
        want: dict = {}
        placed: dict = {}
        for pat in order:
            rows = len(patterns[pat]) // 4
            # `rows` counts the GT_END_PATTERN row; see `regrid_tempos`.
            if pat not in exclusive or rows < 4:
                continue
            idx = plays_at[pat]
            room = min((ceil[s] - ledger[s]) / k for s, k in fired(idx))
            afford = int(room + 1e-9)        # a negative room truncates to 0
            if afford < 1:
                continue
            prev, got = want.get(pat, 0), placed.get(pat, 0)
            top = min(prev + afford, max(1, (rows - 3) // 2))
            for n in range(top, prev, -1):
                w = placed_rows(pat, n, rows)
                if got < w <= got + afford:
                    want[pat], placed[pat] = n, w
                    for s, k in fired(idx):
                        ledger[s] += (w - got) * k
                    break
        return ledger, want, placed

    ledger, want, placed = greedy(ceil)
    if prepay > 0:
        # **PREPAY THE TROUGH.** A run of plays no compensating row can be
        # written into (a command column full of tie cells, or a pattern a
        # voice 1/2 also plays) raises debt that nothing in the run can pay, so
        # the ledger dives and the pattern after it pays it all at once --
        # Star_Paws' patterns 57-64, 31 plays, dive 20 calls (10 frames) and
        # pattern 65 pays 22 rows straight after. The flat ceiling above cannot
        # help: a row bought in a pattern raises the ledger at EVERY later play,
        # so the ceiling has to be lifted over the whole stretch from that
        # pattern to the recovery, and a lift over the whole pass shifts the
        # song instead (columns fall; see docs/OPTIONS.md). So: find the
        # deepest trough, lift the ceiling by `x` over plays `a` .. recovery,
        # and keep the (a, x) that leaves the smallest excursion in either
        # direction, ties to the LATER window and the smaller lift. Repeated
        # while it improves; bounded below.
        span = [float(len(patterns[p]) // 4) for p in order]

        def worst(led: List[float]) -> float:
            # Rows spent away from `prepay`, in call-rows: a lift pays only if
            # the trough it removes outweighs the plateau it adds.
            return round(sum(w * abs(v - prepay)
                             for w, v in zip(span, led)), 6)

        firsts = sorted({plays_at[p][0] for p in plays_at
                         if p in exclusive and len(patterns[p]) // 4 >= 4})
        for _ in range(_PREPAY_TROUGHS):
            t = min(range(len(ledger)), key=ledger.__getitem__)
            if -ledger[t] <= prepay:
                break
            e = next((i for i in range(t + 1, len(ledger))
                      if ledger[i] >= -prepay), len(ledger) - 1)
            starts = [f for f in firsts if f <= t]
            step_a = max(1, -(-len(starts) // _PREPAY_GRID))
            step_x = max(1, -(-int(-ledger[t]) // _PREPAY_GRID))
            cur = worst(ledger)
            best = None
            for a in sorted(set(starts[::step_a] + starts[-1:])):
                for x in range(step_x, int(-ledger[t]) + 1, step_x):
                    c = list(ceil)
                    for i in range(a, min(e + 1, len(c) - 1)):
                        c[i] += x
                    res = greedy(c)
                    key = (worst(res[0]), -a, x)
                    if key[0] < cur and (best is None or key < best[0]):
                        best = (key, c, res)
            if best is None:
                break
            _, ceil, (ledger, want, placed) = best
    if not repair or ledger[-1] > -1.0:
        return want

    # **REPAIR: WHEN THE PASS ENDS A CALL OR MORE SHORT, RE-SPEND.** The
    # ledger is linear in each pattern's placed-row count `w`, so the pass
    # above is a greedy fill and the fix is a move in the same space: LOWER
    # one pattern to a smaller attainable `w`, then raise every OTHER pattern
    # as far as the freed room allows (the lowered one is frozen for that
    # re-fill, or it simply takes its room back). A move is kept if it ends
    # closer to the owed total, or equally close with less area under the
    # ledger; the best move of an iteration is applied, and the search stops
    # once the end is within a call or no move helps. Moves never leave the
    # `ledger <= 0` region, so the "never late at a play boundary" property
    # of the pass above is kept. Bounded by `_REPAIR_ITERATIONS`.
    pats = [p for p in plays_at
            if p in exclusive and len(patterns[p]) // 4 >= 4]
    size = len(order)
    levels: dict = {}
    first: dict = {}
    ks: dict = {}
    for p in pats:
        rows = len(patterns[p]) // 4
        levels[p] = sorted({placed_rows(p, n, rows)
                            for n in range(max(1, (rows - 3) // 2) + 1)})
        first[p] = plays_at[p][0]
        ks[p] = dict(fired(plays_at[p]))
    cur = {p: placed.get(p, 0) for p in pats}

    def shift(p: int, dw: int) -> None:
        for s, k in ks[p].items():
            ledger[s] += dw * k

    def raise_max(p: int) -> bool:
        room = min((ceil[s] - ledger[s]) / k for s, k in ks[p].items()) + 1e-9
        best = max((w for w in levels[p] if cur[p] < w <= cur[p] + room),
                   default=cur[p])
        if best == cur[p]:
            return False
        shift(p, best - cur[p])
        cur[p] = best
        return True

    def refill(frozen: int) -> None:
        moved = True
        while moved:
            moved = False
            for p in pats:
                if p != frozen and raise_max(p):
                    moved = True

    def score():
        # End first, clipped once it is within a call so that area decides
        # between two moves that both get there; rounded so that two ends
        # equal in exact arithmetic compare equal.
        return (round(min(ledger[-1], -1.0 + 1e-9), 6), round(sum(ledger), 6))

    for _ in range(_REPAIR_ITERATIONS):
        base = score()
        best = None
        for d in pats:
            for wd in [w for w in levels[d] if w < cur[d]]:
                keep, keep_led = dict(cur), list(ledger)
                shift(d, wd - cur[d])
                cur[d] = wd
                refill(d)
                refill(-1)
                sc = score()
                if sc > base and (best is None or sc > best[0]):
                    best = (sc, dict(cur), list(ledger))
                cur.clear()
                cur.update(keep)
                ledger[:] = keep_led
        if best is None:
            break
        _, state, led = best
        cur.clear()
        cur.update(state)
        ledger[:] = led
        if ledger[-1] > -1.0:
            break

    out: dict = {}
    for p in pats:
        if cur[p] == placed.get(p, 0):
            if p in want:
                out[p] = want[p]
        elif cur[p]:
            rows = len(patterns[p]) // 4
            out[p] = min(n for n in range(1, max(1, (rows - 3) // 2) + 1)
                         if placed_rows(p, n, rows) == cur[p])
    return out


# Commands 1XY-4XY run every call until a row replaces them; 0XY resets the
# channel to instrument vibrato (player.s `mt_tick0_0` -> `mt_tick0_34`,
# gplay.c:406 `CMD_DONOTHING: command = 0`), but 5XY-FXY are one-shot and
# leave the running one in place underneath (player.s jumps them past the
# `sta mt_chnfx,x`; GoatTracker readme "allow the previous 1XY-4XY command
# ... to continue underneath them").
_CONTINUOUS_COMMANDS = frozenset((1, 2, 3, 4))


def _new_note_row(pattern: List[int], k: int) -> bool:
    """Whether row `k` starts a note (gplay.c's `newnote`: FIRSTNOTE..LASTNOTE,
    `$60`-`$BC`; `$BD`, `$BE` and `$BF` are not one)."""
    return 0x60 <= pattern[k * 4] <= 0xBC


def _inherits_continuous_effect(pattern: List[int], r: int) -> bool:
    """Whether a one-shot command written on row `r` would keep a 1XY-4XY of
    an earlier row running through it. True where it cannot be told -- every
    row back to the pattern's start is one-shot, so the answer is whatever the
    orderlist played before, which is position-dependent.

    **A NEW NOTE ENDS THE WALK.** Both players zero the running effect on
    every new note before the row's command is read (gplay.c `if
    (cptr->newnote) { ... cptr->command = 0; ...}`, player.s
    `mt_newnoteinit` `sta mt_chnfx,x ;Reset effect`), so a note row ahead of
    `r` whose own command is one-shot (or empty) leaves nothing running, and
    so does `r` itself being a note row: a `CMD_SETTEMPO` there inherits
    nothing. Only a note row whose own
    command is 1XY-4XY starts an effect that reaches `r`. Before this the
    walk read command columns only and called a slide inherited across a
    note that had already reset it."""
    if _new_note_row(pattern, r):
        return False
    for k in range(r - 1, -1, -1):
        cmd = pattern[k * 4 + 2]
        if cmd == 0:
            return False
        if cmd in _CONTINUOUS_COMMANDS:
            return True
        if _new_note_row(pattern, k):
            return False
    return True


def _shifted_regrid_spot(pattern: List[int], want: int,
                         rows: int) -> Optional[int]:
    """The nearest row to `want` that can carry a regrid pair `want` could not.

    **A SKIPPED PAIR IS A DEFICIT, NOT A REFUSAL.** `regrid_tempos` debits the
    accumulator for `n` rows before choosing where they go, so a spot its
    occupancy guard declines is compensation paid for and never delivered --
    one call per play of the pattern. Measured at 8586101 on Monty
    (`monty-tie-false-voice3-plus-two`): the tie's `CMD_TONEPORTA 00` cells
    declined 2 pairs in voice 0's pattern 70 and each one left every voice a
    whole frame later than tie=False's grid. At 075a175 the 15 regrid adopters
    declined 69 spots, 36 of them on a tie cell.

    The same refusals hold for the moved pair as for the first choice: rows
    1..rows-3 only (row 0 is the subtune's clock; the restore must not be the
    end marker), both command cells empty. Plus one the first choice is not
    held to, because a shift is drawn TOWARD occupied rows and the nearest
    free row is typically the one straight after a slide run: the pair must
    not inherit a running 1XY-4XY (`_inherits_continuous_effect`), which a
    `CMD_SETTEMPO` would carry through two more rows. Ties at equal distance
    take the earlier row. `None` where the pattern has no such row.
    """
    last = rows - 3
    for d in range(1, rows):
        for r in (want - d, want + d):
            if (1 <= r <= last and pattern[r * 4 + 2] == 0
                    and pattern[(r + 1) * 4 + 2] == 0
                    and not _inherits_continuous_effect(pattern, r)):
                return r
    return None


def _slide_covered_regrid_spot(pattern: List[int], want: int,
                               rows: int) -> Optional[int]:
    """The nearest row to `want` whose pair lies INSIDE a run of identical
    1XY/2XY cells, or None. **The slides are kept**: a `CMD_SETTEMPO` is
    one-shot (player.s `mt_tick0_5`..`mt_tick0_f` jump past `sta mt_chnfx`),
    so with the previous row's identical 1XY/2XY already running, overwriting
    the repeated cell leaves `mt_chnfx` and `mt_chnparam` exactly as the cell
    would have set them, and the next row's own cell re-specifies the slide as
    before. Only 1 and 2 qualify: a 3XY cell decides whether its note is
    retriggered (a tie) and a 4XY resets the vibrato phase. Rows `r-1`, `r`
    and `r+1` must all carry the same command and parameter, so neither
    pair cell is the first of its run and the pair cannot end one. **Neither
    pair row may start a note**: new-note init zeroes the running effect
    first (gplay.c `cptr->command = 0`; player.s `mt_newnoteinit`), so a
    `CMD_SETTEMPO` over a note row's 1XY/2XY leaves no slide on that row,
    which the original cell had. Measured
    need: Nineteen's pattern, 49 rows of `1XY`/`2XY` between two ties
    (`regrid-unplaced-pairs-slides`).
    """
    last = rows - 3

    def cell(k: int):
        return pattern[k * 4 + 2], pattern[k * 4 + 3]

    for d in range(0, rows):
        for r in ((want - d, want + d) if d else (want,)):
            if (2 <= r <= last and cell(r)[0] in (1, 2)
                    and cell(r - 1) == cell(r) == cell(r + 1)
                    and not _new_note_row(pattern, r)
                    and not _new_note_row(pattern, r + 1)):
                return r
    return None


def _move_rest_silence_off_row0(pattern: List[int]) -> None:
    """Keep a rest's `CMD_SETSR $00` when row 0's command column goes to the
    subtune's tempo.

    `decode_entry` spells a hard-silencing rest (`rest_envelope_silence`) as
    a KEYOFF row carrying `CMD_SETSR $00` -- the audible half -- with
    `CMD_SETAD $00`, the inaudible half, on its first hold row. A pattern that
    OPENS on such a rest has the SETSR on row 0, which `CMD_SETTEMPO` outranks
    (`TEMPO_OVERWRITABLE`), so the write that silences the voice was the one
    thrown away and the AD half survived: Mega_Apocalypse's bit-6 rest
    (`$4B91`: AD, SR and the stored waveform all zeroed) came out as
    `$00FC` -- AD cut, the release nibble still `C` (3 s) -- on the 16 pattern
    copies of its entry pattern, and a note the original silences at once
    rang out through its release.

    The tempo keeps row 0. The SETSR moves to hold row 1, in the AD half's
    place, and the AD half to row 2 where that row is empty (it is inaudible,
    so it is dropped rather than displacing anything). A row 1 that is not
    exactly that pair is left alone, and so is every pattern whose row 0 is
    not a KEYOFF + SETSR, so the move is inert on anything but this spelling.
    """
    if len(pattern) < 8 or pattern[0] != GT_KEYOFF:
        return
    if pattern[2:4] == [CMD_SETWAVE, REST_SILENT_WAVE]:
        # Both families at once (`rest_wave` + `rest_envelope`): row 0 carries
        # the parked waveform, hold row 0 the SETSR and hold row 1 the AD
        # half. The park takes hold row 0, the SETSR slides to hold row 1
        # in the AD half's place, and the (inaudible) AD half goes to hold
        # row 2 where that row is empty.
        if (len(pattern) < 12
                or pattern[4:8] != [GT_NO_NOTE, 0, CMD_SETSR, 0]):
            return
        pattern[6], pattern[7] = CMD_SETWAVE, REST_SILENT_WAVE
        if pattern[8:12] == [GT_NO_NOTE, 0, 0, 0]:
            pattern[10], pattern[11] = CMD_SETSR, 0
        return
    if pattern[2] != CMD_SETSR or pattern[3] != 0:
        return
    if pattern[4:8] != [GT_NO_NOTE, 0, CMD_SETAD, 0]:
        return
    pattern[6], pattern[7] = CMD_SETSR, 0
    if len(pattern) >= 12 and pattern[8:12] == [GT_NO_NOTE, 0, 0, 0]:
        pattern[10], pattern[11] = CMD_SETAD, 0


def _move_rest_wave_off_row0(pattern: List[int]) -> None:
    """Keep a rest's `CMD_SETWAVE $08` when row 0's command column goes to the
    subtune's tempo (`--rest-wave-silence`).

    The same displacement `_move_rest_silence_off_row0` repairs for the SETSR
    half: a pattern that OPENS on a bit-6 rest has the parked waveform on row
    0, which `CMD_SETTEMPO` outranks (`TEMPO_OVERWRITABLE`), so the rest was
    left unparked. Nineteen's pattern 0 is the case -- a 32-row rest that
    plays four times from frame 2030, 385 frames of looping arpeggio printed
    as `$40` ties where the original, parked at `$08` from frame 2036, prints
    none.

    The tempo keeps row 0. The park moves to hold row 1, one row (3 frames at
    Nineteen's tempo) after the gate closes -- the original is no earlier: its
    gate closes at 2033 and the `$08` lands at 2036. Only a row 1 that is a
    plain hold row (`GT_NO_NOTE`, no instrument, no command) takes it; a rest
    of `wait` 0 has none, and a pattern whose row 0 is not exactly KEYOFF +
    `CMD_SETWAVE $08` is left alone, so the move is inert on anything else.
    """
    if (len(pattern) < 8 or pattern[0] != GT_KEYOFF
            or pattern[2] != CMD_SETWAVE or pattern[3] != REST_SILENT_WAVE):
        return
    if pattern[4] != GT_NO_NOTE or pattern[5] != 0 or pattern[6] != 0:
        return
    pattern[6], pattern[7] = CMD_SETWAVE, REST_SILENT_WAVE


def apply_tempos(patterns: List[List[int]], tracks: List[List[int]],
                 values: List[int], log=None) -> int:
    """`apply_tempo` for a song whose subtunes want *different* tempos.

    Patterns are global and orderlists are per subtune, so a value written for
    subtune j is executed by every subtune that plays the same pattern -- and
    `CMD_SETTEMPO` under $80 sets all three channels (gplay.c:494), so it does
    not even have to be the same voice. `apply_tempo`'s docstring said "a
    pattern shared by several positions simply re-applies the same tempo, which
    is harmless"; that is true within one subtune and false across two.

    Human_Race is the case that found it. Its subtune 2 enters voice 0 on
    pattern 0 and is written 3; its subtune 0 enters voice 0 on pattern 1 and
    is written 4 -- but subtune 0 also enters **voice 2** on pattern 0, so both
    writes land on row 0 of the same call and the higher voice index wins.
    Subtune 0 played its whole tune at 3 frames a row where its player's own
    reload table asks for 4: 25% fast, measured as 24-frame note gaps against
    the original's 32, and it read `retrig` 2.28 / `melody` 65% / `drift`
    -250 for it. Seven corpus files and eleven subtunes are in that position,
    five of them files the widened-write A/B measured without anyone noticing
    the default write had the same exposure.

    The rule here is that **a per-subtune tempo may only be written where no
    other subtune with a different tempo can reach it**. Where the entry
    pattern is shared with such a subtune, the pattern is cloned and this
    subtune's *entry reference alone* is repointed at the clone: the rest of
    its orderlist keeps playing the shared original, which is right because a
    re-application of the same tempo mid-tune is the harmless case. Where a
    clone will not fit under `MAX_PATTERNS`, the write is dropped rather than
    made wrong -- the same choice the occupied-command-column case makes.
    """
    groups = len(tracks) // 3
    if groups != len(values):
        raise ValueError(f"{groups} subtune(s) but {len(values)} tempo value(s)")

    def plays(k: int) -> set:
        return set(pattern_references(tracks[3 * k:3 * k + 3],
                                      GT_COMMAND_FLOOR))

    reach = [plays(k) for k in range(groups)]
    written = cloned = dropped = 0
    for k in range(groups):
        track = tracks[3 * k]
        at = _entry_reference(track)
        if at is None or track[at] >= len(patterns):
            continue
        target = track[at]
        if any(j != k and target in reach[j] and values[j] != values[k]
               for j in range(groups)):
            if len(patterns) >= MAX_PATTERNS:
                dropped += 1
                continue
            patterns.append(list(patterns[target]))
            target = track[at] = len(patterns) - 1
            reach[k].add(target)
            cloned += 1
        pattern = patterns[target]
        if len(pattern) < 4:
            continue
        if pattern[2] not in TEMPO_OVERWRITABLE:
            continue
        _move_rest_silence_off_row0(pattern)
        _move_rest_wave_off_row0(pattern)
        pattern[2], pattern[3] = CMD_SETTEMPO, values[k]
        written += 1
    if log and (cloned or dropped):
        log(f"Tempo conflicts.........: {cloned} pattern(s) cloned so a "
            f"subtune's tempo cannot reach another's"
            + (f"; {dropped} write(s) dropped at the {MAX_PATTERNS}-pattern "
               f"ceiling" if dropped else ""))
    return written


CMD_SETMASTERVOL = 0x0D  # gcommon.h:17; D0v sets masterfader when v < $10


def apply_master_volume(patterns: List[List[int]], tracks: List[List[int]],
                        level: int, log=None) -> int:
    """One `CMD_SETMASTERVOL level` per subtune, on a free row it may take.

    Row 0 of the entry pattern of the lowest voice >= 1 whose command column
    is free and which is no subtune's voice-0 entry pattern (those rows are
    the clock's, `apply_tempos`); else row 1 of voice 1's entry pattern if
    free (one frame at $F); else nothing and a log line. Never moves or
    overwrites a command. Writes into `patterns` in place; returns the number
    of subtunes written.
    """
    groups = len(tracks) // 3

    def entry(k: int, v: int) -> int | None:
        track = tracks[3 * k + v]
        at = _entry_reference(track)
        if at is None or track[at] >= len(patterns):
            return None
        return track[at]

    clock_rows = {entry(k, 0) for k in range(groups)} - {None}
    written = 0
    for k in range(groups):
        spot = None
        for v in (1, 2):
            p = entry(k, v)
            if (p is not None and p not in clock_rows
                    and len(patterns[p]) >= 4
                    and patterns[p][2] == 0 and patterns[p][3] == 0):
                spot = (p, 0)
                break
        if spot is None:
            p = entry(k, 1)
            if (p is not None and len(patterns[p]) >= 8
                    and patterns[p][6] == 0 and patterns[p][7] == 0):
                spot = (p, 1)
                if log:
                    log(f"Master volume...........: subtune {k} on row 1 "
                        f"(one frame at $F)")
        if spot is None:
            if log:
                log(f"Master volume...........: subtune {k} has no free "
                    f"row; D0{level:X} not written")
            continue
        p, row = spot
        patterns[p][4 * row + 2] = CMD_SETMASTERVOL
        patterns[p][4 * row + 3] = level & 0x0F
        written += 1
    return written


def apply_tempo(patterns: List[List[int]], tracks: List[List[int]],
                value: int, log=None) -> int:
    """Write CMD_SETTEMPO into the first row each subtune plays.

    Goattracker has no per-row duration, so a converted tune needs the song
    tempo set once; gplay.c:494 applies a value under $80 to all three
    channels at once, and the setting persists, so one row per subtune is
    enough. It goes in *pattern data*, which is why it survives gt2reloc --
    the instrument-63 route it replaces did not.

    Written only into a row whose command column is free, so a portamento or
    vibrato this converter emitted is never overwritten. A pattern shared by
    several positions simply re-applies the same tempo, which is harmless --
    **true only while every subtune wants the same value**. Where they differ,
    `apply_tempos` is the entry point, and it clones a shared entry pattern
    rather than letting one subtune's tempo reach another's; see its docstring
    for the seven files that were reading another subtune's clock.

    Returns how many rows were written.
    """
    written = 0
    for first in range(0, len(tracks), 3):
        # The orderlist grammar, not a scan for a small byte: the value after
        # $FF is a restart *position*, and taking it as a pattern number would
        # aim the tempo at whatever pattern happens to share that index -- or
        # at pattern 0 of a subtune that plays nothing.
        played = pattern_references([tracks[first]], GT_COMMAND_FLOOR)
        if not played or played[0] >= len(patterns):
            continue
        target = played[0]
        pattern = patterns[target]
        # The command column is one byte per row and the tempo is not its only
        # claimant, so a subtune whose entry row already carries a command
        # gets no tempo at all and plays at Goattracker's default. That is not
        # a subtle loss -- on the eight files where `--rest-wave-silence`
        # takes row 0, `drift` goes 0 -> ~1000 frames per 1000 and `melody`
        # falls 43pp, which is the whole of that option's regression.
        #
        # **The tempo outranks a rest's waveform, and nothing else.** Widening
        # this to "scan for any free row" was measured and refused twice --
        # v0.5.312, and again at v0.5.318 after v0.5.313's re-grid and
        # v0.5.315's re-search had moved three of the files the first refusal
        # named. It reaches exactly 25 corpus files; 19 of them move no
        # printed number at all, and of the 6 that do, 2 gain and 4 lose:
        #
        #   Knucklebusters  melody 50 -> 81%  retrig 0.39 -> 0.69   gain
        #   Geoff Capes     melody 49 -> 60%  retrig 3.21 -> 2.40   gain
        #   Warhawk         melody 90 -> 47%  retrig 1.00 -> 0.34   loss
        #   Delta Mix-E-Load   seq 100 -> 57% retrig 1.00 -> 0.40   loss
        #   Human Race      melody 65 -> 56%  retrig 2.28 -> 5.57   loss
        #   Rasputin        melody 75 -> 73%  retrig 1.66 -> 1.72   loss
        #
        # `retrig` is the tell and it is exact: every gain moves toward 1.0,
        # every loss away from it. The re-measurement did not weaken the
        # refusal, it strengthened it -- Warhawk's loss was 26pp when it read
        # 82 -> 56% and is 43pp now that the file starts at 90%.
        #
        # **One explanation has been tested and refused.** The obvious reading
        # is that subtune k's value lands on a row another subtune also plays,
        # since the harmlessness argument above is written for row 0 of the
        # ENTRY pattern. A variant restricting the widened write to patterns
        # no other subtune's orderlist references emits **byte-identical**
        # output on all six files, so those patterns are already exclusive and
        # sharing is not the cause. What is left as a lead, unproven: the
        # widened write is not an opening tempo at all but a tempo *change*
        # partway through a pattern, re-applied on every playthrough, and the
        # damage tracks how far the derived value sits from Goattracker's
        # default of 6 -- Warhawk derives 8..40 calls a row and Delta
        # Mix-E-Load 20..127, against [3, 6] for Knucklebusters. That fits the
        # direction of retrig on 5 of the 6 (Geoff Capes is the exception) and
        # has not been tested. Until it is, the absent write stays absent.
        if len(pattern) < 4:
            continue
        if pattern[2] not in TEMPO_OVERWRITABLE:
            continue
        _move_rest_silence_off_row0(pattern)
        _move_rest_wave_off_row0(pattern)
        pattern[2], pattern[3] = CMD_SETTEMPO, value
        written += 1
    if log and written:
        log(f"Tempo...................: CMD_SETTEMPO ${value:02X} in {written} "
            f"pattern(s) -- {value if value < 3 else value - 1} tempo, "
            f"{(value if value < 3 else value - 1) + 1} calls per row")
    return written


def _entry_instruments(tracks: List[List[int]],
                       patterns: List[List[int]]) -> dict:
    """`{pattern: set of instruments it can be entered on}`, `None` for unknown.

    Which instruments a pattern can be entered on, found by walking each
    voice's orderlist the way the player does -- carrying the instrument
    across pattern boundaries, because the column is sticky between patterns
    and not only within one. Iterated to a fixpoint because a pattern reached
    again after a loop or a repeat can be entered in a state the first lap
    never produced; without that this would be an under-estimate, and an
    under-estimate here is a bound that is too *high*.

    Shared by `min_played_notes` and `median_played_durations`, which need the
    same attribution over the same rows and differ only in what they measure.
    """
    entry: dict = {}
    # A track's orderlist loops, so the state it *starts* a lap in is whatever
    # the previous lap left -- not "no instrument". Seeding only with None
    # would miss states the second lap onward can produce, and a missed state
    # is a bound that comes out too HIGH, which is the unsafe direction here.
    track_starts = [{None} for _ in tracks]
    changed = True
    while changed:
        changed = False
        for t, track in enumerate(tracks):
          for begin in list(track_starts[t]):
            current, operand = begin, False
            for b in track:
                if operand:
                    operand = False
                    continue
                if b == GT_ORDER_RESTART:
                    operand = True
                    continue
                if GT_REPEAT <= b < GT_ORDER_RESTART:
                    continue             # transpose or repeat, no operand
                if b >= len(patterns):
                    continue
                seen = entry.setdefault(b, set())
                if current not in seen:
                    seen.add(current)
                    changed = True
                pattern = patterns[b]
                for row in range(len(pattern) // 4):
                    instr = pattern[4 * row + 1]
                    if instr:
                        current = instr
            if current not in track_starts[t]:
                track_starts[t].add(current)   # the next lap begins here
                changed = True
    return entry


def _pattern_plays(tracks: List[List[int]],
                   patterns: List[List[int]]) -> dict:
    """How many times each pattern is played per lap of the orderlists.

    The same walk `pattern_references` makes, with the one thing it leaves
    out: a `$D0`-`$DF` REPEAT applies to the entry that *follows* it
    (gplay.c's `cptr->repeat`), so the pattern after one is played that many
    times and a bare count of references understates it.
    """
    out: dict = {}
    for track in tracks:
        operand, repeat = False, 1
        for b in track:
            if operand:
                operand = False
            elif b == GT_ORDER_RESTART:
                operand = True
            elif GT_TRANSPOSE_DOWN <= b < GT_ORDER_RESTART:
                pass
            elif GT_REPEAT <= b < GT_TRANSPOSE_DOWN:
                repeat = b - GT_REPEAT + 1
            elif b < len(patterns):
                out[b] = out.get(b, 0) + repeat
                repeat = 1
    return out


def _pattern_successors(tracks: List[List[int]],
                        patterns: List[List[int]]) -> dict:
    """`{pattern: {next pattern: times}}` over every voice's orderlist.

    What the player fetches after a pattern's last row: the next pattern entry
    of the orderlist, the same pattern again under a `$D0`-`$DF` REPEAT, or
    the entry a `$FF` restart names. An orderlist that simply ends has no
    successor, and contributes none.
    """
    out: dict = {}
    for track in tracks:
        entries: List[List[int]] = []          # [pattern, repeat]
        at_byte: dict = {}                     # orderlist byte -> entry index
        restart, operand, repeat = None, False, 1
        for pos, b in enumerate(track):
            if operand:
                restart, operand = b, False
            elif b == GT_ORDER_RESTART:
                operand = True
            elif GT_TRANSPOSE_DOWN <= b < GT_ORDER_RESTART:
                pass
            elif GT_REPEAT <= b < GT_TRANSPOSE_DOWN:
                repeat = b - GT_REPEAT + 1
            elif b < len(patterns):
                at_byte[pos] = len(entries)
                entries.append([b, repeat])
                repeat = 1
        target = None
        if restart is not None:
            later = [i for p, i in at_byte.items() if p >= restart]
            target = min(later) if later else None
        for k, (pat, rep) in enumerate(entries):
            slot = out.setdefault(pat, {})
            if rep > 1:
                slot[pat] = slot.get(pat, 0) + rep - 1
            nxt = k + 1 if k + 1 < len(entries) else target
            if nxt is not None:
                n = entries[nxt][0]
                slot[n] = slot.get(n, 0) + 1
    return out


def median_played_durations(tracks: List[List[int]],
                            patterns: List[List[int]],
                            histograms: bool = False) -> dict:
    """The rows each instrument's *typical* note lasts, before the next fetch.

    The companion to `min_played_notes`, and the other half of the drum
    sweep's depth: the player's block sweeps for as long as the *note* lasts
    (goatwriter._drum_entries), so a bound taken from pitch alone describes
    only how far a sweep may fall before wrapping, never how far this
    instrument's own notes give it time to. Commando's instrument 13 is the
    case -- its pitch allows thirteen steps and the sweep was capped at eight,
    where a siddump of the original takes five, because the note is four rows
    long and that is all the frames the player gets.

    One converted row is one of the player's duration units
    (`goatwriter.tempo_command_value`), so the gap in rows from an event to
    the next one *is* the note's length in the units the drum block counts
    down. This measures rows; the caller turns rows into steps.

    A row counts as an event -- a fetch, which reloads the counter the drum
    reads -- when it carries a note or an instrument. Hold rows carry
    neither: `_build_raw_pattern` emits `wait` of them after every event and
    fills only the command columns, so nothing else can be confused for one.

    **The median, and not the minimum.** A wavetable holds one sweep for all
    of an instrument's notes, so whatever single number goes in is wrong for
    every note of a different length, and the reduction that minimises the
    total error of a single value against a distribution is its median -- not
    its smallest member. The distinction is not academic: Bump_Set_Spike's
    record 0 is played at 2, 4 and 6 rows in almost equal measure, its
    original sweeps 5 steps 221 times in 240 s, and the minimum would emit
    **0** and delete the sweep. Scored over the corpus as play-weighted L1
    error against each note's own true depth, the median is best-or-tied on
    all 122 measurable drum records where the minimum is on 97, and it takes
    the total from 331064 steps (the pitch bound alone) to 98669.

    Weighted by how often the orderlists actually play each pattern, because
    the median is a statement about what is *heard*: a duration that occurs
    in one pattern played sixteen times outweighs one in a pattern played
    once. Each row contributes once per play even where several orderlist
    paths reach the pattern in different instrument states -- the state
    changes who the row is attributed to, not how often it sounds.

    On an even split this returns the *lower* of the two middle values, which
    is the shallower sweep. Both are L1-optimal, so the tie is broken on the
    same ground as `_drum_steps_safe`'s: only the deep side can wrap.

    **A pattern's LAST event is measured through to the orderlist's next
    pattern** (`_pattern_successors`): the rows left in its own pattern plus
    the rows to the successor's first event, once per way the orderlist
    reaches that successor (the next entry, the same pattern under a REPEAT,
    the `$FF` restart target). Counting only the rows to the pattern end would
    be a lower bound -- it read Commando's instrument 13 as two rows -- which
    is why these were dropped outright, and why Chimera's record 8, every note
    of which is a last event, had no known length and kept the drum's `$80`
    noise on a one-row note the original never runs the drum for. A last event
    with NO resolvable successor (the orderlist ends, or the successor holds
    no event at all) is still dropped, and an instrument with no measurable
    occurrence at all is simply absent from the result, which callers must
    read as "unknown" rather than as "short".

    Returns `{goattracker instrument number: rows}`; with `histograms`, the
    `{rows: plays}` each median is taken of (`played_duration_histograms`).
    """
    entry = _entry_instruments(tracks, patterns)
    weight = _pattern_plays(tracks, patterns)
    successors = _pattern_successors(tracks, patterns)

    def _first_event_row(pattern: List[int]):
        for row in range(len(pattern) // 4):
            if pattern[4 * row] == GT_END_PATTERN:
                return None
            if pattern[4 * row] != GT_NO_NOTE or pattern[4 * row + 1]:
                return row
        return None

    first_event = {i: _first_event_row(p) for i, p in enumerate(patterns)}

    def _played_rows(pattern: List[int]) -> int:
        for row in range(len(pattern) // 4):
            if pattern[4 * row] == GT_END_PATTERN:
                return row
        return len(pattern) // 4

    def _rows_to_event(start: int, seen: tuple = ()) -> list:
        """`[(rows before the first event, share)]` from pattern `start`.

        A pattern with no event of its own is rows the note runs through
        and no more: the walk goes on over ITS successors, each by its
        share of the ways the orderlist leaves it. Bump_Set_Spike's GT 13
        is the last row of pattern 3, whose successor is a one-row hold
        pattern; the note lasts two rows (not "unknown") and the original
        reads `0DD0` for them with no sweep. A walk that comes back to a
        pattern it has passed, or runs out of orderlist, contributes
        nothing, so a note it cannot place stays unknown as before. So does
        an event-less pattern under a REPEAT: the successor table counts its
        repeats as an edge to itself, and a share per play is not how a
        repeat runs (every play holds the note, one after the other), so the
        rows cannot be read off it.
        """
        lead = first_event.get(start)
        if lead is not None:
            return [(lead, 1)]
        if start in seen or len(seen) >= 8 or start >= len(patterns):
            return []
        onward = successors.get(start, {})
        if start in onward:
            return []
        held = _played_rows(patterns[start])
        whole = sum(onward.values())
        out: list = []
        for nxt, times in onward.items():
            share = Fraction(times, whole)
            for rows, part in _rows_to_event(nxt, seen + (start,)):
                out.append((held + rows, share * part))
        return out

    hist: dict = {}
    for index, pattern in enumerate(patterns):
        if index not in entry:
            continue                     # no orderlist reaches this pattern
        plays = weight.get(index) or 1
        rows = len(pattern) // 4
        # A non-final slice carries no ENDPATT row (_slice_pattern), so its
        # end is simply its row count.
        end = rows
        for row in range(rows):
            if pattern[4 * row] == GT_END_PATTERN:
                end = row
                break
        events = [row for row in range(end)
                  if pattern[4 * row] != GT_NO_NOTE or pattern[4 * row + 1]]
        # Who each event row belongs to, over every state the pattern can be
        # entered in. A row reachable on two instruments counts for both --
        # once each, not once per orderlist path.
        owners: dict = {}
        for opener in (entry.get(index) or {None}):
            current = opener
            for row in events:
                instr = pattern[4 * row + 1]
                if instr:
                    current = instr
                if current is not None:
                    owners.setdefault(row, set()).add(current)
        for k, row in enumerate(events):
            if k + 1 >= len(events):
                # The pattern's LAST event: its note runs on into whatever
                # the orderlist plays next, so its length is the rows left
                # in this pattern plus the rows to the successor's first
                # event -- known wherever the successor is, and unknown only
                # where it is not (the orderlist ends, or the successor
                # opens on a hold row).
                for nxt, times in successors.get(index, {}).items():
                    for lead, share in _rows_to_event(nxt):
                        gap = end - row + lead
                        for instr in owners.get(row, ()):
                            counts = hist.setdefault(instr, {})
                            counts[gap] = counts.get(gap, 0) + times * share
                break
            gap = events[k + 1] - row
            for instr in owners.get(row, ()):
                counts = hist.setdefault(instr, {})
                counts[gap] = counts.get(gap, 0) + plays

    if histograms:
        return hist
    out: dict = {}
    for instr, counts in hist.items():
        total = sum(counts.values())
        seen = 0
        for gap in sorted(counts):
            seen += counts[gap]
            if seen * 2 >= total:
                out[instr] = gap
                break
    return out


def played_duration_histograms(tracks: List[List[int]],
                               patterns: List[List[int]]) -> dict:
    """`{goattracker instrument number: {rows a note lasts: plays}}`.

    The distribution `median_played_durations` reduces, with the same
    attributions (its docstring has them). Wanted by an emitter whose answer
    depends on WHICH frame a note ends on and not on the typical one
    (`goatwriter.wave_program`'s cut-note test). An instrument with no
    measurable occurrence is absent: unknown, not short.
    """
    return median_played_durations(tracks, patterns, histograms=True)


def min_played_notes(tracks: List[List[int]],
                     patterns: List[List[int]]) -> dict:
    """Lowest note index each instrument is ever actually played at.

    Two things stand between a pattern's note column and the pitch a voice
    sounds, and a bound that ignores either is not safe to build on:

    * **An orderlist transpose shifts every note in the patterns that follow
      it** -- gplay.c:977-981 sets `cptr->trans` from a `$E0`-`$FE` orderlist
      byte and gplay.c:927 adds it to the note. So a pattern's lowest note is
      not its lowest *pitch*: its lowest pitch is that note under the lowest
      transpose any orderlist position plays the pattern at.
    * **The instrument column is sticky.** 15162 of the corpus's 61611 note
      rows name no instrument and inherit whichever one a previous row -- in
      this pattern or a previous one -- last named. Rows before the first
      naming row in a pattern are therefore unattributable, and their note
      has to lower the bound for *every* instrument rather than for one.
      Attributing them to whatever the pattern happens to name first reads a
      quarter of the corpus's notes onto the wrong instrument.

    Returns `{goattracker instrument number: lowest note index}`, omitting an
    instrument no orderlist-reachable pattern plays -- callers must treat a
    missing key as "unknown", not as "high". Indices are relative to
    `GT_FIRSTNOTE` and can be negative under a transpose.
    """
    lowest_trans: dict = {}
    for track in tracks:
        trans = 0
        operand = False
        for b in track:
            if operand:
                operand = False          # a restart position, not a pattern
            elif b == GT_ORDER_RESTART:
                operand = True
            elif GT_TRANSPOSE_DOWN <= b < GT_ORDER_RESTART:
                trans = b - GT_TRANSPOSE_UP
            elif GT_REPEAT <= b < GT_TRANSPOSE_DOWN:
                pass                     # repeat count, no operand
            else:
                lowest_trans[b] = min(trans, lowest_trans.get(b, trans))

    entry = _entry_instruments(tracks, patterns)

    out: dict = {}
    unattributed = None
    for index, pattern in enumerate(patterns):
        if index not in lowest_trans:
            continue                     # no orderlist reaches this pattern
        shift = lowest_trans[index]
        # Every instrument this pattern can start on. `None` means some path
        # reaches it before any row has ever named one, which is genuinely
        # unattributable and still has to lower every bound.
        openers = entry.get(index) or {None}
        for opener in openers:
            current = opener
            for row in range(len(pattern) // 4):
                note, instr = pattern[4 * row], pattern[4 * row + 1]
                if instr:
                    current = instr
                if not GT_FIRSTNOTE <= note <= GT_LASTNOTE:
                    continue
                n = note - GT_FIRSTNOTE + shift
                if current is None:
                    unattributed = (n if unattributed is None
                                    else min(unattributed, n))
                else:
                    out[current] = min(n, out.get(current, n))
    if unattributed is not None:
        out = {k: min(v, unattributed) for k, v in out.items()}
    return out


def played_note_weights(tracks: List[List[int]],
                        patterns: List[List[int]]) -> dict:
    """`{goattracker instrument number: {note index: plays}}`.

    The distribution `min_played_notes` takes the lowest member of: every
    pitch an instrument is actually sounded at, weighted by how often the
    orderlists play it. Wanted by an emitter whose answer is a *semitone*
    count (`goatwriter.wave_program._slide_semitones`) and so depends on the
    pitch the same linear frequency offset is applied to.

    The same two attributions as `min_played_notes`, and for the same
    reasons: the orderlist transpose is added to the note (gplay.c:927,
    :977-981), and the instrument column is sticky across rows and patterns
    (`_entry_instruments`). A pattern is counted once per (transpose, repeat)
    it is played under, and a row reachable on two instruments counts for
    both. Rows before any instrument has been named are unattributable and
    are left out -- this is a distribution to minimise an error against, not
    a bound that has to be safe, so dropping them is the neutral choice.

    Indices are relative to `GT_FIRSTNOTE` and can be negative under a
    transpose, exactly as `min_played_notes`'.
    """
    plays: dict = {}                     # {(pattern, transpose): times}
    for track in tracks:
        trans, repeat, operand = 0, 1, False
        for b in track:
            if operand:
                operand = False
            elif b == GT_ORDER_RESTART:
                operand = True
            elif GT_TRANSPOSE_DOWN <= b < GT_ORDER_RESTART:
                trans = b - GT_TRANSPOSE_UP
            elif GT_REPEAT <= b < GT_TRANSPOSE_DOWN:
                repeat = b - GT_REPEAT + 1
            elif b < len(patterns):
                plays[(b, trans)] = plays.get((b, trans), 0) + repeat
                repeat = 1

    entry = _entry_instruments(tracks, patterns)
    out: dict = {}
    for (index, shift), times in plays.items():
        pattern = patterns[index]
        # Who each note row belongs to, over every state the pattern can be
        # entered in: a row reachable on two instruments counts for both,
        # once each, and not once per path (`median_played_durations`).
        owners: dict = {}
        for opener in (entry.get(index) or {None}):
            current = opener
            for row in range(len(pattern) // 4):
                note, instr = pattern[4 * row], pattern[4 * row + 1]
                if instr:
                    current = instr
                if current is not None and GT_FIRSTNOTE <= note <= GT_LASTNOTE:
                    owners.setdefault(row, set()).add(current)
        for row, who in owners.items():
            n = pattern[4 * row] - GT_FIRSTNOTE + shift
            for instr in who:
                counts = out.setdefault(instr, {})
                counts[n] = counts.get(n, 0) + times
    return out


def _apply_orderlist_tempos(new_track: List[int], moved: dict,
                            tempos: dict, patterns: List[List[int]],
                            copies: dict, log=None) -> int:
    """Write each mid-orderlist tempo change into the pattern it lands on.

    Goattracker's orderlist carries no tempo command, so the only place a
    tempo change can be said is a pattern row -- which means the pattern
    played at that step, entered at row 0. `apply_tempo` does the same thing
    for a subtune's opening tempo; this is the same trick at an arbitrary
    step.

    **Always into a copy, never in place.** The pattern a tempo change lands
    on is played elsewhere too, at whatever tempo is current there: Rasputin
    changes tempo three times in one voice's list and all three land on its
    pattern `$01`. Patching the shared pattern would apply the last one
    everywhere. Copies are shared between steps that ask for the same
    (pattern, value), so a tune with one tempo alternating between two values
    costs two patterns rather than one per step.

    Skipped rather than approximated where the row is not free -- a
    portamento or vibrato this converter emitted has to keep its column, and
    a tempo one row late is a change the player did not make. Returns how many
    were written.
    """
    written = 0
    for at in sorted(tempos):
        value = tempos[at]
        i = moved.get(at)
        if i is None or i >= len(new_track):
            continue
        entry = new_track[i]
        if entry >= MAX_PATTERNS or entry >= len(patterns):
            continue                    # a command byte, or a dangling number
        pattern = patterns[entry]
        if len(pattern) < 4:
            continue
        if pattern[2] == CMD_SETTEMPO and pattern[3] == value:
            written += 1                # already says it
            continue
        if pattern[2] != 0:
            if log:
                log(f"*** ORDERLIST TEMPO ${value:02X} AT STEP {at} FALLS ON "
                    f"PATTERN ${entry:X} ROW 0, WHOSE COMMAND COLUMN IS "
                    "TAKEN -- NOT WRITTEN ***")
            continue
        key = (entry, value)
        if key not in copies:
            if len(patterns) >= MAX_PATTERNS:
                if log:
                    log("*** NO ROOM FOR AN ORDERLIST-TEMPO PATTERN COPY (AT "
                        f"GOATTRACKER'S {MAX_PATTERNS} LIMIT) ***")
                break
            copy = list(pattern)
            copy[2], copy[3] = CMD_SETTEMPO, value
            copies[key] = len(patterns)
            patterns.append(copy)
        new_track[i] = copies[key]
        written += 1
    return written


MASTER_FADE_TUNE_END = 0x100   # fades level: D00 on the previous step's last event


def _apply_orderlist_master_fades(new_track: List[int], moved: dict,
                                  fades: dict, patterns: List[List[int]],
                                  copies: dict, log=None) -> int:
    """Write each position's master volume into a copy of the pattern it lands on.

    The same trick as `_apply_orderlist_tempos`, for a player whose `$D418`
    volume is a function of the voice's orderlist POSITION (`detect.
    find_master_fade`; Sanxion's fade to silence): `fades` maps a position to
    the level (0-14) the original holds while that position plays. A repeat
    of one pattern is several positions, so each is a copy of its own, and
    `pack_repeats` cannot fold them back (the copies are distinct numbers).
    Copies are shared between steps asking for the same (pattern, level).

    Row 0's command column, or the step is skipped and logged: a command this
    converter emitted keeps its column. Returns how many were written.
    """
    written = 0
    for at in sorted(fades):
        level = fades[at]
        i = moved.get(at)
        if i is None or i >= len(new_track):
            continue
        entry = new_track[i]
        if entry >= MAX_PATTERNS or entry >= len(patterns):
            continue
        pattern = patterns[entry]
        if len(pattern) < 4:
            continue
        if level == MASTER_FADE_TUNE_END:
            if at - 1 not in moved or at - 1 not in fades:
                continue
            # The last position: the original steps the position array on the
            # FETCH of the previous pattern's last event (and the write of the
            # next fetch sees the new level), so the zero lands on that row,
            # not on row 0 of the final pattern (Zoolook: 32 ticks earlier).
            j = moved[at - 1]
            prev = new_track[j] if j < len(new_track) else None
            if prev is None or prev >= len(patterns):
                continue
            pp = patterns[prev]
            ev = [r for r in range(0, len(pp) - 3, 4)
                  if pp[r] != GT_NO_NOTE and pp[r] != GT_END_PATTERN]
            if not ev:
                continue
            row = ev[-1]
            if pp[row + 2] != 0:
                continue
            key = (prev, 'end')
            if key not in copies:
                if len(patterns) >= MAX_PATTERNS:
                    break
                copy = list(pp)
                copy[row + 2], copy[row + 3] = CMD_SETMASTERVOL, 0
                copies[key] = len(patterns)
                patterns.append(copy)
            new_track[j] = copies[key]
            written += 1
            continue
        if pattern[2] == CMD_SETMASTERVOL and pattern[3] == level:
            written += 1
            continue
        if pattern[2] != 0:
            if log:
                log(f"*** MASTER FADE D0{level:X} AT STEP {at} FALLS ON "
                    f"PATTERN ${entry:X} ROW 0, WHOSE COMMAND COLUMN IS "
                    "TAKEN -- NOT WRITTEN ***")
            continue
        key = (entry, level)
        if key not in copies:
            if len(patterns) >= MAX_PATTERNS:
                if log:
                    log("*** NO ROOM FOR A MASTER-FADE PATTERN COPY (AT "
                        f"GOATTRACKER'S {MAX_PATTERNS} LIMIT) ***")
                break
            copy = list(pattern)
            copy[2], copy[3] = CMD_SETMASTERVOL, level
            copies[key] = len(patterns)
            patterns.append(copy)
        new_track[i] = copies[key]
        written += 1
    return written


def _pattern_rows(pattern: List[int]) -> int:
    """Rows a pattern plays: up to its end marker, or all of them."""
    for r in range(0, len(pattern) - 3, 4):
        if pattern[r] == GT_END_PATTERN:
            return r // 4
    return len(pattern) // 4


def _fraction_row_ok(pattern: List[int], k: int, rows: int) -> bool:
    """Whether row `k` may carry a compensating `CMD_SETTEMPO`.

    A hold row (`$BD`, no instrument, empty command column) whose previous
    row's command column is empty too. gplay.c's tick-0 switch (gplay.c:404)
    has no case for `CMD_SETTEMPO`, so a tempo row leaves `command` and
    `cmddata` as the previous row set them -- and two adjacent free rows end
    up with the SAME command once `_vibrato_command_pass` fills a note's
    block (consecutive `$BD` rows with no instrument are always one block),
    or with none if they are outside one. So the row's effect state is
    exactly what an empty row would have given it. Row 0 is never taken: it
    belongs to the subtune's clock and to the tempo change itself.
    """
    if not 1 <= k < rows:
        return False
    at = 4 * k
    return (pattern[at] == GT_NO_NOTE and pattern[at + 1] == 0
            and pattern[at + 2] == 0 and pattern[at + 3] == 0
            and pattern[at - 2] == 0)


# Rows a compensating run is confined to. One run (two commands) per
# 16-row stretch: a single run over a 64-row pattern let the clock wander
# 11 calls inside Rasputin's R = 6 patterns (5 frames at -S2) before the run
# took it back; per 16 rows it stays within about 3.
FRACTION_CHUNK_ROWS = 16

# The same, where the player's own per-row clock is known (`clocks`). That
# clock steps 4, 4, 4, 6, 4, 4, 6 ... calls at R = 6, a sawtooth of up to two
# calls about the average, and a stretch is dealt what brings the error at
# its END to zero, so the stretch is the span over which the sawtooth stands.
# Rasputin voice 2 against the player's clock, worst gap in calls / RMS
# (v0.5.517 tree + fraction-runs-per-row-clock-placement; historical):
# 4 rows 10 / .82, 6 rows 10 / .81, 8 rows 6 / .74, 12 rows 6 / .80,
# 16 rows 6 / .92, 32 rows 6 / 1.44. Fewer than 8 rows cannot hold the run
# the pattern's untouchable tail needs; more lets the sawtooth stand.
FRACTION_CLOCK_CHUNK_ROWS = 8


def _fraction_chunks(ok: List[bool], rows: int,
                     size: int = FRACTION_CHUNK_ROWS) -> List[Tuple[int, int]]:
    """The 16-row stretches that can hold a run at all.

    A stretch whose every column is taken (Rasputin's R = 6 pattern carries a
    portamento on each of its last 32 rows) would otherwise be dealt calls it
    can only pass on to a stretch after it, and the last one has none.
    """
    chunks = []
    for s in range(0, rows, size):
        e = min(s + size, rows)
        if any(ok[k] and k + 1 <= min(e, rows - 1) and ok[k + 1]
               for k in range(max(s, 1), e)):
            chunks.append((s, e))
    return chunks


def _balanced_fraction_d(pattern: List[int], rows: int, b: int,
                         ideal_rows: List[float], err0: float) -> int:
    """Net calls to add (+) or take (-) so the pattern's error is balanced.

    On the average clock `d` zeroes the error at the pattern's END, which is
    right where every row can carry a run. Where the last stretch that can
    hold one ends short of the pattern (Rasputin's R = 6 pattern `$0A`: its
    last 32 rows each carry a portamento), the rows after it are played at
    `b` whatever is asked, and their drift `tail` lands after the last
    correction. Zeroing the end then means correcting past zero by the whole
    of `tail` first (the error dips to about -`tail`, and the next entry is
    handed zero); leaving it entirely to the next entry hands over +`tail`.
    Splitting it puts the error at about -`tail`/2 where the last run ends
    and +`tail`/2 at the pattern's end, which is the smallest excursion the
    pair can have, and the accumulator carries the +`tail`/2 on.
    """
    ok = [_fraction_row_ok(pattern, k, rows) for k in range(rows)]
    chunks = _fraction_chunks(ok, rows, FRACTION_CLOCK_CHUNK_ROWS)
    if not chunks:
        return 0
    stop = chunks[-1][1]
    lead = err0 + sum(b - ideal_rows[k] for k in range(stop))
    tail = sum(b - ideal_rows[k] for k in range(stop, rows))
    return int(round(-(lead + tail / 2)))


def _fraction_runs(pattern: List[int], rows: int, d: int, b: int,
                   run_value: int, c: float,
                   ideal_rows: Optional[List[float]] = None,
                   err0: float = 0.0) -> tuple:
    """Where `_compensate_fractional_rows` puts `|d|` rows at `run_value`.

    `|d|` is shared over the pattern's 16-row stretches in proportion to
    their rows (cumulative rounding, so the shares sum to `|d|`), and each
    share is one run whose two ends pass `_fraction_row_ok`, placed where it
    keeps that stretch's error smallest -- measured from zero, so the answer
    depends on the pattern and `d` alone and repeated asks share one copy.
    A share that cannot be placed whole is shortened and the rest offered to
    the next stretch. Returns ((first row, length), ...), possibly empty.

    **`ideal_rows` is the player's own cost of each row**, where
    `_compensate_fractional_rows` has a restarted clock to read it off
    (`restarted_gate_calls`), and `err0` the error the entry is entered
    with. The average `c` puts a row at 4.667 calls where the restarted
    gate plays 4 or 6, so a run placed to cancel the average's error leaves
    the sawtooth about it standing -- and an entry entered with the previous
    one's carry (Rasputin's R = 6 pattern `$0A`, whose last 32 rows hold a
    portamento on every row, hands on +6 calls) has to be placed against
    THAT. With them the error is the running sum from the pattern's row 0
    through the runs already placed, so what is minimised is the excursion
    the player will actually hear; without them (`ideal_rows` None) each
    stretch is measured from zero against `c`, as before.
    """
    carry = ideal_rows is not None
    if not carry:
        ideal_rows = [c] * rows
    act = [b] * rows                    # the cost each row has been given
    ok = [_fraction_row_ok(pattern, k, rows) for k in range(rows)]
    want = abs(d)
    chunks = _fraction_chunks(ok, rows, FRACTION_CLOCK_CHUNK_ROWS if carry
                              else FRACTION_CHUNK_ROWS)
    # Each usable stretch answers for the rows up to halfway to the next
    # one; the last answers for half of what follows it, and the other half
    # is left to the accumulator and so to the next entry -- the split that
    # keeps the error smallest when the pattern's tail cannot be touched.
    # On the per-row clock `d` has already split the tail itself
    # (`_balanced_fraction_d`), so the last stretch answers for all of it.
    bounds = [(e + chunks[m + 1][0]) / 2 for m, (_s, e) in
              enumerate(chunks[:-1])]
    if chunks:
        bounds.append(rows if carry else (chunks[-1][1] + rows) / 2)
    shares = None
    if carry and chunks:
        # Per-row clock: each stretch is dealt what brings the error at its
        # END back to zero (the last one to -tail/2, as `d` was reckoned),
        # rather than a share of `d` in proportion to its rows. The error a
        # pattern is entered with, and the sawtooth the average hides, are
        # then corrected in the stretch where they arise instead of being
        # spread over the pattern.
        sign = 1 if run_value > b else -1
        stop = chunks[-1][1]
        tail = sum(b - ideal_rows[k] for k in range(stop, rows))
        shares, dealt = [], 0
        for m, (_s, e) in enumerate(chunks):
            target = -tail / 2 if m == len(chunks) - 1 else 0.0
            at_end = err0 + sum(b - ideal_rows[k] for k in range(e))
            total = min(want, max(dealt, int(round(sign * (target - at_end)))))
            shares.append(total - dealt)
            dealt = total
    runs = []
    owed = 0
    last = 0                            # the last row a command was put on
    prev = 0.0
    for m, ((s, e), upto) in enumerate(zip(chunks, bounds)):
        if shares is not None:
            share = shares[m] + owed
        else:
            share = (round(want * upto / rows) - round(want * prev / rows)
                     + owed)
        prev = upto
        owed = 0
        for n in range(min(share, rows - 2), 0, -1):
            best = None
            start = (err0 + sum(act[k] - ideal_rows[k] for k in range(s))
                     if carry else 0.0)
            for k1 in range(max(s, last + 1, 1), e):
                k2 = k1 + n
                if k2 > min(e, rows - 1) or not (ok[k1] and ok[k2]):
                    continue
                err = start
                worst = abs(err) if carry else 0.0
                for k in range(s, e):
                    cost = run_value if k1 <= k < k2 else act[k]
                    err += cost - ideal_rows[k]
                    worst = max(worst, abs(err))
                if best is None or worst < best[0]:
                    best = (worst, k1)
            if best is not None:
                runs.append((best[1], n))
                for k in range(best[1], best[1] + n):
                    act[k] = run_value
                last = best[1] + n
                owed = share - n
                break
        else:
            owed = share
    return tuple(runs)


def _compensate_fractional_rows(new_track: List[int], moved: dict,
                                calls: dict, patterns: List[List[int]],
                                copies: dict, log=None,
                                clocks: Optional[dict] = None,
                                restarts: Optional[dict] = None
                                ) -> Tuple[int, float]:
    """Spend the part of a row an orderlist tempo change rounds away.

    `_apply_orderlist_tempos` writes each change as a whole number of calls,
    and Goattracker has no fractional tempo: Rasputin's R = 3 rows are 5.333
    calls at `-S2` and play as 5, R = 5 as 5 against 4.8, R = 10 as 4 against
    4.4. Each error is small; their SUM is not -- they integrate along the
    orderlist, and on Rasputin they swung the matched-attack offset -34 ->
    +62 -> -74 frames over 180 s (`drift` knee 37 per 1000), which is most of
    its lag-aligned noise disagreement.

    This walks the track from its first change to its end with an error
    accumulator in calls (ours minus the player's), and gives each orderlist
    entry the whole number of extra (or fewer) calls that brings the
    accumulator nearest zero: `CMD_SETTEMPO b +- 1` on one hold row and
    `CMD_SETTEMPO b` on a later one, so a run of `n` rows each gains or loses
    a call and the pattern still ends on `b`. The run sits where it keeps the
    error inside the pattern smallest. A first-order sigma-delta, with one
    output sample per orderlist entry.

    **In a copy, never in place**, for `_apply_orderlist_tempos`' reason;
    copies are shared by every entry asking for the same edit. **A run of
    one repeated entry gets ONE copy**, because `pack_repeats` folds such a
    run into a repeat command afterwards and differing copies would unfold it
    -- orderlist bytes are the scarcer budget. The accumulator then moves by
    the run's length times the per-play remainder.

    Declined, and the error carried on to the next entry, where the pattern
    has no two usable rows (`_fraction_row_ok`), already changes tempo past
    row 0, or would need a value outside 3..$7F, or the table is full.

    **`clocks` replaces the average with the player's own count** where a
    change restarts the gate it reloads ({at: (frames, R, mult)}, from
    `goatwriter.orderlist_tempo_clocks`). `rows * c` is then not what an
    entry costs: the segment's clock starts again at its change, and an
    entry `j0` rows into it costs `restarted_gate_calls(j0 + rows) -
    restarted_gate_calls(j0)`, which sums to up to one frame LESS per
    segment than the average. Integrated over Rasputin's window that was
    the matched-attack offset creeping 8 -> 11 frames against a startup lag
    of 7 (v0.5.516; the first segment's 1 is the opening gap, 11 frames in
    the original against our 12). An entry this pass leaves alone still
    advances `j0`, so the next one is read at its own place in the cycle.

    **The placement reads the same clock** (`_fraction_runs`, `ideal_rows`
    and `err0`): each row's own cost rather than the average, the error the
    entry is entered with, a share dealt per 8-row stretch to bring the error
    at its end back to zero, and -- where the pattern's last rows cannot carry
    a command (Rasputin's R = 6 pattern, 32 portamento rows) -- the drift of
    that tail split between the dip before it and the carry after it
    (`_balanced_fraction_d`). Against the average the worst gap to the
    player's clock on Rasputin's voice 2 was 9.0 calls (4.5 frames, in that
    entry and the one after it); against the row it is 6.0, and the copies
    the pass writes go from 56 to 105 (the finished song's patterns 117 ->
    166 of 208, the .sng 23912 -> 30365 bytes).

    **`restarts` says what a segment's END cost the player** ({at: (a + 1, b,
    mult)}, `goatwriter.orderlist_tempo_restarts`). A `$FD a b` stores into
    both gate counters, so the cycle the old segment was in is dropped at the
    change and the segment is `fd_gate_frames` long, not `rows * c`. The
    difference is paid by the FIRST entry of the next segment, whose pattern the
    tempo change has already copied, so it costs no pattern. Knucklebusters subtune 0
    re-sends `$FD 01 03` after 640 rows (call 27050): 1706 frames where the
    average says 1706.67, two calls at -S3 that every later note of the tune
    was late by. Only a segment whose average row is a whole number of calls
    pays, and its rows are centred on the player's cycle there; a fractional
    segment's head is left as written, because `row_gatetimer` takes back the
    number of a head whose tempo commands change nothing (Knucklebusters row
    9216, the one spare number of 208), and a call paid there costs 882 earlier
    rows of voice 2 their gatetimer for a third of a frame.

    Returns (entries compensated, final accumulator in calls).
    """
    end = len(new_track)
    for i, b in enumerate(new_track):
        if b == GT_ORDER_RESTART:
            end = i
            break
    starts = {}
    seg_clocks = {}
    owed_at = {}                     # first entry of a segment -> calls owed
    for at, c in calls.items():
        i = moved.get(at)
        if i is not None and i < end:
            starts[i] = c
            # Keyed like `starts`, so where two changes land on one entry the
            # later one's clock wins with its `c`, as its value does.
            if clocks and at in clocks:
                seg_clocks[i] = clocks[at]
            else:
                seg_clocks.pop(i, None)
    if not starts:
        return 0, 0.0
    first = min(starts)
    if restarts:
        gates = {moved[at]: t for at, t in restarts.items()
                 if moved.get(at) in starts}
        heads = sorted(starts)
        late = 0.0                   # calls the line before `i` ends late by
        for i, stop in zip(heads, heads[1:] + [end]):
            refs = [k for k in range(i, stop) if new_track[k] < MAX_PATTERNS
                    and new_track[k] < len(patterns)]
            if i not in gates or not refs:
                late = 0.0
                continue
            work, reload_, mult = gates[i]
            mid = 0.0                # runs, not the cycle, set the error
            if float(starts[i]).is_integer():
                mid = sum(mult * fd_gate_frames(work, reload_, j)
                          - j * starts[i]
                          for j in range(1, reload_ + 1)) / reload_
                owed_at[refs[0]] = mid - late
            rows = sum(_pattern_rows(patterns[new_track[k]]) for k in refs)
            late = (rows * starts[i] + mid
                    - mult * fd_gate_frames(work, reload_, rows))
    err = 0.0
    c = None
    clock = None                     # (frames, R, mult) of a restarted gate
    j0 = 0                           # rows since the segment's change
    b = None                         # the CMD_SETTEMPO value in effect
    done = 0
    i = first
    while i < end:
        if i in starts:
            c = starts[i]
            clock = seg_clocks.get(i)
            j0 = 0
        entry = new_track[i]
        if entry >= MAX_PATTERNS or entry >= len(patterns):
            i += 1
            continue
        j = i + 1
        while (j < end and new_track[j] == entry and j not in starts
               and not owed_at.get(j) and not owed_at.get(i)):
            j += 1
        reps = j - i
        pattern = patterns[entry]
        rows = _pattern_rows(pattern)
        if rows == 0:
            i = j
            continue
        if pattern[2] == CMD_SETTEMPO and pattern[3] < 0x80:
            b = pattern[3]
        steady = b is not None and b >= TEMPO_FASTEST_STEADY
        for k in range(1, rows):
            if pattern[4 * k + 2] == CMD_SETTEMPO:
                steady = False          # changes its own tempo: leave it
        if not steady:
            # The clock here is not one this pass can read, so it cannot say
            # what the entry costs; keep the accumulator where it is.
            j0 += reps * rows
            i = j
            continue
        if clock is not None:
            # Per play, so `reps * ideal` below is the run's exact cost.
            ideal = (restarted_gate_calls(*clock, j0 + reps * rows)
                     - restarted_gate_calls(*clock, j0)) / reps
        else:
            ideal = rows * c + owed_at.get(i, 0.0)
        j0 += reps * rows
        d = int(round(ideal - rows * b - err / reps))
        ideal_rows = None
        if clock is not None:
            # What each row costs on the player's own clock, averaged over
            # the repeats that will share this one copy. It sums to `ideal`
            # above.
            at0 = j0 - reps * rows
            ideal_rows = [
                sum(restarted_gate_calls(*clock, at0 + r * rows + k + 1)
                    - restarted_gate_calls(*clock, at0 + r * rows + k)
                    for r in range(reps)) / reps
                for k in range(rows)]
            d = _balanced_fraction_d(pattern, rows, b, ideal_rows,
                                     err / reps)
        applied = 0
        if d:
            run_value = b + (1 if d > 0 else -1)
            runs = (_fraction_runs(pattern, rows, d, b, run_value, c,
                                   ideal_rows, err / reps)
                    if TEMPO_FASTEST_STEADY <= run_value <= 0x7F else ())
            if runs:
                key = (entry, runs, run_value, b)
                if key not in copies and len(patterns) < MAX_PATTERNS:
                    copy = list(pattern)
                    for k1, n in runs:
                        copy[4 * k1 + 2:4 * k1 + 4] = [CMD_SETTEMPO, run_value]
                        copy[4 * (k1 + n) + 2:4 * (k1 + n) + 4] = [
                            CMD_SETTEMPO, b]
                    copies[key] = len(patterns)
                    patterns.append(copy)
                if key in copies:
                    new_track[i:j] = [copies[key]] * reps
                    n = sum(n for _k1, n in runs)
                    applied = n if d > 0 else -n
                    done += 1
        err += reps * (rows * b + applied - ideal)
        i = j
    if log and done:
        log(f"Fractional rows.........: {done} orderlist entr(ies) carry the "
            f"part of a row the tempo rounds away; {len(copies)} pattern "
            f"cop(ies), {err:+.2f} call(s) left at the end of the list")
    return done, err


def _apply_boundary_ties(new_track: List[int], moved: dict,
                         steps: Set[int], patterns: List[List[int]],
                         copies: dict, log=None) -> int:
    """Tie the first note of a pattern the player enters with the gate open.

    `_build_raw_pattern`'s `pending_tie` is a local, so it starts False at
    every pattern -- but the player's state does not. Its note-end gate-off
    lives on the hold path of the *previous* event, and a `$FF` terminator is
    an orderlist fetch, not an event: nothing between the two patterns closes
    the gate. So a pattern whose predecessor's last event carried status bit 5
    (or, where `gate_hold` reads it, a zero `wait`) is entered exactly as a
    tied note is entered inside a pattern -- a frequency change and no attack
    -- and this converter re-struck it.

    The tie lands on **row 0 and nowhere else**, because that is where the
    decoder would have consumed it: `pending_tie` is recomputed at the end of
    every event, so an opening event with no note of its own overwrites the
    carried state with its own, and the intra-pattern rule already handles
    everything after that. Row 0 must also carry a note and an empty command
    column, which is the same `cmd1 == 0` condition the intra-pattern tie
    tests -- or a slide with a hold row after it (`_slide_hold_follows`), the
    shape of the intra-pattern `cmd1 in (1, 2) and wait >= 1` branch.

    **Always into a copy, never in place**, for the reason apply_tempos
    documents: Goattracker's patterns are global and its orderlists are per
    subtune, and whether a pattern is entered tied is a property of the
    orderlist *position*. 96 of the 180 corpus entries that are ever entered
    tied are also entered untied somewhere -- more than half -- so patching
    the shared pattern would silence attacks the player really makes. Copies
    are shared between every step that asks for the same pattern.

    Returns how many steps were tied.
    """
    written = 0
    for at in sorted(steps):
        i = moved.get(at)
        if i is None:
            continue
        n = _tie_step(new_track, i, patterns, copies, log)
        if n < 0:
            break                       # the pattern table is full
        written += n
    return written


def _slide_hold_follows(pattern: List[int]) -> bool:
    """True where row 0 is a slide event (`CMD_PORTAUP`/`CMD_PORTADOWN`) whose
    hold row 1 carries the same command: the shape `_build_raw_pattern`
    ties inside a pattern as "row 0 ties, the HOLD rows carry the slide" (the
    `cmd1 in (1, 2) and wait >= 1` branch). A pattern entered with the gate
    open gets the same spelling: Knucklebusters subtune 0 voice 0 enters
    patterns $1F/$21 (slide-up E-4 events) on the tail of a tied note, and
    left the row a plain note struck an extra E-4 every 48 frames where the
    original holds one E-5 for 768. A slide with no hold row after it
    (`wait` 0) keeps the old reading, as inside the pattern."""
    return (len(pattern) >= 8 and pattern[2] in (1, 2)
            and pattern[4] == GT_NO_NOTE and pattern[5] == 0
            and pattern[6] == pattern[2] and pattern[7] == pattern[3])


def _tie_step(new_track: List[int], i: int, patterns: List[List[int]],
              copies: dict, log=None) -> int:
    """Point orderlist step `i` at a copy of its pattern whose row 0 ties.

    The one place a boundary tie is written, so that both callers -- the
    pattern-to-pattern boundary and the orderlist's own wrap -- obey the same
    rule rather than agreeing by inspection. That is the lesson
    `_first_frame_entry` records: a rule about the player belongs in a helper
    every emitter has to call, not in prose beside one of them.

    **Always into a copy, never in place**, for the reason apply_tempos
    documents: Goattracker's patterns are global and its orderlists are per
    subtune, and whether a pattern is entered tied is a property of the
    orderlist *position*. 96 of the 180 corpus entries that are ever entered
    tied are also entered untied somewhere -- more than half -- so patching
    the shared pattern would silence attacks the player really makes. Copies
    are shared between every step that asks for the same pattern.

    Returns 1 where the step ends up tied (including one whose pattern
    already said so and cost no copy), 0 where it cannot carry one, and -1
    where Goattracker's pattern table is full -- a caller in a loop stops
    rather than asking again for every remaining step.
    """
    if i < 0 or i >= len(new_track):
        return 0
    entry = new_track[i]
    if entry >= MAX_PATTERNS or entry >= len(patterns):
        return 0                        # a command byte, or a dangling number
    pattern = patterns[entry]
    if len(pattern) < 4:
        return 0
    if not GT_FIRSTNOTE <= pattern[0] <= GT_LASTNOTE:
        return 0                        # nothing on row 0 to tie into
    if pattern[2] == CMD_TONEPORTA and pattern[3] == 0:
        return 1                        # already says it
    if pattern[2] != 0 and not _slide_hold_follows(pattern):
        # An orderlist tempo copy, or a slide with no hold row to carry it:
        # the decoder does not tie over a taken command column either.
        return 0
    if entry not in copies:
        if len(patterns) >= MAX_PATTERNS:
            if log:
                log("*** NO ROOM FOR A BOUNDARY-TIE PATTERN COPY (AT "
                    f"GOATTRACKER'S {MAX_PATTERNS} LIMIT) ***")
            return -1
        copy = list(pattern)
        # Row 0 ties; a slide it carried stays on the hold row after it
        # (`_slide_hold_follows`), where the decoder's own tie puts it.
        copy[2], copy[3] = CMD_TONEPORTA, 0x00
        copies[entry] = len(patterns)
        patterns.append(copy)
    new_track[i] = copies[entry]
    return 1


def _apply_wrap_tie(new_track: List[int], patterns: List[List[int]],
                    copies: dict, exits_tied: bool, tempo_voice: bool,
                    log=None) -> int:
    """Carry the last orderlist entry's exit state around the restart.

    `_apply_boundary_ties` reaches every boundary *inside* a list and none of
    the one that closes it. The player's `$FF` is an orderlist fetch exactly
    like a pattern's own terminator -- version 4 is `LDA #$00 / STA` the three
    indices `/ JMP` the top, version 9 the same shape -- and nothing on that
    path writes `$D404`. So a list whose last entry exits tied re-enters the
    pattern at its restart position with the gate still open, and this
    converter re-struck it there too.

    **Only where the restart position is in range**, which is what tells a
    real loop from Hubbard's `$FE` stop. `convert_tracks` writes `$FF $FD` for
    *tune ended* -- an out-of-range position, deliberately, so the editor
    stops (h2g.frm:1206) -- and `legalise_restarts` only later rewrites it to
    0 so gt2reloc will pack the file at all. That 0 is a loop this tune never
    plays, so tying into it would suppress an attack the player does make on
    every pass but the fabricated one. Corpus: 5 of 711 voice orderlists end
    on a tied pattern and 2 of those 5 are `$FD`.

    The position is read as an index into `new_track`, which is what
    Goattracker's player will do with it (gsong.c:1344). The pre- and
    post-reindex numberings agree only at 0 -- one old entry can become
    several patterns -- and 0 is the only value `convert_tracks` and
    `legalise_restarts` ever produce, so nothing here depends on the wider
    claim. A transpose byte at the restart position is stepped over, for the
    same reason `reindex_tracks` lets `prev_ref` survive one: the reader
    consumes it and plays nothing, so the gate is still open when the pattern
    behind it arrives.

    Returns 1 if the restart position ended up tied, else 0.

    **The subtune's clock outranks it, and that is what makes this pass inert
    on today's corpus.** `apply_tempo`/`apply_tempos` write `CMD_SETTEMPO`
    into row 0 of voice 0's *entry reference* -- and they run after
    `reindex_tracks`, so they cannot see a command column this pass has
    already taken; `apply_tempos` simply skips such a pattern
    (`pattern[2] not in TEMPO_OVERWRITABLE`). A restart position of 0 makes the
    step this would tie exactly that entry reference, so on voice 0 the tie
    and the tempo want one column. Measured on Star_Paws, which is the only
    corpus file this pass reaches: taking the column dropped its tempo writes
    from **3 patterns to 1** (the converter's own log line), so subtunes 1 and
    2 played at the table's other value -- 4 frames a row where they want 11 --
    and subtune 1 read `melody 75% -> 37%`, `retrig 0.96 -> 0.30`, `drift
    -111 -> +1667`, with **all three voices** losing three quarters of their
    attacks though the tie was written on voice 0 alone. A whole subtune's
    clock against one note's attack is the same trade `reindex_tracks` already
    makes between the orderlist-tempo pass and `_apply_boundary_ties`, decided
    the same way. `tempo_voice` is that veto; `_apply_boundary_ties` never
    needs it because a boundary tie has a predecessor by construction and so
    can never land on position 0.

    **What this cannot express** even where the column is free: Goattracker
    starts a subtune at orderlist position 0 and every corpus restart position
    *is* 0, so the step this ties is also the step the song opens on. The
    original attacks that note on the first pass and ties it on every later
    one; one orderlist entry cannot say both.

    **THERE ARE THREE DECLINES HERE, NOT ONE, AND ONLY ONE OF THEM IS ON
    VOICE 0.** Censused by wrapping this function at its own call site and
    converting the corpus with its own presets -- 83 converted, 12 refused for
    having no Hubbard player -- 5 voice orderlists exit tied and 3 of those
    have an in-range restart:

        Flash_Gordon  s6 v0   restart 253 >= songlen 11   -- $FD, a stop
        Warhawk       s4 v2   restart 253 >= songlen  1   -- $FD, a stop
        Chimera       s0 v1   restart 0 -> pos 0          -- row 0 is $BE
        Star_Paws     s1 v0   restart 0 -> pos 1 == ref   -- the tempo veto
        Star_Paws     s2 v0   restart 0 -> pos 1 == ref   -- the tempo veto

    Chimera is the one this pass had been described as unable to reach and can
    reach perfectly well: it is on **voice 1**, so `tempo_voice` is False and
    the veto never runs. It declines in `_tie_step` because its restart
    pattern's row 0 is `GT_KEYOFF` ($BE), which sits just above `GT_LASTNOTE`
    ($BC) and so fails the note-range test. That is the RIGHT answer and not a
    limitation: a KEYOFF row is the player's own data saying *release here*,
    so there is no attack to suppress and nothing to tie into. So "every
    corpus instance is on voice 0" is false, and "this pass reaches nothing"
    is true for two unrelated reasons rather than one.

    **The veto lift is refuted again, at this head, on the subtunes that carry
    the ties.** The numbers above were taken before v0.5.330's `apply_tempos`,
    which clones a contested entry pattern instead of skipping blindly, so the
    trade could have changed; it has not. Forcing `tempo_voice=False` moves
    Star_Paws' bytes (c6b37cdc6cc8 -> fcc868e88ab5) and takes the converter's
    own tempo line from `in 3 pattern(s)` to `in 1`:

        subtune 1   melody .7481 -> .3663   seq .8636 -> .4571   pitch .9643 -> .3929
        subtune 2   melody .9869 -> .9647   seq .9854 -> .9649   pitch 1.0000 -> .9667
        subtune 0   unchanged on all three

    Subtune 0 being flat is the whole reason the original A/B read as harmless:
    it is the only subtune with no tie at the wrap, and it is the one a default
    trace looks at.

    **It IS expressible, and the price is the reason it is not taken.** To say
    both halves -- attacked on the first pass, tied on every later one -- the
    loop body has to appear twice, `[T P1..Pn T P1_tied..Pn $FF restart=n+2]`,
    so that the opening entry stays untied and keeps its `CMD_SETTEMPO` while
    the restart lands on a tied second copy; the veto then dissolves on its
    own. Star_Paws' two lists are 29 and 48 entries and would go to about 58
    and 96 against `MAX_TRACK_LEN` 255, plus a pattern copy each. The prize is
    one spurious attack per wrap on one file's two subtunes -- voice 0 of
    subtune 2 over-attacks by 3 in 60 s, and subtune 1 by 12 beside a voice-1
    deficit of -58 that this cannot touch. Near-doubling two orderlists inside
    the function whose last regression cost three quarters of a subtune's
    attacks is not worth that, so the pass declines on voice 0 by design. The
    day a file exercises it with more than one note at stake, the route is
    written down here and the decision is an A/B rather than a re-derivation.
    """
    if not exits_tied:
        return 0
    songlen = next((i for i, b in enumerate(new_track)
                    if b == GT_ORDER_RESTART), None)
    if songlen is None or songlen + 1 >= len(new_track):
        return 0                        # no marker, or no operand to read
    pos = new_track[songlen + 1]
    if pos >= songlen:
        return 0                        # a stop marker, not a loop
    while pos < songlen and new_track[pos] >= MAX_PATTERNS:
        pos += 1                        # a transpose the reader consumes
    if pos >= songlen:
        return 0
    if tempo_voice and pos == _entry_reference(new_track):
        return 0                        # the opening tempo owns that column
    return max(0, _tie_step(new_track, pos, patterns, copies, log))


# --------------------------------------------------------------------------
# Pulse phase: CMD_SETPULSEPTR on the note rows of a free-running sweep.
#
# The mechanics of the sweep live in goatwriter (PulsePhaseSim, the table
# builder); what lives HERE is everything that touches orderlists and
# patterns -- the play-order walk, the repeat-fold expansion, and the
# clone-per-vector discipline apply_tempos established: patterns are global
# and a phase belongs to an orderlist POSITION, so a pattern entered at two
# phases needs two copies, never an in-place edit.
# --------------------------------------------------------------------------

def _expand_repeats(track: List[int], fit: bool = True) -> tuple:
    """The track with every $D0-$DF fold written out, plus the index map.

    Playback-neutral by construction -- a fold IS its expansion -- but the
    restart operand indexes into the track, so it is remapped through the
    same table every other index goes through. Returns (new_track, old->new
    index map) or (None, None) where the expansion would not fit -- unless
    `fit` is False, which returns it anyway: the lockstep triangle walk
    still has to PLAY a voice it cannot write (that voice sweeps records
    another voice may sound), and never stores that expansion.
    """
    out: List[int] = []
    remap: dict = {}
    i, n = 0, len(track)
    while i < n:
        b = track[i]
        remap[i] = len(out)
        if b == GT_ORDER_RESTART:
            out.append(b)
            if i + 1 < n:
                remap[i + 1] = len(out)
                out.append(track[i + 1])
            i += 2
            continue
        if GT_REPEAT <= b < GT_REPEAT + 16 and i + 1 < n \
                and track[i + 1] < MAX_PATTERNS:
            plays = b - GT_REPEAT + 1
            remap[i + 1] = len(out)
            out += [track[i + 1]] * plays
            i += 2
            continue
        out.append(b)
        i += 1
    if fit and len(out) >= MAX_TRACK_LEN:
        return None, None
    # the restart operand is an index and must survive the shift
    songlen = next((k for k, v in enumerate(out) if v == GT_ORDER_RESTART), None)
    if songlen is not None and songlen + 1 < len(out):
        old_songlen = next(k for k, v in enumerate(track)
                           if v == GT_ORDER_RESTART)
        pos = track[old_songlen + 1]
        if pos < len(track):
            out[songlen + 1] = remap.get(pos, pos)
    return out, remap


def _phase_note_rows(pattern: List[int], live_instr: int, sims: dict):
    """Yield (row_index, kind, instr) walking one pattern's rows.

    kind: "note" for a played note, "row" for anything else. `live_instr`
    carries the last non-zero instrument byte in, exactly as the player
    does -- instrument 00 means KEEP.
    """
    rows = len(pattern) // 4
    for r in range(rows):
        note = pattern[4 * r]
        if note == GT_END_PATTERN:
            return
        instr = pattern[4 * r + 1] or live_instr
        if pattern[4 * r + 1]:
            live_instr = pattern[4 * r + 1]
        kind = "note" if GT_FIRSTNOTE <= note <= GT_LASTNOTE else "row"
        yield r, kind, instr


def _envelope_rows(patterns: List[List[int]],
                   tracks: List[List[int]]) -> frozenset:
    """(pattern, row) of every row `goatwriter.note_passes.
    _tied_instrument_envelopes` will put a `CMD_SETAD` / `CMD_SETSR` on.

    That pass runs after the pulse-phase walk (`build_sng`), on the tie rows
    that change the held instrument, and fills the tie's hold rows with the
    new instrument's envelope. The walk's `tie_hold` plan is placed on a
    hold row it reads as empty, so it has to know which rows are not:
    asked of the pass itself, on a copy, so the two cannot disagree. The
    envelope values are never read here, only whether a row is written, so
    every instrument the patterns name gets a dummy pair."""
    from .goatwriter.note_passes import _tied_instrument_envelopes
    named = {pat[k + 1] for pat in patterns for k in range(0, len(pat), 4)
             if pat[k + 1]}
    after = _tied_instrument_envelopes(
        [list(pat) for pat in patterns], {i: (0, 0) for i in named}, tracks)
    rows = set()
    for pn, (was, now) in enumerate(zip(patterns, after)):
        for k in range(0, len(was), 4):
            if (was[k + 2] != now[k + 2]
                    and now[k + 2] in (CMD_SETAD, CMD_SETSR)):
                rows.add((pn, k // 4))
    return frozenset(rows)


def collect_pulse_phases(patterns: List[List[int]], tracks: List[List[int]],
                         tempos: List[int], sims: dict, log=None,
                         free_rows: Optional[Dict[int, frozenset]] = None,
                         calls_per_frame: int = 1,
                         tri_start: Optional[list] = None,
                         event_rows: Optional[Dict[int, frozenset]] = None,
                         parity: frozenset = frozenset(),
                         tie_hold: int = 0, notes: bool = True,
                         unroll_passes: bool = False,
                         laps: Optional[list] = None,
                         tie_skip: frozenset = frozenset(),
                         whole_period: bool = False,
                         lap_ticks: int = 0):
    """Walk every subtune in play order and plan the phase of every note.

    Returns (phases, writes) or None where the plan cannot be trusted:
      phases -- {instrument byte: set of (width, direction)}; direction is
                +1 / -1 for a sweep, or `goatwriter.hold_direction(k)` for
                the triangle engine's HOLD (`_triangle_hold`)
      writes -- [(track index, slot index, {row: (instr, (width, dir))})]

    Declines a voice whose repeats will not expand inside the orderlist
    limit, logged, rather than guessing; a loop whose second pass opens its
    notes on different phases than its first cannot be expressed by a
    per-position command at all, so its first pass is anchored (logged).
    Tracks are MUTATED only by `_expand_repeats` (playback-neutral); the
    caller holds a snapshot to restore on decline. RETRACTED (the walk
    before the lockstep below): "a record sounded by two voices of one
    group shares one accumulator and the walk simulates voices
    independently" as a reason to decline -- the triangle engine's voices
    are now walked together (`_walk_triangle_group`).

    `sims` is one of two shapes and the sim says which (class attributes
    `RESEEDS` and `PER_VOICE`, both False on goatwriter.PulsePhaseSim and
    both True on goatwriter.PulseBoundsSim):

    * The triangle engine's accumulator is per RECORD and never reseeded.
      Every note is planned, at whatever phase the free-running sweep has
      reached. Its direction and delay counter are per VOICE -- see
      `tri_start` below -- and a record two voices sweep is stepped by
      both, which is why its three voices are walked in LOCKSTEP, tick by
      tick in the player's order (`_walk_triangle_group`). RETRACTED: "a
      record sounding on two voices declines the group".
    * The bounds engine's accumulator is per VOICE (Saboteur_II `$F59C,X` /
      `$F59F,X`, direction `$F572,X`, X the voice) and is RESEEDED to the
      record's width at every note whose note byte has bit 7 clear; only a
      bit-7 note free-runs. `free_rows` is that bit, per output pattern
      (`TrackIndex.free_rows`, via `inherit_free_rows`): the walk calls
      `reseed()` on every other note row, and plans a write ONLY for a
      free row -- a reseeding note's phase is the record's own `(seed, +1)`
      entry, which the instrument pointer already names
      (`build_pulse_phase_table` sets `starts[]` to it), so a command there
      is a no-op that costs packed bytes. Two voices may sound one record,
      since each has its own accumulator; the state carries across an
      instrument change on a voice, since the accumulator does; and a free
      note whose previous rows were under a record with no sim (rate 0) is
      treated as reseeding, since the state it would inherit is not
      simulated. `free_rows` None reads as "no free rows": every note
      reseeds and nothing is planned, which is today's output exactly.

    `tempos` are the steps one row advances a sim, per group, and the two
    engines are handed different units -- convert.py decides which:

    * **The bounds engine: OUR play calls a row (the GT tempo), with
      `calls_per_frame` the song's multiplier.** The player sweeps once per
      frame -- it is entered once per displayed frame whatever we pack at
      -- so calls are turned into frames here, with the remainder carried
      from row to row; at 1 the two clocks are the same and nothing
      changes. Measured before this existed: Saboteur_II (`-S3`, tempo 8)
      planned $756 where the original held $2B0, every free note three
      times too far along its sweep.
    * **The triangle engine: the ORIGINAL's ticks a row
      (`SongSpeeds.frames_for`), with `calls_per_frame` 1.** Read off the
      disassembly at 1dde44a (goatwriter.PulsePhaseSim has the addresses):
      the sweep steps once per TICK, a play call that passes the player's
      outer gate, and a row is the speed gate's reload + 1 ticks -- so
      neither our tempo, nor the multiplier, nor the outer gate's skip
      (Game_Killer one frame in ten, Rasputin an `R` its orderlist's
      `$FE nn` moves mid-song) enters the step count. RETRACTED (the
      shipped state from v0.5.488 to this change): "Passed as 1 for the
      triangle engine -- and that is NO LONGER a measured choice", with
      the GT tempo as the steps a row. That was the CALL clock: right only
      where a call is a tick, which is the `-S1` files without an outer
      gate the sim was validated on (5_Title_Tunes). RETRACTED as well:
      "Rasputin and One_Man_and_his_Droid read at chance on both clocks
      too" -- on the tick clock with the voice cells below they do not
      (`tests/test_pulse_phase.py` pins the figures).

    The older record, kept because its pairing lesson stands: "on
    Game_Killer (`-S9`) the walk's planned onset buckets agree with the
    original's 61% over the first 200 sweeping notes on the CALL clock
    against 21% on the frame clock" was an index slip (the plan's i-th
    entry against the i-th original attack whose width a frame on is $800
    or more, a list opening with a static $84D note the walk never plans);
    paired by NOTE both clocks read at chance, 0.135 and 0.215. The plan
    always reached the packed output -- every one of the first 200 planned
    voice-0 notes opens in the packed `-S9` trace on its planned width
    plus 0..9 table ticks along its planned direction -- so the loss was
    in the walk, which is what this change repairs.

    `parity` is the set of instrument bytes whose table is a held staircase
    with a two-tick hold (`goatwriter.parity_records`): a note of one of them
    that opens with the voice's delay counter at its reload (0) is planned
    as a `Counter0Phase` with `counter0` set, because its first step comes a
    tick sooner than a counter-1 note's. The pair itself, and so `phases`
    and every key built from it, is what it was; `convert` reads the flag.

    `unroll_passes` (the triangle engine only, default off) plans every later
    pass of a loop too, instead of anchoring the first (`_anchor_first_pass`):
    the walk runs `PULSE_PASS_PROBE` passes, finds the smallest period `P`
    after which the phases come round again, and writes the orderlist out
    `P` laps long so each lap carries its own `CMD_SETPULSEPTR`s
    (`_unroll_passes`). Where no period shows within the probe the voice is
    anchored as before. `whole_period` looks for a period up to the laps the
    orderlist holds, not `PULSE_PASS_PERIOD_MAX`, and writes all of it out or
    nothing: for `goatwriter.pulse_carry_stair`, whose later laps cost no
    pattern.

    `tie_hold` (the bounds engine only; `PULSE_TIE_HOLD_ROWS` rows, 0 = off)
    is the one-frame hold of the original's sweep on a TIE. A free (bit-7)
    note's row FETCHES, and the fetch path never reaches the sweep block
    (`detect.pulse_fetch_skips_sweep`; a program-counter trace of 27 corpus
    originals, 60 s of the start subtune each, found the sweep block in none
    of the 16,339 voice-frames in which the gate block ran), so the original's
    width holds one frame at every tie where Goattracker's free-running table
    steps through it -- one frame of sweep per row fetch, which is 192 frames
    apart on Knucklebusters_1's long notes. The sim already models the hold
    (`run(sim, tempo, skip_first=True)` on every note row); what was missing
    is the EMISSION, because the tie row's command column is its
    `CMD_TONEPORTA` and takes no `CMD_SETPULSEPTR`. With `tie_hold` the walk
    plans, on the first free hold row BEHIND AN EMPTY ROW within that many
    rows after a tie, the phase the sim has reached there, and the plain
    phase entry that row names re-aligns the table with the original: the
    error left is the tie row's own remaining frames (one step of sweep)
    instead of one step more at every tie for the rest of the note.
    The rows `_tied_instrument_envelopes` will fill after a tie that changes
    the instrument (`_envelope_rows`, asked of the pass itself) are not empty
    rows to this walk, and each one extends the wait by a row: a `CMD_SETAD`
    on the first hold row kept the "empty" row behind it from being the
    first row with `CMD_DONOTHING`, so the resync there delayed the new
    instrument's vibrato a row (Sigma_Seven, 28 of its 55 enveloped ties;
    `tests/test_tie_envelope_phase.py`).
    `notes=False` keeps every other free note unplanned (a file whose
    `pulse_phase` is off takes the tie resync alone).

    `tri_start` is the triangle engine's player state, one entry per group (a
    `(prefetch, voices)` pair: the ticks the player sweeps before its first
    fetch, and per voice X the `(instrument byte, direction, counter)` it
    starts from -- goatwriter.triangle_start and its `prefetch`):

    * **Direction and delay counter are per VOICE** (`dir,X` /
      `counter,X`) while the width is per record, so every record a voice
      sweeps is bound to one `PulseVoiceCell`, seeded from the image --
      Game_Killer's voice 0 starts DOWN. The old walk cloned both into
      each record, starting up at a zero count.
    * **The preroll is read, not fitted.** Before its first fetch each
      voice sweeps the instrument its image cell names, tick by tick in
      the player's order (X = 2, 1, 0), on group-level copies of the
      records -- so a record one voice prerolls and another later sounds
      carries the moved width over. RETRACTED: "Seven calls reproduces
      every one of 5_Title_Tunes voice 3's 188 measured onsets exactly
      ... A record that is NOT the voice's opening instrument is frozen
      until its first note and needs none" -- `PULSE_PHASE_PREROLL = 7`
      was a fit on one voice: the player's counter reads 3 against a
      reload of 3, so 3 ticks sweep before the first fetch, and seven up
      from a zero count is that voice's three down from its image cell
      (descending, count 1) mirrored. The rule that the preroll belongs
      to the FIRST NOTE's instrument was wrong as well: it belongs to the
      image's (Crazy_Comets' voice 2 sweeps record 16 from frame 0).

    Without `tri_start` the triangle walk has no preroll and seeds every
    voice's cell up at a zero count; convert.py always passes one, and
    declines the triangle walk where `triangle_start` cannot read it.

    `laps`, a list, is handed every anchored triangle voice's passes as
    (track, first, second, ...): two of them, or with `lap_ticks` every one
    that starts within that many ticks and the one after it.

    `event_rows` is the decoder's event starts per output pattern
    (`TrackIndex.event_rows` via `inherit_event_rows`): the rows on which
    the player FETCHED, every other row being a hold row it only counted
    down. The triangle player spends the fetch tick without stepping its
    sweep, on a note and a no-note event alike, so a pattern it names is
    read by it alone. A pattern it does not name -- or every pattern, with
    it None -- is read by its bytes, which see a note, a KEYOFF and a
    no-note row carrying an instrument byte, and are blind to a no-note
    event naming no instrument: that decodes to `$BD 00` with the command
    its hold rows repeat, byte for byte a hold row. Ignored by the bounds
    engine, which sweeps through a no-note fetch.
    """
    groups = len(tracks) // 3
    if len(tempos) != groups:
        raise ValueError(f"{groups} group(s), {len(tempos)} tempo(s)")
    per_voice = bool(sims) and all(getattr(s, "PER_VOICE", False)
                                   for s in sims.values())
    free_rows = free_rows or {}
    event_rows = event_rows or {}
    phases: dict = {}
    writes: list = []
    enveloped = (_envelope_rows(patterns, tracks)
                 if tie_hold and per_voice else frozenset())
    for g in range(groups):
        if not per_voice:
            _walk_triangle_group(g, patterns, tracks, max(1, tempos[g]), sims,
                                 calls_per_frame, tri_start, phases, writes,
                                 log, event_rows, parity, unroll_passes,
                                 laps, whole_period, lap_ticks)
            continue
        # The bounds engine: a per-voice accumulator, so each voice is
        # walked on its own copy of every record and no voice can move
        # another's phase.
        tempo = max(1, tempos[g])
        for v in range(3):
            ti = 3 * g + v
            expanded, _ = _expand_repeats(tracks[ti])
            if expanded is None:
                if log:
                    log(f"Pulse phase.............: subtune {g} voice {v} "
                        "cannot expand its repeats inside the orderlist "
                        "limit; declined")
                continue
            tracks[ti] = expanded
            track = expanded
            songlen = next((k for k, b in enumerate(track)
                            if b == GT_ORDER_RESTART), len(track))
            restart = track[songlen + 1] if songlen + 1 < len(track) else 0
            voice_sims = {num: sim.clone() for num, sim in sims.items()}
            if not voice_sims:
                continue

            def one_pass(start: int, live: int):
                out: dict = {}
                pos = start
                # The sim the voice's accumulator last ran under: an
                # instrument change carries the state over, and a run of
                # rows under a record with no sim loses it (None).
                cur = None
                # Our calls not yet turned into a whole frame of the
                # original's sweep -- see `calls_per_frame`.
                carry = 0
                # Rows left in which a free hold row may take the resync
                # `tie_hold` plans after a tie (0: none pending), and the
                # command column of the row before the one being read.
                pending = 0
                prev_cmd = 0

                def run(sim, calls: int, skip_first: bool = False) -> None:
                    nonlocal carry
                    total = carry + calls
                    carry = total % calls_per_frame
                    sim.advance(total // calls_per_frame, skip_first=skip_first)

                while pos < songlen:
                    b = track[pos]
                    if b >= MAX_PATTERNS or b >= len(patterns):
                        pos += 1
                        continue
                    free = free_rows.get(b, frozenset())
                    for r, kind, instr in _phase_note_rows(
                            patterns[b], live, voice_sims):
                        if instr:
                            live = instr
                        before, prev_cmd = prev_cmd, patterns[b][4 * r + 2]
                        if (b, r) in enveloped:
                            # A row that will hold the tie's envelope is not
                            # an empty row: the first empty row behind the
                            # tie is the one after it, so the resync waits
                            # for the row behind THAT (see `tie_hold`).
                            prev_cmd = prev_cmd or CMD_SETAD
                        sim = voice_sims.get(instr)
                        if sim is None:
                            cur = None
                            pending = 0
                            continue
                        if cur is not None and cur is not sim:
                            sim.width, sim.direction = cur.width, cur.direction
                            pending = 0
                        known = cur is not None
                        cur = sim
                        if pending:
                            row = patterns[b][4 * r:4 * r + 4]
                            if kind == "note":
                                pending = 0
                            elif (row[0] == GT_REST and not row[1] and not row[2]
                                  and not before and (b, r) not in enveloped):
                                # Not on the row straight after the tie: a
                                # CMD_SETPULSEPTR leaves the running command
                                # alone (gplay.c:441-451 sets only the
                                # pointer), so on that row the tie's
                                # CMD_TONEPORTA 00 would keep running --
                                # `freq = targetfreq; vibtime = 0` every call
                                # -- where an empty row resets it to the
                                # instrument's own vibrato (CMD_DONOTHING,
                                # gplay.c:383-386). The row behind this one
                                # is empty, so that reset has happened.
                                out.setdefault(pos, {})[r] = (instr, sim.phase())
                                pending = 0
                            else:
                                pending -= 1
                        if kind == "note":
                            if sim.RESEEDS and not (r in free and known):
                                sim.reseed()
                            elif sim.RESEEDS and patterns[b][4 * r + 2]:
                                # A free note whose command column is
                                # taken. Almost always the tie: a bit-7
                                # note is a legato note, and the tied row
                                # ALREADY free-runs in Goattracker, since
                                # CMD_TONEPORTA skips the new-note init
                                # that reloads the pulse pointer
                                # (gplay.c:353, player.s mt_newnoteinit
                                # `cmp #TONEPORTA / beq mt_nonewnoteinit`).
                                # Any other occupant outranks the phase in
                                # `apply_pulse_phase` regardless, so a plan
                                # here would only cost a pattern copy with
                                # nothing written into it -- 21 copies for
                                # 19 writes on Saboteur_II before this.
                                # `tie_hold` re-aligns the table on a later
                                # hold row instead (see the docstring).
                                pending = 0 if instr in tie_skip else tie_hold
                                # The rows the envelope pass takes behind
                                # the tie are not the walk's to wait in.
                                k = 1
                                while (b, r + k) in enveloped:
                                    pending += 1
                                    k += 1
                            elif instr and notes:
                                out.setdefault(pos, {})[r] = (instr, sim.phase())
                            run(sim, tempo, skip_first=True)
                        else:
                            run(sim, tempo)
                    pos += 1
                return out, live

            first, live = one_pass(0, 0)
            second, _ = one_pass(restart, live)
            _anchor_first_pass(g, v, ti, first, second, restart, phases,
                               writes, log)
    if not writes:
        return None
    return phases, writes


def _anchor_first_pass(g: int, v: int, ti: int, first: dict, second: dict,
                       restart: int, phases: dict, writes: list, log) -> None:
    """Record one voice's FIRST-pass phases as its writes.

    The loop's second pass re-enters wherever the free-running accumulator
    happens to be, and a per-position command cannot follow that -- so the
    FIRST pass's phases are anchored and every later loop repeats them.
    That is not a shim: the original's own re-entry phase is an accident of
    arithmetic, not a composed value, and the cost is one width jump at the
    loop seam against a whole pass of restored phasing. Logged so a reader
    knows which kind of file this is.

    RETRACTED: "5_Title_Tunes' whole 120s trace is a single pass, so no
    re-entry was ever even observed". The original repeats every 3072 frames
    (61.3 s), so a 180 s window holds three passes, and its pulse registers
    agree with the anchored plan on 2-9% of frames at every sweep from the
    second. `unroll_passes` (`_unroll_passes`) plans those passes instead."""
    stable = all(second.get(pos, first[pos]) == first[pos]
                 for pos in first if pos >= restart)
    if not stable and log:
        log(f"Pulse phase.............: subtune {g} voice {v} "
            "re-enters its loop mid-sweep; the first pass's phases "
            "are anchored and every repeat plays them")
    for pos, rows in first.items():
        writes.append((ti, pos, rows))
        for (num, ph) in rows.values():
            phases.setdefault(num, set()).add(ph)


# Passes of a loop the unrolling walk (`unroll_passes`) plays before it judges
# the phases periodic: a period `P` is believed when `P` and the passes after
# the first agree for every pass the probe reaches, so the probe holds two
# periods of the longest one the walk will write out and one to compare
# against (`PULSE_PASS_PERIOD_MAX` = 4 -> 9).
PULSE_PASS_PERIOD_MAX = 4
PULSE_PASS_PROBE = 2 * PULSE_PASS_PERIOD_MAX + 1


def _pass_signature(rows_by_pos: dict, restart: int) -> dict:
    """One loop pass's plan as a comparable value: {position: {row: (record,
    width, direction, counter0)}} over the positions the loop replays.
    `Counter0Phase` compares equal to the plain pair, so its flag is read out."""
    return {pos: {r: (num, tuple(ph), bool(getattr(ph, "counter0", False)))
                  for r, (num, ph) in rows.items()}
            for pos, rows in rows_by_pos.items() if pos >= restart and rows}


def _unroll_passes(g: int, v: int, tracks: List[List[int]], per_pass: list,
                   restart: int, ends: list, phases: dict, writes: list,
                   log, period_max: int = PULSE_PASS_PERIOD_MAX,
                   window: bool = True) -> bool:
    """Write one voice's loop out `P` laps long when its phases repeat every
    `P` passes, so each lap's notes carry the phase the original reaches
    there, and record every lap's phases as writes. False (nothing touched,
    the caller anchors the first pass) where the voice does not loop, the
    second pass already agrees with the first, no period of at most
    `PULSE_PASS_PERIOD_MAX` laps shows within the probe, or the longer
    orderlist would not fit.

    The original's sweep is one accumulator per record that steps only while
    the record sounds, so a loop whose sweeping notes take `n` ticks leaves
    the next pass `n` ticks further round the triangle: 5_Title_Tunes' lead
    sweeps 1024 frames a pass of 3072 against a 96-frame triangle, 64 frames
    further on a pass, and the third pass is back where the first began.
    The anchored plan plays the first pass's phases for ever; at the second
    pass's sweeps the pulse registers agree on 2-4% of frames
    (`tests/test_pulse_unroll.py`)."""
    ti = 3 * g + v
    track = tracks[ti]
    songlen = next((k for k, b in enumerate(track) if b == GT_ORDER_RESTART),
                   len(track))
    body = songlen - restart
    if body <= 0 or songlen + 1 >= len(track) or len(per_pass) < 3:
        return False
    sigs = [_pass_signature(m, restart) for m in per_pass]
    if sigs[1] == sigs[0]:
        return False
    period = None
    for p in range(1, period_max + 1):
        if all(sigs[k + p] == sigs[k] for k in range(1, len(sigs) - p)):
            period = p
            break
    # Laps that cover the listening window (`PULSE_PHASE_WINDOW_SECONDS`):
    # where the phases show no period inside the probe, every pass the
    # window reaches still gets its own and the loop returns to the first
    # pass's after it -- no worse past the window than the anchored plan.
    reach = PULSE_PHASE_WINDOW_SECONDS * PULSE_PHASE_FRAMES_PER_SECOND
    need = next((k + 1 for k, t in enumerate(ends[:len(sigs)]) if t >= reach),
                None) if window else None
    if period is not None and (need is None or period <= need):
        # The first pass's body is the loop's own where it already agrees
        # with the pass a period on; otherwise the loop re-enters one lap
        # further.
        folded = sigs[period] == sigs[0]
        laps = period - 1 if folded else period
    elif need is not None and need >= 2:
        period, folded, laps = None, True, need - 1
    else:
        return False
    if songlen + laps * body + 2 > MAX_TRACK_LEN - 1:
        return False
    new_restart = restart if folded else restart + body
    track[:] = (track[:songlen] + track[restart:songlen] * laps
                + [GT_ORDER_RESTART, new_restart] + track[songlen + 2:])
    for pos, rows in per_pass[0].items():
        writes.append((ti, pos, rows))
        for (num, ph) in rows.values():
            phases.setdefault(num, set()).add(ph)
    for k in range(1, laps + 1):
        for pos, rows in per_pass[k].items():
            if pos < restart or not rows:
                continue
            writes.append((ti, pos + k * body, rows))
            for (num, ph) in rows.values():
                phases.setdefault(num, set()).add(ph)
    if log:
        log(f"Pulse phase.............: subtune {g} voice {v} "
            + (f"loops its sweep every {period} pass(es); " if period else
               "has no sweep period inside the probe; ")
            + f"the orderlist is written out {laps + (1 if folded else 0)} "
            "lap(s) long so each carries its own phases")
    return True


def _triangle_rows(track: List[int], songlen: int, restart: int,
                   patterns: List[List[int]],
                   event_rows: Optional[Dict[int, frozenset]] = None):
    """Every row one voice plays, in play order, as
    (pass, position, row, kind, instr, fetch): the first pass from position
    0, then the loop from `restart` over and over. Ends where a pass plays
    no row or the restart is a stop (at or past the song's end).

    `instr` carries the last instrument byte, 0 before any row names one
    (the lead-in). `fetch` is whether the row OPENS an event, and so spends
    its first tick in the player's fetch rather than its sweep: a note, and
    the two no-note rows that can be read off a pattern as an event's
    first -- a KEYOFF (a rest under `rest_keyoff`, a past-table rest note,
    a pre-instrument note silenced: Gerry_the_Germ subtune 3 holds $D40
    across frame 817, the KEYOFF row four rows after its D-5) and a no-note
    row carrying an instrument byte (Zoids voice 0 holds $E40 across frame
    1105, a `$BD 01` row). A no-note event with neither is byte for byte a
    hold row, so where the decoder's event starts reach the pattern
    (`event_rows`, see `collect_pulse_phases`) they decide which no-note
    rows are fetches, and the bytes only where they do not."""
    live, start, npass = 0, 0, 0
    while True:
        played = False
        for pos in range(start, songlen):
            b = track[pos]
            if b >= MAX_PATTERNS or b >= len(patterns):
                continue
            pat = patterns[b]
            fetches = (event_rows or {}).get(b)
            for r, kind, instr in _phase_note_rows(pat, live, {}):
                played = True
                if instr:
                    live = instr
                fetch = (kind == "note"
                         or (r in fetches if fetches is not None
                             else (pat[4 * r] == GT_KEYOFF
                                   or bool(pat[4 * r + 1]))))
                yield npass, pos, r, kind, instr, fetch
        if not played or restart >= songlen:
            return
        start, npass = restart, npass + 1


class _NoteDur:
    """`_triangle_rows` with the duration field of the event each row belongs
    to, for the accumulate engine's vibrato carry (`goatwriter.lo_phase`).

    The player's `LDA note,X / AND #$1F` is the event's length in ticks less
    one, and one row is one tick, so the field is the count of rows from a
    fetch row to the next one, less one. `last_dur` is that field for the row
    `__next__` returned last; a row before the first fetch (the lead-in) has
    the image's own, which the player's note byte holds until it fetches."""

    def __init__(self, rows, lead_dur: int) -> None:
        self.it = iter(rows)
        self.buf: list = []
        self.dur = self.last_dur = lead_dur

    def __iter__(self):
        return self

    def _fill(self, n: int) -> None:
        while len(self.buf) < n:
            row = next(self.it, None)
            if row is None:
                return
            self.buf.append(row)

    def __next__(self):
        self._fill(1)
        if not self.buf:
            raise StopIteration
        row = self.buf.pop(0)
        if row[5]:
            self._fill(32)
            run = 1
            for nxt in self.buf:
                if nxt[5]:
                    break
                run += 1
            self.dur = min(run, 32) - 1
        self.last_dur = self.dur
        return row


def _triangle_hold(x: int, sim, recs: dict, cells: list, cur: list,
                   lead: list) -> Optional[int]:
    """The direction `hold_direction(k)` voice `x`'s note opens on, if the
    record is HELD: two or more voices sweep it, and what `x` reads on every
    step after this fetch is one constant `k` steps from the width it opens
    on. None otherwise (the plan is then `(width, direction)`, a sweep).

    A phase `(w, d)` is a promise that the voice's reads walk away from `w`
    along `d`. The record's width is per record and its direction per voice,
    so voices X = 2, 1, 0 stepping one record up and down by the same step
    on the same tick put it back where it was by the end of the tick, and
    each voice's read -- taken after ITS step -- is the same on every step:
    Devils_Galop instrument 10 on voices 0 and 1 opens both on $F00 and
    then reads $F00 (voice 0) and $E80 (voice 1) for the whole note, where
    the per-voice phases `($F00, up)` and `($F00, down)` ramp away in
    opposite directions. A table cannot say that with a direction alone,
    so a hold names the width it settles on as a count of steps
    (`goatwriter.hold_direction`).

    Read off the lockstep state the walk is in -- `recs`, `cells` and `cur`
    (the rows being played, the fetch flag at index 5) -- by stepping a
    scratch copy of the record for as many ticks as both voices' counters
    take to repeat twice over, on the assumption that every voice sweeping
    the record keeps sweeping it (the rows are not read ahead; where a
    partner leaves inside the note `_hold_resume` says so afterwards, from
    the reads the walk then sees). Two voices
    at least must sweep it: one voice alone holds a record only if its step
    is nil, which is not a hold the plan needs a word for. The current tick
    is finished first -- the voices after `x` in the loop still step in it,
    unless they are fetching too. The routine writes the SID's pulse
    registers only on a tick it stepped, so a read is the width after one
    of `x`'s own steps and a tick its counter spends counting down reads
    nothing.

    **The opening width stays on the register until `x`'s first step**, one
    tick after the fetch or more where its delay counter is still counting
    (`delay` ticks apart in the worst case): the direction carries that
    wait in TICKS (`goatwriter.hold_direction`'s `wait`), which the table
    spends as a longer rest row before the held width (`_phase_block`
    turns ticks into play calls with the multiplier). Devils_Galop's voice 1 reads $F00 for one
    frame after an attack, or for two."""
    sharers = [y for y in (2, 1, 0) if cur[y] is not None
               and recs.get(cur[y][4] or lead[y]) is sim]
    if x not in sharers or len(sharers) < 2:
        return None
    scratch = {y: PulseVoiceCell(cells[y].direction, cells[y].counter)
               for y in sharers}
    rec = sim.clone(scratch[x])
    opens = sim.width

    def step(y: int) -> None:
        rec.cell = scratch[y]
        rec.advance(1)
    for y in sharers:
        if y < x and not cur[y][5]:
            step(y)
    reads = []
    first_tick = None
    for t in range(2 * max(1, sim.delay) + 2):
        for y in sharers:
            before = rec.width
            step(y)
            if y == x and rec.width != before:
                reads.append(rec.width)
                if first_tick is None:
                    first_tick = t
    if not reads or len(set(reads)) != 1:
        return None
    away = (reads[0] - opens + 0x800) % 0x1000 - 0x800
    if away % sim.step:
        return None
    return hold_direction(away // sim.step, first_tick or 0)


# How many of a voice's reads after its hold must be the lone sweep's before
# the hold is called ended (`_hold_resume`), and how many of them are checked
# against it. One read is as likely a glitch of the partner's fetch tick.
HOLD_RESUME_MIN_READS = 2
HOLD_RESUME_PROBE = 3


class _OpenHold:
    """A hold the lockstep walk is still inside: the plan slot it wrote, the
    record it sweeps with, and every read of the voice's own steps since the
    fetch -- `(tick, width read, width the record is left on at the end of
    that tick, the voice's direction, its counter)`."""

    __slots__ = ("slot", "row", "instr", "sim", "code", "held", "start",
                 "reads", "pending")

    def __init__(self, slot: dict, row: int, instr: int, sim, code: int,
                 held: int, start: int) -> None:
        self.slot, self.row, self.instr, self.sim = slot, row, instr, sim
        self.code, self.held, self.start = code, held, start
        self.reads: list = []
        self.pending: Optional[int] = None


def _hold_resume(h: "_OpenHold") -> Optional[tuple]:
    """`(n, w2, d2)` if the hold `h` ENDED while its note sounded: the voice
    held its width for `n` ticks and its reads after that are the sweep of
    the voice ALONE on the record from `(w2, d2)`, the state the last tick
    of the hold left. None where the hold lasted to the note's end, or what
    follows is not that sweep (a new partner steps the record too).

    The partner that kept a record still can leave: Monty_on_the_Run's
    instrument 11 on voice 0 reads $F00 for 150 frames and then $F80, $000,
    $080 ... up the record's band, its partner having moved on to another
    record. A table that holds to the voice's next command reads $F00 for
    the whole note. Only a run of reads that never returns to the held
    width counts (`HOLD_RESUME_MIN_READS`): a partner's fetch tick is one
    tick of the record left unrestored, which Devils_Galop's voice 1 shows as
    a read or two off the hold and then back on it, again and again -- not
    an end, and not modelled. The voice's first read must be the held width
    (the lookahead that planned the hold read it the same way). The check is
    the sweep itself: the first `HOLD_RESUME_PROBE` reads after the hold,
    ticks and widths, must be what `PulsePhaseSim` gives the voice alone."""
    reads = h.reads
    if not reads or reads[0][1] != h.held:
        return None
    last = max(i for i, rd in enumerate(reads) if rd[1] == h.held)
    suffix = reads[last + 1:]
    if len(suffix) < HOLD_RESUME_MIN_READS:
        return None
    tick, _, width, direction, counter = reads[last]
    wait = hold_wait(h.code)
    n = tick - h.start - wait
    if n < 1:
        return None
    probe = suffix[:HOLD_RESUME_PROBE]
    alone = h.sim.clone(PulseVoiceCell(direction, counter))
    alone.width = width
    seen = []
    for t in range(tick + 1, probe[-1][0] + 1):
        before = alone.width
        alone.advance(1)
        if alone.width != before:
            seen.append((t, alone.width))
    if seen != [(rd[0], rd[1]) for rd in probe]:
        return None
    return n, width, direction


def _close_hold(h: "_OpenHold") -> None:
    """The voice's note is over (it fetches again, or the walk ends): if its
    hold ended on the way (`_hold_resume`), say so in the plan."""
    then = _hold_resume(h)
    if then is None:
        return
    instr, (width, _) = h.slot[h.row]
    h.slot[h.row] = (instr, (width, hold_direction(
        hold_steps(h.code), hold_wait(h.code), then)))


class Counter0Phase(tuple):
    """A planned `(width, direction)` that says whether the note opened with
    its voice's delay counter at the reload (`counter0`): equal to, and
    hashing as, the plain pair, so every plan built from it is the plan
    there always was and only `convert` reads the flag
    (`goatwriter.parity_direction`)."""

    def __new__(cls, width: int, direction: int, counter0: bool = False):
        self = super().__new__(cls, (width, direction))
        self.counter0 = counter0
        return self

    def __getnewargs__(self):
        return (self[0], self[1], self.counter0)


def _walk_triangle_group(g: int, patterns: List[List[int]],
                         tracks: List[List[int]], tempo: int, sims: dict,
                         calls_per_frame: int, tri_start: Optional[list],
                         phases: dict, writes: list, log,
                         event_rows: Optional[Dict[int, frozenset]] = None,
                         parity: frozenset = frozenset(),
                         unroll: bool = False,
                         laps: Optional[list] = None,
                         whole: bool = False,
                         lap_ticks: int = 0) -> None:
    """The triangle engine's walk of one group: its three voices in
    LOCKSTEP, tick by tick, X = 2, 1, 0 within each tick -- the player's
    own loop order.

    **Why lockstep.** The width is per RECORD and the direction and delay
    counter are per VOICE, so a record two voices sweep is stepped by both,
    each in its own direction on its own count. Rows are synchronous across
    a group's voices (one speed gate, `frames_for` ticks a row for all
    three), so the walk can run them together: on each tick every voice
    either spends it in a fetch -- and a note's phase is the record's width
    at that moment, with the voices after it in the loop not yet stepped --
    or steps the record it is sweeping with its own cell. Human_Race
    subtune 0 is the carrier: voice 1 sweeps image instrument 1 (record 0)
    for its first 16 frames while voice 0 sounds it, and the original
    reads $880 on voice 1 and $900 on voice 0 at frame 1 -- two $80 steps
    on one record in one tick, X = 1 then X = 0. The walk taking voices one
    at a time had to decline voice 1 there ("that lead-in is not modelled
    and the voice is declined", RETRACTED), and a record two voices SOUND
    declined the whole group ("a record sounds on two voices of subtune N;
    the accumulator is shared and the plan declines the subtune",
    RETRACTED). Where every record is swept by one voice only the lockstep
    plans exactly what the voice-at-a-time walk did: a voice's records are
    then touched by that voice alone, in the same order. (That walk also
    swept only the records a voice SOUNDS; a no-note instrument row naming
    some other record now sweeps it with the voice's cell, as `LDA instr,X`
    does. Measured: under forced `pulse_phase` the six files the old walk
    declined move and no other file does -- see
    tests/test_triangle_lockstep.py.)

    Every voice is PLAYED -- including one whose repeats will not expand
    inside the orderlist limit, which is not planned (logged) but still
    sweeps what it sweeps. A voice plans its FIRST pass and is played until
    its second is through (`_anchor_first_pass`), the other voices looping
    on meanwhile as the original's would. The records are copies per group
    (each subtune starts from the file image), moved first by the preroll
    -- see `tri_start` in `collect_pulse_phases`."""
    prefetch, voices = (tri_start[g] if tri_start is not None else (0, ()))
    cells = [PulseVoiceCell(*voices[x][1:]) if x < len(voices)
             else PulseVoiceCell() for x in range(3)]
    # The instrument each voice sweeps until a row names one: the image's.
    # Subtune 4 of Gerry_the_Germ holds record 17 on voice 0 from frame 0
    # to its first note at 289, sweeping through every rest before it;
    # Crazy_Comets subtune 0 voice 2 sweeps record 16 for 96 rows, and the
    # direction its cell is left in is the one its first note opens on.
    lead = [voices[x][0] if x < len(voices) else 0 for x in range(3)]
    recs = {num: sim.clone() for num, sim in sims.items()}
    carry_on = any(getattr(sim, "VIB_CARRY", False) for sim in recs.values())
    for n in range(prefetch):
        for x in (2, 1, 0):
            sim = recs.get(lead[x])
            if sim is not None:
                sim.cell = cells[x]
                if carry_on and getattr(sim, "VIB_CARRY", False):
                    sim.pending_carry = sim.carry_for(n, sim.lead_dur[x])
                sim.advance(1)
    rows: list = [None] * 3
    restarts = [0] * 3
    planned: list = []
    for v in range(3):
        ti = 3 * g + v
        expanded, _ = _expand_repeats(tracks[ti])
        if expanded is None:
            if log:
                log(f"Pulse phase.............: subtune {g} voice {v} "
                    "cannot expand its repeats inside the orderlist "
                    "limit; declined (still played: it sweeps what it "
                    "sweeps)")
            track = _expand_repeats(tracks[ti], fit=False)[0]
        else:
            tracks[ti] = track = expanded
            planned.append(v)
        songlen = next((k for k, b in enumerate(track)
                        if b == GT_ORDER_RESTART), len(track))
        restarts[v] = track[songlen + 1] if songlen + 1 < len(track) else 0
        rows[v] = _triangle_rows(track, songlen, restarts[v], patterns,
                                 event_rows)
        if carry_on:
            rows[v] = _NoteDur(rows[v], next(
                sim.lead_dur[v] for sim in recs.values()
                if getattr(sim, "VIB_CARRY", False)))
    npasses = PULSE_PASS_PROBE if unroll else 2
    period_max = PULSE_PASS_PERIOD_MAX
    if unroll and whole:
        # The most laps any of the group's orderlists holds, and two periods
        # of that to believe it by.
        bodies = [(tracks[3 * g + v].index(GT_ORDER_RESTART), restarts[v])
                  for v in planned]
        period_max = max([period_max]
                         + [(MAX_TRACK_LEN - 3 - end) // (end - at) + 1
                            for end, at in bodies if end > at])
        npasses = 2 * period_max + 1
    probe = {v: npasses for v in planned}
    if laps is not None and not unroll and lap_ticks:
        # Every pass that starts inside `lap_ticks`, and the one after it.
        from .goatwriter.pulse import pattern_rows
        for v in planned:
            track = tracks[3 * g + v]
            loop = track[restarts[v]:track.index(GT_ORDER_RESTART)]
            body = tempo * sum(len(pattern_rows(patterns[b])) for b in loop
                               if b < min(MAX_PATTERNS, len(patterns)))
            if body > 0:
                probe[v] = max(npasses, -(-lap_ticks // body) + 1)
    ends: list = [[], [], []]          # tick each voice's pass k ended at
    passes = {v: [{} for _ in range(probe[v])] for v in planned}
    cur = [next(rows[x], None) for x in range(3)]
    cur_dur = [getattr(rows[x], "last_dur", 0) for x in range(3)]
    carry = 0
    now = 0                          # original ticks walked in this group
    open_holds: dict = {}
    while any(cur[v] is not None and cur[v][0] < probe[v] for v in planned):
        total = carry + tempo
        carry = total % calls_per_frame
        ticks = total // calls_per_frame
        for k in range(max(1, ticks)):
            for x in (2, 1, 0):
                if cur[x] is None:
                    continue
                npass, pos, r, kind, instr, fetch = cur[x]
                sim = recs.get(instr or lead[x])
                if sim is None:
                    continue
                if k == 0 and fetch:
                    # (A note before any row names an instrument sweeps the
                    # lead-in record but is not planned: our side plays it
                    # on whatever Goattracker's channel holds.)
                    # A hold goes on through the voice's rests and its
                    # legato ties: neither reloads the pulse pointer (the
                    # tie's command column is taken, so `apply_pulse_phase`
                    # writes nothing there), and the table keeps holding.
                    # A note of any other kind, or another record, ends it.
                    tie = (x in passes and kind == "note"
                           and patterns[tracks[3 * g + x][pos]][4 * r + 2]
                           == CMD_TONEPORTA)
                    hold = open_holds.get(x)
                    if hold is not None and ((kind == "note" and not tie)
                                             or hold.sim is not sim):
                        _close_hold(open_holds.pop(x))
                    if (kind == "note" and instr and x in passes
                            and npass < probe[x]):
                        fixed = getattr(sim, "FIXED_DIRECTION", None)
                        held = (None if fixed is not None else
                                _triangle_hold(x, sim, recs, cells, cur, lead))
                        slot = passes[x][npass].setdefault(pos, {})
                        if fixed is not None:
                            # The accumulate engine (`goatwriter.lo_phase`):
                            # one width, no direction, no hold.
                            slot[r] = (instr, (sim.width, fixed))
                        elif held is not None:
                            slot[r] = (instr, (sim.width, held))
                        else:
                            # The delay counter at its reload: the first step
                            # comes a tick sooner than on the other parity
                            # (`Counter0Phase`).
                            ph = (sim.width, cells[x].direction)
                            if instr in parity and cells[x].counter == 0:
                                ph = Counter0Phase(*ph, True)
                            slot[r] = (instr, ph)
                        if held is not None and not tie:
                            open_holds[x] = _OpenHold(
                                slot, r, instr, sim, held,
                                (sim.width + hold_steps(held) * sim.step)
                                & 0xFFF, now)
                    continue
                if k < ticks:
                    before = sim.width
                    sim.cell = cells[x]
                    if carry_on and getattr(sim, "VIB_CARRY", False):
                        # The play call's own number: the frame counter the
                        # vibrato block folds (`sim.carry_for`).
                        sim.pending_carry = sim.carry_for(prefetch + now,
                                                          cur_dur[x])
                    sim.advance(1)
                    hold = open_holds.get(x)
                    if (hold is not None and hold.sim is sim
                            and sim.width != before):
                        hold.pending = sim.width
            # The reads of this tick, with the state it left the record in:
            # a voice after X in the loop has stepped it since X read.
            for x, hold in open_holds.items():
                if hold.pending is not None:
                    hold.reads.append((now, hold.pending, hold.sim.width,
                                       cells[x].direction, cells[x].counter))
                    hold.pending = None
            now += 1
        after = [next(rows[x], None) if cur[x] is not None else None
                 for x in range(3)]
        cur_dur = [getattr(rows[x], "last_dur", 0) if after[x] is not None
                   else cur_dur[x] for x in range(3)]
        for x in range(3):
            if (cur[x] is not None and after[x] is not None
                    and after[x][0] != cur[x][0]):
                ends[x].append(now)
        cur = after
    for hold in open_holds.values():
        _close_hold(hold)
    for v in planned:
        if unroll and _unroll_passes(g, v, tracks, passes[v], restarts[v],
                                     ends[v], phases, writes, log,
                                     period_max, not whole):
            continue
        first, second = passes[v][:2]
        _anchor_first_pass(g, v, 3 * g + v, first, second, restarts[v],
                           phases, writes, log)
        if laps is not None:
            # The anchored voice's first two passes, for the finished-song
            # pass that writes the second out (`goatwriter.pulse_lap`), and
            # with `lap_ticks` the later ones (`goatwriter.pulse_recut`).
            laps.append((3 * g + v, *passes[v]))


# Pattern slots `apply_pulse_phase` leaves unspent when it writes the tie
# resyncs (`reserve`): the filter loop `build_sng` places afterwards clones
# the voice's entry pattern (`filters.place_filter_loop`), and a table the
# resyncs filled took Delta_13's cutoff loop with it.
PULSE_TIE_HOLD_RESERVE = 4

# How many rows past a tie `collect_pulse_phases(tie_hold=...)` looks for a
# free hold row to carry the re-alignment `CMD_SETPULSEPTR`. Each row waited
# is a row of the original's held frame left uncorrected (one sweep step, on
# Knucklebusters_1 six frames), so it is short: in the corpus a tie is
# followed by a bare hold row or by the tempo/ADSR commands the next row or
# two take.
PULSE_TIE_HOLD_ROWS = 3

# The window a listener (and `fidelity.py`) judges a conversion in, seconds.
# `apply_pulse_phase` spends its scarce pattern copies on the notes that
# sound inside it first.
PULSE_PHASE_WINDOW_SECONDS = 180.0
PULSE_PHASE_FRAMES_PER_SECOND = 50.0


def _row_start_rows(track: List[int], patterns: List[List[int]]) -> Dict[int, int]:
    """Orderlist position -> the row index (from the track's start) at which
    that position's pattern begins. Positions that are not a pattern
    reference (a transpose, the restart marker) take no rows; the walk
    stops at the restart marker, the end of what plays first time through.
    """
    starts: Dict[int, int] = {}
    at = 0
    for pos, b in enumerate(track):
        if b == GT_ORDER_RESTART:
            break
        if b >= MAX_PATTERNS or b >= len(patterns):
            continue
        starts[pos] = at
        pat = patterns[b]
        rows = len(pat) // 4
        for r in range(rows):
            if pat[4 * r] == GT_END_PATTERN:
                rows = r
                break
        at += rows
    return starts


def _settempo_calls(value: int) -> Optional[int]:
    """Play calls a row lasts after `CMD_SETTEMPO value`, or None where the
    value is not a plain song tempo (gplay.c:494-505: under $80 sets all
    three channels; `newtempo >= 3` is decremented; a stored tempo under 2
    is the funktempo table, whose row length is not one number)."""
    if value >= 0x80 or value < 2:
        return None
    return value + 1 if value == 2 else value


def _tempo_changes(track: List[int], patterns: List[List[int]]
                   ) -> Dict[int, int]:
    """Row index (from the track's start) -> the calls a row lasts from it,
    for every `CMD_SETTEMPO` the first pass through the orderlist plays."""
    changes: Dict[int, int] = {}
    for pos, row0 in _row_start_rows(track, patterns).items():
        pat = patterns[track[pos]]
        for r in range(len(pat) // 4):
            if pat[4 * r] == GT_END_PATTERN:
                break
            if pat[4 * r + 2] == CMD_SETTEMPO:
                calls = _settempo_calls(pat[4 * r + 3])
                if calls is not None:
                    changes[row0 + r] = calls
    return changes


def _row_clock(changes: Dict[int, int], base_seconds: float,
               calls_per_frame: float):
    """Row index -> seconds from the subtune's start, following `changes`
    (row -> calls a row lasts from there on) from `base_seconds` a row."""
    marks = [(0, 0.0, base_seconds)]
    for row in sorted(changes):
        at, t, secs = marks[-1]
        new = changes[row] / (50.0 * calls_per_frame)
        if row == at:
            marks[-1] = (at, t, new)
        else:
            marks.append((row, t + (row - at) * secs, new))
    rows = [m[0] for m in marks]

    def clock(row: int) -> float:
        at, t, secs = marks[bisect_right(rows, row) - 1]
        return t + (row - at) * secs
    return clock


def _carries_wide_sweep(pat: List[int], r: int) -> bool:
    """True where row `r` opens a `$68` note whose first hold row holds the
    `STORED_DEPTH_MARK` (`stored_wave.sweep_depths`). `_vibrato_command_pass`
    turns the mark into the note's wide `CMD_VIBRATO` and writes it on every
    FREE row of the note's block, row 0 included -- so a `CMD_SETPULSEPTR` on
    row 0 would take the column and the note's first row would sweep at the
    instrument's own depth instead (Devils_Galop's opening note under forced
    `pulse_phase`, `tests/test_stored_wave_sweep_depth.py`). One column per
    row, and the sweep is the more audible of the two: the note keeps the
    record's own width and the column stays free."""
    k = 4 * (r + 1)
    return (k + 3 < len(pat) and pat[k + 2] == 4
            and pat[k + 3] >= STORED_DEPTH_MARK)


def apply_pulse_phase(patterns: List[List[int]], tracks: List[List[int]],
                      writes: list, index: dict, log=None,
                      row_seconds: Optional[List[float]] = None,
                      calls_per_frame: Optional[float] = None,
                      first_group: Optional[int] = None,
                      reserve: int = 0) -> int:
    """Write the planned CMD_SETPULSEPTR commands, always into copies.

    One clone per distinct (pattern, command vector), shared across every
    slot that wants the same vector -- `_tie_step`'s rule. A row whose
    command column is already taken keeps its command (the tempo pass ran
    first and a subtune's clock outranks one note's phase); the skip is
    counted and logged rather than silent.

    **Which clones survive a full pattern table.** The table holds
    `MAX_PATTERNS`; a plan that fits is written in plan order, exactly as
    before. A plan that does NOT fit used to lose its tail -- the tracks
    handed over last, i.e. the later subtunes -- whatever those notes were
    worth. With `row_seconds` (the seconds one row of group `g` lasts,
    `row_seconds[g]`; convert.py derives it from the clock the walk ran
    on) each clone is ranked by the command rows it serves that START
    inside `PULSE_PHASE_WINDOW_SECONDS` of its own subtune's beginning
    (every slot sharing the clone adds its own), then by the rows it serves
    in all, then by plan order. A clone costs one pattern whatever it
    serves, so taking the largest first maximises the in-window rows the
    capacity buys. The play time is an ESTIMATE -- rows times the subtune's
    row length, which starts at `row_seconds` and, given `calls_per_frame`
    (play calls our side makes a frame), follows the plain `CMD_SETTEMPO`
    rows the three tracks of the subtune carry (the orderlist tempos the
    tempo pass wrote); without it the row length stays constant.
    A row whose command column is taken serves nothing. Without
    `row_seconds` there is no clock to rank by and the plan order stands.

    **`reserve` pattern slots are left to the passes that run after this
    one** and make copies of their own (Delta's free-running filter loop
    clones the voice's entry pattern in `build_sng`: with three tie-resync
    copies taking the last three slots its loop was "no room for it" and
    Delta_13's cutoff agreement went 100% -> 14%). 0, the default, is the
    table's whole `MAX_PATTERNS` as before.

    **The start subtune ranks first** (`first_group`, listen-sub99-gremlins).
    The in-window ranking maximises rows over ALL subtunes, which on a file
    whose plan is many times the table's room (Gremlins: 348 clones wanted,
    11 free) hands every copy to the subtune with the cheapest rows and none
    to the one a player opens on: the start subtune's voice 2 (67 clones,
    299 note rows) reached 0 of 299 while subtune 1 reached 224 of 598. A
    clone serving a note row of `first_group` is therefore kept ahead of every
    other, then ranked as above; `None` keeps the global ranking.
    """
    limit = MAX_PATTERNS - max(0, reserve)

    def usable(src: List[int], vector) -> bool:
        return not all(src[4 * r + 2] == CMD_SETPULSEPTR and src[4 * r + 3] == e
                       for r, e in vector)

    slots = []
    for (ti, pos, rows) in writes:
        target = tracks[ti][pos]
        if target >= len(patterns):
            continue
        vector = tuple(sorted(
            (r, index[(num, ph[0], ph[1])])
            for r, (num, ph) in rows.items()
            if (num, ph[0], ph[1]) in index))
        if not vector:
            continue
        slots.append((ti, pos, target, vector))

    keep = None
    if row_seconds is not None:
        starts: Dict[int, Dict[int, int]] = {}
        score: dict = {}
        firsts: set = set()
        clocks: dict = {}
        order: dict = {}
        for (ti, pos, target, vector) in slots:
            src = patterns[target]
            if not usable(src, vector):
                continue
            key = (target, vector)
            order.setdefault(key, len(order))
            if ti not in starts:
                starts[ti] = _row_start_rows(tracks[ti], patterns)
            g = ti // 3
            secs = row_seconds[g] if g < len(row_seconds) else None
            if secs is not None and calls_per_frame and g not in clocks:
                merged: Dict[int, int] = {}
                for t3 in tracks[3 * g:3 * g + 3]:
                    merged.update(_tempo_changes(t3, patterns))
                clocks[g] = _row_clock(merged, secs, calls_per_frame)
            inside = served = 0
            for r, _ in vector:
                if src[4 * r + 2] != 0 or _carries_wide_sweep(src, r):
                    continue
                served += 1
                if secs is not None and pos in starts[ti]:
                    row = starts[ti][pos] + r
                    when = (clocks[g](row) if g in clocks else row * secs)
                    if when < PULSE_PHASE_WINDOW_SECONDS:
                        inside += 1
            have = score.get(key, (0, 0))
            score[key] = (have[0] + inside, have[1] + served)
            if served and first_group is not None and g == first_group:
                firsts.add(key)
        room = limit - len(patterns)
        if len(score) > room:
            ranked = sorted(score, key=lambda k: (k not in firsts,
                                                  -score[k][0], -score[k][1],
                                                  order[k]))
            keep = set(ranked[:max(0, room)])

    clones: dict = {}
    written = skipped = 0
    for (ti, pos, target, vector) in slots:
        track = tracks[ti]
        src = patterns[target]
        # already carrying exactly this vector (a shared clone reused)
        if not usable(src, vector):
            continue
        key = (target, vector)
        if key not in clones:
            if len(patterns) >= limit or (
                    keep is not None and key not in keep):
                if log:
                    log("Pulse phase.............: pattern table full, a "
                        "phase clone was dropped")
                skipped += len(vector)
                continue
            copy = list(src)
            for r, e in vector:
                if copy[4 * r + 2] == 0 and not _carries_wide_sweep(copy, r):
                    copy[4 * r + 2], copy[4 * r + 3] = CMD_SETPULSEPTR, e
                    written += 1
                else:
                    skipped += 1
            clones[key] = len(patterns)
            patterns.append(copy)
        track[pos] = clones[key]
    if log and (written or skipped):
        log(f"Pulse phase.............: CMD_SETPULSEPTR on {written} note "
            f"row(s) in {len(clones)} pattern copy(ies)"
            + (f", {skipped} skipped over occupied columns" if skipped else ""))
    return written


def reindex_tracks(tracks: List[List[int]], track_index: List[List[int]],
                   pack: bool = False,
                   floor: int = GT_COMMAND_FLOOR,
                   log=None,
                   dropped: Optional[List[int]] = None,
                   split: Optional[List[int]] = None,
                   patterns: Optional[List[List[int]]] = None,
                   max_rows: int = GT_DEFAULT_ROWS,
                   tempos: Optional[List[dict]] = None,
                   tempo_calls: Optional[List[dict]] = None,
                   tempo_clocks: Optional[List[dict]] = None,
                   fades: Optional[List[dict]] = None,
                   keep_literal=None,
                   tempo_restarts: Optional[List[dict]] = None,
                   fade_places: Optional[List[dict]] = None
                   ) -> List[List[int]]:
    """Rewrite each orderlist's pattern numbers to their post-slicing indices.

    `keep_literal(ti, track, patterns)` names the indices of `track` (the
    unpacked orderlist) whose runs `pack` must write out step by step
    (`pack_repeats(literal=...)`); the packed track is dropped back to the
    ordinary packing where it would be over the length limit.

    The length check runs at the end of each track so that `pack` -- which only
    becomes possible once the final numbering is known -- gets to act before a
    track is judged too long.

    A track over Goattracker's 254-byte orderlist limit costs its *subtune*,
    not the file. Aborting the whole conversion threw away everything else the
    tune contained: across the corpus exactly one subtune is over-long in each
    affected file, and that one abort discarded 25 good subtunes of Gremlins,
    18 of Monty on the Run and 2 of Knucklebusters.

    The subtune is replaced wholesale rather than truncated. Cutting one voice
    short while its neighbours play on makes that voice loop early and drift
    against them for the rest of the subtune -- a subtune that sounds wrong,
    which is worse than one that is plainly absent. Indices of dropped subtunes
    are appended to `dropped`, and of split ones to `split`, for callers that
    report them.

    Before dropping, a cut into consecutive subtunes is attempted -- see
    split_subtune, which refuses any cut that would restart the other voices
    out of phase.

    If nothing survives, the caller's own emptiness check refuses the file:
    a .sng of nothing but placeholders is exactly the fake success v0.5.26
    removed.
    """
    new_tracks: List[List[int]] = []
    merge_cache: dict = {}      # shared, so one merged pattern serves every voice
    tempo_copies: dict = {}     # (pattern, value) -> the copy carrying it
    fraction_copies: dict = {}  # see _compensate_fractional_rows
    tie_copies: dict = {}       # pattern -> the copy whose row 0 is tied
    fade_copies: dict = {}      # (pattern, level) -> the copy carrying D0level
    # Present only on a TrackIndex, which is what convert_patterns returns; a
    # hand-built list simply gets no boundary ties.
    exits_tied = getattr(track_index, "exits_tied", None)
    for ti, track in enumerate(tracks):
        new_track: List[int] = []
        # Positions of this track whose *predecessor* pattern leaves the gate
        # open. See _apply_boundary_ties.
        tied_steps: Set[int] = set()
        prev_ref: Optional[int] = None
        # Where each of this track's own positions ended up, for the tempo
        # pass below. One old entry can become several (a sliced pattern), and
        # the tempo belongs on the first of them.
        moved: Dict[int, int] = {}
        expect_operand = False
        for at, b in enumerate(track):
            moved[at] = len(new_track)
            if expect_operand:
                # Restart position following $FF: an ordinary small number that
                # must NOT be re-indexed as a pattern reference.
                new_track.append(b)
                expect_operand = False
            elif b == GT_ORDER_RESTART:
                new_track.append(b)
                expect_operand = True
            elif b >= floor:
                # Transpose command, already in Goattracker encoding. Passes
                # through, but -- unlike the original's sticky end-marker flag
                # -- does NOT stop re-indexing the rest of the track. Mega
                # Apocalypse-family transposes emit $E0-$FF, so the old latch
                # silently left every pattern number after the first transpose
                # pointing at pre-split indices.
                #
                # `floor` moves with the player dialect. Using Goattracker's
                # own $D0 here read a version-0 pattern number of $D0-$FD as a
                # command and emitted it verbatim, losing the reference and
                # inventing a repeat or transpose in its place.
                new_track.append(b)
            else:
                # A transpose byte between two pattern references is consumed
                # by the orderlist reader and plays nothing, so `prev_ref`
                # deliberately survives one: the gate the previous pattern left
                # open is still open when the next one's first note arrives.
                if (exits_tied is not None and prev_ref is not None
                        and prev_ref < len(exits_tied) and exits_tied[prev_ref]):
                    tied_steps.add(at)
                prev_ref = b
                new_track.extend(track_index[b] if b < len(track_index) else [])
        # Before packing, and that is the whole reason it is here rather than
        # in a pass of its own: the tempo rides in a *copy* of the pattern it
        # lands on, so substituting the copy's number is what keeps
        # `pack_repeats` from folding that step back into the run around it.
        # A pass after packing would have to undo a repeat to say anything.
        if tempos and ti < len(tempos) and tempos[ti] and patterns is not None:
            _apply_orderlist_tempos(new_track, moved, tempos[ti], patterns,
                                    tempo_copies, log)
            # Same placement, for the same reason (its edits ride in copies
            # `pack_repeats` must see), and after the changes it measures
            # from: each segment's exact row against the value written.
            if tempo_calls and ti < len(tempo_calls) and tempo_calls[ti]:
                _compensate_fractional_rows(
                    new_track, moved, tempo_calls[ti], patterns,
                    fraction_copies, log,
                    clocks=(tempo_clocks[ti] if tempo_clocks
                            and ti < len(tempo_clocks) else None),
                    restarts=(tempo_restarts[ti] if tempo_restarts
                              and ti < len(tempo_restarts) else None))
        # Same placement, and for the same two reasons: the tie rides in a
        # *copy*, so it has to be substituted before pack_repeats can fold the
        # step back into the run around it -- and after the tempo pass, whose
        # copy owns the same command column (a step that is both is left to
        # the tempo, which is a whole subtune's clock against one note's
        # attack). Only one corpus player has orderlist tempos at all and no
        # entry of it is ever entered tied, so the two never meet today.
        if tied_steps and patterns is not None:
            _apply_boundary_ties(new_track, moved, tied_steps, patterns,
                                 tie_copies, log)
        # And the boundary the list closes on, which is the one every step of
        # the pass above cannot reach: `prev_ref` is this track's last pattern
        # reference, and the wrap plays the restart position with whatever gate
        # it left open. See _apply_wrap_tie for why only an in-range restart
        # position counts, and why voice 0 of a subtune yields to the tempo
        # `apply_tempos` writes into that same row after this runs.
        if (patterns is not None and exits_tied is not None
                and getattr(track_index, "wrap_tie", True)
                and prev_ref is not None and prev_ref < len(exits_tied)):
            _apply_wrap_tie(new_track, patterns, tie_copies,
                            bool(exits_tied[prev_ref]), ti % 3 == 0, log)
        # A position-driven master volume (`fades`, one {position: level} map
        # per track): after the passes whose copies own row 0 for their own
        # reasons (a step that is also a tempo keeps the tempo), before
        # `pack_repeats`, which would fold the unrolled steps into one repeat.
        if fades and ti < len(fades) and fades[ti] and patterns is not None:
            if fade_places is None:
                n = _apply_orderlist_master_fades(new_track, moved, fades[ti],
                                                  patterns, fade_copies, log)
            else:                       # `master_fade_fetch_row`
                from .master_fade import apply_fetch_fades
                n = apply_fetch_fades(new_track, moved, fades[ti],
                                      fade_places[ti], patterns, fade_copies,
                                      log)
            if log:
                log(f"Master fade.............: track {ti}: {n} of "
                    f"{len(fades[ti])} position(s) carry D0v")
        packed = pack_repeats(new_track) if pack else new_track
        if pack and keep_literal is not None and patterns is not None:
            lit = keep_literal(ti, new_track, patterns)
            if lit:
                spelled = pack_repeats(new_track, lit)
                if len(spelled) < MAX_TRACK_LEN:
                    packed = spelled
        # Merging is attempted only for a track that would otherwise cost its
        # subtune, so no track that already fits is rewritten and the fixture
        # cannot move.
        if len(packed) >= MAX_TRACK_LEN and patterns is not None:
            packed = compact_orderlist(new_track, patterns, max_rows, pack,
                                       merge_cache)
        new_tracks.append(packed)

    # Voices come in threes; one over-long voice takes its subtune with it,
    # because a subtune missing a voice does not play the tune either.
    out: List[List[int]] = []
    for first in range(0, len(new_tracks), 3):
        group = new_tracks[first:first + 3]
        longest = max((len(t) for t in group), default=0)
        if longest < MAX_TRACK_LEN:
            out += group
            continue
        subtune = first // 3

        # Prefer cutting the subtune into consecutive parts over losing it, but
        # only where the cut keeps the other voices in phase -- see
        # split_subtune. Falls back to dropping when no such cut exists.
        parts = (split_subtune(group, patterns, pack)
                 if patterns is not None and len(group) == 3 else None)
        if parts:
            if log:
                log(f"Subtune ${subtune:X} orderlist is {longest} bytes; split "
                    f"into {len(parts)} consecutive subtunes")
            if split is not None:
                split.append(subtune)
            for voices in parts:
                out += voices
            continue

        if log:
            log(f"*** SUBTUNE ${subtune:X} ORDERLIST IS {longest} BYTES, OVER "
                f"GOATTRACKER'S {MAX_TRACK_LEN - 1}-BYTE LIMIT -- DROPPED ***")
        if dropped is not None:
            dropped.append(subtune)
        out += [list(DEFAULT_TRACK) for _ in range(3)]
    return out

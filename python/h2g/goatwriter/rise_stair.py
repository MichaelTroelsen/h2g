"""Bit $02's chromatic rise under the arpeggio, as a pattern-side stair.

**The same pass writes the FALL** (`detect.EffectFall`, Las_Vegas_Video_Poker
$537B): the rise's block with `DEC note,X` three times, so the note index drops
three semitones every fourth counter step. Everything below holds with the sign
and the step size read off the player (`RiseBlock.step`, `.mask`); the one
addition is a record with no arpeggio program (`stair_kinds`), whose stair
steps are TIES (`CMD_TONEPORTA 00`) because it has no note entry for a
zero-speed toneportamento to be heard through.

**And the DELAYED fall** (`DelayedFall`, Star_Paws $B370, the corpus's only
file with it): bit $08 drops the note index a semitone every other frame of
the note's AGE once the age reaches the record's own delay byte, the age
being the frames since the voice's last event fetch -- not a global counter,
so the steps fall at `delayed_stair_steps` from the note's fetch and need no
counter phase. Records 7, 8 and 18 set it (delays 8, 14, 8); the pitch
sequence (bit $10) adds its step to the falling index, which the wavetable's
relative note entries do on a toneportamento that moves nothing. It runs
AFTER the filter passes (`build_sng`), which read a step row as an event, and
files each patched pattern's note column in `det.top_cols` beside the old
one (`_carry_top`), or the past-table pass loses the pattern's top rows.

**So does a record that RISES with no arpeggio** (`rise_only_records`: bit $02
set, bit $04 clear -- Thrust `$04` effect $02 and `$13` effect $03). The rise
block runs for it all the same and there is no arpeggio block after it, so
the new note just stays: the trace prints each step as a tie, 3-6 of them
across a 20-27 frame note. Its wavetable program used to glide
(`_rise_speed_index`'s `CMD_PORTAUP`), and a glide prints every call as a
`(+ xxxx)` bend: 247 slides and 40848 of bend on the 690 frames after voice
1's first such note, the original's none. The program no longer glides where
this pass will write the ties (`rise_only_stair_records` reads every input
the plan needs ahead; `Detection.rise_tie_records` is what the wavetable
recorded, so a record is never left with neither). Thrust is the only mover:
`bend` 2.56x -> 2.27x, `travel` 0.77x -> 0.81x, `tie` 0.86x -> 0.87x (-t 180,
presets, v0.5.700 base). Kentilla `$05` (effect $03) is NOT given these ties:
it is on the drum's own program, which never glided, and the stair there moved
its past-table pins and cost it melody 100% -> 98%
(tests/test_thrust_below_99.py).
It gets the TAIL instead (`RISE_TAIL`, `rise_stair_plan`): ties only on the
rows after its program has stopped, so none meets a program entry, each the
note the player's own table names -- round and past its end
(tests/test_rise_tail.py).

A record setting the rise (bit $02) AND the nibble arpeggio (bit $04) runs
both blocks every working frame, rise first (Warhawk $13A2 then $13CD,
Spellbound $E2FF then $E326):

    LDA effect / AND #$02 / BEQ out
    LDA counter / AND #$03 / BNE out     ; one step in four
    INC note,X                           ; the voice's note index
    LDA note,X / ASL / TAY / LDA freqtbl,Y ... STA $D400/$D401

and the arpeggio then reads the note index the rise has just raised, so the
pair CLIMBS together: Spellbound $11 (effect $56) plays `+0 +0 -5 +0 -4 +1
-4 +1 -3 +2 ...`, a semitone every four counter steps, +60 by the end of
its 281 frames. The wavetable cannot carry it (`goatwriter/wavetable.py`,
the EMITTER LIMIT note beside the rise branch): a note entry sets the
frequency from the PATTERN note, so no portamento survives the arpeggio's
next entry, and unrolled the stair is four entries a semitone.

**The climb goes on the pattern side, one note per semitone, spelled so
that it moves nothing but the note.** A row with a note and `CMD_TONEPORTA`
skips the note init (player.s `mt_newnoteinit`: `cmp #TONEPORTA / beq
mt_nonewnoteinit`, ahead of the wave pointer load; gplay.c:354) and the
gate-off at the fetch (player.s `mt_normalnote` `beq mt_rest`, gplay.c:928)
but still stores the note (`sta mt_chnnote,x`, gplay.c:350), so the
instrument's program runs on and its next note entry is relative to the new
note (player.s `mt_wavefreq` `adc mt_chnnote,x`, gplay.c:719-720). Speed
`$00` would be the tie, which ALSO pulls the frequency to the note on every
call the program does not set one (player.s `mt_effect_3_found`, gplay.c:810
`!cptr->cmddata`) -- the arpeggio's hold calls, so the low half would sound
the base note. A speed-table row of `$0000` instead: the toneportamento
then moves the frequency by zero (player.s `mt_effect_3_up`/`_down` add or
subtract `mt_temp1/2`; gplay.c:827/837 `freq +=/-= speed`), and only the
program's own note entries are heard. GTS5 only: a GTS2 file stores no
speed table, and its loader reads the column as the speed itself, where 0
is the tie (gsong.c:315-317, gtable.c:862 `if (!data) return -1`).

**Where the steps fall.** The counter steps once a working frame (the call
that passes the outer gate; `fixed_arp_counter_base`), so on the k-th working
frame after a note's fetch it reads `base + first + a * frames + k`, where
`a` is the note's row in the lap and `frames` the subtune's row in working
frames -- the clock `fixed_arp_phases` walks. A step lands on every frame
where that is a multiple of four, EXCEPT a frame on which the voice fetches
an event: the fetch tick runs no effect (Spellbound $E086 `JMP $E367`), so
Spellbound's 128-row note, which re-fetches a gate-off event every 32 rows
on a step frame, climbs 60 semitones where 63 steps' worth of frames pass.
A step `o` working frames into a row goes on that row (early by `o`) or on
the next (late by `frames - o`), whichever is nearer, the earlier on a tie.

A step goes in where every play of its orderlist position -- one lap and
the restart's -- asks for the same note, and a pattern the positions
disagree on is copied (`rise_stair_plan`). The step is written absolute
(the note's own plus the steps so far), so a step that cannot be placed
costs only the rows until the next one. A climb stops at Goattracker's top
pattern note (`GT_LAST_NOTE`): Thrust's `$17` notes stop at +35 of the
original's 48 and 52.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from ..detect import Detection, _effect_byte_address
from ..search import search_file
from ..sidfile import SidFile, find_freq_table
from .constants import (CMD_TONEPORTA, FIXED_ARP_RESET_WINDOW, FORMAT_GTS5,
                        GT_FIRST_NOTE, GT_LAST_NOTE, GT_MAX_TABLELEN, GT_REST,
                        PACKED_PATTERN_LIMIT, _SONG_MAX_PATTERNS)
from . import arpeggio as _gw_arpeggio
from . import pre_note_hr as _gw_pre_note_hr
from . import pulse as _gw_pulse
from . import tempo as _gw_tempo

# `LDA counter / AND #$03 / BNE out`: one rise in four counter steps.
RISE_STEP_MASK = 0x03
# The speed-table row a step's toneportamento names: a speed of zero.
RISE_STAIR_SPEED = (0x00, 0x00)
# The rise block, both spellings of its increment (`detect._find_effect_
# routines`): `INC abs,X` (`FE`, Warhawk) and `INC zp,X` (`F6`, Spellbound).
RISE_BLOCK_INCREMENTS = ("FE", "F6")
# Seam for tests/test_thrust_below_99.py: False restores the glide for a record
# that sets the rise and no arpeggio (`rise_only_records`).
RISE_ONLY_STAIR = True
# Seam for tests/test_rise_tail.py: False restores the climb that stops where
# the record's own wavetable program stops (`rise_tail_note`).
RISE_TAIL = True
# Whether the tail's climb past the note table plays the bytes that follow it
# (`rise_tail_note`); False skips those steps and holds the last note.
RISE_TAIL_PAST_TABLE = True
# Seam for tests/test_delayed_fall.py: False leaves a delayed fall
# (`DelayedFall`) unemitted, as it was before the stair learned it.
DELAYED_FALL = True
# How a delayed fall's step is spelled: "arp" (a zero-speed toneportamento, the
# program's own note entries play the stepped note) or "tie" (CMD_TONEPORTA 00).
DELAYED_FALL_KIND = "arp"


@dataclass(frozen=True)
class RiseBlock:
    """The rise (or fall) block's file offset and the counter it divides."""
    at: int
    counter: int
    zp: bool
    step: int = 1           # semitones per step, signed: -3 for the fall
    mask: int = RISE_STEP_MASK
    arp: bool = True        # the nibble arpeggio divides the SAME counter


def rise_block(sid: SidFile, det: Detection) -> Optional[RiseBlock]:
    """The rise block and its counter, or None.

    The same search `detect._find_effect_routines` makes, with the counter
    read off the block's second load, and only where the arpeggio block
    (`{effect} 29 04 F0 ?? {effect} 4A 4A 4A 4A 8D ?? ?? A0 02 C9 0C F0 02
    A0 01 8C ?? ??`, Warhawk $13CD) divides the SAME counter -- the stair is
    in the counter's phase only if the alternation is too.
    """
    found = _effect_byte_address(sid, det)
    if not found:
        return None
    addr, zp = found
    load = f"A5 {addr:02X}" if zp else f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    any_load = "A5 ??" if zp else "AD ?? ??"
    width = 2 if zp else 3
    data = sid.data
    fall = det.effect_fall
    if fall is not None:
        ctr_load = (f"A5 {fall.counter:02X}" if fall.zp
                    else f"AD {fall.counter & 0xFF:02X} {fall.counter >> 8:02X}")
        arp = search_file(data, f"{load} 29 04 F0 ?? {load} 4A 4A 4A 4A 8D "
                          f"?? ?? A0 02 C9 0C F0 02 A0 01 8C ?? ?? "
                          f"{ctr_load} 29") >= 1
        return RiseBlock(at=fall.at, counter=fall.counter, zp=fall.zp,
                         step=-fall.steps, mask=fall.mask, arp=arp)
    for inc in RISE_BLOCK_INCREMENTS:
        at = search_file(data,
                         f"{load} 29 02 F0 ?? {any_load} 29 03 D0 ?? {inc}")
        if at < 1:
            continue
        op = at + width + 4 + 1
        counter = data[op] if zp else data[op] | data[op + 1] << 8
        ctr_load = (f"A5 {counter:02X}" if zp
                    else f"AD {counter & 0xFF:02X} {counter >> 8:02X}")
        arp = search_file(data, f"{load} 29 04 F0 ?? {load} 4A 4A 4A 4A 8D "
                          f"?? ?? A0 02 C9 0C F0 02 A0 01 8C ?? ?? "
                          f"{ctr_load} 29")
        if arp < 1:
            return None
        return RiseBlock(at=at, counter=counter, zp=zp)
    return None


def rise_counter_base(sid: SidFile, block: RiseBlock) -> Optional[int]:
    """What the counter reads on working frame `k`, less `k`.

    `frame_counter_base` for an absolute counter. A zero-page one has the
    same two shapes in `INC zp` / `LDA #0 / STA zp` (Spellbound $E01B
    `INC $C1` ... $E024 `LDA #$00 / STA $C1`, the new-song reset): base 0
    where the reset follows the increment, None where it does not -- a
    zero-page byte is not in the file image to read a start from.
    """
    if not block.zp:
        return _gw_arpeggio.frame_counter_base(sid, block.counter)
    data = sid.data
    inc = search_file(data, f"E6 {block.counter:02X}")
    if inc < 1:
        return None
    reset = data.find(bytes([0xA9, 0x00, 0x85, block.counter]), inc,
                      inc + FIXED_ARP_RESET_WINDOW)
    return 0 if reset >= 0 else None


def rise_arp_records(sid: SidFile, det: Detection, records: int) -> List[int]:
    """The records whose program is the arpeggio's AND that rise.

    Bits $02 and $04 both set, with a nonzero interval nibble: a zero nibble
    is not emitted as an arpeggio at all (`_wavetable_entries`, `arp_note ==
    0`), so its program has no note entry for a stair to move. A drum bit
    beside them is fine -- that record keeps the arpeggio shape and only
    gains the noise tick.
    """
    out = []
    for i in range(records):
        base = det.instr_start + i * det.instr_stride
        if base + 7 >= len(sid.data):
            break
        fx = sid.data[base + 7]
        if fx & 0x06 == 0x06 and fx >> 4:
            out.append(i)
    return out


def rise_only_records(sid: SidFile, det: Detection, records: int) -> List[int]:
    """The records that set the rise (bit $02) and NOT the arpeggio (bit $04).

    The rise block runs for every record with bit $02, whatever else the record
    sets, and writes `$D400/$D401` from the note table on the step frame. With
    no arpeggio block after it the new note simply stays: the same climb as the
    rise+arp records', with no program to alternate over it (Thrust `$04` and
    `$13`, Kentilla `$05`). Their steps are ties, as the fall's are on a record
    with no arpeggio (`stair_kinds`).
    """
    out = []
    for i in range(records):
        base = det.instr_start + i * det.instr_stride
        if base + 7 >= len(sid.data):
            break
        if sid.data[base + 7] & 0x06 == 0x02:
            out.append(i)
    return out


def rise_only_stair_records(sid: SidFile, det: Detection,
                            effects: bool = True) -> frozenset:
    """The 0-based records whose rise the pattern-side stair now writes as
    ties, so their wavetable program must not glide as well; empty where the
    stair will not run.

    The same gates `rise_stair_plan` applies before it plans anything, read
    ahead: a record dropped from the glide here and then declined there would
    play flat, so every input the plan needs is checked, not only the bit.
    """
    if (not RISE_ONLY_STAIR or not effects or det.arp_fixed_up
            or det.effect_fall is not None
            or not (det.effect_rise and det.effect_arp)):
        return frozenset()
    block = rise_block(sid, det)
    if block is None or rise_counter_base(sid, block) is None:
        return frozenset()
    if (_gw_arpeggio.fixed_arp_first_fetch(sid, det) is None
            or _gw_tempo.find_song_speeds(sid, det) is None):
        return frozenset()
    return frozenset(rise_only_records(sid, det, det.instr_used))


def stair_kinds(sid: SidFile, det: Detection, records: int,
                block: RiseBlock) -> Dict[int, Tuple[str, int]]:
    """{0-based record: ('arp' | 'tie', arpeggio interval)} for every record
    the stair moves; the interval is 0 for a tie.

    The rise's are the rise+arpeggio records (`rise_arp_records`), all 'arp',
    and the rise-only records whose glide the wavetable took out
    (`Detection.rise_tie_records`), 'tie'.
    The fall's are every record setting bit $02: 'arp' where the record
    runs the nibble arpeggio (its next note entry plays the stepped note, so
    a zero-speed toneportamento is enough), 'tie' where it does not -- the
    program has no note entry, and a `CMD_TONEPORTA 00` tie is what pulls the
    frequency to the new note (gplay.c:810). A fixed-up arpeggio (the other
    dialect) is not a nibble program, so its records are not 'arp'.
    """
    if det.effect_fall is None:
        out = {i: ("arp", 0) for i in rise_arp_records(sid, det, records)}
        if RISE_ONLY_STAIR:
            # Only the records whose glide the wavetable actually left out: a
            # record on the drum's own shape (Kentilla `$05`) never had one.
            out.update({i: ("tie", 0) for i in det.rise_tie_records})
        return out
    out: Dict[int, Tuple[str, int]] = {}
    for i in range(records):
        base = det.instr_start + i * det.instr_stride
        if base + 7 >= len(sid.data):
            break
        fx = sid.data[base + 7]
        if not fx & 0x02:
            continue
        nibble = fx & 0x04 and fx >> 4 and block.arp and not det.arp_fixed_up
        out[i] = ("arp", fx >> 4) if nibble else ("tie", 0)
    return out


@dataclass(frozen=True)
class DelayedFall:
    """A bit's note-index fall that waits for the record's own delay."""
    at: int         # file offset of the block's effect-byte load
    bit: int        # the effect-byte bit that switches it on
    steps: int      # semitones per step: how many `DEC note,X` the block runs
    mask: int       # one step every `mask + 1` frames of the note's age
    age: int        # address of the per-voice frames-since-fetch counter
    delay: int      # address the delay is read from, indexed by the record
    note: int       # address of the per-voice note index it decrements


# Star_Paws $B370, the corpus's only file in this dialect (a corpus scan of
# `{effect} 29 bb F0 ?? BD ?? ?? D9 ?? ?? 90 ?? 29 mm D0 ?? DE` finds no
# other, tests/test_delayed_fall.py):
#
#     B370  29 08        AND #$08 / BEQ out
#           BD AD B8     LDA age,X        ; frames since the event's fetch
#           D9 17 BA     CMP delay,Y      ; the RECORD's delay byte
#           90 07        BCC out          ; younger than the delay: no step
#           29 01        AND #$01 / BNE out   ; every other frame of age
#           DE 2C B5     DEC note,X       ; a semitone down
#
# The compare leaves A as the age, so the `AND` divides the AGE (not a global
# counter): the steps land on the frames where the age is a multiple of
# `mask + 1`, from the first such frame at or past the delay. `age` is zeroed
# on every event the voice fetches (Star_Paws $B0C5), and the fetch frame
# runs no effect, so the age on the k-th frame after a fetch is k.
def find_delayed_fall(sid: SidFile, det: Detection) -> Optional[DelayedFall]:
    found = _effect_byte_address(sid, det)
    if not found:
        return None
    addr, zp = found
    if zp:
        return None
    load = f"AD {addr & 0xFF:02X} {addr >> 8:02X}"
    data = sid.data
    for bit in (0x08, 0x04, 0x01, 0x02, 0x10, 0x20, 0x40, 0x80):
        at = search_file(
            data, f"{load} 29 {bit:02X} F0 ?? BD ?? ?? D9 ?? ?? 90 ?? "
                  f"29 ?? D0 ?? DE ?? ??")
        if at >= 1:
            break
    else:
        return None
    mask = data[at + 16]
    if mask == 0 or mask & (mask + 1):       # 1, 3, 7 ...: a low-bits mask
        return None
    age = data[at + 8] | data[at + 9] << 8
    delay = data[at + 11] | data[at + 12] << 8
    op = at + 19
    note = data[op + 1] | data[op + 2] << 8
    first = data[op:op + 3]
    steps = 0
    while data[op + steps * 3:op + (steps + 1) * 3] == first and steps < 12:
        steps += 1
    return DelayedFall(at=at, bit=bit, steps=steps, mask=mask, age=age,
                       delay=delay, note=note)


def delayed_fall_delays(sid: SidFile, det: Detection,
                        records: int) -> Dict[int, int]:
    """{0-based record: the delay byte} for every record that sets the
    delayed fall's bit (`DelayedFall`). The delay is read from the
    player's own table, `delay + stride * record` (the compare's `CMP
    delay,Y` with Y the record's offset)."""
    df = find_delayed_fall(sid, det)
    out: Dict[int, int] = {}
    if df is None:
        return out
    for i in range(records):
        base = det.instr_start + i * det.instr_stride
        if base + 7 >= len(sid.data):
            break
        if not sid.data[base + 7] & df.bit:
            continue
        at = sid.to_offset(df.delay + det.instr_stride * i)
        if 0 <= at < len(sid.data):
            out[i] = sid.data[at]
    return out


def delayed_stair_steps(span: int, fetches: frozenset, delay: int,
                        mask: int) -> List[Tuple[int, int]]:
    """[(working frame from the note's fetch, semitones fallen after it)]
    for the delayed fall (`DelayedFall`).

    The block steps on a frame whose AGE -- the frames since the voice's
    last event fetch, 1 on the frame after it -- is at least `delay` and a
    multiple of `mask + 1`. Every later event the note fetches (`fetches`,
    working frames from the note's) zeroes the age, runs no effect on its own
    frame, and starts the wait again; the note index it steps is the note's,
    so the count `k` runs on across them.
    """
    out = []
    k = 0
    starts = [0] + sorted(f for f in fetches if 0 < f < span)
    for n, start in enumerate(starts):
        stop = starts[n + 1] if n + 1 < len(starts) else span
        for w in range(start + 1, stop):
            age = w - start
            if age >= delay and not age & mask:
                k += 1
                out.append((w, k))
    return out


@dataclass(frozen=True)
class RiseLookup:
    """Where the rise block reads the frequency of the note index it raised.

    `INC note,X / LDA note,X / ASL / TAY / LDA tbl,Y` (Kentilla $AE3D-$AE99):
    the `ASL` drops bit 7 of the index, so the block reads `wrap` = 128
    two-byte entries from `addr` and starts again at entry 0. `TAY / LDA
    tbl,Y` with no `ASL` is a split table and wraps at 256.
    """
    addr: int
    wrap: int
    split: bool


def rise_lookup(sid: SidFile, block: RiseBlock) -> Optional[RiseLookup]:
    """The table the rise block reads after its increment, or None.

    Read off the few bytes after the `INC`: the reload of the index
    (`LDA abs,X` / `LDA zp,X`), then the lookup idiom `_freq_table_sites`
    knows.
    """
    width = 2 if block.zp else 3
    inc = block.at + 2 * width + 8
    data = sid.data
    reload = inc + width
    if reload + width + 3 > len(data):
        return None
    k = reload + width
    if data[k] == 0x0A and data[k + 1] in (0xA8, 0xAA) \
            and data[k + 2] in (0xB9, 0xBD):
        return RiseLookup(data[k + 3] | data[k + 4] << 8, 128, False)
    if data[k] in (0xA8, 0xAA) and data[k + 1] in (0xB9, 0xBD):
        return RiseLookup(data[k + 2] | data[k + 3] << 8, 256, True)
    return None


def rise_tail_note(sid: SidFile, lookup: RiseLookup, table, entry: int,
                   shift: int) -> Optional[int]:
    """The Goattracker note (0-based) nearest what the rise block writes from
    `entry` of its table, or None where no pattern note can say it.

    Inside the note table that is the entry itself (plus the table's
    `shift`); past it the block reads whatever bytes follow the table in the
    image -- player variables at load -- and plays them as a frequency, which
    a tie can only approximate by the nearest note.
    """
    from .skydive import GT_FREQ_TABLE
    from math import log2
    entry %= lookup.wrap
    top = GT_LAST_NOTE - GT_FIRST_NOTE
    if table.start <= entry < table.length:
        note = entry + shift
        return note if 0 <= note <= top else None
    if not RISE_TAIL_PAST_TABLE:
        return None
    if lookup.split:
        lo_at, hi_at = lookup.addr + entry, lookup.addr + entry + lookup.wrap
    else:
        lo_at, hi_at = lookup.addr + 2 * entry, lookup.addr + 2 * entry + 1
    lo, hi = sid.to_offset(lo_at), sid.to_offset(hi_at)
    if not (0 <= lo < len(sid.data) and 0 <= hi < len(sid.data)):
        return None
    freq = sid.data[lo] | sid.data[hi] << 8
    if freq < GT_FREQ_TABLE[0]:
        return 0
    return min(range(top + 1),
               key=lambda n: abs(log2(freq / GT_FREQ_TABLE[n])))


def stair_steps(counter: int, span: int, fetches: frozenset,
                mask: int = RISE_STEP_MASK) -> List[Tuple[int, int]]:
    """[(working frame from the fetch, semitones climbed after it)].

    `counter` is what the counter reads on the note's fetch frame, `span`
    the note's length in working frames, `fetches` the working frames
    (from the note's) on which the voice fetches a later event of the same
    note -- a gate-off, say -- and so runs no effect.
    """
    out = []
    k = 0
    for w in range(1, span):
        if (counter + w) & mask or w in fetches:
            continue
        k += 1
        out.append((w, k))
    return out


def step_rows(w: int, frames: int) -> List[int]:
    """The rows (from the note's) a step on working frame `w` may go on,
    nearest first: its own where it starts the row, else its own (early by
    the offset) and the next (late by the rest), the earlier on a tie."""
    j, o = divmod(w, frames)
    if o == 0:
        return [j, j + 1]
    return [j, j + 1] if o <= frames - o else [j + 1, j]


def zero_speed_index(speed_table: List[tuple]) -> Optional[int]:
    """The 1-based speed-table row holding `RISE_STAIR_SPEED`, appended
    where none does; None where the table is full."""
    if RISE_STAIR_SPEED in speed_table:
        return speed_table.index(RISE_STAIR_SPEED) + 1
    if len(speed_table) >= GT_MAX_TABLELEN:
        return None
    speed_table.append(RISE_STAIR_SPEED)
    return len(speed_table)


def _played_rows(track: List[int], count: int, patterns: List[List[int]]):
    """(visit, position, pattern, row, transpose) for every row a voice
    plays: one lap, then the restart's lap once more -- the walk
    `rest_reseed._rest_reseed_plan` and `_lapped_tracks` make, so a position
    the loop replays in another counter phase is asked twice. `visit`
    numbers each play of a position (a repeat is that many visits)."""
    end = track.index(0xFF) if 0xFF in track else len(track)
    restart = track[end + 1] if end + 1 < len(track) else None
    laps = [range(0, end)]
    if restart is not None and restart < end:
        laps.append(range(restart, end))
    transpose = 0
    visit = 0
    for lap in laps:
        repeat = 1
        for pos in lap:
            b = track[pos]
            if 0xE0 <= b < 0xFF:
                transpose = b - 0xF0
                continue
            if 0xD0 <= b < 0xE0:
                repeat = b - 0xD0 + 1
                continue
            if b >= count:
                repeat = 1
                continue
            pat = patterns[b]
            for _ in range(repeat):
                visit += 1
                for k in range(0, len(pat) - 3, 4):
                    if pat[k] == 0xFF:
                        break
                    yield visit, pos, b, k // 4, transpose
            repeat = 1


def _carry_top(top_cols: dict, old: List[int], new: List[int]) -> None:
    """Enter a patched pattern's note column in `top_cols` beside the one it
    came from.

    `det.top_cols` files the rows that sound an entry above Goattracker's
    note column under the pattern's NOTE COLUMN, and the finished song's
    patterns are looked up by it (`past_table_wave.top_rows_of`). A step is a
    note in a row that was a rest, so the column changes and the pattern's
    top rows would be lost to the lookup (Star_Paws' climb: its `$FFFF` wrap
    came back). The rows stay where they were, so the record is the old
    column's; one the new column already holds differently is in dispute and
    is recorded None, as `patterns._record_top` records it."""
    from ..patterns import note_column
    old_col, new_col = note_column(old), note_column(new)
    if old_col not in top_cols or old_col == new_col:
        return
    value = top_cols[old_col]
    if new_col in top_cols and top_cols[new_col] != value:
        value = None
    top_cols[new_col] = value


def rise_stair_plan(sid: SidFile, det: Detection, tracks: List[List[int]],
                    patterns: List[List[int]], record_of: Dict[int, int],
                    fmt: str, speed_table: List[tuple],
                    log=None, top_cols: Optional[dict] = None,
                    wave_entries: Optional[List[tuple]] = None,
                    wave_ptr_of: Optional[Dict[int, int]] = None,
                    row_calls_of: Tuple[int, ...] = ()
                    ) -> Optional[Tuple[List[List[int]], List[List[int]]]]:
    """(patterns, tracks) with every rise+arp note's stair written in, or
    None where nothing is.

    `record_of` maps each Goattracker instrument number that plays a
    record's own arpeggio program -- the record's, and its clones' -- to
    the 0-based record. A step goes in the pattern every play of an
    orderlist position agrees on; where two positions playing one pattern
    want different steps (or one wants none: the pattern is also played
    outside the note), each other want gets a copy of the pattern, numbered
    past the table up to `_SONG_MAX_PATTERNS`, and its positions are
    repointed -- same orderlist length, so the caller rewrites the bytes in
    place. Everything declined is counted in the log line.

    **The tail** (`RISE_TAIL`): a record setting the rise whose own wavetable
    program climbs a few steps and STOPS (Kentilla `$05`, effect $03: the
    drum's program, `_sweep_with_rise`, ends on its third step) goes on
    climbing in the player for as long as the voice holds it -- through the
    rest rows that follow it, gate off. Kentilla voice 1 holds two such
    notes for 643 and 314 frames and the player's climb runs off the top of
    its table, through the 32 entries of player bytes after it (`ASL`: 128
    entries, `rise_lookup`) and round again from entry 0; ours parked on the
    third step. Those rows get ties (`CMD_TONEPORTA 00`, gplay.c:810) from
    the first row the program has stopped by (`pre_note_hr.program_calls`),
    so the tie cannot meet a program entry, each the note the player's table
    names for that step (`rise_tail_note`). A repeated orderlist position
    whose plays want different ties is written out as that many positions
    (`arpeggio._expand_repeats`), so the orderlists may come back longer.
    `wave_entries`, `wave_ptr_of` and `row_calls_of` (each subtune's row in
    calls) say where the programs stop; without them there is no tail.
    """
    delayed = (find_delayed_fall(sid, det)
               if DELAYED_FALL and det.effect_fall is None else None)
    falling = det.effect_fall is not None or delayed is not None
    label = ("Fall stair (bit $%02X)....: " % delayed.bit if delayed else
             "Fall stair (bit $02)....: " if falling else
             "Rise stair (bit $02)....: ")

    def say(msg: str) -> None:
        if log:
            log(label + msg)

    if not falling and (not (det.effect_rise and det.effect_arp)
                        or det.arp_fixed_up):
        return None
    delays: Dict[int, int] = {}
    if delayed is not None:
        say(f"read: bit ${delayed.bit:02X} drops {delayed.steps} semitone(s) "
            f"every {delayed.mask + 1} frames once the note is older than "
            f"the record's delay byte at ${delayed.delay:04X}")
        block = None
        delays = delayed_fall_delays(sid, det, det.instr_used)
        kinds = {i: (DELAYED_FALL_KIND, 0) for i in delays}
    else:
        block = rise_block(sid, det)
        if block is None and falling:
            return None
        kinds = (stair_kinds(sid, det, det.instr_used, block)
                 if block is not None else
                 {i: ("arp", 0) for i in rise_arp_records(sid, det,
                                                        det.instr_used)})
    if fmt != FORMAT_GTS5:
        # A GTS2 file stores no speed table: only the ties are spellable.
        arps = sum(1 for k, _low in kinds.values() if k == "arp")
        kinds = {r: v for r, v in kinds.items() if v[0] == "tie"}
        if arps and not kinds:
            say(f"{arps} record(s), not emitted (GTS2 stores no speed "
                "table)")
            return None
    tails = {}
    lookup = table = None
    if (RISE_TAIL and not falling and block is not None
            and wave_entries is not None and wave_ptr_of is not None
            and row_calls_of):
        lookup = rise_lookup(sid, block)
        table = find_freq_table(sid)
        if lookup is not None and table is not None \
                and table.addr == lookup.addr:
            for i in range(det.instr_used):
                fx_at = det.instr_start + i * det.instr_stride + 7
                if fx_at >= len(sid.data):
                    break
                if sid.data[fx_at] & 0x02 and i not in kinds:
                    tails[i] = ("tail", 0)
    kinds = dict(kinds)
    kinds.update(tails)
    rising = set(kinds)
    numbers = {g for g, rec in record_of.items() if rec in rising}
    if not numbers:
        return None
    base = rise_counter_base(sid, block) if block is not None else None
    first = _gw_arpeggio.fixed_arp_first_fetch(sid, det)
    speeds = _gw_tempo.find_song_speeds(sid, det)
    if delayed is not None:
        # The block divides the note's own age, not a global counter: only
        # the row clock is needed.
        if speeds is None:
            say("row clock not read, not emitted")
            return None
        step, mask = -delayed.steps, delayed.mask
    elif block is None or base is None or first is None or speeds is None:
        say("counter or row clock not read, not emitted")
        return None
    else:
        step, mask = block.step, block.mask
    if len(tracks) // 3 > max(sid.subtunes, 1):
        return None                      # a split subtune shifted the numbering

    declined: Dict[str, int] = {}
    notes = 0
    top = 0
    tail_rows = 0
    played: set = set()
    # (track, position, repeat): the n-th consecutive play of a repeated
    # position is its own key, so its plays can be told apart (`expand`)
    plan: Dict[Tuple[int, int, int], frozenset] = {}
    tail_at: set = set()

    def decline(why: str, n: int = 1) -> None:
        declined[why] = declined.get(why, 0) + n

    def declines() -> str:
        return ("; declined: " + ", ".join(f"{n} {w}"
                                           for w, n in declined.items())
                if declined else "")

    for ti, track in enumerate(tracks):
        frames = speeds.frames_for(ti // 3)
        rows = list(_played_rows(track, len(patterns), patterns))
        wants: Dict[int, Dict[int, int]] = {}
        where: Dict[int, Tuple[int, int]] = {}
        last = (None, None, 0)
        for vis, pos, _p, _r, _t in rows:
            if vis not in wants:
                wants[vis] = {}
                rep_ = (last[2] + 1 if last[1] == pos and last[0] == vis - 1
                        else 0)
                where[vis] = (pos, rep_)
                last = (vis, pos, rep_)
        sub_calls = (row_calls_of[ti // 3] if ti // 3 < len(row_calls_of)
                     else (row_calls_of[0] if row_calls_of else 0))
        current = 0
        for a, (_vis, _pos, p, r, transpose) in enumerate(rows):
            note, instr = patterns[p][4 * r], patterns[p][4 * r + 1]
            if instr:
                current = instr
            if not (GT_FIRST_NOTE <= note <= GT_LAST_NOTE):
                continue
            if current not in numbers:
                continue
            if not frames:
                decline("subtune clock not read")
                continue
            record = record_of[current]
            kind, low = kinds[record]
            tie = kind in ("tie", "tail")
            first_row = 1
            if kind == "tail":
                calls = _gw_pre_note_hr.program_calls(
                    wave_entries, wave_ptr_of.get(current, 0))
                if calls is None or not sub_calls:
                    continue
                first_row = max(1, -(-calls // sub_calls))
            end = len(rows)
            for e in range(a + 1, len(rows)):
                ep, er = rows[e][2], rows[e][3]
                en, ei = patterns[ep][4 * er], patterns[ep][4 * er + 1]
                if (GT_FIRST_NOTE <= en <= GT_LAST_NOTE
                        or (ei and record_of.get(ei) != record)):
                    end = e
                    break
            fetches = frozenset(
                (e - a) * frames for e in range(a + 1, end)
                if patterns[rows[e][2]][4 * rows[e][3]] != GT_REST)
            absolute = note + transpose
            if kind == "tail" and end - a <= first_row:
                continue
            notes += 1
            want: Dict[int, int] = {}
            target: Dict[int, int] = {}
            if delayed is not None:
                found = delayed_stair_steps((end - a) * frames, fetches,
                                            delays[record], mask)
            else:
                found = stair_steps(base + first + a * frames,
                                    (end - a) * frames, fetches, mask)
            for w, k in found:
                delta = step * k
                if kind == "tail":
                    # the player's own table, round and past its end
                    if -(-w // frames) < first_row:
                        continue
                    got = rise_tail_note(sid, lookup, table,
                                         absolute - GT_FIRST_NOTE
                                         - table.shift + delta, table.shift)
                    if got is None:
                        decline("past the top note")
                        continue
                    delta = got + GT_FIRST_NOTE - absolute
                # The arpeggio plays `low` semitones under the stepped note,
                # and a note under the lowest wraps to the top of the range.
                elif not (GT_FIRST_NOTE <= absolute + delta - low
                          and absolute + delta <= GT_LAST_NOTE):
                    decline("past the top note" if delta > 0
                            else "past the bottom note")
                    break
                for j in step_rows(w, frames):
                    if not first_row <= j < end - a:
                        continue
                    sp, sr, st = rows[a + j][2:]
                    cell = patterns[sp][4 * sr:4 * sr + 4]
                    if cell[0] != GT_REST or any(cell[1:]):
                        continue
                    if not (GT_FIRST_NOTE <= absolute + delta - st
                            <= GT_LAST_NOTE):
                        continue
                    if k >= want.get(j, 0):
                        want[j] = k
                        target[j] = absolute + delta
                    break
                else:
                    decline("no free row")
            for j, k in want.items():
                vis, _pos, _sp, sr, st = rows[a + j]
                wants[vis][sr] = (target[j] - st, tie)
                top = max(top, k * abs(step))
                if kind == "tail":
                    tail_at.add((ti, where[vis][0]))
                    tail_rows += 1
            if want:
                played.add(current)
        for vis, want in wants.items():
            key = (ti,) + where[vis]
            got = frozenset(want.items())
            if key in plan and plan[key] != got:
                decline("disagreeing visit", len(plan[key] ^ got))
                got = plan[key] & got
            plan[key] = got

    # A repeated position whose plays want different steps is written out
    # as that many positions where a tail runs through it; any other keeps
    # one pattern for all of them, the steps they agree on.
    expand: Dict[Tuple[int, int], int] = {}
    by_pos: Dict[Tuple[int, int], Dict[int, frozenset]] = {}
    for (ti, pos, rep_), want in plan.items():
        by_pos.setdefault((ti, pos), {})[rep_] = want

    def agreed(reps: Dict[int, frozenset]) -> frozenset:
        got = None
        for want in reps.values():
            if got is not None and got != want:
                decline("disagreeing visit", len(got ^ want))
                want = got & want
            got = want
        return got

    merged: Dict[Tuple[int, int], frozenset] = {}
    for key, reps in by_pos.items():
        if len(set(reps.values())) > 1 and key in tail_at:
            expand[key] = len(reps)
        else:
            merged[key] = agreed(reps)
    if expand:
        new_tracks, moved = _written_out(tracks, expand)
        if moved is None:
            for key in expand:
                merged[key] = agreed(by_pos[key])
            decline("orderlist full", len(expand))
            expand = {}
        else:
            tracks = new_tracks
            remapped: Dict[Tuple[int, int], frozenset] = {}
            for (ti, pos), want in merged.items():
                remapped[(ti, moved[ti][pos][0])] = want
            for (ti, pos) in expand:
                for rep_, want in by_pos[(ti, pos)].items():
                    remapped[(ti, moved[ti][pos][rep_])] = want
            merged = remapped
    plan = merged

    groups: Dict[int, Dict[frozenset, list]] = {}
    for (ti, pos), want in plan.items():
        groups.setdefault(tracks[ti][pos], {}).setdefault(want, []).append(
            (ti, pos))
    if not any(w for by_want in groups.values() for w in by_want):
        if notes:
            say(f"{notes} note(s), no step row taken{declines()}")
        return None
    snapshot = list(speed_table)
    index = None
    if any(not tie for by_want in groups.values() for w in by_want
           for _row, (_value, tie) in w):
        index = zero_speed_index(speed_table)
        if index is None:
            say("speed table full, not emitted")
            return None

    def patched(b: int, want: frozenset) -> Optional[List[int]]:
        rows_ = list(patterns[b])
        for row, (value, tie) in want:
            rows_[4 * row] = value
            rows_[4 * row + 2] = CMD_TONEPORTA
            rows_[4 * row + 3] = 0 if tie else index
        if (_gw_pulse.packed_pattern_size(_gw_pulse.pattern_rows(rows_))
                > PACKED_PATTERN_LIMIT):
            return None
        if top_cols is not None:
            _carry_top(top_cols, patterns[b], rows_)
        return rows_

    out_patterns = [list(pat) for pat in patterns]
    out_tracks = [list(t) for t in tracks]
    written = copies = 0
    for b in sorted(groups):
        by_want = groups[b]
        wanted = [w for w in by_want if w]
        if not wanted:
            continue
        # The pattern keeps the positions that want nothing, or else the
        # largest group; every other group gets a copy of its own.
        if frozenset() in by_want:
            stays = frozenset()
        else:
            stays = max(wanted, key=lambda w: (len(by_want[w]), sorted(w)))
            rows_ = patched(b, stays)
            if rows_ is None:
                decline("pattern past the packed limit", len(stays))
            else:
                out_patterns[b] = rows_
                written += len(stays)
        for want in sorted((w for w in wanted if w != stays), key=sorted):
            if len(out_patterns) >= _SONG_MAX_PATTERNS:
                decline("pattern table full", len(want))
                continue
            rows_ = patched(b, want)
            if rows_ is None:
                decline("pattern past the packed limit", len(want))
                continue
            out_patterns.append(rows_)
            copies += 1
            for ti, pos in by_want[want]:
                out_tracks[ti][pos] = len(out_patterns) - 1
            written += len(want)
    if not written:
        speed_table[:] = snapshot
        say(f"{notes} note(s), every step row declined{declines()}")
        return None
    ties = any(kinds[record_of[g]][0] in ("tie", "tail") for g in played)
    cmd = ("CMD_TONEPORTA 00 (tie)" if index is None else
           f"CMD_TONEPORTA {index:02X} (speed $0000)"
           + (" and CMD_TONEPORTA 00 (tie)" if ties else ""))
    say(f"{written} step row(s) over {notes} note(s) on instrument(s) "
        f"{sorted(played)}, up to {'-' if falling else '+'}{top} "
        f"semitone(s), {copies} pattern cop(ies), {cmd}"
        + ((f"; tail: {tail_rows} tie row(s) after the program stops"
            + (f", {sum(expand.values())} repeated play(s) written out"
               if expand else "")) if tail_rows else "")
        + declines())
    return out_patterns, out_tracks


def _written_out(tracks: List[List[int]], expand: Dict[Tuple[int, int], int]
                 ) -> Tuple[List[List[int]], Optional[Dict[int, dict]]]:
    """`tracks` with each `(track, position)` in `expand` -- a pattern its
    repeat byte plays `n` times -- written out by `arpeggio._expand_repeats`,
    and {track: {old position: [new position per play]}}; (tracks, None)
    where that declines (an orderlist past 254 bytes, or a repeat that is
    not the byte right before its pattern)."""
    out_tracks: List[List[int]] = []
    moved: Dict[int, dict] = {}
    for ti, track in enumerate(tracks):
        mine = {pos: n for (t, pos), n in expand.items() if t == ti}
        where: Dict[int, List[int]] = {}
        shift = 0
        i = 0
        while i < len(track):
            if (i + 1 in mine and 0xD0 <= track[i] < 0xE0
                    and track[i + 1] < 0xD0
                    and track[i] - 0xD0 + 1 == mine[i + 1]):
                n = mine.pop(i + 1)
                where[i] = [i + shift]
                where[i + 1] = [i + shift + r for r in range(n)]
                shift += n - 2
                i += 2
                continue
            where[i] = [i + shift]
            i += 1
        if mine:
            return tracks, None
        positions = {p for (t, p) in expand if t == ti}
        new = (_gw_arpeggio._expand_repeats(track, positions) if positions
               else list(track))
        if new is None:
            return tracks, None
        out_tracks.append(new)
        moved[ti] = where
    return out_tracks, moved



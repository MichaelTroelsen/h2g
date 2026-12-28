"""The carry an accumulate pulse sweep meets in a player whose vibrato runs on
a counter PER VOICE.

`detect._pulse_lo_vib_carry` reads the player whose vibrato is on one folded
frame counter. International_Karate's is another: `$AFCA-$B0B2` (the same bytes
but for the operands in Kentilla, Proteus and Warhawk) keeps a counter and a
direction for each voice and turns at a limit out of the record's vibrato byte.

    LDA ins,X / ASL / ASL / ASL / TAY / STY idx
    LDA rec+5,Y / BNE + / JMP effect          ; no vibrato: C = 0, the shifts'
    + PHA / AND #$78 / LSR / LSR / LSR / STA limit,X / PLA / AND #$07 / ...
    LDA down,X / BPL up
    DEC count,X / BNE on / INC down,X / BPL on
    up  INC count,X / LDA limit,X / CMP count,X / BCS on
        STA count,X / DEC down,X / DEC count,X
    on  ...
    LDA note,X / AND #$1F / CMP #least / BCC effect        ; C = 0
    LDY count,X
    -   DEY / BMI store / CLC / ADC ... / JMP -            ; C = 1 on no lap,
    store ...                                              ; else the add's, 0
    effect  LDA eff / AND #$08 / BEQ .. / LDY idx
    LDA rec,Y / ADC rate / STA rec,Y / STA $D402,Y'

So `ADC rate` adds one more on the ticks a voice's counter stands on 0 under a
note long enough. The counter steps on every tick the voice does not fetch
under ANY record with a vibrato byte, and nothing sets it at a note: its phase
is the voice's whole history, which `pulse_dwell_ticks.walk_group` replays.
"""
from __future__ import annotations

import re
from typing import NamedTuple, Optional, Tuple

from ..detect import Detection
from ..sidfile import SidFile
from . import tempo as _gw_tempo
from .pulse import TriangleStart, _speed_counter

_VOICE_VIB = re.compile(
    rb"\xBD(?P<ins>..)\x0A\x0A\x0A\xA8\x8C(?P<idx>..)"
    rb"\xB9..\x8D(?P<eff>..)\xB9..\x8D(?P<rate>..)\xB9(?P<vib>..)"
    rb"\xD0\x03\x4C(?P<effect>..)\x48\x29\x78\x4A\x4A\x4A\x9D(?P<lim>..)"
    rb"\x68\x29\x07\x8D..\xBD(?P<down>..)\x10\x0A\xDE(?P<count>..)\xD0\x19"
    rb"\xFE(?P=down)\x10\x14\xFE(?P=count)\xBD(?P=lim)\xDD(?P=count)\xB0\x09"
    rb"\x9D(?P=count)\xDE(?P=down)\xDE(?P=count)"
    rb".{78}\xBD(?P<note>..)\x29\x1F\xC9(?P<least>.)\x90\x2B"
    rb"\xBC(?P=count)\x88\x30\x16\x18.{36}"
    rb"(?P<at>\xAD)(?P=eff)\x29\x08\xF0\x15\xAC(?P=idx)"
    rb"\xB9(?P<lo>..)\x6D(?P=rate)\x99(?P=lo)", re.DOTALL)


class VoiceVibrato(NamedTuple):
    """The block's cells as the file holds them, and its two constants.
    `mute`: the voice the first tick passes over, or None."""
    fields: bytes                     # the records from the first vibrato byte
    lead: int                         # an instrument byte less its record, - 1
    least: int
    counts: Tuple[int, int, int]
    downs: Tuple[int, int, int]
    durs: Tuple[int, int, int]
    start: TriangleStart
    mute: Optional[int]

    def run(self) -> "VoiceVibratoRun":
        return VoiceVibratoRun(self)


class VoiceVibratoRun:
    """The three counters, stepped as the block steps them."""

    def __init__(self, read: VoiceVibrato) -> None:
        self.read = read
        self.count, self.down = list(read.counts), list(read.downs)

    def carry(self, x: int, instr: int, dur: int) -> int:
        """Step voice `x` through one tick under instrument byte `instr` and a
        note byte whose duration field is `dur`: the carry `ADC rate` meets."""
        at = 8 * (instr - 1 - self.read.lead)
        field = self.read.fields[at] if 0 <= at < len(self.read.fields) else 0
        if not field:
            return 0
        limit = (field & 0x78) >> 3
        if self.down[x] & 0x80:
            self.count[x] = (self.count[x] - 1) & 0xFF
            if not self.count[x]:
                self.down[x] = (self.down[x] + 1) & 0xFF
        else:
            self.count[x] = (self.count[x] + 1) & 0xFF
            if limit < self.count[x]:
                self.down[x] = (self.down[x] - 1) & 0xFF
                self.count[x] = (limit - 1) & 0xFF
        laps_none = (self.count[x] - 1) & 0x80
        return 1 if laps_none and dur >= self.read.least else 0


def read_voice_vibrato(sid: SidFile, det: Detection, lead: int
                       ) -> Optional[VoiceVibrato]:
    """The per-voice vibrato of `sid`'s player, or None where any part of the
    block or of the state it starts in is not read."""
    d = sid.data
    m = _VOICE_VIB.search(d)
    if m is None or det.instr_stride != 8 or det.pulse_lo_base < 0:
        return None

    def address(name: str) -> int:
        return m[name][0] | m[name][1] << 8

    lo = sid.to_address(det.pulse_lo_base)
    if (address("lo"), address("vib")) != (lo, lo + 5) or (
            address("effect") != sid.to_address(m.start("at"))):
        return None

    def stores(name: str, *ops: int) -> int:
        return sum(d.count(bytes([op]) + m[name]) for op in ops)

    # No store to the cells but the block's own.
    if (stores("count", 0x9D, 0x8D, 0x99) != 1
            or stores("down", 0x9D, 0x8D, 0x99)):
        return None

    def image(name: str) -> Optional[Tuple[int, ...]]:
        at = sid.to_offset(address(name))
        return tuple(d[at:at + 3]) if 0 <= at <= len(d) - 3 else None

    counts, downs = image("count"), image("down")
    note, ins = image("note"), image("ins")
    counter = _speed_counter(sid, _gw_tempo.find_song_speeds(sid, det))
    if None in (counts, downs, note, ins, counter):
        return None
    # A song start that names the instrument the voices wait under
    # (International_Karate $AE33 `LDA #$14 / STA ins,X`).
    named = {d[k.start() - 1] for k in re.finditer(
        rb"(?<=\xA9.)\x9D" + re.escape(m["ins"]), d, re.DOTALL)}
    if len(named) > 1:
        return None
    if named:
        ins = tuple(named) * 3
    # The effects of a tick may stand behind a flag the end of every voice's
    # turn sets (`LDA flag / BMI + / JMP next`): the first voice of the first
    # tick meets the file's own.
    mute = None
    gate = re.search(rb"\xAD(..)\x30\x03\x4C..\Z", d[m.start() - 8:m.start()],
                     re.DOTALL)
    if gate is not None:
        turn = re.search(
            rb"\xA0\xFF\xAD(..)\xD0(?:\x01|\x06\xAD(..)\x30\x01)\xC8\x8C"
            + re.escape(gate[1]), d, re.DOTALL)
        if turn is None:
            return None

        def byte(cell: Optional[bytes]) -> Optional[int]:
            at = -1 if cell is None else sid.to_offset(cell[0] | cell[1] << 8)
            return d[at] if 0 <= at < len(d) else None

        flag, on, too = byte(gate[1]), byte(turn[1]), byte(turn[2])
        if flag is None or not (on or (too or 0) & 0x80):
            return None                   # the other voices are switched off
        mute = None if flag & 0x80 else 2
    return VoiceVibrato(
        bytes(d[det.pulse_lo_base + 5:det.pulse_lo_base + 5 + 0x100]), lead,
        m["least"][0], counts, downs, tuple(b & 0x1F for b in note),
        TriangleStart(cells=((+1, 0),) * 3,
                      instruments=tuple(i + 1 + lead for i in ins),
                      counter=counter), mute)

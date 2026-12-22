"""The plain accumulate pulse engine's PHASE: a width that is never reseeded.

`pulse._pulse_lo_program` plays the engine from the record's own width at
every note and says why: "$D402/$D403 are reseeded at every note fetch". The
player does not. Master_of_Magic's note fetch reads the record and writes the
SID (`$C128 LDA $C427,X / STA $D402,Y`, `$C12E LDA $C428,X / STA $D403,Y`) and
never stores into it; the only store into the record's low byte is the
accumulate block itself (`$C216 LDA $C427,Y / ADC $C40E / STA $C427,Y /
STA $D402,Y`). So the width a note opens on is wherever the record's sweep had
got to: the last note's, plus the ticks since, and -- the record being shared
-- plus the ticks of every other voice sounding it. Measured over 180 s,
record 3 (rate $10) opens 277 notes of voice 2 on sixteen widths, $100 to
$1F0, 13 to 19 notes each; ours opened every one on $110.

The model is `PulsePhaseSim`'s sibling and walks through the same lockstep
(`patterns._walk_triangle_group`): per RECORD, never reseeded, one step per
original tick on which a voice sounding the record does not spend the tick in
a fetch. The step is `lo = (lo + rate) & $FF` with the high byte left where
the note put it (`$D403` is written at the fetch only), and that is exact only
for a record whose +5 byte is zero: `detect.Detection.pulse_lo_skip_field`
says why (the carry is clear on that path; with a vibrato byte it is set on
some notes and not on others). A record with a vibrato byte keeps the
shipped program -- except in a player whose vibrato block `detect.
_pulse_lo_vib_carry` reads (Hunter_Patrol, Battle_of_Britain): there the
carry is a function of the play-call counter and the voice's note length, the
walk hands it to `advance` (`pending_carry`, from `carry_for`), and the step
is `rate + 1` on those calls (tests/test_pulse_lo_carry.py).

A rate above `GT_MAX_PULSE_SPEED` at one play call a tick (Hunter_Patrol's
records 14 and 15, rates $99 and $91; Zoids 7, Human_Race 9 and 22, Gremlins
22) is more than a modulation row's signed byte moves in a call, so the leg
is SPELLED: one set-width row per call, each the width the player has on
that tick (`pulse._ramp_rows` spells a triangle step the same way). A tick
that does not wrap lands `rate` higher, so a segment of such a record is one
or two ticks and the low byte visits every value: the exact block is a row or
three for each of up to 256 phases and never fits. The grid rescue
(`pulse.build_pulse_phase_table`) therefore takes the finest power-of-two
grid at which every such record fits together, and a segment's wrap lands on
the segment of the grid cell it falls in (`lo_phase_block`'s `snap`), where
a record whose rate is one a row carries lands it on the exact low byte.

The table side is a closed graph of `(set, leg, jump)` SEGMENTS over the low
byte: from a low byte `lo` the width climbs by `rate` a tick for the ticks that
do not wrap, and the tick that does lands on `nxt = (lo + k * rate) & $FF`.
One segment per distinct entry (a phase the walk plans, or a wrap target),
each ending in a jump to its `nxt`'s segment. Laid per original TICK, which is
`multiplier` of our play calls where the player has no outer gate: the set row
is the tick's first call, the leg after it the rest of the tick and every call
of the ticks that follow up to the wrap, spread over the calls so that the
width on the first call of every tick is the player's.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from ..detect import Detection
from ..sidfile import SidFile
from .constants import GT_MAX_PULSE_SPEED
from .tempo import outer_gate_skip

# Whether `convert` is planning the accumulate engine's phases (its
# `pulse_lo_phase` option). A module flag set around the one block that lays
# the phase table, because the table builder is shared with the other engines
# and must lay an accumulate record the old way where the option is off.
_STATE = {"enabled": False}


def set_enabled(on: bool) -> None:
    _STATE["enabled"] = bool(on)


def enabled() -> bool:
    return _STATE["enabled"]


class PulseLoSim:
    """One record's accumulate low byte, `lo = (lo + rate) & $FF` once per tick
    a voice sweeps it. Per RECORD and never reseeded -- `RESEEDS` and
    `PER_VOICE` are both False, the triangle sim's answers to
    `patterns.collect_pulse_phases` -- and with no direction: the walk's phase
    is `(width, FIXED_DIRECTION)`."""

    RESEEDS = False
    PER_VOICE = False
    FIXED_DIRECTION = +1
    delay = 1                        # `_triangle_hold` asks; it never holds one

    VIB_CARRY = False                # a record with a vibrato byte sets it
    pending_carry = 0

    def __init__(self, width: int, rate: int, carry: tuple = ()) -> None:
        self.width, self.step = width, rate
        self.lo = self.hi = 0
        self.cell = None             # the walk binds a voice cell; unused here
        # `Detection.pulse_lo_carry` for a record whose +5 byte is non-zero:
        # (frame counter image, fold mask, fold half, duration threshold,
        # the voices' note-byte images). Empty for an exact record.
        self.carry = carry
        self.VIB_CARRY = bool(carry)
        self.lead_dur = carry[4] if carry else (0, 0, 0)

    def carry_for(self, frame: int, dur: int) -> int:
        """The carry `ADC rate` meets on play call `frame` (0-based from the
        first) for a voice whose note byte's duration field is `dur`: 1 where
        the vibrato block leaves it set (`detect._pulse_lo_vib_carry`) --
        the folded frame counter is 0 and `dur` reaches the threshold."""
        img, mask, half, thr, _ = self.carry
        v = (img + frame + 1) & mask
        if v >= half:
            v ^= mask
        return 1 if v == 0 and dur >= thr else 0

    @property
    def direction(self) -> int:
        return +1

    def phase(self) -> tuple:
        return (self.width, +1)

    def advance(self, ticks: int, skip_first: bool = False) -> None:
        carry, self.pending_carry = self.pending_carry, 0
        for k in range(ticks):
            if skip_first and k == 0:
                continue
            self.width = (self.width & 0xF00) | (
                (self.width + self.step + carry) & 0xFF)
            carry = 0

    def clone(self, cell=None) -> "PulseLoSim":
        c = PulseLoSim(self.width, self.step, self.carry)
        return c


def spelled(rate: int, multiplier: int) -> bool:
    """Whether a record's step is more than one modulation row carries in a
    call, so its legs are spelled as set-width rows (module docstring). Only
    where one tick is one call: a row per call is a row per tick."""
    return multiplier == 1 and rate > GT_MAX_PULSE_SPEED


def lo_params(sid: SidFile, det: Detection, i: int,
              multiplier: int) -> Optional[Tuple[int, int]]:
    """(width, rate) of record `i` for the phase table, or None where the
    table cannot lay it: not an accumulate record the step of which is read
    exactly (`pulse_lo_skip_field`), a rate a modulation row cannot carry at
    this multiplier, or a clock that is not `multiplier` calls a tick."""
    if det.pulse_lo_base < 0 or det.pulse_lo_fold or det.pulse_lo_skip_field < 0:
        return None
    if not 0 <= i < det.instr_used:
        return None
    if det.track_fe_command or outer_gate_skip(sid) is not None:
        return None
    d = sid.data
    rec = det.pulse_lo_base + i * det.instr_stride
    if rec + det.instr_stride > len(d) or rec + 7 >= len(d):
        return None
    if not d[rec + 7] & 0x08 or d[rec + 6] == 0:
        return None
    if d[rec + det.pulse_lo_skip_field] != 0 and not det.pulse_lo_carry:
        return None
    rate = d[rec + 6]
    if (-(-rate // max(1, multiplier)) > GT_MAX_PULSE_SPEED
            and not spelled(rate, multiplier)):
        return None
    return (((d[rec + 1] & 0x0F) << 8) | d[rec], rate)


def lo_sims(sid: SidFile, det: Detection, lead: int,
            multiplier: int) -> Dict[int, PulseLoSim]:
    """{instrument byte: PulseLoSim} for every record `lo_params` can lay."""
    out: Dict[int, PulseLoSim] = {}
    for i in range(det.instr_used):
        p = lo_params(sid, det, i, multiplier)
        if p is not None:
            vib = (det.pulse_lo_carry
                   and sid.data[det.pulse_lo_base + i * det.instr_stride
                                + det.pulse_lo_skip_field] != 0)
            out[i + 1 + lead] = PulseLoSim(*p, det.pulse_lo_carry if vib else ())
    return out


def _wrap(lo: int, rate: int) -> Tuple[int, int]:
    """(ticks to the wrap, the low byte it lands on) from low byte `lo`: how
    many ticks the width shows before the one that carries out of the byte."""
    k = -(-(0x100 - lo) // rate)
    return k, (lo + k * rate) & 0xFF


def _lo_leg_rows(lo: int, rate: int, multiplier: int, ticks: int,
                 hi: int = 0) -> List[tuple]:
    """The modulation rows after a segment's set row: the set row is the first
    call of tick 0, the rows here the other `multiplier * ticks - 1` calls, so
    the next segment's set row falls on the first call of tick `ticks`.

    Call `c` of the segment sits at `lo + c * rate // multiplier`, so the
    FIRST call of every tick (`c` a multiple of `multiplier`) is exactly the
    player's `lo + j * rate`, and the calls between interpolate it. The
    carry out of the byte is the player's to drop, so no call is taken past
    $FF: a call that would be holds the byte's top instead."""
    from .pulse import _setrow, _split_ticks     # pulse imports this module
    if spelled(rate, multiplier):
        # one call a tick, and no tick before the last wraps: each is the
        # width the player shows on it, `lo + c * rate`
        return [_setrow(hi | (lo + c * rate)) for c in range(1, ticks)]
    calls = multiplier * ticks - 1
    speeds: List[int] = []
    prev = lo
    for c in range(1, calls + 1):
        at = min(lo + c * rate // multiplier, 0xFF)
        speeds.append(at - prev)
        prev = at
    rows: List[tuple] = []
    n = 0
    while n < len(speeds):
        m = n
        while m < len(speeds) and speeds[m] == speeds[n]:
            m += 1
        rows += [(t, speeds[n] & 0xFF) for t in _split_ticks(m - n)]
        n = m
    return rows


def lo_phase_block(base: int, num: int, want_set: set, width: int,
                   rate: int, multiplier: int, grid: int = 1) -> tuple:
    """(rows, phase_index) for one accumulate record whose block opens after
    table row `base`; `phase_index` maps (num, w, +1) to the 1-based row a
    CMD_SETPULSEPTR names.

    A SEGMENT is `set(hi | lo)` (one call showing the width), the rest of the
    ticks up to the wrap as `_spread_rows`, and a jump to the segment of the
    low byte the wrap lands on. Every phase the walk plans is a segment, as
    is every wrap target they reach.

    `grid` > 1 lays a segment per `grid` low-byte values instead of per
    planned phase: a phase opens on the segment of `lo // grid * grid`, at
    most `grid - 1` below the player's low byte. The segments are what costs
    rows (a rate-7 record's walk opens notes on 199 of 256 low bytes, 594
    rows against 184 left), and a grid of one rate step puts the width
    within one tick's movement of the player's -- `build_pulse_phase_table`
    tries it only where the exact block does not fit."""
    from .pulse import _setrow                   # pulse imports this module

    hi = width & 0xF00

    def snap(lo: int) -> int:
        cell = lo // grid * grid
        # a spelled record's cell is shown by its CENTRE: its wraps land all
        # over the byte, and from a cell's floor the map `floor(lo + k * rate
        # - 256)` falls into the cell at 0 and stays (rate 153, grid 64: 0 ->
        # 50 -> 0), where from the centres it walks every cell
        return cell + grid // 2 if spelled(rate, multiplier) else cell

    def land(lo: int) -> int:
        """The low byte the segment of `lo` jumps to: the wrap's, in the grid
        cell it falls in for a spelled record (whose wraps reach almost
        every byte and would each be a segment of their own)."""
        nxt = _wrap(lo, rate)[1]
        return snap(nxt) if spelled(rate, multiplier) else nxt

    wants = sorted({snap(w & 0xFF) for (w, _d) in want_set}
                   | {snap(width & 0xFF)})
    order: List[int] = []
    seen: set = set()

    def reach(lo: int) -> None:
        while lo not in seen:
            seen.add(lo)
            order.append(lo)
            lo = land(lo)

    for lo in wants:
        reach(lo)
    legs = {lo: _lo_leg_rows(lo, rate, multiplier, _wrap(lo, rate)[0], hi)
            for lo in order}
    at: Dict[int, int] = {}
    row = base + 1
    for lo in order:
        at[lo] = row
        row += 2 + len(legs[lo])
    block: List[tuple] = []
    for lo in order:
        block.append(_setrow(hi | lo))
        block += legs[lo]
        block.append((0xFF, at[land(lo)]))
    index = {(num, (w & 0xF00) | (w & 0xFF), +1): at[snap(w & 0xFF)]
             for (w, _d) in want_set}
    index[(num, width, +1)] = at[snap(width & 0xFF)]
    return block, index

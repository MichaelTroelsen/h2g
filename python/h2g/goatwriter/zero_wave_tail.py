"""A waveform-$00 two-stage record's second stage writes `$00`, not `$18`.

**The player.** Bit $04's block (Trans-Atlantic `$0B9C`) writes the record's
attack waveform while its counter runs and, when the counter reaches zero,
`LDA $10DB,Y / STA $0D5E,X` -- the record's own `+2` -- into the voice's
waveform cell. For a record whose `+2` is `$00` that is `$00`: gate clear,
NO waveform bit, and no TEST bit either, so the oscillator keeps running.
Record `0AF8` (`80 0C 00 0A F8 00 00 14`) is the corpus's one pitch-seq +
two-stage record of that shape; its voice-1 trace is
`00 00 00 00 11 11 11 11 11 00 00 ...`.

**The converter.** `_second_stage_base(0)` returns `WAVE_SILENT_TESTBIT`
(`$18`: triangle + TEST) because `$E0`, Goattracker's "silent waveform $00",
is only written by the packed player when the song keeps a wavetable delay
(greloc.c:1270-1271; player.s:935-945): without one the byte ships as a
literal `$00`, which the player reads as "no wave change" and the tail would
hold the attack waveform with the gate ON. So every such second stage
sounded `$18` -- a SELECTED waveform with the oscillator held in reset --
where the original sounds `$00` free-running. On Trans-Atlantic that is
1056 voice-1 frames of `$18` against the original's `$00`, printed `wave`
.936, `ctrl` .737, and the next note starts from a reset oscillator.

**The rule.** Where the finished song keeps a wavetable delay (some row the
named instruments can reach has a left byte `$01`-`$0F`), `$E0` IS written as
`$00` (`mt_nowavedelay: sbc #$10`), so the tail rows of such a record become
`$E0` and the packed byte is the original's. The check walks the rows the
NAMED instruments reach (`dead_blocks.reached_rows` from their wave pointers
and every `CMD_SETWAVEPTR` operand), because `gt2reloc` counts only used rows
(`tableused`) and `drop_unnamed_instruments` removes the rest: a delay that
lives only in a dropped record's block would leave the table without one and
`$E0` would ship as a literal `$00`. A named instrument whose start is not in
`wave_starts` (a clone laid out elsewhere) contributes no root, which can
only under-count delays -- the safe direction.
"""
from __future__ import annotations

from typing import List, Tuple

from ..detect import Detection
from ..sidfile import SidFile
from . import constants as _gw_constants
from .arpeggio import _orderlist_occurrences
from .dead_blocks import named_records, reached_rows, setwaveptr_operands

EFFECT_TWO_STAGE_MASK = 0x04


def _played_patterns(tracks: List[List[int]], patterns: List[List[int]]
                     ) -> List[List[int]]:
    """The patterns some orderlist plays."""
    seen = set()
    for track in tracks:
        for _pos, p in _orderlist_occurrences(track):
            if p < len(patterns):
                seen.add(p)
    return [patterns[p] for p in sorted(seen)]


def song_keeps_wave_delay(entries: List[Tuple[int, int]],
                          wave_starts: List[int],
                          tracks: List[List[int]],
                          patterns: List[List[int]]) -> bool:
    """Whether a row the named instruments (and the wave-pointer commands)
    reach is a wavetable delay -- the condition for `gt2reloc` to keep
    `nowavedelay` clear and so ship `$E0` as `$00`."""
    played = _played_patterns(tracks, patterns)
    roots = {1}
    for number in named_records(played):
        roots.add(number)
    starts = [wave_starts[g - 1] for g in roots
              if 0 < g <= len(wave_starts) and wave_starts[g - 1] > 0]
    starts += setwaveptr_operands(played)
    low, high = 1, _gw_constants.GT_WAVE_LAST_DELAY
    return any(low <= entries[row - 1][0] <= high
               for row in reached_rows(entries, starts))


def silent_zero_tails(sid: SidFile, det: Detection, instr_used: int,
                      wave_entries: List[tuple], wave_starts: List[int],
                      lead: int, tracks: List[List[int]],
                      patterns: List[List[int]], two_stage: bool
                      ) -> List[int]:
    """Rewrite each waveform-$00 two-stage record's `$18` second stage to
    `$E0`, in place, where the song keeps a wavetable delay; returns the
    1-based rows rewritten (empty where the song keeps none, so the packed
    byte would be a literal `$00`)."""
    if not (two_stage and det.effect_two_stage and det.two_stage_wave >= 0):
        return []
    data = sid.data
    named = named_records(_played_patterns(tracks, patterns))
    wanted: List[int] = []
    for i in range(max(instr_used - lead, 0)):
        base = det.instr_start + i * det.instr_stride
        gt_number = i + lead + 1
        if (base + 7 >= len(data) or not data[base + 7] & EFFECT_TWO_STAGE_MASK
                or data[base + 2] != 0x00 or i + lead >= len(wave_starts)
                or wave_starts[i + lead] <= 0
                or (gt_number not in named and gt_number != 1)):
            continue
        row = wave_starts[i + lead]
        while 1 <= row <= len(wave_entries):
            left, _right = wave_entries[row - 1]
            if left == _gw_constants.GT_WAVE_JUMP:
                break
            if left == _gw_constants.WAVE_SILENT_TESTBIT:
                wanted.append(row)
            row += 1
    if not wanted or not song_keeps_wave_delay(wave_entries, wave_starts,
                                               tracks, patterns):
        return []
    for row in wanted:
        wave_entries[row - 1] = (_gw_constants.WAVE_SILENT_BASE,
                                 wave_entries[row - 1][1])
    return wanted

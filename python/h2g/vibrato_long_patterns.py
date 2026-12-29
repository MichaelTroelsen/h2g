"""Pattern room for `vibrato_phase` at one call a frame (Wiz).

A phase class costs a pattern copy wherever two plays of a pattern meet the
player's counter in different phases, and the copies are as long as the pattern
they copy. Wiz's re-grid has spent the numbers before the pass runs: voice 0
says every compensating row (460 `CMD_SETTEMPO`s over 9336 rows), so 140 of its
185 plays are patterns of their own, 202 of the 208 are in use, and the copies
of 2447 vibrating notes are 94 over. Joining the patterns that always follow one
another freed 22; the cutoff then kept the first tenth of the song.

The table is short of numbers, not of rows: those patterns are 50 rows long on
the mean where the format takes `GT_MAX_PATTERN_ROWS`. `long_patterns` writes a
voice's plays out one after the other in patterns as long as the format lets
them be. A pattern boundary has no sound, so nothing plays differently, and each
play then has rows of its own to name a class on. Wiz: voices 0 and 2 in 133
patterns, 177 in all, and the pass is 24 under the limit with its copies in.

**A tested waveform beside a delay** (`packed_waves`). The packed player stores
a wavetable waveform 16 up in a song that has a delay row anywhere (greloc.c:
1270), and asks `cmp #$e0` of the stored byte to know a command (player.s, the
second test behind `mt_nowavejump`), so a waveform from `$D0` to `$DF` is one:
its low nibble is the command and the row's note the data. `primitives.
_wave_byte` writes Wiz's `$FF` drum frame as `$DF`, which became `CMD_SETTEMPO`
`$DE`, 95 calls a row from the first drum on, as soon as a class brought a
command to its table (without one the test is not assembled in). The same byte
16 down has the same four control bits, TEST among them, and TEST is what
silences it.
"""
from typing import Dict, List, Sequence, Set, Tuple

from .goatwriter.constants import (CMD_SETWAVEPTR, GT_FIRST_NOTE, GT_LAST_NOTE,
                                   GT_WAVE_LAST_DELAY, PACKED_PATTERN_LIMIT,
                                   WAVE_TESTED_GATE_ON_BASE, WAVECMD_BASE)
from .goatwriter.pulse import packed_pattern_size, pattern_rows
from .goatwriter.pulse_dwell import GT_MAX_PATTERN_ROWS
from .goatwriter.pulse_recut import CutVoice, _order_entries
from .goatwriter.pulse_resync import _rs_read
from .goatwriter.vibrato_rows import (_VW_NO_TRANSPOSE, _vw_plays, _vw_track)

# The songs, by PSID title, that `phase_classic_vibrato` writes out first.
LONG_PATTERNS_VERIFIED = frozenset({"Wiz"})
_WAVE_JUMP = 0xFF
_PACKED_SHIFT = 0x10


def packed_waves(blob: bytes) -> bytes:
    """`blob` with no waveform the packed player would read as a command."""
    song = _rs_read(blob)
    if song is None:
        return blob
    lefts = [left for left, _right in song.tables[0]]
    if not (any(0 < left <= GT_WAVE_LAST_DELAY for left in lefts)
            and any(WAVECMD_BASE <= left < _WAVE_JUMP for left in lefts)):
        return blob
    song.tables[0] = [
        (left - _PACKED_SHIFT if WAVE_TESTED_GATE_ON_BASE <= left
         < WAVE_TESTED_GATE_ON_BASE + _PACKED_SHIFT else left, right)
        for left, right in song.tables[0]]
    return song.blob()


def _pitched(cell: int) -> bool:
    return GT_FIRST_NOTE <= cell <= GT_LAST_NOTE


def _written(plays: list, number) -> CutVoice:
    """`plays` as one row after the other, cut where the format makes it: at
    its rows, at the packed player's bytes with a pointer on every row behind a
    note, where a note leaves the range under the pattern's transpose, and at
    the play the orderlist's end goes back to."""
    order: List[Tuple[int, int]] = []           # (body, transpose byte)
    rows: List[tuple] = []
    full: List[tuple] = []                      # `rows` with the pointers
    under = back = 0

    def flush() -> None:
        if rows:
            order.append((number(rows), _VW_NO_TRANSPOSE + under))
        rows.clear()
        full.clear()

    for play in plays:
        if play.first:
            flush()
            back = len(order)
        behind = False
        for cell, instr, cmd, data in play.rows:
            note = _pitched(cell)
            for _ in range(2):
                shift = play.transpose - under if rows else 0
                here = cell + shift if note else cell
                fat = (here, instr) + ((CMD_SETWAVEPTR, 1) if behind
                                       and not cmd else (cmd, data))
                if not rows or (len(rows) < GT_MAX_PATTERN_ROWS
                                and (not note or _pitched(here))
                                and packed_pattern_size(full + [fat])
                                <= PACKED_PATTERN_LIMIT):
                    break
                flush()
            if not rows:
                under = play.transpose
            rows.append((here, instr, cmd, data))
            full.append(fat)
            behind = note
    flush()
    return CutVoice(order, back, True)


def long_patterns(blob: bytes, tracks: Sequence[int]) -> bytes:
    """`blob` with the orderlists `tracks` written out in long patterns, in
    that order and as many of them as the pattern numbers last for."""
    from .patterns import (GT_END_PATTERN, GT_ORDER_RESTART, GT_REPEAT,
                           MAX_PATTERNS)
    from .vibrato_phase import GT_MAX_SONG_LEN
    song = _rs_read(blob)
    if song is None:
        return blob
    bodies: List[tuple] = []
    numbers: Dict[tuple, int] = {}

    def number(rows: Sequence[Sequence[int]]) -> int:
        body = tuple(map(tuple, rows))
        if body not in numbers:
            numbers[body] = len(bodies)
            bodies.append(body)
        return numbers[body]

    own = [number(pattern_rows(p)) for p in song.patterns]
    ends = [t.index(GT_ORDER_RESTART) for t in song.tracks]

    def played(voices: Dict[int, CutVoice]) -> Set[int]:
        return ({b for v in voices.values() for b, _shift in v.plays}
                | {own[b] for t, track in enumerate(song.tracks)
                   if t not in voices for b in track[:ends[t]]
                   if b < GT_REPEAT})

    laid: Dict[int, CutVoice] = {}
    for t in tracks:
        plays = _vw_plays(song, t)
        if not plays:
            continue
        got = {**laid, t: _written(plays, number)}
        if (len(played(got)) <= MAX_PATTERNS
                and _order_entries(got[t]) < GT_MAX_SONG_LEN):
            laid = got
    if not laid:
        return blob
    used = sorted(played(laid))
    slot = {b: k for k, b in enumerate(used)}
    song.patterns = [[x for row in bodies[b] for x in row]
                     + [GT_END_PATTERN, 0, 0, 0] for b in used]
    for t, track in enumerate(song.tracks):
        song.tracks[t] = (_vw_track(laid[t], slot) if t in laid else bytes(
            slot[own[b]] if b < GT_REPEAT else b
            for b in track[:ends[t]]) + track[ends[t]:])
    return song.blob()

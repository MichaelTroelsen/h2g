"""The classic vibrato as a frame-held wavetable program.

**At the player rate (multiplier 1) it answers a different defect** (I_Ball,
C:/t/listen-sub99-i-ball). The instrument vibrato is a continuous effect and
the packed player runs none on tick 0 of a row (`REALTIMEOPTIMIZATION`,
player.s:982-987), so at rows of 3 calls it holds the pitch on one call in
three where the original steps every frame: `15EE 173C 173C 15EE 14A0 14A0
1352` against `15EB 1727 1863 1727 15EB 14AF 1373 14AF`. `_classic_vibrato_entry`
pays for the lost calls by shortening `cmp`, which keeps the rate and gives up
the depth. Held, `$F4 nn` is a command row and runs every call, so the program
steps once a call from the original's own gate, which at `-S1` is a frame.
Forced on I_Ball: `travel` 0.72x -> 1.08x, `depth` 0.82x -> 1.06x, `tiefr` 71%
-> 74%, `cents` and `vib` flat; packing with `-R0` instead reads the same
(1.06x, 1.06x). Per song, and measured per song: forced on the other 21
multiplier-1 files the free-running counter's phase (below) lowers `cents` on
16 (raises it on 1) and `aud` on 9 (raises it on none; the same trade ACE_II
showed at -S3), and takes Wiz's melody 100% -> 5%, which is not examined.

The classic `$78/$07` player moves a voice's frequency ONCE A FRAME: its counter
steps between 0 and `bound` and the voice sits at `note + (ctr - bound/2) *
depth` for the whole frame (Thanatos voice 0: `3A8C 3B5E 3A8C 39BA`, one value
per frame, +-$D2). The instrument vibrato Goattracker runs
(`goatwriter.vibrato._classic_vibrato_entry`) steps on EVERY play call, so at
`-S4` it is a four-times-finer ramp of a quarter of the depth per call
(`$37` a call against `$D2` a frame): the same period and the same swing, a
different waveform. Sampled once a frame it reads 0.75 direction changes a frame
against the original's 0.38, and the rendered sound shows it -- substituting the
original's pitch registers into our player lifts Thanatos' `aud` by 0.0102
(C:/t/thanatos-aud-ceiling).

Goattracker has one place that steps the vibrato once instead of continuously:
a WAVETABLE COMMAND row. `$F4 nn` (gplay.c:618-641) runs one `CMD_VIBRATO` step
of speed-table entry `nn` and the program moves on. So the held vibrato is a
wavetable program that steps on the frame lattice and waits in between:

    F4 nn        one step, full depth (interval >> shift: no division by the
                 call rate, the step is a frame's)
    delay m - 2  `m - 1` calls (a delay row `d` holds `d + 1` calls), `m` = the
                 song's calls a frame
    FF <row>     back to the F4 row

with the speed entry `($80 | (bound - 2), shift)`: `cmp + 2` = `bound` steps a
half-period, the player's own (`VIBRATO_CMP_BIAS`), and `vibtime` starting at 0
walks `+ - - + + - - +` from the note -- the counter's path, a step a frame.
Nothing is divided by the multiplier here, so none of
`_classic_vibrato_entry`'s `_rate_shift` rounding (non-power-of-two multipliers)
or tick-0 compensation applies to a record this pass takes.

The instrument's own program (waveform, delay, waveform, ... , stop) keeps its
rows; the vibrato steps are merged into it on the call timeline at the same
lattice (the program's own events are whole frames apart). A step that lands on
a row of the program is put one call later. A waveform row that selects its
note with relative `+0` re-sets the note's frequency AND `vibtime`
(gplay.c:722-723), which would restart the swing at every waveform change; the
original's does not, so those rows say "no note" (`$80`) instead -- except a row
that OPENS the gate, an attack, which keeps its "+0" (Zoolook's `40 / 11`: the
program re-gates and must sound the note, not the last swing position; taking
that row off "+0" renamed 9 attacks on voice 0, melody 100% -> 95%).

**Two rows of the song have to move the pitch through the held program**
(I_Ball, C:/t/ten-minute-ranking-after-round-66). The first waveform row
after one that named another note keeps its "+0" (`kept_events`): it is what
puts the voice back. And at one call a frame the program's step row is a
command row on every call, so a pattern's `300` tie under it never runs; each
is rewritten (`retie_held_notes`).

**An odd bound is mirrored, and the lift for it is built but off.** The
player's swing is `-(b-1)/2 .. +(b+1)/2` depths around the note and
Goattracker's walk of `cmp = b - 2` is `-(b+1)/2 .. +(b-1)/2` (simulated over
`vibtime`, tests/test_vibrato_hold.py). A one-off `$F1` portamento up of one
depth (the same note-relative speed) on the call the vibrato starts puts the
swing on the player's side (`LIFT_ODD_BOUND`). Measured both ways over the 22
files it changes (-t 180 --sound, forced on; figures historical): Samantha_Fox,
whose records are bound 3, `tiefr` 74% -> 91% and `tie` 1.22x -> 1.02x; but
`aud` -0.015 summed (Zoolook .9209 -> .9154, Flash_Gordon .9286 -> .9249,
Thanatos .9482 -> .9457), and `bend` 1.18 -> 1.35 on Food_Feud. `aud` is the
column this module is for, so the lift ships off.

Taken only where the song's vibrato is this engine with none of the stretches
(`gate_skip`, `depth_extra`; the `$1003` family's `dwell` too, unless
`HOLD_DWELL` is off), the song is multispeed, the record's
bound is at least 2 (a one-frame half-period cannot be a held step: `cmp`
bottoms out at 0), its program is a straight line that ends in a stop and has no
pitch command of its own, and no pattern points the wavetable into it. A song
whose patterns command a vibrato of their own (`CMD_VIBRATO nn`, nn != 0:
Ricochet, Skate_or_Die_intro) is left whole, since the two would add. Everything
else keeps the per-call entry, byte for byte.

**The `$1003` family (Go_Go_Dash, Lakers_vs_Celtics, Lion_Heart, Pacific_Coast,
Radio_ACE, Sun_Never_Shines)** holds the counter on the bound for one more
update (period `2 * bound + 1`, `det.vibrato_dwell`) and delays the oscillator
by a per-record count (`det.vibrato_delay_offset`, record +14). The held
program carries both: `dwell_pattern` leaves the dwell frame without a step,
and a record's `first` step waits `delay + 1` frames. `RECORD_HOLD` names the
records a song takes without the `vibrato_hold` option, by PSID title: Lion_
Heart's vibrato byte `$2B` ones (`$0AC4`, `$0AF9`), whose per-call entry at
`-S3` reads 0.65 of the player's depth (`lion-heart-vibrato-depth-short-
travel`).

What is NOT carried: the original's counter is free-running (its phase at a
note is whatever the voice's history left, `goatwriter.vibrato`, "Phase"), ours
restarts at every note -- the second note of Thanatos' voice 0 swings down
first where ours swings up. A note that the duration-gate pass damped with
`CMD_VIBRATO 0` still steps (the command cannot stop a wavetable command row;
Deep_Strike carries 266 of them). And the depth is the interval ABOVE the note
shifted, the player's the one below: about +6% (`depth` 1.04-1.08 on every
file this takes).
"""
from typing import Callable, Dict, FrozenSet, List, Optional, Tuple

from .detect import (Detection, VIBRATO_BOUND_MASK, VIBRATO_BOUND_SHIFT,
                     VIBRATO_SHIFT_MASK)
from .goatwriter import call_phase as _gw_call_phase
from .goatwriter import tempo as _gw_tempo
from .goatwriter.constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, CMD_VIBRATO,
                                   GT_FIRST_NOTE, GT_REST,
                                   GT_MAX_TABLELEN,
                                   GT_WAVE_FIRST_CMD, GT_WAVE_JUMP,
                                   GT_WAVE_LAST_CMD, GT_WAVE_LAST_DELAY,
                                   GT_WAVE_NO_NOTE, HEADER_LEN,
                                   SPEED_NOTE_RELATIVE, VIBRATO_CMP_BIAS)
from .instrument_drop import _RECORD_LEN, _layout
from .patterns import (GT_ORDER_RESTART, GT_TRANSPOSE_DOWN,
                       GT_TRANSPOSE_UP)
from .sidfile import SidFile
from .unison_vibrato import _vibrato_byte

_WAVECMD_VIBRATO = GT_WAVE_FIRST_CMD + 4        # $F0 + CMD_VIBRATO
_WAVECMD_PORTAUP = GT_WAVE_FIRST_CMD + 1        # $F0 + CMD_PORTAUP
_STBL_AT, _VIBDELAY_AT, _WAVE_AT, _NAME_AT = 5, 6, 2, 9
# The writer names record `i` `{i + 2:02X}:{b5}-{b6}-{b7}` (instruments.py).
NAME_BIAS = 2
_PLAIN_WAVE_LAST = 0xEF         # $10-$EF: waveform (with or without the gate)
LIFT_ODD_BOUND = False
# The `$1003` family's counter sits on the bound for two updates (period `2 *
# bound + 1`, `det.vibrato_dwell`): `dwell_pattern` leaves one frame of the
# period without a step, so the held program has the player's period and its
# swing (`bound` steps a direction). Taking those records is what removes
# `_rate_shift`'s rounding (`log2(3)` -> 2, a step of `interval >> (shift + 2)`
# where `>> (shift + 1.58)` is wanted).
HOLD_DWELL = True
# Records taken whether or not the song's `vibrato_hold` option is on, by the
# PSID title and the original record number (`{i + 2:02X}:` in the writer's
# name): see `keyed_records`. Lion_Heart's `$0AC4` (records 4 and 14) and
# `$0AF9` (7), vibrato byte `$2B`.
RECORD_HOLD: Dict[str, FrozenSet[int]] = {
    "The Lion Heart": frozenset({4, 7, 14}),
}


def _read_tables(blob: bytes, tables_at: int, patt_at: int) -> List[List[Tuple[int, int]]]:
    pos = tables_at
    tables = []
    for _ in range(4):
        n = blob[pos]
        tables.append(list(zip(blob[pos + 1:pos + 1 + n],
                               blob[pos + 1 + n:pos + 1 + 2 * n])))
        pos += 1 + 2 * n
    assert pos == patt_at
    return tables


def _program(rows: List[Tuple[int, int]], start: int
             ) -> Optional[Tuple[Dict[int, Tuple[int, int]], int, int]]:
    """({call: row}, calls to the stop, last row index) of the straight-line
    program at 1-based `start`, or None where it loops, jumps out of the
    table or is not a plain sequence of waveform / command / delay rows."""
    events: Dict[int, Tuple[int, int]] = {}
    t, at = 0, start
    while True:
        if not 1 <= at <= len(rows):
            return None
        left, right = rows[at - 1]
        if left == GT_WAVE_JUMP:
            return (events, t, at) if right == 0 else None
        if left == 0:
            return None
        if left <= GT_WAVE_LAST_DELAY:
            t += left + 1
        else:
            events[t] = (left, right)
            t += 1
        at += 1


class _Unsupported(Exception):
    """A program the merge cannot lay out (a one-call gap with no waveform to
    repeat as a no-op)."""


def _held_rows(events: Dict[int, Tuple[int, int]], end_t: int, step_row,
               first: int, calls: int, first_row: int,
               centre_row: Optional[Tuple[int, int]] = None,
               pattern: Tuple[Tuple[bool, ...], Tuple[bool, ...]] = ((), (True,))
               ) -> List[Tuple[int, int]]:
    """The rows of the merged program: `events` kept, a vibrato step on every
    lattice call from `first`, then the steady loop. `first_row` is the 1-based
    table index the first row will have (the loop's jump target).

    `pattern` is (prefix, cycle): which frames from `first` step, the prefix
    once and then the cycle round and round. Every frame steps by default;
    `dwell_pattern` leaves out the frame the counter holds its bound.

    A wait of one call has no delay row (`d` holds `d + 1` calls, and `d` 0 is
    no delay), so it is the program's last waveform written again with "no
    note": the same value on the same voice, a no-op."""
    merged = dict(events)
    if centre_row is not None:
        u = first
        while u in merged:
            u += 1
        merged[u] = centre_row
    prefix, cycle = pattern
    for t in range(first, max(end_t + calls, first + len(prefix) * calls),
                   calls):
        k = (t - first) // calls
        if not (prefix[k] if k < len(prefix) else
                cycle[(k - len(prefix)) % len(cycle)]):
            continue
        u = t
        while u in merged:
            u += 1
        if u < t + calls:
            merged[u] = step_row
    last = max(merged) if merged else -1
    loop_t = first
    while loop_t <= last:
        loop_t += calls
    loop_t = max(loop_t, first + len(prefix) * calls)
    rows: List[Tuple[int, int]] = []
    wave: List[Optional[int]] = [None]

    def wait(gap: int):
        while gap > 0:
            if gap == 1:
                if wave[0] is None:
                    raise _Unsupported()
                rows.append((wave[0], GT_WAVE_NO_NOTE))
                return
            take = min(gap, GT_WAVE_LAST_DELAY + 1)
            if gap - take == 1:
                take -= 1
            rows.append((take - 1, GT_WAVE_NO_NOTE))
            gap -= take

    cur = 0
    for t in sorted(merged):
        wait(t - cur)
        row = merged[t]
        rows.append(row)
        if GT_WAVE_LAST_DELAY < row[0] <= _PLAIN_WAVE_LAST:
            wave[0] = row[0]
        cur = t + 1
    wait(loop_t - cur)
    loop_row = first_row + len(rows)
    phase = ((loop_t - first) // calls - len(prefix)) % len(cycle)
    gap = 0
    for i in range(len(cycle)):
        if cycle[(phase + i) % len(cycle)]:
            wait(gap)
            rows.append(step_row)
            gap = calls - 1
        else:
            gap += calls
    wait(gap)
    rows.append((GT_WAVE_JUMP, loop_row))
    return rows


def kept_events(events: Dict[int, Tuple[int, int]]
                ) -> Dict[int, Tuple[int, int]]:
    """The program's own rows as the held program keeps them: a waveform row
    on "+0" says "no note", so the swing is not restarted at every waveform
    change, except where the "+0" moves the pitch. That is a row that opens
    the gate, an attack (the program's own re-gate, Zoolook's `40 / 11`), and
    the first row after one that named another note, which is what puts the
    voice back (I_Ball record `$0F`: `41 00 / 17 C5 x3 / 41 00`; without its
    "+0" the note swung about the drum's pitch for as long as it was held)."""
    kept: Dict[int, Tuple[int, int]] = {}
    gate = None
    off_note = False
    for t in sorted(events):
        left, right = events[t]
        if GT_WAVE_LAST_DELAY < left <= _PLAIN_WAVE_LAST:
            rising = bool(left & 1) and gate is not True
            gate = bool(left & 1)
            restores = off_note
            if right != GT_WAVE_NO_NOTE:
                off_note = right != 0
            if t > 0 and right == 0 and not rising and not restores:
                right = GT_WAVE_NO_NOTE
        kept[t] = (left, right)
    return kept


def _order_rows(blob: bytes, patterns: List[Tuple[int, int]]):
    """For each channel of each subtune, its `(row offset, transpose)` in play
    order: the orderlist once through and once more from its restart, which
    carries the instrument and the note back round."""
    pos = HEADER_LEN
    subtunes = blob[pos]
    pos += 1
    for _ in range(subtunes * 3):
        length = blob[pos]
        order = bytes(blob[pos + 1:pos + 1 + length])
        restart = blob[pos + 1 + length]
        pos += length + 2
        end = (order.index(GT_ORDER_RESTART)
               if GT_ORDER_RESTART in order else length)
        rows, transpose = [], 0
        for entry in order[:end] + order[restart:end]:
            if entry >= GT_TRANSPOSE_DOWN:
                transpose = entry - GT_TRANSPOSE_UP
            elif entry < len(patterns):     # else a repeat of the next pattern
                start, count = patterns[entry]
                rows += [(start + r * 4, transpose) for r in range(count)]
        yield rows


def _ties(blob: bytes, channels: list, held: Dict[int, Tuple[int, int]],
          rewritten: set) -> Tuple[Dict[int, set], set]:
    """`({row offset: {(instrument, interval)}}, rows that change pitch)` for
    every tie row, given that the rows of `rewritten` carry no note any more
    and so leave the channel's note where it was. None in a set marks a
    position the row cannot be rewritten in."""
    seen: Dict[int, set] = {}
    moving = set()
    for rows in channels:
        current, note_reg, sounding = 1, None, None
        for at, transpose in rows:
            note, instr, command, data = blob[at:at + 4]
            current = instr or current
            if not GT_FIRST_NOTE <= note < GT_REST:
                continue
            pitch = note + transpose
            if command != CMD_TONEPORTA:
                note_reg = sounding = pitch
                continue
            tie = None
            if current in held and note_reg is not None and not data:
                tie = (current, pitch - note_reg)
            seen.setdefault(at, set()).add(tie)
            if pitch != sounding:
                moving.add(at)
            sounding = pitch
            if at not in rewritten:
                note_reg = pitch
    return seen, moving


def retie_held_notes(blob: bytearray, patterns: List[Tuple[int, int]],
                     held: Dict[int, Tuple[int, int]],
                     wtbl: List[Tuple[int, int]]) -> int:
    """Rewrite each tie under a held record so that it sounds; returns the
    rows rewritten. `held` is {instrument number: (waveform, loop row)}.

    A wavetable command row displaces the pattern's realtime command on the
    call it runs (player.s `mt_wavecmd`, gplay.c's `goto PULSEEXEC`), and at
    one call a frame the held program steps on every call, so a `300` tie
    under it never runs: the voice stays on the note it was struck on (I_Ball
    record `$0F` from 242 s: `$1D46`, then ties to `$20DC`, `$22D0` and
    `$3426`). A tie that changes pitch becomes no note and `CMD_SETWAVEPTR`,
    taken on tick 0, pointing at two rows: the waveform naming the tied note
    relative to the channel's note, which the struck row left there, so a
    transposed play of the pattern stays right; and a jump back into the
    record's loop. A tie to the note already sounding becomes no note and no
    command: a note row there would only restart the swing.

    A row is left alone unless every position that plays it agrees on the
    instrument and the interval; where the table lacks room for a restart's
    two rows no row is rewritten, since a tie left in place moves the
    channel's note under the others."""
    channels = list(_order_rows(blob, patterns))
    rewritten = {at for rows in channels for at, _t in rows
                 if blob[at + 2] == CMD_TONEPORTA}
    while True:
        seen, moving = _ties(blob, channels, held, rewritten)
        kept = {at for at in rewritten
                if len(seen.get(at, ())) == 1 and None not in seen[at]}
        if kept == rewritten:
            break
        rewritten = kept
    made: Dict[Tuple[int, int, int], int] = {}
    edits: Dict[int, Tuple[int, int]] = {}
    for at in sorted(rewritten):
        (instr, up), = seen[at]
        if at not in moving:
            edits[at] = (0, 0)
            continue
        wave, loop_row = held[instr]
        key = (wave, up & 0x7F, loop_row)
        if key not in made:
            if len(wtbl) + 2 > GT_MAX_TABLELEN:
                return 0            # half a tie group would name wrong notes
            made[key] = len(wtbl) + 1
            wtbl.extend([(wave, up & 0x7F), (GT_WAVE_JUMP, loop_row)])
        edits[at] = (CMD_SETWAVEPTR, made[key])
    for at, (command, data) in edits.items():
        blob[at] = GT_REST
        blob[at + 2] = command
        blob[at + 3] = data
    return len(edits)


def dwell_pattern(bound: int) -> Tuple[Tuple[bool, ...], Tuple[bool, ...]]:
    """Which frames of the `$1003` counter's period `2 * bound + 1` move the
    voice, as `_held_rows`' (prefix, cycle). The counter sits on the TOP of
    its swing for two frames; Goattracker's walk (gplay.c:777-801, `vibtime`
    from 0, `cmp = bound - 2`) goes up `cmp // 2 + 1` steps from the note, then
    `bound` down and `bound` up, so the frame without a step falls after
    every completed up leg: once after the first, and then every `2 * bound`
    steps (`U U . D D D D D U U U U U .` at bound 5, simulated in
    tests/test_vibrato_record_delay.py)."""
    up = max(bound - VIBRATO_CMP_BIAS, 0) // 2 + 1
    return (True,) * up + (False,), (True,) * (2 * bound) + (False,)


def _record_number(rec: bytearray) -> Optional[int]:
    """The original record number in the writer's `NN:` name, or None."""
    head = bytes(rec[_NAME_AT:_RECORD_LEN]).split(bytes([0]))[0].decode(
        "latin-1", "replace").partition(":")[0].strip()
    try:
        return int(head, 16) - NAME_BIAS
    except ValueError:
        return None


def _record_delay_frames(sid: SidFile, det: Detection,
                         rec: bytearray) -> Optional[int]:
    """The original record's vibrato delay in frames, read from the player's
    own table through the record's name, or None where the player has none
    (`det.vibrato_delay_offset`)."""
    number = _record_number(rec)
    if (det.vibrato_delay_offset is None or det.instr_start < 0
            or number is None):
        return None
    at = (det.instr_start + number * det.instr_stride
          + det.vibrato_delay_offset)
    return sid.data[at] if 0 <= at < len(sid.data) else None


def effective_gate_skip(sid: SidFile) -> Optional[int]:
    """The outer gate's reload as `_vibrato_layout` receives it: only for a
    player `call_phase.entry_gate` accepts (Thanatos' gate reloads 4 but is
    not one, and its update runs every call)."""
    return (_gw_tempo.outer_gate_skip(sid)
            if _gw_call_phase.entry_gate(sid, dispatch=True) else None)


def keyed_records(sid: SidFile) -> Optional[FrozenSet[int]]:
    """The record numbers `RECORD_HOLD` names for this file, or None."""
    return RECORD_HOLD.get(sid.name)


def hold_classic_vibrato(blob: bytes, sid: SidFile, det: Detection,
                         multiplier: int,
                         log: Optional[Callable[[str], None]] = None,
                         only: Optional[FrozenSet[int]] = None) -> bytes:
    """`blob` with each classic vibrato record's per-call entry replaced by a
    frame-held wavetable program (see the module docstring). `only` limits it
    to the original record numbers it names (`RECORD_HOLD`)."""
    if (multiplier < 1 or det.vibrato_offset is None
            or det.triangle_vibrato is not None
            or det.table_vibrato is not None
            or (det.vibrato_dwell and not HOLD_DWELL)
            or det.vibrato_shift_extra or effective_gate_skip(sid)):
        return blob
    try:
        instr_at, tables_at, patt_at, pats = _layout(blob)
    except ValueError:
        return blob
    if bytes(blob[:4]) != b"GTS5":
        return blob
    wtbl, ptbl, ftbl, stbl = _read_tables(blob, tables_at, patt_at)
    count = blob[instr_at]
    recs = [bytearray(blob[instr_at + 1 + i * _RECORD_LEN:
                           instr_at + 1 + (i + 1) * _RECORD_LEN])
            for i in range(count)]
    # Wavetable pointers the patterns command: a record whose block one of
    # them enters keeps its per-call vibrato.
    pointed = set()
    for start, nrows in pats:
        for r in range(nrows):
            if blob[start + r * 4 + 2] == CMD_SETWAVEPTR:
                pointed.add(blob[start + r * 4 + 3])
    for start, nrows in pats:
        for r in range(nrows):
            if (blob[start + r * 4 + 2] == CMD_VIBRATO
                    and blob[start + r * 4 + 3]):
                return blob
    made: Dict[Tuple[int, int], int] = {}
    shared: Dict[tuple, int] = {}
    # By a held program's last row (its `$FF`): the waveform it holds.
    waves: Dict[int, Optional[int]] = {}
    taken = 0
    held: Dict[int, Tuple[int, int]] = {}
    for index, rec in enumerate(recs):
        wptr, vptr = rec[_WAVE_AT], rec[_STBL_AT]
        byte = _vibrato_byte(bytes(rec[_NAME_AT:_RECORD_LEN]))
        if only is not None and _record_number(rec) not in only:
            continue
        if not wptr or not vptr or not byte or vptr > len(stbl):
            continue
        bound = (byte & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT
        shift = byte & VIBRATO_SHIFT_MASK
        if bound < 2 or stbl[vptr - 1][0] < SPEED_NOTE_RELATIVE:
            continue
        key = (wptr, byte)
        if key not in made:
            prog = _program(wtbl, wptr)
            if prog is None:
                made[key] = 0
                continue
            events, end_t, last_row = prog
            if any(_WAVECMD_PORTAUP <= left <= _WAVECMD_VIBRATO
                   for left, _right in events.values()):
                made[key] = 0
                continue
            if any(wptr <= p <= last_row for p in pointed):
                made[key] = 0
                continue
            entry = (SPEED_NOTE_RELATIVE | (bound - VIBRATO_CMP_BIAS), shift)
            if entry not in stbl:
                stbl.append(entry)
            step = (_WAVECMD_VIBRATO, stbl.index(entry) + 1)
            centre = None
            if bound & 1 and LIFT_ODD_BOUND:
                # An odd bound is lopsided in the player (`-(b-1)/2 .. +(b+1)/2`
                # depths) and mirrored in ours (`-(b+1)/2 .. +(b-1)/2`): one
                # depth up, once, on the call the vibrato starts, puts the
                # swing on the player's side of the note.
                lift = (SPEED_NOTE_RELATIVE, shift)
                if lift not in stbl:
                    stbl.append(lift)
                centre = (_WAVECMD_PORTAUP, stbl.index(lift) + 1)
            # The record's own delay, in calls, rounded to the frame lattice
            # (the classic engine starts on the first call of frame 1 at the
            # earliest: `multiplier + 1`).
            delay = max(rec[_VIBDELAY_AT], 1)
            first = max(multiplier,
                        multiplier * round((delay - 1) / multiplier))
            if multiplier == 1:
                # No lattice to round to, so the delay's `- 1` has nothing
                # to round: the original's gate (`counter < N -> still`,
                # detect.VibratoGate) is N frames from the note and a held
                # step on call c sounds on frame c, so the first step is call
                # N. Taken from `vibdelay` it came out one call early
                # (I_Ball: first move at frame 3, the original's at 4, because
                # the delay of 2 is spent AFTER the program's three firstwave
                # rows and this program's first step skips them).
                vg = det.vibrato_gate
                gate = (vg.gate_for(_record_number(rec))
                        if vg is not None and vg.form == "counter" else None)
                if gate:
                    first = max(first, gate)
            # The `$1003` family's own per-record delay (detect.
            # `_find_vibrato_delay_offset`): the oscillator is silent for
            # `delay + 1` frames from the note, past the age gate the
            # record's vibdelay carries. Lion_Heart's `$0FB9` first moves at
            # frame 14 in the original.
            frames = _record_delay_frames(sid, det, rec)
            if frames is not None:
                first = max(first, (frames + 1) * multiplier)
            kept = kept_events(events)
            # Two records with the same program, steps and start share the
            # rows where the dwell unrolls a period: the table is 255 deep
            # and that program is not short. A song without the dwell keeps
            # one program a record, byte for byte as it was.
            shape = (tuple(sorted(kept.items())), end_t, step, first, centre,
                     bound)
            if det.vibrato_dwell and shape in shared:
                made[key] = shared[shape]
            else:
                try:
                    rows = _held_rows(
                        kept, end_t, step, first, multiplier, len(wtbl) + 1,
                        centre, dwell_pattern(bound) if det.vibrato_dwell
                        else ((), (True,)))
                except _Unsupported:
                    made[key] = 0
                    continue
                if len(wtbl) + len(rows) > GT_MAX_TABLELEN:
                    made[key] = 0
                    continue
                made[key] = shared[shape] = len(wtbl) + 1
                wtbl.extend(rows)
                waves[len(wtbl)] = next(
                    (left for _t, (left, _r) in sorted(kept.items(),
                                                       reverse=True)
                     if GT_WAVE_LAST_DELAY < left <= _PLAIN_WAVE_LAST), None)
        if made[key]:
            rec[_WAVE_AT] = made[key]
            rec[_STBL_AT] = 0
            rec[_VIBDELAY_AT] = 0
            taken += 1
            last = next(r for r in range(made[key], len(wtbl) + 1)
                        if wtbl[r - 1][0] == GT_WAVE_JUMP)
            if waves.get(last) is not None:
                held[index + 1] = (waves[last], wtbl[last - 1][1])
    if not taken:
        return blob
    blob = bytearray(blob)
    # A multiple of calls leaves a delay row between steps, where a tie runs.
    retied = (retie_held_notes(blob, pats, held, wtbl)
              if multiplier == 1 else 0)
    out = bytearray(blob[:instr_at + 1])
    for rec in recs:
        out += rec
    for table in (wtbl, ptbl, ftbl, stbl):
        out += bytes([len(table)])
        out += bytes(left for left, _right in table)
        out += bytes(right for _left, right in table)
    out += blob[patt_at:]
    if log:
        log(f"Frame-held vibrato......: {taken} record(s) as a wavetable "
            f"program stepping every {multiplier} calls "
            f"({len(set(v for v in made.values() if v))} program(s), "
            f"{retied} tie row(s) rewritten")
    return bytes(out)

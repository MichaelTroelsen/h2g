"""The noise of a two-row drum note the player never closes.

The bit-$01 drum block runs on every tick behind two guards
(`wavetable._drum_duration_steps`; International_Karate `$B15F-$B198`):

    $B16B  LDA remaining,X / BEQ out
    $B170  LDA dur,X / AND #$1F / SEC / SBC #$01 / CMP remaining,X
    $B17E  BCC noise           ; the first unit: `LDA #$80 / STA $D404,Y`
    $B180  LDA freqhi,X / DEC freqhi,X / STA $D401,Y
    $B189  LDA wave,X / AND #$FE / STA $D404,Y

A note of three units or more is noise for its first, the record's own wave
with the gate shut from the second, and falls. A note of TWO units (`dur & $1F`
= 1) has no unit between: `remaining` is 0 as soon as its first is over, the
block leaves at its first guard, and what is on the chip stays there. That is
the noise. What else writes `$D404` on a hold tick is the note-end cut
(`$AFA6 LDA dur,X / AND #$20 / BNE out`), so a two-unit note with status bit 5
clear goes over to its own wave and an envelope of 0 there, and one with the
bit set sounds noise, gate shut, at the record's release until the next fetch.

A wavetable is per record, and the record's program is the long note's: noise,
then its own wave. So such a note gets a `CMD_SETWAVEPTR` on its own row into
the record's program up to the end of the noise, and noise with the gate shut
from there on. Measured before it was written, on International_Karate's own
registers (276 notes of record 12, all of them after the third minute: 1658
frames of pulse where the original has noise): original waveform over those
frames alone, `-t 600`, minutes 3-10 aud .9127 -> .9195 in a replay whose floor
(all the original's registers) is .9272.

The notes are read from the player's own patterns (`read_two_row`), since the
finished rows do not say whether a note's end was cut, and are known in the
finished song by the row they stand on from their orderlist's start, which no
pass moves. On the finished song, behind `drum_pre_onset`, so that the program
copied is the one the record ends up with.
"""
from __future__ import annotations

from typing import Dict, List, NamedTuple, Optional, Tuple

from .constants import (CMD_SETWAVEPTR, EFFECT_PER_FRAME, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_MAX_TABLELEN, GT_WAVE_FIRST_CMD,
                        GT_WAVE_JUMP, GT_WAVE_LAST_DELAY)

_WAVE = 2                             # a record's wavetable pointer
_NO_CHANGE = 0x80                     # a right side that leaves the pitch
# A program of the corpus' drums is under 24 rows; one that runs on is another
# pass' and is left alone.
_LONGEST = 32


class TwoRowReading(NamedTuple):
    """`rows`: {orderlist: the rows, from its start, of the notes that hold
    their noise}, `lap`: {orderlist: the rows of one pass of it, which starts
    over at its start}, `count`: the orderlists there were."""
    rows: Dict[int, frozenset]
    lap: Dict[int, int]
    count: int


def read_two_row(sid, det, tracks: List[List[int]], floor: int
                 ) -> Optional[TwoRowReading]:
    """The two-unit drum notes with status bit 5, on the orderlists as the
    player numbers them, or None where it has none or is not read."""
    from ..patterns import GT_ORDER_RESTART, decode_entry
    if (det.pattern_dialect != "classic" or not det.effect_drum
            or not det.status_bit6 or det.instr_start is None):
        return None
    data = sid.data
    logs: Dict[int, Optional[List[Tuple[int, Optional[int], bool]]]] = {}

    def events(entry: int):
        """[(units, record named, a note with bit 5)] of a pattern."""
        if entry not in logs:
            log: List[tuple] = []
            span: List[tuple] = []
            if decode_entry(sid, det, entry, slides=True, status_bit6=True,
                            event_log=log, event_span=span) is None:
                logs[entry] = None
            else:
                step = entry * det.table_stride
                at = sid.to_offset(data[det.pattern_hi + step] << 8
                                   | data[det.pattern_lo + step])
                starts = [0] + [end for _, end in span]
                logs[entry] = [
                    (wait + 1, record, note is not None
                     and bool(data[at + first] & 0x20))
                    for (wait, record, note), first in zip(log, starts)]
        return logs[entry]

    def drum(record: Optional[int]) -> bool:
        if record is None:
            return False
        at = det.instr_start + record * det.instr_stride + 7
        return at < len(data) and bool(data[at] & EFFECT_PER_FRAME)

    rows: Dict[int, frozenset] = {}
    lap: Dict[int, int] = {}
    for ti, track in enumerate(tracks):
        now, live, found = 0, None, set()
        for b in track:
            if b == GT_ORDER_RESTART:
                break
            if b >= floor:
                continue
            log = events(b)
            if log is None:
                break
            for units, record, open_end in log:
                live = live if record is None else record
                if units == 2 and open_end and drum(live):
                    found.add(now)
                now += units
        else:
            continue                   # no end of the list: not read
        if (b == GT_ORDER_RESTART and found
                and track[track.index(b) + 1:][:1] == [0]):
            rows[ti], lap[ti] = frozenset(found), now
    return TwoRowReading(rows, lap, len(tracks)) if rows else None


def ringing_program(wavetable: List[Tuple[int, int]], start: int
                    ) -> Optional[List[Tuple[int, int]]]:
    """The program at 1-based row `start` with its first noise never left: up
    to the noise's end as it is, then the noise with the gate shut. Behind it
    stands a stop, or, where the record's program goes on into a loop of
    pitches (bit $04, whose block runs whatever `remaining` is), that loop
    with the noise in place of its waves, its jump counted from the program's
    own first row (`GT_WAVE_JUMP`, 1 = that row). None where there is no noise
    or the loop is not read. A fall behind the noise is left out: a note of
    two units has no tick for it."""
    head: List[Tuple[int, int]] = []
    noise = None
    at = start
    while 1 <= at <= len(wavetable) and len(head) < _LONGEST:
        left, right = wavetable[at - 1]
        wave = GT_WAVE_LAST_DELAY < left < GT_WAVE_FIRST_CMD
        if noise is not None and (left >= GT_WAVE_FIRST_CMD
                                  or wave and left & 0xF0 != 0x80):
            break
        if left == GT_WAVE_JUMP:
            return None
        if wave and left & 0xF0 == 0x80:
            noise = left
        head.append((left, right))
        at += 1
    else:
        return None
    shut = noise & 0xFE
    tail: List[Tuple[int, int]] = []
    for left, right in wavetable[at - 1:at - 1 + _LONGEST]:
        if left == GT_WAVE_JUMP:
            if not right or not any(0 < r < _NO_CHANGE for _, r in tail):
                break                   # it stops, or loops on one pitch
            if not at <= right < at + len(tail):
                return None
            return head + tail + [(GT_WAVE_JUMP, right - start + 1)]
        if left >= GT_WAVE_FIRST_CMD:
            break                       # the fall
        tail.append((shut if left > GT_WAVE_LAST_DELAY else left, right))
    else:
        return None
    return head + [(shut, _NO_CHANGE), (GT_WAVE_JUMP, 0)]


def ring_two_row_drums(blob: bytes, reading: Optional[TwoRowReading],
                       log=None) -> bytes:
    """`blob` with each note of `reading` on a program that stays on its
    noise."""
    if reading is None:
        return blob
    from ..vibrato_phase import share_programs
    from .pulse_resync import _rs_read
    song = _rs_read(blob)
    if song is None or len(song.tracks) < reading.count:
        return blob
    # {(pattern, row): {instrument it plays there, 0 where it is no such note}}
    asked: Dict[Tuple[int, int], set] = {}
    lost = 0
    for ti in range(len(song.tracks)):
        plays = list(song.plays(ti))
        marks = reading.rows.get(ti, frozenset())
        if marks:
            notes = [GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE
                     for p in plays for row in p[3]]
            # A list may play the start of its next pass too, for a first
            # pattern that is entered otherwise there (Formula_1_Simulator).
            lap = reading.lap[ti]
            marks |= {lap + m for m in marks if lap + m < len(notes)}
            if len(notes) < lap or not all(notes[m] for m in marks):
                lost += len(reading.rows[ti])
                marks = frozenset()
        now, live = 0, 0
        for _, pattern, _, rows in plays:
            for r, (note, instr, _command, _data) in enumerate(rows):
                live = instr or live
                if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                    asked.setdefault((pattern, r), set()).add(
                        live if now + r in marks else 0)
            now += len(rows)
    skipped = {"rows moved": lost, "plays disagree": 0, "column in use": 0,
               "no noise to hold": 0, "no table room": 0}
    chosen: List[Tuple[int, int, int]] = []
    for (pattern, r), found in sorted(asked.items()):
        if found == {0}:
            continue
        instr = next(iter(found))
        command, data = song.patterns[pattern][4 * r + 2:4 * r + 4]
        if len(found) != 1 or not 1 <= instr <= len(song.records):
            skipped["plays disagree"] += 1
        elif (command or data) and command != CMD_SETWAVEPTR:
            skipped["column in use"] += 1
        else:
            chosen.append((pattern, r, instr))

    def lay(wavetable, records):
        """{instrument: the first row of its program}, the rows, the misses."""
        extra: List[Tuple[int, int]] = []
        at: Dict[tuple, int] = {}
        got: Dict[int, int] = {}
        silent, short = set(), set()
        for instr in sorted({c[2] for c in chosen}):
            rows = ringing_program(wavetable, records[instr - 1][_WAVE])
            if rows is None:
                silent.add(instr)
                continue
            key = tuple(rows)
            if key not in at:
                if len(wavetable) + len(extra) + len(rows) > GT_MAX_TABLELEN:
                    short.add(instr)
                    continue
                base = len(wavetable) + len(extra)
                at[key] = base + 1
                extra += [(left, base + right if left == GT_WAVE_JUMP and right
                           else right) for left, right in rows]
            got[instr] = at[key]
        return got, extra, silent, short

    got, extra, silent, short = lay(song.tables[0], song.records)
    if short:
        # Rows other programs say as well are kept once (`share_programs`).
        shared = _rs_read(share_programs(blob, True))
        if shared is not None and len(shared.tables[0]) < len(song.tables[0]):
            again = lay(shared.tables[0], shared.records)
            if len(again[3]) < len(short):
                song = shared
                got, extra, silent, short = again
    for _, _, instr in chosen:
        skipped["no noise to hold"] += instr in silent
        skipped["no table room"] += instr in short
    written = 0
    for pattern, r, instr in chosen:
        if instr in got:
            song.patterns[pattern][4 * r + 2:4 * r + 4] = [CMD_SETWAVEPTR,
                                                           got[instr]]
            written += 1
    if log:
        log(f"Two-row drum noise......: {written} note row(s) hold their "
            f"noise to the next fetch, {len(extra)} wavetable row(s)"
            + "".join(f"; {why}: {n}" for why, n in skipped.items() if n))
    if not written:
        return blob
    song.tables[0] = song.tables[0] + extra
    return song.blob()

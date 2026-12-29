"""A tied note's vibrato starts where the player's own gate lets it.

A tie (`CMD_TONEPORTA 00` on the note's row) reloads the instrument's vibrato
delay and then keeps the voice off the instrument's vibrato, which is what
counts the delay down: the count runs from the first empty command behind the
note, so the swing starts the whole of the delay after the tie's own row.
Go_Go_Dash (`-S4`, rows of 15 calls, delay 13) starts it on frame 7 of a tie;
the original on frame 1.

What the player has left at a tie depends on what its gate counts:

* **the note's length** (`BCC` on the status byte's duration): nothing. The
  update runs from the frame after the fetch.
* **frames since a counter was zeroed**, and the zeroing is either at the top
  of every fetch (ACE_II `$E0F4`: a tie waits the whole gate) or in the
  instrument start, which a tie skips:

        12A9  LDA status,X / AND #$20 / STA tie
        12C1  LDA tie / BEQ start / JMP $13B5
        1391  STA age,X                       ; behind the start, before $13B5

  (Go_Go_Dash; `tie_keeps_age`). There the count goes on from the note the tie
  continues, and what is left is the gate less the frames since that note; so
  it is with the second countdown those players have, the record's own delay
  (`detect._find_vibrato_delay_offset`), which the same start loads. The age
  is counted on every frame (`$17CF`); the delay by the update (`$148B`), and
  a fetch frame leaves without it (`$13CA JMP $17B7`).

The delay is that remainder in the calls that run effects, one where the tie's
row alone is longer (`row_schedule._delay_behind`), on a clone of the record
that the tie names; the row behind it names the record again, for a next note
that names none. `row_schedule_gap` does the same on the rows it lays.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from ..detect import Detection
from ..sidfile import SidFile
from .constants import (CMD_FUNKTEMPO, CMD_SETTEMPO, CMD_TONEPORTA,
                        GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE,
                        GT_TEMPO_INSTRUMENT)
from .row_gatetimer import (_RG_CHANNEL_TEMPO, _RG_FIRST_CALLS,
                            _RG_FUNK_STATES, _rg_lane, _RgSong)
from .row_schedule import _VIBRATO_AT, _delay_behind, _fits, _vibrato_of
from .vibrato import _gate_target_call

# How far in front of the counter's zeroing the tie test may stand (the
# instrument start of the ILV player is 0xE5 bytes long).
_TIE_TEST_WINDOW = 0x200


class _TieNote(NamedTuple):
    """One play of a tie on a vibrating record."""
    place: Tuple[int, int]          # (pattern, row)
    after: Tuple[int, int]          # the row behind it
    want: Optional[Tuple[int, int]]     # (record, delay), None where it has it


def tie_keeps_age(sid: SidFile, det: Detection) -> bool:
    """Whether the frame counter of the player's vibrato gate runs on through
    a tie: `AND #$20 / STA tie`, then `LDA tie` and a leap, `BEQ +3 / JMP
    target` (Go_Go_Dash) or `BNE target` (Pygmies_Revenge `$11AC`), with the
    counter's `STA age,X` between it and the target."""
    gate = det.vibrato_gate
    if gate is None or gate.form != "counter" or gate.cell < 0x100:
        return False
    data = bytes(sid.data)
    store = data.find(b"\x9d" + gate.cell.to_bytes(2, "little"))
    if store < 0:
        return False
    for test in re.finditer(rb"\x29\x20\x8d(..)", data[:store], re.DOTALL):
        if test.start() < store - _TIE_TEST_WINDOW:
            continue
        skip = re.compile(b"\xad" + re.escape(test.group(1))
                          + rb"(?:\xf0\x03\x4c(..)|\xd0([\x00-\x7f]))",
                          re.DOTALL)
        for leap in skip.finditer(data, test.end(), store):
            target = (sid.to_offset(int.from_bytes(leap.group(1), "little"))
                      if leap.group(1) else leap.end() + leap.group(2)[0])
            if target > store:
                return True
    return False


def _tv_calls(cells: List[List[Optional[bytes]]],
              speeds: List[Tuple[int, int]], first: int
              ) -> Optional[List[int]]:
    """The calls each row lasts, from the tempo commands of its three cells
    (gplay.c:476-510), or None where a voice has a tempo of its own."""
    calls, funk, state = first, None, 0
    out: List[int] = []
    for row in cells:
        for cell in row:
            if cell is None:
                continue
            _note, _ins, cmd, data = cell
            if cmd == CMD_SETTEMPO:
                if data >= _RG_CHANNEL_TEMPO:
                    return None
                if data >= _RG_FUNK_STATES:
                    calls, funk = max(data, _RG_FIRST_CALLS), None
                elif funk is not None:
                    state = data
            elif cmd == CMD_FUNKTEMPO:
                if 0 < data <= len(speeds):
                    funk = speeds[data - 1]
                state = 0
        out.append(funk[state] if funk is not None else calls)
        state ^= 1
    return out


def _tv_plays(song: _RgSong, vibrato: List[Tuple[int, int]], multiplier: int,
              onset_of: Callable[[int, int, int], int]
              ) -> Optional[Tuple[List[_TieNote], Dict[Tuple[int, int],
                                                       Set[int]]]]:
    """Every play of a tie on a vibrating record over two laps of each
    subtune, and the records each row is played under. `onset_of(age, record,
    fetches)` is the call the vibrato starts on of a tie `age` calls behind the
    note that was struck on `record`, the last of `fetches` events since."""
    bodies, speeds = song.bodies, song.speeds()
    ties: List[_TieNote] = []
    in_force: Dict[Tuple[int, int], Set[int]] = {}
    for g in range(0, len(song.orders), 3):
        group = song.orders[g:g + 3]
        laps = [_rg_lane(o, b, bodies, 1 << 16)[1] for o, b in group]
        lanes = [_rg_lane(o, b, bodies, 2 * max(laps))[0] for o, b in group]

        def cell(at) -> bytes:
            return bodies[at[1]][at[2] * 4:at[2] * 4 + 4]

        rows = max(map(len, lanes), default=0)
        calls = _tv_calls([[cell(lane[i]) if i < len(lane) else None
                            for lane in lanes] for i in range(rows)],
                          speeds, 6 * max(1, multiplier))
        if calls is None:
            return None
        for lane in lanes:
            held, call = 1, 0
            struck: Optional[Tuple[int, int]] = None    # (call, record)
            fetches = 0
            for i, at in enumerate(lane):
                note, named, cmd, data = cell(at)
                held = named or held
                in_force.setdefault(at[1:], set()).add(held)
                fetches += (note == GT_KEYOFF
                            or GT_FIRST_NOTE <= note <= GT_LAST_NOTE)
                if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                    if cmd != CMD_TONEPORTA:
                        struck, fetches = (call, held), 0
                    elif (data == 0 and i + 1 < len(lane)
                          and _vibrato_of(vibrato, held)
                          and vibrato[held - 1][1]):
                        since, record = struck or (call - (1 << 16), held)
                        delay = _delay_behind(lane, i, cell, calls, {},
                                              onset_of(call - since, record,
                                                       fetches))
                        ties.append(_TieNote(
                            at[1:], lane[i + 1][1:],
                            None if delay in (None, vibrato[held - 1][1])
                            else (held, delay)))
                call += calls[i]
    return ties, in_force


def tie_onset(sid: SidFile, det: Detection, multiplier: int,
              records: List[bytearray]
              ) -> Optional[Callable[[int, int, int], int]]:
    """`onset_of(age, record, fetches)`: the call the vibrato starts on of a
    tie `age` calls behind the note that was struck on `record` (1-based, of
    `records`), the last of `fetches` events since. None where the player's
    vibrato has no onset to move. `onset_of.copied_when_held` is true where
    the player tests the tie bit of the last event it held a row (`$13CD`,
    reached from the row tick of a held note), so a one-row event leaves the
    one in force (`row_schedule._struck_again`)."""
    from ..vibrato_hold import _record_delay_frames
    whole = _gate_target_call(det, multiplier, 1, duration_onset=True)
    if whole is None:
        return None
    first = multiplier + 1          # the player's first update, frame 1
    keeps = tie_keeps_age(sid, det)
    waits = [_record_delay_frames(sid, det, rec) for rec in records]

    def onset_of(age: int, record: int, fetches: int) -> int:
        if not keeps:
            return whole
        wait = waits[record - 1] if 0 < record <= len(waits) else None
        left = whole - age
        if wait is not None:
            # Counted down by the update, which a fetch frame does not run.
            left = max(left, (wait + 1 + fetches) * multiplier + 1 - age)
        return max(first, left)

    # The ILV player is the one whose decoder also ties behind a one-row note
    # (`patterns.ONEROW_TIE`), so `CMD_TONEPORTA` alone does not say which.
    onset_of.copied_when_held = keeps and det.pattern_dialect == "ilv"
    return onset_of


def tie_vibrato_delays(blob: bytes, sid: SidFile, det: Detection,
                       multiplier: int,
                       log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with each tie on a vibrating record naming a clone whose delay
    is what the player's gate has left there. A row whose plays want different
    delays keeps the record, and so does one behind which a voice can stand on
    another record."""
    from ..instrument_drop import _RECORD_LEN
    if bytes(blob[:4]) != b"GTS5":
        return bytes(blob)

    song = _RgSong(blob)
    count, recs = blob[song.instr_at], song.instr_at + 1
    records = [bytearray(blob[recs + k * _RECORD_LEN:
                              recs + (k + 1) * _RECORD_LEN])
               for k in range(count)]
    onset_of = tie_onset(sid, det, multiplier, records)
    if onset_of is None:
        return bytes(blob)
    vibrato = [(rec[_VIBRATO_AT], rec[_VIBRATO_AT + 1]) for rec in records]
    read = _tv_plays(song, vibrato, multiplier, onset_of)
    if read is None:
        return bytes(blob)
    ties, in_force = read
    asks: Dict[Tuple[int, int], Set[Optional[Tuple[int, int]]]] = {}
    behind: Dict[Tuple[int, int], Set[Tuple[int, int]]] = {}
    plays: Counter = Counter()
    for tie in ties:
        asks.setdefault(tie.place, set()).add(tie.want)
        behind.setdefault(tie.place, set()).add(tie.after)
        plays[tie.place] += 1
    kept = 0
    wants: Dict[Tuple[int, int], Tuple[int, int]] = {}
    for place, asked in asks.items():
        want = next(iter(asked))
        if asked == {None}:
            continue
        if (len(asked) > 1 or want is None
                or any(in_force[at] != {want[0]} for at in behind[place])):
            kept += plays[place]
            continue
        wants[place] = want
    demand: Counter = Counter()
    for place, want in wants.items():
        demand[want] += plays[place]
    cloned: Dict[Tuple[int, int], int] = {}
    for want in sorted(demand, key=lambda w: (-demand[w], w)):
        if len(records) >= GT_TEMPO_INSTRUMENT - 1:
            break                   # number 63 is the startup record
        rec = bytearray(records[want[0] - 1])
        rec[_VIBRATO_AT + 1] = want[1]
        records.append(rec)
        cloned[want] = len(records)
    bodies = [bytearray(body) for body in song.bodies]
    laid = 0
    for place, want in sorted(wants.items()):
        edits = [(place, cloned.get(want, 0))]
        edits += [(at, want[0]) for at in sorted(behind[place])]
        trial = {p: bytearray(bodies[p]) for (p, _r), _ins in edits}
        for (p, r), ins in edits:
            trial[p][r * 4 + 1] = ins
        if want not in cloned or not all(map(_fits, map(bytes,
                                                        trial.values()))):
            kept += plays[place]
            continue
        for p, body in trial.items():
            bodies[p] = body
        laid += plays[place]
    if log:
        log(f"Tie vibrato delay.......: {laid} play(s) of a tie on "
            f"{len(cloned)} clone(s), "
            + (", ".join(f"${k:02X}->{d}" for k, d in sorted(cloned))
               or "none")
            + f"; {kept} kept the record's own"
            + ("; the gate counts on through a tie"
               if tie_keeps_age(sid, det) else ""))
    if not laid:
        return bytes(blob)
    out = bytearray(blob[:song.instr_at])
    out.append(len(records))
    for rec in records:
        out += rec
    out += blob[song.tables_at:song.patt_at]
    out.append(len(bodies))
    for body in bodies:
        out.append(len(body) // 4)
        out += body
    return bytes(out)

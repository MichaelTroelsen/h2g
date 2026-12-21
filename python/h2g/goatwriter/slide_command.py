"""A wave program's slide frame at `-S1`: the raw step, by the ROW's command.

**The mechanism, read off the player.** A `< $80` opcode of the byte-code
wave program is a waveform and a 16-bit `SBC` off the voice's frequency
(`detect._find_effect_bit80`, "program"): Auf_Wiedersehen_Monty's drum,
`$EC66`, is `set 81 30 / slide 11 0000 / slide 40 04C0 / set 80 30 / ...`,
so the note's frame 3 sounds pulse at `note - $04C0`, whatever the note.
At `-S1` an opcode is ONE wavetable entry and a Goattracker entry names a
note, so `_slide_semitones` wrote the nearest whole semitone: `40 7E`, two
semitones down, where the original falls 2.54 from `$22D0` and 1.76 from
`$3138` (`$1E10` against our `$1F04`, `$2C78` against `$2BDD`).

**The lever is in both players and no entry is added.** A wavetable row that
leaves the frequency alone (right side `$80`) falls through to the ROW's
continuous command in the same call; a row that writes a note skips it
(`player.s:974-977` `lda mt_notetbl-2,y / bne mt_wavefreq`, else
`mt_wavedone` and the effect jump; `gplay.c:717-730`, `goto PULSEEXEC`
after a note, `TICKNEFFECTS` otherwise). So the slide's entry is written
`wave, $80` and the pattern row the frame falls in carries `CMD_PORTADOWN`
with the opcode's operand as its speed: waveform and raw step on one call,
`$22D0 -> $1E10` exactly.

It is a property of the note's place in its row, so it is written per NOTE
(`slide_plan`), on the row the frame falls in:

* from tick 1 (the packed player runs no continuous command on tick 0,
  `REALTIMEOPTIMIZATION`, `player.s:982-984`). `vibrato_phase.our_row_starts`
  is the row clock: a `CMD_SETTEMPO` under `$80` on ANOTHER voice lengthens
  this voice's row too (`regrid`), and a 4-call note row puts the drum's
  frame 3 on tick 0 of the next, where the command does not run and the
  frame sounds the note itself;
* that row is the note's own or one of its rest rows, in the same pattern,
  and its command column is free;
* on every other call of that row from tick 1 the program runs a row that
  writes a note, so the command acts on the one frame. A stopped program, a
  delay or another `$80` row there would slide again.

A pattern note is played many times, under more than one row clock, so the
row is the one most plays put the frame in and the command is written where
it is the smaller error over ALL of them: the plays' summed distance in
log-frequency from `note - operand`, nothing where the command lands and
the whole slide where a tick 0 swallows it, against the whole-semitone
entry's distance in every play. No play may slide a frame that is not the
slide's.

A note that qualifies is pointed at a clone of its record whose program is
the rows up to the slide, the slide as `wave, $80`, and a jump into the
record's own program after it; every other note keeps the record and its
whole-semitone entry, byte for byte. A note row with no instrument byte
plays the record the voice carries, so the clone is written out, and the
record written back on the rows that would otherwise inherit the clone
(`_sc_settle`); a candidate whose heirs cannot all be written is dropped.

**Which slide** (`slide_site`): the program's first nonzero slide, where the
entry before it wrote the note itself (a zero slide or the note's first
frame, so the register holds what the player's accumulator does) and the
opcode after it is a `set`, which writes an absolute pitch on both sides. A
slide after a `set`, or one of a run of slides, is left to
`_slide_semitones`: the first has no exact pitch to step from and a run
would need a command per frame.

Per song (`slide_command`), because the frame is one of a file's travel
whose other voices may run short: measured `-t 180 --presets --sound` on
Auf_Wiedersehen_Monty with `vibrato_phase`, voice 1's travel 1.218x ->
1.006x of the original's and the file's 1.09 -> 0.99, `aud` .9651 -> .9656;
on Wiz, whose voices already read under the original, .936 -> .914, so it
is not keyed there (C:/t/auf-wiedersehen-monty-row-gate-init-travel, at
efa82a4; historical, re-measure before quoting;
tests/test_slide_command.py).
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Tuple

from ..detect import decode_wave_program, wave_program_has_jump
from .constants import (CMD_SETTEMPO, CMD_TONEPORTA,
                        GT_FIRST_NOTE, GT_LAST_NOTE, GT_MAX_TABLELEN,
                        GT_TEMPO_INSTRUMENT, HEADER_LEN, WAVE_NOTE_ABS,
                        WAVE_NOTE_BASE, WAVE_NOTE_KEEP)
from .drum_pre_onset import drum_record_index
from .primitives import _wave_byte

# Test seam: False leaves every song as it was (tests/test_slide_command.py).
SLIDE_COMMAND = True

_SC_RECORD_LEN = 25
_SC_WAVE_PTR = 2
_SC_NAME_AT = 9
_SC_PORTADOWN = 2                 # gcommon.h CMD_PORTADOWN
_SC_END_PATTERN = 0xFF
_SC_ORDER_END = 0xFF
_SC_JUMP = 0xFF
_SC_FIRST_CMD = 0xF0              # wavetable left: a command row
_SC_FIRST_WAVE = 0x10             # ...below it a delay
_SC_DEFAULT_TEMPO = 6             # gplay.c:62-68, calls a row before any command
# The pattern commands a row between the note and the slide's row may carry:
# none of them moves the pitch or the wavetable pointer.
_SC_QUIET_COMMANDS = frozenset({0, 5, 6, 9, 10, 11, 12, 13, CMD_SETTEMPO})
_SC_LAPS = 2
# A clone's stand-in number while the notes are spelled: above any record.
_SC_PROVISIONAL = 0x100


def slide_site(program: list) -> Optional[Tuple[int, int, int]]:
    """`(opcode index, waveform, operand)` of the slide a row command can
    carry, or None: the program's first nonzero slide, with the note's own
    pitch in the register before it and a `set` after it (module docstring).
    An operand of `$8000` or more is not a speed (the speed table's left
    column reads bit 7 as "note-relative", `player.s` `bmi
    mt_calculatedspeed`)."""
    for k, (op, wave, arg) in enumerate(program):
        if op != "slide" or not arg:
            if op not in ("slide", "set"):
                return None
            continue
        if arg >= 0x8000 or k + 1 >= len(program):
            return None
        if k and (program[k - 1][0] != "slide" or program[k - 1][2]):
            return None
        if program[k + 1][0] != "set":
            return None
        return k, wave, arg
    return None


def _sc_plain_row(row: Tuple[int, int]) -> bool:
    """A wavetable row that sets a waveform and takes one call."""
    return _SC_FIRST_WAVE <= row[0] < _SC_FIRST_CMD


def slide_table_site(wtbl: List[Tuple[int, int]], ptr: int, program: list,
               site: Tuple[int, int, int]) -> Optional[int]:
    """The 1-based wavetable row holding the slide's entry in the block at
    `ptr`, or None where the block is not the program opcode for opcode up
    to the `set` after the slide: one plain row an opcode (`-S1`), after the
    note's first-frame row where the block has one, the row before the slide
    writing the note itself, the slide's a relative count and the `set`'s an
    absolute note."""
    k, wave, _arg = site
    for lead in (1, 0):
        at = ptr - 1 + lead
        if at + k + 1 >= len(wtbl) or ptr < 1:
            continue
        rows = wtbl[ptr - 1:at + k + 2]
        if not all(_sc_plain_row(r) for r in rows):
            continue
        if lead and rows[0][1] != WAVE_NOTE_BASE:
            continue
        if not lead and not k:
            continue                    # nothing wrote the note before it
        if any(wtbl[at + j][0] != _wave_byte(program[j][1])
               for j in range(k + 2)):
            continue
        if k and wtbl[at + k - 1][1] != WAVE_NOTE_BASE:
            continue
        if wtbl[at + k][1] >= WAVE_NOTE_KEEP:
            continue
        if wtbl[at + k + 1][1] <= WAVE_NOTE_ABS:
            continue
        return at + k + 1
    return None


def slide_note_writes(wtbl: List[Tuple[int, int]], ptr: int) -> List[bool]:
    """Per call of the program at `ptr` (index 0 = its first row, the call
    after the note's init): True where the row sets a waveform AND writes a
    note, so the row's continuous command does not run. Ends at the first
    row that is neither (a delay, a command, a jump, the table's end): past
    it nothing is promised."""
    out: List[bool] = []
    for row in wtbl[ptr - 1:]:
        if not _sc_plain_row(row):
            break
        out.append(row[1] != WAVE_NOTE_KEEP)
    return out


def _sc_split(blob: bytes) -> dict:
    pos = HEADER_LEN
    song = {"head": bytes(blob[:pos]), "subtunes": blob[pos]}
    pos += 1
    tracks = []
    for _ in range(song["subtunes"] * 3):
        n = blob[pos]
        tracks.append(bytearray(blob[pos + 1:pos + n + 2]))
        pos += n + 2
    song["tracks"] = tracks
    count = blob[pos]
    pos += 1
    song["instr"] = [bytearray(blob[pos + _SC_RECORD_LEN * i:
                                    pos + _SC_RECORD_LEN * (i + 1)])
                     for i in range(count)]
    pos += _SC_RECORD_LEN * count
    tables = []
    for _ in range(4):
        n = blob[pos]
        tables.append([bytearray(blob[pos + 1:pos + 1 + n]),
                       bytearray(blob[pos + 1 + n:pos + 1 + 2 * n])])
        pos += 1 + 2 * n
    song["tables"] = tables
    patterns = []
    npat = blob[pos]
    pos += 1
    for _ in range(npat):
        rows = blob[pos]
        patterns.append(bytearray(blob[pos + 1:pos + 1 + rows * 4]))
        pos += 1 + rows * 4
    song["patterns"] = patterns
    if pos != len(blob):
        raise ValueError("layout read does not reach the end of the file")
    return song


def _sc_join(song: dict) -> bytes:
    out = bytearray(song["head"])
    out.append(song["subtunes"])
    for t in song["tracks"]:
        out.append(len(t) - 1)
        out += t
    out.append(len(song["instr"]))
    for rec in song["instr"]:
        out += rec
    for left, right in song["tables"]:
        out.append(len(left))
        out += left
        out += right
    out.append(len(song["patterns"]))
    for p in song["patterns"]:
        out.append(len(p) // 4)
        out += p
    return bytes(out)


def _sc_lapped(order: bytes) -> bytes:
    """`order` with its looped part played `_SC_LAPS` times, as one lap: the
    rows a voice plays after the restart are the same pattern rows under the
    tempo the first lap left."""
    order = bytes(order)
    end = order.index(_SC_ORDER_END) if _SC_ORDER_END in order else len(order)
    restart = order[end + 1] if end + 1 < len(order) else 0
    body = order[:end]
    tail = body[restart:] if restart < end else b""
    return body + tail * (_SC_LAPS - 1) + bytes([_SC_ORDER_END, 0])


def slide_lanes(blob: bytes) -> List[Tuple[list, Optional[List[int]]]]:
    """Every voice of every subtune as `(rows, starts)`: `rows[i]` is
    `(pattern, row, visit, transpose)` in play order, the looped part twice,
    and `starts[i]` the call that row's tick 0 runs on
    (`vibrato_phase.our_row_starts`, the three voices of a subtune together).
    `starts` is None for a subtune whose rows are not timed by its own
    `CMD_SETTEMPO` rows alone: one that still runs on the tempo the player
    starts with (`gplay.c:62-68`, or the startup record's, `gplay.c:220-221`,
    which is written after this pass) or on a funk tempo. Its notes are
    played, so they are walked, but nothing is promised about their calls."""
    from ..prev_class_firstwave import _layout
    from ..unison_vibrato import _rows
    from ..vibrato_phase import our_row_starts
    tracks, _instr_at, _wtbl, _tables_at, _patt_at, pats = _layout(blob)
    out: List[Tuple[list, List[int]]] = []
    for sub in range(len(tracks) // 3):
        orders = [_sc_lapped(bytes(tracks[3 * sub + v])) for v in range(3)]
        starts = our_row_starts(blob, orders, pats, _SC_DEFAULT_TEMPO)
        other = our_row_starts(blob, orders, pats, _SC_DEFAULT_TEMPO + 1)
        timed = (starts is not None and other is not None
                 and all([b - a for a, b in zip(x, x[1:])]
                         == [b - a for a, b in zip(y, y[1:])]
                         for x, y in zip(starts, other)))
        for v in range(3):
            rows = []
            visit = 0
            for _i, p, repeat, trans, rs in _rows(orders[v], pats, blob):
                for _play in range(repeat):
                    rows.extend((p, r, visit, trans)
                                for r in range(len(rs)))
                    visit += 1
            if timed and len(starts[v]) != len(rows) + 1:
                timed = False
            out.append((rows, starts[v] if timed else None))
        if not timed:
            out[-3:] = [(rows, None) for rows, _starts in out[-3:]]
    return out


def _sc_is_note(n: int) -> bool:
    return GT_FIRST_NOTE <= n <= GT_LAST_NOTE


def slide_plan(song: dict, walked: List[Tuple[list, List[int]]],
               sites: Dict[int, tuple]
               ) -> Dict[Tuple[int, int], Tuple[int, int]]:
    """`{(pattern, note row): (instrument, rows to the command's row)}` for
    every note the row command serves better than the whole-semitone entry.

    `sites` is `{instrument: (calls from the note's init call to the slide's
    entry, slide_note_writes of its program, the operand, the entry's
    semitone count)}`. The command's row is the row the entry's call falls
    in, at tick 1 or later, in most of the note's plays; it must be the
    note's own row or a rest row after it in the same pattern with a free
    command column, and no row from the note to it may re-point the
    wavetable or move the pitch. Then every play is read against that row:

    * the entry's call is in it, from tick 1: the frame is the player's;
    * the entry's call is a tick 0 (another voice's `CMD_SETTEMPO` made the
      note's row a call longer): no command runs and the frame sounds the
      note itself;
    * a later note of the pattern starts first: the entry never runs.

    In all three, every OTHER call of the command's row from tick 1 must run
    a program row that writes a note, or the note is left alone: the command
    would slide a frame that is not the slide's. Of the notes that pass, the
    command is written where it is the smaller error -- the plays' summed
    distance in log-frequency from `note - operand`, zero where the command
    lands and the whole slide where it falls on tick 0, against the semitone
    entry's distance in every play (the L1 reduction `_slide_semitones`
    takes its count by)."""
    from .skydive import GT_FREQ_TABLE
    pats = song["patterns"]
    plays: Dict[Tuple[int, int], list] = {}
    for rows, starts in walked:
        cur = 0
        for i, (p, r, visit, trans) in enumerate(rows):
            note, named, cmd, _data = pats[p][4 * r:4 * r + 4]
            if named:
                cur = named
            if not _sc_is_note(note) or cmd == CMD_TONEPORTA:
                continue
            plays.setdefault((p, r), []).append(
                (cur if starts is not None else None, rows, starts, i,
                 note - GT_FIRST_NOTE + trans))
    out: Dict[Tuple[int, int], Tuple[int, int]] = {}
    for (p, r), seen in plays.items():
        cur = seen[0][0]
        if cur not in sites or any(play[0] != cur for play in seen):
            continue        # a play under another record, or an untimed one
        lead, writes, operand, count = sites[cur]
        nrows = len(pats[p]) // 4

        def rest_rows(n: int) -> bool:
            """Rows r+1 .. r+n are this pattern's and start no note."""
            return all(r + x < nrows
                       and pats[p][4 * (r + x)] != _SC_END_PATTERN
                       and not _sc_is_note(pats[p][4 * (r + x)])
                       for x in range(1, n + 1))

        def entry(play) -> Tuple[int, int]:
            """(rows from the note to the row the entry's call is in, its
            tick), within this visit of the pattern; (-1, 0) past it."""
            _cur, rows, starts, i, _n = play
            at = starts[i] + lead
            m = i
            while m + 1 < len(rows) and starts[m + 1] <= at:
                m += 1
            if at >= starts[m + 1] or rows[m][:3] != (p, r + m - i,
                                                      rows[i][2]):
                return -1, 0
            return m - i, at - starts[m]

        votes: Dict[int, int] = {}
        for play in seen:
            dq, tick = entry(play)
            if dq >= 0 and tick >= 1 and rest_rows(dq):
                votes[dq] = votes.get(dq, 0) + 1
        if not votes:
            continue
        dq = min(votes, key=lambda d: (-votes[d], d))
        if (pats[p][4 * (r + dq) + 2]
                or any(pats[p][4 * (r + x) + 2] not in _SC_QUIET_COMMANDS
                       for x in range(dq))):
            continue
        by_command = by_count = 0.0
        ok = True
        for play in seen:
            _cur, rows, starts, i, n = play
            at = starts[i] + lead
            lands = False
            for call in range(starts[i + dq] + 1, starts[i + dq + 1]):
                j = call - starts[i] - 1
                if call == at:
                    lands = True
                elif not (0 <= j < len(writes) and writes[j]):
                    ok = False
            e_dq, e_tick = entry(play)
            reached = e_dq >= 0 and rest_rows(e_dq)
            if not lands and (e_dq < 0 or (reached and e_tick)):
                ok = False              # past the visit, or another row's tick
            if not ok:
                break
            if not reached:
                continue                # a later note starts first
            goal = GT_FREQ_TABLE[n] - operand if 0 <= n < 96 else 0
            if goal <= 0:
                ok = False
                break
            told = n + count if 0 <= n + count < 96 else n
            by_count += abs(math.log2(GT_FREQ_TABLE[told] / goal))
            if not lands:
                by_command += abs(math.log2(GT_FREQ_TABLE[n] / goal))
        if ok and by_command < by_count:
            out[(p, r)] = (cur, dq)
    return out


def _sc_settle(song: dict, walked: List[Tuple[list, List[int]]],
            chosen: Dict[Tuple[int, int], Tuple[int, int]],
            clone: Dict[int, int]) -> Dict[Tuple[int, int], int]:
    """The instrument bytes to write, `{(pattern, row): instrument}`, so that
    every chosen note plays its record's clone and every other note the
    record it played before -- `chosen` is pruned in place.

    A note row with no instrument byte plays what the voice carries
    (`gplay.c:913-914`), so a clone written on one row is inherited by the
    rows after it. An heir that is not chosen gets its own record written
    back where it inherits that one record in every play; where it does not,
    the row cannot be spelled and the candidate it inherits from is dropped,
    and the spelling starts again without it."""
    pats = song["patterns"]
    heirs: Dict[Tuple[int, int], set] = {}
    for rows, _starts in walked:
        cur = 0
        for p, r, _visit, _trans in rows:
            named = pats[p][4 * r + 1]
            if named:
                cur = named
            if _sc_is_note(pats[p][4 * r]):
                heirs.setdefault((p, r), set()).add(cur)
    while True:
        back: Dict[Tuple[int, int], int] = {}
        dropped = False
        moved = True
        while moved and not dropped:
            moved = False
            for rows, _starts in walked:
                cur = was = 0
                source: Optional[Tuple[int, int]] = None
                for p, r, _visit, _trans in rows:
                    key = (p, r)
                    named = pats[p][4 * r + 1]
                    if named:
                        was = named
                    if key in chosen:
                        cur, source = clone[chosen[key][0]], key
                    elif key in back:
                        cur, source = back[key], None
                    elif named:
                        cur, source = named, None
                    if (not _sc_is_note(pats[p][4 * r]) or cur == was
                            or key in chosen):
                        continue
                    if heirs[key] == {was}:
                        back[key] = was
                        cur, source = was, None
                        moved = True
                    else:
                        del chosen[source]
                        dropped = True
                        break
                if dropped:
                    break
        if not dropped:
            break
    written = {key: clone[k] for key, (k, _dq) in chosen.items()}
    written.update(back)
    return written


def write_slide_commands(blob: bytes, sid, det, multiplier: int = 1,
                         log=None) -> bytes:
    """`blob` with each wave-program slide a row command can carry written
    that way (module docstring), on the FINISHED song. Unchanged above `-S1`,
    where the slide's travel already has a call of its own
    (`wave_program._wave_program_travels`), and where nothing qualifies."""
    if (not SLIDE_COMMAND or multiplier != 1 or bytes(blob[:4]) != b"GTS5"
            or det.wave_program < 0 or not det.wave_program_gate):
        return bytes(blob)
    try:
        song = _sc_split(blob)
    except (ValueError, IndexError):
        return bytes(blob)
    data = sid.data
    wleft, wright = song["tables"][0]
    wtbl = list(zip(wleft, wright))
    jump = wave_program_has_jump(sid, det)
    found: Dict[int, tuple] = {}      # instrument -> (slide row, operand)
    for n, rec in enumerate(song["instr"], start=1):
        idx = drum_record_index(bytes(rec[_SC_NAME_AT:_SC_RECORD_LEN]))
        ptr = rec[_SC_WAVE_PTR]
        if idx is None or not 0 <= idx < det.instr_used or not ptr:
            continue
        base = det.instr_start + idx * det.instr_stride
        off = det.wave_program + idx * det.instr_stride
        if (max(base + 7, off + 1) >= len(data)
                or not data[base + 7] & det.wave_program_gate):
            continue
        at = sid.to_offset(data[off] | (data[off + 1] << 8))
        if at < 0:
            continue
        program = decode_wave_program(data, at, jump=jump)
        site = slide_site(program)
        if site is None:
            continue
        row = slide_table_site(wtbl, ptr, program, site)
        if row is not None:
            found[n] = (row, site[2])
    if not found:
        return bytes(blob)
    walked = slide_lanes(blob)
    sites = {}
    for n, (row, arg) in found.items():
        ptr = song["instr"][n - 1][_SC_WAVE_PTR]
        count = wtbl[row - 1][1]
        sites[n] = (row - ptr + 1, slide_note_writes(wtbl, ptr), arg,
                    count - 0x80 if count >= 0x60 else count)
    chosen = slide_plan(song, walked, sites)
    offered = len(chosen)
    # Room first, the most-played record first: a clone is a record and the
    # program's rows up to the slide plus a jump, a speed one row of the
    # speed table. `_SC_PROVISIONAL + k` stands for record k's clone until
    # the spelling (`_sc_settle`) says which clones a note still plays.
    plays: Dict[int, int] = {}
    for k, _dq in chosen.values():
        plays[k] = plays.get(k, 0) + 1
    sleft, sright = song["tables"][3]
    speeds = list(zip(sleft, sright))
    rows_room = GT_MAX_TABLELEN - len(wtbl)
    recs_room = GT_TEMPO_INSTRUMENT - 1 - len(song["instr"])
    fits: List[int] = []
    for k in sorted(plays, key=lambda k: (-plays[k], k)):
        row, arg = found[k]
        cost = row - song["instr"][k - 1][_SC_WAVE_PTR] + 2
        entry = (arg >> 8, arg & 0xFF)
        if (cost > rows_room or recs_room < 1
                or (entry not in speeds and len(speeds) >= GT_MAX_TABLELEN)):
            continue
        if entry not in speeds:
            speeds.append(entry)
        rows_room -= cost
        recs_room -= 1
        fits.append(k)
    for key in [key for key, (k, _dq) in chosen.items() if k not in fits]:
        del chosen[key]
    written = _sc_settle(song, walked, chosen,
                      {k: _SC_PROVISIONAL + k for k in fits})
    if not chosen:
        if log is not None:
            log(f"Slide command.........: no note written ({offered} "
                f"qualified, none could be spelled or fitted)")
        return bytes(blob)
    used = {k for k, _dq in chosen.values()}
    number: Dict[int, int] = {}
    rows_out: List[Tuple[int, int]] = []
    for k in [k for k in fits if k in used]:
        row, _arg = found[k]
        ptr = song["instr"][k - 1][_SC_WAVE_PTR]
        rec = bytearray(song["instr"][k - 1])
        rec[_SC_WAVE_PTR] = len(wtbl) + len(rows_out) + 1
        rows_out.extend(wtbl[ptr - 1:row - 1]
                        + [(wtbl[row - 1][0], WAVE_NOTE_KEEP),
                           (_SC_JUMP, row + 1)])
        song["instr"].append(rec)
        number[_SC_PROVISIONAL + k] = len(song["instr"])
    pats = song["patterns"]
    for (p, r), instrument in written.items():
        pats[p][4 * r + 1] = number.get(instrument, instrument)
    speeds = list(zip(sleft, sright))
    for (p, r), (k, dq) in chosen.items():
        entry = (found[k][1] >> 8, found[k][1] & 0xFF)
        if entry not in speeds:
            speeds.append(entry)
            sleft.append(entry[0])
            sright.append(entry[1])
        pats[p][4 * (r + dq) + 2] = _SC_PORTADOWN
        pats[p][4 * (r + dq) + 3] = speeds.index(entry) + 1
    wleft.extend(l for l, _r in rows_out)
    wright.extend(r for _l, r in rows_out)
    if log is not None:
        log(f"Slide command.........: {len(chosen)} pattern note(s) of "
            f"{len(number)} record(s) play the wave program's slide as the "
            f"player's own 16-bit step (`CMD_PORTADOWN` on the frame's row, "
            f"{len(rows_out)} wavetable row(s)); {offered - len(chosen)} "
            f"qualifying note(s) left on the whole-semitone entry")
    return _sc_join(song)

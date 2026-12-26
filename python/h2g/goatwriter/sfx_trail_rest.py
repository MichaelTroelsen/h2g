"""The bit-$80 drum's hits on a rest that no note follows in its pattern.

`sfx_rest_click` spells a rest of the drum record as a note on a click clone
only where the SAME pattern has a later note, and only in a pattern the sfx
voice alone plays. The player has neither limit: the sfx block reads the
record the voice holds, a rest does not change it, and the hit does not go
through the gate mask (`sfx_rest_click`'s docstring). So a voice that ends a
drum passage on a run of rest-only patterns keeps ticking for as long as the
rests last, where our `KEYOFF` masks every hit:

* I_Ball voice 3 ends each lap on pattern `$00` (one 32-row bit-6 rest,
  `5F FF`) eight times, a pattern voices 1 and 2 also play. The original
  raises the gate every 6 frames under ADSR `$0000` for all 768 frames
  (14144-14911 at 281 s, again at 584 s): 128 attacks a lap that we did not
  write, past the three minutes `FIDELITY.md` traces.
* Mega_Apocalypse voice 3, frame 5041: pattern rows 48-63 are a rest with no
  note after it; hits at 5043, 5049, ... 5079.

The repair is per orderlist entry, as `sfx_tick_voice`'s is: each such rest
of the sfx voice is spelt as a note on the click clone in a COPY of its
pattern, so the other voices keep the shared pattern untouched and the
orderlist keeps its length.

What is read off the player, and what bounds it:

* **testbit kind** (`det.rest_silence_kind`): the counter is zeroed by every
  pattern fetch, a rest included, so every rest row restarts the program;
* **envelope kind**: the counter keeps stepping across rests and only a note
  zeroes it. Restarting the program is the same lattice only where the row is
  a whole number of periods after the last note (`ENVELOPE_ROW_FRAMES`);
  elsewhere the row becomes a plain rest, which leaves the program running,
  once a click is open, and is left alone before one;
* the stretch must end on a note that is not a toneportamento; one that
  names no instrument is given the drum it inherited, or the clone would
  sound it;
* a rest with a later note in its own pattern is left to `sfx_rest_click`
  where that pass saw it (an sfx-only pattern), declines included.

Inert without `--sfx-drum` (the caller's gate); a conversion with no such rest
comes back unchanged, byte for byte.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .constants import (CMD_SETAD, CMD_SETSR, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_KEYOFF, GT_LAST_NOTE, GT_MAX_TABLELEN, GT_REST,
                        GT_WAVE_JUMP, TEMPO_DUTY_MAX_CLONE)
from .primitives import _sfx_note_byte
from .rest_park import CMD_SETWAVE, REST_SILENT_WAVE
from .sfx_rest_click import (ENVELOPE_FIRSTWAVE, ENVELOPE_HELD,
                             ENVELOPE_LEAD, ENVELOPE_PARK_WAVE,
                             ENVELOPE_ROW_FRAMES, INSTR_BYTES, _carries_hit,
                             _effect_byte, sfx_only_patterns,
                             sfx_rest_click_entries)
from .sfx_tick_voice import FALLBACK_NOTE, _rows

# gcommon.h MAX_PATT (`patterns.MAX_PATTERNS`; goatwriter does not import it).
_MAX_PATT = 208

# PSID titles this pass is held off. IK_plus's drum is two-stage (bit $04), so
# between hits the original holds waveform $00 (`$E38B` puts the record's $01
# back and the gate mask clears it) where the click program parks $08. Parking
# $00 matches those registers and aud still falls at -t 600 (.93071 ->
# .92854): a trade, not landed.
TRAIL_REST_HELD = frozenset({"IK+"})

def _lap_plays(track: List[int], patterns: List[List[int]]
               ) -> Tuple[List[Tuple[int, int, int]], int]:
    """([(entry index, pattern, transpose)], first lap's length) in play
    order: one lap with repeats honoured, then the lap from the restart
    position."""
    body: List[Tuple[int, int, int, int]] = []
    trans, repeat, restart = 0, 1, 0
    for ei, b in enumerate(track):
        if b == 0xFF:
            restart = track[ei + 1] if ei + 1 < len(track) else 0
            break
        if 0xE0 <= b < 0xFF:
            trans = b - 0xF0
            continue
        if 0xD0 <= b < 0xE0:
            repeat = b - 0xD0 + 1
            continue
        if b < len(patterns):
            body.append((ei, b, trans, repeat))
        repeat = 1
    out = [(ei, pn, t) for ei, pn, t, n in body for _ in range(n)]
    lap = len(out)
    out += [(ei, pn, t) for ei, pn, t, n in body if ei >= restart
            for _ in range(n)]
    return out, lap


def _entries(track: List[int]) -> List[Tuple[int, int]]:
    """(entry index, pattern) of every pattern entry of an orderlist."""
    end = track.index(0xFF) if 0xFF in track else len(track)
    return [(ei, b) for ei, b in enumerate(track[:end]) if b < 0xD0]


def trail_rest_rows(track: List[int], patterns: List[List[int]],
                    drums: set, envelope_kind: bool, sfx_only: set
                    ) -> Dict[int, Tuple[tuple, int]]:
    """{entry index: (((row, note byte or None, instrument), ...), drum)}
    for the rows to rewrite: a note byte spells a rest row as a click on
    `drum`, None turns it into a plain rest, and a row with an instrument
    (byte 0) is the note after a stretch, which names it again. An entry whose
    plays disagree keeps only those instrument rows.

    The naming is a row of the note's ENTRY, so every play of it takes it, the
    repeats that inherited it from the first one included (IK_plus voice 3's
    pattern $2E, played three times). Where a play of that row would inherit
    another instrument, nothing on the voice is rewritten."""
    plays, lap = _lap_plays(track, patterns)
    flat: List[Tuple[int, int, int, int]] = []   # play index, entry, row, trans
    for pi, (ei, pn, trans) in enumerate(plays):
        flat += [(pi, ei, r, trans) for r in range(_rows(patterns[pn]))]
    cells = [patterns[plays[pi][1]][4 * r:4 * r + 4]
             for pi, _ei, r, _t in flat]
    notes = [i for i, c in enumerate(cells)
             if GT_FIRST_NOTE <= c[0] <= GT_LAST_NOTE]
    per_play: List[list] = [[] for _ in plays]
    live: Optional[int] = None
    drum_of: List[Optional[int]] = [None] * len(plays)
    last: Optional[int] = None          # sounding pitch byte, transposed
    last_at = 0
    opened = False                      # a click is running across rests
    restore: Dict[int, int] = {}        # walk index of a note -> its drum
    inherits: Dict[Tuple[int, int], set] = {}   # (entry, row) -> live there
    nxt = 0                             # index into `notes`
    for i, ((pi, ei, r, trans), cell) in enumerate(zip(flat, cells)):
        note, ins, cmd = cell[0], cell[1], cell[2]
        if ins:
            live = ins
        inherits.setdefault((ei, r), set()).add(live)
        if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
            opened = False
            if cmd != CMD_TONEPORTA:
                last_at = i
            last = note + trans
            continue
        if note != GT_KEYOFF or ins or live not in drums:
            continue
        pn = plays[pi][1]
        if not opened:
            while nxt < len(notes) and notes[nxt] <= i:
                nxt += 1
            # Past the walk's last note the orderlist restarts again, so
            # what follows is the restart lap's first note.
            if nxt < len(notes):
                j = notes[nxt]
            else:
                j = next((k for k in notes if flat[k][0] >= lap), None)
                if j is None:
                    continue
            after = cells[j]
            if after[2] == CMD_TONEPORTA:
                continue
            if flat[j][0] == pi and pn in sfx_only:
                continue                # `sfx_rest_click`'s own rest
            if not after[1]:
                # The note inherits the drum across the stretch: it names
                # it, on every play of its own entry that reads the same.
                if j < i:
                    continue
                restore[j] = live
        if envelope_kind and (i - last_at) * ENVELOPE_ROW_FRAMES % 6:
            if opened:
                per_play[pi].append((r, None, 0))
            continue
        raw = None if last is None else last - trans
        if raw is None or not GT_FIRST_NOTE <= raw <= GT_LAST_NOTE:
            raw = FALLBACK_NOTE
        per_play[pi].append((r, raw, 0))
        drum_of[pi] = live
        opened = True
    # A continuation play that holds only plain rests carries no drum of its
    # own; it takes the entry's.
    found: Dict[int, list] = {}
    for pi, (ei, _pn, _t) in enumerate(plays):
        found.setdefault(ei, []).append((tuple(per_play[pi]), drum_of[pi]))
    again: Dict[int, set] = {}          # entry -> its instrument rows
    for j, drum in restore.items():
        _pi, ei, r, _t = flat[j]
        if inherits[(ei, r)] != {drum}:
            return {}
        again.setdefault(ei, set()).add((r, 0, drum))
    out: Dict[int, Tuple[tuple, int]] = {}
    for ei, got in found.items():
        rows = got[0][0]
        named = {d for _, d in got if d is not None}
        if not (len(named) <= 1 and all(g[0] == rows for g in got)):
            rows, named = (), set()
        rows = tuple(sorted((*rows, *again.get(ei, ())),
                            key=lambda row: row[0]))
        if rows:
            out[ei] = (rows, named.pop() if named else 0)
    return out


def respell(pat: List[int], rows: tuple, clone: int) -> List[int]:
    """A copy of `pat` with `rows` (`trail_rest_rows`) applied: a click note
    on `clone`, a plain rest, or the instrument column of the note after. A
    rewritten rest's own `SETAD/SETSR $00` and parked-wave commands go (the
    clone's `$0000` is that state)."""
    copy = list(pat)
    n = _rows(pat)
    for r, raw, ins in rows:
        if ins:
            copy[4 * r + 1] = ins
            continue
        if raw is None:
            copy[4 * r] = GT_REST
        else:
            copy[4 * r] = raw
            copy[4 * r + 1] = clone
        h = r + 1
        while h < n and copy[4 * h] == GT_REST and not copy[4 * h + 1]:
            h += 1
        for k in range(r, h):
            cmd, data = copy[4 * k + 2], copy[4 * k + 3]
            if ((cmd in (CMD_SETSR, CMD_SETAD) and data == 0)
                    or (cmd == CMD_SETWAVE and data == REST_SILENT_WAVE)):
                copy[4 * k + 2] = copy[4 * k + 3] = 0
    return copy


def sfx_trail_rest_plan(det, tracks: List[List[int]],
                        patterns: List[List[int]], out: bytearray,
                        instr_at: int, written: int,
                        wave_entries: List[Tuple[int, int]],
                        multiplier: int, clones: Dict[int, int], log=None):
    """(tracks, patterns, wave_entries, written): the sfx voice's trailing
    rests of a drum record spelt as clicks. `clones` is `sfx_rest_click_plan`'s
    {drum: click clone}, reused where it has one."""
    unplaced = (tracks, patterns, wave_entries, written)
    if not (det.effect_bit80 == "sfx" and det.sfx_pitch > 0
            and det.sfx_period > 0 and det.sfx_voice in (0, 1, 2)
            and det.rest_silence_kind in ("testbit", "envelope")
            and det.rest_silence_envelope):
        return unplaced
    envelope_kind = det.rest_silence_kind == "envelope"
    note = _sfx_note_byte(det.sfx_pitch)
    drums = set()
    for g in range(1, written + 1):
        eff = _effect_byte(out, instr_at, g)
        if (eff is not None and eff & 0x80 and _carries_hit(
                wave_entries,
                out[instr_at + 1 + (g - 1) * INSTR_BYTES + 2], note)):
            drums.add(g)
    if not drums:
        return unplaced
    sv = det.sfx_voice
    only = sfx_only_patterns(tracks, patterns, sv)
    plan = []
    for st in range(len(tracks) // 3):
        ti = 3 * st + sv
        for ei, (rows, drum) in trail_rest_rows(
                tracks[ti], patterns, drums, envelope_kind, only).items():
            plan.append((ti, ei, rows, drum))
    if not plan:
        return unplaced
    # A pattern every entry of which is rewritten is rewritten in its own
    # slot first, so no pattern is left that nothing plays.
    planned = {(ti, ei) for ti, ei, _rows_, _d in plan}
    kept = {pn for ti, track in enumerate(tracks)
            for ei, pn in _entries(track) if (ti, ei) not in planned}
    copies = {(tracks[ti][ei], rows, drum) for ti, ei, rows, drum in plan}
    freed = {pn for pn, _rows_, _d in copies} - kept
    # All or nothing, before anything is written: a stretch whose restoring
    # note had no room would sound the next note on the clone.
    if len(patterns) + len(copies) - len(freed) > _MAX_PATT:
        if log:
            log("Sfx trailing rest.......: no room for the pattern copies")
        return unplaced
    from .note_passes import clone_number_ceiling
    ceiling = min(TEMPO_DUTY_MAX_CLONE,
                  clone_number_ceiling(patterns, written))
    clone_of = dict(clones)
    new_drums = sorted({d for *_, d in plan if d} - set(clone_of))
    if new_drums:
        # The click pass's program is every clone's: a second copy would cost
        # six of the 255 rows for nothing.
        if clone_of:
            first = min(clone_of.values())
            begin = out[instr_at + 1 + (first - 1) * INSTR_BYTES + 2]
            program: list = []
        else:
            prog = (sfx_rest_click_entries(
                        det.sfx_pitch, det.sfx_period, multiplier,
                        ENVELOPE_PARK_WAVE, ENVELOPE_LEAD, ENVELOPE_HELD)
                    if envelope_kind else
                    sfx_rest_click_entries(det.sfx_pitch, det.sfx_period,
                                           multiplier))
            if prog is None:
                return unplaced
            left, right, loop = prog
            begin = len(wave_entries) + 1
            program = list(zip(left, right)) + [(GT_WAVE_JUMP, begin + loop)]
        if (len(wave_entries) + len(program) > GT_MAX_TABLELEN
                or written + len(new_drums) > ceiling):
            if log:
                log("Sfx trailing rest.......: no room for the click "
                    "program or its clone")
            return unplaced
        for g in new_drums:
            rec = bytearray(out[instr_at + 1 + (g - 1) * INSTR_BYTES:
                                instr_at + 1 + g * INSTR_BYTES])
            rec[0] = rec[1] = 0x00
            rec[2] = begin & 0xFF
            # Pulse runs on, as across the rest. The testbit kind's record
            # keeps its filter program: the fetch a rest is restarts it, and
            # each hit writes the drum's blip.
            rec[3] = 0x00
            if envelope_kind:
                rec[4] = 0x00
            rec[8] = ENVELOPE_FIRSTWAVE if envelope_kind else REST_SILENT_WAVE
            out += rec
            written += 1
            clone_of[g] = written
        out[instr_at] = written
        wave_entries = wave_entries + program
    new_patterns = list(patterns)
    new_tracks = [list(t) for t in tracks]
    made: Dict[tuple, int] = {}
    reused: set = set()
    placed = 0
    for ti, ei, rows, drum in plan:
        pn = tracks[ti][ei]
        clone = clone_of.get(drum, 0)
        key = (pn, rows, clone)
        if key not in made:
            if pn in freed and pn not in reused:
                reused.add(pn)
                made[key] = pn
                new_patterns[pn] = respell(patterns[pn], rows, clone)
            else:
                made[key] = len(new_patterns)
                new_patterns.append(respell(patterns[pn], rows, clone))
        new_tracks[ti][ei] = made[key]
        placed += sum(1 for _, raw, ins in rows if raw is not None and not ins)
    if log and placed:
        log(f"Sfx trailing rest.......: {placed} rest row(s) of a drum "
            f"record keep its hit where no note follows in the pattern")
    return new_tracks, new_patterns, wave_entries, written

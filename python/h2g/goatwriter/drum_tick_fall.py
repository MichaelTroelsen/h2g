"""The bit-$01 drum's fall behind a gate the play routine enters.

Bump_Set_Spike `$B34B`-`$B384`, the classic form of the block
`drum_note_fall` reads on a shadowed player:

    LDA effect / AND #$01 / BEQ out
    LDA freqhi,X / BEQ out              ; the fall stops at zero
    LDA remaining,X / BEQ out           ; and in the note's last row
    LDA dur,X / AND #$1F / SEC / SBC #$01 / CMP remaining,X
    BCC noise                           ; the note's first row
    LDA freqhi,X / DEC freqhi,X / STA $D401,Y

The store is of the byte BEFORE the decrement, so the first tick of the
note's second row writes the pitch it has, and each later one `$0100` less, up
to the row before the last: a note of `D + 1` rows of `T` ticks falls on ticks
`T + 1` .. `T * D - 1` of its own, `T * (D - 1) - 1` steps, and a note of two
rows not at all. The whole routine returns on the entered gate's call, so the
ticks are `vibrato_phase.entry_grid`'s.

The record's own program held one fall for every note: 17 steps of `$004C` a
call on Bump_Set_Spike, whose notes last two rows (562 of the 1122 voice 1
plays in ten minutes), four (551) and six (9). The two-row notes fell `$0214`
where the player's do not move, and the others slid where the player's step.

What is emitted, on the finished rows: the record's program ends on its last
row before the fall; `CMD_SETWAVEPTR` on a note's second row starts a loop of
the subtune's own grid, `$0100` a tick, and one on its last row, the call the
next step would be on, holds the pitch. Records whose program is then the same
share it (`vibrato_phase.share_programs`).

**The alternation of a held note** (`held_alternations`). A drum that also
alternates its pitch (bit $04, the nibble arpeggio) runs both blocks on the
same ticks, so the gated call that holds the noise a frame longer
(`drum_held`) holds the pitch with it. `drum_held` kept the pitch on the
record's own timeline: its programs wrote the noise out to the third frame and
turned the octave on the second. One of its programs is one residue of the
counter and the gate, so its frames are the player's own
(`arpeggio.nibble_gate_frames`), to the end of its longest note.
"""
import re
from collections import Counter
from typing import Dict, List, Optional, Set, Tuple

from .constants import (CMD_SETWAVEPTR, EFFECT_PER_FRAME, GT_FIRST_NOTE,
                        GT_KEYOFF, GT_LAST_NOTE, GT_MAX_TABLELEN,
                        GT_WAVE_FIRST_CMD, GT_WAVE_JUMP, GT_WAVE_LAST_DELAY,
                        GT_WAVE_NO_NOTE, WAVECMD_PORTADOWN,
                        WAVE_NOISE_GATEOFF)
from .primitives import _note_freq

_TF_WAVE = 2                             # a record's wavetable pointer
_TF_NAME = 9
# Bits another block writes the frequency on: the rise, the arpeggio, bit $10.
_TF_OTHERS = 0x16
# The fall's step, once a tick.
_TF_STEP = (0x01, 0x00)
_TF_BLOCK = re.compile(
    rb"\x29\x01\xf0.\xbd(..)\xf0.\xbd(..)\xf0.\xbd..\x29\x1f\x38\xe9\x01"
    rb"\xdd(..)\xac..\x90.\xbd(..)\xde(..)\x99\x01\xd4", re.DOTALL)


def tick_fall_block(sid) -> bool:
    """Whether the player's drum is the block of the module docstring."""
    m = _TF_BLOCK.search(sid.data)
    return (m is not None and m.group(1) == m.group(4) == m.group(5)
            and m.group(2) == m.group(3))


def tick_fall_loop(at, ticks: int, period: int, wave: int, late: int = 0
                   ) -> Optional[List[tuple]]:
    """The program a note's second row starts: its waveform, then a step on
    each tick from the row's second on. `at(j)` is the call tick `j` of the
    note falls on. The jump's target counts from the program's own first row.
    None where a tick has no room for its rows. `late`: the calls the program
    leaves what sounds, before the tick its row stands for (a pointer's first
    row runs on the row's own call, a note's on the one after)."""
    gaps = [at(ticks + 1 + i) - at(ticks + i) for i in range(period + 1)]
    if any(not 3 <= g <= GT_WAVE_LAST_DELAY + 2 for g in gaps):
        return None
    if late and gaps[0] == gaps[-1]:
        # The loop from its first wait, a row shorter.
        return ([(late - 1, GT_WAVE_NO_NOTE), (wave, GT_WAVE_NO_NOTE)]
                + [row for gap in gaps[:-1]
                   for row in ((gap - 2, GT_WAVE_NO_NOTE),
                               (WAVECMD_PORTADOWN, _TF_STEP))]
                + [(GT_WAVE_JUMP, 3)])
    rows = [(late - 1, GT_WAVE_NO_NOTE)] if late else []
    rows += [(wave, GT_WAVE_NO_NOTE), (gaps[0] - 2, GT_WAVE_NO_NOTE)]
    for gap in gaps[1:]:
        rows += [(WAVECMD_PORTADOWN, _TF_STEP), (gap - 2, GT_WAVE_NO_NOTE)]
    return rows + [(GT_WAVE_JUMP, 3 + bool(late))]


def rest_fall_rows(at, ticks: int) -> Optional[List[tuple]]:
    """The program a rest behind such a note starts, up to where it goes on
    as the fall's own (`tick_fall_loop` under `late`, from its waveform row).

    The rest runs the block as a note does, on the pitch the fall has left: the
    noise of its first row, `$0100` lower (the shadow stands one below what was
    written), then the fall from its second row's second tick on. It lets the
    call before the first tick go by, as the fall's program does."""
    before, noise = at(1), at(ticks) - at(1) - 3
    if not (0 <= before <= GT_WAVE_LAST_DELAY
            and 0 <= noise <= GT_WAVE_LAST_DELAY):
        return None
    return [(before, GT_WAVE_NO_NOTE), (WAVECMD_PORTADOWN, _TF_STEP),
            (WAVE_NOISE_GATEOFF, GT_WAVE_NO_NOTE), (noise, GT_WAVE_NO_NOTE)]


def _own_fall(wave: List[tuple], start: int) -> Optional[Tuple[int, int]]:
    """`(row, waveform)`: the first of the fall's rows in the straight program
    at 1-based row `start`, and the waveform in force on it."""
    at, held = start, None
    while 0 < at <= len(wave):
        left = wave[at - 1][0]
        if left == GT_WAVE_JUMP:
            return None
        if left >= GT_WAVE_FIRST_CMD:
            return ((at, held) if left == WAVECMD_PORTADOWN and held is not None
                    else None)
        if left > GT_WAVE_LAST_DELAY:
            held = left
        at += 1
    return None


def _no_fall(wave: List[tuple], start: int) -> Optional[Tuple[int, int]]:
    """`_own_fall` of a program the layout had no room to give one: the row it
    stops on, and the gate-shut waveform it stops in."""
    at, held = start, None
    while 0 < at <= len(wave):
        left, right = wave[at - 1]
        if left == GT_WAVE_JUMP:
            return ((at, held) if not right and held is not None
                    and not held & 1 else None)
        if left >= GT_WAVE_FIRST_CMD or right not in (0x00, GT_WAVE_NO_NOTE):
            return None
        if left > GT_WAVE_LAST_DELAY:
            held = left
        at += 1
    return None


def held_alternations(blob: bytes, sid, det, multiplier: int, log=None
                      ) -> bytes:
    """`blob` with the pitch of each `drum_held` program on the frames the
    player turns it on (module docstring)."""
    from ..patterns import GT_REST
    from . import held_stair as _held
    from .arpeggio import (GatePhase, nibble_arp_counter_test,
                           nibble_gate_frames, nibble_gate_note_residues,
                           nibble_gate_start)
    from .drum_pre_onset import drum_record_index
    from .pulse_resync import _rs_read
    from .tempo import outer_gate_skip
    if not getattr(det, "drum_held", False):
        return blob                     # its pointers are another pass's
    song, per = _rs_read(blob), det.arp_nibble_period
    gate, start = outer_gate_skip(sid), nibble_gate_start(sid)
    test = nibble_arp_counter_test(sid, per) if per is not None else None
    if song is None or not gate or start is None or test is None:
        return blob
    residues = nibble_gate_note_residues(
        sid, det, [list(t) for t in song.tracks], song.patterns, gate)
    if not residues:
        return blob
    wave = song.tables[0]
    # {program: what its notes ask: (interval nibble, residue)}, and its
    # longest note in rows. A program on a row with no residue is left.
    wants: Dict[int, Set[Optional[tuple]]] = {}
    longest: Dict[int, int] = {}
    played: Set[Tuple[int, int]] = set()
    for (ti, pos, _play), res in residues.items():
        body = song.patterns[song.tracks[ti][pos]]
        live = 0
        for r in range(len(body) // 4):
            note, k, cmd, ptr = body[4 * r:4 * r + 4]
            live = k or live
            if not GT_FIRST_NOTE <= note <= GT_LAST_NOTE or cmd != CMD_SETWAVEPTR:
                continue
            played.add((song.tracks[ti][pos], r))
            index = (drum_record_index(bytes(song.records[live - 1][_TF_NAME:]))
                     if 0 < live <= len(song.records) else None)
            at = (det.instr_start + index * det.instr_stride + 7
                  if index is not None and index >= 0 else len(sid.data))
            fx = sid.data[at] if at < len(sid.data) else 0
            q = r + 1
            while q < len(body) // 4 and body[4 * q] == GT_REST:
                q += 1
            longest[ptr] = max(longest.get(ptr, 0), q - r)
            got = res.get(r)
            wants.setdefault(ptr, set()).add(
                (fx >> 4, got.residue)
                if isinstance(got, GatePhase) and fx & 0x07 == 0x05 else None)
    for p, body in enumerate(song.patterns):
        for r in range(len(body) // 4):
            if body[4 * r + 2] == CMD_SETWAVEPTR and (p, r) not in played:
                wants.setdefault(body[4 * r + 3], set()).add(None)
    clock = _row_calls(sid, det, multiplier)
    if clock is None:
        return blob
    laid: Dict[int, int] = {}
    for ptr, asks in sorted(wants.items()):
        ask = next(iter(asks))
        got = _held.unwind(wave, ptr)
        if len(asks) != 1 or ask is None or got is None:
            continue
        rows, back = got
        end = longest[ptr] * clock
        said = _held._said(rows, back, end, end)
        steps = {right for _left, right in said.values()} - {
            0x00, GT_WAVE_NO_NOTE}
        if len(steps) != 1 or 0 not in said or any(
                left >= GT_WAVE_FIRST_CMD for left, _r in said.values()):
            continue
        interval = steps.pop()
        ups = nibble_gate_frames(ask[1], per.half(ask[0]), test[1],
                                 test[0] + start, gate, end // multiplier)
        turns = {0: 0x00}
        for f, up in enumerate(ups, 1):
            now = interval if up else 0x00
            if now != turns[max(turns)] and f * multiplier < end:
                turns[f * multiplier] = now
        waves: Dict[int, int] = {}
        for t in sorted(said):
            if said[t][0] > GT_WAVE_LAST_DELAY and (
                    not waves or waves[max(waves)] != said[t][0]):
                waves[t] = said[t][0]
        events = {t: (waves[max(w for w in waves if w <= t)],
                      turns.get(t, GT_WAVE_NO_NOTE))
                  for t in set(waves) | set(turns)}
        try:
            rows = _held.lay_out(events, max(events) + 1)
        except _held.NoRoom:
            continue
        laid[ptr] = len(wave) + 1
        wave.extend(rows + [(GT_WAVE_JUMP, 0)])
    if not laid or len(wave) > GT_MAX_TABLELEN:
        return blob
    for body in song.patterns:
        for r in range(len(body) // 4):
            if body[4 * r + 2] == CMD_SETWAVEPTR:
                body[4 * r + 3] = laid.get(body[4 * r + 3], body[4 * r + 3])
    if log:
        log(f"Drum tick fall..........: {len(laid)} held program(s) turn their "
            "pitch on the player's own frames")
    return song.blob()


def _row_calls(sid, det, multiplier: int) -> Optional[int]:
    """The calls of a row of the subtune the header starts."""
    from .tempo import find_song_speeds
    speeds = find_song_speeds(sid, det)
    row = speeds.exact_row(0) if speeds is not None else None
    if row is None or (row * multiplier).denominator != 1:
        return None
    return int(row * multiplier)


def drum_tick_falls(blob: bytes, sid, det, multiplier: int, log=None) -> bytes:
    """`blob` with every note of such a drum falling for its own length, in
    every subtune, and each held note's pitch turning on the player's
    frames."""
    from ..vibrato_phase import share_programs
    if det.arp_gate_lattice:
        blob = share_programs(blob, getattr(det, "drums_own", False))
    out = _tick_falls(blob, sid, det, multiplier, log)
    room = share_programs(out, getattr(det, "drums_own", False))
    built = held_alternations(room, sid, det, multiplier, log)
    return out if built == room else share_programs(
        built, getattr(det, "drums_own", False))


def _tick_falls(blob: bytes, sid, det, multiplier: int, log=None) -> bytes:
    from .. import unison_vibrato as _uv
    from ..instrument_drop import _layout
    from ..vibrato_phase import _entry_clock, entry_grid
    from .drum_note_fall import _rows_reached
    from .drum_pre_onset import drum_record_index
    from .pulse_resync import _rs_read
    if not det.effect_drum or not tick_fall_block(sid):
        return blob
    song = _rs_read(blob)
    if song is None:
        return blob
    wave, speed = song.tables[0], song.tables[3]
    drums: Dict[int, Tuple[int, int]] = {}      # record -> `_own_fall`
    for k, rec in enumerate(song.records, 1):
        name = bytes(rec[_TF_NAME:])
        index = drum_record_index(name)
        if index is None or index < 0 or _uv._vibrato_byte(name):
            continue
        at = det.instr_start + index * det.instr_stride + 7
        if (at >= len(sid.data) or not sid.data[at] & EFFECT_PER_FRAME
                or sid.data[at] & _TF_OTHERS):
            continue
        fall = _own_fall(wave, rec[_TF_WAVE])
        if fall is None and det.arp_gate_lattice:
            fall = _no_fall(wave, rec[_TF_WAVE])
        if fall is not None:
            drums[k] = fall
    pointed = {body[r + 3] for body in song.patterns
               for r in range(0, len(body), 4) if body[r + 2] == CMD_SETWAVEPTR}
    entered = {rec[_TF_WAVE] for rec in song.records}
    for k, (at, _held) in list(drums.items()):
        if any(q in entered | pointed for q in _rows_reached(wave, at)):
            del drums[k]
    if not drums:
        return blob

    pats = _layout(blob)[3]
    # {(pattern, row): what each play of it asks for}; None is no pointer.
    asks: Dict[Tuple[int, int], Set[Optional[tuple]]] = {}
    lost: Counter = Counter()
    for sub in range(len(song.tracks) // 3):
        lanes = [[(p, rows) for _i, p, repeat, _t, rows
                  in _uv._rows(song.tracks[3 * sub + v], pats, blob)
                  for _ in range(repeat)] for v in range(3)]
        trans = [[t for _i, _p, repeat, t, _r
                  in _uv._rows(song.tracks[3 * sub + v], pats, blob)
                  for _ in range(repeat)] for v in range(3)]
        clock = _entry_clock(sid, sub)
        grid = entry_grid(clock, multiplier) if clock is not None else None
        for lane, moved in zip(lanes, trans):
            live = 0
            fallen = None               # of the note a rest follows
            for n, (p, rows) in enumerate(lane):
                fetch = [r for r, row in enumerate(rows)
                         if GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE
                         or row[0] == GT_KEYOFF] + [len(rows)]
                for r, row in enumerate(rows):
                    live = row[1] or live
                    if r not in fetch:
                        continue
                    rest = row[0] == GT_KEYOFF and det.arp_gate_lattice
                    if live not in drums or row[0] == GT_KEYOFF and (
                            not rest or fallen is None):
                        fallen = None
                        continue
                    if grid is None:
                        return blob
                    end = fetch[fetch.index(r) + 1]
                    after = lane[n + 1][1] if n + 1 < len(lane) else rows
                    last = end - r - 1          # the row the fall ends on
                    steps = clock.frames * (last - 1) - 1
                    if rest:
                        # The pitch the fall is on, not the row's.
                        pitch, down = fallen
                        fallen = None
                        steps += 2
                        if (steps > 2 and not lane_ends(rows, end, lane, n)
                                and down + steps <= pitch >> 8):
                            for q, want in ((0, (grid, clock.frames,
                                                 drums[live][1], "rest")),
                                            (last, (drums[live][1],))):
                                asks.setdefault((p, r + q), set()).add(want)
                        continue
                    fallen = (_note_freq(row[0] - GT_FIRST_NOTE + moved[n]),
                              max(0, steps))
                    if steps <= 0:
                        mine: Dict[int, Optional[tuple]] = {}
                    elif (end == len(rows) and after and not (
                            GT_FIRST_NOTE <= after[0][0] <= GT_LAST_NOTE
                            or after[0][0] == GT_KEYOFF)
                            or steps > _note_freq(row[0] - GT_FIRST_NOTE
                                                  + moved[n]) >> 8):
                        lost["length not read"] += 1
                        mine = {}
                    else:
                        held = drums[live][1]
                        mine = {1: (grid, clock.frames, held), last: (held,)}
                    for q in range(1, end - r):
                        asks.setdefault((p, r + q), set()).add(mine.get(q))
    give = {}
    for (p, r), wants in asks.items():
        want = next(iter(wants))
        if len(wants) > 1:
            lost["plays differ"] += 1
        elif want is not None:
            give[(p, r)] = want
    # A fall whose end has no pointer would run on; one whose start has none
    # needs no end.
    for p, r in sorted(give):
        if song.patterns[p][4 * r + 2]:
            lost["column in use"] += 1
            give[(p, r)] = None
    out: Dict[Tuple[int, int], tuple] = {}
    for p, r in sorted(give):
        if give[(p, r)] is None or len(give[(p, r)]) == 1:
            continue
        end = next((q for q in range(r + 1, len(song.patterns[p]) // 4)
                    if (p, q) in give), None)
        if end is not None and give[(p, end)] and len(give[(p, end)]) == 1:
            out[(p, r)], out[(p, end)] = give[(p, r)], give[(p, end)]
    if not out:
        return blob

    for k, (at, _held) in drums.items():
        wave[at - 1] = (GT_WAVE_JUMP, 0)
    if _TF_STEP not in speed:
        if len(speed) >= GT_MAX_TABLELEN:
            return blob
        speed.append(_TF_STEP)
    step = speed.index(_TF_STEP) + 1
    laid: Dict[tuple, int] = {}
    # The programs go where the falls' own rows were, then onto the end.
    free = sorted({q for at, _held in drums.values()
                   for q in range(at + 1, len(wave) + 1)
                   if q in _dead_from(wave, at)})
    asked = set(out.values()) | {w[:3] for w in out.values() if len(w) == 4}
    for want in sorted(asked, key=lambda w: (-(len(w) % 4), repr(w))):
        if len(want) == 4:
            rows = rest_fall_rows(want[0].at, want[1])
            if rows is None:
                return blob
            # Into the fall's program, on its waveform.
            rows.append((GT_WAVE_JUMP, laid[want[:3]] + 1))
            wave.extend((left, step if right == _TF_STEP else right)
                        for left, right in rows)
            laid[want] = len(wave) - len(rows) + 1
            continue
        if len(want) == 1 and det.arp_gate_lattice:
            laid[want] = 0          # the program stops: what sounds is held
            continue
        if len(want) == 1:
            rows = [(want[0], GT_WAVE_NO_NOTE), (GT_WAVE_JUMP, 0)]
        else:
            grid, ticks, held = want
            rows = tick_fall_loop(grid.at, ticks, grid.period, held,
                                  int(det.arp_gate_lattice))
            if rows is None:
                return blob
        base = _run_of(free, len(rows))
        if base is None:
            base = len(wave)
            wave.extend([(GT_WAVE_JUMP, 0)] * len(rows))
        free = [q for q in free if not base < q <= base + len(rows)]
        for i, (left, right) in enumerate(rows):
            wave[base + i] = (left, step if right == _TF_STEP
                              else base + right
                              if left == GT_WAVE_JUMP and right else right)
        laid[want] = base + 1
    if len(wave) > GT_MAX_TABLELEN:
        return blob
    for (p, r), want in out.items():
        song.patterns[p][4 * r + 2:4 * r + 4] = [CMD_SETWAVEPTR, laid[want]]
    if log:
        log(f"Drum tick fall..........: {len(out) // 2} fall(s) of $0100 a tick "
            f"on {len(laid)} program(s), each to its note's last row; "
            f"wavetable {len(wave)}/{GT_MAX_TABLELEN} rows"
            + "".join(f"; {why}: {n}" for why, n in sorted(lost.items())))
    return song.blob()


def lane_ends(rows, end: int, lane, n: int) -> bool:
    """Whether the length of the event ending at row `end` of entry `n` is not
    read: it runs to the pattern's end and the next one opens on no event."""
    after = lane[n + 1][1] if n + 1 < len(lane) else rows
    return bool(end == len(rows) and after and not (
        GT_FIRST_NOTE <= after[0][0] <= GT_LAST_NOTE
        or after[0][0] == GT_KEYOFF))


def _dead_from(wave: List[tuple], at: int) -> Set[int]:
    """The rows of the straight program behind row `at`, its stop included."""
    out: Set[int] = set()
    q = at + 1
    while q <= len(wave) and wave[q - 1][0] == WAVECMD_PORTADOWN:
        out.add(q)
        q += 1
    if q <= len(wave) and wave[q - 1] == (GT_WAVE_JUMP, 0):
        out.add(q)
    return out


def _run_of(free: List[int], count: int) -> Optional[int]:
    """The 0-based start of the first `count` consecutive free rows."""
    for q in free:
        if all(q + i in free for i in range(count)):
            return q - 1
    return None

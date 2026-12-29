"""The bit-$01 drum's fall for as long as each note has it.

The block of `detect.DRUM_SHADOW_DEC_SHAPE` (Deep_Strike `$C2E1`-`$C309`) runs
every frame but a fetch:

    LDA effect / AND #$01 / BEQ out
    LDA freqhi,X / BEQ out              ; the fall stops at zero
    LDA remaining,X / BEQ out           ; and in the note's last row
    LDA dur,X / AND #$1F / SEC / SBC #$01 / CMP remaining,X
    BCC noise                           ; the note's first row
    DEC freqhi,X / LDA #$FE / STA mask,X

so a note of `L` rows falls `$0100` a frame, gate shut, from the first frame of
its second row to the last before its last row, and then holds. Its outer gate
(`DEC outer / BPL / LDA #skip / STA outer / JMP effects`) keeps the ROW clock
back one call in `skip + 1` and none of the effects, so the fall is a whole
`$0100` on every frame. A wavetable is per record and said neither: one length
for every note (Deep_Strike's record 8 plays 4 rows, a fall of 5 or 6 frames,
and 8, one of 16; it fell 4 frames for both), at three quarters of the rate
(`_drum_speed`, whose divisor is that of a gate the play routine returns at),
and a record that alternates its waveform (bit $02) did not fall at all.

What is emitted, on the finished rows: `CMD_SETWAVEPTR` on the note's second
row into a loop of one frame a turn (two where the waveform alternates, entered
at the half the player's frame counter is on), and on its last row a second one
into the same waveform held. Where the high byte reaches zero first, the
pointer that ends the fall sits on the last row that starts before it does and
the program behind it falls the frames that are left. The frames are the
player's own row clock's (`vibrato_phase.row_frames`). Where our rows keep to
one tempo instead (no `row_schedule`; W_A_R's of 9 calls beside the player's 2
and 3 frames) the last one starts off its frame, so the pointer on the second
row falls the note's whole count and holds; the longest counts keep the two
pointers where the wavetable has no room for them.

A row's tick 0, on which the pointer's first row already runs, is the second
call of its frame at the packed song's default phase (`call_phase.
default_onset_position`, less `ONSET_CALL`), so a frame's waveform and step are
the program's first two calls and are both in the register when it ends.
"""
from typing import Dict, List, NamedTuple, Optional, Tuple

from .constants import (CMD_SETWAVEPTR, EFFECT_PER_FRAME, GT_FIRST_NOTE,
                        GT_KEYOFF, GT_LAST_NOTE, GT_MAX_TABLELEN,
                        GT_WAVE_FIRST_CMD, GT_WAVE_JUMP, GT_WAVE_LAST_DELAY,
                        WAVECMD_PORTADOWN)
from .primitives import _note_freq

_NF_WAVE = 2                             # a record's wavetable pointer
_NF_NAME = 9
_NF_KEEP = 0x80                          # a right side that leaves the pitch
_NF_ALTERNATES = 0x02
# The fall's step, once a frame.
_NF_STEP = (0x01, 0x00)
# A wave row, the step and the call that closes the frame.
FALL_MIN_CALLS = 3


class _FallDrum(NamedTuple):
    """A drum record: the waveform its gate-shut frames write on the player's
    odd and even frames of a note."""
    odd: int
    even: int


def _drum_of(sid, det, name: bytes) -> Optional[_FallDrum]:
    """The drum record a generated instrument name stands for, or None where
    another block writes the frequency too, or the waveform is not read."""
    from ..unison_vibrato import _vibrato_byte
    from .drum_pre_onset import drum_record_index
    index = drum_record_index(name)
    if index is None or index < 0 or det.wave_alternate is None:
        return None
    at = det.instr_start + index * det.instr_stride
    alt = det.wave_alternate + index * det.instr_stride
    if max(at + 7, alt) >= len(sid.data) or _vibrato_byte(name):
        return None
    if sid.data[at + 7] & 0xDF != EFFECT_PER_FRAME | _NF_ALTERNATES:
        return None
    own, other = sid.data[at + 2] & 0xFE, sid.data[alt] & 0xFE
    if min(own, other) <= GT_WAVE_LAST_DELAY:
        return None
    return _FallDrum(own, other)


def _frame_rows(wave: int, calls: int, falls: bool = True) -> List[tuple]:
    """One frame of `calls` calls from its second on: the waveform, the step
    where it falls, and nothing for the rest of them."""
    rows: List[tuple] = [(wave, _NF_KEEP)]
    if falls:
        rows.append((WAVECMD_PORTADOWN, _NF_STEP))
    return rows + [(calls - len(rows) - 1, _NF_KEEP)]


def fall_loop(drum: _FallDrum, calls: int) -> List[tuple]:
    """The falling loop, the odd frame first; a jump's target counts from the
    program's own first row."""
    rows = _frame_rows(drum.odd, calls)
    if drum.even != drum.odd:
        rows = rows + _frame_rows(drum.even, calls)
    return rows + [(GT_WAVE_JUMP, 1)]


def held_drum_loop(drum: _FallDrum, calls: int) -> List[tuple]:
    """The same waveform with no fall."""
    if drum.even == drum.odd:
        return [(drum.odd, _NF_KEEP), (GT_WAVE_JUMP, 0)]
    return (_frame_rows(drum.odd, calls, False)
            + _frame_rows(drum.even, calls, False) + [(GT_WAVE_JUMP, 1)])


def _rows_reached(wave: List[tuple], at: int) -> set:
    """The rows a program entered at the 1-based row `at` runs."""
    seen = set()
    while 0 < at <= len(wave) and at not in seen:
        seen.add(at)
        left, right = wave[at - 1]
        at = right if left == GT_WAVE_JUMP else at + 1
    return seen


class _FallAsk(NamedTuple):
    """A pointer a row is due: `left` frames of the fall from it (None: until
    the next pointer), the first of them on an `odd` frame of the note."""
    drum: _FallDrum
    left: Optional[int]
    odd: bool


def note_asks(drum: _FallDrum, starts: List[int], pitch: int,
              sooner: int = 0, whole: int = 0
              ) -> Dict[int, _FallAsk]:
    """{row of the note: the program it is due}. `starts` are the frames its
    rows start on, counted from the note's own; the pointer that ends the fall
    stands `sooner` rows ahead of the last it can. A fall of up
    to `whole` frames has the one pointer."""
    if len(starts) < 3:
        return {}

    def ask(row: int, left: Optional[int]) -> _FallAsk:
        odd = drum.odd == drum.even or bool(starts[row] & 1)
        return _FallAsk(drum, left, odd)

    falls = min(starts[-1] - starts[1], _note_freq(pitch) >> 8)
    if falls <= whole:
        return {1: ask(1, falls)}
    end = max(r for r in range(1, len(starts))
              if starts[r] - starts[1] <= falls) - sooner
    out = {end: ask(end, falls - (starts[end] - starts[1]))}
    if end > 1:
        out[1] = ask(1, None)
    return out


def drum_note_falls(blob: bytes, sid, det, multiplier: int,
                    scheduled: bool, log=None, whole: int = 0x100) -> bytes:
    """`blob` with every such note of the subtune the header starts falling
    for its own length. `scheduled`: whether `row_schedule` will put our rows
    on the player's frames; without it a fall of up to `whole` frames is one
    program."""
    from .. import unison_vibrato as _uv
    from ..instrument_drop import _layout
    from ..patterns import MAX_PATTERNS
    from ..vibrato_hold import effective_gate_skip
    from ..vibrato_phase import (_clock_cells, read_subtune, row_frames,
                                 share_programs, unroll_repeats)
    from . import tempo as _gw_tempo
    from .pulse_resync import _rs_read
    if effective_gate_skip(sid):
        from .drum_tick_fall import drum_tick_falls
        return drum_tick_falls(blob, sid, det, multiplier, log)
    if (multiplier < FALL_MIN_CALLS or not det.effect_drum
            or not det.drum_shadow_dec or bytes(blob[:4]) != b"GTS5"
            or effective_gate_skip(sid)):
        return blob
    read = read_subtune(blob, sid)
    clock = _clock_cells(sid, read[0]) if read is not None else None
    speeds = _gw_tempo.find_song_speeds(sid, det)
    if (clock is None or speeds is None
            or speeds.frames_for(read[1]) != clock[2]):
        return blob
    drums: Dict[int, _FallDrum] = {}
    song = _rs_read(blob)
    if song is None:
        return blob
    for k, rec in enumerate(song.records, 1):
        drum = _drum_of(sid, det, bytes(rec[_NF_NAME:]))
        if drum is not None and rec[_NF_WAVE]:
            drums[k] = drum
    if not drums:
        return blob

    lost = {"runs off its pattern": 0, "column in use": 0}
    cut: Dict[int, int] = {}            # instrument -> latest second row
    short = set()

    def planned(song, data) -> Tuple[Dict[tuple, Dict[int, dict]], int]:
        """{(track, entry): {play: {row: ask}}} and the notes in it."""
        pats = _layout(data)[3]
        out: Dict[tuple, Dict[int, dict]] = {}
        notes = 0
        lost.update(dict.fromkeys(lost, 0))
        cut.clear()
        short.clear()
        # {row of the subtune: the voices whose command column is taken}, and
        # the falls that end there.
        taken: Dict[int, set] = {}
        ends: Dict[int, List[tuple]] = {}
        for v in range(3):
            ti = 3 * read[1] + v
            lane = [(i, play, trans, rows) for i, _p, repeat, trans, rows
                    in _uv._rows(song.tracks[ti], pats, data)
                    for play in range(repeat)]
            frames = row_frames(clock, sum(len(x[3]) for x in lane))
            now, live = 0, 0
            for n, (i, play, trans, rows) in enumerate(lane):
                asks = out.setdefault((ti, i), {}).setdefault(play, {})
                fetch = [r for r, row in enumerate(rows)
                         if GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE
                         or row[0] == GT_KEYOFF] + [len(rows)]
                spelled = {r for r, row in enumerate(rows) if row[2]}
                for r in spelled:
                    taken.setdefault(now + r, set()).add(v)
                for r, row in enumerate(rows):
                    live = row[1] or live
                    if (live not in drums or r not in fetch
                            or row[0] == GT_KEYOFF):
                        continue
                    end = fetch[fetch.index(r) + 1]
                    after = (lane[n + 1][3] if n + 1 < len(lane) else rows)
                    if (end == len(rows) and after and not (
                            GT_FIRST_NOTE <= after[0][0] <= GT_LAST_NOTE
                            or after[0][0] == GT_KEYOFF)):
                        lost["runs off its pattern"] += 1
                        short.add(live)
                        continue
                    starts = [frames[now + q] - frames[now + r]
                              for q in range(r, end)]
                    mine = note_asks(drums[live], starts,
                                     row[0] - GT_FIRST_NOTE + trans,
                                     whole=0 if scheduled else whole)
                    if any(r + q in spelled for q in mine):
                        lost["column in use"] += 1
                        short.add(live)
                        continue
                    if not mine:
                        short.add(live)
                        continue
                    cut[live] = max(cut.get(live, 0), starts[1])
                    asks.update({r + q: a for q, a in mine.items()})
                    for q in mine:
                        taken.setdefault(now + r + q, set()).add(v)
                    if scheduled:
                        ends.setdefault(now + r + max(mine), []).append(
                            (v, asks, r, max(mine), drums[live], starts,
                             row[0] - GT_FIRST_NOTE + trans, spelled))
                    notes += 1
                now += len(rows)
        # A row all three voices speak on has no column for the tempo the row
        # clock may be due there (`row_schedule`), so one fall's end moves up.
        for at in sorted(ends):
            for v, asks, r, end, drum, starts, pitch, spelled in ends[at]:
                if (len(taken[at]) == 3 and end > 2
                        and len(taken.get(at - 1, ())) < 2
                        and r + end - 1 not in spelled):
                    del asks[r + end]
                    asks.update({r + q: a for q, a in note_asks(
                        drum, starts, pitch, 1).items()})
                    taken[at].discard(v)
                    taken.setdefault(at - 1, set()).add(v)
        return out, notes

    plan, notes = planned(song, blob)
    if any(len({tuple(sorted(a.items())) for a in plays.values()}) > 1
           for plays in plan.values()):
        blob = unroll_repeats(blob, read[1])
        song = _rs_read(blob)
        plan, notes = planned(song, blob)
    # An entry whose plays still differ keeps the first's.
    plan = {at: plays[0] for at, plays in plan.items() if plays.get(0)}
    if not plan:
        return blob

    wave, speed = song.tables[0], song.tables[3]
    # A record none of whose notes needs what stands behind its first row's
    # noise gives those rows up (`share_programs` collects them).
    for k, frames_in in cut.items():
        start = song.records[k - 1][_NF_WAVE]
        others = [rec[_NF_WAVE] for q, rec in enumerate(song.records, 1)
                  if q != k] + [
            body[r + 3] for body in song.patterns
            for r in range(0, len(body), 4) if body[r + 2] == CMD_SETWAVEPTR]
        mine = _rows_reached(wave, start)
        if any(mine & _rows_reached(wave, other) for other in others):
            continue
        at, calls = start, 0
        while at <= len(wave):
            left = wave[at - 1][0]
            if left == GT_WAVE_JUMP or (
                    calls >= frames_in * multiplier
                    and (k not in short or left >= GT_WAVE_FIRST_CMD)):
                break
            calls += left + 1 if left <= GT_WAVE_LAST_DELAY else 1
            at += 1
        if at <= len(wave) and wave[at - 1][0] != GT_WAVE_JUMP:
            wave[at - 1] = (GT_WAVE_JUMP, 0)
    song = _rs_read(share_programs(song.blob(),
                                   getattr(det, "drums_own", False)))
    wave, speed = song.tables[0], song.tables[3]
    if _NF_STEP not in speed:
        if len(speed) >= GT_MAX_TABLELEN:
            return blob
        speed.append(_NF_STEP)
    step = speed.index(_NF_STEP) + 1
    laid: Dict[tuple, int] = {}

    def lay(rows: List[tuple]) -> int:
        key = tuple(rows)
        if key not in laid:
            base = len(wave)
            laid[key] = base + 1
            wave.extend((left, step if right == _NF_STEP else base + right
                         if left == GT_WAVE_JUMP and 0 < right < 256 else right)
                        for left, right in rows)
        return laid[key]

    def program(ask: _FallAsk) -> int:
        """The row `ask`'s program starts on."""
        drum, left, odd = ask
        if left is None:
            half = len(_frame_rows(drum.odd, multiplier))
            return lay(fall_loop(drum, multiplier)) + (0 if odd else half)
        if (ask, "falls") in laid:
            return laid[(ask, "falls")]
        if not left:
            half = len(_frame_rows(drum.odd, multiplier, False))
            return lay(held_drum_loop(drum, multiplier)) + (0 if odd else half)
        # One frame after another, into the held program: the shorter falls'
        # programs are the longer's last frames.
        held = program(_FallAsk(drum, 0, drum.odd == drum.even
                                or odd == (left % 2 == 0)))
        first = None
        while left:
            key = (_FallAsk(drum, left, odd), "falls")
            if key in laid:
                wave.append((GT_WAVE_JUMP, laid[key]))
                break
            laid[key] = len(wave) + 1
            first = first or laid[key]
            wave.extend((a, step if b == _NF_STEP else b) for a, b in
                        _frame_rows(drum.odd if odd else drum.even,
                                    multiplier))
            left -= 1
            odd = drum.odd == drum.even or not odd
        else:
            wave.append((GT_WAVE_JUMP, held))
        return first

    # The longest first: the shorter ones are its rows.
    for ask in sorted({a for asks in plan.values() for a in asks.values()},
                      key=lambda a: (-(a.left or 0), a.odd, a.drum)):
        program(ask)
    spelled: Dict[tuple, int] = {}      # (pattern, its asks) -> the number
    untouched = {b for t, track in enumerate(song.tracks)
                 for i, b in enumerate(track)
                 if b < len(song.patterns) and (t, i) not in plan}
    tracks = [bytearray(t) for t in song.tracks]
    given = [list(body) for body in song.patterns]
    for (ti, i), asks in sorted(plan.items()):
        p = song.tracks[ti][i]
        key = (p, tuple(sorted(asks.items())))
        if key not in spelled:
            body = list(given[p])
            for r, ask in asks.items():
                body[4 * r + 2:4 * r + 4] = [CMD_SETWAVEPTR, program(ask)]
            if p in untouched or any(q == p for q, _ in spelled):
                song.patterns.append(body)
                spelled[key] = len(song.patterns) - 1
            else:
                spelled[key] = p
                song.patterns[p] = body
        tracks[ti][i] = spelled[key]
    song.tracks = [bytes(t) for t in tracks]
    if len(wave) > GT_MAX_TABLELEN and not scheduled and whole:
        longest = max((a.left or 0 for asks in plan.values()
                       for a in asks.values()), default=0)
        return drum_note_falls(blob, sid, det, multiplier, scheduled, log,
                               min(longest, whole) - 1)
    if len(wave) > GT_MAX_TABLELEN or len(song.patterns) > MAX_PATTERNS:
        return blob
    if log:
        log(f"Drum note fall..........: {notes} note(s) fall $0100 a frame to "
            f"their last row on {len(laid)} program(s), wavetable "
            f"{len(wave)}/{GT_MAX_TABLELEN} rows"
            + "".join(f"; {why}: {n}" for why, n in lost.items() if n))
    return song.blob()

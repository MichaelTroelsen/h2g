"""A wave program that starts on its frame's last call, opened a call short.

The player steps a note's program once a frame: the record's own waveform on
the frame that fetches the note, the first opcode on the next. Ours holds each
of them the calls of a frame, counted from the note's first wavetable call. A
row that is no whole number of frames starts that count anywhere in a frame,
and the chip is heard at a frame's end, so a note whose first call IS a
frame's last is heard on the first call of every step from there on, before
the portamento that puts it on its pitch (`wave_program`), and its last step is
cut off with the note.

Thundercats' rows are 8 calls at -S3 (the player's 8/3 frames): a third of its
drums, `81 30 10 00 02 40 C0 03 80 F0 80 F5 ...` from `$F620`, read `$1271
$0EA3 $EA33` where the player's read `$12AF $0EEF $F0EF` and the other two
thirds of ours `$12B3 $0EF3 $F0F3`.

What is emitted: `CMD_SETWAVEPTR` on such a note's own row, to a copy of the
program's first frame that holds one call less and jumps to the first opcode:
every frame then ends on the second call of its own step, the portamento's.
One call and no more, since the note itself starts most of a frame late and
the first waveform is a frame long in the player: cut to the call its frame has
left, the drums read the same registers a frame and sounded worse. A row with a
command of its own keeps it.

**A loop of no whole number of frames** starts its rows on another call every
lap. The plain opening is wrong on a frame's last call and the short one on its
first, so over the laps to come neither is better, and such a loop is left
alone (Kings_of_the_Beach_intro's third voice, 288 calls at -S5), unless the
orderlist writes out laps of its own before it restarts (`pass_fill`): those
are played where they stand, eleven minutes of Thundercats' drums. Over the
laps the restart then plays two rows in three stand right, as they do without
this, though not on the same laps.
"""
from typing import Dict, List, Optional, Tuple

from .constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_MAX_TABLELEN, GT_WAVE_FIRST_CMD,
                        GT_WAVE_JUMP, GT_WAVE_LAST_DELAY, HEADER_LEN,
                        WAVE_NOTE_KEEP)

_LS_WAVE = 2                             # a record's wavetable pointer
_LS_NAME = 9


def _runs_program(sid, det, index: Optional[int]) -> bool:
    """Whether source record `index` runs the player's byte-code program."""
    if index is None or index < 0 or det.wave_program < 0:
        return False
    at = det.instr_start + index * det.instr_stride + 7
    return at < len(sid.data) and bool(sid.data[at] & det.wave_program_gate)


def short_opening(wave: List[tuple], own: int, multiplier: int
                  ) -> Optional[Tuple[tuple, ...]]:
    """The rows that open the program at `own` (1-based) a call short and jump
    behind its first frame, or None where that is not one waveform row held to
    the frame's end (`primitives._first_frame_lead`)."""
    if not 0 < own < len(wave) - 1:
        return None
    first, hold = wave[own - 1], wave[own]
    if not GT_WAVE_LAST_DELAY < first[0] < GT_WAVE_FIRST_CMD:
        return None
    held = (hold[0] == first[0] if multiplier == 2
            else hold[0] == multiplier - 2)
    if not held:
        return None
    # The calls between the first and the last one dropped: a repeat of the
    # waveform for one, a delay row of `n - 1` for `n`.
    calls = multiplier - 2
    middle = ((first[0] if calls == 1 else calls - 1, WAVE_NOTE_KEEP),
              ) if calls else ()
    return (first, *middle, (GT_WAVE_JUMP, own + 2))


def start_programs_late(blob: bytes, sid, det, multiplier: int,
                        row_calls: List[int], startup: int, log=None
                        ) -> bytes:
    """`blob` with every wave-program note of the start subtune that begins
    on a frame's last call opening a call short. `row_calls` is the
    row by subtune, `startup` the calls of the packed song's startup row."""
    from .. import unison_vibrato as _uv
    from ..instrument_drop import _layout
    from ..patterns import GT_ORDER_RESTART, MAX_PATTERNS
    from ..vibrato_phase import our_row_starts, read_subtune, unroll_repeats
    from .call_phase import ONSET_CALL, STARTUP_RESET_CALLS
    from .drum_pre_onset import drum_record_index
    from .gate_held_effects import _gh_spelled
    from .pulse_resync import _rs_read
    read = (read_subtune(blob, sid)
            if multiplier >= 2 and bytes(blob[:4]) == b"GTS5" else None)
    if read is None:
        return blob
    given = blob
    for subtune in range(blob[HEADER_LEN]):
        blob = unroll_repeats(blob, subtune)
    song = _rs_read(blob)
    if song is None:
        return given
    wave = song.tables[0]
    openings = {}
    for k, rec in enumerate(song.records, 1):
        if _runs_program(sid, det, drum_record_index(bytes(rec[_LS_NAME:]))):
            got = short_opening(wave, rec[_LS_WAVE], multiplier)
            if got is not None:
                openings[k] = got
    pats = _layout(blob)[3]
    tracks = [song.tracks[3 * read[1] + v] for v in range(3)]
    starts = our_row_starts(blob, tracks, pats,
                            row_calls[min(read[1], len(row_calls) - 1)])
    if not openings or starts is None:
        return given
    place = STARTUP_RESET_CALLS + startup + ONSET_CALL

    plans: Dict[tuple, List[tuple]] = {}
    notes = late = 0
    for v in range(3):
        lane = [(i, r, row) for i, _p, repeat, _trans, rows
                in _uv._rows(tracks[v], pats, blob)
                for _play in range(repeat) for r, row in enumerate(rows)]
        if len({x[:2] for x in lane}) != len(lane):
            continue                     # a repeat that found no room
        # The rows the restart comes back to, and whether on the same calls
        # or behind a lap written out.
        order = tracks[v]
        back = order[order.index(GT_ORDER_RESTART) + 1]
        head = next((n for n, x in enumerate(lane) if x[0] >= back), 0)
        whole = (not (starts[v][-1] - starts[v][head]) % multiplier
                 or 2 * head >= len(lane))
        live = 0
        for n, (i, r, row) in enumerate(lane):
            live = row[1] or live
            if (live not in openings or row[2] == CMD_TONEPORTA
                    or not GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE):
                continue
            notes += 1
            if (starts[v][n] + place) % multiplier != multiplier - 1:
                continue
            late += 1
            if not row[2] and (whole or n < head):
                plans.setdefault((3 * read[1] + v, i), []).append(
                    (r, openings[live], openings[live]))
    pointer = {}
    for ask in dict.fromkeys(a for asked in plans.values()
                             for _r, a, _k in asked):
        if len(wave) + len(ask) <= GT_MAX_TABLELEN:
            pointer[ask] = len(wave) + 1
            wave += ask
    wrote = (_gh_spelled(song, plans, pointer, set(pointer), MAX_PATTERNS)
             if pointer else None)
    if wrote is None:
        return given
    if log:
        log(f"Late wave programs......: {late} of {notes} note(s) start on "
            f"their frame's last call; "
            f"{sum(k in pointer for x in plans.values() for _r, _a, k in x)} "
            f"open a call short, {len(pointer)} opening(s), "
            f"wavetable {len(wave)}/{GT_MAX_TABLELEN} rows, patterns "
            f"{len(wrote.patterns)}")
    return wrote.blob()

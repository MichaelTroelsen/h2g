"""A tied slide event starts its slide on its own row, and silences the vibrato for it.

The classic player's slide event is `status, $8x operand, note`. The fetch frame
writes the event's note, and from the NEXT frame on the slide steps and the
instrument vibrato is skipped (Thanatos `$C204 LDA $C468,X / BEQ`, `$C2D9`
onward): voice 2, siddump frame 1068 `09C4`, 1069 `0984`, 1070 `0944`, ...
`-$40` a frame for 14 frames, then the next event's vibrato resumes
(`C:/t/aud-gap-thanatos-r2`).

`patterns._build_raw_pattern` splits a slide event that follows a tied note
across the one command column: row 0 ties (`CMD_TONEPORTA 00`), the hold rows
slide (`tests/test_tied_slide.py`). At `-S1` a row is a frame and that is the
player's own timing. At `-S4` Thanatos' rows are 15 calls: the slide starts a
whole row (3.75 frames) after the fetch, and the frame-held vibrato program
(`vibrato_hold`) keeps stepping under it -- every fourth call is a wavetable
command row, which cancels that call's portamento step and adds a vibrato
step the original skips. Voice 2 ended 14 slides at `07B7` where the original
ends at `0644`: 576 of 9000 frames more than 50 cents off.

Where the tied note is the SAME note the voice was already sounding, the tie
has no pitch to move but the vibrato's offset, and the event can start on its
own row:

* row 0 carries the slide's own command (a continuous command, from tick 1);
* the tie is one wavetable row, `F3 00` (tone portamento 0 to the voice's
  note, `counter_fall.WAVECMD_TIE`), run on call 1 of row 0 by a program the
  row BEFORE starts (`CMD_SETWAVEPTR` on its free command column):

      delay            calls 1..c, `c` the row's calls
      F3 00 x (m - 1)  calls c + 1 .. c + m - 1: the tie, and the slide's
                       first steps cancelled (a command row skips the
                       call's continuous command), so it starts on call m
                       of the event, the frame after the fetch
      delay            the event's other calls
      FF loop          back into the record's own vibrato loop

  The program is idle for the whole event, so the instrument vibrato's
  command rows -- each cancels that call's portamento step and adds a vibrato
  step -- are silent while the slide runs, as the original's are, and the
  record's vibrato resumes behind the event. The cost is the vibrato of the
  one row before, which the pointer row replaces.

The note is the same when the nearest earlier note row of the pattern has the
same note byte and no slide row lies between the two (a slide moves the pitch
off the note, and the tie is then what puts it back); the instrument is the
pattern's last instrument byte above the row, and its program must end in a
jump (a record with no loop has nothing to resume). Anything the pass cannot
prove -- first note of a pattern, a KEYOFF between, a different note, no
instrument byte above, a row before that is not an empty hold row, rows of
two lengths -- keeps its tie and its hold-row slide.

Per song (`slide_tie_row`, off by default), for `m >= 3`: at `-S1` and `-S2`
the hold-row slide starts on the frame the player's does.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_KEYOFF, GT_LAST_NOTE, GT_MAX_TABLELEN, GT_REST,
                        GT_WAVE_JUMP)
from .counter_fall import WAVECMD_TIE

_ST_KEYON = 0xBF
_ST_SLIDES = (1, 2)              # CMD_PORTAUP, CMD_PORTADOWN
_ST_DELAY_MAX = 16              # a delay row `d` holds `d + 1` calls, d <= 15
_ST_RECORD_LEN = 25
_ST_WAVE_PTR = 2
SLIDE_TIE_MIN_MULTIPLIER = 3


def _st_delay_rows(calls: int) -> List[Tuple[int, int]]:
    """Wavetable rows that pass `calls` play calls (a delay row `d` holds
    `d + 1`); empty for zero."""
    out: List[Tuple[int, int]] = []
    while calls > 0:
        n = min(calls, _ST_DELAY_MAX)
        out.append((n - 1, 0x80))
        calls -= n
    return out


def loop_target(wtbl: List[Tuple[int, int]], start: int) -> Optional[int]:
    """The 1-based row the program from `start` ends by jumping back to, or
    None where it ends without a loop (or is unreadable)."""
    ptr = start
    for _ in range(len(wtbl) + 1):
        if not 1 <= ptr <= len(wtbl):
            return None
        left, right = wtbl[ptr - 1]
        if left == GT_WAVE_JUMP:
            return right if 1 <= right <= len(wtbl) else None
        ptr += 1
    return None


def slide_tie_program(calls: int, event_calls: int, target: int,
            multiplier: int) -> List[Tuple[int, int]]:
    """The wavetable rows one tied slide event's pointer row starts."""
    rows = _st_delay_rows(calls)                       # calls 1..c: the row before
    # Calls c + 1 .. c + m - 1 of the event: a command row cancels the
    # continuous slide's step on its own call, so the slide's first step is
    # call m of the event, the frame after the fetch, as the player's.
    rows += [(WAVECMD_TIE, 0x00)] * (multiplier - 1)
    rows += _st_delay_rows(event_calls - (multiplier - 1))
    rows.append((GT_WAVE_JUMP, target))
    return rows


def plan_pattern(rows: List[int]) -> List[Tuple[int, int, int, int]]:
    """(row, slide command, its data, rows of slide) of each same-note tied slide
    event of a pattern's flat bytes, with the instrument byte in force."""
    out = []
    last = None
    instr = None
    n = len(rows) // 4
    for r in range(n):
        note, ins, cmd, dat = rows[4 * r:4 * r + 4]
        if note == 0xFF:
            break
        if (cmd == CMD_TONEPORTA and dat == 0 and ins == 0
                and GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                and last is not None and note == last and instr is not None
                and r >= 1 and r + 1 < n
                and rows[4 * (r - 1):4 * r] == [GT_REST, 0, 0, 0]):
            c1, d1 = rows[4 * (r + 1) + 2], rows[4 * (r + 1) + 3]
            if rows[4 * (r + 1)] == GT_REST and c1 in _ST_SLIDES:
                k = 0
                while (r + 1 + k < n and rows[4 * (r + 1 + k)] == GT_REST
                       and rows[4 * (r + 1 + k) + 1] == 0
                       and rows[4 * (r + 1 + k) + 2] == c1
                       and rows[4 * (r + 1 + k) + 3] == d1):
                    k += 1
                out.append((r, c1, d1, 1 + k, instr))
        if ins:
            instr = ins
        if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
            last = note
        elif note in (GT_KEYOFF, _ST_KEYON):
            last = None
        if cmd in _ST_SLIDES:
            last = None
    return out


def slide_tie_rows(blob: bytes, group_tempos: Optional[List[int]],
                   multiplier: int, log=None) -> bytes:
    """`blob` with each same-note tied slide event's row 0 pointing at its
    slide program, the programs appended to the wavetable."""
    if (bytes(blob[:4]) not in (b"GTS2", b"GTS5") or not group_tempos
            or multiplier < SLIDE_TIE_MIN_MULTIPLIER):
        return bytes(blob)
    from ..prev_class_firstwave import _layout
    tracks, instr_at, wtbl, tables_at, patt_at, spans = _layout(blob)
    calls_of: Dict[int, set] = {}
    for ti, track in enumerate(tracks):
        g = group_tempos[ti // 3] if ti // 3 < len(group_tempos) else 0
        for b in track:
            if b < len(spans):
                calls_of.setdefault(b, set()).add(g)
    recs = instr_at + 1
    nrec = blob[instr_at]
    out = bytearray(blob)
    new_rows: List[Tuple[int, int]] = []
    blocks: Dict[tuple, int] = {}
    changed = 0
    for b, (start, nrows) in enumerate(spans):
        calls = calls_of.get(b)
        if not calls or len(calls) != 1 or min(calls) < multiplier:
            continue
        c = next(iter(calls))
        rows = list(blob[start:start + 4 * nrows])
        for r, cmd, dat, k, ins in plan_pattern(rows):
            if not 1 <= ins <= nrec:
                continue
            ptr = blob[recs + (ins - 1) * _ST_RECORD_LEN + _ST_WAVE_PTR]
            target = loop_target(wtbl, ptr) if ptr else None
            if target is None:
                continue
            key = (c, k * c, target)
            if key not in blocks:
                prog = slide_tie_program(c, k * c, target, multiplier)
                if len(wtbl) + len(new_rows) + len(prog) > GT_MAX_TABLELEN:
                    continue
                blocks[key] = len(wtbl) + len(new_rows) + 1
                new_rows.extend(prog)
            at = start + 4 * r
            out[at:at + 4] = bytes([GT_REST, 0, cmd, dat])
            out[at - 2:at] = bytes([CMD_SETWAVEPTR, blocks[key]])
            changed += 1
    if not changed:
        return bytes(blob)
    n = len(wtbl)
    total = n + len(new_rows)
    lefts = bytes(l for l, _r in wtbl) + bytes(l for l, _r in new_rows)
    rights = bytes(r for _l, r in wtbl) + bytes(r for _l, r in new_rows)
    out = (bytes(out[:tables_at]) + bytes([total]) + lefts + rights
           + bytes(out[tables_at + 1 + 2 * n:]))
    if log is not None:
        log(f"slide_tie_row: {changed} tied slide event(s) start on row 0, "
            f"{len(blocks)} program(s) of {len(new_rows)} wavetable row(s)")
    return bytes(out)

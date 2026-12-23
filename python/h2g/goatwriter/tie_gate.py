"""A tie after a program that ends gate-off re-strikes, from a finished `.sng`.

The legato clone a tie is spelt on (`note_passes.legato_tie_clones`: firstwave
`00`, gatetimer `$40`) writes nothing on its init call, and that call is the
one on which the original's predecessor program ran its LAST step: at `-S1` a
note of `D` calls runs its wavetable on calls 1..D-1, the init of the next
taking call D. Where that last step is the program's own gate-off, the
original's tie is a gate EDGE and ours holds the gate across it.

Trans-Atlantic_Balloon_Challenge voices 1 and 2, frames 9301-9323: the
original reads `41 01 01 01 11 10` per 6-frame note, a fresh strike on every
one; ours read `41 01 01 01 11` and ran the `41` of the next on from it. By
ten minutes that is 186 of 1326 and 124 of 1593 attacks, all of them past the
three minutes `FIDELITY.md` traces.

The repair is `prev_class_firstwave`'s, for the records it leaves alone: a
clone of the legato record whose FIRSTWAVE is the gate-off waveform the
program would have written, so the init call writes it. The waveform is read
by running the predecessor's program as that pass does (`_run_program`), over
`D` calls for the original's chip and `D - 1` for ours; only a gate the
original has dropped and we have not is written, and never where a key-off row
between the two notes already dropped it. Above `-S1` the two counts are one
(`prev_class_firstwave`), and nothing changes.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Callable, Dict, List, Optional, Tuple

from .constants import (CMD_TONEPORTA, GT_FIRST_NOTE, GT_KEYOFF,
                        GT_LAST_NOTE, GT_TEMPO_INSTRUMENT)

_RECORD_LEN = 25
_WAVE_AT, _GATETIMER_AT, _FIRSTWAVE_AT = 2, 7, 8
_LEGATO = 0x40
# GT_TEMPO_INSTRUMENT (63) is the startup record.
_MAX_RECORDS = GT_TEMPO_INSTRUMENT - 1
_END_PATTERN = 0xFF


def gate_lost_on_tie(chip: Optional[int], held: Optional[int]
                     ) -> Optional[int]:
    """The firstwave a legato row needs, or None. `chip` is the waveform the
    original holds on the frame before the note, `held` the one Goattracker
    holds there."""
    if chip is None or held is None or chip & 0x01 or not held & 0x01:
        return None
    return chip if 0x10 <= chip < 0xFE else None


def tie_gate_off(blob: bytes, subtune_row_calls: Optional[List[int]] = None,
                 multiplier: int = 1,
                 log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with the clones and instrument columns described above."""
    if not subtune_row_calls or multiplier > 1:
        return bytes(blob)
    # Imported here: `prev_class_firstwave` imports this package.
    from ..prev_class_firstwave import (_first_entry_is_wave, _layout,
                                        _run_program, _visits)
    tracks, instr_at, wtbl, tables_at, patt_at, patterns = _layout(blob)
    count = blob[instr_at]
    recs = instr_at + 1

    def record(g: int) -> bytes:
        return blob[recs + (g - 1) * _RECORD_LEN:recs + g * _RECORD_LEN]

    ties = set()
    for g in range(1, count + 1):
        rec = record(g)
        start = rec[_WAVE_AT]
        if (rec[_FIRSTWAVE_AT] == 0 and rec[_GATETIMER_AT] & _LEGATO
                and _first_entry_is_wave(wtbl, start)
                and wtbl[start - 1][0] & 0x01):
            ties.add(g)
    if not ties:
        return bytes(blob)

    def rows_of(b: int):
        start, nrows = patterns[b]
        for r in range(nrows):
            yield r, blob[start + 4 * r:start + 4 * r + 4]

    # (pattern, row) -> Counter of (instrument, wanted firstwave or None).
    want: Dict[Tuple[int, int], Counter] = defaultdict(Counter)
    insts: Dict[Tuple[int, int], set] = defaultdict(set)
    for ti, track in enumerate(tracks):
        calls = (subtune_row_calls[ti // 3]
                 if ti // 3 < len(subtune_row_calls) else 0)
        events = []                     # (key, instrument, row, after a rest)
        live, row_no, off = 1, 0, False
        for b, _lap in _visits(track, patterns):
            for r, (note, ins, cmd, _data) in rows_of(b):
                if note == _END_PATTERN:
                    break
                if ins:
                    live = ins
                if note == GT_KEYOFF:
                    off = True
                if (GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                        and cmd != CMD_TONEPORTA):
                    events.append(((b, r), live, row_no, off))
                    off = False
                row_no += 1
        chip = held = None
        for i, (key, g, at, released) in enumerate(events):
            insts[key].add(g)
            if chip is not None:
                nf = (gate_lost_on_tie(chip, held)
                      if g in ties and not released else None)
                want[key][(g, nf)] += 1
            if i + 1 < len(events) and calls:
                length = (events[i + 1][2] - at) * calls
                start = record(g)[_WAVE_AT]
                held = _run_program(wtbl, start, chip, length - 1)
                chip = _run_program(wtbl, start, chip, length)
            else:
                chip = held = None

    choice: Dict[Tuple[int, int], Tuple[int, int]] = {}
    for key, cnt in want.items():
        if len(insts[key]) != 1:
            continue
        g = next(iter(insts[key]))
        (best, n), = cnt.most_common(1)
        if best[1] is not None and n > cnt.get((g, None), 0):
            choice[key] = best
    if not choice:
        return bytes(blob)

    usage = Counter()
    for key, v in choice.items():
        usage[v] += want[key][v]
    clones: Dict[Tuple[int, int], int] = {}
    for v, _n in usage.most_common():
        if count + len(clones) >= _MAX_RECORDS:
            break
        clones[v] = count + len(clones) + 1
    out_ins = {k: clones[v] for k, v in choice.items() if v in clones}
    base_of = {num: g for (g, _nf), num in clones.items()}

    # The instrument column latches: a row that relied on the live instrument
    # and would now inherit a clone names its own.
    for _ in range(64):
        bad = None
        for track in tracks:
            live_o, live_n, src = 1, 1, None
            for b, _lap in _visits(track, patterns):
                for r, (note, ins, cmd, _d) in rows_of(b):
                    if note == _END_PATTERN:
                        break
                    new_ins = out_ins.get((b, r), ins)
                    if ins:
                        live_o = ins
                    if new_ins:
                        live_n, src = new_ins, (b, r)
                    if (GT_FIRST_NOTE <= note <= GT_LAST_NOTE
                            and cmd != CMD_TONEPORTA
                            and base_of.get(live_n, live_n) == live_o
                            and live_n != live_o and (b, r) not in choice):
                        bad = ((b, r), live_o, src)
                        break
                if bad:
                    break
            if bad:
                break
        if bad is None:
            break
        key, base, src = bad
        if len(insts[key]) == 1:
            out_ins[key] = base
        else:
            choice.pop(src, None)
            out_ins.pop(src, None)
    else:
        if log:
            log("Tie gate-off............: declined, inheritance did not "
                "settle")
        return bytes(blob)

    used = sorted({v for v in out_ins.values() if v > count})
    if not used:
        return bytes(blob)
    renum = {old: count + 1 + i for i, old in enumerate(used)}
    out_ins = {k: renum.get(v, v) for k, v in out_ins.items()}

    result = bytearray(blob[:instr_at])
    result.append(count + len(used))
    result += blob[recs:recs + count * _RECORD_LEN]
    by_number = {num: v for v, num in clones.items()}
    for old in used:
        g, nf = by_number[old]
        rec = bytearray(record(g))
        rec[_FIRSTWAVE_AT] = nf
        result += rec
    result += blob[tables_at:patt_at + 1]
    for b, (start, nrows) in enumerate(patterns):
        result.append(nrows)
        body = bytearray(blob[start:start + nrows * 4])
        for r in range(nrows):
            if (b, r) in out_ins:
                body[4 * r + 1] = out_ins[(b, r)]
        result += body
    if log:
        log(f"Tie gate-off............: {len(used)} clone(s), "
            f"{sum(1 for k, v in out_ins.items() if v > count)} tie row(s) "
            f"open on the gate-off the predecessor's program ends on")
    return bytes(result)

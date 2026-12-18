"""A filtered note on a higher voice leaves the filter program of a lower voice
that is still sweeping alone.

**THE CLASSIC PLAYER'S FILTER BLOCK RUNS ONCE A VOICE, X = 2, 1, 0, AND EACH
FILTERED RECORD WRITES `$D416`/`$D417`, SO VOICE 0'S WRITE IS THE ONE THAT
STAYS.** Lightforce's voice 0 holds record 7 (filter step 3 a frame) across
many notes of voice 1, whose records 15 and 16 are filtered too. Traced on the
original (a 6502 run of the play routine, every `STA $D416` with its voice):
1488 of 9026 frames carry two writes, voice 1's record 15/16 and then voice
0's record 7, and the chip reads record 7's cutoff on every one of them --
`$D416` steps 3 a frame straight through voice 1's strikes. Each voice has
its own accumulator, so voice 1's strike restarts only voice 1's sweep, which
nobody hears while voice 0 writes after it.

Goattracker has ONE filter pointer. A note naming an instrument with a filter
pointer loads it (gplay.c:386 `if (iptr->ptr[FTBL])`), so voice 1's strike
replaced voice 0's program and the cutoff jumped to record 15's start and
swept at record 15's rate: the original's `$D416` stepped 3 a frame and ours 16
(`hybrid_cutoff`: the original with only our cutoff substituted, aud .9640 ->
.9573; with the cutoff taken from the original on those 1488 frames alone,
.9612).

Where the player's loop descends, a strike of voice `v` on a filtered record
is **dominated** when a lower voice's current record is filtered at that row
(the lower voice's own strike on the same row counts: it loads the pointer
first and the strike on the higher voice would replace it). A dominated
strike names a CLONE of its instrument whose filter pointer is cleared
(gplay.c:386: an instrument with pointer 0 leaves the running table alone),
exactly as `ilv_filter_resume` does for the `$84` notes. The clone is the
finished record with only that pointer zeroed; the row's note, pulse, wave
and envelope are the record's own.

A pattern played at several positions that want different rows is copied per
distinct set, as `classic_filter_stop.apply_stops` does, and a row only
renames where EVERY play of its position is dominated.
"""
from __future__ import annotations

from collections import Counter
from typing import Dict, List, Optional, Tuple

from .constants import (CMD_TONEPORTA, GT_FIRST_NOTE, GT_LAST_NOTE,
                        PACKED_PATTERN_LIMIT, _SONG_MAX_PATTERNS)
from ..detect import FILTER_SHAPE
from ..search import search_file
from .filters import _VOICE_LOOP_DOWN, _ilv_voice_rows
from .note_passes import clone_number_ceiling
from .pulse import packed_pattern_size, pattern_rows

# Read at call time, so a test can short-circuit it.
ENABLED = True

_PRIORITY_RECORD_BYTES = 25      # one instrument record of the .sng
_PRIORITY_FILTER_PTR = 4         # its filter pointer


def voice_loop_descends(sid) -> bool:
    """True where the player's filter block (`FILTER_SHAPE`) is followed by a
    voice loop that counts DOWN (`DEX / BMI`), so voice 0 writes last. Read
    from the bytes; anything else gets no clones."""
    data = sid.data
    at = search_file(data, FILTER_SHAPE)
    if at <= -1:
        return False
    return search_file(data[at + 26:], _VOICE_LOOP_DOWN) > -1


def priority_sites(tracks: List[List[int]], patterns: List[List[int]],
                   ptr_of: Dict[int, int]) -> Tuple[dict, dict]:
    """(sites, stats): {(track, position): {row: instrument}} to rename.

    Walked per subtune (three orderlists), every voice on the one row grid a
    Goattracker song has. A voice's filtered state is its live instrument's
    (`ptr_of`: finished instrument -> filter pointer) at its last note
    strike; a tie strikes nothing. Rows are counted per play and kept only
    where every play of the position wants them."""
    wanted: dict = {}
    plays_at: dict = {}
    stats = {"dominated": 0, "placed": 0, "disagree": 0, "no instrument": 0}
    for g in range(0, len(tracks) - 2, 3):
        rows = [_ilv_voice_rows(tracks[g + v], patterns) for v in range(3)]
        for v in range(3):
            for pos, n, _p, _r in rows[v]:
                plays_at.setdefault((g + v, pos), set()).add(n)
        live = [1, 1, 1]
        filtered = [False, False, False]
        for t in range(min(len(r) for r in rows)):
            strikes = []
            for v in range(3):
                pos, n, p, r = rows[v][t]
                note, ins, cmd, _dat = patterns[p][4 * r:4 * r + 4]
                if ins:
                    live[v] = ins
                if GT_FIRST_NOTE <= note <= GT_LAST_NOTE and cmd != CMD_TONEPORTA:
                    filtered[v] = bool(ptr_of.get(live[v]))
                    strikes.append((v, pos, n, p, r, ins))
            for v, pos, n, p, r, ins in strikes:
                if not filtered[v] or not any(filtered[:v]):
                    continue
                stats["dominated"] += 1
                if not ins:
                    stats["no instrument"] += 1
                    continue
                wanted.setdefault((g + v, pos), []).append((r, ins))
    sites: dict = {}
    for key, found in wanted.items():
        agreed = {}
        for (r, ins), n in Counter(found).items():
            if n == len(plays_at[key]):
                agreed[r] = ins
                stats["placed"] += n
            else:
                stats["disagree"] += n
        if agreed:
            sites[key] = agreed
    return sites, stats


def apply_priority(tracks: List[List[int]], patterns: List[List[int]],
                   sites: dict, out: bytearray, instr_at: int, written: int,
                   log=None) -> tuple:
    """(patterns, tracks, written, [(instrument, clone)]) with every site's
    row renamed to a filter-less clone of its instrument.

    `out` ends with the last instrument record (`written` of them, the table
    at `instr_at`); the clones' records are appended to it. Changed patterns
    and tracks are COPIES, a pattern wanted differently at its positions
    cloned and only those positions repointed. Past `_SONG_MAX_PATTERNS`,
    `PACKED_PATTERN_LIMIT` or the instrument ceiling a position keeps its
    rows, counted."""
    if not sites:
        return patterns, tracks, written, []
    occurrences: dict = {}
    for ti, track in enumerate(tracks):
        for pos, b in enumerate(track):
            if b == 0xFF:
                break
            if b < _SONG_MAX_PATTERNS and b < len(patterns):
                occurrences.setdefault(b, []).append((ti, pos))
    ceiling = clone_number_ceiling(patterns, written)
    number = written
    clone_for: Dict[int, int] = {}
    clones: List[Tuple[int, int]] = []
    new_tracks = [list(t) for t in tracks]
    new_patterns = list(patterns)
    renamed = copies = dropped = 0

    def clone_of(g: int) -> Optional[int]:
        nonlocal number
        if g in clone_for:
            return clone_for[g]
        if number + 1 > ceiling:
            return None
        rec = instr_at + 1 + (g - 1) * _PRIORITY_RECORD_BYTES
        c = bytearray(out[rec:rec + _PRIORITY_RECORD_BYTES])
        c[_PRIORITY_FILTER_PTR] = 0
        out.extend(c)
        number += 1
        clone_for[g] = number
        clones.append((g, number))
        return number

    for p, occs in occurrences.items():
        sigs = {occ: tuple(sorted(sites.get(occ, {}).items()))
                for occ in occs}
        distinct = list(dict.fromkeys(sigs.values()))
        if distinct == [()]:
            continue
        keeper = (() if () in distinct
                  else Counter(sigs.values()).most_common(1)[0][0])
        made = {(): p}
        for sig in distinct:
            if not sig:
                continue
            edited = list(patterns[p])
            todo = []
            for r, ins in sig:
                c = clone_of(ins)
                if c is None:
                    break
                todo.append((r, c))
            else:
                for r, c in todo:
                    edited[4 * r + 1] = c
                if packed_pattern_size(pattern_rows(edited)) > PACKED_PATTERN_LIMIT:
                    todo = None
            if todo is None or len(todo) != len(sig):
                dropped += len(sig)
                made[sig] = p
            elif sig == keeper:
                new_patterns[p] = edited
                made[sig] = p
                renamed += len(sig)
            elif len(new_patterns) >= _SONG_MAX_PATTERNS:
                dropped += len(sig)
                made[sig] = p
            else:
                made[sig] = len(new_patterns)
                new_patterns.append(edited)
                copies += 1
                renamed += len(sig)
        for ti, pos in occs:
            new_tracks[ti][pos] = made[sigs[(ti, pos)]]
    if clones:
        out[instr_at] = number
    if log and (renamed or dropped):
        log(f"Filter voice priority...: {renamed} dominated note row(s) on "
            f"filter-less clone(s) "
            + ", ".join(f"{g}->{n}" for g, n in clones)
            + f", {copies} pattern copy(ies)"
            + (f", {dropped} DROPPED (pattern table / packed size / "
               "instrument number)" if dropped else ""))
    return new_patterns, new_tracks, number, clones

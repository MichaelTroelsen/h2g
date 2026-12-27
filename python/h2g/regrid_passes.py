"""`regrid_phase` carried past the restart marker (`convert(regrid_phase_passes)`).

`patterns.regrid_phase_tempos` puts each long row where the original's skip
counter puts it on the first pass, and stops at the restart. The counter runs
free, so a later pass takes its long rows elsewhere: Pandora's loop is 1856
rows against a 28-row schedule, 8 rows further on each pass, closing only after
7, and replaying the first pass's clones left a growing share of the notes a
frame off the original's from the second pass on.

Here voice 0's restart loop is written out once a pass, on the FINISHED bytes,
so that every planner which counts what a record or a pattern plays has already
seen the song as one pass, and the first pass keeps its bytes. A later pass
plays the first pass's finished patterns with the pairs moved to its own rows.
Voices 1 and 2 loop by themselves: the tempo is global.
"""
from math import gcd
from typing import Callable, Dict, List, Optional

from .goatwriter.constants import CMD_SETTEMPO, MAX_TRACK_LEN
from .goatwriter.pulse_resync import _rs_read
from .patterns import (GT_COMMAND_FLOOR, GT_END_PATTERN, GT_FIRSTNOTE,
                       GT_LASTNOTE, GT_ORDER_RESTART, GT_REPEAT,
                       GT_TRANSPOSE_DOWN, MAX_PATTERNS, _first_pass_rows,
                       _inherits_continuous_effect, _new_note_row,
                       _schedule_period, _shifted_regrid_spot,
                       _slide_covered_regrid_spot)


def _musical(pattern: List[int]) -> int:
    """Rows before the pattern's end row."""
    rows = len(pattern) // 4
    return next((r for r in range(rows) if pattern[4 * r] == GT_END_PATTERN),
                rows)


def _without_pairs(pattern: List[int], base: int, long: int) -> tuple:
    """(`pattern` with its long-row pairs taken out again, how many it had).

    A pair sits on two empty command cells, or inside a run of one 1XY/2XY
    value (`_slide_covered_regrid_spot`), which gets that value back. Row 0 is
    the subtune's clock and keeps `base`."""
    out = list(pattern)
    r, rows, pairs = 0, _musical(pattern), 0
    while r + 1 < rows:
        if (out[4 * r + 2:4 * r + 4] != [CMD_SETTEMPO, long]
                or out[4 * r + 6:4 * r + 8] != [CMD_SETTEMPO, base]):
            r += 1
            continue
        slide = (r > 0 and out[4 * r - 2] in (1, 2)
                 and not _new_note_row(out, r)
                 and not _new_note_row(out, r + 1))
        cell = out[4 * r - 2:4 * r] if slide else [0, 0]
        out[4 * r + 6:4 * r + 8] = cell
        out[4 * r + 2:4 * r + 4] = cell if r else [CMD_SETTEMPO, base]
        pairs += 1
        r += 2
    return out, pairs


def _unplaced(track: List[int], patterns: List[List[int]], sched: List[int],
              head: int, rows: int, base: int, multiplier: int) -> int:
    """The long rows the first pass of the loop (voice 0, `rows` rows from
    `head`) is due and has no pair for: `regrid_phase_tempos` stops at the
    restart marker, so one it could not place near the end is still owed."""
    got, times, rep_at = 0, 1, None
    for i in range(track[track.index(GT_ORDER_RESTART) + 1],
                   track.index(GT_ORDER_RESTART)):
        entry = track[i]
        if GT_REPEAT <= entry < GT_TRANSPOSE_DOWN:
            times, rep_at = entry - GT_REPEAT + 1, i
        elif entry < GT_COMMAND_FLOOR and entry < len(patterns):
            _, pairs = _without_pairs(patterns[entry], base, base + multiplier)
            got += pairs * (times if rep_at == i - 1 else 1)
    want = sum(sched[r] * multiplier > base for r in range(head, head + rows))
    return max(want - got, 0)


def _with_pairs(pattern: List[int], want: List[int], base: int, long: int
                ) -> tuple:
    """(`pattern` with a pair on each row of `want`, the rows no cell took),
    each pair placed by `regrid_phase_tempos`' own rule."""
    work, left = list(pattern), []
    rows = len(work) // 4
    for asked in want:
        r = asked
        if not (1 <= r <= rows - 3 and work[4 * r + 2] == 0
                and work[4 * r + 6] == 0
                and not _inherits_continuous_effect(work, r)):
            r = _shifted_regrid_spot(work, asked, rows)
            if r is None:
                r = _slide_covered_regrid_spot(work, asked, rows)
            if r is None:
                left.append(asked)
                continue
        work[4 * r + 2:4 * r + 4] = [CMD_SETTEMPO, long]
        work[4 * r + 6:4 * r + 8] = [CMD_SETTEMPO, base]
    return work, left


def _sounds(patterns: List[List[int]], voices: List[bytes]) -> bool:
    """Whether any voice's restart loop holds a note. A tune parked on silence
    (Sanxion, Sigma_Seven) has nothing a later pass could play late."""
    for track in voices:
        if GT_ORDER_RESTART not in track:
            continue
        stop = track.index(GT_ORDER_RESTART)
        for entry in track[track[stop + 1]:stop]:
            if entry < GT_COMMAND_FLOOR and entry < len(patterns) and any(
                    GT_FIRSTNOTE <= n <= GT_LASTNOTE
                    for n in patterns[entry][::4]):
                return True
    return False


def _write_out(track: List[int], patterns: List[List[int]], sched: List[int],
               n: int, head: int, rows: int, period: int, base: int,
               multiplier: int) -> Optional[tuple]:
    """(voice 0's orderlist with its loop written `n` times, the patterns that
    takes), or None where the orderlist or the pattern budget will not hold
    it."""
    stop = track.index(GT_ORDER_RESTART)
    back = track[stop + 1]
    long = base + multiplier
    pats = [list(p) for p in patterns]
    seen = {bytes(p): i for i, p in reversed(list(enumerate(pats)))}
    out = list(track[:stop])
    starts = [back]
    carry = [head + rows] * _unplaced(track, patterns, sched, head, rows,
                                      base, multiplier)
    for lap in range(1, n):
        starts.append(len(out))
        row = head + lap * rows
        times, rep_at = 1, None
        for i in range(back, stop):
            entry = track[i]
            if GT_REPEAT <= entry < GT_TRANSPOSE_DOWN:
                times, rep_at = entry - GT_REPEAT + 1, i
                continue
            if entry >= GT_COMMAND_FLOOR or entry >= len(patterns):
                out.append(entry)
                continue
            count = times if rep_at == i - 1 else 1
            bare, _ = _without_pairs(patterns[entry], base, long)
            musical = _musical(bare)
            chosen: List[int] = []
            for _ in range(count):
                want = [r for r in range(musical)
                        if sched[row + r] * multiplier > base]
                want += [max(g - row, 0) for g in carry]
                carry = []
                if musical < 4:
                    carry = [row + r for r in want]
                    want = []
                work, left = _with_pairs(bare, want, base, long)
                carry += [row + r for r in left]
                row += musical
                key = bytes(work)
                if key not in seen:
                    if len(pats) >= MAX_PATTERNS:
                        return None
                    seen[key] = len(pats)
                    pats.append(work)
                chosen.append(seen[key])
            if count > 1 and len(set(chosen)) == 1:
                out += [GT_REPEAT + count - 1, chosen[0]]
            else:
                out += chosen
            times, rep_at = 1, None
    end = head + n * rows

    def off(j):
        d = (end - (head + j * rows)) % period
        return min(d, period - d)

    j = min(range(n), key=lambda i: (off(i), i))
    out += [GT_ORDER_RESTART, starts[j]]
    if len(out) >= MAX_TRACK_LEN:
        return None
    return out, pats


def _loop_passes(patterns: List[List[int]], voices: List[List[int]],
                 schedule_of: Callable, k: int) -> Optional[tuple]:
    """(head rows, loop rows, schedule, period, passes) for voice 0 of subtune
    `k`, `voices` its three orderlists -- the passes being as many as close the
    schedule, or as the orderlist holds. None where there is no loop to write:
    no restart, nothing sounding, or no schedule with a proven period."""
    track = list(voices[0])
    if GT_ORDER_RESTART not in track:
        return None
    stop = track.index(GT_ORDER_RESTART)
    back = track[stop + 1]
    if back >= stop or not _sounds(patterns, voices):
        return None
    head = _first_pass_rows(patterns, track[:back])
    rows = _first_pass_rows(patterns, track) - head
    if rows <= 0:
        return None
    # Twice the longest schedule asked for, so a period is proven.
    sched = schedule_of(k, head + rows * (MAX_TRACK_LEN // 2))
    if not sched:
        return None
    period = _schedule_period(sched, rows * (MAX_TRACK_LEN // 4))
    if period is None:
        return None
    n = min(period // gcd(period, rows),
            (MAX_TRACK_LEN - 3 - back) // (stop - back))
    return head, rows, sched, period, n


def pass_tracks(patterns: List[List[int]], tracks: List[List[int]],
                schedule_of: Callable, subtunes) -> set:
    """The track numbers whose orderlist room `write_regrid_passes` will want:
    voice 0 of each subtune of `subtunes` whose loop it would write out more
    than once. `pitch_seq_lap_tracks` leaves those alone: both write the loop
    out into the same 254 bytes, and the row clock is the one to keep."""
    out = set()
    for k in subtunes:
        ti = 3 * k
        if ti >= len(tracks):
            continue
        plan = _loop_passes(patterns, tracks[ti:ti + 3], schedule_of, k)
        if plan is not None and plan[4] > 1:
            out.add(ti)
    return out


def write_regrid_passes(blob: bytes, schedule_of: Callable, bases: Dict[int, int],
                  multiplier: int = 1, log=None,
                  short: Optional[list] = None) -> bytes:
    """`blob` with each subtune of `bases` (`{subtune: tempo in calls}`, those
    `regrid_phase_tempos` scheduled) written out over its schedule's passes.

    As many passes as close the schedule, restarting at the first and so exact
    for ever, or as many as the orderlist and the pattern budget hold,
    restarting at the pass that stands nearest the end's place in the schedule.
    A schedule that closes in one pass needs none. `schedule_of(k, rows)` is
    `regrid_phase_tempos`'. Unchanged bytes where nothing is written.

    `short` takes each subtune written fewer times than the schedule and the
    orderlist ask (the pattern budget, or an orderlist the writing-out
    overran), so the caller can free what another pass spent."""
    song = _rs_read(blob)
    if song is None:
        return blob
    wrote = False
    for k, base in sorted(bases.items()):
        ti = 3 * k
        if ti >= len(song.tracks):
            continue
        plan = _loop_passes(song.patterns, song.tracks[ti:ti + 3],
                            schedule_of, k)
        if plan is None:
            continue
        head, rows, sched, period, n = plan
        wanted = n
        track = list(song.tracks[ti])
        got = None
        while n > 1 and got is None:
            got = _write_out(track, song.patterns, sched, n, head, rows,
                             period, base, multiplier)
            if got is None:
                n -= 1
        if short is not None and wanted > 1 and (got is None or n < wanted):
            short.append(k)
        if got is None:
            continue
        made = len(got[1]) - len(song.patterns)
        song.tracks[ti], song.patterns = bytes(got[0]), got[1]
        wrote = True
        if log:
            log(f"Re-grid (passes)........: subtune {k} loop written {n} "
                f"time(s), {rows} rows each against a {period}-row schedule, "
                f"{made} pattern(s) added")
    return song.blob() if wrote else blob

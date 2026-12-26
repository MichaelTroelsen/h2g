"""The second lap of a loop's pulse phases, in the pattern slots nothing else
took (`pulse_phase_spare_laps`).

The triangle engine's accumulator lives in the instrument record and is never
reseeded, so a loop whose sweeping notes take a number of ticks the triangle's
period does not divide opens every later pass on other widths. The plan
anchors the first pass (`patterns._anchor_first_pass`) and our loop replays it
for ever: Human_Race's voice 0 reads the original's width on 0 of the 525
notes of its second pass.

`pulse_phase_passes` writes the later passes before the pattern table is laid,
so their copies compete with the first pass's and grow the pulse table. This
runs on the finished song instead and costs nothing already there: a
subtune's swept voices get the loop written out once more, and a play of it
takes a copy carrying the second pass's pointers only where a pattern slot is
still free. A play that gets none keeps the first pass's pattern. No pointer
is laid that the first pass did not lay.

The slots go by `apply_pulse_phase`'s own rule: the start subtune's copies
first, then those serving the most rows inside the first
`PULSE_PHASE_WINDOW_SECONDS`, then the most rows at all, then play order. The
window is counted at the tune's own call rate: a CIA-timed subtune
(Human_Race, `speed` bit set) is called 59.996 times a second, so its
9856-row loop comes round at 164 s, inside the window.
"""
from __future__ import annotations

from typing import Dict, List, NamedTuple, Tuple

from .constants import CMD_SETPULSEPTR
from .pulse import (PACKED_PATTERN_LIMIT, packed_pattern_size,
                    parity_direction, pattern_rows)
from .pulse_dwell_ticks import _Order
from .pulse_resync import _rs_read


# Play calls a second on PAL: the vertical blank's, and CIA 1 timer A's at the
# KERNAL latch a PSID `speed` bit leaves it (`call_rate.py`, outside h2g).
VBI_HZ = 985248 / 19656
CIA_HZ = 985248 / 16422


class LapPlan(NamedTuple):
    """One voice's first two passes, by row counted from its orderlist's
    start: the pulse entry each planned row names."""
    rows: int                   # rows one pass through the orderlist holds
    first: Dict[int, int]       # row -> entry, the first pass
    second: Dict[int, int]      # row -> entry, the second
    later: Tuple[Dict[int, int], ...] = ()    # and each pass read after it


def read_lap_plans(laps: list, tracks: List[List[int]],
                   patterns: List[List[int]], index: dict,
                   parity: bool = False, nearest: bool = False
                   ) -> Dict[int, LapPlan]:
    """`collect_pulse_phases(laps=...)`'s per-position plans as rows, which
    the passes between the plan and the finished song leave alone; a voice
    whose second pass asks what its first does is left out. `parity`: the
    held staircase was laid, so a counter-0 note's entry is keyed by
    `parity_direction`, as `convert` rekeys its writes. `nearest`: a phase the
    table lays no entry for (Human_Race's fourth pass turns off the grid the
    first three keep) names the record's entry of the same direction whose
    width is least off, where it otherwise names none."""
    from ..patterns import GT_ORDER_RESTART, MAX_PATTERNS
    out: Dict[int, LapPlan] = {}
    laid: Dict[tuple, list] = {}
    for num, width, way in index:
        laid.setdefault((num, way), []).append(width)
    for ti, first, second, *rest in laps:
        starts: Dict[int, int] = {}
        at = 0
        for pos, b in enumerate(tracks[ti]):
            if b == GT_ORDER_RESTART:
                break
            if b < MAX_PATTERNS and b < len(patterns):
                starts[pos] = at
                at += len(pattern_rows(patterns[b]))

        def by_row(plan: dict, nearest: bool = nearest) -> Dict[int, int]:
            out: Dict[int, int] = {}
            for pos, rows in plan.items():
                for r, (num, ph) in rows.items():
                    way = (parity_direction(ph[1])
                           if parity and getattr(ph, "counter0", False)
                           else ph[1])
                    width = ph[0]
                    if nearest and (num, way) in laid:
                        width = min(laid[(num, way)],
                                    key=lambda w: (abs(w - ph[0]), w))
                    if pos in starts and (num, width, way) in index:
                        out[starts[pos] + r] = index[(num, width, way)]
            return out

        one, two = by_row(first, False), by_row(second, False)
        if any(one.get(row) != entry for row, entry in two.items()):
            out[ti] = LapPlan(at, by_row(first), by_row(second),
                              tuple(map(by_row, rest)))
    return out


def window_rows(row_calls: List[int], cia: List[bool],
                seconds: float) -> List[int]:
    """Rows of each subtune the first `seconds` hold, at `row_calls[g]` play
    calls a row and that subtune's call rate."""
    return [int(seconds * (CIA_HZ if fast else VBI_HZ) / max(1, calls))
            for calls, fast in zip(row_calls, cia)]


def lay_spare_laps(blob: bytes, plans: Dict[int, LapPlan], start_group: int,
                   window: List[int], log=None) -> bytes:
    """`blob` with the second pass of each planned voice's loop written out,
    as far as free pattern slots carry it (see the module docstring)."""
    from ..patterns import (GT_ORDER_RESTART, MAX_PATTERNS,
                            _carries_wide_sweep)
    from ..vibrato_phase import GT_MAX_SONG_LEN

    def declined(why: str) -> None:
        if log:
            log(f"Pulse spare laps........: {why}")

    song = _rs_read(blob)
    if song is None:
        declined("not a song it can write back; not laid")
        return blob
    voices: list = []
    pointers: Dict[int, set] = {}   # entry as planned -> entry as finished
    for ti, plan in sorted(plans.items()):
        if ti >= len(song.tracks):
            continue
        order = _Order(list(song.tracks[ti]), song.patterns, 0)
        total = sum(len(pattern_rows(song.patterns[b]))
                    for b, _, _ in order.plays)
        if not order.sound or total != plan.rows:
            declined(f"orderlist {ti} is not the {plan.rows} rows planned; "
                     "left to its first pass")
            continue
        for b, _, at in order.plays:
            body = song.patterns[b]
            for r in range(len(pattern_rows(body))):
                entry = plan.first.get(at + r)
                if entry is not None and body[4 * r + 2] == CMD_SETPULSEPTR:
                    pointers.setdefault(entry, set()).add(body[4 * r + 3])
        voices.append((ti, order, plan))
    renamed = {e: next(iter(q)) for e, q in pointers.items() if len(q) == 1}

    wanted: dict = {}           # a copy's bytes -> who plays it, what it buys
    laps: dict = {}
    for ti, order, plan in voices:
        track = song.tracks[ti]
        lap = order.plays[order.restart:]
        shift = order.plays[-1][1]
        length = track.index(GT_ORDER_RESTART)
        for _, at_shift, _ in lap:
            length += 1 + (at_shift != shift)
            shift = at_shift
        if length > GT_MAX_SONG_LEN:
            declined(f"orderlist {ti} would hold {length} entries; left to "
                     "its first pass")
            continue
        laps[ti] = (order, [b for b, _, _ in lap])
        for k, (b, _, at) in enumerate(lap):
            body = list(song.patterns[b])
            g, moved = ti // 3, []
            for r in range(len(pattern_rows(body))):
                entry = renamed.get(plan.second.get(at + r))
                if (entry is not None
                        and body[4 * r + 2] in (0, CMD_SETPULSEPTR)
                        and not _carries_wide_sweep(body, r)):
                    if (body[4 * r + 2], body[4 * r + 3]) != (CMD_SETPULSEPTR,
                                                              entry):
                        moved.append(at + r)
                    body[4 * r + 2], body[4 * r + 3] = CMD_SETPULSEPTR, entry
            if moved and packed_pattern_size(
                    pattern_rows(body)) <= PACKED_PATTERN_LIMIT:
                # Rows of the second pass count from the song's start as
                # `plan.rows + row`.
                inside = sum(plan.rows + row < window[g] for row in moved
                             ) if g < len(window) else 0
                want = wanted.setdefault(bytes(body), {
                    "other": True, "inside": 0, "rows": 0, "at": at,
                    "plays": []})
                want["other"] &= g != start_group
                want["inside"] += inside
                want["rows"] += len(moved)
                want["at"] = min(want["at"], at)
                want["plays"].append((ti, k))

    named = {b for t in song.tracks
             for b in t[:t.index(GT_ORDER_RESTART)] if b < MAX_PATTERNS}
    free = [b for b in range(len(song.patterns)) if b not in named]
    free += range(len(song.patterns), MAX_PATTERNS)
    slot = {bytes(p): b for b, p in enumerate(song.patterns) if b in named}
    changed: set = set()
    copies = plays = 0
    for key, want in sorted(wanted.items(), key=lambda kv: (
            kv[1]["other"], -kv[1]["inside"], -kv[1]["rows"], kv[1]["at"])):
        if key not in slot:
            if not free:
                continue
            at = free.pop(0)
            while at >= len(song.patterns):
                song.patterns.append(list(key))
            song.patterns[at] = list(key)
            slot[key] = at
            copies += 1
        for ti, k in want["plays"]:
            laps[ti][1][k] = slot[key]
            changed.add(ti)
            plays += 1
    if not changed:
        declined("no pattern slot for a second-pass play; not laid")
        return blob
    for ti in changed:
        order, bodies = laps[ti]
        track = song.tracks[ti]
        end = track.index(GT_ORDER_RESTART)
        entries = list(track[:end])
        shift = order.plays[-1][1]
        for b, (_, at_shift, _) in zip(bodies, order.plays[order.restart:]):
            if at_shift != shift:
                entries.append(at_shift)
                shift = at_shift
            entries.append(b)
        song.tracks[ti] = bytes(entries + [GT_ORDER_RESTART]) + track[end + 1:]
    if log:
        total = sum(len(w["plays"]) for w in wanted.values())
        log(f"Pulse spare laps........: {plays} of {total} second-pass "
            f"play(s) carry their own pulse pointers, in {copies} pattern "
            "copy(ies), on orderlist(s) "
            + ", ".join(str(t) for t in sorted(changed))
            + "; the rest keep the first pass's")
    return song.blob()

"""Thin a full pulse-phase table to the rows it has.

`collect_pulse_phases` plans a phase for EVERY note of a record that sweeps,
and `build_pulse_phase_table` lays table rows for each distinct
(width, direction) -- a set row, a ramp, a jump. A record on a fine lattice
asks for more rows than the whole table has: Mozart's instrument 3 (the
voice-2 workhorse, 7814 of 9026 pulse frames) walks 42 phases and wants 130
rows, so the table drops it to a static width and every one of its 645 notes
opens on the same width where the original's is anywhere on a 1344-wide band.

A note does not need the EXACT phase to sound right: an entry a lattice point
or two away leaves the width off by that distance until the next note re-enters
(a few frames), where no entry at all leaves it off by the distance from the
record's own seed. So where the table cannot hold every phase, each record
keeps the few phases that serve its notes best and every other planned note is
re-pointed at the nearest kept phase of its own direction.

`thin_plan` returns the plan with the writes rewritten onto kept phases.

THE OBJECTIVE (a chosen one, not a value read off the player): minimise the
total, over every planned note, of the width distance between the phase the
note is meant to enter and the kept phase of its own direction it is
re-pointed at. That is the width the note plays off by until its next entry,
so it is the quantity `|dPW|` over the pulse frames measures. Which phases a
record keeps is a weighted 1-D k-median (`_curve`), with a note's span (the
rows to the next note of its pattern) as the weight. What a kept phase COSTS is not modelled: it is the rows the table
builder itself lays for the record's kept set (`rows`, one call per record
and size), because what a phase costs depends on the layout and the record (a
shared-ramp chain, a lattice, a long ramp spelled as several rows), and a
flat three rows a phase gave Mozart's dense, long-played instrument 1 away
down to 8 of its 22 phases where the builder's own count keeps all 22. The rows are shared out by error removed per row actually
spent (`_allocate`), and the whole budget is the largest the table's own
builder accepts (`rows` on the joint set, found by bisection). No constant
here is tuned by a score: `FAR` is a sentinel.
"""
from typing import Callable, Dict, List, Optional, Tuple

from .constants import GT_FIRST_NOTE, GT_LAST_NOTE

FAR = 1 << 20   # a phase on the other direction: never the nearest kept one


def note_span(tracks: List[List[int]], patterns: List[List[int]],
              ti: int, pos: int, row: int) -> int:
    """Rows a note on pattern row `row` of orderlist entry `pos` sounds before
    the next note in the same pattern (or the pattern's end): the length of
    time its entry width is held, which is what makes a miss cost. 1 where
    the pattern is not there."""
    pat = patterns[tracks[ti][pos]] if tracks[ti][pos] < len(patterns) else []
    end = len(pat) // 4
    for r in range(len(pat) // 4):
        if pat[4 * r] == 0xFF:           # GT_END_PATTERN
            end = r
            break
    nxt = end
    for r in range(row + 1, end):
        if GT_FIRST_NOTE <= pat[4 * r] <= GT_LAST_NOTE:
            nxt = r
            break
    return max(1, nxt - row)


def _plain(ph) -> bool:
    """A (width, +/-1) sweep phase with nothing else riding on it."""
    return (len(ph) == 2 and ph[1] in (1, -1)
            and not getattr(ph, "counter0", False))


def _dist(p: tuple, q: tuple) -> int:
    if p[1] != q[1]:
        return FAR
    return abs(p[0] - q[0])


def _curve(items: List[Tuple[tuple, int]]) -> List[Tuple[int, List[tuple]]]:
    """[(error, kept phases)] for k = 1..len(items): the weighted k-median of
    the phases `items` ((phase, notes), sorted), the distance `_dist`."""
    n = len(items)
    ph = [p for p, _ in items]
    wt = [w for _, w in items]
    # cost[i][j]: the best single medoid for items i..j
    cost = [[0] * n for _ in range(n)]
    med = [[0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i, n):
            best = None
            for m in range(i, j + 1):
                c = sum(wt[t] * _dist(ph[t], ph[m]) for t in range(i, j + 1))
                if best is None or c < best[0]:
                    best = (c, m)
            cost[i][j], med[i][j] = best
    inf = float("inf")
    # dp[k][j]: the best cost of items 0..j with k medoids
    dp = [[inf] * n for _ in range(n + 1)]
    cut = [[0] * n for _ in range(n + 1)]
    for j in range(n):
        dp[1][j] = cost[0][j]
    for k in range(2, n + 1):
        for j in range(k - 1, n):
            for i in range(k - 1, j + 1):
                c = dp[k - 1][i - 1] + cost[i][j]
                if c < dp[k][j]:
                    dp[k][j], cut[k][j] = c, i
    out = []
    for k in range(1, n + 1):
        kept, j, kk = [], n - 1, k
        while kk >= 1:
            i = cut[kk][j] if kk > 1 else 0
            kept.append(ph[med[i][j]])
            j, kk = i - 1, kk - 1
        out.append((dp[k][n - 1], sorted(kept)))
    return out


def _allocate(curves: Dict[int, list], cost: Dict[int, List[int]],
              rows: int) -> Dict[int, int]:
    """{record: phases kept}: every record keeps one, then the step (to ANY
    larger kept set, so a cost that is not convex is not walked past) with the
    most error removed per row it costs, until `rows` are spent. `cost[n][k-1]`
    is the rows record n's kept set of k phases takes above its set of one."""
    keep = {n: 1 for n in curves}
    spent = 0
    while True:
        best = None
        for n, c in curves.items():
            k = keep[n]
            for j in range(k + 1, len(c) + 1):
                gain = c[k - 1][0] - c[j - 1][0]
                step = cost[n][j - 1] - cost[n][k - 1]
                if gain <= 0 or spent + max(step, 0) > rows:
                    continue
                ratio = gain / step if step > 0 else float("inf")
                if best is None or (ratio, gain) > best[0]:
                    best = ((ratio, gain), n, j, step)
        if best is None:
            return keep
        _, n, j, step = best
        keep[n] = j
        spent += max(step, 0)


def thin_plan(phases: dict, writes: list,
              rows: Callable[[dict], Optional[int]],
              log=None, span: Optional[Callable[[int, int, int], int]] = None
              ) -> Optional[tuple]:
    """(phases, writes) with every record's phases thinned to what the table
    holds, or None where thinning does not apply: the full plan already fits,
    or a record carries a hold or a counter-0 phase, or not even one phase a
    record fits. `rows(phases)` is the table rows the builder lays for a phase
    set, None where it keeps fewer than every record's entries."""
    if rows(phases) is not None:
        return None
    for n, ws in phases.items():
        if not all(_plain(p) for p in ws):
            return None
    count: Dict[int, Dict[tuple, int]] = {n: {} for n in phases}
    for (ti_, pos_, rws) in writes:
        for r_, (num, ph) in rws.items():
            if num in count:
                key = (ph[0], ph[1])
                w = span(ti_, pos_, r_) if span else 1
                count[num][key] = count[num].get(key, 0) + w
    curves = {}
    for n, ws in phases.items():
        items = sorted((p, max(1, count[n].get(p, 0))) for p in
                       {(p[0], p[1]) for p in ws})
        curves[n] = _curve(items)

    # What each kept set costs, asked of the builder: the record alone.
    cost: Dict[int, List[int]] = {}
    for n, c in curves.items():
        alone = [rows({n: set(kept)}) for _, kept in c]
        if alone[0] is None:
            return None
        cost[n] = [(r if r is not None else 1 << 20) - alone[0] for r in alone]

    def thinned(budget: int) -> dict:
        keep = _allocate(curves, cost, budget)
        return {n: set(curves[n][keep[n] - 1][1]) for n in phases}

    lo, hi = 0, sum(max(c) for c in cost.values())
    if rows(thinned(lo)) is None:
        return None
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if rows(thinned(mid)) is not None:
            lo = mid
        else:
            hi = mid - 1
    kept = thinned(lo)
    if log:
        log("Pulse phase thin........: table too small for every phase -- "
            + ", ".join(f"{n}: {len(kept[n])}/{len(curves[n])}"
                        for n in sorted(kept)) + " phase(s) kept")
    out = []
    for (ti, pos, rws) in writes:
        new = {}
        for r, (num, ph) in rws.items():
            k = kept.get(num)
            if not k:
                new[r] = (num, ph)
                continue
            near = min(k, key=lambda q: (_dist((ph[0], ph[1]), q), q))
            new[r] = (num, near)
        out.append((ti, pos, new))
    return {n: kept[n] for n in kept}, out

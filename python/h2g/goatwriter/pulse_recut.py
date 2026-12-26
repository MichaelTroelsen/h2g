"""Every pass of a loop's pulse phases the table holds, in patterns cut anew
(`pulse_phase_lap_recut`).

`pulse_lap` writes a loop's second pass into the pattern slots nothing else
took, and the first pass itself drops the copies the table has no slot for:
Human_Race's 208 patterns carry 53 of its 137 second-pass plays, and 114 notes
of the first pass read no width of their own. The table is full of short
patterns, though, not of rows: a phase copy is as long as the pattern it
copies, 32 rows in subtunes 1 and 2, where the table takes 128 rows
(`pulse_dwell.GT_MAX_PATTERN_ROWS`) and the packed player 256 bytes
(`pulse.PACKED_PATTERN_LIMIT`).

So here a planned voice's passes are written out in full, and patterns are
joined until the table and the orderlists hold them. A pattern is folded into
its neighbours where every play of it stands beside one on the same side: each
of them takes its rows. Where those neighbours are played nowhere else a
pattern is gone; where one of them is, its copy takes the place of the folded
one and the orderlist is shorter. Which rows a voice plays, and when, does not
change -- a pattern boundary has no sound -- so nothing is traded for the room.
Joining stops at the first table that fits.

**Which passes.** The passes are added one round at a time, each voice's
second before any voice's third, the start subtune's voices first within a
round, up to the last pass that starts inside `LAP_REACH_SECONDS`. One that
does not fit is left out and the voice stays at the passes it has.

**Where the orderlist's end goes.** To the pass whose widths the next one's are
least off, tick by tick in the player's own walk (`read_lap_widths`), not to
the first: Human_Race's voice 0 stands in its fourth pass 231 a tick off its
second, 548 off its first and 696 off its third (`lap_distance`).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Dict, List, NamedTuple, Optional, Set, Tuple

from .constants import CMD_SETPULSEPTR
from .pulse import PACKED_PATTERN_LIMIT, packed_pattern_size, pattern_rows
from .pulse_carry_stair import READ_BACK_SECONDS
from .pulse_dwell import GT_MAX_PATTERN_ROWS
from .pulse_dwell_ticks import _Order, walk_group
from .pulse_lap import CIA_HZ
from .pulse_resync import _rs_read

# The ten minutes a sweep is judged on (`pulse_carry_stair`): a pass that
# starts later takes no pattern from anything.
LAP_REACH_SECONDS = READ_BACK_SECONDS
# As play calls, at the faster of the two clocks.
LAP_REACH_TICKS = int(LAP_REACH_SECONDS * CIA_HZ)

Body = Tuple[tuple, ...]            # a pattern's (note, instr, cmd, data) rows


class CutVoice(NamedTuple):
    """One orderlist as plays: [(body number, transpose)], the play its end
    loops to, and whether its plays may be joined."""
    plays: List[Tuple[int, int]]
    restart: int
    free: bool


def read_lap_widths(laps: list, tracks, patterns, sims: dict,
                    tempos: List[int], start: list,
                    event_rows: Optional[dict]) -> Dict[int, List[list]]:
    """For each voice of `collect_pulse_phases(laps=...)`, the original's
    width on every tick of each pass handed over (None under a record that
    does not sweep)."""
    from ..patterns import GT_ORDER_RESTART
    rows: Dict[int, int] = {}
    for ti, *passes in laps:
        track = tracks[ti]
        end = track.index(GT_ORDER_RESTART)
        size = [len(pattern_rows(patterns[b])) if b < len(patterns) else 0
                for b in track[:end]]
        back = track[end + 1] if end + 1 < len(track) else 0
        rows[ti // 3] = max(rows.get(ti // 3, 0), sum(size)
                            + (len(passes) - 1) * sum(size[back:]))
    walks = {g: walk_group(g, tracks, patterns, sims, max(1, tempos[g]),
                           start[g], event_rows, n)
             for g, n in rows.items()}
    out: Dict[int, List[list]] = {}
    for ti, *passes in laps:
        out[ti] = [[] for _ in passes]
        for npass, _, _, _, _, ticks in walks[ti // 3][ti % 3]:
            if npass < len(passes):
                out[ti][npass] += [w for w, _ in ticks]
    return out


def lap_distance(a: list, b: list) -> float:
    """How far two passes' widths are apart, a tick; read from their ends, a
    first pass being the longer where the loop starts late."""
    off = [abs(x - y) for x, y in zip(reversed(a), reversed(b))
           if x is not None and y is not None]
    return sum(off) / len(off) if off else 0.0


def fold_patterns(voices: Dict[int, CutVoice], bodies: List[Body],
                  limit: int) -> Optional[Dict[int, CutVoice]]:
    """`voices` with patterns folded into their neighbours until at most
    `limit` are played and every orderlist holds its plays, new bodies
    appended to `bodies`; None where nothing is left to fold before that."""
    from ..vibrato_phase import GT_MAX_SONG_LEN
    number = {b: k for k, b in enumerate(bodies)}
    fits: Dict[Tuple[int, int], bool] = {}

    def joined(a: int, b: int) -> int:
        body = bodies[a] + bodies[b]
        if body not in number:
            number[body] = len(bodies)
            bodies.append(body)
        return number[body]

    def fit(a: int, b: int) -> bool:
        if (a, b) not in fits:
            body = bodies[a] + bodies[b]
            fits[a, b] = (len(body) <= GT_MAX_PATTERN_ROWS
                          and packed_pattern_size(body)
                          <= PACKED_PATTERN_LIMIT)
        return fits[a, b]

    while True:
        at: Dict[int, List[Tuple[int, int]]] = defaultdict(list)
        for ti, v in voices.items():
            for k, (b, _) in enumerate(v.plays):
                at[b].append((ti, k))
        if len(at) <= limit and all(
                _order_entries(v) <= GT_MAX_SONG_LEN
                for v in voices.values() if v.free):
            return voices
        best = None
        for b, plays in at.items():
            for side in (-1, 1):
                beside: Counter = Counter()
                for ti, k in plays:
                    v, j = voices[ti], k + side
                    # The play the orderlist's end comes back to opens one.
                    if (not v.free or not 0 <= j < len(v.plays)
                            or v.restart and max(j, k) == v.restart
                            or v.plays[j][1] != v.plays[k][1]):
                        break
                    n = v.plays[j][0]
                    if n == b or not (fit(n, b) if side < 0 else fit(b, n)):
                        break
                    beside[n] += 1
                else:
                    kept = sum(len(at[n]) > c for n, c in beside.items())
                    if kept > 1:
                        continue        # a pattern more, not one less
                    # The fewest rows copied first: it leaves the most room
                    # for the next.
                    key = (kept, len(bodies[b]) * len(plays), b, side)
                    if best is None or key < best:
                        best = key
        if best is None:
            return None
        _, _, b, side = best
        after: Dict[int, CutVoice] = {}
        for ti, v in voices.items():
            plays, k, back = [], 0, v.restart
            while k < len(v.plays):
                here, shift = v.plays[k]
                nxt = v.plays[k + 1][0] if k + 1 < len(v.plays) else None
                if nxt is not None and b == (nxt if side < 0 else here):
                    plays.append((joined(here, nxt), shift))
                    back -= k < v.restart
                    k += 1
                else:
                    plays.append((here, shift))
                k += 1
            after[ti] = v._replace(plays=plays, restart=back)
        voices = after


def _order_entries(v: CutVoice) -> int:
    """Orderlist bytes `v` takes before its restart marker."""
    from ..patterns import GT_TRANSPOSE_UP
    shifts = [GT_TRANSPOSE_UP] + [s for _, s in v.plays]
    return len(v.plays) + sum(a != b for a, b in zip(shifts, shifts[1:]))


def _track(v: CutVoice, slot: Dict[int, int]) -> bytes:
    """The orderlist's bytes."""
    from ..patterns import GT_ORDER_RESTART, GT_TRANSPOSE_UP
    out: List[int] = []
    shift, back = GT_TRANSPOSE_UP, 0
    for k, (b, s) in enumerate(v.plays):
        if k == v.restart:
            back = len(out)
        if s != shift:
            out.append(s)
            shift = s
        out.append(slot[b])
    return bytes(out + [GT_ORDER_RESTART, back])


class _Laps(NamedTuple):
    """An orderlist's plays, (pattern, transpose, row in the pass), as the
    passes the plan counts."""
    first: list                 # the first pass
    loop: list                  # any later one
    tail: list                  # from a pass's end to play `rejoin` of `first`
    rejoin: int


def _split_passes(order: _Order, rows: int, patterns) -> Optional[_Laps]:
    """`order` as passes of `rows` rows, or None where it is not made of
    them. A pass that wrote a song's opening patterns apart from their repeats
    leaves the repeats at the orderlist's end and loops to the play behind the
    openings (Hunter_Patrol: 3727 rows, of which 127 are played once): those
    rows open the second pass."""
    size = [len(pattern_rows(patterns[b])) for b, _, _ in order.plays]
    total, before = sum(size), sum(size[:order.restart])
    if total == rows:
        return _Laps(order.plays, order.plays[order.restart:], [],
                     order.restart)
    cut = next((k for k, (_, _, at) in enumerate(order.plays) if at == rows),
               None)
    if total - before != rows or cut is None or cut < order.restart:
        return None
    tail = [(b, s, at - rows) for b, s, at in order.plays[cut:]]
    return _Laps(order.plays[:cut], tail + order.plays[order.restart:cut],
                 tail, order.restart)


def lay_recut_laps(blob: bytes, plans: dict, widths: Dict[int, List[list]],
                   start_group: int, limit: int, log=None
                   ) -> Tuple[bytes, Set[int]]:
    """(`blob` with the planned voices' passes written out, the voices they
    were written for). `plans` are `pulse_lap.LapPlan`s, `widths` what
    `read_lap_widths` read for them."""
    from ..patterns import (GT_ORDER_RESTART, GT_REPEAT,
                            _carries_wide_sweep)
    from ..vibrato_phase import GT_MAX_SONG_LEN

    def say(what: str) -> None:
        if log:
            log(f"Pulse lap recut.........: {what}")

    song = _rs_read(blob)
    if song is None:
        say("not a song it can write back; not laid")
        return blob, set()
    bodies: List[Body] = []
    number: Dict[Body, int] = {}

    def add(rows) -> int:
        body = tuple(tuple(r) for r in rows)
        if body not in number:
            number[body] = len(bodies)
            bodies.append(body)
        return number[body]

    size = len(song.patterns)
    own = [add(pattern_rows(p)) for p in song.patterns]
    once: Dict[int, CutVoice] = {}
    orders: Dict[int, _Order] = {}
    pinned: Set[int] = set()        # orderlists kept to the byte
    for ti, t in enumerate(song.tracks):
        names = [b for b in t[:t.index(GT_ORDER_RESTART)] if b < GT_REPEAT]
        order = _Order(list(t), song.patterns, 0) if all(
            b < size for b in names) else None
        if order is not None and order.sound and order.plays:
            once[ti] = CutVoice([(own[b], s) for b, s, _ in order.plays],
                                order.restart, True)
        # A list its repeats made short may not hold its plays one by one.
        if ti in once and _order_entries(once[ti]) <= GT_MAX_SONG_LEN:
            orders[ti] = order
        else:
            pinned.add(ti)
            once[ti] = CutVoice([(own[b], 0) for b in names if b < size], 0,
                                False)

    # The entry each planned row names, as the finished table numbers it.
    pointers: Dict[int, set] = {}
    for ti, plan in plans.items():
        if ti not in orders:
            continue
        for b, _, at in orders[ti].plays:
            for r, row in enumerate(pattern_rows(song.patterns[b])):
                entry = plan.first.get(at + r)
                if entry is not None and row[2] == CMD_SETPULSEPTR:
                    pointers.setdefault(entry, set()).add(row[3])
    renamed = {e: next(iter(q)) for e, q in pointers.items() if len(q) == 1}

    wanted: List[int] = []
    split: Dict[int, _Laps] = {}
    for ti, plan in plans.items():
        got = (_split_passes(orders[ti], plan.rows, song.patterns)
               if ti in orders else None)
        if got is None:
            say(f"orderlist {ti} is not the {plan.rows} rows planned; left "
                "as it is")
            continue
        wanted.append(ti)
        split[ti] = got
    wanted.sort(key=lambda ti: (ti // 3 != start_group, ti))
    named = {ti: (plans[ti].first, plans[ti].second, *plans[ti].later)
             for ti in wanted}

    passes: Dict[tuple, list] = {}      # (voice, pass, part) -> plays

    def play_pass(ti: int, n: int, part: str = "") -> list:
        part = part or ("loop" if n else "first")
        if (ti, n, part) not in passes:
            got = []
            for b, shift, at in getattr(split[ti], part):
                body = song.patterns[b]
                rows = [list(row) for row in pattern_rows(body)]
                for r, row in enumerate(rows):
                    entry = renamed.get(named[ti][n].get(at + r))
                    if (entry is not None and row[2] in (0, CMD_SETPULSEPTR)
                            and not _carries_wide_sweep(body, r)):
                        row[2:] = [CMD_SETPULSEPTR, entry]
                fitting = packed_pattern_size(rows) <= PACKED_PATTERN_LIMIT
                got.append((add(rows) if fitting else own[b], shift))
            passes[ti, n, part] = got
        return passes[ti, n, part]

    back: Dict[Tuple[int, int], int] = {}       # (voice, passes) -> pass

    def written(ti: int, laps: int) -> CutVoice:
        plays = [p for n in range(laps) for p in play_pass(ti, n)]
        if (ti, laps) not in back:
            read = widths[ti]
            back[ti, laps] = min(range(laps), key=lambda n: (
                lap_distance(read[laps], read[n]), n))
        n, parts = back[ti, laps], split[ti]
        if n == 0:
            return CutVoice(plays + play_pass(ti, 0, "tail"), parts.rejoin,
                            True)
        return CutVoice(plays, len(parts.first) + (n - 1) * len(parts.loop),
                        True)

    def lay(laps: Dict[int, int]) -> Optional[Dict[int, CutVoice]]:
        return fold_patterns(
            {ti: written(ti, laps[ti]) if ti in laps else v
             for ti, v in once.items()}, bodies, limit)

    laps: Dict[int, int] = {}
    laid: Optional[Dict[int, CutVoice]] = None
    # The last plan read is only there to say where the one before it goes.
    most = {ti: min(len(named[ti]), len(widths[ti])) - 1 for ti in wanted}
    going = [ti for ti in wanted if most[ti] >= 2]
    n = 2
    while going:
        got = lay({**laps, **{ti: n for ti in going}})
        if got is not None:
            laps.update((ti, n) for ti in going)
            laid = got
        else:
            for ti in list(going):
                got = lay({**laps, ti: n})
                if got is None:
                    going.remove(ti)
                else:
                    laps[ti], laid = n, got
        n += 1
        going = [ti for ti in going if most[ti] >= n]
    if laid is None:
        say("no voice's second pass fits the pattern table; not laid")
        return blob, set()
    # What the song has keeps its place in the table's order.
    used = sorted({b for v in laid.values() for b, _ in v.plays})
    slot = {b: k for k, b in enumerate(used)}
    before = len({b for v in once.values() for b, _ in v.plays})
    for ti, t in enumerate(song.tracks):
        end = t.index(GT_ORDER_RESTART)
        song.tracks[ti] = (_track(laid[ti], slot) if ti not in pinned else
                           bytes(slot[own[b]] if b < GT_REPEAT else b
                                 for b in t[:end]) + t[end:])
    song.patterns = [[x for row in bodies[b] for x in row] + [0xFF, 0, 0, 0]
                     for b in used]
    out = song.blob()
    if _rs_read(out) is None:
        say("the song does not read back; not laid")
        return blob, set()
    say("; ".join(f"orderlist {ti} holds {k} passes, its end goes to pass "
                  f"{back[ti, k] + 1}" for ti, k in sorted(laps.items()))
        + f"; {before} pattern(s) before, {len(used)} after")
    return out, set(laps)

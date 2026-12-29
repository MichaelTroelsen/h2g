"""A loop's later passes written out for `vibrato_rows`.

**What the player does.** Nothing resets the vibrato's counter, a tune's own
loop included, so a pass opens wherever the one before it left the counter.
Deep_Strike's voice 0 opens its passes at (3, down), (1, up) and (0, down);
Delta's twelfth subtune at (4, down), then (1, down) and (1, up) in turn;
Dragons_Lair_Part_II's voice 1 comes round once in six passes. Of the frames
that vibrate the second pass stands where the first did on none of
Deep_Strike's voice 0, W_A_R_Preview's or Delta's.

**What a row says.** One count of the counter. The rows of the first pass,
replayed, are the player's depth in another phase, further from it than the
shallow vibrato they replaced.

**What is written.** Each pass that opens inside `LAP_REACH_SECONDS`, as plays
of the same patterns, until one repeats an earlier pass frame for frame: the
orderlist's end goes back to that one. A swing of a later pass is then a swing
like any other to `vibrato_rows`, which lays the ones the format has room for
and leaves the rest as they were. Where no pass repeats inside the reach the end
goes to the pass the next one stands nearest, and nothing is laid behind it.

A song whose loop comes round in phase (Chain_Reaction), opens behind the
reach (Knucklebusters' first subtune) or holds no vibrato (Zoolook, parked on
a silent pattern) is left as it is.
"""
from __future__ import annotations

import dataclasses
from typing import Dict, List, Optional, Set, Tuple

from ..detect import Detection
from ..sidfile import SidFile
from .pulse_recut import LAP_REACH_SECONDS
from .pulse_resync import _RsSong, _rs_clock

# False replays the first pass (tests/test_vibrato_row_laps.py).
LATER_PASSES = True
LAP_REACH_FRAMES = LAP_REACH_SECONDS * 50           # PAL


@dataclasses.dataclass
class _VlSong(_RsSong):
    """A song with orderlists longer than the format's. What reads the blob
    reads its patterns, which are those of the song it was made from."""
    short: Optional[_RsSong] = None
    # Where a written-out track's end goes: a byte does not hold it.
    restarts: Dict[int, int] = dataclasses.field(default_factory=dict)
    # The tracks whose passes do not come round inside the reach: nothing is
    # laid behind it.
    open_ended: Set[int] = dataclasses.field(default_factory=set)

    def blob(self) -> bytes:
        return self.short.blob()


def _vl_loop(song: _RsSong, t: int) -> Optional[Tuple[int, int]]:
    """(rows of a lap of track `t`, rows of its loop)."""
    from ..patterns import GT_ORDER_RESTART
    track = song.tracks[t]
    end = track.find(GT_ORDER_RESTART)
    if end < 0 or end + 1 >= len(track):
        return None
    sizes = [(i, len(rows)) for i, _p, _k, rows in song.plays(t)]
    return (sum(n for _i, n in sizes),
            sum(n for i, n in sizes if i >= track[end + 1]))


def _vl_track(track: bytes, passes: int) -> bytes:
    """`track` with its loop written `passes` times."""
    from ..patterns import GT_ORDER_RESTART
    end = track.index(GT_ORDER_RESTART)
    loop = track[track[end + 1]:end]
    return bytes(track[:end] + loop * (passes - 1) + track[end:])


def _vl_passes(lane, first: int, per: int) -> List[list]:
    """The counter on every frame of each pass of a voice's loop, row by row;
    None on a row that does not vibrate."""
    rows: List[object] = [None] * len(lane[0].lane)
    for s in lane:
        k = 0
        for x in range(s.a, s.b):
            size = s.lane[x].length
            rows[x] = tuple(s.states[k:k + size]) if s.byte else size
            k += size
    return [rows[a:a + per] for a in range(first, len(rows) - per + 1, per)]


def _vl_apart(a: list, b: list) -> int:
    """Steps two passes' counters stand apart, over their frames."""
    return sum(abs(p[0] - q[0]) for x, y in zip(a, b)
               if isinstance(x, tuple) and isinstance(y, tuple)
               for p, q in zip(x, y))


def _vl_cut(passes: List[List[list]], reach: int) -> Tuple[int, int, bool]:
    """(passes to write, the one the end goes to, whether the next is that one
    frame for frame) for voices that come round together, `passes[v][j]` being
    voice `v`'s pass `j`."""
    count = min(map(len, passes))
    for p in range(1, count):
        for j in reversed(range(p)):
            if all(voice[p] == voice[j] for voice in passes):
                return p, j, True
        if p >= reach:
            break
    p = min(reach, count - 1)
    apart = [sum(_vl_apart(voice[p], voice[j]) for voice in passes)
             for j in range(p)]
    return p, min(range(p), key=lambda j: (apart[j], -j)), False


def later_passes(song: _RsSong, sid: SidFile, det: Detection, m: int
                 ) -> _RsSong:
    """`song` with the loops written out that come back to the counter at
    another count (module docstring); `song` itself where none does."""
    from .vibrato_resync import _vr_lanes, _vr_note
    lanes = _vr_lanes(song, sid, det, m) if LATER_PASSES else None
    if lanes is None:
        return song
    out = _VlSong(song.head, list(song.tracks), song.records, song.tables,
                  song.patterns, short=song)
    plans = []
    patches = (getattr(det, "clock_patches", None) or {}).get("patches", {})
    for sub in range(len(song.tracks) // 3):
        voices = range(3 * sub, 3 * sub + 3)
        loops = [_vl_loop(song, t) for t in voices]
        sings = [t for t, loop in zip(voices, loops) if loop and any(
            s.byte and s.b > loop[0] - loop[1] and _vr_note(s.lane[s.a])
            for s in lanes[t])]
        if not sings or None in loops or any(patches.get(t) for t in voices):
            continue
        need = max(rows for rows, _per in loops)
        while True:
            clock = _rs_clock(sid, det, song, sub, need)
            if clock is None or clock[-1] >= LAP_REACH_FRAMES:
                break
            need *= 2
        if clock is None:
            continue
        need = next(x for x, f in enumerate(clock)
                    if f >= LAP_REACH_FRAMES)
        # The passes that open inside the reach.
        wanted = [1 + max(0, -(-(need - rows) // per)) for rows, per in loops]
        if max(wanted[t - 3 * sub] for t in sings) < 2:
            continue
        for t, n in zip(voices, wanted):
            out.tracks[t] = _vl_track(song.tracks[t], n + 1)
        plans.append((sub, voices, loops, sings, wanted))
    read = _vr_lanes(out, sid, det, m) if plans else None
    if read is None:
        return song
    for sub, voices, loops, sings, wanted in plans:
        passes = {t: _vl_passes(read[t], loop[0] - loop[1], loop[1])
                  for t, loop in zip(voices, loops) if t in sings}
        together = len(set(loops)) == 1
        cuts = {}
        for group in ([list(voices)] if together else [[t] for t in voices]):
            heard = [passes[t] for t in group if t in passes]
            n = wanted[group[0] - 3 * sub]
            p, j, closed = _vl_cut(heard, n) if heard else (n, n - 1, True)
            for t in group:
                cuts[t] = p, j, closed
        if all(cuts[t][:2] == (1, 0) for t in sings):
            for t in voices:
                out.tracks[t] = song.tracks[t]
            continue
        for t, loop, n in zip(voices, loops, wanted):
            p, j, closed = cuts[t]
            if not together:
                # Each hears the others' tempos to the reach, not behind it.
                j = min(j + (n - j) % (p - j), n - 1) if closed else j
                p, closed = n, False
            out.tracks[t] = _vl_track(song.tracks[t], p)
            track = song.tracks[t]
            end = len(track) - 2
            out.restarts[t] = track[-1] + j * (end - track[-1])
            if not closed:
                out.open_ended.add(t)
    return out if out.restarts else song

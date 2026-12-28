"""A looping voice's orderlist filled with as much of its next pass as it holds
(`convert(pass_fill)`).

The player's skip counter, its bit-$10 pitch cell and its vibrato counter run
free over the restart, so the second pass of a loop takes its long rows and its
pitch phases elsewhere than the first. `regrid_passes` writes voice 0's loop
out whole passes at a time, which a loop of more than half an orderlist never
gets: Bangkok_Knights' 143 bytes are 6336 rows against a 112-row schedule, 7
passes to close, and 254 bytes hold one. Its second pass (from 383 s) then
replays the first pass's.

A restart need not go to the head of a pass. The loop is a ring, and an
orderlist `L` entries long that plays the ring from its head plays the same
music for ever if it restarts exactly one lap before its end. So the spare
bytes are filled with the head of the next pass, and everything that reads the
orderlist from here on (the long rows, the pitch and vibrato phases) meets that
stretch as rows of its own, at the counters' own place.
"""
from typing import List

from .goatwriter.constants import MAX_TRACK_LEN
from .patterns import (GT_COMMAND_FLOOR, GT_ORDER_RESTART, GT_REPEAT,
                       GT_TRANSPOSE_DOWN, GT_TRANSPOSE_UP)
from .regrid_passes import _sounds


def _transpose_after(entries: List[int], start: int) -> int:
    """The transpose entry in force after `entries`, `start` before them."""
    for entry in entries:
        if GT_TRANSPOSE_DOWN <= entry < GT_ORDER_RESTART:
            start = entry
    return start


def filled_track(track: List[int], room: int = MAX_TRACK_LEN - 1
                 ) -> List[int]:
    """`track` with the head of its restart loop written again up to `room`
    bytes, restarting one lap before the end; `track` where nothing fits.

    A `$Dn P` repeat is charged the `n` bytes it takes written out, which is
    what a pass that gives its plays different clones makes of it, and is never
    cut from its pattern. Nor is a transpose from the entry after it: the
    stretch ends on a pattern."""
    if GT_ORDER_RESTART not in track:
        return list(track)
    stop = track.index(GT_ORDER_RESTART)
    if stop + 1 >= len(track):
        return list(track)
    back = track[stop + 1]
    body = track[back:stop]
    if (back >= stop or body[-1] >= GT_COMMAND_FLOOR
            or (back and GT_REPEAT <= track[back - 1] < GT_TRANSPOSE_DOWN)):
        return list(track)

    def wide(entries: List[int]) -> int:
        return len(entries) + sum(max(e - GT_REPEAT - 1, 0) for e in entries
                                  if GT_REPEAT <= e < GT_TRANSPOSE_DOWN)

    # The loop must be entered on one transpose from both sides: the head of
    # the song and its own end.
    enter = _transpose_after(track[:back], GT_TRANSPOSE_UP)
    if (_transpose_after(body, enter) != enter
            and not GT_TRANSPOSE_DOWN <= body[0] < GT_ORDER_RESTART):
        return list(track)
    free, more = room - wide(track), 0
    while more < len(body):
        end = next(i for i in range(more, len(body))
                   if body[i] < GT_COMMAND_FLOOR) + 1
        if wide(body[:end]) > free:
            break
        more = end
    if not more:
        return list(track)
    return track[:stop] + body[:more] + [GT_ORDER_RESTART, back + more]


def fill_passes(tracks: List[List[int]], patterns: List[List[int]],
                log=None) -> int:
    """`filled_track` over every orderlist of each subtune whose loop holds a
    note (a tune parked on silence has no second pass), in place. The voices
    loop by themselves, each on its own orderlist, so each takes what it has
    room for. Returns the orderlists changed."""
    changed = 0
    for k in range(len(tracks) // 3):
        if not _sounds(patterns, tracks[3 * k:3 * k + 3]):
            continue
        for ti in range(3 * k, 3 * k + 3):
            got = filled_track(tracks[ti])
            if got == tracks[ti]:
                continue
            if log:
                log(f"Pass fill...............: track {ti:02X} plays on into "
                    f"its next pass ({len(tracks[ti])} -> {len(got)} bytes)")
            tracks[ti] = got
            changed += 1
    return changed

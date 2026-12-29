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

**No further than the long rows' clones go** (`trim_fill`). Each play that
holds a long row the original's skip counter puts there takes a pattern of its
own, and a play the 208 numbers have none for is a frame short for good:
Nemesis_the_Warlock filled to the brim left 40 plays without theirs, all past
the eleventh minute, and lost 62 frames on every lap from there on, where the
unfilled song keeps within one frame for ever.
"""
from typing import Callable, List, Optional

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


def filled_track(track: List[int], room: int = MAX_TRACK_LEN - 1,
                 laps: bool = False) -> List[int]:
    """`track` with the head of its restart loop written again up to `room`
    bytes, restarting one lap before the end; `track` where nothing fits.

    A `$Dn P` repeat is charged the `n` bytes it takes written out, which is
    what a pass that gives its plays different clones makes of it, and is never
    cut from its pattern. Nor is a transpose from the entry after it: the
    stretch ends on a pattern. `laps` lets a loop shorter than the room go
    round more than once."""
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
    free = room - wide(track)
    # `laps`: Thundercats' voice 0 holds 2.8 of its laps, and the bit-$10
    # phase of a note is another in each.
    more: List[int] = []
    while True:
        at = len(more) % len(body)
        end = next(i for i in range(at, len(body))
                   if body[i] < GT_COMMAND_FLOOR) + 1
        if wide(more + body[at:end]) > free:
            break
        more += body[at:end]
        if len(more) == len(body) and not laps:
            break
    if not more:
        return list(track)
    return track[:stop] + more + [GT_ORDER_RESTART, back + len(more)]


def _shorter(track: List[int], less: int) -> List[int]:
    """A filled `track` without the last `less` entries of its fill: it
    restarts that much earlier, one lap before its new end."""
    stop = track.index(GT_ORDER_RESTART)
    return (track[:stop - less] + [GT_ORDER_RESTART, track[stop + 1] - less]
            + track[stop + 2:])


def trim_fill(track: List[int], added: int,
              short: Callable[[List[int]], int]) -> List[int]:
    """`track`, whose last `added` entries are `fill_passes`' own, cut back to
    the longest fill `short` finds no play wanting in (`short` answers how many
    plays a given orderlist leaves without a pattern), or to none of it. It
    still ends on a pattern, so a repeat and a transpose keep theirs."""
    if not short(track):
        return track
    stop = track.index(GT_ORDER_RESTART)
    cuts = [less for less in range(1, added + 1)
            if less == added or track[stop - less - 1] < GT_COMMAND_FLOOR]
    low, high = 0, len(cuts) - 1        # the walk is in order: shorter wants
    while low < high:                   # no more than longer does
        mid = (low + high) // 2
        if short(_shorter(track, cuts[mid])):
            low = mid + 1
        else:
            high = mid
    return _shorter(track, cuts[low])


def fill_passes(tracks: List[List[int]], patterns: List[List[int]],
                log=None, added: Optional[dict] = None,
                laps: bool = False) -> int:
    """`filled_track` over every orderlist of each subtune whose loop holds a
    note (a tune parked on silence has no second pass), in place. The voices
    loop by themselves, each on its own orderlist, so each takes what it has
    room for. Returns the orderlists changed; `added` receives the entries
    each was given, by track number. `laps` is `filled_track`'s."""
    changed = 0
    for k in range(len(tracks) // 3):
        if not _sounds(patterns, tracks[3 * k:3 * k + 3]):
            continue
        for ti in range(3 * k, 3 * k + 3):
            got = filled_track(tracks[ti], laps=laps)
            if got == tracks[ti]:
                continue
            if log:
                log(f"Pass fill...............: track {ti:02X} plays on into "
                    f"its next pass ({len(tracks[ti])} -> {len(got)} bytes)")
            if added is not None:
                added[ti] = len(got) - len(tracks[ti])
            tracks[ti] = got
            changed += 1
    return changed

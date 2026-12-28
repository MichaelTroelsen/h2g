"""A later lap's pattern that finds its own width.

`pulse_dwell_laps` plays a later lap with the patterns there is room for, the
width carried from one to the next. A lap's own pattern names each turn where
the original turns and no width, the voice before it being where the original
is; after a pattern of another lap it is not, and the own pattern keeps what
is left of the difference to its end. On Mozart most of what one could take
away was lost like that, and the search left such places alone.

Here a lap's pattern is said over: the same rows, and of the commands the
pulse table already has the ones that bring the width nearest to that lap's
own, tick by tick -- a loop, a way and, where the voice comes to a record, a
width (`say_lap`). It asks no table row, and what it plays hangs on nothing
before it.
"""
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from .pulse_dwell_laps import UNHEARD, WIDTHS


class Said(NamedTuple):
    """The entry each row names (None: none) and the distance, summed."""
    entries: list
    cost: int


def say_lap(rows: Sequence, ways: Callable, default: dict, least: int,
            most: int) -> Optional[Said]:
    """The commands for `rows` (`pulse_dwell._Row`, None off a sweep) that
    bring the width nearest to the rows' own, from an unknown one.

    `ways(row)` is, for up and for down, (the entry that goes on with the
    width there is, None where the table has none; the entries that set one).
    A width is set only where the record it is read from comes on or the voice
    has none yet: the player jumps nowhere else. `least` and `most` are the
    voice's own range."""
    blank = (most - least) // 3     # two widths that know nothing of another
    # {(width, way, the record whose loop is held): (distance, before, entry)}
    paths: Dict[tuple, tuple] = {(None, 1, None): (0, None, None)}
    trail: List[Dict[tuple, tuple]] = []
    for x in rows:
        new: Dict[tuple, tuple] = {}
        if x is None:
            for state, (far, _, _) in paths.items():
                after = (None, state[1], None)
                if after not in new or far < new[after][0]:
                    new[after] = (far, state, None)
            trail.append(new)
            paths = new
            continue
        both = ways(x) if x.free else ()
        step = x.loop.step if x.moves else 0
        for state, (far, _, _) in paths.items():
            width, sign, held = state
            named = x.note or not x.moves or held != x.num
            can: list = []
            for way, (plain, sets) in zip((1, -1), both):
                if way == sign and not named:
                    can.append((way, None))
                elif plain is not None:
                    can.append((way, plain))
                if width is None or held != x.num:
                    can += [(way, e) for e in sets]
            if not can:
                own = default.get(x.num) if x.note else None
                can = [(own.loop.sign if own else sign, None)]
            for way, e in can:
                if e is not None and e.width is not None:
                    at = e.width
                elif width is None:
                    at = None
                else:
                    at = width + way * step
                if at is None:
                    off = blank
                elif not least <= at <= most:
                    continue
                else:
                    off = abs(at - x.width)
                    off = off if off <= UNHEARD else WIDTHS - off
                after = (at, way, x.num if x.free or not named else None)
                old = new.get(after)
                if old is None or far + off < old[0]:
                    new[after] = (far + off, state, e)
        if not new:
            return None
        trail.append(new)
        paths = new
    state = min(paths, key=lambda s: (paths[s][0], s[0] or 0, s[1]))
    cost, out = paths[state][0], []
    for new in reversed(trail):
        _, before, e = new[state]
        out.append(e)
        state = before
    return Said(out[::-1], cost)

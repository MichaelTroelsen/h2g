"""The later laps of `pulse_dwell`, pattern by pattern, with the width carried.

`pulse_dwell._choose_blocks` plays a later lap with stored BLOCKS: what lies
between two rows on which every lap sets a width, whole, so that any lap's
block can stand in for any other's. Mozart's voice 2 goes 3168 ticks
between two such rows: twenty-seven patterns that change lap together or
not at all.

None of that is needed. A command moves the pointer and not the width, so a
pattern played after one of another lap goes on from the width that one left,
and what it plays is known: its own steps, from there. So each pattern of a
later lap is any stored one of the same rows, and the width it is entered on
is carried from pattern to pattern to the next one that sets it
(`LapVoice.parse`, the nearest way through the laps, `STATES` widths kept). A
turn a pattern makes too late for one lap is made good by one that turns too
early.

What a stored pattern can stand for is then a matter of rows, not of place:
the same rows elsewhere in the lap serve as well, from a tick of the same
place in the loops' period.

The distance is `pulse_dwell`'s: our width to the original's own register,
summed over ticks. No scored column enters it, and the ticks before `window`
are left as they are.

Mozart's ten minutes are 427 patterns in the fewest a lap goes in, and only 97
without their pulse commands: 330 are there for where the loops turn. Five are
another one transposed and one another one but for a width. So what can be
shared is not a matter of finding equal ones but of what each merge costs, and
`fill_laps` spends the 60 patterns the window leaves by that: one price a
pattern for all the voices, each voice buying what takes more distance away
than it costs (`price_laps`), and the price where they fill the file. Laps
that play a place with one pattern pay for it once. A pattern can be bought as
the lap has it or said over with a width of its own (`pulse_dwell_said`), so
that it is worth its price behind any other.

Mozart's three voices stood $113, $140 and $B9 a tick off past the third
minute under the blocks and $FE, $121 and $A2 under an exchange of one stretch
at a time (`carry_laps`, still what a song takes whose first minutes do not
play its later laps); they stand $9A, $12E and $91 off, in the same 208
patterns, a seventh less in all.

What is left is the format's. The player's counter runs on by itself, a step
on every tick but the one that fetches; a pulse program that turned by itself
would too, but a note holds it for one CALL of a tick's three (player.s
`mt_loadregswaveonly`), so it runs ahead by two thirds of a step a note, and a
command that set it right would have to know where it is.
"""
from collections import Counter
from itertools import combinations
from typing import Dict, FrozenSet, List, NamedTuple, Optional, Tuple

WIDTHS = 0x1000                    # the width register's range
UNHEARD = WIDTHS // 2              # as far as two widths can be apart
# A tick on a width the original's voice never has (at $000 or $FFF there is no
# pulse at all) counts for as much as a whole pattern can be off.
OUTSIDE = 128 * UNHEARD
STATES = 2       # widths kept at the end of a pattern: eight choose the same
# How many patterns in a row an exchange writes. A record holds a voice for
# many of them; a longer stretch is reached by several exchanges.
STRETCHES = (1, 2, 4, 8)
# `price_laps`: the ways through a lap kept, the patterns bought at one place;
# `fill_laps`: the prices tried, each halving what is left between two.
WAYS = 16
BUYS = 2
PRICES = 12


class Tick(NamedTuple):
    """What a voice's row does to the pulse: the signed step the loop it names
    takes (None: goes on with the loop it is on), the step's size on a tick
    that moves, and the width set. `width` is the original's own."""
    sign: Optional[int]
    move: int
    sets: Optional[int]
    width: int


class _Way(NamedTuple):
    """A pattern entered with the loop going one way: per tick (relative to
    the width it is entered on, the width), one of them None, or both on a
    record that does not sweep; the way the loop goes at the end, and what is
    left of the width: as a tick."""
    ticks: tuple
    sign: int
    left: tuple


def _way(ticks: List[Optional[Tick]], sign: int) -> _Way:
    rel: Optional[int] = 0
    at: Optional[int] = None
    out = []
    for x in ticks:
        if x is None:                    # its own pulse program
            rel = at = None
            out.append((None, None))
            continue
        if x.sign is not None:
            sign = x.sign
        if at is not None:
            at = (at + sign * x.move) % WIDTHS
        elif rel is not None:
            rel += sign * x.move
        if x.sets is not None:
            rel, at = None, x.sets
        out.append((rel, at))
    return _Way(tuple(out), sign, (rel, at))


class LapVoice:
    """One voice's laps, cut at the same rows in each: the ticks of the song
    (`Tick`, None off a sweep) and its rows, a tuple of bytes a tick with the
    pulse commands in, and the rows as they were without them."""

    def __init__(self, ti: int, cuts: List[int], laps: int,
                 ticks: List[Optional[Tick]], song: List[bytes],
                 plain: List[tuple], period: int, window: float):
        lap = cuts[-1]
        self.ti = ti
        self.places = [(k * lap + a, k * lap + b) for k in range(laps)
                       for a, b in zip(cuts, cuts[1:])]
        self.laps = laps
        self.ticks = ticks
        heard = [x.width for x in ticks if x is not None]
        self.least, self.most = min(heard), max(heard)
        self.own = [b"".join(song[a:b]) for a, b in self.places]
        self.first = sum(a < window for a, _ in self.places)
        # {rows it is made of: {the pattern: its two ways}}
        same: Dict[tuple, Dict[bytes, Tuple[_Way, _Way]]] = {}
        self.serves: List[Dict[bytes, Tuple[_Way, _Way]]] = []
        for (a, b), own in zip(self.places, self.own):
            key = (tuple(plain[a:b]), a % period)
            pool = same.setdefault(key, {})
            if own not in pool:
                pool[own] = (_way(ticks[a:b], 1), _way(ticks[a:b], -1))
            self.serves.append(pool)
        # {pattern: the first and the last place it can play}
        self._reach: Dict[bytes, Tuple[int, int]] = {}
        for n in range(self.first, len(self.places)):
            for p in self.serves[n]:
                self._reach[p] = (self._reach.get(p, (n,))[0], n)
        # {place: the pattern that says it from no width (`say`)}
        self.said: Dict[int, bytes] = {}
        # {place: {(pattern, state entered in): (distance, state left in)}}
        self._played: List[Dict[tuple, tuple]] = [{} for _ in self.places]
        # Where the last pattern before the window leaves the width.
        self.start: Tuple[Optional[int], int] = (None, 1)
        for n in range(self.first):
            self.start = self._after(self.serves[n][self.own[n]], self.start)

    def say(self, n: int, pattern: bytes, ticks: List[Optional[Tick]]
            ) -> None:
        """Place `n` can be played by `pattern` too, as `ticks` say, and so
        can every place of the same rows."""
        self.said[n] = pattern
        pool = self.serves[n]
        if pattern in pool:
            return
        pool[pattern] = (_way(ticks, 1), _way(ticks, -1))
        like = [k for k in range(self.first, len(self.places))
                if self.serves[k] is pool]
        self._reach[pattern] = (like[0], like[-1])

    @staticmethod
    def _after(ways: Tuple[_Way, _Way], state: Tuple[Optional[int], int]
               ) -> Tuple[Optional[int], int]:
        way = ways[state[1] < 0]
        rel, at = way.left
        if at is not None:
            return at % WIDTHS, way.sign
        if rel is None or state[0] is None:
            return None, way.sign
        return (state[0] + rel) % WIDTHS, way.sign

    def comes(self, n: int) -> Tuple[Optional[int], int]:
        """The state place `n` is entered in where the original goes before."""
        heard = next((x for x in reversed(self.ticks[:self.places[n][0]])
                      if x is not None), None)
        return (heard.width if heard else None), 1

    def step(self, n: int, pattern: bytes, states: Dict[tuple, int]
             ) -> Dict[tuple, int]:
        """`states` ({a state: its distance}) after place `n` played by
        `pattern`."""
        out: Dict[tuple, int] = {}
        for state, far in states.items():
            got = self._played[n].get((pattern, state))
            if got is None:
                got = self._played[n][pattern, state] = self._play(
                    n, pattern, state)
            if got[1] not in out or far + got[0] < out[got[1]]:
                out[got[1]] = far + got[0]
        return out

    def _play(self, n: int, pattern: bytes,
              state: Tuple[Optional[int], int]) -> tuple:
        """(the distance to the original over place `n`, the state after it),
        played by `pattern` from `state`: (the width, the way the loop goes)."""
        ways = self.serves[n][pattern]
        a, b = self.places[n]
        width, far = state[0], 0
        for x, (rel, at) in zip(self.ticks[a:b], ways[state[1] < 0].ticks):
            if x is None:
                continue
            if at is None:
                if rel is None or width is None:
                    far += UNHEARD
                    continue
                at = (width + rel) % WIDTHS
            if not self.least <= at <= self.most:
                far += OUTSIDE
            d = (at - x.width) % WIDTHS
            far += d if d <= UNHEARD else WIDTHS - d
        return far, self._after(ways, state)

    def parse(self, held, near: Optional["Parse"] = None,
              whole: bool = True) -> Optional["Parse"]:
        """The laps past the window played with `held` as near the original as
        they go; None where a place has none. `near` is one with nearly the
        same patterns, read again only where the two differ: `whole` is that
        its steps can serve as `near` in turn."""
        trail: List[dict] = []
        n, last = self.first, len(self.places)
        if near is not None:
            reach = [self._reach[p] for p in held ^ near.held
                     if p in self._reach]
            if not reach:
                return near
            n, last = min(a for a, _ in reach), max(b for _, b in reach)
            trail = near.trail[:n - self.first]
        paths = trail[-1] if trail else {self.start: (0, None, None)}
        while n < len(self.places):
            can = [p for p in self.serves[n] if p in held]
            played = self._played[n]
            new: Dict[tuple, tuple] = {}
            for state, (cost, _, _) in paths.items():
                for p in can:
                    got = played.get((p, state))
                    if got is None:
                        got = played[p, state] = self._play(n, p, state)
                    total, after = cost + got[0], got[1]
                    old = new.get(after)
                    if old is None or total < old[0]:
                        new[after] = (total, state, p)
            if not new:
                return None
            if len(new) > STATES:
                new = dict(sorted(new.items(), key=_so_far)[:STATES])
            trail.append(new)
            paths = new
            if n >= last and not whole:
                # From here on the two are the same way with the same choices
                # if they left off alike.
                was = near.trail[n - self.first]
                off = {paths[s][0] - was[s][0] if s in was else None
                       for s in paths}
                if len(off) == 1 and None not in off and len(was) == len(new):
                    trail += near.trail[n + 1 - self.first:]
                    return self._path(trail, near.cost + off.pop(), held)
            n += 1
        return self._path(trail, min(c for c, _, _ in paths.values()), held)

    @staticmethod
    def _path(trail: List[dict], cost: int, held) -> "Parse":
        state = min(trail[-1], key=lambda s: trail[-1][s][0])
        out = []
        for step in reversed(trail):
            _, state, p = step[state]
            out.append(p)
        return Parse(cost, out[::-1], held, trail)


class Parse(NamedTuple):
    """A voice's laps past the window: the distance, a pattern a place, the
    patterns there were, and per place the widths reached and how."""
    cost: int
    plays: List[bytes]
    held: FrozenSet[bytes]
    trail: List[dict]


def _so_far(step: tuple) -> int:
    return step[1][0]


def price_laps(v: LapVoice, price: float) -> FrozenSet[bytes]:
    """The patterns beside the window's to play the later laps with where each
    costs `price`: a lap is gone through once, all the later ones side by side,
    a place's new patterns being heard by every one of them."""
    first = frozenset(v.own[:v.first])
    each = len(v.places) // v.laps
    late = range(v.first // each, v.laps)
    # (distance and price so far, the patterns bought, per lap {the state it
    # is in: its distance}); a lap comes from the one before as the original.
    ways: List[tuple] = [(0.0, frozenset(), tuple(
        {v.comes(k * each): 0} for k in late))]
    for q in range(each):
        plays = [(i, q + k * each) for i, k in enumerate(late)
                 if q + k * each >= v.first]
        if not plays:
            continue
        if q + late[0] * each == v.first:
            ways = [(far, new, ({v.start: 0},) + on[1:])
                    for far, new, on in ways]
        offer = list(dict.fromkeys(
            p for _, n in plays for p in (v.own[n], v.said.get(n))
            if p is not None and p not in first))
        # Rows that come again elsewhere in the lap have their patterns there.
        had = [p for p in v.serves[plays[0][1]] if p in first]
        best: Dict[tuple, tuple] = {}
        for _, bought, on in ways:
            old = had + [p for p in v.serves[plays[0][1]] if p in bought]
            more = [p for p in offer if p not in bought]
            after = {(i, p): v.step(n, p, on[i])
                     for i, n in plays for p in old + more}
            for k in range(min(BUYS, len(more)) + 1):
                for buy in combinations(more, k):
                    can = old + list(buy)
                    if not can:
                        continue
                    now = list(on)
                    for i, _ in plays:
                        state: Dict[tuple, int] = {}
                        for p in can:
                            for at, far in after[i, p].items():
                                if at not in state or far < state[at]:
                                    state[at] = far
                        now[i] = dict(sorted(state.items(),
                                             key=lambda x: x[1])[:STATES])
                    new = bought.union(buy)
                    far = price * len(new) + sum(min(s.values()) for s in now)
                    key = tuple(min(s, key=s.__getitem__) for s in now)
                    if key not in best or far < best[key][0]:
                        best[key] = (far, new, tuple(now))
        ways = sorted(best.values(), key=lambda w: w[0])[:WAYS]
    return ways[0][1] if ways else frozenset()


def fill_laps(voices: List[LapVoice], room: int
              ) -> Optional[Tuple[List[int], List[List[bytes]]]]:
    """What `carry_laps` returns, with the patterns of the window and those
    `price_laps` buys at one price for all the voices, the lowest at which
    there is room for them; None where the window's alone are too many or do
    not play the later laps."""
    first = frozenset(p for v in voices for p in v.own[:v.first])
    bare = [v.parse(first) for v in voices]
    if len(first) > room or any(got is None for got in bare):
        return None

    def far(held: FrozenSet[bytes]) -> int:
        return sum(v.parse(held).cost for v in voices)
    # Nothing is worth more than all there is to take away.
    low, high = 0.0, float(max(got.cost for got in bare))
    fits, over = first, None
    for _ in range(PRICES):
        price = (low + high) / 2
        held = first.union(*(price_laps(v, price) for v in voices))
        if len(held) > room:
            low, over = price, held
        else:
            high, fits = price, held
        if len(held) == room:
            break
    # The next price asks a few too many: without those worth least.
    while over is not None and len(over) > room:
        out = [(far(over - {p}), p) for p in sorted(over - first)]
        over = over - {min(out)[1]}
    held = min((h for h in (fits, over) if h is not None), key=far)
    got = [v.parse(held) for v in voices]
    return [g.cost for g in got], [v.own[:v.first] + g.plays
                                   for v, g in zip(voices, got)]


def carry_laps(voices: List[LapVoice], held: FrozenSet[bytes], room: int
               ) -> Optional[Tuple[List[int], List[List[bytes]]]]:
    """([each voice's distance past the window], [its patterns, all laps]) with
    at most `room` patterns, starting from the stored set `held`; None where
    `held` does not play them."""
    first = {p for v in voices for p in v.own[:v.first]}
    now = [v.parse(frozenset(first.union(held))) for v in voices]
    if any(got is None for got in now):
        return None
    plays = [set(got.plays) for got in now]
    held = frozenset(first.union(*plays))
    if len(held) > room:
        return None

    def worth_of(i: int, got: Parse) -> Dict[bytes, int]:
        """What voice `i`, played as `got`, loses without each of its patterns
        that could go."""
        v, out = voices[i], {}
        for p in set(got.plays) - first:
            less = v.parse(got.held - {p}, got, False)
            out[p] = (UNHEARD * len(v.ticks) if less is None
                      else less.cost - got.cost)
        return out
    # Per voice: each stretch as the original has it, by what it takes off,
    # and what each pattern that could go is worth to the voice. Both are read
    # again once an exchange has touched them.
    gains: List[list] = [[] for _ in voices]
    worth: List[Dict[bytes, int]] = [{} for _ in voices]
    stale = set(range(len(voices)))
    while True:
        for i in stale:
            v, gains[i] = voices[i], []
            now[i] = v.parse(held)
            for n in range(v.first, len(v.places)):
                for k in STRETCHES:
                    add = frozenset(v.own[n:n + k]) - held
                    if add and n + k <= len(v.places):
                        got = v.parse(held | add, now[i], False)
                        if got.cost < now[i].cost:
                            gains[i].append((got, k, i, n, add))
            worth[i] = worth_of(i, now[i])

        def priced(i: int, got: Parse, add: frozenset, mine: dict
                   ) -> Tuple[int, set]:
            """(what is taken off in all, the patterns kept) with voice `i`
            played as `got`: those it leaves idle go, and then those worth
            least, `mine` being what they are worth to it."""
            keep = first.union(got.plays, *(p for j, p in enumerate(plays)
                                         if j != i))
            cost = Counter(mine)
            for j, of in enumerate(worth):
                if j != i:
                    cost.update(of)
            gone = sorted((cost[p], p) for p in keep - first - add
                          )[:max(0, len(keep) - room)]
            keep.difference_update(p for _, p in gone)
            return (now[i].cost - got.cost - sum(w for w, _ in gone)
                    if len(keep) <= room else -1), keep

        def tried(order: list) -> Optional[list]:
            for off, _, _, _, keep in sorted(order, key=lambda o: o[:4]):
                if off < 0:
                    kept = frozenset(keep)
                    trial = [v.parse(kept, got) for v, got
                             in zip(voices, now)]
                    if all(trial) and (sum(got.cost for got in trial)
                                       < sum(got.cost for got in now)):
                        return trial
            return None
        rough = []
        for got, k, i, n, add in (g for of in gains for g in of):
            off, keep = priced(i, got, add, worth[i])
            rough.append((-off / len(add), k, i, n, keep, got, add))
        change = tried([r[:5] for r in rough])
        if change is None:
            # Beside a new stretch the patterns next to it are worth another
            # amount: read it again for the best stretch at each place.
            best: Dict[tuple, tuple] = {}
            for r in sorted(rough, key=lambda r: r[:4]):
                best.setdefault((r[2], r[3]), r)
            for _, k, i, n, _, got, add in best.values():
                off, keep = priced(
                    i, got, add,
                    worth_of(i, voices[i].parse(held | add, now[i])))
                change = tried([(-off, k, i, n, keep)])
                if change is not None:
                    break
        if change is None:
            break
        was, now = held, change
        plays = [set(got.plays) for got in now]
        held = frozenset(first.union(*plays))
        moved = was ^ held
        stale = {i for i, v in enumerate(voices)
                 if any(p in s for s in v.serves[v.first:] for p in moved)}
    return [got.cost for got in now], [v.own[:v.first] + got.plays
                                       for v, got in zip(voices, now)]

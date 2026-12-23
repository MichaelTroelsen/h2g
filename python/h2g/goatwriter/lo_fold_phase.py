"""The folded-accumulate pulse engine's PHASE: a width that is never reseeded.

`pulse._pulse_lo_fold_program` plays the engine from the record's own width at
every note. The player does not: the low byte lives in the instrument record
(`$C662,Y`, Chimera `$C412 LDA $C662,Y / ADC $C646 / ORA #$40 / STA $C662,Y`)
and a note fetch only COPIES it out (`$C31E LDA $C662,X / STA $D402,Y`), so
the width a note opens on is wherever the record's sweep had got to -- the
last note's, plus the ticks since. Chimera's voice 2 lead (record 3, rate 2)
opens 540 notes on 66 different widths in 180 s and ours opened them on 5.

The model is `PulsePhaseSim`'s sibling and walks through the same lockstep
(`patterns._walk_triangle_group`): per RECORD, never reseeded, one step per
original tick the voice does not spend in a fetch. The table side is a closed
graph of `(set, leg, jump)` segments over the low byte's JUMP states (the ticks
where the fold or the wrap makes the width not a plain `+rate`), one segment
per state, shared by every phase; a phase that is not itself a jump state is a
head -- its own set row, the leg to the next jump state, a jump in.

Where one original tick is one of our play calls (`-S1`, no outer gate) the
segments are laid a call a tick, exact. Where a tick is a whole number of
calls above one (`calls_per_tick`) the orbit of the low byte is cut into
chunks of a few ticks instead (`lo_fold_grid`), every chunk an entry point:
a segment per phase, thinned to the rows left, would cost three or four rows
a phase where a chunk costs two. What a chunk's second row does depends on the
rate:

* a rate that is a whole number of units a call (Last_V8 and its C128 build,
  record 2, `$824D ORA #$40` behind `ADC $851A`: rate 8 at 2 calls a tick)
  modulates at `rate // calls`, so the width steps the player's `rate` at
  every tick inside the chunk. The set row is written `rate - rate // calls`
  under the chunk's width, which the chunk's remaining first-tick calls add
  back.
* a rate under one unit a call has no modulation row -- it moves less than one
  width unit a call -- so the chunk is a STAIRCASE: a set row and a hold.
  Game_Killer (`-S9` over a gate that skips one frame in ten: 10 calls a tick,
  records 3 and 9 rate 1, `$0A31 LDY $0C7E / LDA $0C8D,Y / ADC $0C6F /
  ORA #$40 / STA $0C8D,Y`).

A record whose own low byte is not on that orbit (Phantoms_of_the_Asteroid's
record 2 seeds at width $100 under `$C6E6 ORA #$40`, so its first tick lands
on $148 and $100 never comes back) opens on a LEAD-IN outside the loop: its
set row held for the tick and a jump to the next width's chunk
(`lead_in_records`).

A rate above the calls and not a multiple of them, and a clock whose tick is
not a whole number of calls, keeps the shipped program.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from ..detect import Detection
from ..sidfile import SidFile
from .constants import GT_MAX_PULSE_SPEED
from .tempo import outer_gate_skip

# Whether `convert` is planning the folded engine's phases (its
# `pulse_lo_phase` option). A module flag, set around the one block that lays
# the phase table, because the table's layers (`build_pulse_phase_table` down
# to `_lay_pulse_phase_pass`) are shared with every other engine and must
# lay a folded record the old way when the option is off.
_FOLD_STATE = {"enabled": False}


def set_fold_enabled(on: bool) -> None:
    _FOLD_STATE["enabled"] = bool(on)


def fold_enabled() -> bool:
    return _FOLD_STATE["enabled"]


class PulseLoFoldSim:
    """One record's folded-accumulate low byte, `lo = ((lo + rate) & $FF) | fold`
    once per tick the voice sweeps it (the routine's own arithmetic: `ADC rate`
    with the carry the vibrato block leaves, ORA, STA). Per RECORD and never
    reseeded -- `RESEEDS` and `PER_VOICE` are both False, the triangle sim's
    answers to `patterns.collect_pulse_phases` -- and with no direction: the
    walk's phase is `(width, FIXED_DIRECTION)`."""

    RESEEDS = False
    PER_VOICE = False
    FIXED_DIRECTION = +1
    delay = 1                        # `_triangle_hold` asks; it never holds one

    def __init__(self, width: int, rate: int, fold: int) -> None:
        self.width, self.step, self.fold = width, rate, fold
        self.lo = self.hi = 0
        self.cell = None             # the walk binds a voice cell; unused here

    @property
    def direction(self) -> int:
        return +1

    def phase(self) -> tuple:
        return (self.width, +1)

    def advance(self, ticks: int, skip_first: bool = False) -> None:
        for k in range(ticks):
            if skip_first and k == 0:
                continue
            lo = (((self.width & 0xFF) + self.step) & 0xFF) | self.fold
            self.width = (self.width & 0xF00) | lo

    def clone(self, cell=None) -> "PulseLoFoldSim":
        return PulseLoFoldSim(self.width, self.step, self.fold)


def is_lo_fold_record(sid: SidFile, det: Detection, i: int) -> bool:
    """Record `i` runs the folded accumulate EXACTLY: the player carries the
    engine (`det.pulse_lo_fold`), the record's effect byte has bit $08, its
    rate byte is nonzero and its vibrato byte (`det.triangle_vibrato`) is
    zero.

    A record with a vibrato byte reaches the `ADC rate` with a carry the
    vibrato block leaves set on a note of length >= 8 where its loop count is
    zero (Chimera `$C3D3 CMP #$08`), so its step is rate or rate + 1 by state
    this walk does not model; a zero byte skips the block and the carry is
    clear. Crazy_Comets instrument 3 (+5 = 0) opens 657 of 657 paired notes on
    the plan's width, instruments 5 and 6 (+5 = 2) 7 of 78 -- only the exact
    record is read, the others keep the shipped program."""
    if det.pulse_lo_base < 0 or not det.pulse_lo_fold:
        return False
    vib = det.triangle_vibrato
    if vib is None or not 0 <= vib < det.instr_stride:
        return False
    rec = det.pulse_lo_base + i * det.instr_stride
    d = sid.data
    return (rec + 7 < len(d) and bool(d[rec + 7] & 0x08) and d[rec + 6] != 0
            and d[rec + vib] == 0)


def calls_per_tick(sid: SidFile, multiplier: int) -> Optional[int]:
    """Our play calls per original tick (a play call of the original that
    passes its outer gate), or None where that is not a whole number."""
    skip = outer_gate_skip(sid)
    if not skip:
        return multiplier
    calls = multiplier * (skip + 1)
    return calls // skip if calls % skip == 0 else None


def lo_fold_params(sid: SidFile, det: Detection, i: int,
                   multiplier: int) -> Optional[Tuple[int, int, int]]:
    """(width, rate, fold) of record `i` for the phase table, or None where
    the table cannot lay it: not a folded record, a rate a modulation row
    cannot carry, or a clock neither layout spells (module docstring)."""
    if not is_lo_fold_record(sid, det, i):
        return None
    calls = calls_per_tick(sid, multiplier)
    if calls is None:
        return None
    rec = det.pulse_lo_base + i * det.instr_stride
    d = sid.data
    rate = d[rec + 6]
    width = ((d[rec + 1] & 0x0F) << 8) | d[rec]
    if rate > GT_MAX_PULSE_SPEED:
        return None
    # Chunks: only a sweep slower than one unit a call or a whole number of
    # units a call.
    if calls > 1 and rate > calls and rate % calls:
        return None
    return (width, rate, det.pulse_lo_fold)


def _orbit_runs(lo: int, rate: int, fold: int) -> Optional[List[List[int]]]:
    """The low byte's loop from `lo`, cut where a tick is not a plain `+rate`
    (the fold or the wrap) into runs of plain ticks, or None where `lo` never
    comes round again."""
    states, seen, x = [], set(), lo
    while x not in seen:
        seen.add(x)
        states.append(x)
        x = ((x + rate) & 0xFF) | fold
    if x != lo:
        return None
    n = len(states)
    at = next(k for k in range(n) if states[k] != states[k - 1] + rate)
    states = states[at:] + states[:at]
    runs: List[List[int]] = [[states[0]]]
    for a, b in zip(states, states[1:]):
        if b == a + rate:
            runs[-1].append(b)
        else:
            runs.append([b])
    return runs


def _lead_in(lo: int, rate: int, fold: int) -> Tuple[List[int], int]:
    """(the low bytes passed once, the first one of the loop) from `lo`: both
    the list and the loop are the player's `((lo + rate) & $FF) | fold`."""
    states: List[int] = []
    while lo not in states:
        states.append(lo)
        lo = ((lo + rate) & 0xFF) | fold
    return states[:states.index(lo)], lo


def lead_in_records(sid: SidFile, det: Detection, lead: int,
                    multiplier: int) -> frozenset:
    """Instrument bytes of the records whose chunk layout needs a lead-in:
    the record's own low byte is not on the orbit its sweep folds onto. Only
    a tick of more than one call; one call a tick lays such a phase as a
    head (`lo_fold_phase_block`)."""
    calls = calls_per_tick(sid, multiplier)
    out = set()
    if calls is None or calls < 2:
        return frozenset()
    for i in range(det.instr_used):
        p = lo_fold_params(sid, det, i, multiplier)
        if p is not None and _lead_in(p[0] & 0xFF, p[1], p[2])[0]:
            out.add(i + 1 + lead)
    return frozenset(out)


def _even_chunks(runs: List[List[int]], entries: int) -> List[list]:
    """Each run cut into chunks, `entries` in all (at least one a run): the
    next entry goes to the run whose longest chunk is longest, and a run's
    chunks differ by at most one state."""
    n = [1] * len(runs)
    for _ in range(entries - len(runs)):
        i = max(range(len(runs)),
                key=lambda r: (-(-len(runs[r]) // n[r]), -r))
        n[i] = min(n[i] + 1, len(runs[i]))
    out = []
    for run, k in zip(runs, n):
        q, m = divmod(len(run), k)
        cuts = [c * q + min(c, m) for c in range(k + 1)]
        out.append([run[a:b] for a, b in zip(cuts, cuts[1:])])
    return out


def lo_fold_grid(base: int, records: Dict[int, tuple], room: int,
                 calls: int) -> Optional[tuple]:
    """(rows, {record: phase_index}, grain) laying `records` ({record: (num,
    want_set, (width, rate, fold))}) as chunks after table row `base` in at
    most `room` rows, or None where they do not fit; `grain` is the longest
    chunk's ticks. Records on one loop (same high nibble, rate, fold and
    states) share its rows. A chunk opens on its middle width, so a phase is
    off by at most half a chunk of steps: held there where the rate is under
    a unit a call, moving on from there at `rate // calls` where it is not.
    A moving chunk's width is `(longest - 1) // 2` steps past its first state
    for every chunk, so the loop is the player's sweep that many ticks ahead
    with no held or skipped step between two chunks of different lengths.

    Where every rate is a whole number of units a call, the chunks are as
    many as the room holds (`_even_chunks`): the motion inside a chunk is
    exact, so an entry more is only phase error less. A held staircase takes
    the finest power-of-two grain that fits."""
    from .pulse import _setrow, _split_ticks      # pulse imports this module

    loops: Dict[tuple, List[List[int]]] = {}
    keys: Dict[int, tuple] = {}
    leads: Dict[tuple, set] = {}
    for i, (_num, _ws, (width, rate, fold)) in records.items():
        once, start = _lead_in(width & 0xFF, rate, fold)
        runs = _orbit_runs(start, rate, fold)
        key = (width & 0xF00, rate, fold,
               frozenset(x for run in runs for x in run))
        loops.setdefault(key, runs)
        leads.setdefault(key, set()).update(once)
        keys[i] = key

    every_run = [run for runs in loops.values() for run in runs]
    if all(key[1] % calls == 0 for key in loops):
        layouts = [_even_chunks(every_run, n) for n in
                   range(sum(map(len, every_run)), len(every_run) - 1, -1)]
    else:
        layouts = [[[run[k:k + grain] for k in range(0, len(run), grain)]
                    for run in every_run] for grain in (1, 2, 4, 8, 16, 32)]

    for layout in layouts:
        rows: List[tuple] = []
        at: Dict[tuple, Dict[int, int]] = {}
        cut = iter(layout)
        longest = max(len(c) for cs in layout for c in cs)
        for key, runs in loops.items():
            hi, rate = key[0], key[1]
            speed = 0 if rate % calls else rate // calls
            first = base + len(rows) + 1
            entry = at[key] = {}
            for _run_states in runs:
                for chunk in next(cut):
                    for x in chunk:
                        entry[x] = base + len(rows) + 1
                    # The set row is the chunk's first call; a ramp's is
                    # under the chunk's width by what the first tick's other
                    # calls add back. A ramp opens every chunk the same
                    # number of steps in, so one chunk runs on into the next.
                    at_width = hi + (chunk[0] + (longest - 1) // 2 * rate
                                     if speed
                                     else chunk[(len(chunk) - 1) // 2])
                    rows.append(_setrow((at_width - speed * (calls - 1))
                                        & 0xFFF))
                    rows += [(t, speed)
                             for t in _split_ticks(len(chunk) * calls - 1)]
            rows.append((0xFF, first))
            # A width the loop never returns to: one tick on it, then the
            # player's next, a lead-in row of its own or a chunk.
            hold = _split_ticks(calls - 1)
            once = sorted(leads[key])
            for k, x in enumerate(once):
                entry[x] = base + len(rows) + 1 + k * (len(hold) + 2)
            for x in once:
                rows.append(_setrow(hi | x))
                rows += [(t, 0) for t in hold]
                rows.append((0xFF, entry[((x + rate) & 0xFF) | key[2]]))
        if len(rows) <= room:
            index = {i: {(num, w, +1): at[keys[i]][w & 0xFF]
                         for (w, _d) in ws}
                     for i, (num, ws, _lf) in records.items()}
            return rows, index, longest
    return None


def lo_fold_sims(sid: SidFile, det: Detection, lead: int,
                 multiplier: int) -> Dict[int, PulseLoFoldSim]:
    """{instrument byte: PulseLoFoldSim} for every record `lo_fold_params`
    can lay."""
    out: Dict[int, PulseLoFoldSim] = {}
    for i in range(det.instr_used):
        p = lo_fold_params(sid, det, i, multiplier)
        if p is not None:
            out[i + 1 + lead] = PulseLoFoldSim(*p)
    return out


def _run(lo: int, rate: int, fold: int) -> Tuple[int, int]:
    """(plain ticks, next jump state) from low byte `lo`: how many ticks add
    exactly `rate` before the fold or the wrap, and the low byte that tick
    lands on."""
    n = 0
    while True:
        nxt = (((lo + rate) & 0xFF) | fold)
        if nxt != lo + rate:
            return n, nxt
        lo, n = nxt, n + 1


# The notes each (instrument byte, phase) opens, the weight a width gap is
# paid at; `convert` hands them over from the walk's plan. Without them every
# phase counts once.
_WEIGHTS: Dict[tuple, int] = {}
_PLANS: Dict[tuple, list] = {}


def set_fold_weights(weights: Optional[Dict[tuple, int]]) -> None:
    global _WEIGHTS
    _WEIGHTS = dict(weights or {})
    _PLANS.clear()


def _cluster_plan(num: int, ws: List[int]) -> list:
    """For k = 1..: (weighted width gap, [the k laid widths]) of the best
    split of the sorted phases `ws` into k runs, each laid at its weighted
    median -- the 1-D k-median, exact, by dynamic programming over runs.
    Index 0 is k = 1."""
    key = (num, tuple(ws), tuple(_WEIGHTS.get((num, w), 1) for w in ws))
    if key in _PLANS:
        return _PLANS[key]
    n = len(ws)
    wt = [_WEIGHTS.get((num, w), 1) or 1 for w in ws]
    pw_ = [0] * (n + 1)
    px = [0] * (n + 1)
    for t in range(n):
        pw_[t + 1] = pw_[t] + wt[t]
        px[t + 1] = px[t] + wt[t] * ws[t]
    cost = [[0] * n for _ in range(n)]
    med = [[0] * n for _ in range(n)]
    for i in range(n):
        m = i
        for j in range(i, n):
            half = (pw_[j + 1] - pw_[i] + 1) // 2
            while pw_[m + 1] - pw_[i] < half:
                m += 1
            med[i][j] = m
            left = ws[m] * (pw_[m + 1] - pw_[i]) - (px[m + 1] - px[i])
            right = (px[j + 1] - px[m + 1]) - ws[m] * (pw_[j + 1] - pw_[m + 1])
            cost[i][j] = left + right
    kmax = n
    inf = float("inf")
    dp = [[inf] * n for _ in range(kmax + 1)]
    cut = [[0] * n for _ in range(kmax + 1)]
    for j in range(n):
        dp[1][j] = cost[0][j]
    for c in range(2, kmax + 1):
        for j in range(c - 1, n):
            for i in range(c - 1, j + 1):
                v = dp[c - 1][i - 1] + cost[i][j]
                if v < dp[c][j]:
                    dp[c][j], cut[c][j] = v, i
    out = []
    for c in range(1, kmax + 1):
        reps, j = [], n - 1
        for cc in range(c, 0, -1):
            i = cut[cc][j] if cc > 1 else 0
            reps.append(ws[med[i][j]])
            j = i - 1
        out.append((dp[c][n - 1], sorted(reps)))
    _PLANS[key] = out
    return out


def lo_fold_reps(num: int, wants: List[int], width: int,
                 laid: Optional[int] = None) -> Dict[int, int]:
    """{phase: the phase the table lays for it} when only `laid` entries get
    rows (None: every phase): the best `laid` widths for the notes that open
    on them (`_cluster_plan`), and a phase without a row points at the laid
    width nearest it -- a width is all the SID reads, so the miss is the
    width gap, not a time."""
    ws = sorted(set(wants) | {width})
    if laid is None or laid >= len(ws):
        return {w: w for w in ws}
    keep = _cluster_plan(num, ws)[laid - 1][1]
    return {w: min(keep, key=lambda r: (abs(r - w), r)) for w in ws}


def lo_fold_error(num: int, wants: List[int], width: int,
                  laid: Optional[int]) -> int:
    """The weighted width gap `lo_fold_reps(num, wants, width, laid)` leaves."""
    return sum(_WEIGHTS.get((num, w), 1) * abs(w - r)
               for w, r in lo_fold_reps(num, wants, width, laid).items())


def lo_fold_allocate(records: Dict[int, tuple], room: int) -> Optional[Dict[int, int]]:
    """{record: entries to lay} spending at most `room` table rows over
    `records` ({record: (num, want_set, (width, rate, fold))}), or None where
    not even one entry a record fits. Starts every record at its one entry
    and adds entries where they buy the most weighted width gap per table
    row, the next step being any larger count (a count's rows are not linear
    in it: a phase on a jump state costs a segment's rows, any other a
    head's)."""
    n = {i: len({w for (w, _d) in ws} | {lf[0]})
         for i, (_n, ws, lf) in records.items()}
    cost_cache: Dict[tuple, int] = {}

    def rows(i: int, k: int) -> int:
        key = (i, k)
        if key not in cost_cache:
            num, ws, lf = records[i]
            cost_cache[key] = len(lo_fold_phase_block(0, num, ws, *lf, laid=k)[0])
        return cost_cache[key]

    def err(i: int, k: int) -> int:
        num, ws, lf = records[i]
        return lo_fold_error(num, [w for (w, _d) in ws], lf[0], k)

    take = {i: 1 for i in records}
    spent = sum(rows(i, 1) for i in records)
    if spent > room:
        return None
    while True:
        best = None
        for i in records:
            for k in range(take[i] + 1, n[i] + 1):
                extra = rows(i, k) - rows(i, take[i])
                if extra <= 0 or spent + extra > room:
                    continue
                gain = err(i, take[i]) - err(i, k)
                if gain <= 0:
                    continue
                score = gain / extra
                if best is None or score > best[0]:
                    best = (score, i, k, extra)
        if best is None:
            return take
        _s, i, k, extra = best
        take[i], spent = k, spent + extra


def lo_fold_phase_block(base: int, num: int, want_set: set, width: int,
                        rate: int, fold: int, laid: Optional[int] = None) -> tuple:
    """(rows, phase_index) for one folded record whose block opens after table
    row `base`; `phase_index` maps (num, w, +1) to the 1-based row a
    CMD_SETPULSEPTR names.

    A SEGMENT is `set(hi | lo)` (one call showing the width), a leg of the
    plain ticks up to the next jump state (`(n, rate)` rows, `_split_ticks`),
    and a jump to that state's segment. One per jump state the phases reach,
    shared by all of them; a phase on a jump state enters its segment
    directly, any other is a HEAD: its own set row, its leg, a jump in.
    """
    from .pulse import _setrow, _split_ticks      # pulse imports this module

    hi = width & 0xF00
    to_laid = lo_fold_reps(num, [w for (w, _d) in want_set], width, laid)
    want_set = {(r, +1) for r in to_laid.values()}
    heads: Dict[int, tuple] = {}                  # lo -> (plain ticks, next)
    states: List[int] = []                        # jump states, discovery order
    seen: set = set()

    def reach(lo: int) -> None:
        while lo not in seen:
            seen.add(lo)
            states.append(lo)
            lo = _run(lo, rate, fold)[1]

    wants = sorted({w for (w, d) in want_set})
    for w in wants:
        n, nxt = _run(w & 0xFF, rate, fold)
        heads[w] = (n, nxt)
        reach(nxt)
    # A phase that IS a jump state is its segment, not a head.

    def legs(n: int) -> List[tuple]:
        return [(m, rate) for m in _split_ticks(n)] if n else []

    layout: List[tuple] = []                      # (kind, lo)
    for lo in states:
        layout.append(("seg", lo))
    for w in wants:
        if (w & 0xFF) not in seen:
            layout.append(("head", w))
    at: Dict[tuple, int] = {}
    row = base + 1
    for kind, key in layout:
        at[(kind, key)] = row
        n = (heads[key][0] if kind == "head" else _run(key, rate, fold)[0])
        row += 2 + len(legs(n))
    block: List[tuple] = []
    for kind, key in layout:
        if kind == "seg":
            n, nxt = _run(key, rate, fold)
            block.append(_setrow(hi | key))
            block += legs(n)
            block.append((0xFF, at[("seg", nxt)]))
        else:
            n, nxt = heads[key]
            block.append(_setrow(key))
            block += legs(n)
            block.append((0xFF, at[("seg", nxt)]))
    laid_at: Dict[int, int] = {}
    for w in wants:
        lo = w & 0xFF
        laid_at[w] = at[("seg", lo)] if lo in seen else at[("head", w)]
    index = {(num, w, +1): laid_at[r] for w, r in to_laid.items()}
    return block, index

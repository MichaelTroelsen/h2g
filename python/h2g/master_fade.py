"""Which orderlist positions a position-driven master volume is ever written at.

The row-fetch spelling of the volume (`detect.master_fade_is_fetch`) writes
`$D418` from inside the row fetch -- on every row in most players
(`detect.master_fade_every_fetch`), while Confuzion's
`$0956` writes `$D418` from inside the row fetch, and only for a row whose
status byte has bit 7 (the row that names an instrument). The level a
position gives is therefore on the chip only if some voice fetches such a row
while that position is current; Confuzion's last four positions hold one
instrument-less pattern on every voice, so the formula's `0` for the position
`$A0` is never written and `V` stays `1` until the tune's end routine zeroes
it. This module walks the three orderlists in time, the way
`stored_wave.stored_wave_notes` does, and reports the positions that see a
write.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .detect import Detection, master_fade_every_fetch
from .sidfile import SidFile

MAX_TICKS = 1 << 20


def written_positions(sid: SidFile, det: Detection, tracks: List[List[int]],
                      group: int, voice: int, floor: int,
                      slides: bool = False,
                      status_bit6: bool = False,
                      starts: Optional[Dict[int, int]] = None
                      ) -> Dict[int, int]:
    """{position of `voice`: tick of the first write that sees it}.

    A voice's position steps when it fetches the LAST row of a pattern (the
    player looks one byte ahead for `$FF`), after that fetch's own write; the
    voices fetch in the order 2, 1, 0 within a tick. The walk ends when any
    voice reaches the orderlist's end: the player stops the tune there.

    Where the write is behind the instrument byte (Confuzion) only such a
    fetch counts; where it follows the status byte every fetch does
    (`detect.master_fade_every_fetch`).

    `starts`, when given, is filled with {position of `voice`: tick its first
    row is fetched}, and one past the last position with the tick the list
    ends: what `fetch_places` needs to turn a write's tick into a row.
    """
    from .patterns import decode_entry
    cache: Dict[int, List[tuple]] = {}

    def events(entry: int) -> List[tuple]:
        if entry not in cache:
            ev: List[tuple] = []
            if decode_entry(sid, det, entry, slides=slides,
                            status_bit6=status_bit6, event_log=ev) is None:
                ev = []
            cache[entry] = ev
        return cache[entry]

    every = master_fade_every_fetch(sid)
    bodies: List[List[int]] = []
    for v in range(3):
        body: List[int] = []
        for b in tracks[3 * group + v]:
            if b >= floor:
                break
            body.append(b)
        bodies.append(body)
    if any(not b for b in bodies):
        return {}
    pos = [0, 0, 0]
    evi = [0, 0, 0]
    nxt = [0, 0, 0]
    seen: Dict[int, int] = {}
    t = 0
    while t < MAX_TICKS:
        for v in (2, 1, 0):
            if nxt[v] != t:
                continue
            if starts is not None and v == voice and evi[v] == 0:
                starts.setdefault(pos[v], t)
            if pos[v] >= len(bodies[v]):
                if v == voice:
                    return seen
                nxt[v] = MAX_TICKS      # a voice past its end writes nothing
                continue
            evs = events(bodies[v][pos[v]])
            if not evs:
                if v == voice:
                    return seen
                nxt[v] = MAX_TICKS
                continue
            wait, rec, _note = evs[evi[v]]
            if every or rec is not None:
                seen.setdefault(pos[voice], t)
            evi[v] += 1
            if evi[v] >= len(evs):
                evi[v] = 0
                pos[v] += 1
            nxt[v] = t + wait + 1
        t = min(nxt)
    return seen


def fetch_places(marks: Dict[int, int], seen: Dict[int, int],
                 starts: Dict[int, int]) -> Dict[int, Tuple[int, int, int]]:
    """{marked position: (position holding the write, row in it, its rows)}.

    The original writes a position's level on the first row FETCH that sees
    the position, not where the voice's next pattern starts: the position
    steps on the fetch of a pattern's last row (the reader looks one byte
    ahead for the terminator), and every later fetch, on any voice, writes the
    new level. So the write falls inside the previous position's last row
    wherever another voice fetches during it (Zoids 8 and 32 ticks before the
    next pattern, Master_of_Magic 8 and 16, Spellbound's restore 32), and a
    restore past the last position falls inside that position
    (Chain_Reaction, whose list then loops).
    """
    out: Dict[int, Tuple[int, int, int]] = {}
    for at in marks:
        if at not in seen:
            continue
        t = seen[at]
        q = at if at in starts and t >= starts[at] else at - 1
        if q in starts and q + 1 in starts:
            out[at] = (q, t - starts[q], starts[q + 1] - starts[q])
    return out


def apply_fetch_fades(new_track: List[int], moved: dict, marks: dict,
                      places: dict, patterns: List[List[int]], copies: dict,
                      log=None) -> int:
    """`patterns._apply_orderlist_master_fades` with each `D0v` on its own row.

    `places` is `fetch_places`'s answer. A position whose slices do not add up
    to the walk's tick length keeps its level on its own row 0; a row whose
    command column is taken hands the write to the next free row of the same
    slice. Returns how many marks were written.
    """
    from .patterns import CMD_SETMASTERVOL, MAX_PATTERNS, _pattern_rows

    def slices(q: int) -> List[Tuple[int, int]]:
        return [(i, _pattern_rows(patterns[new_track[i]]))
                for i in range(moved.get(q, 0), moved.get(q + 1, 0))
                if new_track[i] < len(patterns)]

    wanted: Dict[int, List[Tuple[int, int]]] = {}
    for at in sorted(marks):
        level = marks[at]
        place = places.get(at)
        target = None
        if place is not None:
            q, offset, length = place
            have = slices(q)
            if sum(rows for _i, rows in have) == length:
                for i, rows in have:
                    if offset < rows:
                        target = (i, offset)
                        break
                    offset -= rows
        if target is None and level <= 0x0F and at in moved and slices(at):
            target = (slices(at)[0][0], 0)
        if target is None:
            if log:
                log(f"*** MASTER FADE LEVEL AT STEP {at} HAS NO ROW -- NOT "
                    "WRITTEN ***")
            continue
        wanted.setdefault(target[0], []).append((target[1], level))

    written = 0
    for i, writes in sorted(wanted.items()):
        entry = new_track[i]
        copy = list(patterns[entry])
        rows = _pattern_rows(copy)
        done = []
        for row, level in writes:
            r = row
            while (r < rows and copy[4 * r + 2] != 0
                   and copy[4 * r + 2:4 * r + 4] != [CMD_SETMASTERVOL, level]):
                r += 1
            if r >= rows:
                if log:
                    log(f"*** MASTER FADE D0{level:X} FALLS ON PATTERN "
                        f"${entry:X} ROW {row}, NO FREE COMMAND COLUMN -- NOT "
                        "WRITTEN ***")
                continue
            copy[4 * r + 2], copy[4 * r + 3] = CMD_SETMASTERVOL, level
            done.append((r, level))
        if not done:
            continue
        if copy != patterns[entry]:
            key = (entry, tuple(done))
            if key not in copies:
                if len(patterns) >= MAX_PATTERNS:
                    if log:
                        log("*** NO ROOM FOR A MASTER-FADE PATTERN COPY (AT "
                            f"GOATTRACKER'S {MAX_PATTERNS} LIMIT) ***")
                    break
                copies[key] = len(patterns)
                patterns.append(copy)
            new_track[i] = copies[key]
        written += len(done)
    return written


def park_end_wave(tracks: List[List[int]], patterns: List[List[int]],
                  log=None, event_rows=None) -> int:
    """Swap `WAVE_PARK_PATTERN` in for the silent park on every parked voice.

    The original's stop state writes waveform `$00` on all three voices in
    one play call (`Detection.stop_zeroes_ctrl`); `SILENT_PATTERN` only
    closes the gate, so the voice rings out its release against the
    original's silence. One shared copy, APPENDED after every other pattern
    for the reason `park_end_volume` gives (a pattern stored after a moved
    one shifts a byte, and sidplayfp's render of the whole tune with it).

    Returns how many orderlist entries were changed.
    """
    from .patterns import GT_ORDER_RESTART, MAX_PATTERNS
    from .tracks import SILENT_EVENT_ROWS, SILENT_PATTERN, WAVE_PARK_PATTERN
    copy_index = None
    done = 0
    for track in tracks:
        m = next((i for i, b in enumerate(track) if b == GT_ORDER_RESTART),
                 None)
        if (m is None or m < 1 or m + 1 >= len(track)
                or track[m + 1] != m - 1):
            continue                        # not parked on its own last entry
        at = track[m - 1]
        if at >= len(patterns) or patterns[at] != list(SILENT_PATTERN):
            continue
        if copy_index is None:
            if len(patterns) >= MAX_PATTERNS:
                if log:
                    log("*** NO ROOM FOR THE TUNE-END WAVEFORM PATTERN (AT "
                        f"GOATTRACKER'S {MAX_PATTERNS} LIMIT) ***")
                return done
            copy_index = len(patterns)
            patterns.append(list(WAVE_PARK_PATTERN))
            if event_rows is not None:
                event_rows[copy_index] = SILENT_EVENT_ROWS
        track[m - 1] = copy_index
        done += 1
    if log and done:
        log(f"Tune-end waveform.......: $00 on the silent park of {done} "
            "voice(s), the original's stop state zeroing $D404")
    return done


def park_end_volume(tracks: List[List[int]], patterns: List[List[int]],
                    log=None, event_rows=None) -> int:
    """Write the tune-end `D00` into the silent park, one voice per subtune.

    The original's end routine (`detect.TUNE_END_VOLUME_SHAPE`) stores
    `$D418` = 0 when the tune ends; `legalise_restarts(silent_park)` parks
    each ended subtune on the shared `SILENT_PATTERN`, which is where that
    write belongs. The park is replaced, on the first voice of each subtune
    that parks, by a COPY of the silent pattern with `D00` on row 0, APPENDED
    after every other pattern: patterns are laid out in index order, so an
    edit of the silent pattern itself would move every pattern stored after it
    by a byte, which moves sidplayfp's render of the whole tune by tens of
    samples with the registers unchanged (python/tests/
    test_master_fade_tune_end.py, finding.md of the task that measured it).
    The parked entry loops on itself, so the copy re-issues the same `D00`
    on every pass, which changes nothing the first did not.

    Returns how many orderlists were changed.
    """
    from .patterns import CMD_SETMASTERVOL, GT_ORDER_RESTART, MAX_PATTERNS
    from .tracks import (SILENT_EVENT_ROWS, SILENT_PATTERN,
                         WAVE_PARK_PATTERN)
    copy_index = {}
    done = 0
    for g in range(0, len(tracks), 3):
        for track in tracks[g:g + 3]:
            m = next((i for i, b in enumerate(track) if b == GT_ORDER_RESTART),
                     None)
            if (m is None or m < 1 or m + 1 >= len(track)
                    or track[m + 1] != m - 1):
                continue                    # not parked on its own last entry
            at = track[m - 1]
            # The plain park, or the one `park_end_wave` swapped in: each
            # gets its own `D00` copy, so the two options compose.
            if at >= len(patterns) or patterns[at] not in (
                    list(SILENT_PATTERN), list(WAVE_PARK_PATTERN)):
                continue
            base = tuple(patterns[at])
            if base not in copy_index:
                if len(patterns) >= MAX_PATTERNS:
                    if log:
                        log("*** NO ROOM FOR THE TUNE-END VOLUME PATTERN (AT "
                            f"GOATTRACKER'S {MAX_PATTERNS} LIMIT) ***")
                    return done
                copy = list(base)
                copy[2], copy[3] = CMD_SETMASTERVOL, 0
                copy_index[base] = len(patterns)
                patterns.append(copy)
                if event_rows is not None:
                    event_rows[copy_index[base]] = SILENT_EVENT_ROWS
            track[m - 1] = copy_index[base]
            done += 1
            break                           # one voice per subtune
    if log and done:
        log(f"Tune-end volume.........: D00 on the silent park of {done} "
            "subtune(s), the original's end routine zeroing $D418")
    return done

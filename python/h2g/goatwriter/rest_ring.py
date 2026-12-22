"""A rest rings out at the instrument's release and is cut on its last tick.

`--cut-release` zeroes the release nibble in every instrument of a player that
ends a NOTE by writing `$0000` to the envelope pair (`detect.ENVELOPE_CUT_SHAPES`),
because that note stops dead on the tick the gate drops. A REST is not that
note end. Las Vegas Video Poker, the routine at `$5006`:

    5089 ...fetch...      BIT $54D3 / BVS $511F      ; status bit 6: a rest
    511F DEC $54D2                                   ; gate mask $FF -> $FE
    5122 ...                                         ; the SHARED tail: wave &
                                                     ;   mask -> $D404, then
    514B LDA $5509,X / STA $D405,Y                   ;   the instrument's AD
    5152 LDA $550A,X / STA $D406,Y                   ;   and SR, re-written
    ...
    518B LDA $54C6,X / AND #$20 / BNE $51AA          ; status bit 5: no cut
    5195 LDA $54C3,X / BNE $51AA                     ; the tick counter
    519A LDA $54C9,X / AND #$FE / STA $D404,Y        ; counter == 0: gate off
    51A2 LDA #0 / STA $D405,Y / STA $D406,Y          ;   and the pair zeroed

so a rest drops its gate on its FIRST tick with the instrument's own release
loaded, and the cut that follows every untied event lands on its LAST. Voice 1
of the default subtune, event `$43` (wait 3, instrument 8, `SR $0C`), siddump
-v1:

    301  .... 40 ....      gate off, SR still $0C
    ...                    the release plays for 11 frames
    312  .... .. 0000      counter reached 0 (the "late" ADSR zero)
    316  C-4  41 0A0C      the next note

The late zero keys on the **tick counter**, not on a delay: `wait` ticks after
the rest began, and not at all when the status byte carries bit 5 (`$20`) or
when `wait` is 0 (the counter is set to 0 by the fetch and DEC'd to $FF by the
next one, so `counter == 0` is never read after a decrement).

Ours had release 0 from the first row, so every frame between was silent where
the original sounds -- Las Vegas voice 1's `tie_ours_only_silent` ties.

THE SPELLING (`patterns._build_raw_pattern` writes the marker, this pass
finishes it):

    the row BEFORE the KEYOFF   CMD_SETSR <the held instrument's UNCUT SR>
    last hold row of the rest   CMD_SETSR $00           (the cut: counter == 0)

**The ring is written a row early, and that is not a choice.** Goattracker
reads a row `gatetimer` calls ahead of its time (gplay.c:854, :905; the
instrument's `hard_restart_frames`) and a KEYOFF takes effect THEN, while the
row's command waits for the row's own tick 0. An SR written on the KEYOFF row
lands after the gate has already dropped on the release 0 the instrument
carries, and a released envelope does not climb back: Las Vegas traces gate
off at 302 and `0A0C` at 306, four frames of silence at the head of the ring,
which is the whole ring. Written on the row before it changes only the
release nibble of a gate that is still open.

The row before is a free hold row of the same pattern, or -- when the rest
opens a pattern, which is most of Las Vegas's default subtune -- the LAST row
of every predecessor pattern, taken only when each predecessor leads nowhere
else (a shared one would ring a rest that is not ringing) and wants the same
SR. Any other case drops the marker, the rest as it was: a late ring is a
command slot spent for nothing.

The cut is `SETSR $00` and not a zeroed release alone: it is the same pair the
player writes, and the register the `adsr` column reads.

A pattern that differs only in these markers is still one pattern under
`dedup` (`patterns._ring_key`, `_merge_ring_markers`: a marker survives a merge
only where every source carries it), so a file in which nothing rings keeps the
pattern table it had. A pattern this pass pushes past the packed-size limit is
put back as it was.

Written only where it is SAFE, every other case dropped:

* the held instrument is known (`note_passes._entry_instruments`: every
  orderlist entry into the pattern agrees, or a row in the pattern names it, or
  the entries differ but share one envelope pair);
* its release is actually zeroed (`record_envelope` with and without
  `cut_release` differ) -- an instrument whose effect byte has bit 0 keeps its
  release in the record because the effect routine re-writes the envelope
  every frame (`constants.EFFECT_PER_FRAME`), and cutting it here would be the
  defect `cut_release` already avoids;
* the KEYOFF row's command column is free or holds the `CMD_TONEPORTA 00` of a
  rest after a tied note, which the KEYOFF path never reads.
"""
from __future__ import annotations

from typing import Optional

from .constants import (CMD_SETSR, CMD_SETTEMPO, CMD_TONEPORTA, GT_FIRST_NOTE,
                        GT_KEYOFF, GT_LAST_NOTE, GT_REST, PACKED_PATTERN_LIMIT,
                        _SONG_MAX_PATTERNS)
from .note_passes import _entry_instruments, _pattern_successors
from .primitives import _speed_index
from .pulse import packed_pattern_size, pattern_rows


# The note-rise files on which the ring-out `chains` stay on. `build_sng`
# turns them off for every note-rise file because the rise claims the rows
# through a rest itself, and measured on Chimera, Game_Killer and Human_Race
# (v0.5.647) turning them on costs the rise rows it carries (tests/
# test_note_rise_rest_carry.py). Battle_of_Britain loses 2 of its 409 store
# rows to the same switch and gains the tied rests' tail: its voices 2 and 3
# end a sweep with the gate off and NO `$0000` envelope write (the original
# rings at R=$F for up to 190 frames: seconds 12-21 of the render), and with
# the chains off the instrument's zeroed release cuts all of it (aud 0.9315 ->
# 0.9387, loud 0.936 -> 0.975, v0.5.647). Keyed on the header name, as
# `stored_wave.HELD` is.
CHAINS_WITH_NOTE_RISE = frozenset({"Battle of Britain", "Monty on the Run"})

CMD_PORTAUP, CMD_PORTADOWN = 1, 2           # gcommon.h:5-6

# Test seam: False reads an open chain the way the pass did before the cut
# was carried into the next pattern (tests/test_rest_ring_open_cut.py).
_CARRY_OPEN_CUT = True

# Test seam: False settles a rest's held instrument only where every record
# that can enter the pattern has the same AD/SR pair, as the pass did before
# the SR half alone was asked (tests/test_rest_ring_shared_sr.py).
SHARED_SR = True

# Test seam: False leaves the pair at the cut's `$00` through a rest that
# follows it in the next pattern, as the pass did before the fetch's re-write
# was carried (tests/test_rest_ring_shared_sr.py).
RESTORE_AFTER_CUT = True

# Test seam: False lays every KEYOFF row a whole row of slide, as the pass did
# before the event fetch's skipped add was spent (tests/test_event_fetch_skip.py).
EVENT_FETCH_SKIP = True


def _ring_free(rows: list, q: int) -> bool:
    k = q * 4
    return (rows[k] == GT_REST and rows[k + 1] == 0
            and rows[k + 2] == 0 and rows[k + 3] == 0)


def _ring_slot(rows: list, a: int) -> bool:
    """May the ring's `CMD_SETSR` go on the row before the KEYOFF at `a`?

    A free row, or a hold row whose command column only RESTATES the slide the
    row above it already issued (`CMD_PORTAUP`/`CMD_PORTADOWN` with the same
    operand, which the decoder writes on every hold row of a sliding event):
    `CMD_SETSR` leaves `cptr->command` alone (gplay.c:428), so the slide the
    row before started goes on running and the only thing dropped is the
    restatement's `vibtime = 0` (gplay.c:408-412), which nothing reads while
    the slide is the command."""
    if a < 1:
        return False
    if _ring_free(rows, a - 1):
        return True
    if a < 2:
        return False
    k = (a - 1) * 4
    return (rows[k] == GT_REST and rows[k + 1] == 0
            and rows[k + 2] in (CMD_PORTAUP, CMD_PORTADOWN)
            and rows[k + 2:k + 4] == rows[k - 2:k])


def _carry_slide(rows: list, start: int, slide: tuple, restated: dict, pn: int,
                 mine: set, head: bool = True, rows_out: Optional[set] = None):
    """Run `slide` (a `CMD_PORTAUP`/`CMD_PORTADOWN` pair the rows before the
    KEYOFF at `start` restated) through the rest that KEYOFF opens.

    The player keeps a pattern slide in `$841A,X` and only a NOTE event
    clears it (Battle of Britain `$807C`, past the `BVS $80C0` a rest takes),
    so the pitch goes on moving for as long as the release rings. Left as
    free rows, the rest stopped the slide -- and its KEYOFF row's
    `CMD_TONEPORTA 00` (the tie's mark, which the ring no longer needs there)
    landed the voice on its note: frozen, where the original rises on
    (voice 0's 446-frame ring from frame 192: 0990 -> 0A90 by frame 259).
    The head KEYOFF row takes the slide in place of that mark; a marker row
    (`SETSR`) or a tempo row (`SETTEMPO`, the clock's row 0 of a rest pattern,
    which is not ours to move) is left alone, the slide being the command the
    player keeps (gplay.c:428 and :500 do not clear it); anything else ends
    the carry.
    `head` False starts at a pattern's top (the chain ran in from the pattern
    before) where the first row is any rest row. `rows_out`, where given,
    collects the `(pattern, row)` of every row written. Returns `(rows
    written, whether the carry reached the pattern's last row)`."""
    n = len(rows) // 4
    wrote = 0
    for r in range(start, n):
        k = r * 4
        if rows[k] == 0xFF:
            return wrote, True
        if head and r == start:
            if rows[k] != GT_KEYOFF or rows[k + 1] != 0 or tuple(
                    rows[k + 2:k + 4]) not in ((0, 0), (CMD_TONEPORTA, 0)):
                return wrote, False
        elif rows[k] not in (GT_REST, GT_KEYOFF) or rows[k + 1] != 0:
            return wrote, False
        elif rows[k + 2] in (CMD_SETSR, CMD_SETTEMPO):
            continue
        elif rows[k + 2:k + 4] != [0, 0]:
            return wrote, False
        restated[(pn, r)] = tuple(rows[k + 2:k + 4])
        mine.add((pn, r))
        if rows_out is not None:
            rows_out.add((pn, r))
        rows[k + 2:k + 4] = list(slide)
        wrote += 1
    return wrote, True


def _slide_hold_rows(rows: list, a: int, slide: tuple) -> list:
    """The rows above the ring's slot (`a - 1`) that issue `slide`: the sliding
    event's own hold rows, up to the row that began it."""
    run = []
    r = a - 2
    while r >= 0 and tuple(rows[r * 4 + 2:r * 4 + 4]) == slide:
        run.append(r)
        r -= 1
    return run[::-1]


def _ring_preds(tracks: list, count: int) -> dict:
    """(track, position) -> (pattern, repeat, what can play right before it),
    `None` standing for 'nothing': the first position of a track that never
    loops back to it. The restart's target also follows the last pattern, and
    a repeated pattern follows itself."""
    out: dict = {}
    for ti, track in enumerate(tracks):
        seq = []
        repeat, pos, restart = 1, 0, None
        while pos < len(track):
            b = track[pos]
            if b == 0xFF:
                restart = track[pos + 1] if pos + 1 < len(track) else None
                break
            if 0xE0 <= b < 0xFF:
                pos += 1
                continue
            if 0xD0 <= b < 0xE0:
                repeat = b - 0xD0 + 1
                pos += 1
                continue
            if b < count:
                seq.append((pos, b, repeat))
            repeat = 1
            pos += 1
        wrap_i = None
        if restart is not None and restart < pos:
            wrap_i = next((i for i, (ps, _p, _r) in enumerate(seq)
                           if ps >= restart), None)
        for i, (ps, p, r) in enumerate(seq):
            preds = set()
            if i:
                preds.add(seq[i - 1][1])
            if r > 1:
                preds.add(p)
            if i == wrap_i:
                preds.add(seq[-1][1])
            out[(ti, ps)] = (p, r, preds or {None})
    return out


def dither_slide(rows: list, run: list, exact: float, table: list,
                 shares: Optional[list] = None) -> bool:
    """Spend the remainder of a slide's per-call step over its rows.

    A speed-table entry is a whole number of units a call, the step the
    player's slide asks for is generally not (`patterns._scaled_exact`:
    Battle_of_Britain's 4 a frame at -S2 on 4-call rows is 8/3 a call, which
    the table rounds to 3: 4.5 a frame, 12.5% fast, and a slide that ran
    from frame 192 to 638 arrives 0x4B0 units early). Every row of `run`, in
    order, takes the entry whose running sum stays the nearest whole number to
    `n * exact` (3, 2, 3, 3, 2, 3 ...): the mean is the player's step, and the
    slide is never more than half a step off its line. All or nothing: False
    where the table has no room, and the rows are left as they were.

    `shares` gives each row of `run` the fraction of a full row it delivers
    (`event_fetch_share`): the running line is `exact * sum(shares)`, so a
    row that owes less than a row takes the entry for its own share and the
    error it leaves is not carried into the rows after it. None is every
    row a whole one."""
    if not run:
        return False
    if shares is None:
        shares = [1.0] * len(run)
    if (all(abs(w - 1.0) < 1e-12 for w in shares)
            and abs(exact - round(exact)) < 1e-9):
        return False
    picks, done, owed = [], 0, 0.0
    for w in shares:
        owed += w
        want = int(owed * exact + 0.5)
        step = max(1, min(0x7FFF, want - done))
        done += step
        i = _speed_index(table, ((step >> 8) & 0xFF, step & 0xFF))
        if not i:
            return False
        picks.append(i)
    for r, i in zip(run, picks):
        rows[r * 4 + 3] = i
    return True


def event_fetch_share(rows: list, run: list, multiplier: int,
                      row_calls: int) -> Optional[list]:
    """The share of a full row each row of a carried slide delivers.

    The player's slide add runs on every frame of an event but the one its
    fetch ran in: the fetch leaves through `JMP $831F` past the effects
    (Battle_of_Britain `$8034`/`$8054`/`$8114`; `note_row_slide`). A rest is
    an event, its KEYOFF row the fetch, so that row owes `(frames - 1) /
    frames` of a row and the hold rows after it, in the same event, a whole
    one. Voice 1 from frame 648: the original's freq steps `+8` a frame and
    stands still on frames 704, 768 and 832, the KEYOFF rows (pattern $52
    rows 32 and 64, pattern $5D row 2), 8 units each that ours kept.
    None where the rows are not a whole number of frames or there are fewer
    than two a row, and where no row of `run` is a KEYOFF."""
    m = max(1, multiplier)
    if row_calls < 2 * m or row_calls % m:
        return None
    frames = row_calls // m
    keep = (frames - 1) / frames
    shares = [keep if rows[r * 4] == GT_KEYOFF else 1.0 for r in run]
    return shares if keep < 1.0 and any(w != 1.0 for w in shares) else None


def _ring_marker(rows: list, q: int) -> bool:
    k = q * 4
    return (rows[k] == GT_REST and rows[k + 1] == 0
            and rows[k + 2] == CMD_SETSR and rows[k + 3] == 0)


def _ring_last_row(rows: list) -> int:
    """Index of the last real row (before the 0xFF terminator), or -1."""
    n = len(rows) // 4
    for r in range(n):
        if rows[r * 4] == 0xFF:
            return r - 1
    return n - 1


def _ring_occurrences(tracks: list, count: int) -> dict:
    """(track, position) -> (pattern, repeat, next pattern) for every pattern
    an orderlist plays, `next` being what plays after it (the restart's
    pattern at the end; None where the song stops). `repeat` is the `$Dn`
    prefix's count, 1 for none."""
    out: dict = {}
    for ti, track in enumerate(tracks):
        seq = []
        repeat, pos, restart = 1, 0, None
        while pos < len(track):
            b = track[pos]
            if b == 0xFF:
                restart = track[pos + 1] if pos + 1 < len(track) else None
                break
            if 0xE0 <= b < 0xFF:
                pos += 1
                continue
            if 0xD0 <= b < 0xE0:
                repeat = b - 0xD0 + 1
                pos += 1
                continue
            if b < count:
                seq.append((pos, b, repeat))
            repeat = 1
            pos += 1
        wrap = None
        if restart is not None and restart < pos:
            wrap = next((p for ps, p, _r in seq if ps >= restart), None)
        for i, (ps, p, r) in enumerate(seq):
            nxt = seq[i + 1][1] if i + 1 < len(seq) else wrap
            out[(ti, ps)] = (p, r, nxt)
    return out


def rest_ring_pass(patterns, ring_envelopes: dict, cut_envelopes: dict,
                   tracks=None, log=None, chains: bool = True,
                   untie_instruments: Optional[frozenset] = None,
                   speed_table: Optional[list] = None,
                   slide_exact: Optional[list] = None,
                   row_calls: int = 0, multiplier: int = 1):
    """Finish the rest-end markers `_build_raw_pattern` wrote; returns
    `(patterns, tracks)` -- a pattern played where one rest follows and a tie
    elsewhere is copied, and only the positions that want the ring repointed.

    `ring_envelopes` / `cut_envelopes` map a Goattracker instrument number to
    the `(ad, sr)` pair emitted without / with `cut_release`. Every marker the
    decoder wrote is either turned into the ring and the cut or taken out
    again, so a pattern that gets neither is the pattern it always was.

    `chains` admits the two rests a tied note's release reaches past the
    first one: a rest entered ringing (a KEYOFF straight after an uncut rest,
    whose cut is marked by `patterns` `ring_chain`) and a tied chain that
    runs off the pattern uncut. False reads both the way this pass did
    before them -- the caller turns it off where the note rise's per-row
    programs (`goatwriter.note_rise`, run later) want the same command
    column through the rest (Chimera, Game_Killer, Battle_of_Britain,
    Human_Race).

    `untie_instruments` names the Goattracker instruments whose KEYOFF loses
    the `CMD_TONEPORTA 00` of a tied note once its ring stood (see the end of
    the pass); None, the default, leaves every tie. `build_sng` passes the
    instruments that carry a vibrato, and only for the CLASSIC vibrato engine
    (`det.vibrato_offset`): its oscillator runs through a rest, so the tie's
    `vibtime` restart is the defect there. The triangle engine gates the
    vibrato on the event's length and the original stops it at the gate-off
    (Confuzion's B-4, calls 3158-3176: centre, then static for 12 frames),
    which the tie's restart delay approximates and the untie does not; an
    instrument with no vibrato has nothing to restart, so its tie stays and
    its bytes with it.

    `speed_table` (the song's, grown in place) and `slide_exact` (each entry's
    unrounded per-call step, `patterns.SpeedTable.exact`) let a slide this pass
    carries through a rest be laid at the player's own rate (`dither_slide`);
    without them it runs at the table's rounded one.
    """
    entry = _entry_instruments(tracks, patterns) if tracks else {}
    successors = _pattern_successors(tracks, len(patterns)) if tracks else {}
    out = [list(p) for p in patterns]
    unknown = inert = 0
    # (pattern, KEYOFF row, cut-marker row, SR) for every rest that should ring.
    wanted = []
    # (pattern, KEYOFF row, SR): a rest chain entered from a tied note in this
    # very pattern that runs off its end with no cut marker -- the bit-5
    # rests that never cut, or a chain whose cut the 94-row slicing put in the
    # next pattern. It rings with no cut of its own (see the end of the loop).
    wanted_open = []
    # pattern -> row of the first cut marker that follows nothing but free
    # rests from the pattern's top: where a chain that ran off the end of the
    # PREVIOUS pattern is cut (the 94-row slicing put the cut here).
    lead_cut: dict = {}
    # (pattern, KEYOFF row) -> the instruments that may be held there.
    held_of: dict = {}

    def held_pair(named, live, held, shared):
        if named or len(held) == 1:
            return ring_envelopes.get(live), cut_envelopes.get(live), bool(live)
        if shared is not None:
            return shared[0], shared[1], True
        return None, None, False
    for pn, rows in enumerate(out):
        n = len(rows) // 4
        held = entry.get(pn, set())
        live = next(iter(held)) if len(held) == 1 else 0
        # Several instruments entered, one envelope pair: settled all the same.
        pairs = {(ring_envelopes.get(i), cut_envelopes.get(i)) for i in held}
        shared = next(iter(pairs)) if len(pairs) == 1 else None
        # ... and so are several pairs that differ only in AD: the ring and
        # the cut are both `CMD_SETSR`, and the SR half is all this pass
        # reads of a pair (`ring[1]`, `cutd[1]`). Battle_of_Britain's rest
        # pattern is entered on records `00FF`, `00FF` and `0FFF`; unsettled,
        # its cut marker was taken out and the tied chain that runs into it
        # rang on to the next note, 128 frames past the `$0000` the player
        # writes on the chain's last non-bit-5 rest ($8117-$8133).
        if (shared is None and SHARED_SR and len(pairs) > 1
                and all(r is not None and c is not None for r, c in pairs)
                and len({(r[1], c[1]) for r, c in pairs}) == 1):
            shared = next(iter(pairs))
        named = False
        open_at = None
        tied_open = False
        lead_free = True
        for r in range(n):
            k = r * 4
            if rows[k] == 0xFF:
                break
            if lead_free:
                if _ring_marker(rows, r):
                    lead_cut[pn] = r
                    lead_free = False
                elif not _ring_free(rows, r):
                    lead_free = False
            if rows[k + 1]:
                live = rows[k + 1]
                named = True
            if rows[k] == GT_KEYOFF:
                if (open_at is not None and rows[k + 1] == 0
                        and rows[k + 2] == 0 and rows[k + 3] == 0):
                    # A rest straight after a rest that did not cut: the
                    # release that began at the FIRST KEYOFF is still
                    # sounding (`patterns` `ring_chain`), so the chain rings
                    # from there and this KEYOFF, on a gate already shut,
                    # changes nothing.
                    if not chains:
                        open_at = None      # its marker becomes an orphan
                    continue
                # Free, or the `CMD_TONEPORTA 00` a rest after a tied note is
                # given (`pending_tie`): the packed player's KEYOFF path
                # never reads it (player.s `mt_gate` precedes the
                # TONEPORTA test in `mt_normalnote`).
                open_at = r if (rows[k + 1] == 0 and (
                    (rows[k + 2], rows[k + 3]) in ((0, 0), (CMD_TONEPORTA, 0)))
                    ) else None
                tied_open = (open_at is not None
                             and rows[k + 2] == CMD_TONEPORTA)
                continue
            if open_at is not None and _ring_free(rows, r):
                continue
            if open_at is not None and _ring_marker(rows, r):
                ring, cutd, known = held_pair(named, live, held, shared)
                if not known:
                    unknown += 1
                elif ring is None or cutd is None or ring[1] == cutd[1]:
                    inert += 1
                else:
                    wanted.append((pn, open_at, r, ring[1] & 0xFF))
                    held_of[(pn, open_at)] = (
                        {live} if named or len(held) == 1 else set(held))
                    open_at = None
                    continue
                rows[k + 2:k + 4] = [0, 0]
            elif _ring_marker(rows, r) and r != _ring_last_row(rows):
                rows[k + 2:k + 4] = [0, 0]          # an orphan: no KEYOFF
            open_at = None
        if chains and open_at is not None and tied_open and open_at > 0:
            # The chain is still open where the pattern ends. Its first
            # KEYOFF carries the `CMD_TONEPORTA 00` of a tied note, so the
            # gate it shuts was open and the player's rest re-wrote the
            # record's SR over it (Kentilla `37 77 77 57`, `$AC23`): the
            # release sounds. Rung with no cut, so a cut the slicing moved
            # into the next pattern is dropped and the ring runs into the
            # next attack -- a tick late at most, against a rest that was
            # silent from its first frame.
            ring, cutd, known = held_pair(named, live, held, shared)
            if not known:
                unknown += 1
            elif ring is None or cutd is None or ring[1] == cutd[1]:
                inert += 1
            else:
                wanted_open.append((pn, open_at, ring[1] & 0xFF))
                held_of[(pn, open_at)] = (
                    {live} if named or len(held) == 1 else set(held))

    opening = {pn: sr for pn, a, _m, sr in wanted if a == 0}

    def successor_ok(x: int, sr: int) -> bool:
        """May a ring written on the LAST row of a pattern be left there for
        a successor `x`? Yes where `x` is a rest that wants this very SR, a
        rest of its own (a KEYOFF rings at the held release whether or not it
        is cut), or opens on a plain note, whose attack reloads the
        instrument's SR over it (gplay.c:397). No where it opens on a tie --
        a TONEPORTA loads nothing -- or on the middle of an event."""
        if x in opening:
            return opening[x] == sr
        if x >= len(out) or not out[x] or out[x][0] == 0xFF:
            return False
        note, cmd = out[x][0], out[x][2]
        if note == GT_KEYOFF:
            return True
        return GT_FIRST_NOTE <= note <= GT_LAST_NOTE and cmd != CMD_TONEPORTA

    # KEYOFF rows whose ring this pass wrote, untied after the roll-back below.
    ringing: list = []

    mine: set = set()             # (pattern, row) this pass leaves behind
    # (pattern, row) -> the slide restatement a ring's SETSR replaced.
    restated: dict = {}
    # pattern -> the slide its rows carry up to its last row, still running
    carry_end: dict = {}
    # (pattern, row) of every row of a slide this pass carried: its hold rows
    # and the rows it was carried over, laid at the player's rate at the end.
    slide_rows: set = set()
    # The rests that open inside their pattern put the ring on the row before.
    for pn, a, m, sr in wanted:
        if a > 0 and _ring_slot(out[pn], a):
            was = tuple(out[pn][(a - 1) * 4 + 2:(a - 1) * 4 + 4])
            restated[(pn, a - 1)] = was
            out[pn][(a - 1) * 4 + 2:(a - 1) * 4 + 4] = [CMD_SETSR, sr]
            if was != (0, 0):
                slide_rows.update((pn, h) for h in _slide_hold_rows(out[pn], a, was))
                _w, whole = _carry_slide(out[pn], a, was, restated, pn, mine,
                                         rows_out=slide_rows)
                if whole:
                    carry_end[pn] = was
            ringing.append((pn, a))
            mine.update({(pn, a - 1), (pn, m)})
    rung_open = 0
    placed_open = []
    for pn, a, sr in wanted_open:
        if _ring_slot(out[pn], a):
            was = tuple(out[pn][(a - 1) * 4 + 2:(a - 1) * 4 + 4])
            restated[(pn, a - 1)] = was
            out[pn][(a - 1) * 4 + 2:(a - 1) * 4 + 4] = [CMD_SETSR, sr]
            if was != (0, 0):
                slide_rows.update((pn, h) for h in _slide_hold_rows(out[pn], a, was))
                _w, whole = _carry_slide(out[pn], a, was, restated, pn, mine,
                                         rows_out=slide_rows)
                if whole:
                    carry_end[pn] = was
            ringing.append((pn, a))
            mine.add((pn, a - 1))
            rung_open += 1
            placed_open.append(pn)

    # The rests that open a pattern put it on the last row of whatever plays
    # before them -- per orderlist POSITION, because a pattern that leads to a
    # rest in one place and a tie in another can carry the ring in only one of
    # them; the others get a copy (filters.free_running_fetch_holds' rule).
    new_tracks = [list(t) for t in tracks] if tracks else []
    occurrences = _ring_occurrences(new_tracks, len(out)) if tracks else {}

    # A slide still running at the end of its pattern runs on into the rest
    # patterns that follow (the chain is many rest events; the 94-row slicing
    # and `dedup` put them in patterns of their own). A pattern takes it only
    # where EVERY orderlist position that plays it follows a pattern carrying
    # that same slide out, because a rest pattern is shared and a slide it
    # wrote where the original has none would move a voice that stands still.
    if carry_end and occurrences:
        guards: dict = {}
        firsts_c: set = set()
        seen_c: set = set()
        for (ti, ps), (q, repeat, nxt) in sorted(occurrences.items()):
            if ti not in seen_c:
                seen_c.add(ti)
                firsts_c.add(q)
            if nxt is not None:
                guards.setdefault(nxt, set()).add(q)
            if repeat > 1:
                guards.setdefault(q, set()).add(q)
        grew = True
        while grew:
            grew = False
            for x in range(len(out)):
                if x in carry_end or x in firsts_c or not guards.get(x):
                    continue
                slides = {carry_end.get(g) for g in guards[x]}
                if len(slides) != 1 or None in slides:
                    continue
                w, whole = _carry_slide(out[x], 0, next(iter(slides)), restated,
                                        x, mine, head=False,
                                        rows_out=slide_rows)
                if whole and w:
                    carry_end[x] = next(iter(slides))
                grew = grew or bool(w)

    # A rest pattern some other part of the song plays after a pattern that
    # does NOT carry the slide cannot take it in place, and used to leave the
    # slide to stop where it began (Battle_of_Britain's voices 0 and 1 end
    # their chain in pattern 80, which a third place plays after a plain rest:
    # the slide stopped at frame ~520 where the original's runs to 638, the
    # note that clears it). The positions that follow a carrier get a copy
    # that carries it, one per (pattern, slide), and are pointed at it.
    carry_copies = 0
    made: dict = {}
    if carry_end and occurrences:
        again = True
        while again:
            again = False
            preds = _ring_preds(new_tracks, len(out))
            for (ti, ps), (q, repeat, before) in sorted(preds.items()):
                if q in carry_end or repeat > 1 or None in before:
                    continue
                slides = {carry_end.get(g) for g in before}
                if len(slides) != 1 or None in slides:
                    continue
                slide = next(iter(slides))
                if (q, slide) not in made:
                    if len(out) >= _SONG_MAX_PATTERNS:
                        continue
                    c = len(out)
                    edited = list(out[q])
                    restated.update({(c, r): v for (p, r), v
                                     in list(restated.items()) if p == q})
                    wrote, whole = _carry_slide(edited, 0, slide, restated, c,
                                                mine, head=False,
                                                rows_out=slide_rows)
                    if (not wrote or packed_pattern_size(pattern_rows(edited))
                            > PACKED_PATTERN_LIMIT):
                        made[(q, slide)] = None
                        for key in [k for k in restated if k[0] == c]:
                            del restated[key]
                        mine.difference_update({m for m in mine if m[0] == c})
                        slide_rows.difference_update(
                            {m for m in slide_rows if m[0] == c})
                        continue
                    out.append(edited)
                    mine.update({(c, r) for (p, r) in list(mine) if p == q})
                    if whole:
                        carry_end[c] = slide
                    made[(q, slide)] = c
                    carry_copies += 1
                c = made[(q, slide)]
                if c is None:
                    continue
                new_tracks[ti][ps] = c
                again = True
        if carry_copies:
            occurrences = _ring_occurrences(new_tracks, len(out))

    # The cut of a chain that ran off the end of its pattern. The ring was
    # rung with no cut of its own because the slicing put the chain's last
    # rest in the pattern that plays next, whose cut marker was then taken
    # out as an orphan (no KEYOFF in that pattern): the ring ran on to the
    # next attack at the held release, Kentilla's record 0 at $F for 25 s
    # where the original zeroes the pair on the chain's last tick. The marker
    # comes back where the open chain's pattern is followed by one pattern
    # only, and that pattern is reached from nowhere else.
    cut_next = 0
    if placed_open and occurrences and _CARRY_OPEN_CUT:
        preds: dict = {}
        firsts: set = set()
        seen_track: set = set()
        for (ti, ps), (q, repeat, nxt) in sorted(occurrences.items()):
            if ti not in seen_track:
                seen_track.add(ti)
                firsts.add(q)
            if nxt is not None:
                preds.setdefault(nxt, set()).add(q)
            if repeat > 1:
                preds.setdefault(q, set()).add(q)
        for pn in dict.fromkeys(placed_open):
            here = [(r, nxt) for (q, r, nxt) in occurrences.values()
                    if q == pn]
            x = here[0][1] if here else None
            if (x is None or x == pn or x >= len(out) or x not in lead_cut
                    or any(r > 1 or nxt != x for r, nxt in here)
                    or preds.get(x) != {pn} or x in firsts):
                continue
            m = lead_cut[x]
            out[x][m * 4 + 2:m * 4 + 4] = [CMD_SETSR, 0]
            mine.add((x, m))
            cut_next += 1
    asks: dict = {}                       # pattern -> {position: (SR, opener)}
    for (ti, pos), (q, repeat, nxt) in occurrences.items():
        sr = opening.get(nxt)
        if sr is None:
            continue
        last = _ring_last_row(out[q])
        succs = {nxt} | ({q} if repeat > 1 else set())
        if (last >= 0 and _ring_marker(out[q], last)
                and all(successor_ok(x, sr) for x in succs)):
            asks.setdefault(q, {})[(ti, pos)] = (sr, nxt)
    clone_of: dict = {}
    openers_rung: set = set()
    for q, asked in asks.items():
        everywhere = [o for o, (qq, _r, _n) in occurrences.items() if qq == q]
        sigs = {o: (asked[o][0] if o in asked else None) for o in everywhere}
        distinct = list(dict.fromkeys(sigs.values()))
        number = {None: q}
        for sig in distinct:
            if sig is None:
                continue
            edited = list(out[q])
            last = _ring_last_row(edited)
            edited[last * 4 + 3] = sig
            if packed_pattern_size(pattern_rows(edited)) > PACKED_PATTERN_LIMIT:
                number[sig] = None
            elif None not in distinct and sig == distinct[0]:
                out[q] = edited                     # every position agrees
                number[sig] = q
                mine.add((q, last))
            elif len(out) >= _SONG_MAX_PATTERNS:
                number[sig] = None
            else:
                number[sig] = len(out)
                clone_of[len(out)] = q
                mine.add((len(out), last))
                out.append(edited)
        for o in everywhere:
            n = number[sigs[o]]
            if sigs[o] is not None and n is not None:
                new_tracks[o[0]][o[1]] = n
                openers_rung.add(asked[o][1])
    clones = len(clone_of)

    # A rest that got no ring has no use for its cut: only the markers of
    # rests that were given one stay, and a copy keeps what its source kept.
    declined = 0
    for pn, a, m, sr in wanted:
        if (pn, m) in mine or (a == 0 and pn in openers_rung):
            mine.add((pn, m))
        else:
            declined += 1
    for c, q in clone_of.items():
        mine.update({(c, r) for (p, r) in mine if p == q})
    for pn, rows in enumerate(out):
        for r in range(len(rows) // 4):
            if rows[r * 4] != 0xFF and _ring_marker(rows, r) and (pn, r) not in mine:
                rows[r * 4 + 2:r * 4 + 4] = [0, 0]  # an exit no rest took up

    # The pair comes back at the next fetch. The cut is `$0000` on the
    # rest's last tick ($812E-$8133), and the event after it -- a rest too,
    # its gate mask shut -- falls through the shared tail that re-writes the
    # record's AD and SR ($80EB-$80F4): Battle_of_Britain voice 1 reads
    # `0000` on frames 510-511 and `00FF` again from 512, on an envelope the
    # cut already ran to zero and a shut gate cannot raise. Ours kept the
    # `$00` to the next note, the same silence under a register the `adsr`
    # column reads as wrong for the whole rest. Where a pattern ends on a
    # cut this pass wrote and every pattern that plays next opens on a rest
    # reached from such cuts only, the first row of that rest with a free
    # column (or a slide this pass carried there, inaudible by then) takes
    # the ring's SR back.
    restored = 0
    if RESTORE_AFTER_CUT and tracks:
        cut_sr = {(pn, m): sr for pn, _a, m, sr in wanted}
        source = dict(clone_of)
        source.update({c: q for (q, _s), c in made.items() if c is not None})
        before: dict = {}
        first_played: set = set()
        seen_ti: set = set()
        for (ti, _ps), (q, repeat, nxt) in sorted(
                _ring_occurrences(new_tracks, len(out)).items()):
            if ti not in seen_ti:
                seen_ti.add(ti)
                first_played.add(q)
            if nxt is not None:
                before.setdefault(nxt, set()).add(q)
            if repeat > 1:
                before.setdefault(q, set()).add(q)

        def cut_of(q: int):
            last = _ring_last_row(out[q])
            if (last < 0 or not _ring_marker(out[q], last)
                    or (q, last) not in mine):
                return None
            src = q
            while (src, last) not in cut_sr and src in source:
                src = source[src]
            return cut_sr.get((src, last))
        for x, rows in enumerate(out):
            if (x in first_played or not before.get(x) or len(rows) < 4
                    or rows[0] != GT_KEYOFF):
                continue
            srs = {cut_of(q) for q in before[x]}
            if len(srs) != 1 or None in srs:
                continue
            for r in range(len(rows) // 4):
                k = r * 4
                if rows[k] == 0xFF or (r and rows[k] != GT_REST):
                    break
                if rows[k + 1]:
                    continue
                if ((rows[k + 2], rows[k + 3]) == (0, 0)
                        or ((x, r) in slide_rows and rows[k + 2]
                            in (CMD_PORTAUP, CMD_PORTADOWN))):
                    restated.setdefault((x, r), tuple(rows[k + 2:k + 4]))
                    rows[k + 2:k + 4] = [CMD_SETSR, next(iter(srs))]
                    mine.add((x, r))
                    slide_rows.discard((x, r))
                    restored += 1
                    break

    # A command column costs packed bytes (greloc.c packpattern): a pattern
    # this pass pushed past the limit goes back to what it was.
    rolled = 0
    for pn, rows in enumerate(out):
        if packed_pattern_size(pattern_rows(rows)) <= PACKED_PATTERN_LIMIT:
            continue
        bare = list(rows)
        for p, r in mine:
            if p == pn:
                bare[r * 4 + 2:r * 4 + 4] = list(restated.get((p, r), (0, 0)))
        if packed_pattern_size(pattern_rows(bare)) <= PACKED_PATTERN_LIMIT:
            out[pn] = bare
            rolled += 1
    # The slides this pass carried, at the player's rate rather than the speed
    # table's rounded one (`dither_slide`). Last of the edits, on what stays:
    # a pattern the roll-back put back has no carried slide to lay, and one
    # the extra distinct data bytes would push over the packed limit keeps the
    # rounded entry.
    dithered = 0
    if speed_table is not None and slide_exact and slide_rows:
        for pn in sorted({p for p, _r in slide_rows}):
            groups: dict = {}
            for r in sorted(r for p, r in slide_rows if p == pn):
                k = r * 4
                if (out[pn][k + 2] in (CMD_PORTAUP, CMD_PORTADOWN)
                        and 0 < out[pn][k + 3] <= len(slide_exact)):
                    groups.setdefault(tuple(out[pn][k + 2:k + 4]),
                                      []).append(r)
            for (_cmd, idx), run in groups.items():
                trial = list(out[pn])
                grown = list(speed_table)
                shares = (event_fetch_share(trial, run, multiplier, row_calls)
                          if EVENT_FETCH_SKIP and row_calls else None)
                if not dither_slide(trial, run, slide_exact[idx - 1], grown,
                                    shares):
                    continue
                if packed_pattern_size(pattern_rows(trial)) > PACKED_PATTERN_LIMIT:
                    continue
                speed_table[:] = grown
                out[pn] = trial
                dithered += 1
    # The `CMD_TONEPORTA 00` a rest after a tied note is given only marks that
    # the gate was open (`tied_open`, read above). Left on a KEYOFF whose ring
    # stood, the packed player runs it a tick after the row -- freq = note and
    # `vibtime` = 0 -- which re-centres a vibrato the original keeps running
    # through the rest (Thrust's opening, calls 328 -> 338; aud .71 -> .73 only
    # together with `unison_vibrato.MEASURED_START`). After the size roll-back
    # on purpose: the column counted toward the limit, and a ring that was put
    # back leaves the tie the pass found.
    for pn, a in ringing:
        if (untie_instruments is None or not held_of.get((pn, a))
                or not held_of[(pn, a)] <= untie_instruments):
            continue
        k = a * 4
        if (out[pn][k] == GT_KEYOFF and out[pn][k + 2] == CMD_TONEPORTA
                and out[pn][k + 3] == 0
                and out[pn][k - 2] == CMD_SETSR):
            out[pn][k + 2:k + 4] = [0, 0]
    if log is not None and (wanted or wanted_open or unknown or inert):
        log(f"Rest ring-out...........: {len(wanted) - declined} rest(s) "
            f"ring at the held instrument's release, cut on their last tick"
            + (f", {rung_open} tied rest chain(s) ring uncut to the next "
               "note" if rung_open else "")
            + (f", {cut_next} of them cut where the slicing moved their "
               "last rest" if cut_next else "")
            + (f", {restored} pair(s) put back at the rest after a cut"
               if restored else "")
            + (f", {clones} pattern copy(ies)" if clones else "")
            + (f", {carry_copies} copy(ies) carrying a slide on"
               if carry_copies else "")
            + (f", {dithered} slide run(s) at the player's rate"
               if dithered else "")
            + (f", {declined} with no free row before them" if declined
               else "")
            + (f", {unknown} whose held instrument could not be settled"
               if unknown else "")
            + (f", {inert} on an instrument whose release is not cut"
               if inert else "")
            + (f", {rolled} pattern(s) put back over the packed-size limit"
               if rolled else ""))
    return out, (new_tracks if tracks else tracks)

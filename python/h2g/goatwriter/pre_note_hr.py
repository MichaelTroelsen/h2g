"""A second envelope event before each note: the player's pre-note hard restart.

**The mechanism, read off the player.** The six interleaved-classic players
(Go_Go_Dash, Lakers_vs_Celtics, Lion_Heart, Pacific_Coast, Radio_ACE,
Sun_Never_Shines) keep a per-voice countdown (`$1A2A,X` in Go_Go_Dash). The note
reader sets it to the note's length in frames minus two (`$19D6` .. `$1A1A`:
`SBC #$02`, and `0` for a note under seven frames), and the voice loop
decrements it every tick; when it reaches zero the player writes a CONSTANT
attack/decay and sustain/release pair to the voice (`$10DF LDA #$0F / STA
$D405,Y / LDA #$01 / STA $D406,Y`; `$FF`/`$F0` in Sun_Never_Shines). Measured
over the first 6000 play calls of each (`census_pre.py`): of the writes of
that pair, **every one lands exactly 2 calls before a gate-on edge** (Go_Go_Dash
1702 of 1702, Lakers 893 of 893, Lion_Heart 736, Pacific_Coast 392, Radio_ACE
433, Sun_Never_Shines 1112). The gate has been off for 1 to 4 calls by then in
Go_Go_Dash, 1 to 16 elsewhere; it is a second event, 2 frames before the
attack, and not the gate-off.

**Why no existing lever reaches it.** Goattracker has ONE event before a note:
at `tick == gatetimer` it clears the gate AND (unless the record's gatetimer
has bit `$80`) writes `adparam` (`gplay.c:925-937`). `keep_hard_restart` puts
the HR where the gate-off is, so the pair arrives with the gate-off, 8 calls
before the attack at best (`hard_restart_frames 2`), 14 at worst, and the
original's gate-off is 12-16 calls ahead: Go_Go_Dash aud .9337 -> .9228 with
the gate welded to the HR, .8926 with the HR at the gate-off. A tail cut
short costs more than the hard restart gains, so the timing has to be right.

**The lever.** A `CMD_SETWAVEPTR` on the rest row before the note, pointing at
a small shared wavetable program that waits and then writes the pair:

    delay rows (`at` calls in all)           ; `(d, $80)`, d + 1 calls each
    $F6 SR                                   ; CMD_SETSR from the wavetable
    $F5 AD                                   ; CMD_SETAD, the call after
    $FF 00                                   ; stop

`calls` is the row length in play calls, `lead` is `2 * multiplier` and the
next note's gate edge shows `onset` calls after its tick 0 (`ONSET_CALL` for a
record whose first waveform is a test value, 0 where it carries the gate). The
pair is COMPLETE `lead` calls before the edge, as the original's single write
is: AD lands on call `calls + onset - lead` of the last row and SR the call
before, `at = calls + onset - lead - 1` (a wavetable row after a delay of `d`
runs `d + 1` calls later, `gplay.c:670-720`; the command is executed by
`wave >= $F0`, `gplay.c:536-`). Two wavetable rows because one row writes one
register. Placed on the FINISHED song, like `release_row`'s KEYOFFs, because
later passes key rows by pattern number.

**What a command row costs.** A wavetable command row jumps to the pulse step
and skips the tick-N effects of its call (`gplay.c:536-`), so each of the two
calls drops one step of a running vibrato or portamento: Go_Go_Dash
`travel` .929 -> .904. Writing SR alone (`with_ad=False`) halves it and loses
`adsr` (.819 -> .814 against .910): AD sounds nothing, SR is the envelope.

**Which rows.** The free rest row (no instrument, no command) just before a
note that does not tie, of a note that spans at least `ceil(7 * multiplier /
calls)` rows -- the player's `n >= 7` frames. The note's start is the last
non-tied note row of the pattern; where the pattern opens on the rest, the
note began earlier and is counted as at least one row longer than the rows
seen. A pattern its positions want differently is copied (as `release_row`).

**What it replaces, and the guard.** The SETWAVEPTR replaces the running
wavetable program of the note whose last row this is, so a row is written only
where that program has STOPPED before the row starts (`program_calls`: the
program the note row's own `CMD_SETWAVEPTR` or else the record names, run to its
`FF 00`; a jump back into itself is an arpeggio or alternation loop and is never
cut). Unguarded, Go_Go_Dash loses its arpeggio loops on voice 0 and `tie_ratio`
falls .897 -> .594 (measured). The guard leaves voice 0 almost entirely alone:
14 of the original's 314 pre-note writes against voice 1's 299 of 387 and voice
2's 173 of 163 (first 12000 calls, `hrcount.py`).

**Measured** (`-t 180 --presets --sound`, `pre_note_hr` forced on one file at
a time, shipped presets otherwise). Go_Go_Dash aud .9337 -> .9352, adsr .819
-> .910; Lion_Heart (multiplier 3) aud .9375 -> .9403, adsr .917 -> .938.
Lakers_vs_Celtics .9485 -> .9420, Pacific_Coast .9419 -> .9409, Radio_ACE
.9498 -> .9491 and Sun_Never_Shines .9364 -> .9321 (a pair of `$FF`/`$F0`, no
release at all) go the wrong way, so the option is per song and never a
default: at multiplier 1 each command row costs a whole frame of vibrato.

The pair is read from the player bytes (`find_hr_pair`): the unique constant
`LDA #ad / STA $D405,Y|X|abs / LDA #sr / STA $D406,Y|X|abs` in the file.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from .constants import (CMD_SETWAVEPTR, CMD_TONEPORTA, GT_KEYOFF, GT_LAST_NOTE,
                        GT_REST, HEADER_LEN, PACKED_PATTERN_LIMIT)
from .call_phase import ONSET_CALL
from .release_row import release_row_plan

# The player's own `SBC #$02` at `$1A1A` (Go_Go_Dash): the pair is written two
# frames before the note.
HR_LEAD_FRAMES = 2
# ... for a note of at least this many frames (`CMP #$07` at `$1A12`).
HR_MIN_NOTE_FRAMES = 7

# Wavetable command rows (`gplay.c:536`: `wave & 0xf` is the pattern command).
WAVE_CMD_SETAD = 0xF0 | 0x05
WAVE_CMD_SETSR = 0xF0 | 0x06
GT_MAX_TABLELEN = 255
# Record layout (gcommon.h INSTR): the first waveform sits at byte 8.
_FIRSTWAVE = 8
_RECORD_LEN = 25

# Test seam: False leaves every rest row where it is (tests/test_pre_note_hr.py).
ENABLED = True

_PAIR_AD_SR = re.compile(rb"\xA9(.)[\x99\x9D\x8D]\x05\xD4\xA9(.)[\x99\x9D\x8D]\x06\xD4",
                         re.S)
_PAIR_SR_AD = re.compile(rb"\xA9(.)[\x99\x9D\x8D]\x06\xD4.{0,6}?\xA9(.)[\x99\x9D\x8D]\x05\xD4",
                         re.S)


def find_hr_pair(data: bytes) -> Optional[Tuple[int, int]]:
    """The (AD, SR) constant pair the player writes before a note, or None
    where the file writes none or more than one distinct pair."""
    found = {(m.group(1)[0], m.group(2)[0]) for m in _PAIR_AD_SR.finditer(data)}
    found |= {(m.group(2)[0], m.group(1)[0]) for m in _PAIR_SR_AD.finditer(data)}
    return next(iter(found)) if len(found) == 1 else None


def min_note_rows(calls: int, multiplier: int) -> int:
    """Rows a note must span for the player to write the pair before the next
    one: `HR_MIN_NOTE_FRAMES` frames of `multiplier` calls, in rows of `calls`."""
    if calls <= 0:
        return 0
    return max(2, -(-HR_MIN_NOTE_FRAMES * max(1, multiplier) // calls))


def delay_rows(count: int) -> List[Tuple[int, int]]:
    """Wavetable delay rows holding exactly `count` calls (`d + 1` each)."""
    rows: List[Tuple[int, int]] = []
    while count > 0:
        d = min(count, 16) - 1
        rows.append((d, 0x80))
        count -= d + 1
    return rows


def onset_calls(blob: bytes, instr_at: int) -> Dict[int, int]:
    """{Goattracker instrument: the call, from a note's tick 0, on which its
    gate edge shows}: 0 where the record's first waveform carries the gate
    (`gplay.c:352-361`: bit 0 set, or `$FF`), `ONSET_CALL` where it is a test
    or gate-off value, or none, and the wavetable's first entry opens the gate
    a call on."""
    out: Dict[int, int] = {}
    for n in range(blob[instr_at]):
        fw = blob[instr_at + 1 + n * _RECORD_LEN + _FIRSTWAVE]
        out[n + 1] = 0 if (fw >= 0xFF or (fw < 0xFE and fw & 1)) else ONSET_CALL
    return out


def hr_block(calls: int, multiplier: int, pair: Tuple[int, int],
             with_ad: bool = True, onset: int = ONSET_CALL
             ) -> Optional[List[Tuple[int, int]]]:
    """The wavetable program that writes `pair` `HR_LEAD_FRAMES` frames
    before the next note's gate edge, which is `onset` calls after the tick 0
    of the row after one of `calls` calls: the SR write is call
    `calls + onset - lead` of the last row. None where that is not inside the
    row."""
    at = (calls + onset - HR_LEAD_FRAMES * max(1, multiplier)
          - (1 if with_ad else 0))
    if at < 1 or at >= calls:
        return None
    ad, sr = pair
    rows = delay_rows(at) + [(WAVE_CMD_SETSR, sr)]
    if with_ad:
        rows.append((WAVE_CMD_SETAD, ad))
    return rows + [(0xFF, 0x00)]


def program_calls(wtbl: List[Tuple[int, int]], start: int) -> Optional[int]:
    """Play calls a wavetable program from 1-based row `start` runs before it
    stops (`FF 00`, or a pointer of 0), or None where it jumps back into
    itself: a looping program (an arpeggio, a held alternation) is still
    running on the last row of a note, and SETWAVEPTR would cut it. A delay
    row `d` holds `d + 1` calls, any other row one (`gplay.c:670-720`)."""
    if not start:
        return 0
    ptr, total, seen = start, 0, set()
    while 1 <= ptr <= len(wtbl):
        if ptr in seen:
            return None
        seen.add(ptr)
        left, right = wtbl[ptr - 1]
        if left == 0xFF:
            if right == 0:
                return total
            ptr = right         # into another program's tail: no call
            continue
        total += left + 1 if left <= 0x0F else 1
        ptr += 1
    return total


_ONSET_SHIFT = 8


def _walker(multiplier: int, wtbl: List[Tuple[int, int]],
            record_ptr: Dict[int, int], onsets: Dict[int, int]):
    """The per-pattern walk `release_row_plan` takes. `record_ptr` maps a
    Goattracker instrument to the wavetable row its record starts at; a
    `CMD_SETWAVEPTR` on a row replaces that program from that row on (the
    arpeggio and alternation loops a note row starts are all of this kind, and
    a loop is still running on the note's last row). A planned row is
    `row | onset << 8`: `onset` of the instrument the NEXT note plays (named on
    its row, else the one carried -- a note across a pattern boundary is read
    as the carried one)."""
    memo: Dict[int, Optional[int]] = {}

    def duration(ptr: int) -> Optional[int]:
        if ptr not in memo:
            memo[ptr] = program_calls(wtbl, ptr)
        return memo[ptr]

    def make(calls: int):
        kmin = min_note_rows(calls, multiplier)

        def walk(pattern: List[int], instr: int, _ok):
            rows = len(pattern) // 4
            if rows and pattern[4 * (rows - 1)] == 0xFF:
                rows -= 1
            start: Optional[int] = None     # row of the last note start
            prog: Optional[Tuple[int, int]] = None   # (row, wavetable ptr)

            def length(r: int) -> int:
                return r - start + 1 if start is not None else r + 2

            def free_rest(r: int) -> bool:
                note, named, cmd, _d = pattern[4 * r:4 * r + 4]
                return note in (GT_REST, GT_KEYOFF) and not named and cmd == 0

            def settled(r: int) -> bool:
                """The program running at row `r` has stopped before the row
                starts. Unknown (the note began in an earlier pattern): no."""
                if start is None or prog is None:
                    return False
                d = duration(prog[1])
                return d is not None and d <= (r - prog[0]) * calls

            first_note = (rows > 0 and pattern[0] <= GT_LAST_NOTE
                          and pattern[2] != CMD_TONEPORTA)
            want = set()
            for r in range(rows):
                note, named, cmd, data = pattern[4 * r:4 * r + 4]
                if named:
                    instr = named
                if note <= GT_LAST_NOTE and cmd != CMD_TONEPORTA:
                    start = r
                    prog = (r, record_ptr.get(instr, 0))
                if cmd == CMD_SETWAVEPTR:
                    prog = (r, data)
                if free_rest(r) and r + 1 < rows:
                    nn, _nm, ncmd, _nd = pattern[4 * (r + 1):4 * (r + 1) + 4]
                    if (nn <= GT_LAST_NOTE and ncmd != CMD_TONEPORTA
                            and length(r) >= kmin and settled(r)):
                        nxt = pattern[4 * (r + 1) + 1] or instr
                        want.add(r | (onsets.get(nxt, ONSET_CALL)
                                      << _ONSET_SHIFT))
            last = ((rows - 1) | (onsets.get(instr, ONSET_CALL) << _ONSET_SHIFT)
                    if rows and free_rest(rows - 1)
                    and length(rows - 1) >= kmin and settled(rows - 1)
                    else None)
            return want, instr, last, first_note
        return walk
    return make


def write_pre_note_hr(blob: bytes, group_tempos: Optional[List[int]],
                multiplier: int, pair: Optional[Tuple[int, int]],
                log=None) -> bytes:
    """`blob` with `CMD_SETWAVEPTR` on each planned rest row and the programs
    it points at appended to the wavetable, on the FINISHED song."""
    if (not ENABLED or not group_tempos or pair is None
            or bytes(blob[:4]) not in (b"GTS2", b"GTS5")):
        return bytes(blob)
    from ..patterns import GT_END_PATTERN, MAX_PATTERNS
    from ..prev_class_firstwave import _layout
    from .pulse import packed_pattern_size, pattern_rows
    tracks, instr_at, wtbl, tables_at, patt_at, spans = _layout(blob)
    pos = HEADER_LEN + 1
    track_at = []
    for _ in range(len(tracks)):
        track_at.append(pos + 1)
        pos += blob[pos] + 2
    patterns = [list(blob[start:start + 4 * rows]) for start, rows in spans]
    onsets = onset_calls(blob, instr_at)
    recs = instr_at + 1
    record_ptr = {n: blob[recs + (n - 1) * 25 + 2]
                  for n in range(1, blob[instr_at] + 1)}
    plan = release_row_plan(tracks, patterns, {}, list(group_tempos), 0, 0,
                            walker=_walker(multiplier, wtbl, record_ptr, onsets))

    def calls_of(ti: int) -> int:
        return group_tempos[ti // 3] if ti // 3 < len(group_tempos) else 0

    groups: Dict[int, Dict[tuple, list]] = {}
    for (ti, pos_), want in plan.items():
        calls = calls_of(ti)
        want = frozenset(e for e in want if hr_block(
            calls, multiplier, pair, onset=e >> _ONSET_SHIFT) is not None)
        key = (want, calls if want else 0)
        groups.setdefault(tracks[ti][pos_], {}).setdefault(key, []).append(
            (ti, pos_))

    # One block per distinct row length, appended in the order first needed.
    blocks: Dict[Tuple[int, int], int] = {}
    new_rows: List[Tuple[int, int]] = []

    def pointer(calls: int, onset: int) -> int:
        if (calls, onset) not in blocks:
            blocks[(calls, onset)] = len(wtbl) + len(new_rows) + 1
            new_rows.extend(hr_block(calls, multiplier, pair, onset=onset))
        return blocks[(calls, onset)]

    def patched(b: int, key: tuple) -> List[int]:
        want, calls = key
        rows = list(patterns[b])
        for e in want:
            r = e & 0xFF
            rows[4 * r + 2] = CMD_SETWAVEPTR
            rows[4 * r + 3] = pointer(calls, e >> _ONSET_SHIFT)
        return rows

    def fits(rows: List[int]) -> bool:
        real = rows[:4 * (len(rows) // 4)]
        end = next((k for k in range(0, len(real), 4)
                    if real[k] == GT_END_PATTERN), len(real))
        return packed_pattern_size(pattern_rows(real[:end])) <= PACKED_PATTERN_LIMIT

    out = bytearray(blob)
    new_patterns: List[bytes] = []
    npat = len(patterns)
    written_rows = clones = full = unfit = 0
    for b in sorted(groups):
        by_key = groups[b]
        wanted = [k for k in by_key if k[0]]
        if not wanted:
            continue
        if (frozenset(), 0) in by_key:
            stays = (frozenset(), 0)
        else:
            stays = max(wanted, key=lambda k: (len(by_key[k]), sorted(k[0]),
                                               k[1]))
            mark = len(new_rows)
            edited = patched(b, stays)
            if fits(edited) and len(wtbl) + len(new_rows) <= GT_MAX_TABLELEN:
                start = spans[b][0]
                out[start:start + len(edited)] = bytes(edited)
                written_rows += len(stays[0]) * len(by_key[stays])
            else:
                del new_rows[mark:]
                for c in [c for c, p in blocks.items()
                          if p > len(wtbl) + mark]:
                    del blocks[c]
                unfit += len(by_key[stays])
        for key in sorted((k for k in wanted if k != stays),
                          key=lambda k: (sorted(k[0]), k[1])):
            if npat + len(new_patterns) >= MAX_PATTERNS:
                full += len(by_key[key])
                continue
            mark = len(new_rows)
            edited = patched(b, key)
            if (not fits(edited)
                    or len(wtbl) + len(new_rows) > GT_MAX_TABLELEN):
                del new_rows[mark:]
                for c in [c for c, p in blocks.items()
                          if p > len(wtbl) + mark]:
                    del blocks[c]
                unfit += len(by_key[key])
                continue
            number = npat + len(new_patterns)
            new_patterns.append(bytes([spans[b][1]]) + bytes(edited))
            clones += 1
            for ti, pos_ in by_key[key]:
                out[track_at[ti] + pos_] = number
            written_rows += len(key[0]) * len(by_key[key])
    if not written_rows:
        return bytes(blob)
    out[patt_at] = (npat + len(new_patterns)) & 0xFF
    for body in new_patterns:
        out += body
    # The wavetable last: everything after it moves by the rows added.
    n = len(wtbl)
    total = n + len(new_rows)
    lefts = bytes(l for l, _r in wtbl) + bytes(l for l, _r in new_rows)
    rights = bytes(r for _l, r in wtbl) + bytes(r for _l, r in new_rows)
    out = (bytes(out[:tables_at]) + bytes([total]) + lefts + rights
           + bytes(out[tables_at + 1 + 2 * n:]))
    if log is not None:
        log(f"Pre-note hard restart.: SETWAVEPTR on {written_rows} rest "
            f"row(s), {clones} pattern copy(ies), {len(blocks)} program(s) "
            f"of {len(new_rows)} wavetable row(s)"
            + (f", {full} position(s) left alone: pattern table full"
               if full else "")
            + (f", {unfit} left alone: packed pattern or wavetable full"
               if unfit else ""))
    return bytes(out)

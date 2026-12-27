"""A drum's note-init call writes release 0, and its own release comes a call later.

**The mechanism, read off the player and the trace.** A player that ends an
untied note by writing $0000 to both envelope registers (`det.envelope_cut`)
holds that pair until the next note's gate-on call, and a drum record (effect
bit $01) is no exception: Gremlins' original traces `40 00 00` on the
frames before a drum's attack and `81 09 09` on the attack frame, the first
write of the record's own pair. Goattracker's note init loads the instrument's
AD/SR one call BEFORE the first wavetable row opens the gate (`player.s`
887-897, `gplay.c:393-394`; the wavetable runs from the next call), so ours
reads `40 09 09` on that frame. `cut_release` zeroes the release nibble of
every record EXCEPT the per-frame ones (`instruments.record_envelope`: their
release is heard after the gate-off tick, and release 0 whole-note lost
`adsr_exact` 24 pp -- tests/test_drum_release_adparam.py), so a drum is the one
record whose init call raises the release from 0 to its own value before the
attack.

Why that frame matters is the SID's ADSR delay (tests/test_drum_tick_adsr_delay.py):
a gate rise waits for the 15-bit rate counter to wrap when the counter has
run above the attack period, which a release period longer than the attack's
9 cycles makes the usual case. Replay of the original's register stream with
ours' voice-2 SR written back on chosen frames (Gremlins, `-t 180` window,
hybrid scorer): the init frame alone is worth .9416 -> .9459 and the drum's own
last tick nothing (-.0005) -- the literal last-tick cut, which lost `aud` on 13
of 18 moved files, is refuted (task noise-drum-last-tick-sr-cut).

**The lever.** The record is written with SR `& $F0` (release 0, sustain kept)
and a `$F6 sr` row (`CMD_SETSR`, `gplay.c:650`) restores the record's own pair
on the call after the attack. A command row is a wavetable call of its own, so
it is written only where it moves no later call:

* over a second gate-on row that repeats the first (`81 00 / 81 00`, the
  multispeed hold) or a delay of 0: the call it spends wrote nothing new;
* split off a delay of d >= 1 that holds the gate (`81 00 / 03 80`): `$F6` and
  a delay of d - 1 hold the same d + 1 calls, one table row more, every row
  after it and every pointer to one (instrument records, `$FF` jumps,
  `CMD_SETWAVEPTR` operands) moves up one.

Where the gate-on row is followed by the gate-off tick itself (Gremlins `81 00 /
80 0C`: one call of gate) the row would have to be INSERTED, which moves the
tick a call later. That build was measured and is NOT written: `aud` rose on 15
of 23 files (Gremlins .9406 -> .9441) but `gate` fell on 8 (up to 8.4 pp,
Commando), `tie_agreement` on 17 (Zoids .816 -> .121), `noise_run_agreement`
went 1.000 -> 0.000 on Action_Biker, Geoff_Capes and Gremlins, and Commando
and Zoids lost .0160 and .0095 `aud` (tests/test_drum_pre_onset.py). Putting the
restore AFTER the gate-off tick instead leaves release 0 in force while the
gate falls: release 0 over the whole note cost the drum 44% of its tail
(tests/test_drum_release_adparam.py). One call of it was not measured.

Placed on the FINISHED song, like `pre_note_hr`, so no layout pass has to know.

**Where it is NOT written** (each is a read hazard, not a taste):

* a record some pattern row's `CMD_SETWAVEPTR` can reach while the record is
  the playing instrument: its note's program is not this record's block, so
  the restore would never run and the note would play release 0 whole (under
  `drum_long_outlast` only a note row's command counts: one on a later row of
  the note comes after the `$F6`);
* a block shared by records with different pairs, or by one that is not
  eligible: the `$F6` row would write the wrong pair for the other;
* a block entered from outside at or before the replaced row (a pattern's
  `CMD_SETWAVEPTR`, another program's `$FF` jump);
* a record whose SR was changed by an earlier pass (the clone passes), so the
  pair written is not `record_envelope`'s.
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .constants import (CMD_SETWAVEPTR, EFFECT_PER_FRAME, GT_FIRST_NOTE,
                        GT_LAST_NOTE, GT_MAX_TABLELEN)
from .instruments import record_envelope
from .pre_note_hr import _RECORD_LEN, WAVE_CMD_SETSR

_DRUM_PTR = 2
_DRUM_SR = 1
_DRUM_AD = 0

# Test seam: False leaves every record as it was (tests/test_drum_pre_onset.py).
ENABLED = True


def drum_record_index(name: bytes) -> Optional[int]:
    """The source record (0-based) a generated instrument name `NN:b5-b6-b7`
    names: `NN` is the record number plus two (`_write_instruments`)."""
    try:
        text = name.split(b"\x00")[0].decode("latin-1").strip()
        head, _, tail = text.partition(":")
        if len(tail.split("-")) != 3:
            return None
        return int(head, 16) - 2
    except ValueError:
        return None


def pointed_instruments(tracks: List[List[int]],
                        patterns: List[List[int]],
                        note_rows_only: bool = False) -> set:
    """The instruments a `CMD_SETWAVEPTR` row can be played under: the one the
    row names, else the one the voice carries (instrument 1 before any row,
    the restart lapped once, a repeat that many visits -- the walk
    `release_row_plan` takes).

    `note_rows_only` counts a `SETWAVEPTR` only where the same row starts a
    note: on a later row of the note its own program has already run past the
    `$F6`, which sits one to two calls after the gate opens."""
    out: set = set()
    for track in tracks:
        end = track.index(0xFF) if 0xFF in track else len(track)
        restart = track[end + 1] if end + 1 < len(track) else None
        laps = [range(0, end)]
        if restart is not None and restart < end:
            laps.append(range(restart, end))
        instr = 1
        for lap in laps:
            repeat = 1
            for pos in lap:
                b = track[pos]
                if 0xE0 <= b < 0xFF:
                    continue
                if 0xD0 <= b < 0xE0:
                    repeat = b - 0xD0 + 1
                    continue
                if b >= len(patterns):
                    repeat = 1
                    continue
                pat = patterns[b]
                for _ in range(repeat):
                    for r in range(len(pat) // 4):
                        note, named, cmd, _data = pat[4 * r:4 * r + 4]
                        if named:
                            instr = named
                        if cmd == CMD_SETWAVEPTR and (
                                not note_rows_only
                                or GT_FIRST_NOTE <= note <= GT_LAST_NOTE):
                            out.add(instr)
                repeat = 1
    return out


DRUM_RESTORE_REPLACE, DRUM_RESTORE_SPLIT = "replace", "split"


def free_row(rows: List[Tuple[int, int]], start: int
             ) -> Optional[Tuple[str, int]]:
    """Where a `$F6` goes in the program from 1-based row `start` without
    moving a call: `(DRUM_RESTORE_REPLACE, row)` where the row directly after the first
    gate-on waveform spends its call writing what the call before did (the same
    waveform and note again, or a delay of 0), `(DRUM_RESTORE_SPLIT, row)` where it is a
    delay of d >= 1 calls beyond its first, which becomes `$F6` plus a delay
    of d - 1 (the same d + 1 calls, one row more). None where the next row
    changes the waveform (the gate-off tick), a command or a jump."""
    for k in range(start - 1, len(rows) - 1):
        left, right = rows[k]
        if left == 0xFF or left >= 0xF0:
            return None
        if 0x10 <= left and left & 1:
            nleft, nright = rows[k + 1]
            if (nleft, nright) == (left, right) or (nleft == 0
                                                    and nright == 0x80):
                return DRUM_RESTORE_REPLACE, k + 2
            if 1 <= nleft <= 0x0F and nright == 0x80:
                return DRUM_RESTORE_SPLIT, k + 2
            return None
    return None


def write_drum_pre_onset(blob: bytes, sid, det, sustain_exact: bool = False,
                         cut_release: bool = True, effects: bool = True,
                         log=None) -> bytes:
    """`blob` with each eligible per-frame record written at release 0 and its
    program given a `$F6 sr` call right after the first gate-on row, on the
    FINISHED song: over a repeated row (no row moves), or, where a delay holds
    the gate, as a row split off it (the later rows move up one, and every
    pointer into the table moves with them)."""
    if (not ENABLED or not cut_release or not det.envelope_cut
            or not effects or not det.effect_drum
            or bytes(blob[:4]) not in (b"GTS2", b"GTS5")):
        return bytes(blob)
    from ..prev_class_firstwave import _layout
    tracks, instr_at, wtbl, tables_at, patt_at, spans = _layout(blob)
    patterns = [list(blob[start:start + 4 * rows]) for start, rows in spans]
    recs = instr_at + 1
    data = sid.data
    count = blob[instr_at]
    # `drum_long_outlast` names its heads on the rows after a drum's note row,
    # which would otherwise cost those records their restore.
    pointed = pointed_instruments(
        tracks, patterns, getattr(det, "drum_long_outlast", False))
    rows = list(wtbl)
    # Instruments grouped by the row their program starts at: a program shared
    # by records with different pairs, or by one that is not eligible, cannot
    # carry a `$F6` of its own.
    groups: Dict[int, List[int]] = {}
    for n in range(1, count + 1):
        ptr = blob[recs + (n - 1) * _RECORD_LEN + _DRUM_PTR]
        if ptr:
            groups.setdefault(ptr, []).append(n)
    named: Dict[int, int] = {}
    entrants: List[int] = []          # rows a pattern sends a voice to
    for pat in patterns:
        for r in range(len(pat) // 4):
            if pat[4 * r + 1]:
                named[pat[4 * r + 1]] = named.get(pat[4 * r + 1], 0) + 1
            if pat[4 * r + 2] == CMD_SETWAVEPTR and pat[4 * r + 3]:
                entrants.append(pat[4 * r + 3])
    skipped = {"pointed": 0, "shared": 0, "entered": 0, "no free row": 0,
               "no table room": 0}
    chosen: List[tuple] = []     # (usage, kind, row, sr, members)
    for ptr, members in groups.items():
        srs = set()
        ok = True
        for n in members:
            rec = recs + (n - 1) * _RECORD_LEN
            idx = drum_record_index(bytes(blob[rec + 9:rec + _RECORD_LEN]))
            if idx is None or not 0 <= idx < det.instr_used:
                ok = False
                break
            base = det.instr_start + idx * det.instr_stride
            if base + 7 >= len(data) or not data[base + 7] & EFFECT_PER_FRAME:
                ok = False
                break
            ad, sr = record_envelope(data, det, idx, sustain_exact, cut_release)
            if (blob[rec + _DRUM_AD] != ad or blob[rec + _DRUM_SR] != sr
                    or not sr & 0x0F):
                ok = False
                break
            srs.add(sr)
        if not ok:
            continue
        site = free_row(rows, ptr)
        if site is None:
            skipped["no free row"] += len(members)
            continue
        kind, row = site
        if len(srs) != 1:
            skipped["shared"] += len(members)
            continue
        if any(n in pointed for n in members):
            skipped["pointed"] += len(members)
            continue
        if (any(ptr <= e <= row for e in entrants)
                or any(l == 0xFF and ptr <= r <= row
                       and not ptr <= k + 1 <= row
                       for k, (l, r) in enumerate(rows))):
            skipped["entered"] += len(members)
            continue
        chosen.append((sum(named.get(n, 0) for n in members), kind, row,
                       srs.pop(), members))
    # Replacements move nothing; splits cost a table row each, the most-played
    # records first while Goattracker's 255 rows last.
    room = GT_MAX_TABLELEN - len(rows)
    plan = [c for c in chosen if c[1] == DRUM_RESTORE_REPLACE]
    for c in sorted((c for c in chosen if c[1] == DRUM_RESTORE_SPLIT),
                    key=lambda c: (-c[0], c[2])):
        if room < 1:
            skipped["no table room"] += len(c[4])
            continue
        plan.append(c)
        room -= 1
    if not plan:
        if log is not None and any(skipped.values()):
            log("Drum pre-onset SR.....: no record written"
                + "".join(f"; {k}: {v}" for k, v in skipped.items() if v))
        return bytes(blob)
    splits = sorted(c[2] - 1 for c in plan if c[1] == DRUM_RESTORE_SPLIT)  # insert AFTER

    def moved(r: int) -> int:
        return r + sum(1 for g in splits if g < r) if r else r

    out = bytearray(blob)
    for _u, kind, row, sr, members in plan:
        for n in members:
            out[recs + (n - 1) * _RECORD_LEN + _DRUM_SR] = sr & 0xF0
    for n in range(1, count + 1):
        rec = recs + (n - 1) * _RECORD_LEN
        if out[rec + _DRUM_PTR]:
            out[rec + _DRUM_PTR] = moved(out[rec + _DRUM_PTR])
    for start, nrows in spans:
        for r in range(nrows):
            at = start + 4 * r
            if out[at + 2] == CMD_SETWAVEPTR and out[at + 3]:
                out[at + 3] = moved(out[at + 3])
    restore = {row: sr for _u, kind, row, sr, _m in plan if kind == DRUM_RESTORE_REPLACE}
    split = {row: sr for _u, kind, row, sr, _m in plan if kind == DRUM_RESTORE_SPLIT}
    new_rows: List[Tuple[int, int]] = []
    for k, (left, right) in enumerate(rows, start=1):
        if left == 0xFF and right:
            right = moved(right)
        if k in restore:
            left, right = WAVE_CMD_SETSR, restore[k]
        elif k in split:
            new_rows.append((WAVE_CMD_SETSR, split[k]))
            left -= 1                       # d + 1 calls become 1 + d
        new_rows.append((left, right))
    n_old = len(wtbl)
    lefts = bytes(l for l, _r in new_rows)
    rights = bytes(r for _l, r in new_rows)
    out = (bytes(out[:tables_at]) + bytes([len(new_rows)]) + lefts + rights
           + bytes(out[tables_at + 1 + 2 * n_old:]))
    if log is not None:
        log(f"Drum pre-onset SR.....: "
            f"{sum(len(c[4]) for c in plan)} per-frame record(s) in "
            f"{len(plan)} program(s) written at release 0, `$F6` row "
            f"restoring it ({len(restore)} over a repeated row, "
            f"{len(split)} split off a delay)"
            + "".join(f"; {k}: {v}" for k, v in skipped.items() if v))
    return bytes(out)

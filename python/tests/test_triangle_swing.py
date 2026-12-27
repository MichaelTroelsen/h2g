"""`triangle_swing`: the global-triangle vibrato's own swing as a wavetable loop.

The player adds `fold(counter & 7) * X` to the note, fold 0 1 2 3 3 2 1 0
(Master_of_Magic `$C1A0-$C1FA`), on every frame but the fetch. The programs are
run here through a transcription of the calls that matter (gplay.c:529-760,
player.s `mt_waveexec`): one wavetable row a call, a delay row of value v for
v + 1 calls, `$F1`/`$F2` a one-step note-relative portamento, a relative-note
row resetting the frequency to the note.

MEASURED (master-of-magic-vibrato-centre-bend, fidelity.py -t 180 --presets
<copy with the key> --sound, v0.5.739, historical): Master_of_Magic aud .9543 ->
.9571, bend .995 -> 1.006 with its two cancelling errors gone (record $0C20's
clean swing 182304 -> 131664 against the original's 131952, its falls 108144 ->
131944 against 124264), travel 1.021 -> 1.011, vib 1.07 -> 1.00, tie frames
.902 -> .966, cents .972 -> .982, nothing falling.
"""
from __future__ import annotations

import json
import re
import sys
from math import log2
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import packed_pattern_size, pattern_rows  # noqa: E402
from h2g.goatwriter.constants import CMD_SETWAVEPTR  # noqa: E402
from h2g.goatwriter.skydive import GT_FREQ_TABLE  # noqa: E402
from h2g.goatwriter.triangle_swing import (  # noqa: E402
    _swing_frames, _swing_hold, fall_program, fitted_fall, fold, swing_entry,
    swing_head, swing_loop)

JUMP, RELATIVE = 0xFF, 0x80
NOTE = 79                                   # G-6, record $0C20's own
UNIT = {b: (GT_FREQ_TABLE[NOTE + 1] - GT_FREQ_TABLE[NOTE]) >> (b + 1)
        for b in range(1, 8)}


def _play(wtbl, stbl, at, calls, freq=None, note=NOTE):
    """The frequency after each of `calls` play calls from 1-based row `at`."""
    freq = GT_FREQ_TABLE[note] if freq is None else freq
    last, wait, out = note, 0, []
    for _ in range(calls):
        if at:
            left, right = wtbl[at - 1]
            if left < 0x10 and wait < left:
                wait += 1
                out.append(freq)
                continue
            wait = 0
            if left in (0xF1, 0xF2):
                hi, lo = stbl[right - 1]
                step = ((GT_FREQ_TABLE[last + 1] - GT_FREQ_TABLE[last]) >> lo
                        if hi & RELATIVE else hi << 8 | lo)
                freq += step if left == 0xF1 else -step
            elif left < 0xE0 and right != 0x80:
                last = note + right
                freq = GT_FREQ_TABLE[last]
            at += 1
            if wtbl[at - 1][0] == JUMP:
                at = wtbl[at - 1][1]
        out.append(freq)
    return out


def _tables(byte):
    return [(RELATIVE, byte + 1), (RELATIVE, byte)]


@pytest.mark.parametrize("multiplier", [1, 2])
@pytest.mark.parametrize("byte", [1, 2, 4])
@pytest.mark.parametrize("counter", range(8))
def test_a_note_swings_as_the_player_does_from_any_counter(
        multiplier, byte, counter):
    """Frame 0 the bare note, frame i `note + fold(counter + i) * X`."""
    loop, at = swing_loop(1, multiplier)
    head = swing_head(0x41, counter, 1, 2, multiplier)
    if head is None:
        # Three units is two moves, and one call a frame has room for one.
        assert multiplier == 1 and fold(counter + 1) == 3
        return
    wtbl = loop + [(JUMP, 1)]
    start = len(wtbl) + 1
    wtbl += head + [(JUMP, 1 + at[(counter + 2) & 7])]
    got = _play(wtbl, _tables(byte), start, 40 * multiplier)
    frames = got[multiplier - 1::multiplier]
    want = [0] + [fold(counter + i) for i in range(1, 40)]
    # Two shifts of one interval truncate apart by one unit of frequency.
    assert all(abs(f - GT_FREQ_TABLE[NOTE] - w * UNIT[byte]) <= 1
               for f, w in zip(frames, want))
    assert wtbl[start - 1] == (0x41, 0)


def test_the_fold_is_the_players():
    assert [fold(c) for c in range(9)] == [0, 1, 2, 3, 3, 2, 1, 0, 0]


def test_the_fall_swings_between_its_stores_and_re_enters_the_loop():
    """Master_of_Magic voice 0, G-6 from frame 5501: `6868 69DA 674C 684C 66DA
    6B68 65F6 6CF6 ...`: the swing on the even frames, `high(note) - k` on the
    others, then the tied note's own `684C 6B68 6CF6 6CF6`."""
    byte, note = 1, GT_FREQ_TABLE[NOTE]
    highs = []

    def high(k):
        highs.append(k)
        return 2 + k

    rows = fall_program(5, 36, high, 1, 2)
    assert len(rows) == 73                  # the held program's length, less
    assert sorted(highs) == list(range(1, 18))              # its stop row
    stbl = _tables(byte) + [(k, 0) for k in range(1, 18)]
    loop, at = swing_loop(1, 2)
    start = len(loop) + 2
    after = start + len(rows) + 1
    wtbl = (loop + [(JUMP, 1)] + rows + [(JUMP, after)] + [(0, 0)] + _swing_hold(1)
            + swing_entry(5 + 36 + 1, 1, 2, 2)
            + [(JUMP, 1 + at[(5 + 36 + 2) & 7])])
    got = _play(wtbl, stbl, start, 1 + 2 * 44, note + 3 * UNIT[byte])
    assert got[0] == note + 3 * UNIT[byte]   # the frame before, still held
    frames = got[2::2]
    x = UNIT[byte]
    for i, f in enumerate(frames[:36]):
        c = 5 + i
        if c & 1:
            # The player's store is `high(note) - k` over the swing's low byte.
            assert -0x100 <= f - (note - 0x100 * (i // 2)) <= x, i
        else:
            assert abs(f - note - fold(c) * x) <= x // 16 + 1, i
    assert [round((f - note) / x) for f in frames[36:44]] == [
        0, 2, 3, 3, 2, 1, 0, 0]


# One_Man_and_his_Droid's window: the counter on its first frame, its frames,
# its records' vibrato byte, and {note: (the player's frequency, times one lap
# plays it)} off its table at $1422.
ONE_MAN = (0, 48, 2, {68: (0x3742, 3), 69: (0x3A8C, 3), 72: (0x45A0, 9),
                      74: (0x4E20, 3), 75: (0x52BC, 6), 79: (0x684C, 3)})


def _player(counter, frames, base, step):
    """$11B7-$1223 and $1343-$1355: the swing on every frame, and on an odd
    counter `high(note) - k` stored over its high byte."""
    out, k = [], 0
    for c in range(counter, counter + frames):
        freq = base + fold(c) * step
        if c & 1:
            freq = (base >> 8) - k << 8 | freq & 0xFF
            k += 1
        out.append(freq)
    return out


def _distance(wtbl, stbl, at, only=None):
    """Mean cents from One_Man's player over both calls of every frame."""
    counter, frames, byte, notes = ONE_MAN
    total = plays = 0
    for note, (base, times) in notes.items():
        if only is not None and note != only:
            continue
        step = (GT_FREQ_TABLE[note + 1] - GT_FREQ_TABLE[note]) >> (byte + 1)
        got = _play(wtbl, stbl, at, 2 + 2 * frames, note=note)[1:-1]
        want = _player(counter, frames, base, step)
        total += times * sum(abs(1200 * log2(got[i] / want[i // 2]))
                             for i in range(1, 1 + 2 * frames - 1))
        plays += times * (2 * frames - 1)
    return total / plays


def _written_fall():
    counter, frames, byte, _notes = ONE_MAN
    stbl = _tables(byte) + [(k, 0) for k in range(1, 25)]
    return fall_program(counter, frames, lambda k: 2 + k, 1, 2), stbl


def test_the_players_model_is_the_traced_register():
    """D#6 of One_Man_and_his_Droid from frame 208, by siddump."""
    assert _player(0, 12, 0x52BC, 158) == [
        0x52BC, 0x525A, 0x53F8, 0x5196, 0x5496, 0x50F8, 0x535A, 0x4FBC,
        0x52BC, 0x4E5A, 0x53F8, 0x4D96]


def test_a_byte_2_fall_is_the_program_nearest_the_player():
    counter, frames, byte, notes = ONE_MAN
    stbl = []

    def speed(hi, lo):
        if (hi, lo) not in stbl:
            stbl.append((hi, lo))
        return stbl.index((hi, lo)) + 1

    rows = fitted_fall(counter, frames, byte, [
        (GT_FREQ_TABLE[n], GT_FREQ_TABLE[n + 1] - GT_FREQ_TABLE[n], base,
         (GT_FREQ_TABLE[n + 1] - GT_FREQ_TABLE[n]) >> (byte + 1), times)
        for n, (base, times) in notes.items()], speed)
    written, its_stbl = _written_fall()
    assert len(rows) == len(written) == 1 + 2 * frames     # no row dearer
    fitted = _distance(rows + [(JUMP, 0)], stbl, 1)
    assert fitted < _distance(written + [(JUMP, 0)], its_stbl, 1) / 2
    # One note alone has one carry a frame, and its program follows it closer.
    (n, (base, _t)), = [x for x in notes.items() if x[0] == 75]
    alone = fitted_fall(counter, frames, byte, [
        (GT_FREQ_TABLE[n], GT_FREQ_TABLE[n + 1] - GT_FREQ_TABLE[n], base,
         (GT_FREQ_TABLE[n + 1] - GT_FREQ_TABLE[n]) >> (byte + 1), 1)], speed)
    assert (_distance(alone + [(JUMP, 0)], stbl, 1, only=n)
            < _distance(rows + [(JUMP, 0)], stbl, 1, only=n))


def test_a_call_a_frame_cannot_carry_three_units():
    assert swing_entry(3, 1, 2, 1) is None
    assert swing_entry(3, 1, 2, 2) == [(0xF1, 2), (0xF1, 1)]


# --------------------------------------------------------------------------
# The corpus files
# --------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[2]
CORPUS = Path("C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
needs_corpus = pytest.mark.skipif(
    not (CORPUS / "Master_of_Magic.sid").exists(), reason="corpus not present")


def _song(name, swing, record_depth=False):
    from songview import parse_sng
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name)
    opts["pulse_dwell"] = False     # its twins carry no vibrato and no swing
    opts["pulse_lo_run"] = False    # nor do its, and it cuts patterns anew
    opts["triangle_swing"] = swing
    opts["swing_record_depth"] = record_depth
    log = []
    song = parse_sng(convert(str(CORPUS / name), log=log.append, **opts))
    return song, [m for m in log if m.startswith("Triangle swing")]


def _rows(pattern):
    return [tuple(pattern[i:i + 4]) for i in range(0, len(pattern), 4)]


@needs_corpus
def test_master_of_magic_swings_its_long_notes_and_leaves_its_short_ones():
    off, _ = _song("Master_of_Magic.sid", False)
    on, log = _song("Master_of_Magic.sid", True)
    assert log and "fall program" in log[-1]
    wtbl = on.tables["WTBL"]
    assert len(wtbl) <= 255
    swings = {i.number for i in on.instruments
              if i.wave_ptr and not i.vib_ptr
              and wtbl[i.wave_ptr + 1][0] == 0xF1}
    assert len(swings) >= 5
    long = short = 0
    for p_off, p_on in zip(off.patterns, on.patterns):
        a, b = _rows(p_off), _rows(p_on)
        assert [r[0] for r in a] == [r[0] for r in b]
        for x, y in zip(a, b):
            if x[2:] == (4, 0) and 0x60 <= x[0] <= 0xBC:
                short += 1
                assert y[1] not in swings, "a note the player does not vibrate"
            if x[2] == 4 and x[3] and 0x60 <= x[0] <= 0xBC:
                long += 1
                assert y[1] in swings and y[2:] == (4, 0)
    assert long and short


@needs_corpus
def test_a_named_instrument_never_takes_a_pattern_past_gt2relocs_limit():
    """Devils_Galop: four patterns of 256 packed bytes that name no instrument;
    a number on each of their notes made them 257 and no .sid was written."""
    on, log = _song("Devils_Galop.sid", True)
    assert log and "carry the player's own swing" in log[-1]
    assert max(packed_pattern_size(pattern_rows(p))
               for p in on.patterns) <= 256


@needs_corpus
def test_one_mans_fall_is_fitted_to_the_notes_that_play_it():
    """The peak of a byte 2 record is `7 * X` as `note + 1` less one unit
    (`cents` .991 -> .982) and past an eighth of the pitch as `4 * X`
    (`travel` .987 -> .984).

    MEASURED (one-man-and-his-droid-swing-travel-gap, fidelity.py -t 180
    --presets <copy, triangle_loop swapped for triangle_swing> --sound,
    v0.5.741, historical): aud .9452 -> .9481, loud .9809 -> .9816, bend .908
    -> .960, depth .80 -> .91, travel .987 -> 1.009, cents and tiefr level."""
    on, log = _song("One_Man_and_his_Droid.sid", True)
    assert log and "1 fall program" in log[-1]
    wtbl, stbl = on.tables["WTBL"], on.tables["STBL"]
    starts = {r[3] for p in on.patterns for r in _rows(p)
              if r[2] == CMD_SETWAVEPTR}
    # A 48-frame program is two calls a frame; no other block is as long.
    falls = [at for at in starts
             if all(left != JUMP for left, _r in wtbl[at - 1:at + 89])]
    assert len(falls) == 1
    written, its_stbl = _written_fall()
    assert (_distance(wtbl, stbl, falls[0])
            < _distance(written + [(JUMP, 0)], its_stbl, 1) / 2)


@needs_corpus
def test_off_is_the_default():
    import inspect
    for option in ("triangle_swing", "swing_record_depth"):
        assert inspect.signature(convert).parameters[option].default is False


def _program(wtbl, at, steps=300):
    """The rows the program at 1-based `at` runs, jumps followed."""
    out = []
    while at and len(out) < steps:
        left, right = wtbl[at - 1]
        if left == JUMP:
            at = right
            continue
        out.append((left, right))
        at += 1
    return out


@needs_corpus
@pytest.mark.parametrize("name", ["Zoids.sid",
                                  "Geoff_Capes_Strongman_Challenge.sid",
                                  "Hunter_Patrol.sid"])
def test_a_full_wavetable_is_packed_and_every_other_program_is_unchanged(name):
    """The swing did not fit these (`the wavetable is full`); dead rows and
    programs written twice come out, and what is not swung plays as it did.

    MEASURED (triangle-swing-where-the-wavetable-is-full, fidelity.py -t 180
    --presets <copy with the key> --sound, v0.5.740, historical): aud Zoids
    .9450 -> .9467, Geoff_Capes .9394 -> .9419, Hunter_Patrol .9527 -> .9535."""
    off, _ = _song(name, False)
    on, log = _song(name, True)
    assert "dead or double taken out" in log[-1], log
    a, b = off.tables["WTBL"], on.tables["WTBL"]
    assert len(b) <= 255
    same = 0
    swings = []                             # records the swing took, copies too
    for i, y in enumerate(on.instruments):
        now = _program(b, y.wave_ptr)
        was = (_program(a, off.instruments[i].wave_ptr)
               if i < len(off.instruments) else None)
        if was == now:
            same += 1
        else:
            swings.append(y.number)
            assert not y.vib_ptr and any(r[0] in (0xF1, 0xF2) for r in now)
    assert swings and same
    for p_off, p_on in zip(off.patterns, on.patterns):
        for x, y in zip(_rows(p_off), _rows(p_on)):
            if x[2] == 8:
                assert y[2] == 8 and _program(a, x[3]) == _program(b, y[3])


@needs_corpus
def test_a_three_unit_note_keeps_its_record_and_the_rest_swing():
    """Hunter_Patrol is one call a frame: a note fetched where the next frame
    is three units keeps the record's vibrato. It declined the whole song."""
    off, _ = _song("Hunter_Patrol.sid", False)
    on, log = _song("Hunter_Patrol.sid", True)
    assert "carry the player's own swing" in log[-1], log
    kept = sum(1 for p in on.patterns for r in _rows(p) if r[2] == 4 and r[3])
    had = sum(1 for p in off.patterns for r in _rows(p) if r[2] == 4 and r[3])
    assert 0 < kept < had


@needs_corpus
@pytest.mark.parametrize("name, left", [
    ("Chimera.sid", {18: 144}),
    # Six go before the table holds the rest, and four of them come back.
    ("Gerry_the_Germ.sid", {8: 1712, 14: 576}),
])
def test_a_table_still_short_leaves_the_least_used_on_their_records(name, left):
    """Packed, the table was 3 rows short on Chimera and 4 on Gerry_the_Germ
    and the whole song was declined; now the named instruments alone keep their
    record and the rest swing.

    MEASURED (triangle-swing-partial-fit-chimera-gerry, fidelity.py -t 180
    --presets <copy with the key> --sound, v0.5.741, historical): aud Chimera
    .9378 -> .9404, Gerry_the_Germ .9406 -> .9411."""
    off, _ = _song(name, False)
    on, log = _song(name, True)
    assert "carry the player's own swing" in log[-1], log
    said = [re.search(r"instrument (\d+) keeps its record \((\d+) frames", m)
            for m in log]
    assert {int(m[1]): int(m[2]) for m in said if m} == left, log
    wtbl = on.tables["WTBL"]
    assert len(wtbl) <= 255

    def swung(instrument):
        return any(r[0] in (0xF1, 0xF2)
                   for r in _program(wtbl, instrument.wave_ptr))

    assert any(swung(i) for i in on.instruments)
    for number in left:
        a, b = off.instruments[number - 1], on.instruments[number - 1]
        assert not swung(b) and b.vib_ptr == a.vib_ptr != 0
    # Every row such a record sounds keeps the vibrato command it had.
    kept = 0
    for p_off, p_on in zip(off.patterns, on.patterns):
        for x, y in zip(_rows(p_off), _rows(p_on)):
            if x[1] in left and x[2] == 4 and x[3]:
                kept += 1
                assert y == x
    assert kept


def test_a_tie_counts_with_the_note_it_continues():
    """`_swing_frames` is frames of the song, at the subtune's row length."""
    note, rest, tie = 0x80, 0xBD, 3
    cells = {(0, 0): [note, 1, 0, 0], (0, 1): [rest, 0, 0, 0],
             (0, 2): [note + 2, 0, tie, 0], (0, 3): [note, 2, 0, 0]}
    tracks = [[(0, r) for r in range(4)]]
    notes = {(0, 0): (1, 0, {}, [])}

    class Speeds:
        def frames_for(self, subtune):
            return 3

    assert _swing_frames(tracks, cells, notes, Speeds()) == {1: 9}


def _vibrated_swings(plain, built):
    """{(note, peak-to-peak)} of every note that `plain` vibrates at vibrato
    byte 2 on notes 48 and 50, as `built` sounds it: the loop's `3 * X`, or
    the record's `(cmp + 2) * speed`."""
    from h2g.goatwriter.skydive import _lap_rows
    stbl, wtbl = built.tables["STBL"], built.tables["WTBL"]
    was = {i.number: i for i in plain.instruments}
    now = {i.number: i for i in built.instruments}
    out = set()
    for track in plain.tracks:
        a, b, current = None, None, (0, 0)
        for p, r, transpose in _lap_rows(list(track), plain.patterns):
            x = plain.patterns[p][4 * r:4 * r + 4]
            y = built.patterns[p][4 * r:4 * r + 4]
            current = x[1] or current[0], y[1] or current[1]
            if 0x60 <= x[0] <= 0xBC and not (x[2] == 3 and not x[3]):
                note = x[0] - 0x60 + transpose
                a, b = current
            if a is None or note not in (48, 50) or x[2] != 4 or not x[3]:
                continue
            if plain.tables["STBL"][was[a].vib_ptr - 1] != (0x84, 4):
                continue
            gap = GT_FREQ_TABLE[note + 1] - GT_FREQ_TABLE[note]
            if now[b].vib_ptr:
                left, right = stbl[now[b].vib_ptr - 1]
                out.add((note, ((left & 0x7F) + 2) * (gap >> right)))
            else:
                units = [stbl[param - 1][1]
                         for op, param in _program(wtbl, now[b].wave_ptr)
                         if op == 0xF1]
                out.add((note, 3 * (gap >> max(units))))
    return out


@needs_corpus
def test_a_note_the_loop_spells_too_deep_keeps_its_record():
    """Monty_on_the_Run's note table reads notes 48 and 50 one unit of `X`
    under Goattracker's (32 and 36 for 33 and 37), so the loop swings 99 and
    111 where the player swings 96 and 108; the record's vibrato, which halves
    the odd unit away, swings exactly those.

    MEASURED (monty-on-the-run-triangle-swing-depth, fidelity.py -t 180
    --presets <copy with triangle_swing and swing_record_depth> --sound,
    v0.5.742, historical): aud .9458 -> .9471, depth 1.0084 -> 1.0074 (the
    swing alone: 1.0158), slides 6097 -> 5418 against 4856, bend .92 -> .94.
    """
    from h2g.goatwriter.skydive import window_vibrato
    from h2g.sidfile import load_sid
    sid = load_sid(str(CORPUS / "Monty_on_the_Run.sid"))
    assert [window_vibrato(sid, 2, n, 0).step for n in (48, 50)] == [32, 36]
    assert [(GT_FREQ_TABLE[n + 1] - GT_FREQ_TABLE[n]) >> 3
            for n in (48, 50)] == [33, 37]
    plain, _ = _song("Monty_on_the_Run.sid", False)
    loop, _ = _song("Monty_on_the_Run.sid", True, record_depth=False)
    kept, log = _song("Monty_on_the_Run.sid", True, record_depth=True)
    assert {(48, 99), (50, 111)} <= _vibrated_swings(plain, loop)
    assert _vibrated_swings(plain, kept) == {(48, 96), (50, 108)}
    assert log and "carry the player's own swing" in log[-1]  # the others do

"""Delta subtune 12's cutoff is a free-running 45-frame loop, and we emit it.

Delta writes `$D416 = saw,X + base,X` (`detect.FILTER_SHAPE_ADDEND`). The
sawtooth is reset at every note fetch of its voice; `base,X` is a second
accumulator stepped by the bit-7 block (`detect.FILTER_SLOW_SHAPE`, `$C1EC`)
every `reload + 1` non-fetch frames, which nothing resets. A fetch frame writes
no cutoff and does not tick the slow clock, so the pair repeats exactly every 45
frames (9 notes of 5 frames; 4 slow steps). Before this the converter swept
from a static centre, restarted on every note: `cutoff_frame` .14 and
`cutoff_sweep` .43 on subtune 12 (page Delta_13), both a defect of ours.

What is pinned:

* the machine, run from the record's own bytes and the gate's tick frames
  (`filters.delta_record_model`), against a siddump of the ORIGINAL;
* the loop, as the emitted filter table plays under gplay.c's filter step, on
  the packed call grid (`call_phase`), against that machine -- so the phase
  (`filters._loop_rows`) is derived, not scanned;
* the table budget (`GT_MAX_FILT` = 64 rows, 31 + 33), the one-shot start (a
  CLONE of the entry pattern carries `CMD_SETFILTERPTR`, the orderlist's
  restart lands past it) and the seed (`CMD_SETFILTERCUTOFF` on another
  voice's row 0, never the voice that carries the tempo);
* that the other twelve subtunes' orderlists are untouched.

SABOTAGE TARGET: `filters.DELTA_FILTER_LOOP = False` (the seam
`test_the_seam_removes_the_loop` also uses) fails every test here but that one.
"""
import json
import pathlib
import sys

import pytest

from corpus import CORPUS  # noqa: E402

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))
import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.detect import detect                                # noqa: E402
from h2g.goatwriter import call_phase, filters               # noqa: E402
from h2g.goatwriter.constants import (CMD_SETFILTERCUTOFF,    # noqa: E402
                                      CMD_SETFILTERPTR, GT_MAX_FILT)
from h2g.sidfile import load_sid                             # noqa: E402

PRESETS = PYTHON_ROOT.parent / "presets.json"
DELTA = CORPUS / "Delta.sid"
SUBTUNE = 12                      # page Delta_13
VOICE = 1                         # the voice that plays instrument 21
INSTRUMENT = 21
MULTIPLIER = 2

needs_delta = pytest.mark.skipif(
    not DELTA.exists() or not PRESETS.exists(),
    reason="Delta.sid or presets.json not found")
needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")


def _opts():
    return fidelity._preset_opts(json.loads(PRESETS.read_text()),
                                 "Delta.sid")


def _convert():
    return convert(str(DELTA), log=lambda message: None, **_opts())


@pytest.fixture(scope="module")
def looped():
    return _convert()


@pytest.fixture(scope="module")
def plain():
    saved = filters.DELTA_FILTER_LOOP
    filters.DELTA_FILTER_LOOP = False
    try:
        return _convert()
    finally:
        filters.DELTA_FILTER_LOOP = saved


def _filter_pointer(blob, instrument: int) -> int:
    """Byte 4 of the instrument's 25-byte record (the filter table pointer)."""
    pos = songview.HEADER_LEN + 1
    for _ in range(blob[songview.HEADER_LEN] * 3):
        pos += blob[pos] + 2
    return blob[pos + 1 + 25 * (instrument - 1) + 4]


def _entry(blob):
    """(song, orderlist of the loop's voice, row-0 command of its first pattern,
    its data byte)."""
    song = songview.parse_sng(blob)
    track = song.tracks[3 * SUBTUNE + VOICE]
    first = song.patterns[next(b for b in track if b < 0xD0)]
    return song, track, first[2], first[3]


@needs_delta
def test_the_loop_is_started_once_from_a_clone(looped, plain):
    song, track, command, start = _entry(looped)
    assert command == CMD_SETFILTERPTR, "row 0 of the clone starts the loop"
    ftbl = song.tables["FTBL"]
    params = ftbl[start - 1]
    assert params[0] & 0x80 and params[1] == 0xF2, params
    # The restart lands on the copy of the body, past the clone, so the
    # subtune's own loop never re-points the filter.
    assert track[-2] == 0xFF and 0 < track[-1] < len(track) - 2
    restart = track[-1]
    assert track[0] not in track[restart:-2]
    # The unmodified song plays the original orderlist `[Dn] P ... FF 00`.
    _, original, _, _ = _entry(plain)
    assert original[-2:] == [0xFF, 0]
    assert track[restart:-2] == original[:-2]


@needs_delta
def test_the_table_holds_the_loop_inside_the_budget(looped, plain):
    song, track, _, start = _entry(looped)
    ftbl = song.tables["FTBL"]
    assert len(ftbl) <= GT_MAX_FILT
    # The loop is the last block; its jump lands on its own params row.
    assert ftbl[-1] == (0xFF, start)
    assert ftbl[start - 1][0] & 0x80
    # Instrument 21's own 6-row note-restarted block is gone: the table is the
    # old one less that block plus the loop's.
    before = songview.parse_sng(plain).tables["FTBL"]
    assert len(ftbl) == len(before) - 6 + (len(ftbl) - (start - 1))
    # ... and its record's filter pointer is 0: the loop is started by the
    # pattern, never restarted by a note.
    assert _filter_pointer(looped, INSTRUMENT) == 0
    assert _filter_pointer(plain, INSTRUMENT) != 0


@needs_delta
def test_the_cutoff_is_seeded_on_a_voice_that_is_not_the_clock(looped):
    song = songview.parse_sng(looped)
    seeds = []
    for voice in (0, 1, 2):
        track = song.tracks[3 * SUBTUNE + voice]
        pattern = song.patterns[next(b for b in track if b < 0xD0)]
        if pattern[2] == CMD_SETFILTERCUTOFF:
            seeds.append((voice, pattern[3]))
    assert seeds == [(2, 8)], seeds


@needs_delta
def test_neither_command_is_replayed_by_the_subtunes_restart(looped):
    """The subtune restarts (frame ~3842, mid-loop); a replayed start would
    re-phase the loop and a replayed seed would offset the cutoff for the rest
    of the tune. Nothing the restart can reach carries either command."""
    song = songview.parse_sng(looped)
    for voice in (0, 1, 2):
        track = song.tracks[3 * SUBTUNE + voice]
        assert track[-2] == 0xFF
        body = track[track[-1]:-2] if voice else track[:-2]
        for number in {b for b in body if b < 0xD0}:
            pattern = song.patterns[number]
            commands = {pattern[k] for k in range(2, len(pattern), 4)}
            assert not commands & {CMD_SETFILTERPTR,
                                   CMD_SETFILTERCUTOFF}, (voice, number)


@needs_delta
def test_every_other_subtune_keeps_its_orderlists(looped, plain):
    a, b = songview.parse_sng(looped), songview.parse_sng(plain)
    assert a.subtunes == b.subtunes

    def played(song, track):
        # the orderlist with each pattern number replaced by its rows: pattern
        # NUMBERS are renumbered by the two clones, what plays is not
        out, operand = [], False
        for x in track:
            out.append(x if operand or x >= 0xD0 else tuple(song.patterns[x]))
            operand = x == 0xFF and not operand
        return out

    moved = [i for i in range(len(a.tracks))
             if played(a, a.tracks[i]) != played(b, b.tracks[i])]
    assert moved == [3 * SUBTUNE + 1, 3 * SUBTUNE + 2], moved


def _simulate(song, calls: int):
    """The cutoff after every play call, gplay.c's filter step (lines 253-296)
    with the pattern commands of call `c0` (row 0 of the first row)."""
    ftbl = song.tables["FTBL"]
    left = [row[0] for row in ftbl]
    right = [row[1] for row in ftbl]
    m = MULTIPLIER
    c0 = call_phase.STARTUP_RESET_CALLS + call_phase.default_startup_calls(m)
    track = song.tracks[3 * SUBTUNE + VOICE]
    start = song.patterns[track[0]][3]
    seed = next(song.patterns[next(b for b in song.tracks[3 * SUBTUNE + v]
                                   if b < 0xD0)][3]
                for v in (0, 2)
                if song.patterns[next(b for b in song.tracks[3 * SUBTUNE + v]
                                      if b < 0xD0)][2] == CMD_SETFILTERCUTOFF)
    ptr = time = cutoff = 0
    out = []
    for n in range(calls):
        if ptr:
            if left[ptr - 1] == 0xFF:
                ptr = right[ptr - 1]
            if not time:
                if left[ptr - 1] >= 0x80:
                    ptr += 1
                    if left[ptr - 1] == 0x00:
                        cutoff = right[ptr - 1]
                        ptr += 1
                elif left[ptr - 1]:
                    time = left[ptr - 1]
                else:
                    cutoff = right[ptr - 1]
                    ptr += 1
            if time:
                cutoff = (cutoff + right[ptr - 1]) & 0xFF
                time -= 1
                if not time:
                    ptr += 1
        out.append(cutoff)
        if n == c0:
            cutoff, ptr, time = seed, start, 0
    return out, c0


def _model(sid, det, song):
    track = song.tracks[3 * SUBTUNE + VOICE]
    # the original orderlist, past the clone: the body the restart lands on
    track = track[track[-1]:-2] + [0xFF, 0]
    ticks = filters._gate_ticks(sid, SUBTUNE, 5, MULTIPLIER,
                                filters.DELTA_LOOP_FRAMES)
    return ticks, filters.delta_record_model(
        sid, det, INSTRUMENT - 1, VOICE, track, song.patterns, ticks)


@needs_delta
def test_the_emitted_loop_reproduces_the_machine_on_the_call_grid(looped):
    sid = load_sid(str(DELTA))
    det = detect(sid, lambda message: None)
    song = songview.parse_sng(looped)
    ticks, model = _model(sid, det, song)
    assert model is not None and ticks
    m = MULTIPLIER
    calls = 2 * m * (filters.DELTA_LOOP_FRAMES // 2)
    played, c0 = _simulate(song, calls)
    onset = (c0 + call_phase.ONSET_CALL) // m   # our frame of the first fetch
    checked = wrong = 0
    for t in range(1, len(model)):
        frame = onset + t
        if (frame + 1) * m > len(played):
            break
        checked += 1
        wrong += played[frame * m + m - 1] != model[t]
    assert checked > 3000
    # The register before the first write is the seed, not the power-on 0, so
    # frame 1 alone may differ; every later frame is exact.
    assert wrong == 0, (wrong, checked)


@needs_delta
@needs_siddump
def test_the_machine_is_the_originals_cutoff(plain):
    """The model, run from Delta's own bytes, against a siddump of the
    original: every frame after the first write (frames 3..4002 of s12)."""
    sid = load_sid(str(DELTA))
    det = detect(sid, lambda message: None)
    song = songview.parse_sng(plain)
    ticks, model = _model(sid, det, song)
    first = ticks[0]
    trace = fidelity.run_siddump(DELTA, 90, SUBTUNE, fidelity.SIDDUMP)
    n = first + len(model) + 1
    timeline = fidelity.register_timeline(trace.filter.cutoff_events, n)
    wrong = [t for t in range(1, len(model))
             if (timeline[first + t] >> 8) & 0xFF != model[t]]
    assert len(model) > 3000 and not wrong, (len(wrong), wrong[:5])


@needs_delta
def test_the_seam_removes_the_loop(plain):
    song, track, command, _ = _entry(plain)
    assert command != CMD_SETFILTERPTR
    assert track[-2:] == [0xFF, 0]

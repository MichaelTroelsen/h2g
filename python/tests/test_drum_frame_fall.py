"""Crazy_Comets: a bit-$01 drum that falls for as long as each note has it, on
a player with no outer gate (h2g.goatwriter.drum_frame_fall).

The record's program holds the median note's five steps; the player's
`$1A69` notes of six rows fall 11 and those of eight 17 (`$52EE`-`$5327`)."""
import json
import pathlib
import sys
import tempfile

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fidelity  # noqa: E402
from corpus import CORPUS as SIDS, needs_corpus  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import drum_frame_fall as ff  # noqa: E402
from h2g.goatwriter.constants import (GT_WAVE_JUMP,  # noqa: E402
                                      GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE,
                                      WAVECMD_PORTADOWN)

NAME = "Crazy_Comets.sid"
SECONDS = 30
LAG = 7                         # our render's frames behind the original


def _player(rows, frames, high):
    """The high byte on each frame of a note, by the block's own guards."""
    out, now = [], high
    for f in range(rows * frames):
        remaining = rows - 1 - f // frames
        on_chip = out[-1] if out else high
        if f and now and remaining and remaining != rows - 1:
            on_chip, now = now, now - 1
        out.append(on_chip)
    return out


@pytest.mark.parametrize("rows", [1, 2, 3, 4, 6, 8, 32])
@pytest.mark.parametrize("frames", [2, 3, 4])
@pytest.mark.parametrize("high", [2, 9, 0x13, 0xAF])
def test_the_length_is_the_players(rows, frames, high):
    assert ff.fall_length(rows, frames, high) == high - _player(
        rows, frames, high)[-1]


def _steps(rows, calls):
    """The calls a program steps down on, from the one that enters it."""
    at, call, out = 0, 0, []
    while call < calls:
        left, right = rows[at]
        if left == GT_WAVE_JUMP:
            if not right:
                break
            at = right - 1
            continue
        if left == WAVECMD_PORTADOWN:
            out.append(call)
        call += left + 1 if left <= GT_WAVE_LAST_DELAY else 1
        at += 1
    return out


@pytest.mark.parametrize("m", [1, 2, 3])
@pytest.mark.parametrize("rows,frames,high", [
    (3, 3, 0x40), (4, 3, 0x40), (6, 3, 0x13), (8, 3, 0x0D), (32, 3, 0xAF),
    (32, 3, 0x20), (5, 2, 0x40), (3, 3, 2)])
def test_two_pointers_step_on_the_players_frames(m, rows, frames, high):
    plan = ff.fall_plan(rows, frames, high, m)
    want = [f for f, (a, b) in enumerate(zip(_player(rows, frames, high),
                                             _player(rows, frames, high)[1:]),
                                         1) if a != b]
    hold = ff._ff_hold(m - 1)
    step = [(WAVECMD_PORTADOWN, 1)]
    head = ff._ff_head([0x80] * (m + 1))
    loop = head + step + hold + [(GT_WAVE_JUMP, len(head) + 1)]
    row, (at, wait, left) = frames * m, plan.end
    tail = ff._ff_hold(wait)
    for _ in range(left):
        tail = tail + step + hold
    tail.append((GT_WAVE_JUMP, 0))
    calls = []
    if at == 1:
        calls = [row - 1 + c for c in _steps(
            head + tail[len(ff._ff_hold(wait)):], 999)]
    else:
        calls = [row - 1 + c for c in _steps(loop, (at - 1) * row)]
        calls += [at * row - 1 + c for c in _steps(tail, 999)]
    assert calls == [f * m for f in want]
    assert at < rows


def test_a_note_of_two_rows_does_not_fall():
    assert ff.fall_plan(2, 3, 0x40, 1) is None


def test_own_calls_reads_a_straight_program_and_no_loop():
    wave = [(0x81, 0), (0x80, 0), (1, GT_WAVE_NO_NOTE), (0x40, 0),
            (WAVECMD_PORTADOWN, 1), (WAVECMD_PORTADOWN, 1), (GT_WAVE_JUMP, 0),
            (0x41, 0), (0x41, 12), (GT_WAVE_JUMP, 8)]
    assert ff.own_calls(wave, 1, 6) == ([0x81, 0x80, 0x80, 0x80, 0x40, 0x40],
                                        2)
    assert ff.own_calls(wave, 8, 4) is None


def _trace(path, calls=1):
    got = fidelity.run_siddump(path, SECONDS, 0, fidelity.SIDDUMP, calls=calls)
    return [fidelity.register_timeline(got[v].freq_events, SECONDS * 50)
            for v in range(3)]


def _ours(name=NAME, **opts):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    m = fidelity._preset_multiplier(doc, name)
    log = []
    song, _ = fidelity.legalise_restarts(bytes(convert(
        str(SIDS / name), log=log.append,
        **dict(fidelity._preset_opts(doc, name), **opts))))
    with tempfile.TemporaryDirectory() as tmp:
        packed = fidelity.pack_sid(song, pathlib.Path(tmp), fidelity.GT2RELOC,
                                   m, original=SIDS / name)
        assert packed is not None
        return _trace(packed, m), log


def _missed(original, ours, voice, lag=LAG):
    """The original's pitch changes ours has none of, a frame's grace."""
    a, b = original[voice], ours[voice]
    mine = {f - lag for f in range(1, len(b)) if b[f] != b[f - 1]}
    return sum(1 for f in range(20, len(a) - 20)
               if a[f] != a[f - 1] and not mine & {f - 1, f, f + 1})


@pytest.fixture(scope="module")
def original():
    return _trace(SIDS / NAME)


@needs_corpus
@pytest.mark.parametrize("swing", [False, True])
def test_every_step_of_the_drum_voice_is_there(original, swing):
    ours, log = _ours(drum_note_fall=True, triangle_swing=swing)
    assert _missed(original, ours, 1) == 0
    said = [x for x in log if x.startswith("Drum frame fall")]
    assert len(said) == 1 and "12 note(s) fall" in said[0]
    assert swing == any("carry the player's own swing" in x for x in log)


@needs_corpus
def test_without_it_the_long_drums_stop_short(original):
    ours, log = _ours(drum_note_fall=False)
    assert _missed(original, ours, 1) > 30
    assert not any(x.startswith("Drum frame fall") for x in log)


@needs_corpus
def test_the_same_block_in_commando():
    """Commando's player has the block too: its voice 0 misses fewer of the
    original's steps, and the other voices keep what they had."""
    name = "Commando.sid"
    original = _trace(SIDS / name)
    without, _ = _ours(name, drum_note_fall=False)
    ours, log = _ours(name, drum_note_fall=True)
    assert any("9 note(s) fall" in x for x in log
               if x.startswith("Drum frame fall"))
    was, now = (_missed(original, x, 0, lag=8) for x in (without, ours))
    assert (was, now) == (23, 5)
    # From the first note on: before it the packed song steps a silent pitch.
    assert [v[20:] for v in ours[1:]] == [v[20:] for v in without[1:]]

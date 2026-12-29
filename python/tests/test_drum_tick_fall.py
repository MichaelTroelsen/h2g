"""Bump_Set_Spike: a drum that falls a step a tick behind a gate the play
routine enters (h2g.goatwriter.drum_tick_fall), its held notes' octave on the
player's frames, and the vibrato's phase in every pass of the loop
(`vibrato_phase._phase_entry_room`).

The drum's one program slid `$004C` a call for 17 rows whatever the note's
length: the player's notes of two rows do not fall at all (`$B34B`-`$B384`)."""
import json
import math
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
from h2g import vibrato_phase as vp  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import drum_tick_fall as tf  # noqa: E402
from h2g.goatwriter.constants import (GT_WAVE_JUMP,  # noqa: E402
                                      GT_WAVE_LAST_DELAY, WAVECMD_PORTADOWN)
from h2g.sidfile import load_sid  # noqa: E402

NAME = "Bump_Set_Spike.sid"
KEYS = {"drum_note_fall": True, "vibrato_phase": True}
SECONDS = 270
LAG = 6                         # our render's frames behind the original


def _freqs(path, calls=1):
    got = fidelity.run_siddump(path, SECONDS, 0, fidelity.SIDDUMP, calls=calls)
    return [fidelity.register_timeline(got[v].freq_events, SECONDS * 50)
            for v in range(3)]


def _song(**opts):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    return bytes(convert(str(SIDS / NAME), log=lambda _m: None, **dict(
        fidelity._preset_opts(doc, NAME), **opts)))


def _ours(blob):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    m = fidelity._preset_multiplier(doc, NAME)
    song, _ = fidelity.legalise_restarts(blob)
    with tempfile.TemporaryDirectory() as tmp:
        packed = fidelity.pack_sid(song, pathlib.Path(tmp), fidelity.GT2RELOC,
                                   m, original=SIDS / NAME)
        assert packed is not None
        return _freqs(packed, m)


@pytest.fixture(scope="module")
def original():
    return _freqs(SIDS / NAME)


@pytest.fixture(scope="module")
def ours():
    return _ours(_song(**KEYS))


def _off(original, ours, voice):
    """(pitch changes missed, pitch changes of our own), a frame's grace."""
    a = original[voice][20:SECONDS * 50 - 20]
    b = ours[voice][20 + LAG:SECONDS * 50 - 20 + LAG]
    moves = [{f for f in range(1, len(x)) if x[f] != x[f - 1]} for x in (a, b)]
    return tuple(sum(not {f - 1, f, f + 1} & other for f in mine)
                 for mine, other in (moves, moves[::-1]))


def _near(original, ours, voice, first, last):
    """The share of the frames of these seconds within 10 cents."""
    pairs = [(original[voice][f], ours[voice][f + LAG])
             for f in range(first * 50, last * 50)]
    return sum(abs(1200 * math.log2(max(a, 1) / max(b, 1))) < 10
               for a, b in pairs) / len(pairs)


def test_the_loop_is_one_step_a_tick():
    # Bump_Set_Spike's ticks: three, three and four calls.
    starts = (0, 3, 7)
    rows = tf.tick_fall_loop(lambda j: starts[j % 3] + j // 3 * 10, 3, 3, 0x80)
    turn = rows[2:-1]
    assert [r for l, r in turn if l == WAVECMD_PORTADOWN] == [(1, 0)] * 3
    assert sum(l + 1 if l <= GT_WAVE_LAST_DELAY else 1 for l, _r in turn) == 10
    assert rows[-1] == (GT_WAVE_JUMP, 3)
    # Two calls hold a step and no delay behind it.
    assert tf.tick_fall_loop(lambda j: 2 * j, 3, 3, 0x80) is None


@needs_corpus
def test_only_the_player_that_steps_a_tick_has_the_block():
    assert tf.tick_fall_block(load_sid(str(SIDS / NAME)))
    assert not tf.tick_fall_block(load_sid(str(SIDS / "Deep_Strike.sid")))


@needs_corpus
def test_the_drums_move_the_pitch_where_the_player_does(original, ours):
    assert _off(original, ours, 1) == (0, 0)
    plain = _ours(_song(drum_note_fall=False, vibrato_phase=False))
    missed, extra = _off(original, plain, 1)
    assert missed >= 10 and extra >= 300


@needs_corpus
def test_a_held_drum_turns_its_octave_on_the_players_frames(
        original, ours, monkeypatch):
    def early(freqs):
        """Frames voice 1 is an octave off the original."""
        return sum(
            abs(abs(1200 * math.log2(max(a, 1) / max(b, 1))) - 1200) < 20
            for a, b in zip(original[1][20:-20], freqs[1][20 + LAG:]))

    monkeypatch.setattr(tf, "held_alternations", lambda blob, *_a, **_k: blob)
    assert early(_ours(_song(**KEYS))) - early(ours) >= 150


@needs_corpus
def test_the_bass_starts_its_vibrato_in_phase_in_every_pass(
        original, ours, monkeypatch):
    assert _near(original, ours, 2, 0, 60) >= .85
    assert _near(original, ours, 2, 200, 260) >= .85
    monkeypatch.setattr(vp, "settle_laps", lambda *_a: None)
    once = _ours(_song(**KEYS))
    assert _near(original, once, 2, 200, 260) < .60


@needs_corpus
def test_a_song_of_two_row_lengths_is_fitted_only_when_asked():
    blob = _song(**dict.fromkeys(KEYS, False))
    fitted = vp.fit_programs(blob, 10, mixed=True)
    assert vp.fit_programs(blob, 10) == blob
    read = [len(vp._read_tables(b, *vp._layout(b)[1:3])[0])
            for b in (blob, fitted)]
    assert read[1] <= read[0] - 40
    # The registers are the same on every frame.
    assert _ours(fitted) == _ours(blob)

"""A drum's fall and an octave arpeggio stand still on the frames the player's
outer gate skips (`--gate-held-effects`, h2g.goatwriter.gate_held_effects).

Rasputin's play routine returns at `$C012` one call in R+1, and its orderlist
sets R (2, 3, 5, 10, 60, 120, 6). Record 12 fell its eleven steps in eleven
frames under every R, record 1 three of eleven on the notes of eight rows, and
the octaves of the R = 6 passage turned every other frame where the player's
turn every other working call.
"""
import json
import pathlib
import re
import sys
import tempfile
from functools import lru_cache

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fidelity  # noqa: E402
from corpus import CORPUS as SIDS, needs_corpus  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import gate_held_effects as ge  # noqa: E402
from h2g.goatwriter.constants import (CMD_SETWAVEPTR,  # noqa: E402
                                      GT_WAVE_JUMP, WAVECMD_PORTADOWN)
from h2g.goatwriter.pulse_resync import _rs_read  # noqa: E402
from h2g.instrument_drop import _layout  # noqa: E402
from h2g.unison_vibrato import _rows  # noqa: E402

NAME = "Rasputin.sid"
FRAMES = 14900                          # one lap of the orderlists
DRUM = ge._GhRecord(0x40, True, 0)
OCTAVE = ge._GhRecord(0x40, False, 12)
STEP = 1
SPEED = [(0x01, 0x00)]


def _gated(reload, frames=2):
    """A clock that runs `reload` calls of every `reload + 1`, from frame 0."""
    return ge._GhClock(frames, lambda row, k: (
        lambda n: n + n // reload)(frames * row + k))


def test_the_fall_holds_on_the_skipped_frame_and_in_the_last_row():
    goal = ge._gh_goal(DRUM, 0x41, _gated(2), 0, 4, 60, None)
    # Rows of two working calls, every third frame skipped: the head, the
    # noise, then a step (each writes the pitch it found) a working call of
    # the second and third row, and the last row as it was left.
    assert [w for w, _u, _d in goal] == [0x41, 0x80, 0x80] + [0x40] * 9
    assert [d >> 8 for _w, _u, d in goal] == [0, 0, 0, 0, 1, 1, 2, 3, 3,
                                              3, 3, 3]


def test_the_fall_stops_at_a_high_byte_of_zero():
    goal = ge._gh_goal(DRUM, 0x41, _gated(120), 0, 8, 3, None)
    assert max(d >> 8 for _w, _u, d in goal) == 2


def test_the_octave_turns_by_the_working_calls():
    up = (lambda c: bool(c & 2), 2)
    goal = ge._gh_goal(OCTAVE, 0x41, _gated(3), 0, 4, 60, up)
    # One call in four skipped: the turn it falls in lasts three frames.
    assert [u for _w, u, _d in goal] == [0, 0, 12, 12, 12, 0, 0, 0, 12, 12]


def test_a_delay_row_plays_its_note_when_it_ends():
    """player.s:934 `cmp mt_chnwavetime,x / beq mt_nowavechange`: the row's
    right side is read on the call the count is reached, not on the first."""
    voice = ge._GhVoice([(0x41, 0), (3, 12), (GT_WAVE_JUMP, 0)], SPEED, 1)
    ups = []
    for _c in range(6):
        voice.call()
        ups.append(voice.up)
    assert ups == [0, 0, 0, 0, 12, 12]


@pytest.mark.parametrize("record, ask", [
    (DRUM, ge._GhAsk((None, (WAVECMD_PORTADOWN, STEP)), True)),
    (DRUM, ge._GhAsk(((0x80, ge._GH_KEEP), None, None,
                      (WAVECMD_PORTADOWN, STEP)), False)),
    (DRUM, ge._GhAsk((), False)),
    (OCTAVE, ge._GhAsk((None, (0, 12)), True)),
    (OCTAVE, ge._GhAsk((None, None, None, (0, 0)), True)),
    (OCTAVE, ge._GhAsk(((0x40, 12),), True)),
    (OCTAVE, ge._GhAsk((None, (0, 12)), False))])
def test_a_program_laid_plays_what_was_asked(record, ask):
    """The rows written against the ask itself, call by call."""
    wave = [(0x41, 0), (3, 0), (3, 12), (GT_WAVE_JUMP, 2)]
    laid = ge._GhLaid(wave, STEP, 2, 4, 12)
    kind = (record.falls, ((1, ask),))
    assert laid.take({kind: 9}) == [kind]
    at = laid.lay()[ask]
    was = ge._GhVoice(wave, SPEED, 0)
    was.wave = 0x41
    asked = ge._GhRunning(was, ask, record, STEP, 2 if record.falls else 4)
    was.at = at
    for _c in range(24):
        was.call()
        asked.call()
        assert was.state == asked.state


@lru_cache(None)
def _song(on: bool):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    lines: list = []
    blob = bytes(convert(str(SIDS / NAME), log=lines.append, **dict(
        fidelity._preset_opts(doc, NAME), gate_held_effects=on)))
    return blob, lines, fidelity._preset_multiplier(doc, NAME)


@lru_cache(None)
def _voices(on: bool):
    blob, lines, m = _song(on)
    song, _ = fidelity.legalise_restarts(blob)
    with tempfile.TemporaryDirectory() as tmp:
        packed = fidelity.pack_sid(song, pathlib.Path(tmp), fidelity.GT2RELOC,
                                   m, original=SIDS / NAME)
        assert packed is not None
        return _freqs(packed, m), lines


def _freqs(path, calls=1):
    got = fidelity.run_siddump(path, FRAMES // 50 + 2, 0, fidelity.SIDDUMP,
                               calls=calls)
    return [fidelity.register_timeline(got[v].freq_events, FRAMES + 50)
            for v in range(3)]


def _off(ours, original, first, last, lag=7):
    """The frames more than half a semitone from the original's; our build
    starts seven frames after it."""
    return sum(1 for f in range(first, last)
               if not 2 ** (-1 / 24) < (ours[f + lag] or 1)
               / (original[f] or 1) < 2 ** (1 / 24))


@needs_corpus
def test_rasputins_falls_and_octaves_keep_the_gates_time():
    original = _freqs(SIDS / NAME)
    ours, _ = _voices(True)
    without, _ = _voices(False)
    # Voice 1's drums up to the R = 60 section, and the octaves of R = 6.
    for v, first, last, share in ((1, 0, 5700, 0.35), (0, 12460, 14000, 0.6),
                                  (1, 12460, 14000, 0.25)):
        was = _off(without[v], original[v], first, last)
        assert was > 700
        assert _off(ours[v], original[v], first, last) < share * was
    for v in range(3):
        assert (_off(ours[v], original[v], 0, FRAMES)
                < _off(without[v], original[v], 0, FRAMES))


@needs_corpus
def test_only_empty_commands_become_pointers():
    """Row by row over every orderlist, the patterns being cut anew: the same
    notes, transposes, instruments and commands, tempos among them, but for a
    `CMD_SETWAVEPTR` where the command column was empty."""
    def rows(blob):
        song = _rs_read(blob)
        pats = _layout(blob)[3]
        return [[(trans, *row, blob[pats[p][0] + 4 * r + 3])
                 for _i, p, repeat, trans, body in _rows(track, pats, blob)
                 for _play in range(repeat) for r, row in enumerate(body)]
                for track in song.tracks]

    was, now = rows(_song(False)[0]), rows(_song(True)[0])
    wrote = 0
    assert len(was) == len(now) == 6
    for a, b in zip(was, now):
        assert len(a) == len(b)
        for x, y in zip(a, b):
            if x != y and x[3] != CMD_SETWAVEPTR:
                assert x[:3] == y[:3] and x[3:] == (0, 0)
                assert y[3] == CMD_SETWAVEPTR
                wrote += 1
            else:
                # A pointer that was there follows its program.
                assert x[:4] == y[:4]
    assert wrote > 1000


@needs_corpus
def test_the_song_still_fits():
    _, lines = _voices(True)
    said = [ln for ln in lines if ln.startswith("Gate-held effects")]
    assert len(said) == 1
    mended, rows, patterns = (int(re.search(p, said[0]).group(1)) for p in (
        r": (\d+) of", r"wavetable (\d+)/255", r"patterns (\d+)"))
    assert mended >= 4800 and rows <= 255 and patterns <= 208


@needs_corpus
def test_a_player_without_a_gate_is_left_alone():
    name = "Deep_Strike.sid"            # -S2 and above, drums, no gate
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name)
    assert fidelity._preset_multiplier(doc, name) >= ge.GATE_HELD_MIN_CALLS
    assert convert(str(SIDS / name), **dict(opts, gate_held_effects=True)
                   ) == convert(str(SIDS / name), **opts)

"""A drum note falls for as long as the player lets it, `$0100` a frame
(`--drum-note-fall`, h2g.goatwriter.drum_note_fall), beside the vibrato's phase
classes, which share their rows for it (`vibrato_phase.EARLY_ROOM`).

Deep_Strike's drum block runs every frame (`$C2E1`), from the note's second row
to its last. The conversion fell four frames at `$C0` on voice 2, whatever the
note's length, and not at all where the waveform alternates (voice 1, and W_A_R's
voice 2).
"""
import json
import pathlib
import re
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
from h2g.goatwriter import drum_note_fall as nf  # noqa: E402
from h2g.goatwriter.constants import (GT_WAVE_JUMP,  # noqa: E402
                                      GT_WAVE_LAST_DELAY, WAVECMD_PORTADOWN)

NAME = "Deep_Strike.sid"
# {file: (seconds traced, {voice: the falls the original has at least})}
FALLS = {NAME: (60, {1: 5, 2: 5}), "W_A_R.sid": (180, {2: 30})}
PLAIN = nf._FallDrum(0x80, 0x80)
TURNS = nf._FallDrum(0x40, 0x80)


def _calls(rows):
    return sum(left + 1 if left <= GT_WAVE_LAST_DELAY else 1
               for left, _right in rows if left != GT_WAVE_JUMP)


@pytest.mark.parametrize("calls", [3, 4, 5, 8])
def test_a_turn_of_each_loop_is_whole_frames_and_one_step_a_frame(calls):
    for drum, frames in ((PLAIN, 1), (TURNS, 2)):
        rows = nf.fall_loop(drum, calls)
        assert _calls(rows) == frames * calls
        assert [r for l, r in rows if l == WAVECMD_PORTADOWN] == [
            (0x01, 0x00)] * frames
    assert _calls(nf.held_drum_loop(TURNS, calls)) == 2 * calls


def test_the_fall_lasts_from_the_second_row_to_the_last():
    # Rows of 3, 3 and 2 frames, eight of them, at a pitch with the room.
    starts = [0, 3, 6, 8, 11, 14, 16, 19]
    asks = nf.note_asks(TURNS, starts, 60)
    assert asks == {1: nf._FallAsk(TURNS, None, True),
                    7: nf._FallAsk(TURNS, 0, True)}
    # The end a row sooner falls the row's own frames.
    assert nf.note_asks(TURNS, starts, 60, 1)[6] == nf._FallAsk(
        TURNS, 3, False)
    # One program from the second row, where our rows are not on the frames.
    assert nf.note_asks(TURNS, starts, 60, whole=0x100) == {
        1: nf._FallAsk(TURNS, 16, True)}
    # A note of two rows has no row between.
    assert nf.note_asks(TURNS, starts[:2], 60) == {}


def test_the_fall_stops_where_the_high_byte_is_zero():
    starts = [0, 3, 6, 8, 11, 14, 16, 19]
    pitch = next(n for n in range(96) if nf._note_freq(n) >> 8 == 10)
    # Ten frames from frame 3: two rows end before that, and two frames on.
    assert nf.note_asks(TURNS, starts, pitch)[4] == nf._FallAsk(TURNS, 2, True)


def _trace(name, seconds, **opts):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    lines: list = []
    blob = bytes(convert(str(SIDS / name), log=lines.append, **dict(
        fidelity._preset_opts(doc, name), **opts)))
    m = fidelity._preset_multiplier(doc, name)
    song, _ = fidelity.legalise_restarts(blob)
    with tempfile.TemporaryDirectory() as tmp:
        packed = fidelity.pack_sid(song, pathlib.Path(tmp), fidelity.GT2RELOC,
                                   m, original=SIDS / name)
        assert packed is not None
        return _freqs(packed, seconds, m), lines


def _freqs(path, seconds, calls=1):
    got = fidelity.run_siddump(path, seconds, 0, fidelity.SIDDUMP, calls=calls)
    return [fidelity.register_timeline(got[v].freq_events, seconds * 50)
            for v in range(3)]


def _falls(freqs):
    """{the frame a run of `$0100` steps down starts on: its frames}."""
    out, run = {}, 0
    for f in range(1, len(freqs)):
        if freqs[f - 1] - freqs[f] == 0x100:
            run += 1
        elif run:
            if run >= 3:
                out[f - run] = run
            run = 0
    return out


@needs_corpus
@pytest.mark.parametrize("name", sorted(FALLS))
def test_every_drum_falls_as_the_original_does(name):
    seconds, voices = FALLS[name]
    original = _freqs(SIDS / name, seconds)
    ours, _ = _trace(name, seconds, drum_note_fall=True)
    without, _ = _trace(name, seconds, drum_note_fall=False)
    for v, least in voices.items():
        # Ours runs a few frames behind: a fall the window cuts is not read.
        want = {f: n for f, n in _falls(original[v]).items()
                if f + n < seconds * 50 - 16}
        got = _falls(ours[v])
        assert len(want) >= least
        lags = {b - a for a, b in zip(sorted(want), sorted(got))}
        assert len(lags) == 1
        assert list(want.values()) == list(got.values())[:len(want)]
        assert not _falls(without[v])


@needs_corpus
def test_equal_class_programs_leave_the_drums_their_rows(monkeypatch):
    def phased():
        _, lines = _trace(NAME, 1, drum_note_fall=True)
        return max(int(m.group(1)) for m in (
            re.search(r"(\d+) of 764 vibrating note", ln) for ln in lines)
            if m)

    assert phased() >= 439
    monkeypatch.setattr(vp, "EARLY_ROOM", False)
    assert phased() < 424

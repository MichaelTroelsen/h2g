"""Star_Paws voice 0: every bit-$10 row on the phase the player reads there.

The player ($B386) adds `seq[$B8FA]` to the note on every call but the fetch
one; `$B44C DEC $B8FA` steps the 3-step cell once per play call after the
voice loop, and nothing resets it -- not a note, not a tie, not the orderlist's
restart. A Python walk of the row clock ($B712 / $B6D3) and that cell
reproduces the original's voice-0 frequency on all 10447 bit-$10 frames of
600 s (C:/t/star-paws-voice-0-pitch-sequence-phase/model600.py).

`phase_split_over_passes` alone gave the notes their phase and lost the
entry-instrument split and the ties; `pitch_tie_phase` alone gave the ties
theirs. Set together they are planned in one build, every minority state gets
its clone, and the looping orderlist is written out for the laps that fit: the
lap is 9289 calls, so the second fetches every row one step further on.
"""
import json
import pathlib

import numpy as np
import pytest

import fidelity
from h2g.convert import convert
from h2g.goatwriter import arpeggio as GA

from corpus import CORPUS, needs_corpus

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Star_Paws.sid"
BOTH = dict(pitch_tie_phase=True, phase_split_over_passes=True)
SECONDS = 260
LAP = 9290            # the original's call that opens voice 0's second lap
LAG = 6               # ours: rows of 50 Hz behind the original (startup_lag)
# (AD << 8 | SR) of voice 0's bit-$10 records.
ENVELOPES = (0x0AA9, 0x09C8, 0x0A69)

needs_tools = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists()
    or not pathlib.Path(fidelity.GT2RELOC).exists(),
    reason="no siddump or gt2reloc on this machine")


def _convert(log=None, **extra):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, NAME)
    opts.update({k: False for k in BOTH})     # each arm states them itself
    opts.update(extra)
    return convert(str(CORPUS / NAME), log=log or (lambda m: None), **opts)


def _voice0(trace, n):
    v = trace[0]
    return (np.array(fidelity.register_timeline(v.freq_events, n)),
            np.array(fidelity.register_timeline(v.adsr_events, n)))


@pytest.fixture(scope="module")
def frames_off(tmp_path_factory):
    """{arm: (off, total) per lap}: voice-0 frames under a bit-$10 record's
    envelope whose pitch is more than 50 cents from the original's."""
    n = SECONDS * 50 - 50
    freq, adsr = _voice0(fidelity.run_siddump(
        CORPUS / NAME, SECONDS, 0, calls=1), n)
    out = {}
    for arm, extra in (("off", {}), ("on", BOTH)):
        work = tmp_path_factory.mktemp(arm)
        packed = fidelity.pack_sid(_convert(**extra), work, multiplier=2)
        assert packed is not None and packed.exists(), arm
        ours, _ = _voice0(fidelity.run_siddump(
            packed, SECONDS + 2, 0, calls=2), n + LAG)
        cents = np.abs(1200 * np.log2(np.maximum(ours[LAG:], 1)
                                      / np.maximum(freq, 1)))
        seq = np.isin(adsr, ENVELOPES)
        bad = seq & (cents > 50)
        out[arm] = [(int(bad[a:b].sum()), int(seq[a:b].sum()))
                    for a, b in ((0, LAP), (LAP, n))]
    return out


@needs_corpus
@needs_tools
def test_the_first_lap_sounds_the_originals_steps(frames_off):
    (off, total), (on, _) = frames_off["off"][0], frames_off["on"][0]
    assert total > 3000
    assert off > 0.5 * total, frames_off
    assert on < 0.03 * total, frames_off


@needs_corpus
@needs_tools
def test_the_second_lap_is_spelled_on_its_own_phases(frames_off):
    """Without the lap written out the second lap plays the first's phases
    (471 of minute six's 1514 bit-$10 frames off, 6 with it)."""
    (off, total), (on, _) = frames_off["off"][1], frames_off["on"][1]
    assert total > 800
    assert off > 0.4 * total, frames_off
    assert on < 0.25 * total and on < off / 2, frames_off


@needs_corpus
def test_the_passes_the_split_displaced_run_beside_it():
    lines = []
    _convert(log=lines.append, **BOTH)
    text = "\n".join(lines)
    assert "pitch phase split: 12 clone(s)" in text, text
    assert "Entry instrument split..:" in text
    assert "Pitch tie phase.........:" in text
    assert "Pitch phase laps........: track 00 written out for 2 laps" in text
    assert "kept CMD_TONEPORTA (" not in text        # no tie declined


@needs_corpus
def test_either_option_alone_does_not_reach_the_combined_plan(monkeypatch):
    seen = []
    real = GA.pitch_seq_lap_tracks
    monkeypatch.setattr(GA, "pitch_seq_lap_tracks",
                        lambda *a, **k: seen.append(1) or real(*a, **k))
    _convert(pitch_tie_phase=True)
    _convert(phase_split_over_passes=True)
    assert not seen
    _convert(**BOTH)
    assert seen


@needs_corpus
def test_the_laps_repeat_the_body_and_stop_at_the_room(monkeypatch):
    got = {}
    real = GA.pitch_seq_lap_tracks

    def spy(sid, det, tracks, patterns, lead, used, log=None):
        got["args"] = (sid, det, [list(t) for t in tracks], patterns, lead,
                       used)
        got["out"] = real(*got["args"], log=log)
        return got["out"]
    monkeypatch.setattr(GA, "pitch_seq_lap_tracks", spy)
    _convert(**BOTH)
    before, after = got["args"][2][0], got["out"][0]
    end = before.index(0xFF)
    assert before[end + 1] == 0
    assert after == before[:end] * 2 + before[end:]
    assert len(after) <= GA.ORDERLIST_MAX
    # Voices 1 and 2 play no bit-$10 record: nothing to spell.
    assert got["out"][1:3] == got["args"][2][1:3]
    # No room for a pattern copy, no lap.
    assert real(*got["args"], limit=0) == got["args"][2]


def test_a_copy_carries_its_sources_instrument_edits():
    split = GA.ArpPhaseSplit([], [], [], {1: {0: (3, 9)}})
    out = GA.carry_copies([[0], [1]], split, {2: 1, 3: 0})
    assert out == [[0], [1], [1], [0]]
    assert split.edits == {1: {0: (3, 9)}, 2: {0: (3, 9)}}
    split.edits[2][0] = None                         # its own dict
    assert split.edits[1] == {0: (3, 9)}

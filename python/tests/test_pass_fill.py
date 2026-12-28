"""`pass_fill`: each looping orderlist filled with the head of its next pass.

Task `bangkok-knights-late-loss`. Bangkok_Knights' loop is 6336 rows, 143 of
an orderlist's 254 bytes, so `regrid_phase_passes` cannot write it out twice
and the second pass (from 383 s) replayed the first pass's long rows and pitch
phases, which the original's free-running counters put elsewhere. With the
option the orderlist plays on into the second pass and restarts one lap before
its end. The trace runs to 470 s.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.pass_fill import fill_passes, filled_track          # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Bangkok_Knights.sid"
SECONDS = 470
LAG = 6                             # our trace behind the original's, frames
FIRST_PASS = (0, 19100)
SECOND_PASS = (21323, SECONDS * 50 - 20)    # voice 0 sounds from 21323

needs_tools = pytest.mark.skipif(
    not (pathlib.Path(fidelity.SIDDUMP).exists()
         and pathlib.Path(fidelity.GT2RELOC).exists()),
    reason="needs siddump (tools/siddump-rt) and gt2reloc")


def _played(track, plays):
    """The first `plays` (pattern, transpose) an orderlist plays."""
    out, at, transpose, times = [], 0, 0xF0, 1
    while len(out) < plays:
        entry = track[at]
        at += 1
        if entry == 0xFF:
            at = track[at]
        elif entry >= 0xE0:
            transpose = entry
        elif entry >= 0xD0:
            times = entry - 0xD0 + 1
        else:
            out += [(entry, transpose)] * times
            times = 1
    return out[:plays]


@pytest.mark.parametrize("track", [
    [0xF0, 1, 2, 0xF3, 3, 0xD4, 4, 0xF0, 5, 0xFF, 0],
    [9, 9, 0xF2, 1, 0xD2, 2, 3, 0xFF, 3],      # a head, then the loop
    [1, 0xFF, 0],
])
@pytest.mark.parametrize("room", [12, 14, 17, 20, 40, 254])
def test_the_filled_orderlist_plays_the_same_music(track, room):
    got = filled_track(track, room)
    assert len(got) <= max(room, len(track))
    assert _played(got, 300) == _played(track, 300)
    assert room < 254 or len(got) > len(track)


def test_a_loop_entered_on_two_transposes_is_left_alone():
    # Pattern 1 plays at $F0 first and at $F3 ever after: one lap later is not
    # the same music, so there is no place to restart.
    track = [1, 0xF3, 2, 0xFF, 0]
    assert filled_track(track) == track


def test_a_tune_parked_on_silence_is_left_alone():
    silent, note = [0xBD, 0, 0, 0, 0xFF, 0, 0, 0], [0x70, 1, 0, 0, 0xFF, 0, 0, 0]
    parked = [[0, 1, 0xFF, 1] for _ in range(3)]
    before = [list(t) for t in parked]
    assert fill_passes(parked, [note, silent]) == 0 and parked == before
    looping = [[0, 1, 0xFF, 0] for _ in range(3)]
    assert fill_passes(looping, [note, silent]) == 3


def _convert(fill):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, NAME)
    opts["pass_fill"] = fill
    return bytes(convert(str(CORPUS / NAME), log=lambda m: None, **opts)), doc


def _registers(sid, calls=1):
    """Per voice (frequency, waveform) by frame."""
    tr = fidelity.run_siddump(sid, SECONDS, 0, calls=calls)
    line = fidelity.register_timeline
    return [(line(v.freq_events, SECONDS * 50), line(v.wf_events, SECONDS * 50))
            for v in tr[:3]]


@pytest.fixture(scope="module")
def traced(tmp_path_factory):
    out = {"orig": _registers(CORPUS / NAME)}
    for fill in (False, True):
        sng, doc = _convert(fill)
        mult = fidelity._preset_multiplier(doc, NAME)
        packed = fidelity.pack_sid(
            fidelity.legalise_restarts(sng)[0],
            tmp_path_factory.mktemp(f"fill{int(fill)}"), fidelity.GT2RELOC,
            mult, original=CORPUS / NAME)
        out[fill] = _registers(packed, calls=mult)
    return out


@needs_corpus
@needs_tools
def test_the_second_pass_keeps_the_originals_counters(traced):
    frames = range(*SECOND_PASS)

    def pitch(ours):        # voice 0's 3-step pitch cell, within 8 cents
        a, b = traced["orig"][0][0], ours[0][0]
        return sum(1 for f in frames if a[f] and b[f + LAG]
                   and abs(b[f + LAG] / a[f] - 1) < 0.00463) / len(frames)

    def wave(ours):         # voice 1's drum loop, on the skip counter's rows
        a, b = traced["orig"][1][1], ours[1][1]
        return sum(1 for f in frames if a[f] == b[f + LAG]) / len(frames)

    off, on = traced[False], traced[True]
    assert pitch(off) < 0.5 and wave(off) < 0.65
    assert pitch(on) > 0.75 and wave(on) > 0.8, (pitch(on), wave(on))


@needs_corpus
@needs_tools
def test_the_first_pass_sounds_as_it_did(traced):
    lo, hi = FIRST_PASS
    for a, b in zip(traced[False], traced[True]):
        assert [r[lo:hi] for r in a] == [r[lo:hi] for r in b]

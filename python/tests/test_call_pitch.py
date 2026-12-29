"""The command-table engine's pitch, call by call (`convert(call_pitch=)`,
h2g.goatwriter.call_pitch): the LFO table and the stored-waveform fall.

Read on Chicken_Song's packed trace beside the original's, over the end of its
loop too: the player resets no index there, so its second pass opens elsewhere.
"""
import json
import math
import pathlib
import sys
from collections import Counter

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

import fidelity  # noqa: E402
import presets  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.detect import detect  # noqa: E402
from h2g.goatwriter import call_pitch as cp  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402

CORPUS = pathlib.Path(
    "C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
CHICKEN = CORPUS / "Chicken_Song.sid"
COMMANDO = ROOT / "Commando.sid"
SECONDS = 330
LAG = 8                                 # frames ours starts behind
LOOP = 14976                            # frames of the first pass
BARE = 14400                            # a chord's pattern, the chord off

needs_corpus = pytest.mark.skipif(
    not CHICKEN.exists() or not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="corpus not on this machine or siddump not built")

# Chicken_Song's tables, by (values, count).
SWINGS = [((0, 1, 2, 3, 2, 1, 0, -1, -2, -1), 3),
          ((0, 1, 2, 1, 0, -1), 5),
          ((0, 1, 2, 3, 2, 1, 0, -1, -2, -1), 7),
          ((0, 1, 2, 1, 0, -1), 2),
          ((0, 1, 2, 1, 0, -1, -2, -1), 2)]


def _targets(values, count):
    return tuple(v * count / 16 / cp._CP_SEMITONE for v in values)


# --- the cycle ---------------------------------------------------------------

@pytest.mark.parametrize("values,count", SWINGS)
def test_a_cycle_closes_and_moves_the_way_the_table_does(values, count):
    targets = _targets(values, count)
    steps = cp._cp_cycle(targets)
    assert sum(map(cp._cp_size, steps)) == 0
    for j, step in enumerate(steps):
        assert math.copysign(1, step[0]) == math.copysign(
            1, targets[j] - targets[j - 1])


@pytest.mark.parametrize("values,count", SWINGS)
def test_a_cycle_is_as_deep_as_the_players(values, count):
    """Within one of the player's units at either turn: the steps nearest
    each position stood at 0.90 of its `bend`."""
    targets = _targets(values, count)
    gone = sum(abs(cp._cp_size(s)) for s in cp._cp_cycle(targets)) / 2
    want = sum(abs(a - b) for a, b in
               zip(targets, targets[1:] + targets[:1])) / 2
    assert abs(gone - want) <= 2 / cp._CP_GRID


def test_a_held_position_is_held():
    steps = cp._cp_cycle((0.0, 0.25, 0.25, 0.0))
    assert steps[0] == steps[2] == (0, 0)
    assert steps[1] == (1, 2) and steps[3] == (-1, 2)


def test_a_note_enters_where_the_index_is():
    """From index 5 the table goes down: a lead that starts on the note goes
    on with the step after its own, and longer leads are never further off."""
    targets = _targets(*SWINGS[0])
    cycle = cp._cp_cycle(targets)
    walk = tuple((5 + k) % 10 for k in range(23))
    leads = cp._cp_leads(targets, cycle, walk, Counter({23: 4}))
    assert leads[0].enters == 6 and leads[1].enters == 7
    assert min(leads[1].cost, leads[2].cost) <= leads[0].cost
    assert leads[3].cost <= leads[1].cost


# --- gates -------------------------------------------------------------------

def _preset(path, **over):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    lines = []
    opts = {**fidelity._preset_opts(doc, path.name), **over}
    return bytes(convert(str(path), log=lines.append, **opts)), lines


def test_the_option_is_per_song():
    assert "call_pitch" in presets.EXCLUDED_FROM_ALWAYS
    assert "call_pitch" in presets.CARRIED_PER_SONG
    assert "call_pitch" not in presets.FIDELITY_TOGGLES
    assert "call_pitch" not in presets.FIXED


def test_another_player_keeps_its_bytes():
    assert convert(str(COMMANDO), log=lambda _m: None, call_pitch=True) \
        == (ROOT / "Commando.sng").read_bytes()


@needs_corpus
def test_two_calls_a_frame_and_gts2_are_left_alone():
    blob, _lines = _preset(CHICKEN, call_pitch=False)
    sid = load_sid(str(CHICKEN))
    det = detect(sid, lambda _m: None)
    assert cp.pitch_by_call(blob, sid, det, 2) == blob
    assert _preset(CHICKEN, call_pitch=False, fmt="gts2") \
        == _preset(CHICKEN, call_pitch=True, fmt="gts2")


# --- the song ----------------------------------------------------------------

def _rows(path):
    """([voice][frame] -> frequency, [voice] -> frames of attacks)."""
    voices = fidelity.run_siddump(path, SECONDS, 0, fidelity.SIDDUMP)
    out = []
    for v in voices:
        freq = dict(v.freq_events)
        line, now = [], 0
        for frame in range(SECONDS * 50 - 50):
            now = freq.get(frame, now)
            line.append(now)
        out.append(line)
    return out, [set(v.attack_frames) for v in voices]


@pytest.fixture(scope="module")
def traces(tmp_path_factory):
    out = {}
    out["orig"], out["attacks"] = _rows(CHICKEN)
    for on in (False, True):
        blob, lines = _preset(CHICKEN, call_pitch=on)
        song, _n = fidelity.legalise_restarts(blob)
        packed = fidelity.pack_sid(song, tmp_path_factory.mktemp("cp"),
                                   fidelity.GT2RELOC, 1, original=CHICKEN)
        out[on], _attacks = _rows(packed)
        out["log", on] = lines
    return out


def _far(traces, on, voice, first, last):
    """The frames over 50 cents from the original's pitch, but for the call
    before an attack: the packed player spends it on the note's init."""
    return [f for f in range(first, last)
            if f + 1 not in traces["attacks"][voice]
            for a, b in ((traces["orig"][voice][f],
                          traces[on][voice][f + LAG]),)
            if (abs(1200 * math.log2(b / a)) > 50 if a and b else a != b)]


@needs_corpus
def test_the_falls_and_the_swings_stand_where_the_players_do(traces):
    off, on = ([len(_far(traces, k, v, 1600, LOOP)) for v in range(3)]
               for k in (False, True))
    assert all(n <= 1 for n in on), on
    assert all(n > 500 for n in off), off       # what it repairs
    assert any("Pitch by calls" in m and "440 stored-wave fall(s)" in m
               for m in traces["log", True])


@needs_corpus
def test_the_second_pass_opens_at_the_players_index(traces):
    """Voice 0 swings there; the player resets no index at its loop."""
    window = LOOP + 50, LOOP + 1300
    assert not any(_far(traces, True, v, *window) for v in range(3))
    assert len(_far(traces, False, 0, *window)) > 300


@needs_corpus
def test_a_play_with_the_chord_off_is_not_a_chord(traces):
    assert not _far(traces, True, 1, BARE, LOOP - 50)
    assert len(_far(traces, False, 1, BARE, LOOP - 50)) > 250

"""The per-tick pitch of a player behind an entered gate
(`convert(gate_swing=, gate_slide=)`, h2g.goatwriter.gate_ticks).

Ninja's `$C806` runs its voices on 3 calls of 4, so a row is four frames and
three ticks. Read on the packed trace beside the original's, over the end of
the 6144-frame loop too.
"""
import json
import math
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

import fidelity  # noqa: E402
import presets  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g import vibrato_phase as vp  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import gate_ticks as gk  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402

NINJA = CORPUS / "Ninja.sid"
COMMANDO = ROOT / "Commando.sid"
SECONDS = 180
LAG = 6                                 # frames ours starts behind
LOOP = 6144                             # frames of a pass
MULTIPLIER = 1

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")


# --- the clock ---------------------------------------------------------------

@needs_corpus
def test_a_speed_counter_with_an_immediate_reload_is_read():
    """`$C83B LDX #$02 / DEC $CC46 / BPL / LDA #$02 / STA $CC46`."""
    clock = vp._entry_clock(load_sid(str(NINJA)), 0)
    assert (clock.frames, clock.skip) == (3, 3)
    grid = vp.entry_grid(clock, MULTIPLIER)
    assert [grid.at(j) for j in range(7)] == [0, 1, 3, 4, 5, 7, 8]


# --- the programs ------------------------------------------------------------

def test_a_programs_waveform_changes_are_read_and_a_moving_one_is_not():
    wave = [(0x41, 0), (0x11, 0x80), (3, 0x80), (0x41, 0x80), (0xFF, 0),
            (0x41, 0), (0x81, 12), (0xFF, 0), (0x41, 0), (0xFF, 9)]
    assert gk.wave_changes(wave, 1, 40) == {1: 0x41, 2: 0x11, 7: 0x41}
    assert gk.wave_changes(wave, 6, 40) is None
    assert gk.wave_changes(wave, 9, 40) is None


@pytest.mark.parametrize("calls", [1, 16, 17, 40])
def test_a_wait_lasts_its_calls(calls):
    rows = gk._gk_hold(calls)
    assert sum(left + 1 for left, _right in rows) == calls
    assert all(right == 0x80 for _left, right in rows)


# --- gates -------------------------------------------------------------------

def _preset(path, **over):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    lines = []
    opts = {**fidelity._preset_opts(doc, path.name), **over}
    return bytes(convert(str(path), log=lines.append, **opts)), lines


@pytest.mark.parametrize("key", ["gate_swing", "gate_slide"])
def test_the_options_are_per_song(key):
    assert key in presets.EXCLUDED_FROM_ALWAYS
    assert key in presets.CARRIED_PER_SONG
    assert key not in presets.FIDELITY_TOGGLES
    assert key not in presets.FIXED


def test_another_player_keeps_its_bytes():
    assert convert(str(COMMANDO), log=lambda _m: None, gate_swing=True,
                   gate_slide=True) == (ROOT / "Commando.sng").read_bytes()


@needs_corpus
def test_a_row_of_nine_ticks_in_ten_calls_is_left_alone():
    """Game_Killer has the gate and the triangle, and nothing here fits it."""
    path = CORPUS / "Game_Killer.sid"
    assert _preset(path, gate_swing=False, gate_slide=False)[0] \
        == _preset(path, gate_swing=True, gate_slide=True)[0]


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
    out["orig"], out["attacks"] = _rows(NINJA)
    for on in (False, True):
        blob, out["log", on] = _preset(NINJA, gate_swing=on, gate_slide=on)
        song, _n = fidelity.legalise_restarts(blob)
        packed = fidelity.pack_sid(song, tmp_path_factory.mktemp("gk"),
                                   fidelity.GT2RELOC, MULTIPLIER,
                                   original=NINJA)
        out[on], _attacks = _rows(packed)
    return out


def _far(traces, on, voice, first, last, cents):
    """The frames further than `cents` from the original's pitch, but for the
    call before an attack: the packed player spends it on the note's init."""
    return [f for f in range(first, last)
            if f + 1 not in traces["attacks"][voice]
            for a, b in ((traces["orig"][voice][f],
                          traces[on][voice][f + LAG]),)
            if (abs(1200 * math.log2(b / a)) > cents if a and b else a != b)]


@needs_corpus
@needs_siddump
def test_the_keys_name_what_they_laid(traces):
    assert any("99 swinging and 32 sliding note(s)" in m
               for m in traces["log", True])
    assert not any("Gate ticks" in m for m in traces["log", False])


@needs_corpus
@needs_siddump
@pytest.mark.parametrize("first,last", [(50, LOOP), (LOOP, 8900)])
def test_the_swing_stands_where_the_players_does(traces, first, last):
    """In the first pass of the loop and in the second: the counter's 4608
    ticks a pass are whole folds, so it re-enters where it began."""
    off, on = (len(_far(traces, k, 0, first, last, 5)) for k in (False, True))
    assert on <= 2, on
    assert off > 1500, off                      # what it repairs


@needs_corpus
@needs_siddump
def test_the_slides_stand_where_the_players_do(traces):
    off, on = (len(_far(traces, k, 1, 50, 8900, 5)) for k in (False, True))
    assert on <= 2, on
    assert off > 150, off

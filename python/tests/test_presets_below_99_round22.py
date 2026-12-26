"""Per-song keys adopted in round 22 (measured at 37c4675, v0.5.707).

`pulse_phase_passes` on four songs (aud-gap-5-title-tunes). The original's
pulse accumulator steps only while its record sounds, so each loop pass of
the orderlist starts the sweep further round the triangle; the anchored plan
replayed pass 1's phases every pass. The option writes the orderlist out one
lap per pass with that pass's own CMD_SETPULSEPTR phases. Forced A/B
(`C:/t/aud-gap-5-title-tunes/ab_forced12.md`): 5_Title_Tunes aud .9516 ->
.9750 (replay floor .9767), Last_V8 .9356 -> .9396, Last_V8_C128_version
.9321 -> .9363, Gerry_the_Germ .9317 -> .9345; no printed column falls.
Not adopted: Human_Race, Gremlins and Mozart (pulse or pattern table full:
the extra laps cost a record its phase entries), Ninja and Crazy_Comets
(inside noise).

Pins the shipped keys and that each one moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["5_Title_Tunes", "Last_V8", "Last_V8_C128_version",
           "Gerry_the_Germ"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_pulse_phase_passes(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("pulse_phase_passes") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    # pulse_carry_stair (five-title-tunes-later-loop-passes) replaces the plan of entries this test pins.
    opts.pop("pulse_carry_stair", None)
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, pulse_phase_passes=False)

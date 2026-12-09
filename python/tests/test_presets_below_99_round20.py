"""Per-song keys adopted in round 20 (measured at 9432838 / v0.5.706).

`pulse_tie_hold` on five songs. The original's bounds-engine voice fetches a
note and leaves by a JMP past the effects block that steps the pulse width, so
its width holds one frame on every tie row. The option plans that hold in
Goattracker's pulse table (`tests/test_pulse_hold_on_fetch.py`). Forced A/B on
the 20 files it moves (`C:/t/pulse-tie-hold-707/ab_forced.md`): a pulse column
moves toward the original on each adopted song (Sanxion pphase .944 -> 1.000,
Thanatos pspan .979 -> .985, Lightforce pspan .990 -> .992, Saboteur_II
pspan .998 -> .999, Food_Feud pspan 1.014 -> 1.013), aud is within its noise
floor, and no printed column falls by more than a point. Refused: Nemesis
(pphase 1.00 -> .83), Sigma_Seven (vib, bend, travel, slides and pspan fall),
W_A_R_Preview (aud -.0028 for a pspan gain), and every file whose pulse
columns do not move.

Pins the shipped keys and that each one moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["Saboteur_II", "Lightforce", "Sanxion", "Thanatos", "Food_Feud"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_pulse_tie_hold(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("pulse_tie_hold") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, pulse_tie_hold=False)

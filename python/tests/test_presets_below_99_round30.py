"""Per-song keys adopted in round 30 (measured at d61b0ad, landed after v0.5.716).

`tie_pulse_restart` on International_Karate (aud-gap-international-karate),
user-adopted trade 2026-12-14. A tie's pulse width restarts from the
instrument's start on the original; a clone per tie reseeds it. A/B
(`C:/t/aud-gap-international-karate/finding.md`): aud .9227 -> .9277, loud
.9723 -> .9753, pspan 1.099 -> 1.074, poff .912 -> .937; bend 1.054 -> 1.137,
travel 1.004 -> 1.038, slides 5219 -> 5538 (accepted trade).

Pins the shipped key and that it moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["International_Karate"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_tie_pulse_restart(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("tie_pulse_restart") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, tie_pulse_restart=False)

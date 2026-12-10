"""Per-song keys adopted in round 25 (measured at 3bae543, v0.5.711).

`aligned_firstwave` on W_A_R_Preview and Flash_Gordon (aud-gap-w-a-r-preview).
The shipped conversion opens every note on firstwave $09 (test + gate) for one
play call; at -S4 that is a 5 ms test-bit pulse the original lacks. The option
writes the first waveform gate and test clear. Forced A/B (`C:/t/land-b37/ab.md`):
W_A_R_Preview aud .9464 -> .9567, Flash_Gordon aud +.0040, loud +.0011; no other
printed column moves. Not adopted: Lion_Heart (hold 100 -> 92%), Thanatos (gate
-.25), Rasputin (-.0019), the -S1 files (the one-call pulse is 20 ms there).

Pins the shipped keys and that each one moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["W_A_R_Preview", "Flash_Gordon"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_aligned_firstwave(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("aligned_firstwave") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, aligned_firstwave=False)

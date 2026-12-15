"""Per-song keys adopted in round 31 (measured at fe0acca, v0.5.718).

`pulse_lo_phase` on three songs (aud-gap-master-of-magic). The player keeps
an effect-$08 record's pulse low byte in the record itself
(`LDA rec,Y / ADC / STA rec,Y / STA $D402,Y`) and the note fetch only copies
it, so a note opens wherever the sweep had got to; ours reseeded every note
(`goatwriter.lo_phase`). A/B (`C:/t/land-b40/ab.md`): Master_of_Magic aud
.9442 -> .9513, poff 91 -> 93%; Gerry_the_Germ aud .9345 -> .9406, pspan
.95 -> 1.00; Zoids aud .9423 -> .9431, poff 91 -> 95%; no printed column
falls beyond noise.

Pins the shipped keys and that each one moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["Master_of_Magic", "Gerry_the_Germ", "Zoids"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_pulse_lo_phase(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("pulse_lo_phase") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, pulse_lo_phase=False)

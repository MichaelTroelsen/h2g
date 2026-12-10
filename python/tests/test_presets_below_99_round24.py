"""Per-song keys adopted in round 24 (measured at 9a88d76 + the v0.5.710 batch, v0.5.711).

`filter_strike_lag` on four songs (aud-gap-saboteur-ii). The player's
`STA $D417` sits in the effects section a note's fetch call jumps over, so a
filter record's resonance/routing byte reaches the chip a frame after the
strike; ours wrote it on the strike call
(`goatwriter.filters._strike_lag_head`). Forced A/B
(`C:/t/land-b36/ab.md`): Saboteur_II aud .9432 -> .9534, band 88 -> 100%,
res/route 88 -> 100%, cfrm 86 -> 91%, cut 1.05 -> 1.08 (accepted trade);
Sanxion, Food_Feud and Knucklebusters gain band/res/route/cfrm with aud up
and no printed column falling.

Pins the shipped keys and that each one moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["Saboteur_II", "Sanxion", "Food_Feud", "Knucklebusters"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_filter_strike_lag(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("filter_strike_lag") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, filter_strike_lag=False)

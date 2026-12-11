"""Per-song keys adopted in round 27 (measured at 046009d, v0.5.713).

`sfx_drum_bandpass` on Trans-Atlantic_Balloon_Challenge (aud-gap-trans-atlantic-balloon).
Refused at v0.5.710 because the exact block's accumulator cycle (80 rows) did
not fit the 58 rows left, so the old spread loop stepped -12 a call where the
player steps -8. `goatwriter.filters._sfx_bandpass_prefix_block` lays the exact
hits that fit, then a relative loop with the player's own step. Forced A/B
(`C:/t/aud-gap-trans-atlantic-balloon/ab.md`): aud .9446 -> .9568, loud
.9681 -> .9857, cfrm .867 -> .994, cut .81 -> 1.00, band .848 -> .998, bnote
0 -> .999, no printed column falls. Nineteen (already shipping the key) moves
too: aud .9359 -> .9392, cut .44 -> .78.

Pins the shipped key and that it moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["Trans-Atlantic_Balloon_Challenge"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_sfx_drum_bandpass(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("sfx_drum_bandpass") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, sfx_drum_bandpass=False)

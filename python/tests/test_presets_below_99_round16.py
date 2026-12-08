"""Per-song keys adopted from the below-99% sweep (round 16, measured at 945e2d3).

* `pulse_phase` on Game_Killer, Pacific_Coast and Phantoms_of_the_Asteroid
  (Flash_Gordon measured the same, .81 -> 1.00, but held back: it re-shapes
  three pinned Flash_Gordon entry-split tests): forced A/B (`C:/t/below-99-pulse-corpus-mechanism/ab10.md`)
  pphase .79/.83/.67 -> 1.00/1.00/.93, Game_Killer poff 84 -> 87%,
  Phantoms depth .78 -> .84; no printed column falls. Flash_Gordon was
  adopted in v0.5.705 once the three pins were shown to be renumberings
  (its pulse phase copies settle one free-note split themselves).
* `vibrato_phase` on Pygmies_Revenge, which the digi reading in
  `vibrato_phase.note_phases` now covers: tiefr 41 -> 60%, cents 89 -> 95%,
  aud +.0027; no printed column falls.

Pins the shipped keys and that each one moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = {
    "Game_Killer.sid": "pulse_phase",
    "Flash_Gordon.sid": "pulse_phase",
    "Pacific_Coast.sid": "pulse_phase",
    "Phantoms_of_the_Asteroid.sid": "pulse_phase",
    "Pygmies_Revenge.sid": "vibrato_phase",
}


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name,key", sorted(ADOPTED.items()))
def test_song_carries_the_key(name, key):
    entry = _doc()["songs"][name]
    assert entry.get(key) is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name)
    opts.update(override)
    return convert(str(CORPUS / name), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name,key", sorted(ADOPTED.items()))
def test_the_key_moves_the_converted_song(name, key):
    assert _bytes(name) != _bytes(name, **{key: False})

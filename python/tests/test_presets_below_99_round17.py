"""Per-song keys adopted from the below-99% sweep (round 17, measured at ec0e6f6).

* `first_rows` on Star_Paws: the first row was one frame short, so every
  later attack read one frame early (onset offset -1 on 887/1116 notes of
  voices 1-2). Forced A/B -t 180 --presets --sound (`C:/t/verify-sp/ab.txt`):
  otime 19 -> 80%, wave 77 -> 93%, gate 65 -> 80%, tiefr 66 -> 83%,
  ctrl 69 -> 85%; aud .9395 -> .9400, loud .9814 -> .9816; no printed
  column falls. The 2026-11-12 'Star_Paws stays off' decision rested on an
  aud/loud fall that no longer reproduces after v0.5.686.

Pins the shipped key and that it moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = {
    "Star_Paws.sid": "first_rows",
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
    opts["regrid_phase"] = False      # pins the route without the looping-voice schedule (test_regrid_phase_park.py)
    opts.update(override)
    return convert(str(CORPUS / name), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name,key", sorted(ADOPTED.items()))
def test_the_key_moves_the_converted_song(name, key):
    assert _bytes(name) != _bytes(name, **{key: False})

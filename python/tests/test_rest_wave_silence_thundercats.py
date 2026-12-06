"""Per-song key adopted on the user's decision (2026-12-06, measured at 945e2d3).

* `rest_wave_silence` on Thundercats: forced A/B
  (`C:/t/below-99-filter-corpus-mechanism/arm_Thundercats_rws.json`)
  ctrl .868 -> .983, hold .909 -> 1.000, holdn .955 -> 1.000,
  adsr .979 -> .988, aud flat; tie_ratio .986 -> .975 falls, which is
  why the clean bar refused it and the user adopted it.

Pins the shipped key and that it moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = {"Thundercats.sid": "rest_wave_silence"}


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

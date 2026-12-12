"""Per-song keys adopted in round 28 (measured at 6236031, v0.5.714).

`sfx_bandpass_share` on Nineteen (filter-running-cutoff-under-hat-nineteen).
Nineteen has two distinct sfx-drum filter programs on the prefix path (the
step -4 hat, instr 1/30, and the step -3 record, instr 5). Unshared, the hat
took every row the later records leave and the step -3 record fell to the
spread loop, which writes the note's start cutoff ($40) the player never
writes and steps -5/-4 where the player steps -3. Shared, the prefix budget is
split evenly between the distinct programs (`filters._prefix_share_pool`).
A/B on main (`C:/t/land-b37/ab.md`): aud .9391 -> .9421, cut .78 -> 1.01,
cfrm 87% -> 97%, no printed column falls. Corpus byte-hash moves only Nineteen.

Pins the shipped key and that it moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["Nineteen"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_sfx_bandpass_share(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("sfx_bandpass_share") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, sfx_bandpass_share=False)

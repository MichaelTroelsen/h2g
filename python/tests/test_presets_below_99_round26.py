"""Per-song keys adopted in round 26 (measured at d61b0ad, v0.5.712).

`gate_off_firstwave_instruments` (1..62) plus `prev_class_firstwave` on Nineteen
(aud-gap-nineteen). The shipped conversion spent each note's init call on the
$09 test-bit firstwave: the gate opened a frame before the original's attack
and the gate-off run before a note was 2 frames against the original's 3.
Forced A/B (`C:/t/aud-gap-nineteen/ab.md`): aud .9291 -> .9360, gate 86 -> 99%,
hold 21 -> 86%, wave 91 -> 96%; accepted trade (user, 2026-12-10): holdnf
93 -> 86% (one instrument of 14), ctrl 71 -> 70%. Corpus byte-hash moves
Nineteen only.

Pins the shipped keys and that they move the converted bytes.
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
def test_song_carries_gate_off_firstwave(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("gate_off_firstwave_instruments") == list(range(1, 63)), entry
    assert entry.get("prev_class_firstwave") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, gate_off_firstwave_instruments=(),
                                  prev_class_firstwave=False)

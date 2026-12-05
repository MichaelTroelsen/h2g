"""Per-song `row_hard_restart` adopted for Knucklebusters.

The original gates off 6 frames before a note where ours gated off 2 (238 gaps,
952 charged frames of the page's gate column). `row_hard_restart` lengthens the
conversion's lead to the whole row. Measured at v0.5.697, `-t 180`, every subtune
and page (`C:/t/hard-restart-presets-dragons-lair-and-knucklebusters`):
Knucklebusters_1 gate .8955 -> .9683 (ringing 953 -> 256); no printed column falls
on any of the three subtunes; the other two pages move bytes and no column.

Dragons_Lair_Part_II's `max_hard_restart` + `hard_restart_frames 3` (gate .52 -> .82
on its default subtune) is NOT adopted: its subtune 8 (paired to original s9) falls
gate .5812 -> .5689.

Pins the shipped key and that it reaches the stored gatetimers.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

KNUCKLE = "Knucklebusters.sid"


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


def test_knucklebusters_carries_row_hard_restart():
    entry = _doc()["songs"][KNUCKLE]
    assert entry.get("row_hard_restart") is True, entry


def _gatetimers(name, **override):
    import fidelity as F
    import songview
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name)
    opts.update(override)
    sng = convert(str(CORPUS / name), log=lambda m: None, **opts)
    return [i.gatetimer & 0x3F for i in songview.parse_sng(sng).instruments]


@needs_corpus
def test_knucklebusters_row_lever_lengthens_the_stored_gate_off():
    """With the preset as shipped the stored lead is longer than with the key off."""
    on = _gatetimers(KNUCKLE)
    off = _gatetimers(KNUCKLE, row_hard_restart=False)
    assert on != off
    assert max(on) > max(off), (on, off)

"""Per-song keys adopted in round 29 (measured at 471cec4, v0.5.715).

`pre_note_hr` on Go_Go_Dash and Lion_Heart (pre-note-hard-restart-event),
user-adopted trade 2026-12-12. The player loads a per-voice countdown with
note frames - 2 (`SBC #$02`, notes of >= 7 frames, `CMP #$07`) and at zero
writes a constant AD/SR pair, so the pair lands 2 frames before every attack
(100% of pair writes in the original's trace). Goattracker welds its hard
restart to the gate-off, so `goatwriter.pre_note_hr` points the rest row
before each such note at a shared wavetable program writing the pair. A/B on
main (`C:/t/land-b38b/ab.md`): Go_Go_Dash aud .9337 -> .9352, adsr 82 -> 91%
(slides, travel, vib fall: a command row costs a running vibrato one step);
Lion_Heart aud .9375 -> .9403, adsr 92 -> 94% (tail 100 -> 85%).

Pins the shipped key and that it moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["Go_Go_Dash", "Lion_Heart"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_pre_note_hr(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("pre_note_hr") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, pre_note_hr=False)

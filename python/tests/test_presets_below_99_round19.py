"""Per-song keys adopted in round 19 (measured at 9f96d6f).

`prev_class_firstwave` on 14 songs. Found on I_Ball (aud-i-ball-whole-tune-
deficit): 583 voice-1 frames, nearly all on the frame before an original
gate-on, read noise $80 in the original (the previous note's program wave)
and triangle $10 in ours (the next record's gate-off firstwave). Forced A/B
against v0.5.704 (`C:/t/aud-i-ball-whole-tune-deficit/ab_pcf_all.md`): wave
rises on every adopted song (I_Ball .958 -> .990, Mega_Apocalypse +.020) and
the noise-frame count moves toward the original's (I_Ball 5563 -> 6170,
original 6173); no printed column falls. IK_plus is left off: its noise count
moves away from the original's (5400 -> 5672, original 4982).

Pins the shipped keys and that each one moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["I_Ball", "Ninja", "Lightforce", "Mega_Apocalypse", "Star_Paws",
           "Deep_Strike", "Pandora", "Food_Feud",
           "Trans-Atlantic_Balloon_Challenge", "ACE_II", "Saboteur_II",
           "Devils_Galop", "Wiz", "Sanxion"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_prev_class_firstwave(name):
    entry = _doc()["songs"][name + ".sid"]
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
    assert _bytes(name) != _bytes(name, prev_class_firstwave=False)


# `regrid_phase` on Nineteen (aud-nineteen-wave-gate-deficit): its rows are 6
# calls plus one every 20 rows, and the phase clones put the extra call where
# step_durations says the player takes it. Forced A/B at 9f96d6f: wave .771 ->
# .912, otime .572 -> .966, gate .821 -> .858, aud .9174 -> .9291; adsr .976 ->
# .974 is the one printed fall, the Goattracker fetch frame now exact in time
# (adsr_nf .993 -> .998).
def test_nineteen_carries_regrid_phase():
    assert _doc()["songs"]["Nineteen.sid"].get("regrid_phase") is True


@needs_corpus
def test_regrid_phase_moves_nineteen():
    assert _bytes("Nineteen") != _bytes("Nineteen", regrid_phase=False)

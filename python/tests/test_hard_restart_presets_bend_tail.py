"""Kentilla, Bump_Set_Spike and Commando carry the hard-restart lever
(`max_hard_restart` + `hard_restart_frames: 3`) in presets.json.

Why they carry it: the lever moves the gate-off edge 1-2 frames earlier and
nothing else. Measured at v0.5.697 on every subtune whose `bend` falls
(Kentilla 0, Bump_Set_Spike 0 and 1, Commando 1), ours' freq and AD/SR frames
are identical with and without it; the `bend` column falls only because
`fidelity._bend_tail` files the frames the lever moves as release tail, which
the original's own bends there already were (task
hard-restart-bend-fall-real-or-tail-rule). The gate and adsr_nf columns rise.
`tune_by_fidelity` accepts the point on Kentilla and Bump_Set_Spike; on
Commando it scores subtune 0, where the lever moves no scored column (it
acts on subtune 1), so the search never saw it and the entry has to carry it.

The keys are per-song decisions `presets.py` carries forward without
`--fidelity`; this pins that they are present and that they move bytes, so a
regeneration that dropped them cannot pass.
"""
import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fidelity as F                                  # noqa: E402
from corpus import CORPUS, needs_corpus               # noqa: E402

REPO = Path(__file__).resolve().parents[2]
PRESETS = REPO / "presets.json"
SONGS = ("Kentilla.sid", "Bump_Set_Spike.sid", "Commando.sid")
FRAMES = 3


def _missing(doc: dict) -> list[str]:
    """What is absent from `doc`'s entries for the three songs."""
    out = []
    for name in SONGS:
        e = (doc.get("songs") or {}).get(name)
        if e is None:
            out.append(f"{name}: no entry")
            continue
        if e.get("max_hard_restart") is not True:
            out.append(f"{name}: max_hard_restart")
        if e.get("hard_restart_frames") != FRAMES:
            out.append(f"{name}: hard_restart_frames != {FRAMES}")
    return out


def _doc() -> dict:
    return json.loads(PRESETS.read_text(encoding="utf-8"))


def _without(doc: dict) -> dict:
    d = copy.deepcopy(doc)
    for name in SONGS:
        d["songs"][name].pop("max_hard_restart", None)
        d["songs"][name].pop("hard_restart_frames", None)
    return d


def test_the_three_songs_carry_the_lever():
    assert _missing(_doc()) == []


def test_the_check_fails_with_the_keys_removed():
    """The check can fire: stripping the keys must be reported for every song,
    and one dropped key must be reported alone."""
    armed = _doc()
    for name in SONGS:
        armed["songs"][name].update(max_hard_restart=True,
                                    hard_restart_frames=FRAMES)
    assert _missing(armed) == []
    assert len(_missing(_without(armed))) >= len(SONGS)
    d = copy.deepcopy(armed)
    d["songs"]["Kentilla.sid"].pop("hard_restart_frames")
    assert _missing(d) == [f"Kentilla.sid: hard_restart_frames != {FRAMES}"]


def test_the_lever_reaches_convert_options():
    """`_preset_opts` turns the keys into the options `convert` is called with
    (the int must not arrive as bool)."""
    doc = _doc()
    for name in SONGS:
        o = F._preset_opts(doc, name)
        assert o["hard_restart_frames"] == FRAMES and o["max_hard_restart"] is True
        o0 = F._preset_opts(_without(doc), name)
        assert not o0["hard_restart_frames"] and not o0.get("max_hard_restart")


@needs_corpus
@pytest.mark.parametrize("name", SONGS)
def test_the_lever_moves_the_converted_bytes(name):
    from h2g.convert import convert
    doc = _doc()
    sid = str(CORPUS / name)
    with_ = convert(sid, log=lambda m: None, **F._preset_opts(doc, name))
    without = convert(sid, log=lambda m: None, **F._preset_opts(_without(doc), name))
    assert with_ != without, f"{name}: the lever is inert, the entry carries nothing"

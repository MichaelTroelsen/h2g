"""Per-song keys adopted in round 21 (measured at 37c4675, v0.5.707).

`release_row` with `hard_restart_frames` 3 on Lion_Heart (aud-gap-lion-heart):
the player clears the gate on a note's last original tick and hard-restarts
3 frames before the next note on 637 / 494 / 317 notes of voices 0 / 1 / 2;
ours closed it 2 frames early on about 65% of notes. Forced A/B
(`C:/t/aud-gap-lion-heart/ab_rr.md`): gate .888 -> .939, nrun 67% -> 100%,
holdn .980 -> .989, aud .9369 -> .9375; no printed column falls beyond .01.

Pins the shipped keys and that they move the converted bytes.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


def test_lion_heart_carries_release_row_and_three_hard_restart_frames():
    entry = _doc()["songs"]["Lion_Heart.sid"]
    assert entry.get("release_row") is True, entry
    assert entry.get("hard_restart_frames") == 3, entry


def _bytes(**override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), "Lion_Heart.sid")
    opts.update(override)
    return convert(str(CORPUS / "Lion_Heart.sid"), log=lambda m: None, **opts)


@needs_corpus
def test_release_row_moves_lion_heart():
    assert _bytes() != _bytes(release_row=False)


@needs_corpus
def test_three_hard_restart_frames_move_lion_heart():
    import inspect
    from h2g.convert import convert
    default = inspect.signature(convert).parameters["hard_restart_frames"].default
    assert default != 3
    assert _bytes() != _bytes(hard_restart_frames=default)

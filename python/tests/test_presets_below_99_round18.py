"""Per-song keys adopted from the below-99% sweep (round 18, measured at 7a16cdd).

* `pulse_phase` on Last_V8 and Last_V8_C128_version: forced A/B
  (`C:/t/below-99-last-v8/pp_ab.md`) pphase .42 -> .96 on both, poff
  86 -> 95%, aud +.007/+.004; printed bend 1.44 -> 1.55 (head/tail
  reclassification, same total travel) and cents 94 -> 93% (user, 2026-12-07).
* `gate_off_firstwave_instruments` 1..62 on Mega_Apocalypse
  (`C:/t/below-99-mega-apocalypse/r2/abGs.txt`): wave 90 -> 97%, gate
  81 -> 99%, hold 10 -> 90%; printed cents 96 -> 95% and ring 1.42 -> 1.56
  (user, 2026-12-07).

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
    "Last_V8.sid": ("pulse_phase", True),
    "Last_V8_C128_version.sid": ("pulse_phase", True),
    "Mega_Apocalypse.sid": ("gate_off_firstwave_instruments", list(range(1, 63))),
}
OFF = {"pulse_phase": False, "gate_off_firstwave_instruments": ()}


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", sorted(ADOPTED))
def test_song_carries_the_key(name):
    key, value = ADOPTED[name]
    entry = _doc()["songs"][name]
    assert entry.get(key) == value, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name)
    opts.update(override)
    return convert(str(CORPUS / name), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", sorted(ADOPTED))
def test_the_key_moves_the_converted_song(name):
    key, _ = ADOPTED[name]
    assert _bytes(name) != _bytes(name, **{key: OFF[key]})

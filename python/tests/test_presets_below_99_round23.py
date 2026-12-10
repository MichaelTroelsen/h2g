"""Per-song keys adopted in round 23 (measured at 9a88d76, v0.5.709).

`sfx_drum_bandpass` on Pandora (aud-gap-pandora). With the exact block
(`goatwriter.filters._sfx_bandpass_exact_block`) the sfx drum's one-frame
band-pass on `$D418` and `$D416` = $60 are written frame for frame. Forced
A/B (`C:/t/land-b35/ab_forced.md`): Pandora aud .9381 -> .9484, cut .50 ->
1.01, cfrm 85 -> 95%, band 88 -> 98%, bnote 0 -> 99%, loud 97 -> 98%.
Not adopted: I_Ball (cutoff_frame .827 -> .671, cut 1.03 -> .92) and
Trans-Atlantic_Balloon_Challenge (cutoff_frame .867 -> .661); both gain band
and bnote but the cutoff-frame column falls.

Pins the shipped keys and that each one moves the converted bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"

ADOPTED = ["Pandora"]


def _doc():
    return json.loads(PRESETS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ADOPTED)
def test_song_carries_sfx_drum_bandpass(name):
    entry = _doc()["songs"][name + ".sid"]
    assert entry.get("sfx_drum_bandpass") is True, entry


def _bytes(name, **override):
    import fidelity as F
    from h2g.convert import convert
    opts = F._preset_opts(_doc(), name + ".sid")
    opts.update(override)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


@needs_corpus
@pytest.mark.parametrize("name", ADOPTED)
def test_the_key_moves_the_converted_song(name):
    assert _bytes(name) != _bytes(name, sfx_drum_bandpass=False)

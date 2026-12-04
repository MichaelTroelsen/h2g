"""Bangkok_Knights ships `vibrato_phase` (v0.5.697).

Every one of Bangkok_Knights' 78 age-gated vibrating notes lies past 180 s
(frames 13574..15686, 271-314 s), so the default `-t 180` window cannot show the
pass at all (aud -0.0005 there, no register change). Under `--loop-window` (one
pass of the song's own loop, 385 s) it was barred while voice 0 played the
garbage a lone-ENDPATT tail slice left from 278.9 s: the phased clones made ~685
voice-0 frames countable that sat ~900 cents below the original, and
`pitch_cents` fell .897 -> .877. v0.5.696 removed that garbage
(`patterns._slice_pattern`, `test_slice_no_lone_end_tail`), and the same pair
then reads (`--loop-window`, `-t 180 --presets --sound`, historical, v0.5.696):
bend .73 -> 1.10, travel .76 -> 1.02, slides 783 -> 1163 (orig 688), depth .90 ->
1.03, pitch_cents .984 -> .990, tie agreement .829 -> .837; aud, loud, retrig,
gate, wave, adsr, melody, tie_ratio_audible unchanged or up. The corpus byte-hash
under the shipped presets moves this file only.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
BANGKOK = CORPUS / "Bangkok_Knights.sid"


def _shipped():
    doc = json.load(open(REPO_ROOT / "presets.json"))
    return fidelity._preset_opts(doc, BANGKOK.name)


def _convert(opts, pass_fn=None):
    real = convert_module.phase_classic_vibrato
    if pass_fn is not None:
        convert_module.phase_classic_vibrato = pass_fn
    try:
        return convert_module.convert(str(BANGKOK), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real


def _seam():
    """`(blob, sid, det, multiplier, phased blob)` as the pass receives them."""
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        out = real(blob, sid, det, multiplier, log)
        caught.append((bytes(blob), sid, det, multiplier, out))
        return out

    _convert(_shipped(), spy)
    return caught[0]


def test_the_preset_ships_it():
    doc = json.load(open(REPO_ROOT / "presets.json"))
    assert doc["songs"]["Bangkok_Knights.sid"].get("vibrato_phase") is True


@needs_corpus
def test_the_pass_reads_every_vibrating_note_and_all_lie_past_180_s():
    blob, sid, det, m, _out = _seam()
    assert m == 1
    notes = vp.note_phases(blob, sid, det, slides=True)
    assert len(notes) == 78
    assert vp.first_active(sid, det) == vp.FIRST_ACTIVE      # the age-gated dialect
    assert min(n["frame"] for n in notes) >= 180 * 50        # nothing to read at -t 180
    assert max(n["frame"] for n in notes) < 385 * 50         # all inside the loop window


@needs_corpus
def test_the_pass_rewrites_the_song_with_one_more_instrument():
    blob, _sid, _det, _m, out = _seam()
    count = lambda b: b[vp._layout(b)[0]]
    assert (count(blob), count(out)) == (15, 16)
    assert out != blob


@needs_corpus
def test_the_shipped_bytes_are_the_phased_ones():
    shipped = _convert(_shipped())
    off = _convert(dict(_shipped(), vibrato_phase=False))
    assert shipped != off
    # the pass is the whole difference: with it short-circuited the two agree
    identity = lambda blob, sid, det, m, log=None: blob
    assert _convert(_shipped(), identity) == off

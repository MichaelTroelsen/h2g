"""W_A_R_Preview ships `aligned_firstwave`: no test-bit pulse before every note.

Every instrument the shipped conversion writes starts a note with firstwave
`$09` (test bit + gate): one play call per note, one `-S4` call is 5 ms, in
which the oscillator is held at zero and the noise register reset. The
original writes the record's waveform straight onto the note's first frame, so
that pulse is ours alone. It cannot be seen in any register column (siddump
samples the last call of a frame), which is why the preset search never read
it; the rendered sound can: -t 180 --sound under presets, the shipped entry ->
`"aligned_firstwave": true`, aud .9464 -> .9567 and loud .9843 -> .9867 with
sync, ctrl, wave, gate, melody, pitch, tie, travel, bend, depth, pul, onset and
adsr all unmoved to the printed digit. A forced A/B over the 27 other
multispeed files that carry no firstwave option is in the task's finding.

`aligned_firstwave` writes the record's own waveform with the gate and test bits
CLEAR as firstwave and takes one call off the gatetimer (`$88` -> `$87`); this
file pins both halves, and pins that the SHIPPED entry (or the entry under test,
`H2G_PRESETS_UNDER_TEST`) turns it on for this song.

Own file, per the optimistic-merge rule: it reads no shared fixture.
"""
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from corpus import CORPUS, needs_corpus  # noqa: E402

TESTBIT, GATEBIT = 0x08, 0x01
NAME = "W_A_R_Preview.sid"


def _presets() -> dict:
    root = pathlib.Path(__file__).resolve().parents[2]
    path = os.environ.get("H2G_PRESETS_UNDER_TEST") or str(root / "presets.json")
    return json.load(open(path))


def _instruments(**override):
    import fidelity
    import songview
    from h2g.convert import convert

    opts = dict(fidelity._preset_opts(_presets(), NAME))
    # The records counted here are the writer's own: `vibrato_phase` clones
    # them per phase class.
    opts["vibrato_phase"] = False
    opts.update(override)
    song = songview.parse_sng(
        convert(str(CORPUS / NAME), log=lambda m: None, **opts))
    return song.instruments


@needs_corpus
def test_the_option_writes_a_gate_clear_firstwave_and_trims_the_gatetimer():
    base = _instruments(aligned_firstwave=False)
    aligned = _instruments(aligned_firstwave=True)
    assert len(base) == len(aligned) == 8
    # without it every instrument opens its note on the test-bit pulse
    assert {i.firstwave for i in base} == {0x09}
    assert {i.gatetimer for i in base} == {0x88}
    # with it neither the test bit nor the gate is set on the init call, and
    # the gate stays off for the span it was off for
    for i in aligned:
        assert not i.firstwave & (TESTBIT | GATEBIT), hex(i.firstwave)
        assert i.firstwave != 0, "a record with no waveform select keeps $09"
    assert {i.gatetimer for i in aligned} == {0x87}


@needs_corpus
def test_the_entry_in_presets_turns_it_on_for_w_a_r_preview():
    """Fails on a presets.json without `"aligned_firstwave": true` for this
    song (the tree before the adoption); `H2G_PRESETS_UNDER_TEST` points the
    test at another presets file."""
    doc = _presets()
    entry = doc["songs"][NAME]
    assert entry.get("aligned_firstwave") is True, entry
    for i in _instruments():
        assert not i.firstwave & (TESTBIT | GATEBIT), hex(i.firstwave)

"""The duration-gated counter model on Thanatos (first fetch call 3).

Thanatos' play routine fetches its first row on call 3, so calls 1 and 2 are
updates that step the voices' counters where the record they hold has a vibrato
byte. The new-song call stores record 4 into all three voices
(`Detection.init_instrument`, `vibrato_phase._start_instrument`); record 4 has
no vibrato byte, so no counter steps before the first fetch. The array's image
(`initial_instruments` 0, 2, 3: vibrato bytes `$12`, none, `$2B`) would step
voices 0 and 2 twice, a half period out on voice 0: 1551 of the 4714 traced
direction signs agreed on the image (voice 0's record: 0 of 2053), 4714 of 4714
on the store (siddump of the original, `fidelity.run_siddump(..., calls=1)`,
v0.5.688; C:/t/thanatos-duration-gate-first-fetch-call-3). `EARLY_VERIFIED`
names Thanatos on that match.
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
THANATOS = CORPUS / "Thanatos.sid"
SECONDS = 120

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")


def sign(x):
    return (x > 0) - (x < 0)


@pytest.fixture(scope="module")
def seam():
    """`(blob, sid, det)` as `phase_classic_vibrato` receives them, Thanatos
    converted with its shipped options and `vibrato_phase` forced on."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, THANATOS.name)
    opts["vibrato_phase"] = True
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(THANATOS), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    return caught[0]


def _steps(note):
    offs = note["offsets"]
    return [sign(offs[j] - offs[j - 1]) for j in range(2, note["life"])]


@needs_corpus
def test_thanatos_is_read_and_its_first_fetch_is_call_three(seam):
    blob, sid, det = seam
    assert "Thanatos" in vp.EARLY_VERIFIED
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE
    assert vp.fetch_frames(vp._clock_cells(sid, 0), 2) == [3, 6]
    assert det.initial_instruments == (0, 2, 3) and det.init_instrument == 4
    assert [vp._start_instrument(det, v) for v in range(3)] == [4, 4, 4]
    assert [vp._record_byte(sid, det, vp._start_instrument(det, v))
            for v in range(3)] == [0, 0, 0]


@needs_corpus
def test_the_first_two_notes_follow_the_trace(seam):
    """Voice 0's first two vibrating notes (record 1, byte `$12`, fetched on
    frames 3 and 18) move `--++--++--++-` and `++--++--++--+` in siddump of the
    original."""
    blob, sid, det = seam
    notes = vp.note_phases(blob, sid, det)
    assert len(notes) == 253
    assert notes[0]["frame"] == 3 and notes[1]["frame"] == 18
    assert _steps(notes[0]) == [-1, -1, 1, 1, -1, -1, 1, 1, -1, -1, 1, 1, -1]
    assert _steps(notes[1]) == [1, 1, -1, -1, 1, 1, -1, -1, 1, 1, -1, -1, 1]


@needs_corpus
def test_the_image_reading_is_half_a_period_out(seam, monkeypatch):
    """The reading the store replaces: the image's bytes step voice 0's
    counter twice on calls 1 and 2."""
    blob, sid, det = seam
    monkeypatch.setattr(vp, "_start_instrument",
                        lambda d, v: d.initial_instruments[v])
    notes = vp.note_phases(blob, sid, det)
    assert _steps(notes[0]) == [1, 1, -1, -1, 1, 1, -1, -1, 1, 1, -1, -1, 1]


@needs_corpus
@needs_siddump
def test_the_counter_model_agrees_with_the_trace_on_every_step(seam):
    """Direction sign of every step of every vibrating note against siddump of
    the original: 4714 of 4714."""
    blob, sid, det = seam
    orig = fidelity.run_siddump(THANATOS, SECONDS, 0, calls=1)
    n_fr = SECONDS * 50
    fo = [fidelity.register_timeline(v.freq_events, n_fr + 40) for v in orig]
    total = ok = 0
    for nt in vp.note_phases(blob, sid, det):
        v, f0, offs = nt["place"][0], nt["frame"], nt["offsets"]
        if f0 + nt["life"] + 2 >= n_fr:
            continue
        for j in range(2, nt["life"]):
            if j in offs and j - 1 in offs:
                total += 1
                ok += (sign(offs[j] - offs[j - 1])
                       == sign(fo[v][f0 + j] - fo[v][f0 + j - 1]))
    assert total == 4714 and ok == total

"""The duration-gated update's LENGTH gate in `vibrato_phase.note_phases`
(Deep_Strike `$C253 LDA $C4A3,X / AND #$1F / CMP #$03 / BCC $C27C`; Zoolook
`$4263` is the same shape).

The gate skips the multiply that writes the swing (`$C4CD`) when the row's
stored length (`wait`, rows - 1) is under the operand, so a row of 1 or 2 rows
keeps the base pitch its fetch wrote and shows NO swing, while the counter
behind it goes on stepping. The model had stepped it into a swing there:
9 of Deep_Strike's 6163 traced direction steps disagreed (four notes: voice 0
at frames 3555 and 3558, voice 1 at 5067 and 5073, siddump of the original,
`fidelity.run_siddump(..., 120, 0, calls=1)`, v0.5.687), and every other note
of its 768 agreed -- the four short ones were the only rows under the gate.
`EARLY_VERIFIED` names Deep_Strike on that trace match.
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
DEEP_STRIKE = CORPUS / "Deep_Strike.sid"
SECONDS = 120

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")


def sign(x):
    return (x > 0) - (x < 0)


@pytest.fixture(scope="module")
def seam():
    """`(blob, sid, det)` as `phase_classic_vibrato` receives them, Deep_Strike
    converted with its shipped options and `vibrato_phase` forced on."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, DEEP_STRIKE.name)
    opts["vibrato_phase"] = True
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(DEEP_STRIKE), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    return caught[0]


@needs_corpus
def test_deep_strike_is_read_and_its_gate_is_three(seam):
    blob, sid, det = seam
    assert "Deep Strike" in vp.EARLY_VERIFIED
    assert det.vibrato_gate.form == "duration" and det.vibrato_gate.gate == 3
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE
    assert vp._min_wait(sid, det) == 3


@needs_corpus
def test_notes_under_the_length_gate_are_not_vibrating_notes(seam, monkeypatch):
    blob, sid, det = seam
    notes = vp.note_phases(blob, sid, det)
    assert len(notes) == 764
    assert min(n["rows"] for n in notes) - 1 >= 3
    # with the gate short-circuited the four short rows come back: two of
    # one row and two of two rows, the only notes the gate shuts
    monkeypatch.setattr(vp, "_min_wait", lambda s, d: None)
    every = vp.note_phases(blob, sid, det)
    assert len(every) == 768
    kept = {n["place"] for n in notes}
    shut = sorted(n["rows"] for n in every if n["place"] not in kept)
    assert shut == [1, 1, 2, 2]


@needs_corpus
@needs_siddump
def test_the_counter_model_agrees_with_the_trace_on_every_step(seam, monkeypatch):
    """Direction sign of every step of every vibrating note against siddump of
    the original: 6154 of 6154 with the gate, 6154 of 6163 without (the four
    short notes' nine steps, where the original's pitch does not move)."""
    blob, sid, det = seam
    orig = fidelity.run_siddump(DEEP_STRIKE, SECONDS, 0, calls=1)
    n_fr = SECONDS * 50
    fo = [fidelity.register_timeline(v.freq_events, n_fr + 40) for v in orig]

    def agreement():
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
        return ok, total

    ok, total = agreement()
    assert total > 6000 and ok == total
    monkeypatch.setattr(vp, "_min_wait", lambda s, d: None)
    ok, total = agreement()
    assert total - ok == 9

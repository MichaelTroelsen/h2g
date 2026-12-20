"""A phased note's chain starts on the call its OWN second pattern row falls on
(h2g.vibrato_phase, `OWN_ROW_CLOCK`; Nemesis_the_Warlock, -S1).

Opened as nemesis-vibrato-phase-frame4-dip: with `vibrato_phase` forced on, 2 of
40 `$0B09` notes read `-32 -368 -384 -400` on frames 1-4 where the original reads
frame 4 = 0 or +-25..39. The song's re-grid (`regrid_phase`) gives some rows an
extra call, so the second pattern row of those notes falls on call 4, not 3, and
the chain (a copy of the record's own last slide, `$F2` on `$07`, then the
re-base) started a call after the base clone had already run that slide: it ran
twice. The row clock is our own (`our_row_starts`, gplay.c's tick counter), and a
note whose row is a call longer takes the later row of the same chain.
"""
import json
import pathlib
import sys

import pytest

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.goatwriter.constants import CMD_SETTEMPO            # noqa: E402

NAME = "Nemesis_the_Warlock.sid"


def _blob(patterns):
    """(blob, pats) for patterns given as lists of (command, data) rows."""
    blob = bytearray()
    pats = []
    for rows in patterns:
        pats.append((len(blob), len(rows)))
        for cmd, data in rows:
            blob += bytes([0x60, 1, cmd, data])
    return bytes(blob), pats


def test_a_tempo_pair_lengthens_one_row_of_every_voice():
    """Tempo is global: voice 0's pair on rows 2-3 (5 calls, then 4) lengthens
    row 2 of the voices that carry no command, to the call."""
    blob, pats = _blob([
        [(0, 0), (0, 0), (CMD_SETTEMPO, 5), (CMD_SETTEMPO, 4), (0, 0), (0, 0)],
        [(0, 0)] * 6,
    ])
    starts = vp.our_row_starts(blob, [bytes([0]), bytes([1]), bytes([1])],
                               pats, 4)
    assert starts == [[0, 4, 8, 13, 17, 21, 25]] * 3


def test_a_funk_tempo_is_not_read():
    blob, pats = _blob([[(CMD_SETTEMPO, 1), (0, 0)]])
    assert vp.our_row_starts(blob, [bytes([0])] * 3, pats, 4) is None


def _frame4_offsets(tmp_path):
    import fidelity
    from h2g.convert import convert
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text())
    doc["songs"][NAME]["vibrato_phase"] = True
    sng = convert(str(CORPUS / NAME), lambda m: None,
                  **fidelity._preset_opts(doc, NAME))
    sng, _ = fidelity.legalise_restarts(bytes(sng))
    packed = fidelity.pack_sid(sng, tmp_path, fidelity.GT2RELOC, 1)
    assert packed is not None
    trace = fidelity.run_siddump(packed, 60, 0, fidelity.SIDDUMP, calls=1)
    nf = 60 * 50
    out = []
    for v in trace:
        fq = fidelity.register_timeline(v.freq_events, nf)
        ad = fidelity.register_timeline(v.adsr_events, nf)
        atk = sorted(v.attack_frames)
        for j, f0 in enumerate(atk):
            end = atk[j + 1] if j + 1 < len(atk) else nf
            if ad[min(f0 + 1, nf - 1)] != 0x0B09 or end - f0 < 5:
                continue
            out.append((f0, [fq[f0 + k] - fq[f0] for k in range(1, 5)]))
    return out


needs_siddump = pytest.mark.skipif(not pathlib.Path(
    __import__("fidelity").SIDDUMP).exists(), reason="no siddump")


@needs_corpus
@needs_siddump
def test_no_0b09_note_dips_on_frame_4(tmp_path):
    notes = _frame4_offsets(tmp_path)
    assert len(notes) >= 30, len(notes)
    # frames 1-3 are the slides; frame 4 is the re-base, or the swing's step
    for f0, got in notes:
        assert got[:3] == [-32, -368, -384], (f0, got)
        assert got[3] == 0 or 25 <= abs(got[3]) <= 39, (f0, got)


@needs_corpus
@needs_siddump
def test_the_dip_returns_with_one_row_clock_for_every_note(tmp_path,
                                                           monkeypatch):
    """The pin: with `OWN_ROW_CLOCK` off the notes whose first row is a call
    longer run the record's last slide twice."""
    monkeypatch.setattr(vp, "OWN_ROW_CLOCK", False)
    notes = _frame4_offsets(tmp_path)
    assert [f0 for f0, got in notes if got[3] == -400], notes


@needs_corpus
def test_the_lengthened_rows_are_the_ones_read():
    import fidelity
    from h2g import convert as hc
    seen = {}

    def spy(blob, sid, det, multiplier, log=None):
        seen.update(blob=bytes(blob), sid=sid, det=det)
        return blob

    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text())
    doc["songs"][NAME]["vibrato_phase"] = True
    real = hc.phase_classic_vibrato
    hc.phase_classic_vibrato = spy
    try:
        hc.convert(str(CORPUS / NAME), lambda m: None,
                   **fidelity._preset_opts(doc, NAME))
    finally:
        hc.phase_classic_vibrato = real
    notes = vp.note_phases(seen["blob"], seen["sid"], seen["det"], slides=True)
    row0 = {n["place"]: n["row0"] for n in notes if n["record"] == 12}
    assert {row0[(2, 1, 0, 32)], row0[(2, 2, 0, 2)]} == {5}
    assert {row0[(2, 1, 0, r)] for r in (0, 16, 48, 64, 80)} == {4}

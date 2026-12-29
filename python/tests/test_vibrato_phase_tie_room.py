"""The rows Saboteur_II's tie chains want (`vibrato_phase.FIT_PROGRAMS`).

With `TIE_RUNS` alone 7 of the 21 ties to a note's own pitch that stay inside
their pattern said no chain: three of their classes found the wavetable full,
and a run says all its chains or none. The song's programs said in the fewest
rows make the room. One thing had to be left as written for that to change no
register: a tie reloads the instrument's vibrato delay and does not restart its
wavetable (gplay.c:352-354), so the delay `fit_programs` adds for the note rows
it leaves out starts a tied note's vibrato two calls late.
"""
import json
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as cv                                # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402

SABOTEUR = CORPUS / "Saboteur_II.sid"
M = 3

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")
needs_gt2reloc = pytest.mark.skipif(
    not pathlib.Path(fidelity.GT2RELOC).exists(),
    reason="no gt2reloc on this machine")


def _build(**switches):
    """`(ties the kept build says a chain on, the phase pass's arguments)`
    under the shipped presets."""
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    given, said = [], []
    phase, lay = cv.phase_classic_vibrato, cv.lay_tie_chains

    def phased(blob, sid, det, multiplier, log=None):
        given[:] = blob, sid, det
        return phase(blob, sid, det, multiplier, log)

    def laid(blob, marks, log=None):
        said[:] = [sum(map(len, marks.values()))]
        return lay(blob, marks, log)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cv, "phase_classic_vibrato", phased)
        mp.setattr(cv, "lay_tie_chains", laid)
        for switch, value in switches.items():
            mp.setattr(vp, switch, value)
        cv.convert(str(SABOTEUR), log=lambda _line: None,
                   **fidelity._preset_opts(doc, SABOTEUR.name))
    return (said[0] if said else 0), given


@needs_corpus
def test_every_tie_inside_its_pattern_says_its_chain():
    assert _build()[0] == 21
    assert _build(FIT_PROGRAMS=False)[0] == 14


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_the_fitted_programs_play_the_same_registers(tmp_path):
    """One play call a traced frame: the song as the phase pass is handed it,
    and with its programs fitted. The first tie that showed the late vibrato
    is at call 4517."""
    blob, sid, det = _build()[1]
    fitted = vp._fitted(blob, sid, det, M, keep_tied=True)
    table = lambda b: vp._read_tables(b, *vp._layout(b)[1:3])[0]
    assert len(table(fitted)) < len(table(blob)) - 60
    traces = []
    for n, song in enumerate((blob, fitted)):
        song, _moved = fidelity.legalise_restarts(bytes(song))
        out = tmp_path / str(n)
        out.mkdir()
        packed = fidelity.pack_sid(song, out, fidelity.GT2RELOC, M,
                                   original=SABOTEUR)
        traces.append(fidelity.run_siddump(packed, 140, 0,
                                           exe=fidelity.SIDDUMP))
    for before, after in zip(traces[0], traces[1]):
        for events in ("freq_events", "wf_events", "pulse_events",
                       "adsr_events"):
            assert (fidelity.register_timeline(getattr(before, events), 7000)
                    == fidelity.register_timeline(getattr(after, events),
                                                  7000)), events

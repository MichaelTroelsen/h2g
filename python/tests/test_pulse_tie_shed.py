"""`pulse_tie_hold` sheds the ties of the records the pulse table cannot hold.

**The defect.** `pulse_tie_hold` plans a phase entry after every bit-7 tie.
The phases are extra entries in a 255-row table, and the first version of the
guard dropped the WHOLE plan the moment any record lost its entries: on
Flash_Gordon forced under the preset, 7 of 9 phase-tracked records fit and the
two that did not (instruments 7 and 8, which ask 145 and 232 rows for 15 and
23 phases) cancelled the ties of instruments 1, 2, 5, 6 and 10, which fit with
rows to spare. Voice 2's bit-7 tie rows of instrument 2 and 10 are where the
original's pulse width and ours part (910 of the 1155 voice-2 pw frames more
than $100 off, aud-gap-flash-gordon).

**The fix.** The guard sheds the TIES (`collect_pulse_phases(tie_skip=...)`) of
the record that lost its entries, lays the table again, and repeats; where the
casualty is a record the plan has no phases for (its ordinary sweep lost its
movement), the ties of the record carrying the most phases go. A record's own
note phases are never shed, and where the repeat finds nothing to shed the
walk falls back exactly as before.

Flash_Gordon under forced `pulse_tie_hold`, -t 180 --presets --sound, 7e988ed:
CMD_SETPULSEPTR rows 7 -> 111, aud .9466 -> .9505, loud .9858 -> .9881, every
other column unchanged, pul 37397 -> 37262 against the original's 37125.
"""
import json
import sys
from pathlib import Path

import pytest

PYTHON_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

from h2g import patterns as P                                    # noqa: E402
from h2g.convert import convert                                  # noqa: E402
from h2g.goatwriter import PulseBoundsSim                        # noqa: E402

CORPUS = Path(r"C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
needs_corpus = pytest.mark.skipif(not CORPUS.exists(),
                                  reason="Hubbard_Rob corpus not present")

REST = P.GT_REST
NOTE = P.GT_FIRSTNOTE + 24
INSTR = 2
OTHER = 3


def _walk(tie_skip):
    rows = ([(NOTE, INSTR, 0, 0)] + [(REST, 0, 0, 0)] * 3
            + [(NOTE + 2, INSTR, P.CMD_TONEPORTA, 0)] + [(REST, 0, 0, 0)] * 3)
    flat = []
    for note, instr, cmd, data in rows:
        flat += [note, instr, cmd, data]
    flat += [P.GT_END_PATTERN, 0, 0, 0]
    tracks = [[0, P.GT_ORDER_RESTART, 0], [P.GT_ORDER_RESTART, 0],
              [P.GT_ORDER_RESTART, 0]]
    sims = {INSTR: PulseBoundsSim(0x100, 0x20, 0x0, 0xF),
            OTHER: PulseBoundsSim(0x100, 0x20, 0x0, 0xF)}
    return P.collect_pulse_phases(
        [flat], tracks, [6], sims, free_rows={0: frozenset({4})},
        calls_per_frame=3, tie_hold=P.PULSE_TIE_HOLD_ROWS, notes=False,
        tie_skip=tie_skip)


def test_tie_skip_leaves_the_ties_of_that_instrument_unplanned():
    assert _walk(frozenset()) is not None
    assert _walk(frozenset({INSTR})) is None
    # a record that is not the tied one changes nothing
    assert _walk(frozenset({OTHER})) == _walk(frozenset())


def _opts(name):
    import fidelity
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text(
        encoding="utf-8"))
    return fidelity._preset_opts(doc, name)


@needs_corpus
def test_flash_gordon_keeps_the_ties_of_the_records_that_fit():
    logs: list = []
    convert(str(CORPUS / "Flash_Gordon.sid"), log=logs.append,
            **dict(_opts("Flash_Gordon.sid"), pulse_tie_hold=True))
    shed = [m for m in logs if "their ties are not planned" in m]
    assert any("instrument 7, 8;" in m for m in shed), shed
    assert not any("not planned" in m and "without costing" in m
                   for m in logs), logs
    assert not any("LOSE THEIR PHASE ENTRIES" in m for m in logs), logs
    rows = [m for m in logs if "CMD_SETPULSEPTR on" in m]
    assert rows and "on 111 note row(s)" in rows[0], rows


@needs_corpus
def test_a_file_the_table_holds_without_a_shed_is_not_shed():
    logs: list = []
    convert(str(CORPUS / "Sanxion.sid"), log=logs.append,
            **dict(_opts("Sanxion.sid"), pulse_tie_hold=True))
    assert not any("their ties are not planned" in m for m in logs), logs

"""A program `fit_programs` sent into another's last rows is still a program.

`held_stair.merge_tails` writes two programs' shared last rows once, so one of
them ends in a jump forward instead of its own stop. Two readers took any such
jump for a loop. The phase pass gave the record no class at all, and the exact
speed pass wrote no `CMD_VIBRATO` on its notes, so Food_Feud's notes of
instrument 13 kept the instrument's own vibrato under the rows' `CMD_SETTEMPO`:
with its programs fitted before the phase pass `bend` read .86 against the
unfitted .90, and 1.00 with both readers following the jump.
"""
import json
import pathlib
import re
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
from h2g.goatwriter.pre_note_hr import program_calls         # noqa: E402

FOOD_FEUD = CORPUS / "Food_Feud.sid"


def test_a_jump_into_another_programs_tail_is_counted_through():
    # rows 1-2 jump to rows 4-5, the last rows of the second program
    wtbl = [(0x11, 0x00), (0x02, 0x80), (0xFF, 4),
            (0x01, 0x80), (0x11, 0x00), (0xFF, 0)]
    assert program_calls(wtbl, 1) == 1 + 3 + 2 + 1
    assert program_calls(wtbl, 4) == 3


def test_a_jump_back_is_still_a_loop():
    assert program_calls([(0x41, 0x00), (0xFF, 1)], 1) is None
    # forward into a program that loops
    assert program_calls([(0x41, 0), (0xFF, 3), (0x21, 0), (0xFF, 3)],
                         1) is None


def _said(fit):
    """`(notes started in phase, rows given an exact speed)` of the kept build
    under the shipped presets."""
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    phase, exact = cv.phase_classic_vibrato, cv.exact_speeds_after
    phased, rows = [], []

    def phase_said(blob, sid, det, multiplier, log=None):
        lines = []
        out = phase(blob, sid, det, multiplier, lines.append)
        phased[:] = lines
        return out

    def exact_said(blob, sid, det, facts, instruments, log=None):
        lines = []
        out = exact(blob, sid, det, facts, instruments, lines.append)
        rows[:] = lines
        return out

    names = set(vp.FIT_PROGRAMS_VERIFIED) - {"Food Feud"}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cv, "phase_classic_vibrato", phase_said)
        mp.setattr(cv, "exact_speeds_after", exact_said)
        mp.setattr(vp, "FIT_PROGRAMS_VERIFIED",
                   frozenset(names | ({"Food Feud"} if fit else set())))
        cv.convert(str(FOOD_FEUD), log=lambda _line: None,
                   **fidelity._preset_opts(doc, FOOD_FEUD.name))

    def first(pattern, lines):
        return next(int(m.group(1)) for line in lines
                    if (m := re.search(pattern, line)))

    return (first(r"(\d+) of \d+ vibrating", phased),
            first(r"CMD_VIBRATO on (\d+) row", rows))


@needs_corpus
def test_fitted_food_feud_phases_and_speeds_the_records_with_shared_tails():
    assert _said(False) == (226, 557)
    # 372 and 28 while a shared tail read as a loop
    assert _said(True) == (421, 78)

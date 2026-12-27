"""`regrid_passes_first`: the re-grid's passes, written before `vibrato_phase`.

Task `pandora-regrid-passes-before-vibrato-phase`. The original's vibrato
counter runs free, so a note of the loop's second pass starts at another phase
than the same note of the first. Written last, `regrid_phase_passes` copies the
first pass's phased patterns and replays its phases. Written before
`vibrato_phase`, every pass's notes get their own. Pandora's voice 0 loops at
about 158 s, so the trace runs to 200 s.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Pandora.sid"
SECONDS = 200
LAG = 6                             # our trace behind the original's, frames
FIRST_PASS = (100, 7900)            # voice 0's first pass of its loop
SECOND_PASS = (7940, SECONDS * 50 - 20)

needs_tools = pytest.mark.skipif(
    not (pathlib.Path(fidelity.SIDDUMP).exists()
         and pathlib.Path(fidelity.GT2RELOC).exists()),
    reason="needs siddump (tools/siddump-rt) and gt2reloc")


def _convert(**force):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, NAME)
    opts.update(force)
    logs = []
    sng = bytes(convert(str(CORPUS / NAME), log=logs.append, **opts))
    return sng, [str(x) for x in logs], doc


def _v0_pitch(sid, calls=1):
    voice = fidelity.run_siddump(sid, SECONDS, 0, calls=calls)[0]
    return fidelity.register_timeline(voice.freq_events, SECONDS * 50)


def _near(orig, ours, window):
    """Frames of `window` where our voice 0 is within 8 cents of theirs."""
    lo, hi = window
    return sum(1 for f in range(lo, hi)
               if orig[f] and ours[f + LAG]
               and abs(ours[f + LAG] / orig[f] - 1) < 0.00463)


@pytest.fixture(scope="module")
def traced(tmp_path_factory):
    """`{option: voice 0's frequency per frame}` and the original's."""
    out = {"orig": _v0_pitch(CORPUS / NAME)}
    for first in (False, True):
        sng, _, doc = _convert(regrid_phase_passes=True, vibrato_phase=True,
                               regrid_passes_first=first)
        work = tmp_path_factory.mktemp(f"first{int(first)}")
        mult = fidelity._preset_multiplier(doc, NAME)
        packed = fidelity.pack_sid(fidelity.legalise_restarts(sng)[0], work,
                                   fidelity.GT2RELOC, mult,
                                   original=CORPUS / NAME)
        out[first] = _v0_pitch(packed, calls=mult)
    return out


@needs_corpus
@needs_tools
def test_the_second_pass_starts_in_the_originals_phases(traced):
    off = _near(traced["orig"], traced[False], SECOND_PASS)
    on = _near(traced["orig"], traced[True], SECOND_PASS)
    # Measured 2026-12-27 over frames 7940-10000: 1460 frames -> 1868.
    assert on > off * 1.2, (off, on)


@needs_corpus
@needs_tools
def test_the_first_pass_sounds_as_it_did(traced):
    assert (_near(traced["orig"], traced[True], FIRST_PASS)
            == _near(traced["orig"], traced[False], FIRST_PASS))


@needs_corpus
def test_inert_without_the_passes():
    off = _convert(regrid_phase_passes=False, regrid_passes_first=False)[0]
    on = _convert(regrid_phase_passes=False, regrid_passes_first=True)[0]
    assert on == off


@needs_corpus
def test_every_pass_is_phased():
    def phased(first):
        logs = _convert(regrid_phase_passes=True, vibrato_phase=True,
                        regrid_passes_first=first)[1]
        line = next(x for x in logs if "vibrating note(s) (" in x)
        return int(line.split(": ", 1)[1].split()[2])

    # The notes `vibrato_phase` counts: one pass of the loop, or all of them.
    assert phased(True) > 3 * phased(False)

"""The duration-gated vibrato phase on Lightforce (-S2) and W_A_R_Preview (-S4).

Three things stood between the pass and these two songs, none of them a
constant (C:/t/vibrato-phase-lightforce-w-a-r-preview):

* Lightforce's writer leaves wavetable room for two classes (6 of 234
  vibrating notes); its duplicate programs, written once, leave room for 20
  (150 notes).
* W_A_R_Preview's counter read was declined by a clear loop that loads its
  index from a cell (`LDX $0D21`, the voice count 2), taken for a clear that
  may reach up to `$80` bytes on.
* `drum_alt_sweep`'s room probe counted the phase classes' rows, declined the
  sweep, and W_A_R_Preview's drum lost its `$F2` slide.
"""
import json
import pathlib
import re
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import detect, sidfile, unison_vibrato as uv        # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
CELLS = {"Lightforce.sid": (0xF0B0, 0xF0B6),
         "W_A_R_Preview.sid": (0x0CFD, 0x0D37)}
# Lightforce ships `pitch_tie_phase` since v0.5.755, which writes its orderlist
# out for two laps and so doubles the notes; the counts below are of one lap.
ONE_LAP = {"pitch_tie_phase": False}
PHASED = {"Lightforce.sid": (150, 234), "W_A_R_Preview.sid": (23, 48)}

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).is_file(),
    reason="siddump is not built (python/tools/siddump-rt)")


def _read(name):
    sid = sidfile.load_sid(str(CORPUS / name))
    return sid, detect.detect(sid, lambda *a: None)


def _convert(name, **extra):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name)
    opts.update(extra)
    lines = []
    out = convert_module.convert(str(CORPUS / name), log=lines.append, **opts)
    return out, lines


def _counts(lines):
    for line in lines:
        m = re.match(r"Phased vibrato\.+: (\d+) of (\d+) vibrating", line)
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


@needs_corpus
@pytest.mark.parametrize("name", sorted(PHASED))
def test_the_notes_are_phased(name):
    out, lines = _convert(name, vibrato_phase=True, **ONE_LAP)
    assert _counts(lines) == PHASED[name], lines
    assert out != _convert(name, vibrato_phase=False, **ONE_LAP)[0]


@needs_corpus
def test_the_laps_lightforce_ships_phase_no_smaller_share():
    _out, lines = _convert("Lightforce.sid")
    phased, notes = _counts(lines)
    assert (phased, notes) == (308, 452), lines
    one, all_one = PHASED["Lightforce.sid"]
    assert phased / notes >= one / all_one


@needs_corpus
@pytest.mark.parametrize("name", sorted(PHASED))
def test_without_the_verified_name_the_bytes_are_kept(monkeypatch, name):
    sid, _det = _read(name)
    monkeypatch.setattr(vp, "EARLY_VERIFIED",
                        vp.EARLY_VERIFIED - {sid.name})
    out, lines = _convert(name, vibrato_phase=True)
    assert _counts(lines) is None, lines
    assert out == _convert(name, vibrato_phase=False)[0]


@needs_corpus
def test_lightforce_needs_its_duplicate_programs_shared(monkeypatch):
    monkeypatch.setattr(vp, "SHARE_EARLY_VERIFIED", frozenset())
    _out, lines = _convert("Lightforce.sid", vibrato_phase=True, **ONE_LAP)
    assert _counts(lines) == (6, 234), lines


@needs_corpus
def test_the_clear_loop_indexed_from_a_cell_is_read(monkeypatch):
    sid, det = _read("W_A_R_Preview.sid")
    assert uv.counter_cells(sid, det) is None
    assert vp._counter_cells(sid, det) == CELLS["W_A_R_Preview.sid"]
    # The cell holds the voice count; a count that reaches the counters is
    # still a clear of them.
    assert uv.counter_cells(sid, det, lambda addr: 2) == CELLS[
        "W_A_R_Preview.sid"]
    assert uv.counter_cells(sid, det, lambda addr: 0x30) is None
    monkeypatch.setattr(vp, "CELL_INDEX_VERIFIED", frozenset())
    assert vp._counter_cells(sid, det) is None


@needs_corpus
def test_the_phase_classes_do_not_decline_the_drum_sweep():
    _out, lines = _convert("W_A_R_Preview.sid", vibrato_phase=True)
    assert not [ln for ln in lines if ln.startswith("Drum alt sweep")
                and "declined" in ln], lines


@needs_corpus
@needs_siddump
@pytest.mark.parametrize("name", sorted(PHASED))
def test_the_models_counter_is_the_originals_on_every_frame(monkeypatch, name):
    seen = {}
    real = vp.note_phases

    def wrap(blob, sid, det, slides=False, trace=None, ties=False):
        seen["trace"] = {}
        return real(blob, sid, det, slides=slides, trace=seen["trace"],
                    ties=ties)

    monkeypatch.setattr(vp, "note_phases", wrap)
    _convert(name, vibrato_phase=True)
    ctr, dirc = CELLS[name]
    cells = [ctr, ctr + 1, ctr + 2, dirc, dirc + 1, dirc + 2]
    text = subprocess.run(
        [str(fidelity.SIDDUMP), str(CORPUS / name), "-a0", "-t180",
         "-w" + ",".join("%x" % c for c in cells)],
        capture_output=True, text=True, check=True).stdout
    rows = [[int(x, 16) for x in line.split("|")[-2].split()]
            for line in text.splitlines() if re.match(r"\|\s*\d+ \|", line)]
    after = seen["trace"]["after"]
    for v in range(3):
        compared = [f for f in after[v] if f < len(rows)]
        assert len(compared) > 8000
        bad = [f for f in compared
               if (rows[f][v], rows[f][3 + v]) != after[v][f]]
        assert bad == [], (v, len(bad), bad[:5])

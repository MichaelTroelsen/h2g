"""Tarzan's spelling of the duration-gated classic vibrato: the counter and the
bound in zero page (`$49,X`, `$4C,X`), the direction absolute (`$5500,X`).

`unison_vibrato.counter_cells` reads the all-absolute update alone, so
`h2g.vibrato_s1` left the song unphased;
`counter_cells_zero_page` is the fallback for this one spelling. The model it
feeds is pinned against the original's own cells (siddump-rt `-w`), frame by
frame over a lap (C:/t/tarzan-duration-gated-vibrato-from-zero-page-counters).
"""
import dataclasses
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
TARZAN = CORPUS / "Tarzan.sid"

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).is_file(),
    reason="siddump is not built (python/tools/siddump-rt)")


def _read(name="Tarzan.sid"):
    sid = sidfile.load_sid(str(CORPUS / name))
    return sid, detect.detect(sid, lambda *a: None)


def _patched(sid, at, new):
    data = bytearray(sid.data)
    data[at:at + len(new)] = new
    return dataclasses.replace(sid, data=bytes(data))


@needs_corpus
def test_the_zero_page_spelling_is_read_as_a_fallback():
    sid, det = _read()
    assert uv.counter_cells(sid, det) is None
    assert uv.counter_cells_zero_page(sid, det) == (0x49, 0x5500)
    assert vp._counter_cells(sid, det) == (0x49, 0x5500)
    # The all-absolute reading is not this one's to give.
    sid, det = _read("Sanxion.sid")
    assert uv.counter_cells_zero_page(sid, det) is None
    assert vp._counter_cells(sid, det) == (0xB000, 0xB006)


@needs_corpus
def test_another_cell_in_the_add_loop_or_another_writer_declines():
    sid, det = _read()
    add = sid.data.find(bytes([0xB4, 0x49, 0x88]))
    assert add > 0
    assert uv.counter_cells_zero_page(
        _patched(sid, add, bytes([0xB4, 0x4A])), det) is None
    # A `STA $4A` in the file image's last two bytes.
    assert uv.counter_cells_zero_page(
        _patched(sid, len(sid.data) - 2, bytes([0x85, 0x4A])), det) is None
    # A zero-page clear loop reaching the cells: LDX #$10 / STA $40,X / DEX /
    # BPL.
    assert uv.counter_cells_zero_page(
        _patched(sid, len(sid.data) - 7,
                 bytes([0xA2, 0x10, 0x95, 0x40, 0xCA, 0x10, 0xFB])),
        det) is None


def _convert(**extra):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Tarzan.sid")
    opts.update(extra)
    lines = []
    out = convert_module.convert(str(TARZAN), log=lines.append, **opts)
    return out, [ln for ln in lines if ln.startswith("Phased vibrato")]


@pytest.fixture(scope="module")
def keyed():
    return _convert(vibrato_phase=True)


@needs_corpus
def test_tarzan_is_phased_at_one_call_a_frame(keyed):
    out, lines = keyed
    assert len(lines) == 1 and "at one call a frame" in lines[0], lines
    taken, total = (int(w) for w in lines[0].split(":")[1].split()[:3:2])
    assert (taken, total) == (62, 62)
    assert out != _convert(vibrato_phase=False)[0]


@needs_corpus
def test_without_the_verified_name_tarzan_keeps_its_bytes(monkeypatch):
    monkeypatch.setattr(vp, "EARLY_ONE_CALL_VERIFIED",
                        frozenset({"Sanxion"}))
    out, lines = _convert(vibrato_phase=True)
    assert lines == []
    assert out == _convert(vibrato_phase=False)[0]


@needs_corpus
@needs_siddump
def test_the_models_counter_is_the_originals_on_every_frame(monkeypatch):
    seen = {}
    real = vp.note_phases

    def wrap(blob, sid, det, slides=False, trace=None, ties=False):
        seen["trace"], seen["sid"], seen["det"] = {}, sid, det
        return real(blob, sid, det, slides=slides, trace=seen["trace"],
                    ties=ties)

    monkeypatch.setattr(vp, "note_phases", wrap)
    _convert(vibrato_phase=True)
    ctr, dirc = vp._counter_cells(seen["sid"], seen["det"])
    cells = [ctr, ctr + 1, ctr + 2, dirc, dirc + 1, dirc + 2]
    text = subprocess.run(
        [str(fidelity.SIDDUMP), str(TARZAN), "-a0", "-t90", "-v1",
         "-w" + ",".join("%x" % c for c in cells)],
        capture_output=True, text=True, check=True).stdout
    rows = [[int(x, 16) for x in line.split("|")[-2].split()]
            for line in text.splitlines() if re.match(r"\|\s*\d+ \|", line)]
    after = seen["trace"]["after"]
    for v in range(3):
        assert len(after[v]) > 4000
        bad = [f for f, state in after[v].items()
               if (rows[f][v], rows[f][3 + v]) != state]
        assert bad == [], (v, len(bad), bad[:5])

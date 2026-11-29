"""The counter model's start state is what the player finds, not the image.

Trans-Atlantic_Balloon_Challenge loads at `$0809` and keeps its vibrato
counters at `$0800..$0802` / `$0806..$0808`, BELOW the image. `to_offset` of
such an address lands in the PSID header, so `note_phases` started voices 1
and 2 from header bytes, `(0, 9)` and `(20, 8)`, where the player has `(0, 0)`
on all three (RAM the file does not hold, cleared at power-on; siddump's `-w`
reads 0 on the first frame). The model then walked another triangle on 83 of
the 164 notes of the first 180 s (2635 of 3441 written steps agreed).
`vibrato_phase.start_state` reads an init write, else an in-image byte, else 0.

The oracle is the original's own counter cells, watched with siddump-rt's `-w`
at `-m1` (the same one `test_vibrato_phase_multisubtune.py` uses); v0.5.690 +
this change, historical (C:/t/trans-atlantic-vibrato-phase-start-state).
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
from h2g import unison_vibrato as uv                         # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
TRANS = CORPUS / "Trans-Atlantic_Balloon_Challenge.sid"
CHAIN = CORPUS / "Chain_Reaction.sid"

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")


def _seam(path):
    """`(blob, sid, det, multiplier)` as `phase_classic_vibrato` receives them,
    converted with the shipped options and `vibrato_phase` forced on."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, path.name)
    opts["vibrato_phase"] = True
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det, multiplier))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(path), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    return caught[0]


@pytest.fixture(scope="module")
def trans():
    return _seam(TRANS)


def _watch(path, seconds, addrs):
    """{frame: [value of each address]}: siddump-rt `-w` at `-m1`."""
    out = subprocess.run(
        [str(fidelity.SIDDUMP), str(path), "-a0", f"-t{seconds}",
         "-m1", "-w" + ",".join(f"{a:x}" for a in addrs)],
        capture_output=True, text=True).stdout
    rows = {}
    pat = re.compile(r"\|\s*(\d+)\s*\|.*\|\s*([0-9A-F]{2}(?: +[0-9A-F]{2})*)"
                     r"\s*\|\s*$")
    for line in out.splitlines():
        m = pat.match(line)
        if m:
            rows[int(m.group(1))] = [int(x, 16) for x in m.group(2).split()]
    return rows


def _image_start(sid, cells):
    """The old reading: every cell's byte at `to_offset`, header or not."""
    return [(sid.data[sid.to_offset(cells[0] + v)],
             sid.data[sid.to_offset(cells[1] + v)]) for v in range(3)]


def _counter_misses(sid, det, notes, seconds):
    """`(steps compared, notes compared, notes with a step whose counter the
    original does not hold)`, the original's counter cells watched."""
    cells = uv.counter_cells(sid, det)
    rows = _watch(TRANS, seconds, [cells[0] + v for v in range(3)])
    limit = min(seconds * 50, max(rows))
    steps, seen, bad = 0, 0, 0
    for nt in notes:
        v, f0 = nt["place"][0] % 3, nt["frame"]
        if f0 + nt["life"] + 2 >= limit:
            continue
        seen += 1
        wrong = False
        for j in range(nt["first"] + 1, nt["life"]):
            steps += 1
            if nt["offsets"][j] + (nt["bound"] >> 1) != rows[f0 + j][v]:
                wrong = True
        bad += wrong
    return steps, seen, bad


@needs_corpus
def test_the_cells_are_below_the_image_and_the_old_reading_was_header_bytes(
        trans):
    _blob, sid, det, _m = trans
    cells = uv.counter_cells(sid, det)
    assert cells == (0x800, 0x806) and sid.load_addr == 0x809
    assert _image_start(sid, cells) == [(0, 0), (0, 9), (20, 8)]
    assert vp.start_state(sid, cells, 0) == [(0, 0), (0, 0), (0, 0)]


@needs_corpus
def test_a_cell_the_image_holds_is_still_the_images_byte():
    """Chain_Reaction's cells are in the image and the init writes none."""
    blob, sid, det, _m = _seam(CHAIN)
    cells = uv.counter_cells(sid, det)
    assert vp.start_state(sid, cells, 0) == _image_start(sid, cells) \
        == [(1, 255), (0, 0), (0, 0)]


@needs_corpus
@needs_siddump
def test_the_model_holds_the_originals_counter_on_every_step(trans):
    """3441 of 3441 written steps over 180 s, all 164 notes of voices 1 and 2
    included (2635 of 3441 with the header bytes)."""
    blob, sid, det, _m = trans
    notes = vp.note_phases(blob, sid, det)
    steps, seen, bad = _counter_misses(sid, det, notes, 180)
    assert (steps, seen, bad) == (3441, 164, 0)


@needs_corpus
@needs_siddump
def test_with_the_header_bytes_as_the_start_83_notes_leave_the_originals(
        trans, monkeypatch):
    """The negative control: `start_state` short-circuited to the image."""
    blob, sid, det, _m = trans
    monkeypatch.setattr(vp, "start_state",
                        lambda sid_, cells, _sub: _image_start(sid_, cells))
    notes = vp.note_phases(blob, sid, det)
    steps, seen, bad = _counter_misses(sid, det, notes, 180)
    assert (steps, seen) == (3441, 164) and bad > 50

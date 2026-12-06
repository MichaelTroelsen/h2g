"""The classic vibrato counter read off Pygmies_Revenge's digi-dialect player.

`vibrato_phase.note_phases` returned no notes for Pygmies_Revenge, so a
`vibrato_phase` preset on it was inert. Four things stood in the way, each read
off the player (`$1012` play routine) and checked against siddump of the
original with the counter cells watched (`-w1003,1004,1005,1009,100a,100b`):

* the update at `$1247` is the all-absolute one `unison_vibrato.counter_cells`
  reads (counter `$1003+X`, direction `$1009+X`, bound `$1006+X`), but the
  digi dialect's `track_voices` is 4: the fourth voice is the sample channel,
  `$166F` is 2 and every loop over voices stops at three;
* the row clock is the classic two-gate one (`DEC $166E` outer, `DEC $166C`
  inner, `LDA $166E / BEQ`, `LDA $166C / CMP $166D`), but its cells are read
  off an init that runs `SEI`, `LDA $DD0D` (the interrupt acknowledge) and
  `CLI`, which the init interpreter declines (`_init_run`);
* a voice's first row may select instrument 0 (`$80 00`), which the blob
  cannot say (Goattracker's instrument 0 is "keep current"): voice 1 holds
  record 0, which has no vibrato byte, from call 2, where the new-song call
  left every voice on record 15 (byte `$22`) -- 16 steps of its counter the
  model took and the player did not;
* `$83 b d` puts vibrato byte `b` on the event after `d + 1` frames of the
  `$1684,X` countdown, which the blob does not carry either (`$1681,X` is
  zeroed at every fetch and read before the record's byte).

With all four, the model's counter and direction equal the traced cells on
every frame of the first lap, 14848 frames on each of the three voices (siddump
`-t300`, v0.5.698; historical, C:/t/pygmies-revenge-vibrato-clock-read-for-
vibrato-phase). The tests pin the pieces apart from the trace, then check the
walk against siddump where it is available.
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
from h2g import detect                                       # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PYGMIES = CORPUS / "Pygmies_Revenge.sid"
SECONDS = 120

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")

pytestmark = needs_corpus


@pytest.fixture(scope="module")
def sid_det():
    sid = load_sid(str(PYGMIES))
    return sid, detect.detect(sid, lambda *_: None)


@pytest.fixture(scope="module")
def seam():
    """`(blob, sid, det, notes)` as `phase_classic_vibrato` receives them,
    Pygmies_Revenge converted with its shipped options and `vibrato_phase`
    forced on."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, PYGMIES.name)
    opts["vibrato_phase"] = True
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(PYGMIES), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    blob, sid, det = caught[0]
    return blob, sid, det, vp.note_phases(blob, sid, det, slides=True)


def test_clock_is_read_off_the_init_with_interrupt_ops(sid_det):
    sid, _det = sid_det
    # outer 0, inner 0, three working calls a row, the outer gate skipping one
    # call in four (`$1840` -> the `LDA #skip` operand at `$107A`).
    assert vp._clock_cells(sid, 0) == (0, 0, 3, 3)


def test_digi_four_voice_player_reads_the_three_voice_update(sid_det):
    sid, det = sid_det
    assert det.pattern_dialect == "digi" and det.track_voices == 4
    assert vp._counter_cells(sid, det) == (0x1003, 0x1009)


def test_the_readings_are_off_with_the_flag_off(sid_det, monkeypatch):
    sid, det = sid_det
    monkeypatch.setattr(vp, "READ_DIGI", False)
    assert vp._clock_cells(sid, 0) is None
    assert vp._counter_cells(sid, det) is None


def test_original_rows_carry_instrument_zero_and_the_83_override(sid_det):
    sid, det = sid_det
    v1 = vp._digi_rows(sid, det, 1)
    v0 = vp._digi_rows(sid, det, 0)
    assert len(v0) == len(v1) == 3712
    # Voice 1's first event is `$80 00 $C3 $60`: instrument 0, a rest, four rows.
    assert v1[0] == dict(first=True, inst=0, vib=None)
    assert [r["first"] for r in v1[:5]] == [True, False, False, False, True]
    # Voice 0 row 352 is the fetch at frame 1410 whose `$83 $22 $34` the
    # traced `$1681` / `$1684` cells show (0x22, 0x34 counting down).
    assert v0[352]["vib"] == (0x22, 0x34)
    assert sum(1 for r in v0 if r["vib"]) == 21


def test_without_the_flag_no_note_is_read(seam, monkeypatch):
    blob, sid, det, notes = seam
    assert len(notes) > 1000
    monkeypatch.setattr(vp, "READ_DIGI", False)
    assert vp.note_phases(blob, sid, det, slides=True) == []


def counters(note):
    half = note["bound"] >> 1
    return [note["offsets"][j] + half for j in range(1, note["life"])]


def test_counter_walk_pinned_to_traced_cells(seam):
    """Traced `$1003` / `$1004` (siddump `-w`, original, `-a0`): voice 0's
    note on frame 1538 is the first after a `$83` (frame 1410, delay 52) and
    voice 1's on frame 18 the first after its `$80 00` rows."""
    _blob, _sid, _det, notes = seam
    by = {(n["place"][0], n["frame"]): n for n in notes}
    n0 = by[(0, 1538)]
    assert counters(n0)[:20] == [3, 4, 5, 6, 7, 6, 5, 4, 3, 2, 1, 0, 1, 2, 3,
                                 4, 5, 6, 7, 6]
    n1 = by[(1, 18)]
    assert counters(n1)[:4] == [2, 3, 4, 3]


def run_counters(seconds):
    exe = str(fidelity.SIDDUMP)
    out = subprocess.run(
        [exe, str(PYGMIES), "-a0", f"-t{seconds}", "-w1003,1004,1005"],
        capture_output=True, text=True).stdout
    rows = {}
    for line in out.splitlines():
        m = re.match(r"\|\s*(\d+) \|", line)
        if m:
            rows[int(m.group(1))] = [int(x, 16) for x in
                                     line.split("|")[-2].split()]
    return rows


@needs_siddump
def test_every_note_step_agrees_with_siddump_of_the_original(seam):
    _blob, _sid, _det, notes = seam
    rows = run_counters(SECONDS)
    checked = bad = 0
    for n in notes:
        v = n["place"][0] % 3
        half = n["bound"] >> 1
        for j, off in n["offsets"].items():
            f = n["frame"] + j
            if f >= SECONDS * 50 - 1:
                continue
            checked += 1
            bad += rows[f][v] != off + half
    assert checked > 8000
    assert bad == 0

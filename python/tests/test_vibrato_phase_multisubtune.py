"""The duration-gated counter model on a blob of several subtunes.

`note_phases` used to return [] for every blob but a one-subtune one
(`blob[HEADER_LEN] != 1`), so the two duration-gated multispeed files with a
readable counter and clock, Dragons_Lair_Part_II (10 subtunes) and Knucklebusters
(3 of the header's 11), were never read. `read_subtune` now names the two
numbers the model needs: the init subtune (the PSID start, which the clock's
cells are read at and siddump is run at) and the blob's own subtune (whose
orderlists are walked). They differ on Dragons_Lair_Part_II, whose init maps
PSID 0 to song 9 (`fidelity.SUBTUNE_COUNTERPART`: s0 -> o9).

The oracle is the original's own counter cells, WATCHED with siddump-rt's `-w`
at `-m1`: every vibrating step of every note of the first lap, compared by
value, not by sign. Dragons_Lair_Part_II reads 3895 of 3895 over 180 s and
again over 400 s; Knucklebusters reads 5478 of 5793 over 180 s and every step
before call 8364, where a `$FE nn` patches the outer gate's `LDA #skip` from 6
to 4 and the model, which carries one skip, falls a call behind on every fetch
that follows (v0.5.689 + this change, historical;
C:/t/multi-subtune-duration-gate-dragons-lair-knucklebusters). The command is
read off the orderlists since v0.5.690 + this change (`test_vibrato_phase_fd_clock`), which
makes it 5800 of 5800; the test below switches that reading off.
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
from h2g.goatwriter.constants import OUTER_GATE              # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DRAGONS = CORPUS / "Dragons_Lair_Part_II.sid"
KNUCKLE = CORPUS / "Knucklebusters.sid"
DELTA = CORPUS / "Delta.sid"
THANATOS = CORPUS / "Thanatos.sid"
TEMPO_CALL = 8364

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
def dragons():
    return _seam(DRAGONS)


@pytest.fixture(scope="module")
def knuckle():
    return _seam(KNUCKLE)


def _watch(path, subtune, seconds, addrs):
    """{frame: [value of each address]}: siddump-rt `-w` at `-m1`."""
    out = subprocess.run(
        [str(fidelity.SIDDUMP), str(path), f"-a{subtune}", f"-t{seconds}",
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


def _counter_misses(path, sid, det, notes, subtune, seconds):
    """`(steps compared, notes with a step whose counter the original does not
    hold, first such frame)`, the original's counter cells watched."""
    cells = uv.counter_cells(sid, det)
    rows = _watch(path, subtune, seconds, [cells[0] + v for v in range(3)])
    limit = min(seconds * 50, max(rows))
    steps, bad, first = 0, 0, None
    for nt in notes:
        v, f0 = nt["place"][0] % 3, nt["frame"]
        if f0 + nt["life"] + 2 >= limit:
            continue
        wrong = False
        for j in range(1, nt["life"]):
            steps += 1
            if nt["offsets"][j] + (nt["bound"] >> 1) != rows[f0 + j][v]:
                wrong = True
                first = f0 + j if first is None else min(first, f0 + j)
        bad += wrong
    return steps, bad, first


@needs_corpus
def test_the_subtune_read_is_the_one_the_start_plays(dragons, knuckle):
    blob, sid, det, m = dragons
    assert (m, blob[vp.HEADER_LEN], sid.subtunes, sid.start_song) == (3, 10, 10, 1)
    assert vp.read_subtune(blob, sid) == (0, 9)             # init maps PSID 0 -> song 9
    blob, sid, det, m = knuckle
    assert (m, blob[vp.HEADER_LEN], sid.subtunes, sid.start_song) == (3, 3, 11, 2)
    assert vp.read_subtune(blob, sid) == (1, 1)


@needs_corpus
def test_a_one_subtune_blob_is_read_as_it_always_was():
    blob, sid, det, _m = _seam(THANATOS)
    assert blob[vp.HEADER_LEN] == 1
    assert vp.read_subtune(blob, sid) == (0, 0)
    assert len(vp.note_phases(blob, sid, det)) == 253


@needs_corpus
def test_a_blob_with_more_subtunes_than_the_header_names_is_not_read(dragons):
    blob, sid, det, _m = dragons
    mangled = bytes(blob[:vp.HEADER_LEN]) + bytes([sid.subtunes + 1]) \
        + bytes(blob[vp.HEADER_LEN + 1:])
    assert vp.read_subtune(mangled, sid) is None
    assert vp.note_phases(mangled, sid, det) == []


@needs_corpus
def test_dragons_lair_notes_are_the_song_nines(dragons):
    blob, sid, det, _m = dragons
    assert "Dragon's Lair Part II" in vp.EARLY_VERIFIED
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE
    assert vp._clock_cells(sid, 0) == (3, 0, 2, 3)
    notes = vp.note_phases(blob, sid, det)
    assert len(notes) == 264
    assert {n["place"][0] // 3 for n in notes} == {9}
    assert {n["place"][0] % 3 for n in notes} == {0, 1, 2}
    assert {(n["record"], n["byte"]) for n in notes} == {
        (2, 0x23), (15, 0x12), (8, 0x22)}


@needs_corpus
@needs_siddump
def test_dragons_lair_counter_is_the_originals_on_every_step(dragons):
    """3895 of 3895 counter values over 180 s, the first lap's 264 notes."""
    blob, sid, det, _m = dragons
    notes = vp.note_phases(blob, sid, det)
    steps, bad, _first = _counter_misses(DRAGONS, sid, det, notes, 0, 180)
    assert steps == 3895 and bad == 0


@needs_corpus
@needs_siddump
def test_reading_the_blobs_own_subtune_zero_is_a_different_tune(
        dragons, monkeypatch):
    """The negative control: without `START_SONG` the model walks song 0's
    orderlists against the original's start, which is song 9."""
    blob, sid, det, _m = dragons
    monkeypatch.setattr(vp, "START_SONG", {})
    assert vp.read_subtune(blob, sid) == (0, 0)
    notes = vp.note_phases(blob, sid, det)
    assert {n["place"][0] // 3 for n in notes} == {0}
    steps, bad, _first = _counter_misses(DRAGONS, sid, det, notes, 0, 180)
    assert steps and bad > len(notes) // 2


@needs_corpus
def test_the_pass_phases_dragons_lair_and_only_through_read_subtune(
        dragons, monkeypatch):
    blob, sid, det, m = dragons
    lines = []
    out = vp.phase_classic_vibrato(blob, sid, det, m, lines.append)
    assert out != blob
    # 164 of the 264 with the classes the room holds (12 of them); the cap of
    # 5 clones it used to carry took 101
    assert any("164 of 264 vibrating note(s)" in ln for ln in lines)
    capped = []
    monkeypatch.setattr(vp, "EARLY_MAX_CLONES", 5)
    vp.phase_classic_vibrato(blob, sid, det, m, capped.append)
    assert any("101 of 264 vibrating note(s)" in ln for ln in capped)
    monkeypatch.undo()
    monkeypatch.setattr(vp, "read_subtune",
                        lambda b, s: (0, 0) if b[vp.HEADER_LEN] == 1 else None)
    assert vp.note_phases(blob, sid, det) == []
    assert vp.phase_classic_vibrato(blob, sid, det, m) == blob


@needs_corpus
@needs_siddump
def test_knucklebusters_is_exact_until_the_skip_is_patched(knuckle):
    """Without the orderlist's `$FD a b` the model is exact until call 8364,
    where the outer gate's `LDA #skip` goes 6 -> 4 and its one skip is a call
    off on every fetch after it (`test_vibrato_phase_fd_clock` reads the
    command; here it is switched off, as the pass saw it before)."""
    blob, sid, det, m = knuckle
    assert "Knucklebusters" in vp.EARLY_VERIFIED
    det.clock_patches = None
    assert vp._clock_cells(sid, 1) == (3, 0, 2, 6)
    notes = vp.note_phases(blob, sid, det)
    assert len(notes) == 329 and {n["place"][0] // 3 for n in notes} == {1}
    before = [n for n in notes if n["frame"] + n["life"] < TEMPO_CALL]
    assert len(before) > 200
    steps, bad, _ = _counter_misses(KNUCKLE, sid, det, before, 1, 180)
    assert steps > 4000 and bad == 0
    steps, bad, first = _counter_misses(KNUCKLE, sid, det, notes, 1, 180)
    assert bad > 0 and first >= TEMPO_CALL
    skip_at = sid.to_address(OUTER_GATE.search(sid.data).start(2))
    rows = _watch(KNUCKLE, 1, 180, [skip_at])
    assert (skip_at, rows[TEMPO_CALL - 1], rows[TEMPO_CALL])         == (0x468, [6], [4])


@needs_corpus
def test_the_clocks_skip_is_the_byte_the_init_leaves():
    """Delta's init patches `LDA #skip` per subtune (4, 4, 8, 8, 8, 3, 3, 3,
    40, 2, 10, 4, 4); the file image holds 4. Knucklebusters' subtunes 0 and 2
    patch it to 1 and 16 (image 6)."""
    sid = load_sid(str(DELTA))
    assert [vp._clock_cells(sid, s)[3] for s in range(13)] == [
        4, 4, 8, 8, 8, 3, 3, 3, 40, 2, 10, 4, 4]
    sid = load_sid(str(KNUCKLE))
    assert [vp._clock_cells(sid, s)[3] for s in range(4)] == [1, 6, 16, 6]

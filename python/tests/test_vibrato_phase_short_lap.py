"""The classic vibrato's free-running phase on a tune whose LAP is shorter than
the window (h2g.vibrato_phase, `unroll_laps`): Delta_Mix-E-Load_loader holds
one vibrating note 32 rows, ties it for 32 more, and loops after 64 rows
(211 frames, -S10); the counter state a lap starts on repeats only every 20
laps, so a pattern named once per orderlist position cannot start the
note of every lap in the original's phase.

What is pinned, with where it was read (C:/t/delta-mix-vibrato-phase-duration-
gate; a full 6502 run of the PSID init and 9200 play calls, every cell below
read off it, historical):

* the init `JSR`s the player's entry (`$CCEE JSR $C012`), so one ordinary
  update has stepped the clock gates (outer 10 -> 9, inner 1 -> 0) and the
  counters of the two voices on a vibrato record (2, 3, 0 -> 1, 2, 0) before
  the first play call, which is the new-song call as everywhere else;
* the counter model gives, on the first note of laps 0, 1, 2 and 19, the
  offsets the original's counter cells show (8996 of 8996 steps of the 86
  notes of 43 laps, 4184 of 4184 of the 40 notes of the 20 the pass keeps);
* the lap-start state repeats after 20 laps, so the orderlists are laid out
  for 20 laps and restart on the first (the 6502 agrees over 96 laps).
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import detect                                       # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.goatwriter import arpeggio as arp                   # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DELTA_MIX = CORPUS / "Delta_Mix-E-Load_loader.sid"


@pytest.fixture(scope="module")
def seam():
    """`(blob, sid, det, multiplier)` where the pass is called."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, DELTA_MIX.name)
    opts["vibrato_phase"] = True
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det, multiplier))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(DELTA_MIX), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    return caught[0]


def _offsets(note, count=12):
    return [note["offsets"][j] for j in range(1, count + 1)]


@needs_corpus
def test_the_init_runs_one_update_before_the_first_play_call(seam):
    _blob, sid, det, _m = seam
    call = vp._init_entry_call(sid)
    assert sid.to_address(call) == 0xCCEE
    assert vp._clock_cells(sid, 0) == (9, 0, 3, 10)
    start = vp.precall_state(sid, det, vp.start_state(sid, (0xC003, 0xC009), 0))
    assert start == [(1, 255), (2, 255), (0, 0)]


@needs_corpus
def test_without_the_precall_the_cells_are_the_images(seam, monkeypatch):
    """The negative control: the update the init ran is left out."""
    _blob, sid, det, _m = seam
    monkeypatch.setattr(vp, "_precall", lambda sid_: False)
    assert vp._clock_cells(sid, 0) == (10, 1, 3, 10)
    assert vp.precall_state(sid, det, [(2, 255), (3, 255), (0, 0)]) \
        == [(2, 255), (3, 255), (0, 0)]


@needs_corpus
def test_the_init_runs_with_its_player_call_left_out_and_the_stack_ops(
        monkeypatch):
    """`PHA`/`PLA` stay unsupported unless asked for, so no other caller of
    the init interpreter moves: the patched init runs with them and not
    without."""
    sid = load_sid(str(DELTA_MIX))
    assert arp._init_cells(sid, 0) is None
    assert vp._init_run(sid, 0) is not None
    real = arp._init_cells
    monkeypatch.setattr(arp, "_init_cells",
                        lambda sid_, sub, stack_ops=False: real(sid_, sub))
    assert vp._init_run(sid, 0) is None


@needs_corpus
def test_the_orderlists_are_laid_out_for_the_20_lap_period(seam):
    blob, sid, det, _m = seam
    longer = vp.unroll_laps(blob, sid, det)
    _spans, tracks = vp._tracks_of(longer)
    # the three voices' patterns are 1, 0 and 2, once a lap: `01 ff 00` etc.
    assert [t[:-2] for t in tracks] == [[1] * 20, [0] * 20, [2] * 20]
    assert all(t[-2:] == [0xFF, 0] for t in tracks)


@needs_corpus
def test_the_model_holds_the_originals_counter_lap_by_lap(seam):
    blob, sid, det, _m = seam
    longer = vp.unroll_laps(blob, sid, det)
    notes = vp.note_phases(longer, sid, det)
    assert len(notes) == 40
    by_lap = {(n["place"][0] % 3, n["place"][1]): n for n in notes}
    # voice 0 (record 2, byte $23) and voice 1 (record 3, byte $22); the
    # counter minus half the bound, read off the 6502 run one frame after
    # the lap's fetch.
    assert _offsets(by_lap[(0, 0)]) == [-2, -1, 0, 1, 2, 1, 0, -1, -2, -1, 0, 1]
    assert _offsets(by_lap[(1, 0)]) == [-1, -2, -1, 0, 1, 2, 1, 0, -1, -2, -1, 0]
    assert _offsets(by_lap[(0, 1)]) == [-1, 0, 1, 2, 1, 0, -1, -2, -1, 0, 1, 2]
    assert _offsets(by_lap[(1, 1)]) == [-2, -1, 0, 1, 2, 1, 0, -1, -2, -1, 0, 1]
    assert _offsets(by_lap[(0, 2)]) == [0, 1, 2, 1, 0, -1, -2, -1, 0, 1, 2, 1]
    assert _offsets(by_lap[(1, 19)]) == [0, -1, -2, -1, 0, 1, 2, 1, 0, -1, -2, -1]


@needs_corpus
def test_every_vibrating_note_of_every_lap_is_phased(seam):
    blob, sid, det, m = seam
    logs = []
    out = vp.phase_classic_vibrato(blob, sid, det, m, logs.append)
    assert out != blob
    assert any("40 of 40 vibrating note(s)" in line for line in logs)
    assert out[vp.HEADER_LEN + 1:] != blob[vp.HEADER_LEN + 1:]


@needs_corpus
def test_with_the_laps_not_laid_out_only_the_first_lap_is_named(seam,
                                                                monkeypatch):
    """The negative control: the first lap's two notes, of 40."""
    blob, sid, det, m = seam
    monkeypatch.setattr(vp, "UNROLL_LAPS", False)
    logs = []
    vp.phase_classic_vibrato(blob, sid, det, m, logs.append)
    assert any("2 of 2 vibrating note(s)" in line for line in logs)
    assert not any("40 of 40" in line for line in logs)


@needs_corpus
def test_with_the_tied_notes_skipped_the_pass_names_nothing(seam, monkeypatch):
    """Every note the pass could name is the first half of a tie: with the
    file out of `EARLY_TIED_VERIFIED` all 40 are left to the record."""
    blob, sid, det, m = seam
    monkeypatch.setattr(vp, "EARLY_TIED_VERIFIED", frozenset())
    assert vp.phase_classic_vibrato(blob, sid, det, m) == blob


@needs_corpus
def test_a_file_with_a_long_lap_is_not_laid_out():
    """ACE_II's lap is 313 s: `unroll_laps` declines and the pass is the one
    it always was."""
    path = CORPUS / "ACE_II.sid"
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, path.name)
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        caught.append(vp.unroll_laps(blob, sid, det))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(path), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    assert caught and all(c is None for c in caught)

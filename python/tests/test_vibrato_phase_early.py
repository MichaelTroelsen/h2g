"""The classic vibrato's free-running phase where the update writes its swing
from the FIRST frame (h2g.vibrato_phase, "Early classes"): a duration-gated
update -- Zoolook's `$4263 LDA $44C7,X / AND #$1F / CMP #$03 / BCC`, the
dialect `detect.VibratoGate(form="duration")` names -- has no age to wait for,
so the swing shows on frame 1, ahead of the note's second pattern row, and a
class is the note's own instrument, not a chain the second row starts.

Pinned apart from any trace (the original's side was read off siddump of
Zoolook at v0.5.685, `fidelity.py -t 180`, and is quoted where it is used):

* `first_active` names the frame a player's swing first shows (4 behind
  ACE_II's age gate, 1 behind Zoolook's duration gate, None elsewhere);
* the counter model reproduces the original's direction sequence on a note,
  which it did not before the new-song call stopped counting as an update
  (the first call runs none of it: Zoolook's initial instrument carries a
  vibrato byte, so one extra step put every note of the first 93 s a frame
  ahead); and
* every note a class takes sits, frame for frame, on the original's offset
  in gplay.c's wavetable loop (`vp.simulate`), and with the dialect gate shut
  the pass returns the blob unchanged.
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
from h2g import unison_vibrato as uv                         # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.goatwriter import HEADER_LEN                        # noqa: E402
from h2g.instrument_drop import _RECORD_LEN, _layout         # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402
from h2g.vibrato_hold import _read_tables                    # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
ZOOLOOK = CORPUS / "Zoolook.sid"
ACE_II = CORPUS / "ACE_II.sid"
COMMANDO = CORPUS / "Commando.sid"
CHAIN_REACTION = CORPUS / "Chain_Reaction.sid"
CALLS = 3                                  # Zoolook packs at -S3


def sign(x):
    return (x > 0) - (x < 0)


def _detected(path):
    sid = load_sid(str(path))
    return sid, detect.detect(sid, lambda m: None)


@pytest.fixture(scope="module")
def seam():
    """`(blob, sid, det)`: Zoolook's finished bytes where the pass is called."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, ZOOLOOK.name)
    opts["vibrato_phase"] = True
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(ZOOLOOK), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    return caught[0]


@pytest.fixture(scope="module")
def chain_seam():
    """`(blob, sid, det)` as `seam`, for Chain_Reaction with the pass forced
    (its preset carries no `vibrato_phase`)."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, CHAIN_REACTION.name)
    opts["vibrato_phase"] = True
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(CHAIN_REACTION), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    return caught[0]


@needs_corpus
def test_first_active_names_the_dialect():
    sid, det = _detected(ZOOLOOK)
    assert det.vibrato_gate.form == "duration"
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE == 1
    sid, det = _detected(ACE_II)
    assert vp.first_active(sid, det) == vp.FIRST_ACTIVE == 4
    sid, det = _detected(COMMANDO)
    assert vp.first_active(sid, det) is None
    # Chain_Reaction (the same tune) is read since its start-up was: 6118 of
    # 6118 traced steps agree (`test_the_start_instrument_...`)
    sid, det = _detected(CHAIN_REACTION)
    assert vp._duration_gate(sid, det)
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE
    # Thanatos is read since its first fetch (call 3) was: 4714 of 4714
    # (`test_vibrato_phase_thanatos.py`), and Delta since its counter was
    # read against a 6502 run of every subtune: 11745 of 11745
    # (`test_vibrato_phase_delta.py`).
    sid, det = _detected(CORPUS / "Thanatos.sid")
    assert vp._duration_gate(sid, det)
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE
    sid, det = _detected(CORPUS / "Delta.sid")
    assert vp._duration_gate(sid, det)
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE
    # Formula_1_Simulator is read since its counter was, behind the gate its
    # play routine enters (`test_vibrato_phase_entry_gate.py`).
    sid, det = _detected(CORPUS / "Formula_1_Simulator.sid")
    assert vp._duration_gate(sid, det)
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE
    # And Thrust, since the two play flags behind its gate were: 24294 of 24294
    # (`test_vibrato_phase_play_flags.py`).
    sid, det = _detected(CORPUS / "Thrust.sid")
    assert vp._duration_gate(sid, det)
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE
    # A carrier of the dialect nobody has traced stays shut: Flash_Gordon.
    sid, det = _detected(CORPUS / "Flash_Gordon.sid")
    assert vp._duration_gate(sid, det)
    assert vp.first_active(sid, det) is None


@needs_corpus
def test_the_counter_model_follows_the_originals_triangle(seam):
    """Voice 0's first vibrating note of Zoolook (fetch frame 1, record `$0B`,
    byte `$11`: bound 2, shift 1): siddump of the original reads the pitch
    moving `++--++--+` on frames 2-10 (the frame-1 value is the swing's first,
    the frame-0 one the fetch's own)."""
    blob, sid, det = seam
    notes = vp.note_phases(blob, sid, det)
    assert len(notes) == 568
    assert {n["first"] for n in notes} == {1}
    first = notes[0]
    assert first["place"] == (0, 1, 0, 0) and first["frame"] == 1
    offs = first["offsets"]
    steps = [sign(offs[j] - offs[j - 1]) for j in range(2, first["life"])]
    assert steps == [1, 1, -1, -1, 1, 1, -1, -1, 1]


def _steps(note):
    offs = note["offsets"]
    return [sign(offs[j] - offs[j - 1]) for j in range(2, note["life"])]


@needs_corpus
def test_the_start_instrument_is_what_the_new_song_call_stores(chain_seam):
    """Chain_Reaction's new-song call (`$0830 LDA #$1B / STA $0D0C,X`, the
    store `detect._find_init_instrument` reads) puts all three voices on
    record 27, which has no vibrato byte, so the update steps no counter on
    call 1 -- the call that is no fetch, Chain_Reaction's first fetch being
    call 2. The array's image (records 19, 9, 22; the first two carry a
    vibrato byte) stepped it once too often: every note of the first 4621
    frames sat one step ahead (5306 of 6118 traced direction signs agreed;
    with the store read, 6118 of 6118 over the whole first 261 s).

    The two notes below are the first two of voice 0 (record `$0B`, byte
    `$11`)."""
    blob, sid, det = chain_seam
    assert vp._clock_cells(sid, 0)[:3] == (0, 0, 2)
    assert vp.fetch_frames(vp._clock_cells(sid, 0), 1) == [2]
    assert det.initial_instruments == (19, 9, 22) and det.init_instrument == 27
    assert [vp._start_instrument(det, v) for v in range(3)] == [27, 27, 27]
    assert [vp._record_byte(sid, det, vp._start_instrument(det, v))
            for v in range(3)] == [0, 0, 0]


@needs_corpus
def test_chain_reactions_counter_model_follows_the_trace(chain_seam):
    """The first two vibrating notes of voice 0 (record `$0B`, byte `$11`,
    fetched on frames 2 and 34); siddump of the original (`calls=1`) reads
    their pitch moving `++--++--+` and `--++--++-` over the frames after each
    fetch (C:/t/chain-reaction-duration-gate-startup-call; 6118 of 6118
    traced direction signs agree over the first 261 s)."""
    blob, sid, det = chain_seam
    notes = vp.note_phases(blob, sid, det)
    assert len(notes) == 568
    assert _steps(notes[0]) == [1, 1, -1, -1, 1, 1, -1, -1, 1]
    assert notes[0]["frame"] == 2
    assert _steps(notes[1]) == [-1, -1, 1, 1, -1, -1, 1, 1, -1]
    assert notes[1]["frame"] == 34


@needs_corpus
def test_the_image_reading_is_a_step_ahead(chain_seam, monkeypatch):
    """The reading the store replaced: the array's image byte, which carries
    a vibrato byte on voices 0 and 1, steps the counter on call 1."""
    blob, sid, det = chain_seam
    monkeypatch.setattr(vp, "_start_instrument",
                        lambda d, v: d.initial_instruments[v])
    notes = vp.note_phases(blob, sid, det)
    assert _steps(notes[0]) != [1, 1, -1, -1, 1, 1, -1, -1, 1]


def test_without_a_store_the_image_is_the_start():
    det = detect.Detection()
    det.initial_instruments = (4, 5, 6)
    det.init_instrument = None
    assert [vp._start_instrument(det, v) for v in range(4)] == [4, 5, 6, None]
    det.init_instrument = 9
    assert [vp._start_instrument(det, v) for v in range(4)] == [9, 9, 9, 9]


def _covered(blob, out):
    """`{place: instrument number the output names}` for every note row whose
    instrument column the pass changed."""
    changed = {}
    pos_in = pos_out = HEADER_LEN + 1
    ia, _ta, _pa, pats_in = _layout(blob)
    ib, _tb, _pb, pats_out = _layout(out)
    for v in range(3):
        n_in, n_out = blob[pos_in], out[pos_out]
        order_in = bytes(blob[pos_in + 1:pos_in + n_in + 2])
        order_out = bytes(out[pos_out + 1:pos_out + n_out + 2])
        pos_in += n_in + 2
        pos_out += n_out + 2
        ein = uv._rows(order_in, pats_in, blob)
        eout = uv._rows(order_out, pats_out, out)
        for (i, _p, repeat, _t, rows_in), (_i2, _p2, _r2, _t2, rows_out) in zip(
                ein, eout):
            for play in range(repeat):
                for r, (a, b) in enumerate(zip(rows_in, rows_out)):
                    if a[1] != b[1]:
                        changed[(v, i, play, r)] = b[1]
    return changed


@needs_corpus
def test_a_class_sits_on_the_originals_offset_frame_for_frame(seam):
    blob, sid, det = seam
    out = vp.phase_classic_vibrato(blob, sid, det, CALLS)
    assert out != blob
    notes = {n["place"]: n for n in vp.note_phases(blob, sid, det)}
    count = blob[_layout(blob)[0]]
    # a row that names a clone; the pass also names the base record on the
    # next note of a clone's note that names nothing (`respell`)
    changed = {p: c for p, c in _covered(blob, out).items() if c > count}
    # the classes the room holds (Zoolook's six, the wavetable 253 of 255; the
    # cap `EARLY_MAX_CLONES` once held it to five); the notes lost to a repeat
    # whose plays name different classes and the tied ones keep the record's
    # own vibrato
    assert vp.EARLY_MAX_CLONES is None
    assert len(changed) >= 150
    assert set(changed.values()) == set(range(count + 1, count + 7))
    ia, ta, pa, _pats = _layout(out)
    wtbl, _p, _f, stbl = _read_tables(out, ta, pa)
    for place, clone in changed.items():
        note = notes[place]
        rec = out[ia + 1 + (clone - 1) * _RECORD_LEN:
                  ia + 1 + clone * _RECORD_LEN]
        shift = uv._vibrato_byte(bytes(rec[9:_RECORD_LEN])) & 7
        assert rec[5] == 0                 # no instrument vibrato of its own
        calls = CALLS * note["life"] + 1
        swing = vp.simulate(wtbl, stbl, rec[2], calls, shift)
        # the note's call 0 runs no wavetable row: frame j's last call is
        # program call 3 j + 1
        for j in range(1, note["life"]):
            assert swing[CALLS * j + 1] == note["offsets"][j], (place, j)


@needs_corpus
def test_the_duration_gate_is_load_bearing(seam, monkeypatch):
    """Short-circuited -- the dialect not read -- the pass returns the bytes it
    was given; and the clone cap changes what it writes."""
    blob, sid, det = seam
    on = vp.phase_classic_vibrato(blob, sid, det, CALLS)
    assert on != blob
    monkeypatch.setattr(vp, "_duration_gate", lambda s, d: False)
    assert vp.phase_classic_vibrato(blob, sid, det, CALLS) == blob
    monkeypatch.undo()
    monkeypatch.setattr(vp, "EARLY_MAX_CLONES", 1)
    one = vp.phase_classic_vibrato(blob, sid, det, CALLS)
    assert one != on and one != blob


def _simulated(out, notes, changed):
    """`(exact, wrong)` places: every note a clone names, read in gplay.c's
    wavetable loop against the original's offsets."""
    ia, ta, pa, _pats = _layout(out)
    wtbl, _p, _f, stbl = _read_tables(out, ta, pa)
    exact, wrong = [], []
    for place, clone in changed.items():
        note = notes[place]
        rec = out[ia + 1 + (clone - 1) * _RECORD_LEN:
                  ia + 1 + clone * _RECORD_LEN]
        shift = uv._vibrato_byte(bytes(rec[9:_RECORD_LEN])) & 7
        swing = vp.simulate(wtbl, stbl, rec[2], CALLS * note["life"] + 1, shift)
        ok = all(swing[CALLS * j + 1] == note["offsets"][j]
                 for j in range(1, note["life"]))
        (exact if ok else wrong).append(place)
    return exact, wrong


@needs_corpus
def test_a_record_that_regates_after_frame_one_is_unrolled(seam, monkeypatch):
    """Zoolook's byte `$1A` record (instrument 15: wave `$11`, `$40` on call 3,
    `$11` again on call 15) has a row after the frame the swing starts on,
    which the emitter used to decline. The class unrolls the loop's steps up to
    the re-gate and the rows after frame one name no note, so the swing runs on
    through it as the original's does (siddump of Zoolook, v0.5.686: the pitch
    continues the triangle across frame 5 on every one of the record's
    traced notes)."""
    blob, sid, det = seam
    monkeypatch.setattr(vp, "EARLY_MAX_CLONES", 6)
    notes = {n["place"]: n for n in vp.note_phases(blob, sid, det)}
    count = blob[_layout(blob)[0]]

    def regated(out):
        changed = {p: c for p, c in _covered(blob, out).items() if c > count}
        return {p: c for p, c in changed.items() if notes[p]["record"] == 15}

    out = vp.phase_classic_vibrato(blob, sid, det, CALLS)
    named = regated(out)
    assert len(named) >= 50
    exact, wrong = _simulated(out, notes, named)
    assert not wrong and len(exact) == len(named)
    ia, ta, pa, _pats = _layout(out)
    wtbl, _p, _f, _s = _read_tables(out, ta, pa)
    at = out[ia + 1 + (next(iter(named.values())) - 1) * _RECORD_LEN + 2]
    # the re-gate is on the class's own program, on no note
    assert (0x11, vp.GT_WAVE_NO_NOTE) in wtbl[at - 1:at - 1 + 24]

    # Short-circuited -- a program with a row after frame one declined, as it
    # was -- the record keeps its own vibrato.
    real = vp.early_rows

    def declining(kept, end_t, bound, rot, calls, first, move):
        if any(t >= (first + 1) * calls for t in kept):
            raise vp._Unsupported()
        return real(kept, end_t, bound, rot, calls, first, move)

    monkeypatch.setattr(vp, "early_rows", declining)
    assert not regated(vp.phase_classic_vibrato(blob, sid, det, CALLS))

    # Short-circuited -- the re-gate left re-basing the pitch on the note --
    # the swing falls back to the note on call 15 and sits off the original.
    def rebasing(kept, end_t, bound, rot, calls, first, move):
        return [(left, 0) if (left, right) == (0x11, vp.GT_WAVE_NO_NOTE)
                else (left, right)
                for left, right in real(kept, end_t, bound, rot, calls, first,
                                        move)]

    monkeypatch.setattr(vp, "early_rows", rebasing)
    named = regated(vp.phase_classic_vibrato(blob, sid, det, CALLS))
    assert named
    out = vp.phase_classic_vibrato(blob, sid, det, CALLS)
    assert _simulated(out, notes, regated(out))[1]

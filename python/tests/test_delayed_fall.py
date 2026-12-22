"""Bit $08 as a DELAYED fall of the note index, and its pattern-side stair.

Star_Paws $B370 steps the voice's note index down a semitone every other
frame of the note's age once that age reaches the RECORD's own delay byte:

    B370  29 08      AND #$08 / BEQ out
          BD AD B8   LDA $B8AD,X     ; frames since the voice's last event fetch
          D9 17 BA   CMP $BA17,Y     ; the record's delay (record 7: 8, 8: 14, 18: 8)
          90 07      BCC out
          29 01      AND #$01 / BNE out
          DE 2C B5   DEC $B52C,X     ; one semitone

The three-step pitch sequence (bit $10) then adds its step to that falling
index. Before this change the conversion held every such note at its fetch
pitch: on voice 0's $0AA9 record the original leaves the held chord 14 frames
in and walks down a semitone every second frame, ours stayed on it. The file
is the only one in the corpus with the block (`rise_stair.find_delayed_fall`),
which `goatwriter.rise_stair` emits as it emits the counter-driven fall
(Las_Vegas_Video_Poker): a note per semitone on a zero-speed toneportamento.

The tests short-circuit the emitter with `RS.DELAYED_FALL = False`.
"""
import json
import math
import pathlib
import sys

import pytest

from corpus import CORPUS, needs_corpus

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

import fidelity                                              # noqa: E402

from h2g.convert import _detect_tables, convert              # noqa: E402
from h2g.goatwriter.rise_stair import DelayedFall            # noqa: E402
from h2g.goatwriter import rise_stair as RS                  # noqa: E402
from h2g.goatwriter.constants import (CMD_TONEPORTA,         # noqa: E402
                                      GT_FIRST_NOTE, GT_LAST_NOTE, GT_REST,
                                      _SONG_MAX_PATTERNS)
from h2g.sidfile import load_sid                             # noqa: E402
from songview import parse_sng                               # noqa: E402

PRESETS = PYTHON_ROOT.parent / "presets.json"
SP = "Star_Paws"

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")


def _det(name):
    sid = load_sid(str(CORPUS / f"{name}.sid"))
    _, det = _detect_tables(sid, lambda *a, **k: None)
    return sid, det


def _song(name, **extra):
    if not PRESETS.is_file():
        pytest.skip("presets.json not generated")
    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, f"{name}.sid")
    opts.update(extra)
    lines = []
    sng = convert(str(CORPUS / f"{name}.sid"), log=lines.append, **opts)
    return sng, lines


def _played(song):
    """Per track, the cell of every row the track plays, in order, the
    instrument number in force at each and the orderlist's transpose."""
    out = []
    for track in song.tracks:
        cells, cur_of, trans = [], [], []
        cur = 0
        for _v, _pos, p, r, t in RS._played_rows(track, len(song.patterns),
                                                  song.patterns):
            cell = tuple(song.patterns[p][4 * r:4 * r + 4])
            if cell[1]:
                cur = cell[1]
            cells.append(cell)
            cur_of.append(cur)
            trans.append(t)
        out.append((cells, cur_of, trans))
    return out


def _stair_rows(monkeypatch):
    """(song, log, [(track, index, new cell, old cell, instrument, transpose)]):
    the played rows that the delayed fall turned from a bare rest into a
    toneportamento, by converting with it switched off. (The finished song's
    past-table wave pass reads the stair's notes and pins other rows
    differently; those rows are not returned.)"""
    sng, lines = _song(SP)
    song = parse_sng(sng)
    with monkeypatch.context() as m:
        m.setattr(RS, "DELAYED_FALL", False)
        base_sng, base_lines = _song(SP)
    assert not [l for l in base_lines if l.startswith("Fall stair")]
    base = parse_sng(base_sng)
    new, old = _played(song), _played(base)
    assert len(new) == len(old)
    diffs = []
    for ti, ((nc, ni, nt), (oc, _oi, _ot)) in enumerate(zip(new, old)):
        assert len(nc) == len(oc), ti
        for k, (a, b) in enumerate(zip(nc, oc)):
            if a != b and a[2] == CMD_TONEPORTA and b == (GT_REST, 0, 0, 0):
                diffs.append((ti, k, a, b, ni[k], nt[k]))
    return song, lines, diffs


# --- the model ----------------------------------------------------------------

def test_steps_wait_for_the_delay_and_fall_on_every_other_age():
    # delay 14, mask 1: ages 14, 16, 18 ... of a note that lasts 21 frames
    assert RS.delayed_stair_steps(21, frozenset(), 14, 1) == [
        (14, 1), (16, 2), (18, 3), (20, 4)]
    # an odd delay waits for the next even age
    assert RS.delayed_stair_steps(21, frozenset(), 15, 1) == [
        (16, 1), (18, 2), (20, 3)]
    # no step before the delay however long the note
    assert RS.delayed_stair_steps(14, frozenset(), 14, 1) == []


def test_the_mask_comes_from_the_player_not_the_constant():
    assert RS.delayed_stair_steps(20, frozenset(), 0, 3) == [
        (4, 1), (8, 2), (12, 3), (16, 4)]


def test_a_later_event_zeroes_the_age_and_the_count_runs_on():
    # An event fetched on working frame 10 restarts the wait: no effect on
    # that frame, the delay (4) counted from it, and the note index it steps is
    # the note's own, so `k` keeps counting.
    assert RS.delayed_stair_steps(20, frozenset({10}), 4, 1) == [
        (4, 1), (6, 2), (8, 3), (14, 4), (16, 5), (18, 6)]


# --- reading the player ---------------------------------------------------------

class _FakeSid:
    def __init__(self, data):
        self.data = data


def _block(mask=1, bit=0x08, dec=0xDE):
    # LDA $B7C5 / AND #bit / BEQ / LDA $B8AD,X / CMP $BA17,Y / BCC /
    # AND #mask / BNE / <dec> $B52C,X
    return bytes([0xAD, 0xC5, 0xB7, 0x29, bit, 0xF0, 0x0F,
                  0xBD, 0xAD, 0xB8, 0xD9, 0x17, 0xBA, 0x90, 0x07,
                  0x29, mask, 0xD0, 0x03, dec, 0x2C, 0xB5, 0xDE, 0x2C, 0xB5,
                  0xAD, 0xC5, 0xB7])


def test_the_block_is_read_off_the_player(monkeypatch):
    monkeypatch.setattr(RS, "_effect_byte_address",
                        lambda sid, det: (0xB7C5, False))
    got = RS.find_delayed_fall(_FakeSid(bytes(4) + _block()), None)
    assert got == DelayedFall(at=4, bit=0x08, steps=2, mask=1, age=0xB8AD,
                              delay=0xBA17, note=0xB52C)


@pytest.mark.parametrize("kwargs", [{"mask": 2}, {"mask": 0}, {"bit": 0x03}])
def test_a_mask_that_is_not_low_bits_does_not_read(monkeypatch, kwargs):
    monkeypatch.setattr(RS, "_effect_byte_address",
                        lambda sid, det: (0xB7C5, False))
    got = RS.find_delayed_fall(
        _FakeSid(bytes(4) + _block(**kwargs)), None)
    assert got is None or got.bit != kwargs.get("bit")


@needs_corpus
def test_star_paws_block_and_delays_are_read_off_the_player():
    sid, det = _det(SP)
    df = RS.find_delayed_fall(sid, det)
    assert (df.bit, df.steps, df.mask) == (0x08, 1, 1)
    assert (df.age, df.delay, df.note) == (0xB8AD, 0xBA17, 0xB52C)
    assert sid.to_address(df.at) == 0xB36D         # the effect byte's load
    assert det.effect_fall is None and det.effect_rise is False
    # the three records with effect bit $08 and their own delay bytes
    assert RS.delayed_fall_delays(sid, det, det.instr_used) == {
        7: 8, 8: 14, 18: 8}


@needs_corpus
def test_only_star_paws_has_the_delayed_fall():
    has = []
    for path in sorted(CORPUS.glob("*.sid")):
        sid = load_sid(str(path))
        try:
            _, det = _detect_tables(sid, lambda *a, **k: None)
        except Exception:                                    # noqa: BLE001
            continue                    # a file the converter refuses
        if RS.find_delayed_fall(sid, det) is not None:
            has.append(path.stem)
    assert has == [SP]


# --- what is emitted --------------------------------------------------------------

@needs_corpus
def test_the_delayed_fall_is_emitted_under_presets_and_logged():
    sng, lines = _song(SP)
    log = [l for l in lines if l.startswith("Fall stair (bit $08)")]
    assert len(log) == 2
    assert "delay byte at $BA17" in log[0] and "every 2 frames" in log[0]
    assert "(speed $0000)" in log[1] and "up to -" in log[1]
    assert len(parse_sng(sng).patterns) <= _SONG_MAX_PATTERNS


@needs_corpus
def test_every_step_row_is_a_free_cell_after_the_records_delay(monkeypatch):
    sid, det = _det(SP)
    delays = RS.delayed_fall_delays(sid, det, det.instr_used)
    song, _, diffs = _stair_rows(monkeypatch)
    stbl = song.tables["STBL"]
    assert len(diffs) > 100
    for ti, k, new, old, ins, _t in diffs:
        note, i2, cmd, data = new
        assert GT_FIRST_NOTE <= note <= GT_LAST_NOTE and not i2
        assert cmd == CMD_TONEPORTA
        assert stbl[data - 1] == (0, 0)
        # the instrument is one of the records that set bit $08: its name
        # reads `<record + 2>:..-..-<effect byte>`
        number, _rest, effect = song.instruments[ins - 1].name.partition(":")
        assert int(number, 16) - 2 in delays
        assert int(effect.rsplit("-", 1)[1], 16) & 0x08
    assert len(song.patterns) <= _SONG_MAX_PATTERNS


@needs_corpus
def test_steps_descend_one_semitone_at_a_time_and_never_before_the_delay(
        monkeypatch):
    """Walk each track: a step row is exactly one semitone under the one
    before it (the note, then each step), and the first one comes no sooner
    than the smallest delay of the file (8 frames: 4 rows at 2 frames a row)."""
    sid, det = _det(SP)
    first_delay = min(RS.delayed_fall_delays(sid, det, det.instr_used).values())
    frames = 2                       # subtune 0's row clock (SongSpeeds.frames)
    song, _, diffs = _stair_rows(monkeypatch)
    steps = {(ti, k): new[0] + t for ti, k, new, _o, _i, t in diffs}
    cells = _played(song)
    checked = 0
    for ti, (cs, _cur, trans) in enumerate(cells):
        if ti // 3 != 0:
            continue                 # only subtune 0 has its clock pinned here
        base = prev = at = None
        for k, cell in enumerate(cs):
            if (ti, k) in steps:
                assert base is not None
                note = steps[(ti, k)]
                assert note == prev - 1, (ti, k)
                assert (k - at) * frames >= first_delay, (ti, k)
                prev = note
                checked += 1
            elif GT_FIRST_NOTE <= cell[0] <= GT_LAST_NOTE:
                base = prev = cell[0] + trans[k]
                at = k
    assert checked > 50


# --- against the original -----------------------------------------------------------

@needs_corpus
@needs_siddump
def test_the_models_steps_are_the_originals():
    """Voice 0's note on record 8 (delay 14) is fetched on frame 2219 (the
    gate rises) and held 40 frames. The three-step pitch sequence repeats every
    3 frames, so the frame-2222 slot's frequency is that note's level on every
    third frame after it; its semitone drop from frame 2222 must equal the
    steps the model counts (a step on the frame itself counts: the block runs
    before the sequence is read). Measured: -1 at 2234, -3 at 2237, ..., -13 at
    2258 against the model's k at ages 15, 18 ... 39."""
    orig = fidelity.run_siddump(CORPUS / f"{SP}.sid", 47, 0)
    fq = fidelity.register_timeline(orig[0].freq_events, 2300)
    wf = fidelity.register_timeline(orig[0].wf_events, 2300)
    fetch = 2219
    assert wf[fetch] & 1 and not wf[fetch - 1] & 1       # the gate rises here
    k_at = {}
    k = 0
    steps = dict(RS.delayed_stair_steps(40, frozenset(), 14, 1))
    for w in range(1, 40):
        k = steps.get(w, k)
        k_at[w] = k
    slot = fetch + 3
    seen = 0
    for f in range(slot, fetch + 40, 3):
        drop = round(12 * math.log2(fq[f] / fq[slot]))
        assert drop == -(k_at[f - fetch] - k_at[slot - fetch]), (f, drop)
        seen += 1
    assert seen >= 11

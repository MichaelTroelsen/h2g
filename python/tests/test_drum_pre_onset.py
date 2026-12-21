"""A drum's init call writes release 0; `$F6 sr` restores it on a repeated gate-on row
(goatwriter.drum_pre_onset, task drum-pre-onset-sr-zero, base 2e13b5d).

The original holds $0000 until a drum's gate-on call; ours loads the record's
own SR (release 9 on Gremlins) on the note-init call, a call before. Replay of
the original's registers with ours' SR written back: that one frame is worth
Gremlins .9416 -> .9459, the drum's last tick -.0005.

Two shapes were built and measured, `-t 180 --presets --sound`, option forced on
for every file the byte-hash moved:

* INSERT `$F6 sr` after the gate-on row (the gate-off tick moves a call later;
  23 files moved, kept in C:/t/drum-pre-onset-sr-zero/drum_pre_onset_insert_variant.py):
  `aud` rises on 15 of 23 (Gremlins .9406 -> .9441) but the shifted tick costs
  `gate` (Gremlins -1.45 pp, Human_Race -5.6 pp, Commando -8.4 pp),
  `tie_agreement` (Zoids .816 -> .121, Human_Race .956 -> .490) and
  `noise_run_agreement` (1.000 -> 0.000 on Action_Biker, Geoff_Capes, Gremlins),
  and Commando falls .9401 -> .9241, Zoids .9450 -> .9356. Not shipped.
* REPLACE a repeated gate-on row, or SPLIT a delay that holds the gate so the
  restore costs no call (the multispeed hold; later rows and pointers move up
  one on a split). Shipped, per song.

The table pins both: the keyed numbers of the unshipped shape, so a later
reader does not retry it, and the synthetic songs that pin the shipped one.
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.goatwriter import HEADER_LEN                        # noqa: E402
from h2g.goatwriter import drum_pre_onset as dpo             # noqa: E402

import songview                                              # noqa: E402

C4 = 0x60 + 12 * 4
REST, END = 0xBD, 0xFF
SETWAVEPTR = 8


class Det:
    envelope_cut = True
    effect_drum = True
    instr_used = 2
    instr_start = 0
    instr_stride = 8


class Sid:
    """Two source records: 0 is a drum (+7 bit $01), 1 is not."""
    def __init__(self, srs=(0x59, 0x59)):
        d = bytearray(16)
        for k, sr in enumerate(srs):
            d[8 * k + 3] = 0x09          # AD
            d[8 * k + 4] = sr
            d[8 * k + 7] = 0x01 if k == 0 else 0x00
        self.data = bytes(d)


def record(wptr, ad, sr, head):
    r = bytearray(25)
    r[0], r[1], r[2] = ad, sr, wptr
    r[9:25] = f"{head:02X}:00-00-01".encode().ljust(16, b"\x00")
    return bytes(r)


def song(wtbl, records, patterns=((),), orders=((0,),)):
    out = bytearray(b"GTS5" + bytes(HEADER_LEN - 4))
    out.append(1)
    tracks = [list(o) + [0xFF, 0x00] for o in orders]
    tracks += [[0xFF, 0x00]] * (3 - len(tracks))
    for track in tracks:
        out.append(len(track) - 1)
        out += bytes(track)
    out.append(len(records))
    for rec in records:
        out += rec
    out.append(len(wtbl))
    out += bytes(left for left, _ in wtbl) + bytes(right for _, right in wtbl)
    for _ in range(3):
        out.append(0)
    out.append(len(patterns))
    for rows in patterns:
        out.append(len(rows) + 1)
        for row in rows:
            out += bytes(row)
        out += bytes([END, 0, 0, 0])
    return bytes(out)


def run(blob, sid=None, **kw):
    return dpo.write_drum_pre_onset(blob, sid or Sid(), Det(), sustain_exact=True,
                              cut_release=True, effects=True, **kw)


def parsed(blob):
    s = songview.parse_sng(blob)
    return s.instruments, s.tables["WTBL"]


HOLD = [(0x81, 0x00), (0x81, 0x00), (0x80, 0x0C), (0xFF, 0x00)]
ONE_CALL = [(0x81, 0x00), (0x80, 0x0C), (0x80, 0x00), (0xFF, 0x00)]
NOTE_ROW = (C4, 1, 0, 0)


def test_a_repeated_gate_on_row_becomes_the_restore():
    blob = song(HOLD, [record(1, 0x09, 0x59, 2)], patterns=([NOTE_ROW],))
    got = run(blob)
    instr, wtbl = parsed(got)
    assert wtbl == [(0x81, 0x00), (0xF6, 0x59), (0x80, 0x0C), (0xFF, 0x00)]
    assert instr[0].sr == 0x50 and instr[0].ad == 0x09
    # nothing else moved: same length, same record pointer
    assert len(got) == len(blob) and instr[0].wave_ptr == 1


def test_short_circuited_the_song_is_untouched(monkeypatch):
    blob = song(HOLD, [record(1, 0x09, 0x59, 2)], patterns=([NOTE_ROW],))
    monkeypatch.setattr(dpo, "ENABLED", False)
    assert run(blob) == blob


def test_the_one_call_gate_shape_is_left_alone():
    # Gremlins: `81 00 / 80 0C`. The restore would have to be inserted.
    blob = song(ONE_CALL, [record(1, 0x09, 0x59, 2)], patterns=([NOTE_ROW],))
    assert run(blob) == blob


def test_a_release_nibble_of_zero_needs_no_restore():
    blob = song(HOLD, [record(1, 0x09, 0x50, 2)], patterns=([NOTE_ROW],))
    assert run(blob) == blob


def test_a_record_that_is_not_a_drum_is_left_alone():
    # source record 1 has +7 == 0
    blob = song(HOLD, [record(1, 0x09, 0x59, 3)], patterns=([NOTE_ROW],))
    assert run(blob) == blob


def test_a_setwaveptr_row_under_the_record_keeps_it_whole():
    ptr_row = (C4, 1, SETWAVEPTR, 3)
    blob = song(HOLD, [record(1, 0x09, 0x59, 2)], patterns=([ptr_row],))
    assert run(blob) == blob
    # ... also under the instrument the voice carries
    blob = song(HOLD, [record(1, 0x09, 0x59, 2)],
                patterns=([NOTE_ROW, (REST, 0, SETWAVEPTR, 3)],))
    assert run(blob) == blob


def test_a_program_shared_with_another_pair_is_left_alone():
    d = bytearray(Sid().data)
    d[8 + 7] = 0x01
    d[8 + 4] = 0x5C
    sid = Sid()
    sid.data = bytes(d)
    blob = song(HOLD, [record(1, 0x09, 0x59, 2), record(1, 0x09, 0x5C, 3)],
                patterns=([NOTE_ROW],))
    assert run(blob, sid) == blob


def test_a_program_two_records_share_with_one_pair_takes_both():
    d = bytearray(Sid().data)
    d[8 + 7] = 0x01
    sid = Sid()
    sid.data = bytes(d)
    blob = song(HOLD, [record(1, 0x09, 0x59, 2), record(1, 0x09, 0x59, 3)],
                patterns=([NOTE_ROW],))
    instr, wtbl = parsed(run(blob, sid))
    assert [i.sr for i in instr] == [0x50, 0x50]
    assert wtbl[1] == (0xF6, 0x59)


def test_a_jump_from_elsewhere_into_the_replaced_row_keeps_it_whole():
    wtbl = HOLD[:-1] + [(0xFF, 0x00), (0x41, 0x00), (0xFF, 2)]
    blob = song(wtbl, [record(1, 0x09, 0x59, 2)], patterns=([NOTE_ROW],))
    assert run(blob) == blob


def test_an_engine_without_the_cut_is_left_alone(monkeypatch):
    blob = song(HOLD, [record(1, 0x09, 0x59, 2)], patterns=([NOTE_ROW],))
    monkeypatch.setattr(Det, "envelope_cut", False)
    assert run(blob) == blob


def test_free_row_reads_the_row_after_the_first_gate_on():
    assert dpo.free_row(HOLD, 1) == (dpo.DRUM_RESTORE_REPLACE, 2)
    assert dpo.free_row(ONE_CALL, 1) is None
    assert dpo.free_row([(0x80, 0)] + HOLD, 1) == (dpo.DRUM_RESTORE_REPLACE, 3)
    assert dpo.free_row([(0xFF, 0)], 1) is None
    # a delay of 0 is one call that writes nothing: free to take over
    assert dpo.free_row([(0x81, 0), (0x00, 0x80), (0x80, 0)], 1) == (
        dpo.DRUM_RESTORE_REPLACE, 2)
    # a delay of d >= 1 is split: the same d + 1 calls as `$F6` and d - 1
    assert dpo.free_row([(0x81, 0), (0x03, 0x80), (0x80, 0)], 1) == (
        dpo.DRUM_RESTORE_SPLIT, 2)


DELAY = [(0x81, 0x00), (0x03, 0x80), (0x80, 0x0C), (0xFF, 0x00)]


def calls_of(wtbl, ptr=1):
    """Play calls each program row holds, from `ptr` to the first `$FF`
    (a delay row `d` holds `d + 1`, any other row one: gplay.c:697-704)."""
    out = []
    while wtbl[ptr - 1][0] != 0xFF:
        left = wtbl[ptr - 1][0]
        out.append(left + 1 if left <= 0x0F else 1)
        ptr += 1
    return out


def test_a_delay_is_split_so_no_later_call_moves():
    blob = song(DELAY, [record(1, 0x09, 0x59, 2)], patterns=([NOTE_ROW],))
    got = run(blob)
    instr, wtbl = parsed(got)
    assert wtbl == [(0x81, 0x00), (0xF6, 0x59), (0x02, 0x80), (0x80, 0x0C),
                    (0xFF, 0x00)]
    assert instr[0].sr == 0x50
    # the gate-on call, then the restore and the shortened delay hold the
    # delay's own 4 calls, and the gate-off tick lands on the call it did
    before = calls_of(DELAY)
    after = calls_of(wtbl)
    assert before == [1, 4, 1] and after == [1, 1, 3, 1]
    assert sum(before[:2]) == sum(after[:3])


def test_a_split_moves_every_pointer_into_the_rows_after_it():
    # record 2's program sits behind record 1's, and a pattern row points at it
    wtbl = DELAY + [(0x41, 0x00), (0xFF, 0x06)]
    d = bytearray(Sid().data)
    sid = Sid()
    sid.data = bytes(d)
    ptr_row = (C4, 3, SETWAVEPTR, 5)           # instrument 3 -> row 5
    blob = song(wtbl, [record(1, 0x09, 0x59, 2), record(5, 0x09, 0x59, 3)],
                patterns=([NOTE_ROW, ptr_row],))
    got = run(blob, sid)
    instr, new = parsed(got)
    assert len(new) == len(wtbl) + 1
    # record 2 is not a drum (source record 1): its pointer and the `FF 06`
    # jump (to its own second row) and the pattern's operand all moved by one
    assert instr[1].wave_ptr == 6
    assert new[5] == (0x41, 0x00) and new[6] == (0xFF, 0x07)
    assert songview.parse_sng(got).patterns[0][4 * 1 + 3] == 6


def test_a_split_without_room_in_the_table_is_left_alone():
    wtbl = DELAY + [(0x00, 0x00)] * (255 - len(DELAY))
    blob = song(wtbl, [record(1, 0x09, 0x59, 2)], patterns=([NOTE_ROW],))
    assert run(blob) == blob


# file: (aud, gate, tie_agreement, noise_run_agreement), base then INSERT, from
# `-t 180 --presets --sound` at 2e13b5d with the insertion build.
INSERT_MEASURED = {
    "Gremlins": ((.9406, 1.000, .898, 1.000), (.9441, .985, .834, .000)),
    "Action_Biker": ((.9658, 1.000, 1.000, 1.000), (.9700, .959, .481, .000)),
    "Human_Race": ((.9484, .993, .956, None), (.9506, .937, .490, None)),
    "Zoids": ((.9450, .939, .816, None), (.9356, .896, .121, None)),
    "Commando": ((.9401, .844, .882, None), (.9241, .760, .772, None)),
}


@pytest.mark.parametrize("name", sorted(INSERT_MEASURED))
def test_the_insertion_shape_trades_structure_for_aud(name):
    (a0, g0, t0, n0), (a1, g1, t1, n1) = INSERT_MEASURED[name]
    assert g1 < g0 - 0.01 and t1 < t0 - 0.05     # the shifted tick is paid for
    if n0 is not None:
        assert n1 < n0


def test_the_insertion_shape_is_not_in_the_module():
    assert not hasattr(dpo, "insert_restore")


@needs_corpus
def test_formula_1_simulator_takes_the_restore_under_presets():
    import json
    import fidelity
    from h2g.convert import convert
    doc = json.load(open(pathlib.Path(__file__).resolve().parents[2]
                         / "presets.json"))
    opts = fidelity._preset_opts(doc, "Formula_1_Simulator.sid")
    assert opts.get("drum_pre_onset") is True   # shipped since v0.5.732
    logs = []
    opts["drum_pre_onset"] = False
    off = convert(str(CORPUS / "Formula_1_Simulator.sid"), **opts)
    opts["drum_pre_onset"] = True
    on = convert(str(CORPUS / "Formula_1_Simulator.sid"), log=logs.append,
                 **opts)
    assert on != off and len(on) == len(off)
    assert any("Drum pre-onset SR" in m for m in logs)
    _i0, w0 = parsed(off)
    _i1, w1 = parsed(on)
    changed = [(a, b) for a, b in zip(w0, w1) if a != b]
    assert changed and all(b[0] == 0xF6 for _a, b in changed)
    assert all(a[0] & 1 and a[0] < 0xF0 for a, _b in changed)

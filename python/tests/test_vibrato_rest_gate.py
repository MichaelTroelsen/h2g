"""The global-triangle vibrato's length gate is read per EVENT, a rest
included (task arm-bob-fable).

Battle_of_Britain's fetch stores the status byte of EVERY event before it
asks whether the event is a rest, and the vibrato routine gates on that
stored byte:

    806A  B1 FD     LDA ($FD),Y
    806C  9D F3 83  STA $83F3,X    ; the current event's status, rest or note
    8077  2C 00 84  BIT $8400
    807A  70 44     BVS $80C0      ; bit 6: a rest, no note read
    ...
    818F  BD F3 83  LDA $83F3,X
    8192  29 1F     AND #$1F
    8194  C9 08     CMP #$08
    8196  90 1C     BCC $81B4      ; shorter than the gate: the plain pitch

so a rest shorter than the gate holds the note's plain pitch.
`_vibrato_command_pass` stepped over a KEYOFF row and its hold rows, whose
empty command column hands the instrument's own pointer back (gplay.c:
406-409): voices 0 and 1 oscillated through every short rest of a vibrato
record, `20DC` held four frames in the original against `20BE 20CD 20EB 20FA`
(siddump -t 180: 1312 of our 8554 slide lines against the original's 5962,
and 72,232 units of bend in the released-out tail against its 7,215).

The second half is the 94-row slicing: the rows a pattern opens on belong to
the event the pattern before it ended on, and were nobody's block.

`build_sng` asks for it (`rest_events`) on the files whose bytes were read,
`note_passes.REST_GATE_VERIFIED`; forced on the other 21 files the pass
reaches it reads both ways (the set's comment), so they keep their bytes.
"""
import json
from pathlib import Path

import pytest

from corpus import CORPUS, needs_corpus
from h2g.detect import Detection
from h2g.goatwriter import _vibrato_command_pass, note_passes
from h2g.goatwriter.constants import CMD_VIBRATO
from h2g.patterns import GT_KEYOFF, GT_NO_NOTE

REST, KEYOFF, END, NOTE = GT_NO_NOTE, GT_KEYOFF, 0xFF, 0x70
VIB = {0: (7, 8)}                   # record 0 -> speed-table index 7


def _flat(rows):
    return [v for r in rows for v in r]


def _cmds(flat):
    return [(flat[k + 2], flat[k + 3]) for k in range(0, len(flat), 4)
            if flat[k] != END]


def _det(gate=4):
    return Detection(triangle_vibrato=5, triangle_gate=gate)


def test_a_short_rest_is_damped_like_a_short_note():
    pat = _flat([(NOTE, 2, 0, 0), (REST, 0, 0, 0),
                 (KEYOFF, 0, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)])
    _vibrato_command_pass(_det(), [pat], VIB, lead=1, rest_events=True)
    assert _cmds(pat) == [(CMD_VIBRATO, 0)] * 4


def test_short_circuited_the_rest_keeps_its_empty_column(monkeypatch):
    monkeypatch.setattr(note_passes, "REST_EVENT_GATE", False)
    pat = _flat([(NOTE, 2, 0, 0), (REST, 0, 0, 0),
                 (KEYOFF, 0, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)])
    _vibrato_command_pass(_det(), [pat], VIB, lead=1, rest_events=True)
    assert _cmds(pat) == [(CMD_VIBRATO, 0)] * 2 + [(0, 0)] * 2


def test_a_long_rest_keeps_the_instruments_pointer():
    """`CMP #$08 / BCC`: a rest at least as long as the gate oscillates in
    the original, so its column stays free and the pointer comes back."""
    pat = _flat([(NOTE, 2, 0, 0), (REST, 0, 0, 0), (KEYOFF, 0, 0, 0)]
                + [(REST, 0, 0, 0)] * 4 + [(END, 0, 0, 0)])
    _vibrato_command_pass(_det(), [pat], VIB, lead=1, rest_events=True)
    assert _cmds(pat)[2:] == [(0, 0)] * 5


def test_a_rest_on_an_instrument_with_no_vibrato_is_left_free():
    """Same rule as a short note: the pointer is 0 already, and the damp
    would only take the command column."""
    pat = _flat([(NOTE, 3, 0, 0), (REST, 0, 0, 0),
                 (KEYOFF, 0, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)])
    _vibrato_command_pass(_det(), [pat], VIB, lead=1, rest_events=True)
    assert _cmds(pat) == [(0, 0)] * 4


def test_a_taken_column_in_a_rest_is_kept():
    pat = _flat([(NOTE, 2, 0, 0), (KEYOFF, 0, 1, 5), (REST, 0, 1, 5),
                 (REST, 0, 0, 0), (END, 0, 0, 0)])
    _vibrato_command_pass(_det(), [pat], VIB, lead=1, rest_events=True)
    assert _cmds(pat) == [(CMD_VIBRATO, 0), (1, 5), (1, 5), (CMD_VIBRATO, 0)]


def _sliced(first_tail, lead_rows):
    a = _flat([(NOTE, 2, 0, 0)] + [(REST, 0, 0, 0)] * (first_tail - 1)
              + [(END, 0, 0, 0)])
    b = _flat([(REST, 0, 0, 0)] * lead_rows
              + [(NOTE, 2, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)])
    return [a, b]


def test_a_short_event_cut_by_the_slicing_is_damped_in_both_halves():
    pats = _sliced(2, 2)                        # 2 + 2 rows, gate 4
    _vibrato_command_pass(_det(), pats, VIB, lead=1, rest_events=True, tracks=[[0, 1, 0xFF, 0]])
    assert _cmds(pats[1])[:2] == [(CMD_VIBRATO, 0)] * 2


def test_short_circuited_the_second_half_is_nobodys(monkeypatch):
    monkeypatch.setattr(note_passes, "REST_EVENT_GATE", False)
    pats = _sliced(2, 2)
    _vibrato_command_pass(_det(), pats, VIB, lead=1, rest_events=True, tracks=[[0, 1, 0xFF, 0]])
    assert _cmds(pats[1])[:2] == [(0, 0)] * 2


def test_halves_that_add_up_to_a_long_event_are_left_alone():
    pats = _sliced(3, 2)                        # 3 + 2 rows > gate 4
    _vibrato_command_pass(_det(), pats, VIB, lead=1, rest_events=True, tracks=[[0, 1, 0xFF, 0]])
    assert _cmds(pats[1])[:2] == [(0, 0)] * 2


def test_a_second_half_reached_from_a_long_event_too_is_left_alone():
    """Every pattern that can play before it has to end on a short event."""
    pats = _sliced(2, 2)
    long_ = _flat([(NOTE, 2, 0, 0)] + [(REST, 0, 0, 0)] * 5
                  + [(END, 0, 0, 0)])
    pats.append(long_)
    _vibrato_command_pass(_det(), pats, VIB, lead=1, rest_events=True,
                          tracks=[[0, 1, 0xFF, 0], [2, 1, 0xFF, 0]])
    assert _cmds(pats[1])[:2] == [(0, 0)] * 2


def test_a_cut_rest_is_damped_past_the_slice_as_well():
    a = _flat([(NOTE, 2, 0, 0), (REST, 0, 0, 0), (KEYOFF, 0, 0, 0),
               (END, 0, 0, 0)])
    b = _flat([(REST, 0, 0, 0), (NOTE, 2, 0, 0), (REST, 0, 0, 0),
               (END, 0, 0, 0)])
    _vibrato_command_pass(_det(), [a, b], VIB, lead=1, rest_events=True,
                          tracks=[[0, 1, 0xFF, 0]])
    assert _cmds(a)[2] == (CMD_VIBRATO, 0)
    assert _cmds(b)[0] == (CMD_VIBRATO, 0)


@needs_corpus
def test_battle_of_britain_short_rests_and_cut_events_are_damped():
    """The converted file: the short rests of its vibrato records and the
    short events the slicing cut take `$04 00`, counted in the log."""
    import fidelity
    from h2g.convert import convert
    name = "Battle_of_Britain.sid"
    presets = Path(__file__).resolve().parents[2] / "presets.json"
    opts = fidelity._preset_opts(json.loads(presets.read_text("utf-8")), name)
    log = []
    convert(str(CORPUS / name), log=log.append, **opts)
    line = next(l for l in log if str(l).startswith("Vibrato command"))
    assert "201 rest(s) shorter than the gate damped" in line, line
    assert ("27 short event(s) damped on past the pattern they were cut in"
            in line), line


def test_the_pass_asks_for_nothing_unless_told():
    """`rest_events` is off by default: a file outside `REST_GATE_VERIFIED`
    keeps the bytes it had."""
    pat = _flat([(NOTE, 2, 0, 0), (REST, 0, 0, 0),
                 (KEYOFF, 0, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)])
    _vibrato_command_pass(_det(), [pat], VIB, lead=1)
    assert _cmds(pat) == [(CMD_VIBRATO, 0)] * 2 + [(0, 0)] * 2


def test_the_verified_set_is_what_build_passes():
    import inspect
    from h2g.goatwriter import build
    assert note_passes.REST_GATE_VERIFIED == frozenset({"Battle of Britain"})
    src = inspect.getsource(build._build_sng)
    assert "in _gw_note_passes.REST_GATE_VERIFIED" in src

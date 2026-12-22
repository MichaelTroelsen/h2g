"""A tied slide event starts its slide on its own row (h2g.slide_tie_row).

Thanatos voice 2, frame 1068 `09C4`, then `-$40` a frame for 14 frames; ours
tied on row 0 and slid from the next row, 3.75 frames late, with the frame-held
vibrato's command rows cancelling every fourth step (`C:/t/aud-gap-thanatos-r2`).
"""
import inspect
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity
import songview
from corpus import CORPUS, needs_corpus
from h2g.goatwriter import slide_tie_row as st
from h2g.convert import convert
from h2g.goatwriter.constants import CMD_SETWAVEPTR, CMD_TONEPORTA

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
REST, NOTE, INS = 0xBD, 0x8B, 4
EMPTY = [REST, 0, 0, 0]
TIE = [NOTE, 0, CMD_TONEPORTA, 0]
SLIDE = [REST, 0, 2, 1]


def flat(*rows):
    return [b for r in rows for b in r] + [0xFF, 0, 0, 0]


def event(prefix=None):
    return flat(*(prefix or [[NOTE, INS, 0, 0], EMPTY, EMPTY]), EMPTY, TIE,
                SLIDE, SLIDE, SLIDE)


def test_off_by_default():
    assert inspect.signature(convert).parameters["slide_tie_row"].default is False


def test_a_same_note_tied_slide_is_planned_with_its_row_count():
    rows = event()
    plan = st.plan_pattern(rows)
    assert len(plan) == 1
    r, cmd, dat, k, ins = plan[0]
    assert rows[4 * r:4 * r + 4] == TIE
    assert (cmd, dat, k, ins) == (2, 1, 4, INS)    # the tie row and 3 hold rows


@pytest.mark.parametrize("change", ["note", "slide_between", "keyoff",
                                    "row_before", "no_instrument"])
def test_what_it_cannot_prove_keeps_its_tie(change):
    rows = [[NOTE, INS, 0, 0], EMPTY, EMPTY, EMPTY]
    tie = list(TIE)
    if change == "note":
        tie[0] = NOTE + 2
    elif change == "slide_between":
        rows[1] = list(SLIDE)
    elif change == "keyoff":
        rows[2] = [0xBE, 0, 0, 0]
    elif change == "row_before":
        rows[3] = [REST, 0, 9, 3]
    elif change == "no_instrument":
        rows[0] = [NOTE, 0, 0, 0]
    assert st.plan_pattern(flat(*rows, tie, SLIDE, SLIDE)) == []


def test_the_first_note_of_a_pattern_keeps_its_tie():
    assert st.plan_pattern(flat([REST, INS, 0, 0], EMPTY, TIE, SLIDE)) == []


def test_loop_target_is_the_jump_the_program_ends_in():
    wtbl = [(0x41, 0), (0x02, 0x80), (0xF4, 13), (0x02, 0x80), (0xFF, 3)]
    assert st.loop_target(wtbl, 1) == 3
    assert st.loop_target([(0x41, 0), (0xFF, 0)], 1) is None
    assert st.loop_target(wtbl, 0) is None


def run(rows, calls):
    """The call (1-based, the init call runs no row) each wavetable command
    row executes on, by gplay.c's loop: a delay row `d` holds `d + 1` calls,
    a command row one, `$FF` jumps for free."""
    ptr, wait, hits = 1, 0, []
    for call in range(1, calls + 1):
        left, right = rows[ptr - 1]
        if left <= 0x0F:
            if left != wait:
                wait += 1
                continue
        else:
            hits.append((call, left, right))
        wait = 0
        ptr += 1
        if rows[ptr - 1][0] == 0xFF:
            ptr = rows[ptr - 1][1]
    return hits


@pytest.mark.parametrize("m,c", [(3, 12), (4, 15), (4, 16), (5, 20)])
def test_the_tie_lands_on_row_zero_and_the_slide_is_cancelled_to_call_m(m, c):
    """The tie runs on calls c + 1 .. c + m - 1 of the pointer row (the first m - 1
    calls of the event, each cancels its call's slide step) and nothing
    else runs until the jump, which is the event's last call."""
    k = 4
    rows = st.slide_tie_program(c, k * c, 1, m)
    assert rows[-1] == (0xFF, 1)
    hits = [h for h in run(rows[:-1] + [(0x00, 0x80)] * 3, c + k * c)]
    assert [h[0] for h in hits] == list(range(c + 1, c + m))
    assert {(h[1], h[2]) for h in hits} == {(0xF3, 0)}
    assert sum(left + 1 for left, _ in rows if left < 0x10) \
        + (m - 1) + 0 == c + k * c


def _opts(on):
    doc = json.loads(PRESETS.read_text())
    return dict(fidelity._preset_opts(doc, "Thanatos.sid"), slide_tie_row=on)


@needs_corpus
def test_thanatos_moves_its_same_note_tied_slides_and_nothing_else():
    lines = []
    off = convert(str(CORPUS / "Thanatos.sid"), log=lambda m: None, **_opts(False))
    on = convert(str(CORPUS / "Thanatos.sid"), log=lines.append, **_opts(True))
    assert any("slide_tie_row: 14 tied slide event(s)" in m for m in lines)
    a, b = songview.parse_sng(off), songview.parse_sng(on)
    assert a.tracks == b.tracks and len(a.patterns) == len(b.patterns)
    assert [(i.ad, i.sr, i.wave_ptr) for i in a.instruments] == \
        [(i.ad, i.sr, i.wave_ptr) for i in b.instruments]
    changed = 0
    for pa, pb in zip(a.patterns, b.patterns):
        for r in range(len(pa) // 4):
            ra, rb = pa[4 * r:4 * r + 4], pb[4 * r:4 * r + 4]
            if ra == rb:
                continue
            changed += 1
            # the tie row became the slide, the row before points at the program
            if ra[2] == CMD_TONEPORTA:
                assert rb == [REST, 0, 2, rb[3]] or rb[2] in (1, 2)
            else:
                assert ra == EMPTY and rb[2] == CMD_SETWAVEPTR
    assert changed == 28
    wa, wb = a.tables["WTBL"], b.tables["WTBL"]
    assert wb[:len(wa)] == wa and len(wb) > len(wa)
    # every program ends in a jump back into a record's own loop
    assert wb[-1][0] == 0xFF and 0 < wb[-1][1] <= len(wa)


@needs_corpus
def test_a_song_at_the_player_rate_is_unchanged():
    doc = json.loads(PRESETS.read_text())
    o = dict(fidelity._preset_opts(doc, "Commando.sid"))
    off = convert(str(CORPUS / "Commando.sid"), log=lambda m: None,
                  **dict(o, slide_tie_row=False))
    on = convert(str(CORPUS / "Commando.sid"), log=lambda m: None,
                 **dict(o, slide_tie_row=True))
    assert on == off

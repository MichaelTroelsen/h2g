"""The pre-note hard restart (goatwriter.pre_note_hr).

The six interleaved-classic players write a constant AD/SR pair exactly 2
frames before every gate-on of a note of seven frames or more. Goattracker has
one event before a note (gate-off welded to the hard restart), so the pass puts
`CMD_SETWAVEPTR` on the rest row before the note, pointing at a wavetable
program that waits and then writes the pair.

The synthetic songs below are one record whose program is `41 00 / FF 00`
(stops at once), rows of 15 calls, multiplier 4: the next note's gate edge
shows one call after its tick 0 (`ONSET_CALL`), so AD lands on call 8 of the
last row, 8 calls before that edge, and SR the call before.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.goatwriter import HEADER_LEN                        # noqa: E402
from h2g.goatwriter import pre_note_hr as hr                 # noqa: E402

import songview                                              # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
C4 = 0x60 + 12 * 4
REST, KEYOFF, END = 0xBD, 0xBE, 0xFF
SETWAVEPTR, TONEPORTA = 8, 3
ROW, MULT = 15, 4
PAIR = (0x0F, 0x01)


def record(wptr):
    r = bytearray(25)
    r[2] = wptr
    r[7] = 0x8E
    return bytes(r)


def song(patterns, orders, wtbl, wptrs=(1,)):
    out = bytearray(b"GTS5" + bytes(HEADER_LEN - 4))
    out.append(1)
    tracks = [list(o) + [0xFF, 0x00] for o in orders]
    tracks += [[0xFF, 0x00]] * (3 - len(tracks))
    for track in tracks:
        out.append(len(track) - 1)
        out += bytes(track)
    out.append(len(wptrs))
    for w in wptrs:
        out += record(w)
    out.append(len(wtbl))
    out += bytes(left for left, _ in wtbl) + bytes(right for _, right in wtbl)
    for _ in range(3):                       # pulse, filter, speed tables
        out.append(0)
    out.append(len(patterns))
    for rows in patterns:
        out.append(len(rows) + 1)
        for row in rows:
            out += bytes(row)
        out += bytes([END, 0, 0, 0])
    return bytes(out)


STOPS = [(0x41, 0x00), (0xFF, 0x00)]
LOOPS = [(0x41, 0x00), (0x02, 0x80), (0x81, 0xD0), (0xFF, 0x02)]
NOTE = (C4, 1, 0, 0)
HOLD = (REST, 0, 0, 0)
TIE = (C4 + 2, 0, TONEPORTA, 0)
FOUR_ROWS = [NOTE, HOLD, HOLD, HOLD, NOTE, HOLD, HOLD, HOLD]


def run(blob, calls=(ROW,), mult=MULT, pair=PAIR):
    return hr.write_pre_note_hr(blob, list(calls), mult, pair)


def rows_of(blob, pattern=0):
    p = songview.parse_sng(blob).patterns[pattern]
    return [tuple(p[4 * r:4 * r + 4]) for r in range(len(p) // 4)]


def wave_rows(blob):
    return songview.parse_sng(blob).tables["WTBL"]


def program_writes(wtbl, ptr, calls):
    """(call, left, right) of every command row the program runs in `calls`
    calls from 1-based `ptr` (gplay.c:670-720: a delay row `d` holds `d + 1`
    calls, a command row runs once and skips the tick-N effects, a jump is
    followed in the call that reaches it)."""
    out, wait = [], 0
    for call in range(calls):
        if not 1 <= ptr <= len(wtbl):
            break
        left, right = wtbl[ptr - 1]
        if left <= 0x0F:
            if left != wait:
                wait += 1
                continue
        elif left >= 0xF0:
            out.append((call, left, right))
        wait = 0
        ptr += 1
        if 1 <= ptr <= len(wtbl) and wtbl[ptr - 1][0] == 0xFF:
            ptr = wtbl[ptr - 1][1]
    return out


def test_min_note_rows_is_seven_frames_in_rows():
    assert hr.min_note_rows(15, 4) == 2         # 28 calls: two 15-call rows
    assert hr.min_note_rows(6, 1) == 2          # 7 calls: two 6-call rows
    assert hr.min_note_rows(3, 1) == 3          # 7 calls: three 3-call rows
    assert hr.min_note_rows(0, 4) == 0


def test_delay_rows_hold_exactly_the_calls_asked():
    assert hr.delay_rows(7) == [(6, 0x80)]
    assert hr.delay_rows(16) == [(15, 0x80)]
    assert hr.delay_rows(17) == [(15, 0x80), (0, 0x80)]
    assert sum(left + 1 for left, _ in hr.delay_rows(40)) == 40
    assert hr.delay_rows(0) == []


def test_block_writes_the_pair_two_frames_before_the_next_row():
    block = hr.hr_block(ROW, MULT, PAIR)
    assert block[-1] == (0xFF, 0x00)
    got = program_writes(block, 1, ROW + 4)
    # AD at call 15 + 1 - 2 * 4 = 8, SR the call before.
    assert got == [(7, 0xF6, 0x01), (8, 0xF5, 0x0F)]
    # A gate that opens on tick 0 itself puts it one call earlier.
    assert program_writes(hr.hr_block(ROW, MULT, PAIR, onset=0), 1, ROW) == [
        (6, 0xF6, 0x01), (7, 0xF5, 0x0F)]
    # SR alone lands on the lead itself.
    assert program_writes(hr.hr_block(ROW, MULT, PAIR, with_ad=False), 1,
                          ROW) == [(8, 0xF6, 0x01)]
    assert hr.hr_block(8, MULT, PAIR) is None       # row no longer than lead


def test_find_hr_pair_reads_the_player_bytes():
    play = bytes([0xA9, 0x0F, 0x99, 0x05, 0xD4, 0xA9, 0x01, 0x99, 0x06, 0xD4])
    assert hr.find_hr_pair(b"\x00" * 9 + play + b"\x60") == (0x0F, 0x01)
    assert hr.find_hr_pair(b"\x00" * 40) is None
    other = bytes([0xA9, 0xFF, 0x9D, 0x05, 0xD4, 0xA9, 0xF0, 0x9D, 0x06, 0xD4])
    assert hr.find_hr_pair(play + other) is None    # two pairs: ambiguous


def test_the_rest_row_before_a_note_points_at_the_program():
    blob = song([FOUR_ROWS], [[0]], STOPS)
    got = run(blob)
    rows = rows_of(got)
    block = len(STOPS) + 1
    assert rows[3] == (REST, 0, SETWAVEPTR, block)
    assert rows[7] == (REST, 0, SETWAVEPTR, block)      # the restart's note
    assert rows[1] == HOLD and rows[2] == HOLD
    wtbl = wave_rows(got)
    assert wtbl[:2] == STOPS and len(wtbl) == 2 + 4
    assert program_writes(wtbl, block, ROW) == [(7, 0xF6, 0x01), (8, 0xF5, 0x0F)]


def test_nothing_changes_without_a_pair_or_with_the_seam_off():
    blob = song([FOUR_ROWS], [[0]], STOPS)
    assert run(blob, pair=None) == blob
    hr.ENABLED = False
    try:
        assert run(blob) == blob
    finally:
        hr.ENABLED = True
    assert run(blob) != blob


def test_a_row_no_longer_than_the_lead_is_left_alone():
    blob = song([FOUR_ROWS], [[0]], STOPS)
    assert run(blob, calls=(8,)) == blob


def test_a_one_row_note_has_no_rest_row_to_carry_one():
    rows = [NOTE, NOTE, NOTE, HOLD, HOLD]
    got = rows_of(run(song([rows], [[0]], STOPS)))
    assert got[:3] == [NOTE, NOTE, NOTE]


def test_a_note_shorter_than_seven_frames_is_left_alone():
    # Rows of 6 calls at multiplier 1: seven frames is 7 calls, two rows. A
    # row of 3 wants three: [note, rest, note] spans only two.
    rows = [NOTE, HOLD, NOTE, HOLD, HOLD, HOLD, NOTE, HOLD]
    got = rows_of(run(song([rows], [[0]], STOPS), calls=(3,), mult=1))
    assert got[1] == HOLD                       # two rows of 3: 6 < 7
    assert got[5][2] == SETWAVEPTR              # four rows of 3: 12 >= 7


def test_a_tied_note_is_not_preceded_by_a_restart():
    rows = [NOTE, HOLD, HOLD, TIE, HOLD, HOLD, HOLD, HOLD]
    got = rows_of(run(song([rows], [[0]], STOPS)))
    assert got[2] == HOLD


def test_a_row_carrying_an_instrument_or_a_command_is_kept():
    rows = [NOTE, HOLD, (REST, 2, 0, 0), NOTE, HOLD, (REST, 0, 9, 0x40), NOTE]
    got = rows_of(run(song([rows], [[0]], STOPS, wptrs=(1, 1))))
    assert got[2] == (REST, 2, 0, 0)
    assert got[5] == (REST, 0, 9, 0x40)


def test_a_looping_program_is_not_cut():
    """An arpeggio loop is still running on the note's last row: SETWAVEPTR
    would stop it."""
    blob = song([FOUR_ROWS], [[0]], LOOPS)
    assert run(blob) == blob


def test_a_setwaveptr_on_the_note_row_replaces_the_records_program():
    """The record's program stops, the note row starts a loop (the shape of
    Go_Go_Dash's `08 77`): nothing to write. The reverse is written."""
    looped = [(NOTE[0], 1, SETWAVEPTR, 3), HOLD, HOLD, HOLD, NOTE, HOLD, HOLD, HOLD]
    table = [(0x41, 0x00), (0xFF, 0x00), (0x41, 0x00), (0x02, 0x80), (0xFF, 0x03)]
    blob = song([looped], [[0]], table)
    got = rows_of(run(blob))
    assert got[3] == HOLD
    assert got[7][2] == SETWAVEPTR                # the second note: plain
    stops = [(NOTE[0], 1, SETWAVEPTR, 1), HOLD, HOLD, HOLD, NOTE, HOLD, HOLD, HOLD]
    got = rows_of(run(song([stops], [[0]], table, wptrs=(3,))))
    assert got[3][2] == SETWAVEPTR and got[3][3] > 5


def test_a_program_still_running_when_the_row_starts_is_not_cut():
    long_program = [(0x0F, 0x80)] * 3 + [(0xFF, 0x00)]      # 48 calls
    rows = [NOTE, HOLD, HOLD, HOLD, NOTE, HOLD, HOLD, HOLD, HOLD, HOLD, NOTE]
    got = rows_of(run(song([rows], [[0]], long_program)))
    # Row 3 starts 45 calls in: still running. Nothing is written there; the
    # second note's last rest row (9, 75 calls in) is past the 48.
    assert got[3] == HOLD
    assert got[9][2] == SETWAVEPTR


def test_a_pattern_two_positions_want_differently_is_copied():
    """Pattern 1 follows a note in pattern 0 (the note began earlier, so the
    program is unknown: left alone) and opens on its own note in track 1."""
    shared = [(REST, 0, 0, 0), HOLD, HOLD, NOTE, HOLD, HOLD]
    entry = [NOTE, HOLD, HOLD]
    blob = song([shared, entry], [[1, 0], [0]], STOPS)
    got = run(blob)
    parsed = songview.parse_sng(got)
    assert len(parsed.patterns) == 3, "one copy for the position that agrees"
    assert parsed.tracks[0][1] != parsed.tracks[1][0]


@needs_corpus
def test_go_go_dash_writes_the_pair_before_its_settled_notes():
    doc = json.loads((REPO_ROOT / "presets.json").read_text())
    base = fidelity._preset_opts(doc, "Go_Go_Dash.sid")
    # v0.5.716: Go_Go_Dash ships the key; compare against it turned off.
    assert base.get("pre_note_hr") is True
    path = str(CORPUS / "Go_Go_Dash.sid")
    plain = fidelity.convert(path, log=lambda *_: None, **dict(base, pre_note_hr=False))
    lines = []
    got = fidelity.convert(path, log=lines.append, **dict(base, pre_note_hr=True))
    assert any(l.startswith("Pre-note hard restart") for l in lines)

    def pointers(blob):
        return sum(p[4 * r + 2] == SETWAVEPTR and p[4 * r] == REST
                   for p in songview.parse_sng(blob).patterns
                   for r in range(len(p) // 4))
    assert pointers(got) > pointers(plain) + 500
    wtbl = songview.parse_sng(got).tables["WTBL"]
    assert wtbl[-4:] == [(6, 0x80), (0xF6, 0x01), (0xF5, 0x0F), (0xFF, 0x00)]
    hr.ENABLED = False
    try:
        off = fidelity.convert(path, log=lambda *_: None,
                               **dict(base, pre_note_hr=True))
    finally:
        hr.ENABLED = True
    assert off == plain

"""The frame-held vibrato at the player rate (`vibrato_hold` on a multiplier-1 song).

I_Ball packs at `-S1` with rows of 3 calls. The instrument vibrato Goattracker
runs is a continuous effect, and the packed player runs none on tick 0 of a row
(`REALTIMEOPTIMIZATION`, player.s:982-987), so one call in three holds the pitch
where the original's vibrato moves every frame (`15EB 1727 1863 1727 15EB 14AF
1373 14AF`, a step of $13C a frame; ours `15EE 173C 173C 15EE 14A0 14A0 1352`).
`travel` read 0.72x and `depth` 0.82x for that alone: packing with `-R0` (no
tick-0 skip) and an entry that skips the row compensation reads 1.06x on both.

A wavetable command row `$F4 nn` is not an effect and runs on every call, so the
held program of `h2g.vibrato_hold` reaches the original's one-step-a-frame
without touching the packer. It was gated off below a multiplier of 2; that
gate is gone, and the first step is the original's own gate (`counter < 4`)
rather than the instrument vibrato's delay, which counted from a different
call (C:/t/listen-sub99-i-ball).
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import vibrato_hold as vh                           # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter.constants import (CMD_SETWAVEPTR,        # noqa: E402
                                      CMD_TONEPORTA, GT_REST, HEADER_LEN)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PRESETS = REPO_ROOT / "presets.json"
STEP = (vh._WAVECMD_VIBRATO, 10)


def run_program(rows, start, calls):
    """Which calls execute a `$F4` row, by gplay.c's wavetable loop: a delay row
    `d` holds `d + 1` calls, any other row one, `$FF` jumps for free."""
    ptr, wavetime, hits = start, 0, []
    for call in range(calls):
        left, right = rows[ptr - 1]
        if left <= 0x0F:
            if left != wavetime:
                wavetime += 1
                continue
        elif left == vh._WAVECMD_VIBRATO:
            hits.append(call)
        wavetime = 0
        ptr += 1
        if rows[ptr - 1][0] == 0xFF:
            ptr = rows[ptr - 1][1]
    return hits


def test_a_one_call_lattice_steps_every_call_from_the_first():
    """Three firstwave rows, then a step on every call: the loop is the step row
    and a jump back to it, and the jump costs no call."""
    events = {0: (0x11, 0x00), 1: (0x11, 0x80), 2: (0x11, 0x80)}
    rows = vh._held_rows(events, 3, STEP, 4, 1, 1)
    assert rows[-1][0] == 0xFF
    hits = run_program(rows, 1, 40)
    assert hits == list(range(4, 40))


def _preset_opts(on):
    doc = json.loads(PRESETS.read_text())
    return dict(fidelity._preset_opts(doc, "I_Ball.sid"), vibrato_hold=on)


def _convert(on):
    lines = []
    blob = convert(str(CORPUS / "I_Ball.sid"), log=lines.append,
                   **_preset_opts(on))
    return songview.parse_sng(blob), lines


@needs_corpus
def test_i_ball_takes_its_vibrato_records_as_held_programs():
    off, _ = _convert(False)
    on, lines = _convert(True)
    assert any("Frame-held vibrato" in m and "every 1 calls" in m
               for m in lines)
    assert [i for i in off.instruments if i.vib_ptr]
    assert not [i for i in on.instruments if i.vib_ptr]
    assert [(i.ad, i.sr) for i in off.instruments] == \
        [(i.ad, i.sr) for i in on.instruments]
    # The one difference in the patterns is the ties under a held record,
    # which lose their note (`retie_held_notes`).
    assert len(off.patterns) == len(on.patterns)
    for before, after in zip(off.patterns, on.patterns):
        for r in range(0, len(before), 4):
            if before[r:r + 4] != after[r:r + 4]:
                assert before[r + 2] == CMD_TONEPORTA
                assert after[r] == GT_REST


@needs_corpus
def test_i_ball_steps_every_call_from_the_original_gate():
    """`$0999`'s held program first steps on call 4 (the gate `counter $E564,X <
    4` is four frames from the note) and on every call after it."""
    on, _ = _convert(True)
    wave = on.tables["WTBL"]
    held = [i for i in on.instruments if i.adsr == "$0999" and i.wave_ptr]
    assert held
    for rec in held:
        hits = run_program(wave, rec.wave_ptr, 60)
        assert hits[0] == 4, (rec.number, hits[:4])
        assert hits == list(range(4, 60)), rec.number


def test_a_waveform_row_after_another_note_keeps_its_note():
    """I_Ball `$0F`'s program, `41 00 / 17 C5 x3 / 41 00`: the last row is what
    puts the voice back on its note. A later "+0" has nothing to restore."""
    events = {0: (0x41, 0x00), 1: (0x17, 0xC5), 2: (0x17, 0xC5),
              3: (0x17, 0xC5), 4: (0x41, 0x00), 5: (0x41, 0x00)}
    kept = vh.kept_events(events)
    assert kept[4] == (0x41, 0x00)
    assert kept[5] == (0x41, vh.GT_WAVE_NO_NOTE)


def _song(orders, patterns):
    """The header and orderlists `retie_held_notes` reads, then the patterns,
    and each pattern's (offset, rows)."""
    blob = bytearray(HEADER_LEN) + bytes([1])
    for order in orders:
        blob += bytes([len(order) + 1, *order, 0xFF, 0])
    at = []
    for rows in patterns:
        at.append((len(blob), len(rows)))
        for row in rows:
            blob += bytes(row)
    return blob, at


def _row(blob, at, pattern, r):
    start = at[pattern][0] + r * 4
    return tuple(blob[start:start + 4])


def test_a_tie_under_a_held_record_restarts_the_loop_on_the_tied_note():
    tie = CMD_TONEPORTA
    rows = [(0x80, 1, 0, 0), (0x82, 1, tie, 0), (0x82, 0, tie, 0),
            (0x7D, 0, tie, 0)]
    # Voice 0 plays it as written and two semitones up; 1 and 2 rest.
    blob, at = _song([[0, 0xF2, 0], [1], [1]], [rows, [(GT_REST, 0, 0, 0)]])
    wtbl = [(0x41, 0x00), (0xF4, 0x01), (0xFF, 0x02)]
    assert vh.retie_held_notes(blob, at, {1: (0x41, 2)}, wtbl) == 3
    assert _row(blob, at, 0, 0) == (0x80, 1, 0, 0)
    up = _row(blob, at, 0, 1)
    assert up[:3] == (GT_REST, 1, CMD_SETWAVEPTR)
    assert wtbl[up[3] - 1:up[3] + 1] == [(0x41, 2), (0xFF, 2)]
    # A tie to the note already sounding would only restart the swing.
    assert _row(blob, at, 0, 2) == (GT_REST, 0, 0, 0)
    down = _row(blob, at, 0, 3)
    assert down[:3] == (GT_REST, 0, CMD_SETWAVEPTR)
    assert wtbl[down[3] - 1:down[3] + 1] == [(0x41, -3 & 0x7F), (0xFF, 2)]


def test_a_tie_two_positions_read_differently_is_left_alone():
    """The second pattern's tie follows a `$80` strike in one voice and a
    `$81` strike in the other: no one relative note serves both."""
    tied = [(0x84, 0, CMD_TONEPORTA, 0)]
    blob, at = _song([[0, 2], [1, 2], [3]],
                     [[(0x80, 1, 0, 0)], [(0x81, 1, 0, 0)], tied,
                      [(GT_REST, 0, 0, 0)]])
    wtbl = [(0x41, 0x00), (0xF4, 0x01), (0xFF, 0x02)]
    assert vh.retie_held_notes(blob, at, {1: (0x41, 2)}, wtbl) == 0
    assert _row(blob, at, 2, 0) == tied[0]
    assert len(wtbl) == 3


@needs_corpus
def test_i_ball_ties_under_a_held_record_reach_their_note():
    """Every tie the held programs would have swallowed restarts on the note
    the pattern tied to: its interval above the channel's struck note."""
    off, _ = _convert(False)
    on, _ = _convert(True)
    wave = on.tables["WTBL"]
    restarted = 0
    for order in off.tracks:
        struck, transpose = None, 0
        for entry in order[:order.index(0xFF)]:
            if entry >= 0xE0:
                transpose = entry - 0xF0
                continue
            if entry >= len(off.patterns):
                continue
            before, after = off.patterns[entry], on.patterns[entry]
            for r in range(0, len(before), 4):
                note, command = before[r], before[r + 2]
                if not 0x60 <= note < GT_REST:
                    continue
                if command != CMD_TONEPORTA:
                    struck = note + transpose
                elif after[r + 2] == CMD_SETWAVEPTR:
                    ptr = after[r + 3]
                    assert wave[ptr - 1][1] == (note + transpose - struck) & 0x7F
                    assert wave[ptr][0] == 0xFF
                    assert wave[wave[ptr][1] - 1][0] == vh._WAVECMD_VIBRATO
                    restarted += 1
    assert restarted

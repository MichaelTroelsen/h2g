"""A tie's pulse resync waits behind the rows the envelope pass will fill.

`collect_pulse_phases(tie_hold=N)` puts the resync `CMD_SETPULSEPTR` on the
first hold row behind an EMPTY row after a tie, because an empty row is the
only thing that hands the voice back to the instrument's vibrato
(`CMD_DONOTHING`, gplay.c:383-386): a `CMD_SETPULSEPTR` leaves the running
command alone (gplay.c:441-451), so the tie's `CMD_TONEPORTA 00` keeps the
frequency still until one.

The walk runs BEFORE `goatwriter.note_passes._tied_instrument_envelopes`
(convert.py plans, `build_sng` writes the envelope rows), and that pass puts
the new instrument's `CMD_SETAD` on the tie's first hold row (and `CMD_SETSR`
on the row before the tie). The walk read that row as empty, so the resync
landed on the row straight behind it -- and the envelope row sat between the
tie and the "empty" row, which was therefore the first row with a command and
not the first empty one: the vibrato began a row (3 calls at -S1) late.
Sigma_Seven, whose ties all change instrument: pulse_tie_hold forced, `bend`
.648 -> .629, `travel` .677 -> .659, `vib` .920 -> .898, `slides` 2949 ->
2878 (C:/t/pulse-tie-hold-707/ab_forced.md; the reason the song was refused
there). `_envelope_rows` asks the envelope pass itself which rows it will
write, on a copy, and the walk treats them as occupied.
"""
import sys
from pathlib import Path

import pytest

PYTHON_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

from h2g import patterns as P                                    # noqa: E402
from h2g.convert import convert                                  # noqa: E402
from h2g.goatwriter import PulseBoundsSim                        # noqa: E402

CORPUS = Path(r"C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
needs_corpus = pytest.mark.skipif(not CORPUS.exists(),
                                  reason="Hubbard_Rob corpus not present")

REST = P.GT_REST
NOTE = P.GT_FIRSTNOTE + 24
A, B = 2, 3                         # the held instrument, the one tied into


def _pattern(rows):
    flat = []
    for note, instr, cmd, data in rows:
        flat += [note, instr, cmd, data]
    flat += [P.GT_END_PATTERN, 0, 0, 0]
    return flat


def _tie_into_b(after):
    """Row 0 attacks under A, rows 1-3 hold, row 4 TIES into B."""
    rows = [(NOTE, A, 0, 0)] + [(REST, 0, 0, 0)] * 3
    rows += [(NOTE + 2, B, P.CMD_TONEPORTA, 0)]
    return rows + after


TRACKS = [[0, P.GT_ORDER_RESTART, 0], [P.GT_ORDER_RESTART, 0],
          [P.GT_ORDER_RESTART, 0]]


def _walk(rows):
    sims = {A: PulseBoundsSim(0x100, 0x20, 0x0, 0xF),
            B: PulseBoundsSim(0x100, 0x10, 0x0, 0xF)}
    return P.collect_pulse_phases(
        [_pattern(rows)], TRACKS, [6], sims, free_rows={0: frozenset({4})},
        calls_per_frame=3, tie_hold=P.PULSE_TIE_HOLD_ROWS, notes=False)


def test_the_envelope_pass_is_asked_which_rows_it_fills():
    pats = [_pattern(_tie_into_b([(REST, 0, 0, 0)] * 4))]
    # SR on the free row before the tie, AD on the tie's first hold row.
    assert P._envelope_rows(pats, TRACKS) == frozenset({(0, 3), (0, 5)})
    # A tie into the SAME instrument re-writes what the chip holds: nothing.
    same = [_pattern([(NOTE, A, 0, 0)] + [(REST, 0, 0, 0)] * 3
                     + [(NOTE + 2, A, P.CMD_TONEPORTA, 0)]
                     + [(REST, 0, 0, 0)] * 4)]
    assert P._envelope_rows(same, TRACKS) == frozenset()


def test_the_resync_waits_for_an_empty_row_behind_the_envelope_row():
    got = _walk(_tie_into_b([(REST, 0, 0, 0)] * 4))
    assert got is not None
    ((_, _, planned),) = got[1]
    # Row 4 ties into B, row 5 will hold its CMD_SETAD, row 6 is the empty
    # row that restarts the vibrato, row 7 is behind it.
    # A: row 0 attacks (1 held frame, $20) + rows 1-3 (2 frames each) = 7
    # steps -> $1E0 at the tie. B (state carried over, $10 a step): the tie's
    # fetch frame holds (1) + rows 5, 6 (2 each) = 5 steps -> $230 at row 7.
    assert list(planned) == [7]
    assert planned[7] == (B, (0x230, +1))


def test_with_no_envelope_row_owed_the_resync_keeps_its_row():
    # The tie names the instrument the channel holds: no envelope row, so row
    # 5 is the bare row after the tie and the resync stays two rows on (row 6).
    rows = ([(NOTE, A, 0, 0)] + [(REST, 0, 0, 0)] * 3
            + [(NOTE + 2, A, P.CMD_TONEPORTA, 0)] + [(REST, 0, 0, 0)] * 4)
    sims = {A: PulseBoundsSim(0x100, 0x20, 0x0, 0xF)}
    got = P.collect_pulse_phases(
        [_pattern(rows)], TRACKS, [6], sims, free_rows={0: frozenset({4})},
        calls_per_frame=3, tie_hold=P.PULSE_TIE_HOLD_ROWS, notes=False)
    ((_, _, planned),) = got[1]
    assert list(planned) == [6]


def test_both_envelope_rows_after_the_tie_push_the_wait_past_the_limit_by_their_count():
    # No free row before the tie (row 3 carries a command): the pass writes
    # SR on row 5 and AD on row 6, so the first empty row is row 7 and the
    # resync is row 8 -- still planned, though PULSE_TIE_HOLD_ROWS is 3.
    rows = ([(NOTE, A, 0, 0)] + [(REST, 0, 0, 0)] * 2 + [(REST, 0, 9, 0x11)]
            + [(NOTE + 2, B, P.CMD_TONEPORTA, 0)] + [(REST, 0, 0, 0)] * 6)
    got = _walk(rows)
    assert got is not None
    ((_, _, planned),) = got[1]
    assert list(planned) == [8]


@needs_corpus
def test_sigma_seven_ties_leave_the_row_behind_the_envelope_empty():
    import json
    import fidelity
    import songview
    name = "Sigma_Seven.sid"
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text(
        encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, name), pulse_tie_hold=True)
    song = songview.parse_sng(convert(str(CORPUS / name),
                                      log=lambda m: None, **opts))
    seen = bad = 0
    for pat in song.patterns:
        n = len(pat) // 4
        for r in range(n - 3):
            cmd = [pat[4 * (r + k) + 2] for k in range(4)]
            if cmd[0] == P.CMD_TONEPORTA and cmd[1] == P.CMD_SETAD:
                seen += 1
                # the row behind the AD row hands the voice back to the
                # instrument's vibrato: it must not carry the pulse pointer
                bad += cmd[2] == P.CMD_SETPULSEPTR
    assert seen >= 20, seen
    assert bad == 0, (bad, seen)

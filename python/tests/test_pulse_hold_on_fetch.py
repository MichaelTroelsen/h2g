"""The bounds-engine player's pulse sweep holds one frame on every row fetch.

**The mechanism.** A voice that fetches a note runs the note-start code behind
the reseed gate (`LDA note / BMI skip / ... STA $D402,Y`) and leaves it by a
`JMP` to the voice-loop tail (Knucklebusters `$056B ... $05C2 JMP $0851`;
Saboteur_II `$F162 ... JMP $F45F`) without falling into the effects block that
holds the sweep (`$06B5`). So the width does not step on the frame a voice
fetches, a TIE (a bit-7 note, which does not reseed) included: the original's
free-running width holds one frame at every tie. Goattracker's table steps
through it, because the tie row's command column is its `CMD_TONEPORTA` and
takes no `CMD_SETPULSEPTR` of its own.

Read off a program-counter trace of the originals (a scratch tool over
`siddump-rt`'s CPU, 60 s of the start subtune of each of the 29 files with the
shape; the gate block runs in 27 of them): the sweep block never ran in a play
call in which the gate ran for the same voice (0 of 16,339 gate voice-frames),
and every one of the 130,584 voice-frames the sweep ran in moved the width.
`detect.pulse_fetch_skips_sweep` reads the same fact off the bytes; this file
re-counts its population and pins the walk's resync.

**The emission.** `collect_pulse_phases(tie_hold=N)` plans, on the first free
hold row BEHIND AN EMPTY ROW within `N` rows after a tie, the phase the sim has
reached there (`PulseBoundsSim` already steps the held fetch frame:
`skip_first`); the plain phase entry that names re-aligns the table. The row
straight after the tie is left bare on purpose: a `CMD_SETPULSEPTR` leaves the
running command alone (gplay.c:441-451), so there the tie's `CMD_TONEPORTA 00`
would keep running (`freq = targetfreq; vibtime = 0` every call) where an empty
row hands the voice back to the instrument's vibrato (`CMD_DONOTHING`,
gplay.c:383-386). The first placement (the row straight after the tie) lowered
`slides`, `bend`, `travel` or `vib` on 14 of the 27 rows of the forced A/B
(-t 180 --presets --sound, 9f96d6f); this one on 2 of 21 (Sanxion, Sigma_Seven).
`convert(pulse_tie_hold=True)` runs the
walk for that on a file with the shape; without the option, or without the
shape, no byte moves.
"""
import sys
from pathlib import Path

import pytest

PYTHON_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

from h2g import patterns as P                                    # noqa: E402
from h2g.convert import convert                                  # noqa: E402
from h2g.detect import pulse_fetch_skips_sweep                   # noqa: E402
from h2g.goatwriter import PulseBoundsSim, pulse_reseed_gated    # noqa: E402
from h2g.sidfile import load_sid                                 # noqa: E402

CORPUS = Path(r"C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
needs_corpus = pytest.mark.skipif(not CORPUS.exists(),
                                  reason="Hubbard_Rob corpus not present")

REST = P.GT_REST
NOTE = P.GT_FIRSTNOTE + 24          # any played note
INSTR = 2                           # the pattern's instrument byte (= record + 2)


def _pattern(rows):
    """rows: [(note, instr, cmd, data)] -> flat pattern bytes, END appended."""
    flat = []
    for note, instr, cmd, data in rows:
        flat += [note, instr, cmd, data]
    flat += [P.GT_END_PATTERN, 0, 0, 0]
    return flat


def _sim():
    # seed $100, +$20 a frame, band nibbles 0..F: no turn inside the test
    return {INSTR: PulseBoundsSim(0x100, 0x20, 0x0, 0xF)}


def _walk(rows, free, tie_hold, notes=False, tempo=6, calls=3):
    pats = [_pattern(rows)]
    tracks = [[0, P.GT_ORDER_RESTART, 0], [P.GT_ORDER_RESTART, 0],
              [P.GT_ORDER_RESTART, 0]]
    return P.collect_pulse_phases(pats, tracks, [tempo], _sim(),
                                  free_rows={0: frozenset(free)},
                                  calls_per_frame=calls,
                                  tie_hold=tie_hold, notes=notes)


def _tie_pattern(after):
    """Row 0 attacks (reseeds), rows 1-3 hold, row 4 is a TIE (free, its
    command column the tie's), then `after` rows."""
    rows = [(NOTE, INSTR, 0, 0)] + [(REST, 0, 0, 0)] * 3
    rows += [(NOTE + 2, INSTR, P.CMD_TONEPORTA, 0)]
    return rows + after


def test_a_tie_is_resynced_two_rows_on_at_the_phase_the_sim_holds():
    rows = _tie_pattern([(REST, 0, 0, 0)] * 3)
    got = _walk(rows, free={4}, tie_hold=P.PULSE_TIE_HOLD_ROWS)
    assert got is not None
    phases, writes = got
    ((ti, pos, planned),) = writes
    # Rows are 6 calls = 2 frames at -S3. Row 0 (the attack) reseeds to $100
    # and its fetch frame holds: 1 step. Rows 1-3: 2 steps each = 6. The tie
    # (row 4) fetches again: 1 step -- 8 in all, not 9, which is the tie's
    # held frame -- and row 5, the row straight after the tie, is left bare:
    # a CMD_SETPULSEPTR there would leave the tie's CMD_TONEPORTA running
    # (gplay.c:441-451 sets only the pointer) where an empty row hands the
    # voice back to the instrument's vibrato. Row 6 is behind an empty row:
    # $100 + 10 * $20.
    assert planned == {6: (INSTR, (0x240, +1))}
    assert phases == {INSTR: {(0x240, +1)}}


def test_without_tie_hold_a_tie_plans_nothing():
    rows = _tie_pattern([(REST, 0, 0, 0)] * 3)
    assert _walk(rows, free={4}, tie_hold=0) is None


def test_the_resync_waits_past_an_occupied_row_but_not_past_the_limit():
    busy = (REST, 0, 9, 0x11)          # a command the row already carries
    free = (REST, 0, 0, 0)
    got = _walk(_tie_pattern([busy, free, free]), free={4},
                tie_hold=P.PULSE_TIE_HOLD_ROWS)
    ((_, _, planned),) = got[1]
    # The busy row 5 is skipped and so is row 6, which follows a busy row
    # (its command is still running): row 7 is the first free row behind an
    # empty one, 2 more rows = 4 more frames of sweep than the bare case.
    assert planned == {7: (INSTR, (0x280, +1))}
    # Three occupied rows exhaust the limit: no resync.
    assert _walk(_tie_pattern([busy, busy, busy, free]), free={4},
                 tie_hold=P.PULSE_TIE_HOLD_ROWS) is None


def test_a_note_ends_the_wait_and_a_second_tie_plans_its_own_resync():
    # Row 5 is another tie: the first tie's resync is cancelled by it, and
    # the second tie's lands two rows on, on row 7.
    rows = _tie_pattern([(NOTE + 4, INSTR, P.CMD_TONEPORTA, 0),
                         (REST, 0, 0, 0), (REST, 0, 0, 0)])
    got = _walk(rows, free={4, 5}, tie_hold=P.PULSE_TIE_HOLD_ROWS)
    ((_, _, planned),) = got[1]
    assert list(planned) == [7]
    assert planned[7][1][0] == 0x100 + 0x20 * (8 + 1 + 2)


def test_a_reseeding_note_is_not_a_tie():
    # Row 4 here carries the tie's command but is NOT free (bit 7 clear): the
    # player reseeds it, nothing free-runs, nothing to re-align.
    rows = _tie_pattern([(REST, 0, 0, 0)] * 3)
    assert _walk(rows, free=set(), tie_hold=P.PULSE_TIE_HOLD_ROWS) is None


def test_notes_false_plans_the_tie_resync_alone_and_notes_true_adds_the_rest():
    # A free note with a free command column (no tie) is `pulse_phase`'s own.
    rows = ([(NOTE, INSTR, 0, 0)] + [(REST, 0, 0, 0)] * 2
            + [(NOTE + 3, INSTR, 0, 0)]
            + [(NOTE + 2, INSTR, P.CMD_TONEPORTA, 0)] + [(REST, 0, 0, 0)] * 2)
    only = _walk(rows, free={3, 4}, tie_hold=P.PULSE_TIE_HOLD_ROWS, notes=False)
    both = _walk(rows, free={3, 4}, tie_hold=P.PULSE_TIE_HOLD_ROWS, notes=True)
    assert sorted(only[1][0][2]) == [6]
    assert sorted(both[1][0][2]) == [3, 6]
    # notes True with no tie_hold is today's walk: the free note alone.
    today = _walk(rows, free={3, 4}, tie_hold=0, notes=True)
    assert sorted(today[1][0][2]) == [3]


# --------------------------------------------------------------------------
# The shape, on the bytes
# --------------------------------------------------------------------------

@needs_corpus
def test_the_fetch_path_shape_reads_true_on_knucklebusters_and_saboteur_and_false_off_engine():
    for name in ("Knucklebusters.sid", "Saboteur_II.sid", "Food_Feud.sid"):
        assert pulse_fetch_skips_sweep(load_sid(str(CORPUS / name))), name
    # a player with no bounds engine, and one whose reseed gate is another
    # spelling (After_8 `LDA $1684 / BNE`): not read.
    for name in ("Commando.sid", "After_8.sid", "IK_plus.sid", "Rikky.sid"):
        assert not pulse_fetch_skips_sweep(load_sid(str(CORPUS / name))), name


@needs_corpus
def test_the_shape_population_is_the_29_reseed_gated_bounds_files():
    has = []
    for p in sorted(CORPUS.glob("*.sid")):
        sid = load_sid(str(p))
        shape = pulse_fetch_skips_sweep(sid)
        # the walk's own population test (`pulse_reseed_gated`) is the
        # spelling of the gate the shape starts from: the shape is a subset
        # of it, and on every file that carries the sweep block it is equal
        if shape:
            assert pulse_reseed_gated(sid), p.name
            has.append(p.name)
    assert len(has) == 29, has


# --------------------------------------------------------------------------
# The option, end to end
# --------------------------------------------------------------------------

def _pulse_ptr_rows_after_ties(sng: bytes):
    """(resync rows, SETPULSEPTR rows) of a finished .sng: how many
    `CMD_SETPULSEPTR` rows sit 1-3 rows after a TONEPORTA row."""
    import songview
    song = songview.parse_sng(sng)
    resync = total = 0
    for pat in song.patterns:
        rows = len(pat) // 4
        for r in range(rows):
            if pat[4 * r + 2] == P.CMD_SETPULSEPTR:
                total += 1
                if any(pat[4 * (r - k) + 2] == P.CMD_TONEPORTA
                       for k in (1, 2, 3) if r - k >= 0):
                    resync += 1
    return resync, total


@needs_corpus
def test_the_option_writes_resyncs_after_ties_and_without_it_the_bytes_do_not_move():
    import json
    import fidelity
    name = "Saboteur_II.sid"
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text(
        encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name)
    opts["pulse_phase"] = False
    # Saboteur_II ships the key now; drop it so `off` is the option's default
    opts.pop("pulse_tie_hold", None)
    off = convert(str(CORPUS / name), log=lambda m: None, **opts)
    explicit_off = convert(str(CORPUS / name), log=lambda m: None,
                           **dict(opts, pulse_tie_hold=False))
    assert off == explicit_off
    on = convert(str(CORPUS / name), log=lambda m: None,
                 **dict(opts, pulse_tie_hold=True))
    assert on != off
    r_off, t_off = _pulse_ptr_rows_after_ties(off)
    r_on, t_on = _pulse_ptr_rows_after_ties(on)
    assert r_on > r_off, (r_on, r_off)
    assert t_on > t_off


@needs_corpus
def test_a_file_without_the_shape_does_not_move_when_the_option_is_forced():
    import json
    import fidelity
    name = "Commando.sid"
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text(
        encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name)
    a = convert(str(CORPUS / name), log=lambda m: None, **opts)
    b = convert(str(CORPUS / name), log=lambda m: None,
                **dict(opts, pulse_tie_hold=True))
    assert a == b


@needs_corpus
def test_a_table_the_ties_would_overflow_sheds_the_records_it_cannot_hold():
    """Knucklebusters' start subtune plans 88 resync rows, and laying their
    phases leaves one instrument without its phase entries (the table is at
    its 255-row limit). A resync that costs a record its sweep is no gain, so
    the ties of the records that lose their entries are left unplanned
    (`tests/test_pulse_tie_shed.py`) and the table is laid again; what ships
    loses no record. Before that shed the whole plan was dropped and the file
    kept the bytes it has without the option."""
    import json
    import fidelity
    name = "Knucklebusters.sid"
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text(
        encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name)
    logs: list = []
    convert(str(CORPUS / name), log=logs.append,
            **dict(opts, pulse_tie_hold=True))
    assert any(m.startswith("Pulse tie hold") for m in logs), logs[-5:]
    assert any("their ties are not planned" in m for m in logs), logs[-5:]
    assert not any("LOSE THEIR PHASE ENTRIES" in m for m in logs), logs

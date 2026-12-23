"""`pulse_carry` (mozart-dwelling-vibrato-and-held-pulse-phases, base ad6d2d5).

The triangle engine keeps a record's width across its notes. `pulse_phase` says
that with a table entry per (width, direction) a note opens on, three rows
each; Mozart's 14 sweeping records and Gremlins' 5 do not fit in 255 rows, and
the ones left over restart at every note. `goatwriter.pulse_carry` lays a sweep
as one running loop, gives its records pulse pointer 0 and commands only the
notes the loop does not serve.
"""
import pathlib
import sys
from fractions import Fraction

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import h2g.convert as convert_module  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from fidelity import _preset_opts  # noqa: E402
from h2g.goatwriter import pulse_carry as pc  # noqa: E402
from h2g.goatwriter.pulse import PulsePhaseSim, PulseVoiceCell  # noqa: E402
from h2g.patterns import CMD_SETPULSEPTR, MAX_PATTERNS  # noqa: E402
from songview import parse_sng  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"


class Table:
    """player.s's pulse table for one voice: `mt_pulseexec` runs on every call
    but a note's init, which jumps past it (player.s:858-911)."""

    def __init__(self, rows):
        self.rows, self.ptr, self.time, self.width = rows, 0, 0, 0

    def command(self, ptr):
        self.ptr, self.time = ptr, 0

    def call(self, note_init=False):
        if note_init or not self.ptr:
            return self.width
        left, right = self.rows[self.ptr - 1]
        if not self.time and left >= 0x80:
            self.width = (left & 0x0F) << 8 | right
        else:
            self.time = self.time or left
            self.width = (self.width + (right - 256 if right > 127 else right)
                          ) & 0xFFF
            self.time -= 1
            if self.time:
                return self.width
        self.ptr += 1
        if self.rows[self.ptr - 1][0] == 0xFF:
            self.ptr = self.rows[self.ptr - 1][1]
        return self.width


def _run_on(lengths, delay, calls, step=32, lo=0x900, hi=0xE00):
    """(the original's width on every tick, ours on every call) of a voice
    playing one record note after note, commanded on the first only."""
    def sweep(width):
        return PulsePhaseSim(width, step, delay, lo >> 8, hi >> 8,
                             PulseVoiceCell(1, 0))

    bottom, top = pc._cycle(sweep(lo), (lo, 1))
    sim = sweep(bottom)
    sw = pc._Sweep(bottom, top, step, delay, Fraction(calls))
    notes = []
    for ticks in lengths:
        note = pc._Note(1, 0, (0, 1), True, True, True)
        note.ticks, note.fetches = ticks, 1
        for t in range(ticks):
            if t:                        # the fetch tick does not step
                sim.advance(1)
            note.widths.append(sim.width)
        notes.append(note)
    sw.voices[0] = notes
    sw.set_pace()
    rows, at = pc._running_loop_rows(sw, [0], 0)
    table, ours = Table(rows), []
    for i, note in enumerate(notes):
        for c in range(note.ticks * calls):
            ours.append(table.call(note_init=c == 0))
            if i == 0 and c == 0:
                table.command(at[0])
    return [w for n in notes for w in n.widths], ours


def test_at_one_call_a_tick_the_running_loop_is_the_originals_sweep():
    """Both stand still for one call a note, so nothing drifts: two hundred
    notes of mixed lengths behind one command stay within the one step the
    command arrives late by."""
    theirs, ours = _run_on([4, 7, 12, 8, 24] * 40, delay=1, calls=1)
    assert len(theirs) == len(ours) == 2200
    assert max(abs(a - b) for a, b in zip(theirs[1:], ours[1:])) <= 32
    assert len(set(ours)) > 30           # it does sweep


def test_the_rate_counts_the_call_the_note_init_skips():
    """A sweep that steps every other tick: a loop laid as though the table ran
    on every call gains or loses half a step a note and is a whole band out
    before the song is (5_Title_Tunes, 467 units mean until it was counted)."""
    theirs, ours = _run_on([8] * 200, delay=2, calls=1)
    late = [abs(a - b) for a, b in zip(theirs[-200:], ours[-200:])]
    assert sum(late) / len(late) <= 32


def test_a_loop_is_one_set_two_legs_and_a_jump():
    sw = pc._Sweep(0x900, 0x900 + 32 * 20, 32, 1, Fraction(1))
    sw.pace = Fraction(1)
    rows, at = pc._running_loop_rows(sw, [0], 0)
    assert rows == [(0x89, 0x00), (20, 32), (19, 0xE0), (0xFF, 1)]
    assert at == {0: 1}
    # one more entry point costs two rows, not the three of an entry of its own
    more, at = pc._running_loop_rows(sw, [0, 10], 0)
    assert len(more) == len(rows) + 2
    assert more[at[10] - 1] == (0x8A, 0x40)


def _opts(name):
    import json
    opts = _preset_opts(json.loads(PRESETS.read_text(encoding="utf-8")), name)
    opts.update(pulse_carry=True, pulse_dwell=False, pulse_phase_passes=True)
    return opts


@needs_corpus
@pytest.mark.parametrize("name, records", [("Mozart.sid", 14),
                                           ("Gremlins.sid", 5)])
def test_every_sweeping_record_runs_on(name, records):
    log = []
    song = parse_sng(convert_module.convert(str(CORPUS / name),
                                            log=log.append, **_opts(name)))
    line = [x for x in log if x.startswith("Pulse carry")]
    assert len(line) == 1 and f": {records} sweeping record(s)" in line[0]
    assert not [x for x in log if "LOSE THEIR PHASE ENTRIES" in x]
    assert len(song.tables["PTBL"]) <= 255
    assert len(song.patterns) <= MAX_PATTERNS
    # No record restarts a sweep of its own, and a note after another of the
    # same record mostly carries no command.
    running = {i.number for i in song.instruments if not i.pulse_ptr}
    assert len(running) >= records
    notes = named = 0
    for pat in song.patterns:
        live = 0
        for r in range(0, len(pat) - 3, 4):
            live = pat[r + 1] or live
            if 0x60 <= pat[r] <= 0xBC and live in running:
                notes += 1
                named += pat[r + 2] == CMD_SETPULSEPTR
    assert 0 < named < 0.75 * notes


@needs_corpus
def test_a_plan_it_cannot_say_leaves_the_bytes_alone():
    """Last_V8 has records that only ever rise: declined, and the notes keep
    the entry each that `pulse_phase` gave them."""
    opts = _opts("Last_V8.sid")
    log = []
    asked = convert_module.convert(str(CORPUS / "Last_V8.sid"),
                                   log=log.append, **opts)
    assert any("not a plan it can say" in x for x in log)
    opts["pulse_carry"] = False
    assert asked == convert_module.convert(str(CORPUS / "Last_V8.sid"),
                                           log=lambda m: None, **opts)

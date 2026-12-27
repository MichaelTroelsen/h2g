"""`pulse_lo_run`: the accumulate pulse sweeps on loops that run on across the
notes (aud-gap-chimera-r2, base 967f79b).

Chimera's `$C405-$C41D` adds the rate to the record's own low byte, folds it
with `ORA #$40` and never reseeds it. Ours restarted the sweep on every note:
73 units off the original's width on voice 0's lead and 92 on voice 2's, the
largest part of the song's distance to its replay floor.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
import h2g.convert as convert_module  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.goatwriter import lo_run as lr  # noqa: E402
from h2g.goatwriter import pulse_dwell_ticks as pt  # noqa: E402
from h2g.goatwriter.constants import (CMD_SETPULSEPTR,  # noqa: E402
                                      CMD_TONEPORTA)
from h2g.goatwriter.pulse import pattern_rows  # noqa: E402
from h2g.goatwriter.pulse_resync import _rs_read  # noqa: E402
from test_pulse_dwell import PulseVoice  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
NAME = "Chimera.sid"


def test_the_sweep_walks_the_bytes_that_hold_the_fold():
    """`ORA #$40` leaves $40-$7F and $C0-$FF, in that order whatever the
    rate; a fold in the middle of a step has no such walk."""
    places = lr.lattice(4, 0x40)
    assert places == [*range(0x40, 0x80), *range(0xC0, 0x100)]
    assert lr.lattice(3, 0) == list(range(256))
    assert lr.lattice(0x41, 0x40) is None
    sim = lr.LoRunSim(0x742, 4, 0x40, (255, 7, 4, 8, (0, 0, 0)))
    at, low = places.index(0x42), 0x42
    for n in range(500):
        sim.pending_carry = sim.carry_for(n, 23)
        at = (at + 4 + sim.pending_carry) % 128
        low = (low + 4 + sim.pending_carry) & 0xFF | 0x40
        sim.advance(1)
        assert sim.width == 0x700 | low == 0x700 | places[at]


@pytest.mark.parametrize("rate, fold, laps, calls, apart, centred, lead", [
    (2, 0x40, 1, 64, 8, False, None), (2, 0x40, 1, 65, 8, False, 0x100),
    (4, 0x40, 1, 31, 32, False, None), (1, 0x40, 1, 192, 32, True, None),
    (3, 0x00, 3, 256, 64, False, None), (1, 0x00, 1, 257, 128, True, None)])
def test_a_loop_plays_the_widths_it_says(rate, fold, laps, calls, apart,
                                         centred, lead):
    """From any entry, round its end, by player.s's pulse execution."""
    places = lr.lattice(rate, fold)
    loop = lr.RunLoop(0x100, places, laps, calls, apart, centred, lead)
    rows, entries = loop.program(5)
    table = [(0x90, 0)] * 5 + rows
    assert len(rows) == loop.size and len(loop.widths) == calls
    for call, row in entries.items():
        voice = PulseVoice(table)
        voice.name(row)
        for k in range(2 * calls):
            voice.call()
            assert voice.width == loop.width(
                call if k == 0 else max(0, call + k) if call >= 0
                else k - 1), (call, k)
    # Never further from the even pace than its entries are apart.
    whole = laps * len(places)
    for c, width in enumerate(loop.widths):
        off = (places.index(width & 0xFF) - c * whole / calls) % len(places)
        assert min(off, len(places) - off) <= max(apart, rate)


def _converted(**more):
    """(the finished song, the original's reading, the log)."""
    seen, log = {}, []
    read, lay = convert_module.read_lo_run, convert_module.lay_lo_run

    def reads(*args, **kw):
        seen["reading"] = read(*args, **kw)
        return seen["reading"]

    opts = fidelity._preset_opts(json.loads(PRESETS.read_text()), NAME)
    opts.update(pulse_dwell=False, tie_landing=False, **more)
    try:
        convert_module.read_lo_run = reads
        blob = bytes(convert_module.convert(str(CORPUS / NAME),
                                            log=log.append, **opts))
    finally:
        convert_module.read_lo_run, convert_module.lay_lo_run = read, lay
    return _rs_read(blob), seen.get("reading"), log


def _off(song, reading, records, ti, calls):
    """The mean distance of what orderlist `ti` plays from the original's
    width over the records' ticks of its first `calls` calls, by voice."""
    a_row, a_tick = reading.clock[ti]
    order = pt._Order(list(song.tracks[ti]), song.patterns, calls // a_row)
    truth = reading.walk(ti // 3, calls // a_row + 400)[ti % 3]
    voice, live, at = PulseVoice(song.tables[1]), 0, 0
    wrong = heard = 0
    last = (0, None)
    for pattern, _, _ in order.plays:
        for note, instr, command, data in pattern_rows(song.patterns[pattern]):
            num, _, widths = truth[at]
            live = instr or live
            fresh = 0x60 <= note <= 0xBC and command != CMD_TONEPORTA
            for c in range(a_row):
                if c == 0 and fresh and song.records[live - 1][3]:
                    voice.name(song.records[live - 1][3])
                if c == 0 and command == CMD_SETPULSEPTR:
                    voice.name(data)
                if c or not fresh:
                    voice.call()
                # Call c+1 sounds tick c's width; the row's last tick is on
                # the next row's first call.
                rec, want = last
                if rec in records:
                    heard += 1
                    wrong += abs(voice.width - want)
                last = num, widths[c // a_tick] if num else None
            at += 1
            if at * a_row >= calls:
                return wrong / heard
    raise AssertionError("the orderlist ended")


@needs_corpus
def test_chimeras_sweeps_run_on_for_ten_minutes():
    """Voice 0's lead (record 1) and voice 2's (3), over 180 s and to the end
    of the third pass, against the player's own arithmetic."""
    song, reading, log = _converted(pulse_lo_run=True)
    assert any("running loop(s)" in x for x in log), log
    plain, none, _ = _converted(pulse_lo_run=False)
    assert none is None
    for ti, record in ((0, 1), (2, 3)):
        for calls in (9000, 30000):
            with_it = _off(song, reading, {record}, ti, calls)
            without = _off(plain, reading, {record}, ti, calls)
            assert with_it < 25 and without > 60, (ti, calls, with_it, without)
    # A sweeping record's note names no program of its own.
    assert not any(r[3] for n, r in enumerate(song.records, 1)
                   if n in {1, 3})


@needs_corpus
def test_a_song_it_cannot_hold_is_left_alone(monkeypatch):
    monkeypatch.setattr(lr, "_share_room", lambda options, room: None)
    song, _, log = _converted(pulse_lo_run=True)
    plain, _, _ = _converted(pulse_lo_run=False)
    assert any("not laid" in x for x in log if "lo run" in x)
    assert song.blob() == plain.blob()


def test_notes_without_a_column_share_the_copies_there_are():
    """Three notes that want three entries, with room for two copies: the one
    whose notes lose the least takes another's."""
    places = lr.lattice(1, 0x40)
    key = (0x300, 1, 0x40)
    loop = lr.RunLoop(0x300, places, 1, 128, 16)

    def note(k, start, n):
        theirs = [0x300 | places[(start + j) % 128] for j in range(n)]
        return lr.Span(k, 0, 5, False, key, n, theirs, False)

    spans = {0: [note(0, 0, 90), note(1, 16, 9), note(2, 64, 90)]}
    again = {0: frozenset()}
    assert lr._shut_notes(spans, again, {key: loop}, 3) == {
        0: {0: 0, 1: 16, 2: 64}}
    assert lr._shut_notes(spans, again, {key: loop}, 2) == {
        0: {0: 0, 1: 0, 2: 64}}
    assert lr._shut_notes(spans, again, {key: loop}, 0) is None

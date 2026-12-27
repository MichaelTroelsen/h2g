"""`pulse_dwell_cover`: every width of a dwelling sweep from a table that has
room for it (devils-galop-pulse-table-room-for-pulse-dwell-long, base 1d4bc0b).

Ten minutes of Devils_Galop wanted 572 pulse rows of the 235 left, so 82
entries were given up and the plays that named them swept off the original.
`goatwriter.pulse_dwell_cover` lays the few short strings of speeds the rows
ask instead, and gives a note whose command column is taken a copy of its
instrument to point with.
"""
import json
import pathlib
import random
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
import h2g.convert as convert_module  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.goatwriter import pulse_dwell_cover as pc  # noqa: E402
from h2g.goatwriter import pulse_dwell_ticks as pt  # noqa: E402
from h2g.goatwriter.pulse import pattern_rows  # noqa: E402
from test_pulse_dwell import PulseVoice  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
NAME = "Devils_Galop.sid"
NOTE, REST = 0x80, 0xBD
KEYS = {"pulse_dwell_long": True, "pulse_dwell_cover": True}


def _said(rows, at, n):
    """The width set, or None, and the speeds of `n` calls run from row `at`
    of `rows` by player.s's pulse execution."""
    voice = PulseVoice(rows)
    voice.name(at + 1)
    width = None
    if 0x80 <= rows[at][0] < 0xFF:
        voice.call()
        width = voice.width
    out = []
    for _ in range(n):
        was = voice.width
        voice.call()
        out.append(pt._signed(voice.width - was))
    return width, tuple(out)


@pytest.mark.parametrize("seed", range(6))
def test_the_table_says_every_string_it_was_given(seed):
    """Whatever the order, and with fewer rows than one program a string."""
    pick = random.Random(seed)
    asks = set()
    for _ in range(90):
        speeds, v = [], pick.choice((-128, 127))
        while len(speeds) < pick.choice((3, 4, 7, 8)):
            speeds += [v] + [0] * pick.choice((0, 1, 3, 3))
            v = v if pick.random() < 0.7 else -1 - v
        cut = pick.randrange(3)
        width = pick.choice((None, None, 0x800, 0xE00))
        asks.add(pc.Ask(width, tuple(speeds[cut:cut + 8])))
    strings = [((a.width,),) * (a.width is not None) + a.speeds
               for a in sorted(asks, key=str) if a.speeds]
    laid = pc._build([[0], [-128, 0, 0, 0]], strings)
    rows, at = laid.lay()
    assert len(rows) == len(laid) and len(at) == len(laid.cell)
    places = [_said(rows, i - 1, 8) for i in at]
    for a in asks:
        assert any(w == a.width and s[:len(a.speeds)] == a.speeds
                   for w, s in places), a
    apart = sum(len(pt._runs(a.speeds)) + 1 + (a.width is not None)
                for a in asks)
    assert len(rows) < apart / 2


def test_only_a_tie_between_ties_gives_its_row():
    """`4 00` between two `3 00`: the tie may run on, on a record whose wave
    program writes no frequency but the note's."""
    wave = [(0x41, 0x00), (0x41, 0x80), (0xFF, 0x00),       # 1: the note's
            (0x41, 0x0C), (0xFF, 0x04)]                     # 4: an octave up
    records = [bytearray([0, 0, 1, 0, 0, 0]), bytearray([0, 0, 4, 0, 0, 0])]
    rows = [[NOTE, 1, 4, 0], [NOTE, 0, 3, 0], [REST, 0, 4, 0],
            [NOTE, 0, 3, 0], [REST, 0, 4, 2], [NOTE, 0, 3, 0],
            [REST, 0, 4, 0], [REST, 0, 4, 0]]
    assert pc.tie_rows(rows, records, wave) == [2]
    rows[0][1] = 2
    assert pc.tie_rows(rows, records, wave) == []


def test_a_note_without_a_column_points_with_a_copy():
    order = type("O", (), {"returns": lambda self: frozenset()})()
    one, two = (pt.Lead(pt.STILL, k, (), None) for k in (1, 2))
    records = [bytearray([9, 9, 1, 0, 0, 7])]
    flat = [[NOTE, 1, 4, 3], [REST, 0, 4, 3], [NOTE, 0, 0, 0],
            [NOTE, 0, 4, 3], [NOTE, 0, 4, 3]]
    rows = []
    for k, entry in ((0, two), (2, one), (3, one), (4, two)):
        x = pt.TickRow(0, k, True, k == 2, k, 1, 1)
        x.entry = entry
        rows.append(x)
    got = pc.clone_notes(records, [(order, [
        (0, k, r) for k, r in enumerate(flat)], rows)], {1: one})
    assert got == {2: two}
    assert records == [records[0]] * 2
    assert [r[1] for r in flat] == [2, 0, 1, 0, 2]


def _converted(monkeypatch, **kw):
    """(the song `dwell_song` was given, what it made, the log)."""
    seen, log = {}, []
    real = convert_module.dwell_song

    def spy(blob, reading, *a, **k):
        seen["was"], seen["reading"] = blob, reading
        seen["now"] = real(blob, reading, *a, **k)
        return seen["now"]

    monkeypatch.setattr(convert_module, "dwell_song", spy)
    opts = fidelity._preset_opts(
        json.loads(PRESETS.read_text(encoding="utf-8")), NAME)
    opts.update(kw)
    seen["sng"] = convert_module.convert(str(CORPUS / NAME), log=log.append,
                                         **opts)
    return seen, [x for x in log if x.startswith("Pulse dwell")]


def _off(seen, frames):
    """Per voice, on how many ticks of the first `frames` frames the finished
    song's pulse programs leave another width than the original's record of the
    sweep; and how many ticks were read. A step of $100 takes three calls, the
    last in the next frame: two units are not another width."""
    from h2g.goatwriter.pulse_resync import _rs_read
    song, reading = _rs_read(seen["now"]), seen["reading"]
    out = []
    for ti, (calls, tick) in sorted(reading.clock.items()):
        n = 2 * frames // calls
        order = pt._Order(list(song.tracks[ti]), song.patterns, n)
        ours = [r for b, _, _ in order.plays
                for r in pattern_rows(song.patterns[b])]
        truth = reading.walk(ti // 3, n)[ti % 3]
        voice, live, shown = PulseVoice(song.tables[1]), 0, []
        for note, instr, cmd, data in ours[:n]:
            live = instr or live
            init = 0x60 <= note <= 0xBC and cmd != 3
            if init and song.records[live - 1][3]:
                voice.name(song.records[live - 1][3])
            if cmd == 9:
                voice.name(data)
            for c in range(calls):
                if c or not init:
                    voice.call()
                shown.append(voice.width)
        # A row's first call fetches; the frame of its tick `k` ends with
        # call 1 + k * tick + 1 of it.
        want = [(r * calls + k * tick + 2, width)
                for r, (num, _, chip) in enumerate(truth[:n - 1])
                if num is not None for k, (width, _) in enumerate(chip)]
        out.append((sum(abs(pt._signed(shown[at] - width)) > 2
                        for at, width in want), len(want)))
    return out


@needs_corpus
def test_ten_minutes_of_devils_galop_hold_every_width(monkeypatch):
    seen, log = _converted(monkeypatch, **KEYS)
    assert any("planned for 600 s" in x for x in log)
    assert any(" 0 entry(ies) given up" in x for x in log), log
    covered = _off(seen, 30000)
    for wrong, read in covered:
        # A step that falls on a note's init call is a call late (player.s
        # runs no pulse there), and that is the next frame.
        assert read > 3000 and wrong <= 0.01 * read, (wrong, read)
    # The same ten minutes with the entries that fit the table.
    seen, log = _converted(monkeypatch, pulse_dwell_long=True,
                           pulse_dwell_cover=False)
    assert not any(" 0 entry(ies) given up" in x for x in log)
    without = _off(seen, 30000)
    assert 3 * sum(w for w, _ in covered) < sum(w for w, _ in without)


@needs_corpus
def test_where_it_does_not_fit_the_plan_is_the_one_without(monkeypatch):
    monkeypatch.setattr(pc, "cover_table", lambda *a: None)
    with_it, log = _converted(monkeypatch, pulse_dwell_long=False,
                              pulse_dwell_cover=True)
    assert any("that say every width" in x for x in log)
    without, _ = _converted(monkeypatch, pulse_dwell_long=False,
                            pulse_dwell_cover=False)
    assert with_it["sng"] == without["sng"]

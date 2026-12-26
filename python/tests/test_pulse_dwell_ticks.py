"""`pulse_dwell` on a player that steps the width every few ticks
(pulse-dwell-on-slower-steppers, base a73d70e).

Monty_on_the_Run, Thing_on_a_Spring, Devils_Galop, Confuzion and
Battle_of_Britain step a width every second tick on rows of two or three.
`goatwriter.pulse_dwell_ticks` reads where the original's steps fall and lays
the loops on the finished song.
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
from h2g.goatwriter import pulse_dwell_ticks as pt  # noqa: E402
from h2g.goatwriter.pulse import PulsePhaseSim, PulseVoiceCell  # noqa: E402
from h2g.patterns import CMD_SETPULSEPTR, MAX_PATTERNS  # noqa: E402
from songview import parse_sng  # noqa: E402
from test_pulse_dwell import PulseVoice, _rows  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
END, REST, NOTE = 0xFF, 0xBD, 0x80
FIRST, ROW, TICKS = 14, 4, 2           # two ticks a row, two calls a tick


def _original(step, delay, lengths, seed):
    """(rows, the width and step on each of their ticks) of one record played
    note after note: `walk_group`'s reading of a single voice."""
    pick = random.Random(seed)
    sim = PulsePhaseSim(0x900, step, delay, 0x8, 0xE, PulseVoiceCell(1, 0))
    rows, reads, at = [], [], 0
    for length in lengths:
        for r in range(length):
            read = []
            for k in range(TICKS):
                stepped = None
                if r or k:
                    before, sign = sim.width, sim.direction
                    sim.advance(1)
                    if sim.width != before:
                        stepped = (step * sign, delay)
                read.append((sim.width, stepped))
            # One row in four has a command of its own.
            rows.append(pt.TickRow(0, at, r == 0, pick.random() > 0.25,
                                   at, 1, 1))
            reads.append(read)
            at += 1
    rows[0].free = True
    return rows, reads


def _shown(rows, table, index, own=None):
    """{frame: the width at its end}, by player.s's pulse execution."""
    voice, frames = PulseVoice(table), {}
    for x in rows:
        for c in range(ROW):
            if c == 0 and x.note and own:
                voice.name(index[own])
            if c == 0 and x.entry is not None:
                voice.name(index[x.entry])
            if c or not x.note:
                voice.call()
            frames[(FIRST + ROW * x.tick - 1 + c) // 2] = voice.width
    return frames


@pytest.mark.parametrize("step,delay", [
    (0x20, 2), (0x40, 2), (0x80, 2), (0xE0, 2), (0xA0, 9), (0x40, 32)])
def test_every_tick_shows_the_originals_width(step, delay):
    """A hundred and fifty notes, one row in four not to be written on: the
    width after each tick is the original's wherever a command could stand."""
    rows, reads = _original(step, delay, [2, 4, 3, 6, 8, 12] * 25, 1)
    track = pt.read_track(rows, reads, FIRST, ROW, ROW // TICKS, 2)
    shapes, own = {}, None
    for _ in range(2):
        said, right, asks = pt.plan_rows(rows, track, FIRST, ROW, shapes, 2,
                                         own)
        own = own or {n: max(c, key=c.get) for n, c in asks.items()}
    assert right > 0.9 * said
    entries = {x.entry for x in rows if x.entry} | set(own.values())
    table, index = [], {}
    for loop in sorted({e.loop for e in entries}):
        more, at = pt.lay_leads(sorted(
            (e for e in entries if e.loop == loop),
            key=lambda e: (e.phase, e.lead, e.width is not None,
                           e.width or 0)), shapes[loop], len(table))
        table += more
        index.update(at)
    assert set(index) == entries
    frames = _shown(rows, table, index, own.get(1))
    good = sum(frames[(FIRST + ROW * x.tick + 2 * k) // 2] == read[k][0]
               for x, read in zip(rows, reads) for k in range(TICKS))
    assert good >= 0.9 * TICKS * len(rows)
    # It stands still between: no more moves than the original makes, but for
    # what a note no command could be written on asks.
    steps = sum(s is not None for read in reads for _, s in read)
    moves = sum(a != b for a, b in zip(list(frames.values()),
                                       list(frames.values())[1:]))
    assert moves <= 1.1 * steps + 0.2 * sum(x.note for x in rows)


def test_a_row_that_says_what_is_in_force_can_carry_the_pointer():
    """player.s: a command from 5 up stores neither mt_chnfx nor
    mt_chnparam, so only a row that CHANGES the effect needs its column."""
    records = [bytearray([0, 0, 0, 0, 0, 7]), bytearray(6)]
    slide, vib = (1, 9), (4, 3)
    rows = [(NOTE, 1, 0, 0), (REST, 0, 0, 0), (REST, 0, *vib), (REST, 0, *vib),
            (REST, 0, 0, 0), (REST, 0, *slide), (REST, 0, *slide),
            (REST, 0, 15, 4), (REST, 0, *slide), (NOTE, 0, 3, 8),
            (NOTE, 2, 4, 0), (REST, 0, 4, 0), (REST, 0, 0, 0)]
    assert pt._free_rows([list(r) for r in rows], records) == [
        True, True, False, True, False, False, True, False, True, False,
        True, True, True]


def test_a_silenced_note_gets_a_twin_and_no_other_note_does():
    """`4 00` from the note's own row on is a record without the vibrato; a
    note that goes back to it, and the notes that inherit an instrument after
    a twin, keep the record they had."""
    order = type("O", (), {"returns": lambda self: frozenset()})()
    records = [bytearray([0, 0, 0, 0, 0, 7])]
    rows = [[NOTE, 1, 4, 0], [REST, 0, 4, 0],          # silenced
            [NOTE, 0, 0, 0], [REST, 0, 4, 1],          # inherits
            [NOTE, 0, 4, 0], [REST, 0, 0, 0],          # goes back to it
            [NOTE, 0, 4, 0], [NOTE, 0, 4, 0]]          # silenced, twice
    flat = [(0, r, row) for r, row in enumerate(rows)]
    assert pt._silent_twins(records, [(order, flat)], {1}) == 1
    assert records[1][5] == 0 and records[0][5] == 7
    live, plays = 0, []
    for note, instr, _, _ in rows:
        live = instr or live
        if note == NOTE:
            plays.append(live)
    assert plays == [2, 1, 1, 2, 2]


def test_a_table_too_small_keeps_the_width_it_can(monkeypatch):
    """With room for a third of the rows the entries that go are the ones
    least missed, and naming the rest over again is nearer than their
    stand-ins alone."""
    rows, reads = _original(0x80, 2, [2, 4, 3, 6, 8, 12] * 25, 2)
    track = pt.read_track(rows, reads, FIRST, ROW, ROW // TICKS, 2)
    shapes = {}
    _, _, asks = pt.plan_rows(rows, track, FIRST, ROW, shapes, 2)
    own = {n: max(c, key=c.get) for n, c in asks.items()}
    pt.plan_rows(rows, track, FIRST, ROW, shapes, 2, own)
    uses = pt.entry_uses(rows, track, FIRST, ROW)

    def lay(wanted):
        out, index = [], {}
        for loop in sorted({e.loop for e in wanted}):
            more, at = pt.lay_leads(sorted(
                (e for e in wanted if e.loop == loop),
                key=lambda e: (e.phase, e.lead, e.width is not None,
                               e.width or 0)), shapes[loop], len(out))
            out += more
            index.update(at)
        return out, index

    room = len(lay(set(uses))[0]) // 3
    stands, gone = pt.fit_table(uses, room, lay, shapes)
    assert gone and len(lay(set(stands.values()))[0]) <= room
    alone = sum(pt._miss(stands[e], uses[e], shapes[stands[e].loop])
                for e in uses)
    menu = sorted(set(stands.values()), key=lambda e: (
        e[:3], e.width is not None, e.width or 0))
    again = pt.replan(rows, track, FIRST, ROW, menu, shapes,
                      {n: stands[e] for n, e in own.items()}, set())
    assert again <= alone
    assert {x.entry for x in rows if x.entry} <= set(menu)


def test_one_width_keeps_the_packer_off_its_one_byte_pulse():
    """greloc.c:902-916: with no low nibble in the table a width packs as one
    byte and shows its high nibble in the low one."""
    table = [(0x88, 0x00), (1, 0x80), (0xFF, 2), (0x8C, 0x40)]
    pt._keep_low_nibble(table, [4, 1])
    assert table == [(0x88, 0x00), (1, 0x80), (0xFF, 2), (0x8C, 0x41)]
    pt._keep_low_nibble(table, [1])
    assert table[0] == (0x88, 0x00)


def _opts(name, **kw):
    opts = fidelity._preset_opts(
        json.loads(PRESETS.read_text(encoding="utf-8")), name)
    opts.update(kw)
    return opts


def _converted(name, **kw):
    log = []
    return convert_module.convert(str(CORPUS / name), log=log.append,
                                  **_opts(name, **kw)), log


def _multiplier(name):
    return json.loads(PRESETS.read_text(encoding="utf-8"))["songs"][name][
        "multiplier"]


def _trace(name, sng, tmp_path, seconds):
    sng, _ = fidelity.legalise_restarts(sng)
    mult = _multiplier(name)
    return fidelity.run_siddump(
        fidelity.pack_sid(sng, tmp_path, fidelity.GT2RELOC, mult,
                          original=CORPUS / name),
        seconds, 0, fidelity.SIDDUMP, calls=mult)


# The original's step clock: a step every second tick (Devils_Galop's lead one
# in 32), rows of two or three ticks.
@needs_corpus
@pytest.mark.parametrize("name", [
    "Devils_Galop.sid", "Thing_on_a_Spring.sid", "Confuzion.sid"])
def test_the_packed_width_moves_as_often_as_the_originals(name, tmp_path):
    """100 s, all voices. One slope a direction moves the width on every
    frame, twice as often as the player."""
    for tool in (fidelity.SIDDUMP, fidelity.GT2RELOC):
        if not pathlib.Path(tool).exists():
            pytest.skip(f"{tool} not built")
    sng, log = _converted(name, pulse_dwell=True)
    assert any(x.startswith("Pulse dwell") and "endless loop(s)" in x
               for x in log), [x for x in log if "dwell" in x]
    theirs = fidelity.run_siddump(CORPUS / name, 100, 0, fidelity.SIDDUMP)
    ours = _trace(name, sng, tmp_path, 100)

    def moves(trace):
        total = 0
        for v in range(3):
            w = fidelity.register_timeline(trace[v].pulse_events, 100 * 50)
            total += sum(a != b for a, b in zip(w, w[1:]))
        return total

    want, got = moves(theirs), moves(ours)
    assert abs(got - want) <= 0.1 * want, (got, want)


@needs_corpus
def test_the_song_plays_the_notes_it_did(monkeypatch):
    """Devils_Galop, the orderlists before and after for two laps: every note
    is there on its row, and a command column that changed held nothing or the
    effect already in force."""
    seen = {}
    real = convert_module.dwell_song

    def spy(blob, *a, **k):
        seen["was"], seen["now"] = blob, real(blob, *a, **k)
        return seen["now"]

    monkeypatch.setattr(convert_module, "dwell_song", spy)
    _converted("Devils_Galop.sid", pulse_dwell=True)
    was, now = parse_sng(seen["was"]), parse_sng(seen["now"])
    assert len(now.tables["PTBL"]) <= 255 and len(now.patterns) <= MAX_PATTERNS

    def laps(song, track, rows):
        end = track.index(END)
        body, back = track[:end], track[end + 1]
        out, at, times, shift = [], 0, 1, 0
        while len(out) < rows:
            b = body[at]
            if b >= 0xE0:
                shift = b
            elif b >= 0xD0:
                times = b - 0xD0 + 1
            else:
                for _ in range(times):
                    out += [(row, shift) for row in _rows(
                        [b, END], song.patterns)]
                times = 1
            at = at + 1 if at + 1 < end else back
        return out[:rows]

    named = 0
    for a, b in zip(was.tracks[:3], now.tracks[:3]):
        n = 2 * len(list(_rows([p for p in a[:a.index(END)] if p < 0xD0]
                               + [END], was.patterns)))
        fx = None
        for (x, _), (y, _) in zip(laps(was, a, n), laps(now, b, n)):
            assert x[0] == y[0]
            if x[2:] != y[2:] and y[2] == CMD_SETPULSEPTR:
                assert x[2] <= 4
                assert not x[2] or x[2:] == fx or x[2:] == (4, 0)
                named += 1
            if x[2] <= 4:
                fx = x[2:]
    assert named > 200


@needs_corpus
def test_a_song_whose_loops_do_not_fit_keeps_its_bytes(monkeypatch):
    """The notes give up their own phases before it is known whether the loops
    fit: where they do not, the song is the one without the option."""
    name = "Confuzion.sid"
    monkeypatch.setattr(pt, "fit_table", lambda *a: None)
    asked, log = _converted(name, pulse_dwell=True)
    assert any("not laid" in x for x in log if x.startswith("Pulse dwell"))
    assert asked == _converted(name, pulse_dwell=False)[0]


# A note held over the orderlist's end (pulse-dwell-range-drift-commodore-
# master-of-magic, base 25afb55): the rows it sweeps on through hold nothing on
# the first pass, so one lap's plan had no turn on them and the loop ran past
# the player's bound. (song, voice, seconds that hold two ends of the list.)
HELD_OVER = [("Commodore_64_Music_Examples.sid", 2, 500),
             ("Master_of_Magic.sid", 2, 350)]


@needs_corpus
@pytest.mark.parametrize("name, voice, seconds", HELD_OVER)
def test_a_note_held_over_the_lists_end_keeps_its_band(name, voice, seconds,
                                                       tmp_path):
    for tool in (fidelity.SIDDUMP, fidelity.GT2RELOC):
        if not pathlib.Path(tool).exists():
            pytest.skip(f"{tool} not built")
    sng, log = _converted(name, pulse_dwell=True)
    assert any("endless loop(s)" in x for x in log)
    theirs, mine, _ = fidelity.resolve_pair(CORPUS / name, "auto")
    want = fidelity.run_siddump(CORPUS / name, seconds, theirs,
                                fidelity.SIDDUMP)
    mult = _multiplier(name)
    got = fidelity.run_siddump(
        fidelity.pack_sid(fidelity.legalise_restarts(sng)[0], tmp_path,
                          fidelity.GT2RELOC, mult, original=CORPUS / name),
        seconds, mine, fidelity.SIDDUMP, calls=mult)
    # The first second holds what each side's registers start on.
    a, b = ([w for w in fidelity.register_timeline(
        t[voice].pulse_events, seconds * 50)[50:] if w] for t in (want, got))
    assert min(a) <= min(b) and max(b) <= max(a), [
        hex(w) for w in (min(a), max(a), min(b), max(b))]


@needs_corpus
@pytest.mark.parametrize("name, voice, seconds", HELD_OVER)
def test_the_list_goes_back_behind_the_carried_rows(name, voice, seconds,
                                                    monkeypatch):
    """The same notes for three laps, whichever row the list goes back to."""
    seen = {}
    real = convert_module.dwell_song

    def spy(blob, *a, **k):
        seen["was"], seen["now"] = blob, real(blob, *a, **k)
        return seen["now"]

    monkeypatch.setattr(convert_module, "dwell_song", spy)
    _converted(name, pulse_dwell=True)
    was, now = parse_sng(seen["was"]), parse_sng(seen["now"])

    def notes(song, rows):
        track = song.tracks[voice]
        end = track.index(END)
        out, at, times, shift = [], 0, 1, 0xF0
        while len(out) < rows:
            b = track[at]
            if b >= 0xE0:
                shift = b
            elif b >= 0xD0:
                times = b - 0xD0 + 1
            else:
                for _ in range(times):
                    out += [(row[0], shift) for row in _rows(
                        [b, END], song.patterns)]
                times = 1
            at = at + 1 if at + 1 < end else track[end + 1]
        return out[:rows]

    a = was.tracks[voice]
    lap = 0
    for i, b in enumerate(a[:a.index(END)]):
        if b < 0xD0:
            times = a[i - 1] - 0xD0 + 1 if i and 0xD0 <= a[i - 1] < 0xE0 else 1
            lap += times * len(list(_rows([b, END], was.patterns)))
    assert notes(was, 3 * lap) == notes(now, 3 * lap)

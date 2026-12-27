"""A full instrument table spends the numbers no row plays any more
(`h2g.prev_class_firstwave.REUSE_EMPTIED`).

The previous-class pass clones a record per waveform the chip holds before its
notes. Where every row of a record goes to clones, the record keeps a number
nothing plays: Chain_Reaction's 62 held seven of them while the class that
shows its drum's noise tail (`$86`) had no number once the pitch clones took
one more. Such a record becomes one of its own classes instead. Nothing but
the note-init call's waveform may move, and a table with room, or one whose
further classes do not settle (Delta), keeps its bytes.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import prev_class_firstwave as pcf                  # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.patterns import CMD_SETPULSEPTR                     # noqa: E402
from test_prev_class_firstwave import (C4, instrument_column, parsed,  # noqa: E402
                                       record, run, song)

PRESETS = json.loads((pathlib.Path(__file__).resolve().parents[2]
                      / "presets.json").read_text(encoding="utf-8"))
PITCH_PAIR = {"pitch_tie_phase": True, "phase_split_over_passes": True}
FIRSTWAVE = "firstwave"


def built(name, reuse, monkeypatch, **extra):
    monkeypatch.setattr(pcf, "REUSE_EMPTIED", reuse)
    opts = dict(fidelity._preset_opts(PRESETS, name), **extra)
    return bytes(convert(str(CORPUS / name), log=lambda m: None, **opts))


def pulse_program(sng, ptr):
    """The pulse rows run from 1-based `ptr`, up to the jump that ends or
    loops them: the pulse resync pass lays the table out in record order."""
    table, at, rows, seen = sng.tables["PTBL"], ptr, [], {}
    while 1 <= at <= len(table) and at not in seen:
        seen[at] = len(seen)
        left, right = table[at - 1]
        if left == 0xFF:
            at = right
            continue
        rows.append((left, right))
        at += 1
    return rows


def same_pulse(p, q):
    """One program, or the same program cut where no note reaches: the pulse
    resync pass cuts a program's unplayed rows, and an emptied record, which
    has no note to measure, kept them for every record that shares its program
    (Zoolook: 29 rows cut against 37)."""
    n = min(len(p), len(q))
    return p[:n] == q[:n] and bool(n) == bool(max(len(p), len(q)))


def rows_of(sng):
    """(pattern, row) -> (note, command, data, the row's record or None, the
    pulse program it names)."""
    out = {}
    for p, body in enumerate(sng.patterns):
        for r in range(len(body) // 4):
            note, ins, cmd, data = body[4 * r:4 * r + 4]
            pulse = []
            rec = vars(sng.instruments[ins - 1]).copy() if ins else None
            if rec:
                rec.pop("number")
                pulse = pulse_program(sng, rec.pop("pulse_ptr"))
            if cmd == CMD_SETPULSEPTR:
                pulse, data = pulse_program(sng, data), None
            out[p, r] = (note, cmd, data, rec, pulse)
    return out


def emptied(sng):
    named = {b[4 * r + 1] for b in sng.patterns for r in range(len(b) // 4)}
    return [i.number for i in sng.instruments
            if i.number not in named and i.name != "Startup tempo"]


# Three records, noise A, pulse B and C (another pulse program), in a table
# with room for one more. Every B and C row follows noise and every A row pulse
# (the restart lap included), so each record has one class and no row of its
# own, and only one of the three gets a number without the reuse.
ROWS = [(C4, 1, 0, 0), (C4, 2, 0, 0), (C4, 1, 0, 0), (C4, 3, 0, 0)]


def full_table_song():
    recs = [record(1, 0x80), record(4, 0x40), record(4, 0x40)]
    recs[2] = bytes([0x99]) + recs[2][1:]
    return song(ROWS, instruments=recs)


def test_an_emptied_record_becomes_its_own_class(monkeypatch):
    monkeypatch.setattr(pcf, "_MAX_RECORDS", 4)
    monkeypatch.setattr(pcf, "REUSE_EMPTIED", False)
    short = parsed(run(full_table_song()))
    assert ([short.instruments[i - 1].firstwave
             for i in instrument_column(short)[:4]]
            == [0x40, 0x40, 0x40, 0x40])

    monkeypatch.setattr(pcf, "REUSE_EMPTIED", True)
    sng = parsed(run(full_table_song()))
    assert len(sng.instruments) <= 4
    played = [sng.instruments[i - 1] for i in instrument_column(sng)[:4]]
    assert [i.firstwave for i in played] == [0x40, 0x80, 0x40, 0x80]
    assert played[3].ad == 0x99 and played[1].ad == 0


def test_a_table_with_room_keeps_its_bytes(monkeypatch):
    monkeypatch.setattr(pcf, "REUSE_EMPTIED", False)
    without = run(full_table_song())
    monkeypatch.setattr(pcf, "REUSE_EMPTIED", True)
    assert run(full_table_song()) == without


def test_a_record_a_row_still_plays_is_not_rewritten(monkeypatch):
    # B's first row follows B, not noise, so its record stays in play.
    monkeypatch.setattr(pcf, "_MAX_RECORDS", 4)
    rows = [(C4, 1, 0, 0), (C4, 2, 0, 0), (C4, 2, 0, 0),
            (C4, 1, 0, 0), (C4, 3, 0, 0)]
    recs = [record(1, 0x80), record(4, 0x40), record(4, 0x40)]
    recs[2] = bytes([0x99]) + recs[2][1:]
    sng = parsed(run(song(rows, instruments=recs)))
    played = [sng.instruments[i - 1] for i in instrument_column(sng)[:5]]
    assert [i.firstwave for i in played] == [0x40, 0x80, 0x40, 0x40, 0x80]
    assert len(sng.instruments) == 4


@needs_corpus
@pytest.mark.parametrize("name,extra", [
    ("Chain_Reaction.sid", {}), ("Chain_Reaction.sid", PITCH_PAIR),
    ("Lightforce.sid", {}), ("Lightforce.sid", PITCH_PAIR),
    ("Zoolook.sid", {})])
def test_more_rows_take_their_class_and_nothing_else_moves(name, extra,
                                                           monkeypatch):
    off = songview.parse_sng(built(name, False, monkeypatch, **extra))
    on = songview.parse_sng(built(name, True, monkeypatch, **extra))
    assert emptied(off), "the table holds no emptied record: nothing to test"
    assert len(on.instruments) <= 63
    assert off.tracks == on.tracks
    assert all(off.tables[t] == on.tables[t] for t in ("WTBL", "FTBL", "STBL"))
    a, b = rows_of(off), rows_of(on)
    assert a.keys() == b.keys()
    gained = 0
    for key in a:
        assert a[key][:3] == b[key][:3], key
        ra, rb = a[key][3], b[key][3]
        if ra is None or rb is None:
            assert ra is rb or rb is not None, key       # a name made explicit
            continue
        assert same_pulse(a[key][4], b[key][4]), key
        assert ({k: v for k, v in ra.items() if k != FIRSTWAVE}
                == {k: v for k, v in rb.items() if k != FIRSTWAVE}), key
        gained += ra[FIRSTWAVE] != rb[FIRSTWAVE]
    assert gained


@needs_corpus
def test_chain_reactions_drum_tail_has_its_class_beside_the_pitch_pair(
        monkeypatch):
    # Frame 1388: the original holds the drum's `80` before the `$0A` record's
    # note; without the reuse the pitch pair left it on the record's own `16`.
    for reuse, want in ((False, set()), (True, {0x86})):
        sng = songview.parse_sng(
            built("Chain_Reaction.sid", reuse, monkeypatch, **PITCH_PAIR))
        assert {i.firstwave for i in sng.instruments
                if i.name.startswith("0A:")} & {0x86} == want


@needs_corpus
def test_a_file_whose_further_classes_do_not_settle_keeps_its_bytes(
        monkeypatch):
    assert (built("Delta.sid", True, monkeypatch)
            == built("Delta.sid", False, monkeypatch))

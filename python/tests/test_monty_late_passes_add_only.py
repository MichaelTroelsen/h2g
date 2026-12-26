"""Auf_Wiedersehen_Monty: `slide_command` and `vibrato_phase` only ADD.

Both run on the finished bytes, after every build-time pass (`convert.py`,
`_assemble`), and `vibrato_phase` spends whatever the wavetable has left by
design: with the two keys on, Monty's table reads 253 of 255 rows and its
patterns 207 of 208. A full table read as "a pass was crowded out" (task
auf-wiedersehen-monty-slide-command-wavetable-budget, base efa82a4), and it
was not: no pass that runs before the two reports anything different, no
record or table row that existed before them is rewritten, and the room is
taken by the pass that asked for it. This file holds that, so the next full
table is checked against it rather than against a clone's position in the
instrument list.

`prev_class_firstwave` is held off on both sides: it runs AFTER the two and
clones the records as they left them (10 clones without the keys, 13 with,
the same 102 rows retargeted), so its own records follow theirs and are not
part of what they added.

The phase pass first writes the song's duplicate wavetable programs once
(`vibrato_phase.SHARE_S1`), which moves pointers and no played row: held off
for the readings of what is ADDED, and read on its own at the end.

Measured at efa82a4 + the two passes (historical): instruments 20 -> 27,
wavetable 110 -> 253, speedtable 18 -> 20, pulse and filter tables unmoved,
every log line of the build without the keys present and in order.
"""
import dataclasses
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import slide_command as sc               # noqa: E402
from songview import parse_sng                               # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MONTY = "Auf_Wiedersehen_Monty.sid"
LATE = ("Slide command", "Phased vibrato")


def _build(late: bool, share: bool = False):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, MONTY), slide_command=late,
                vibrato_phase=late, prev_class_firstwave=False)
    lines: list[str] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(vp, "SHARE_S1", share)
        sng = convert(str(CORPUS / MONTY), log=lines.append, **opts)
    return parse_sng(sng), lines


@pytest.fixture(scope="module")
def builds():
    if not CORPUS.is_dir():
        pytest.skip("corpus absent")
    return _build(False), _build(True)


@needs_corpus
def test_both_passes_wrote(builds):
    """Not vacuous: each pass reports work, and the file grew by it."""
    (off, _), (on, lines) = builds
    slide = [m for m in lines if m.startswith(LATE[0])]
    phase = [m for m in lines if m.startswith(LATE[1])]
    assert slide and "no note written" not in slide[0]
    assert phase and "declined" not in phase[0]
    assert len(on.instruments) > len(off.instruments)
    assert len(on.tables["WTBL"]) > len(off.tables["WTBL"])


@needs_corpus
def test_no_earlier_pass_reports_anything_else(builds):
    """Every line the build logs without the two is logged with them, in the
    same order and to the letter; what is new is theirs alone. A pass short
    of rows, patterns or records says so in its line."""
    (_, plain), (_, lines) = builds
    assert not [m for m in plain if m.startswith(LATE)]
    assert [m for m in lines if not m.startswith(LATE)] == plain


@needs_corpus
def test_no_record_that_was_there_is_rewritten(builds):
    """The clones are appended: every instrument of the build without the
    two is still at its number, byte for byte."""
    (off, _), (on, _) = builds
    assert on.instruments[:len(off.instruments)] == off.instruments


@needs_corpus
def test_no_table_row_that_was_there_is_rewritten(builds):
    """The wavetable and the speedtable grow at the end; the pulse and filter
    tables are not touched. A slide's `40 80` entry is in a clone block, not
    in the record's own."""
    (off, _), (on, _) = builds
    for name in ("WTBL", "STBL"):
        assert on.tables[name][:len(off.tables[name])] == off.tables[name]
    for name in ("PTBL", "FTBL"):
        assert on.tables[name] == off.tables[name]


@needs_corpus
def test_the_phase_classes_alone_add_only(monkeypatch, builds):
    """`vibrato_phase` without the slide (its switch thrown): the same three
    readings. This is the half that fills the table."""
    monkeypatch.setattr(sc, "SLIDE_COMMAND", False)
    (off, plain), _ = builds
    on, lines = _build(True)
    assert not [m for m in lines if m.startswith(LATE[0])]
    assert [m for m in lines if m.startswith(LATE[1])]
    assert [m for m in lines if not m.startswith(LATE)] == plain
    assert on.instruments[:len(off.instruments)] == off.instruments
    for name in ("WTBL", "STBL"):
        assert on.tables[name][:len(off.tables[name])] == off.tables[name]


def _program(table, at, rows=600):
    """The rows a wavetable program plays from `at`, jumps followed."""
    out = []
    while at and len(out) < rows:
        left, right = table[at - 1]
        if left == 0xFF:
            at = right
            continue
        out.append((left, right))
        at += 1
    return out


@needs_corpus
def test_sharing_the_programs_changes_none(builds):
    """`SHARE_S1`: every record plays the wavetable rows it played, from
    fewer of them, and nothing else in it moves."""
    (off, _), _ = builds
    on, _lines = _build(True, share=True)
    for a, b in zip(off.instruments, on.instruments):
        assert (_program(off.tables["WTBL"], a.wave_ptr)
                == _program(on.tables["WTBL"], b.wave_ptr))
        assert dataclasses.replace(b, wave_ptr=a.wave_ptr) == a
    size = len(off.tables["STBL"])
    assert on.tables["STBL"][:size] == off.tables["STBL"]
    for name in ("PTBL", "FTBL"):
        assert on.tables[name] == off.tables[name]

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

Measured at efa82a4 + the two passes (historical): instruments 20 -> 27,
wavetable 110 -> 253, speedtable 18 -> 20, pulse and filter tables unmoved,
every log line of the build without the keys present and in order.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import slide_command as sc               # noqa: E402
from songview import parse_sng                               # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MONTY = "Auf_Wiedersehen_Monty.sid"
LATE = ("Slide command", "Phased vibrato")


def _build(late: bool):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, MONTY), slide_command=late,
                vibrato_phase=late, prev_class_firstwave=False)
    lines: list[str] = []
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

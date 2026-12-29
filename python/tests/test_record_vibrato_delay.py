"""A scheduled tie's vibrato starts on what the player has left
(`tie_vibrato.tie_onset`, `row_schedule._tie_delays`).

Lion_Heart keeps its counter gate and the record's own delay (byte +14)
through a tie, which jumps past the instrument start, and it tests the tie
bit of the last event it held a row. `row_schedule_gap` took the gate alone,
from the fetch of the tie: its clones swung the ties of record 5 (13 frames of
delay) from frame 4: 90 extra pitch changes on voice 1 in 600 s.
"""
import json
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fidelity  # noqa: E402
from corpus import CORPUS as SIDS, needs_corpus  # noqa: E402
from h2g.convert import _detect_tables, convert  # noqa: E402
from h2g.goatwriter import row_schedule as rs  # noqa: E402
from h2g.goatwriter import tie_vibrato as tv  # noqa: E402
from h2g.goatwriter.constants import (CMD_TONEPORTA, GT_FIRST_NOTE,  # noqa: E402
                                      GT_KEYOFF, GT_REST)
from h2g.instrument_drop import _RECORD_LEN  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402
from test_tie_vibrato import _starts  # noqa: E402

NAME = "Lion_Heart.sid"
# The writer's name of original record 5, whose delay is 13 frames.
RECORD = b"07:22-52-00"


def _build(**opts):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    kw = dict(fidelity._preset_opts(doc, NAME))
    kw.update(opts)
    blob = bytes(convert(str(SIDS / NAME), log=lambda line: None, **kw))
    return blob, fidelity._preset_multiplier(doc, NAME)


def _records(blob):
    at = rs._RgSong(blob).instr_at
    return [blob[at + 1 + k * _RECORD_LEN:at + 1 + (k + 1) * _RECORD_LEN]
            for k in range(blob[at])]


def _named(blob, name):
    return [r for r in _records(blob) if r[9:].startswith(name)]


def _tables():
    return _detect_tables(load_sid(str(SIDS / NAME)), lambda line: None, 0)


@needs_corpus
def test_a_scheduled_tie_starts_on_what_the_player_has_left():
    blob, m = _build(release_row=False, row_schedule=True,
                     row_schedule_gap=True)
    speed = _named(blob, RECORD)[0][rs._VIBRATO_AT]
    ties = [t for t in _starts(blob, m) if t[2] == speed]
    # Behind a struck note the record's 14 frames are still to run ...
    assert any(start >= 14 * m for start, *_ in ties)
    # ... and long after one the swing carries on into the tie.
    over = [t for t in ties if t[3] >= (14 + t[4]) * m]
    carried = [t for t in over if t[0] == t[1]]
    assert len(over) > 20 and len(carried) > len(over) // 2


@needs_corpus
def test_what_a_tie_has_left_counts_the_age_and_the_record():
    sid, det = _tables()
    blob, m = _build()
    records = _records(blob)
    number = next(k for k, r in enumerate(records, 1)
                  if r[9:].startswith(RECORD))
    onset_of = tv.tie_onset(sid, det, m, records)
    assert onset_of.copied_when_held
    assert onset_of(0, number, 0) == 14 * m + 1
    assert onset_of(5 * m, number, 1) == 10 * m + 1
    assert onset_of(100 * m, number, 1) == m + 1


def test_a_tie_behind_a_one_row_event_is_none_unless_the_held_one_was():
    rest = bytes((GT_REST, 0, 0, 0))
    struck = bytes((GT_FIRST_NOTE, 1, 0, 0))
    tied = bytes((GT_FIRST_NOTE, 0, CMD_TONEPORTA, 0))
    off = bytes((GT_KEYOFF, 0, 0, 0))
    # held struck, one-row struck, tie: the held note left no bit.
    plain = [struck, rest, struck, tied]
    assert rs._struck_again(plain, lambda c: c, True) == {0, 2, 3}
    assert rs._struck_again(plain, lambda c: c, False) == {0, 2}
    # held struck, tie (one row), tie: the bit is in force for both.
    held = [struck, rest, tied, tied]
    assert rs._struck_again(held, lambda c: c, True) == {0}
    # A rest cannot say the bit in a cell: the tie behind it is taken at its
    # word.
    over = [struck, rest, off, tied]
    assert rs._struck_again(over, lambda c: c, True) == {0}

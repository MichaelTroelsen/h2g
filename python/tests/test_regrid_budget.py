"""The right clock when the pattern table is full.

`regrid_phase_tempos` clones a pattern per play whose lengthened rows fall
elsewhere, and past `MAX_PATTERNS` it left the play its plain pattern: one frame
early for good, 58 of Auf_Wiedersehen_Monty's 139 pairs from minute three on.
`patterns._regrid_reuse` writes one clone of each source nothing names any more
over it, and `vibrato_phase._phase_with_joins` then finds the copies of the
phase pass their numbers by writing patterns that are only ever played one
after the other as one.

Measured (C:/t/auf-wiedersehen-monty-clock-past-the-pattern-budget, --presets
--sound, v0.5.749 + this change, historical): -t 600 `aud` .9263 -> .9575,
minutes 3-10 .9096 -> .9540, `drift` -85 -> 0 frames, `wave` .821 -> .947,
`gate` .603 -> .857, `cents` .569 -> .940; -t 180 `aud` .9656 -> .9659.
"""
import copy
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import patterns as pt                               # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import CMD_SETTEMPO, step_durations      # noqa: E402
from h2g.patterns import GT_END_PATTERN, GT_ORDER_RESTART    # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MONTY = CORPUS / "Auf_Wiedersehen_Monty.sid"
BASE = 3
ROWS = 8


def _pattern(note):
    body = []
    for _ in range(ROWS):
        body += [0x60 + note, 1, 0, 0]
    return body + [GT_END_PATTERN, 0, 0, 0]


def _regrid(order, longs, others=(), n=3):
    """`order` played by voice 0, row `longs[i]` of play `i` lengthened."""
    patterns = [_pattern(p) for p in range(n)]
    tracks = [list(order) + [GT_ORDER_RESTART, 0],
              list(others) + [GT_ORDER_RESTART, 0], [GT_ORDER_RESTART, 0]]
    fours = {ROWS * i + r for i, r in enumerate(longs) if r is not None}
    sched = [BASE + (i in fours) for i in range(ROWS * len(order))]
    log = []
    got = pt.regrid_phase_tempos(patterns, tracks, [BASE],
                                 lambda k, rows: sched, log.append)
    return patterns, tracks, got, log


def _played(patterns, track):
    """`(note, lengthened row)` of each play."""
    out = []
    for b in track[:track.index(GT_ORDER_RESTART)]:
        rows = [r for r in range(ROWS) if patterns[b][r * 4 + 2:r * 4 + 4]
                == [CMD_SETTEMPO, BASE + 1]]
        out.append((patterns[b][0] - 0x60, rows[0] if rows else None))
    return out


ORDER, LONGS = [0, 1, 0, 1, 2], [2, 3, 4, 5, None]
WANT = list(zip(ORDER, LONGS))


def test_a_clone_takes_the_number_of_the_source_it_leaves_unplayed(monkeypatch):
    monkeypatch.setattr(pt, "MAX_PATTERNS", 5)      # 3 patterns, 4 clones
    patterns, tracks, (written, done), log = _regrid(ORDER, LONGS)
    assert _played(patterns, tracks[0]) == WANT
    assert len(patterns) == 5 and (written, done) == (4, [0])
    assert not any("past the pattern budget" in line for line in log)
    # Each source's slot holds a clone of that very source.
    assert [p[0] - 0x60 for p in patterns[:3]] == [0, 1, 2]


def test_without_it_the_plays_past_the_budget_lose_their_pair(monkeypatch):
    monkeypatch.setattr(pt, "MAX_PATTERNS", 5)
    monkeypatch.setattr(pt, "REGRID_REUSE_SLOTS", False)
    patterns, tracks, _got, log = _regrid(ORDER, LONGS)
    assert _played(patterns, tracks[0]) != WANT
    assert any("2 play(s) past the pattern budget" in line for line in log)


def test_a_source_another_voice_plays_keeps_its_slot(monkeypatch):
    monkeypatch.setattr(pt, "MAX_PATTERNS", 6)
    patterns, tracks, _got, _log = _regrid(ORDER, LONGS, others=[0])
    assert _played(patterns, tracks[0]) == WANT
    assert _played(patterns, tracks[1]) == [(0, None)]
    assert len(patterns) == 6


def test_what_still_does_not_fit_is_written_as_before(monkeypatch):
    monkeypatch.setattr(pt, "MAX_PATTERNS", 5)
    new = _regrid(ORDER, LONGS, others=[0, 1])       # no source is freed
    monkeypatch.setattr(pt, "REGRID_REUSE_SLOTS", False)
    assert new == _regrid(ORDER, LONGS, others=[0, 1])


def test_a_song_inside_the_budget_is_byte_identical(monkeypatch):
    new = _regrid(ORDER, LONGS)
    assert len(new[0]) == 7                          # appended, none reused
    monkeypatch.setattr(pt, "REGRID_REUSE_SLOTS", False)
    assert new == _regrid(ORDER, LONGS)


# ---- the conversion --------------------------------------------------------

def _monty():
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    log = []
    blob = bytes(convert(str(MONTY), log=log.append,
                         **fidelity._preset_opts(doc, MONTY.name)))
    return blob, log


def _starts(blob):
    pats = vp._layout(blob)[3]
    orders = [bytes(t) for t in vp._tracks_of(blob)[1][:3]]
    return vp.our_row_starts(blob, orders, pats, BASE)


def _phased(log):
    line = next(x for x in log if "vibrating note(s) (" in x)
    words = line.split(": ", 1)[1].split()
    return int(words[0]), int(words[5].lstrip("("))


@pytest.fixture(scope="module")
def monty():
    return _monty()


@needs_corpus
def test_montys_lap_lasts_as_long_as_the_originals(monty):
    blob, log = monty
    assert len(vp._layout(blob)[3]) <= pt.MAX_PATTERNS
    assert not any("past the pattern budget" in line for line in log)
    starts = _starts(blob)
    rows = len(starts[0]) - 1
    want = step_durations(load_sid(str(MONTY)), rows)
    # The extra frame of a row whose command column is taken is a few rows
    # late; none is dropped, so the lap ends on the original's own frame.
    assert starts[0][-1] == starts[1][-1] == starts[2][-1] == sum(want)
    at, worst = 0, 0
    for r in range(rows):
        worst = max(worst, abs(starts[0][r] - at))
        at += want[r]
    assert worst <= 2


@needs_corpus
def test_montys_phased_notes_are_kept(monty):
    notes, early = _phased(monty[1])
    assert notes > 326 and early > 305               # before the clock's clones


@needs_corpus
def test_without_the_reuse_montys_lap_is_short(monkeypatch):
    monkeypatch.setattr(pt, "REGRID_REUSE_SLOTS", False)
    starts = _starts(_monty()[0])
    want = step_durations(load_sid(str(MONTY)), len(starts[0]) - 1)
    assert starts[0][-1] < sum(want) - 40


@needs_corpus
def test_without_the_joins_monty_phases_no_note(monkeypatch):
    monkeypatch.setattr(vp, "JOIN_PATTERNS", False)
    _blob, log = _monty()
    assert any("Phased vibrato" in line and "declined" in line for line in log)


@needs_corpus
def test_joining_changes_no_row_of_any_voice():
    """`_vr_join` as the pass uses it: every subtune's voices play the same
    rows."""
    from h2g.goatwriter.pulse_resync import _rs_read
    from h2g.goatwriter.vibrato_resync import _vr_join
    seen = {}
    real = vp._phase_first_lap

    def first(blob, *args, **kwargs):
        seen.setdefault("blob", blob)
        return real(blob, *args, **kwargs)

    vp._phase_first_lap = first
    try:
        _monty()
    finally:
        vp._phase_first_lap = real
    song = _rs_read(seen["blob"])
    before = copy.deepcopy(song)
    joins = 0
    while _vr_join(song):
        joins += 1
    assert joins >= 14 and len(song.patterns) == len(before.patterns) - joins
    for t in range(len(song.tracks)):
        assert ([row for *_x, rows in song.plays(t) for row in rows]
                == [row for *_x, rows in before.plays(t) for row in rows])

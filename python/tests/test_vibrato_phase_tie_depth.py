"""Delta_Mix-E-Load_loader's phased tied notes (h2g.vibrato_phase,
`TIE_KEEPS_CLONE`, `ABSOLUTE_DEPTH`).

The note is held 32 rows and tied to the same pitch for 32 more, a loop of 64
rows. Two things made the phased conversion bend and reverse differently from
the original (C:/t/delta-mix-lap-unroll-bend-trade, -t 180 --presets --sound,
v0.5.728, forced `vibrato_phase`, historical):

* the tie row named the note's own record, whose per-call vibrato (speed-table
  row, delay 11) the packed player re-reads on every following row and ran on
  top of the clone's loop for the whole second segment: `bend` .94 -> .92,
  `vib` .98 -> 1.09 (the unphased song was .94 / .98). The tie row now names
  the clone, so the loop goes on;
* a class's `$F1`/`$F2` steps were note-relative, Goattracker's gap ABOVE the
  note, where the player moves by the gap BELOW it: 132 against 125, `depth`
  1.054. The step is now the player's own, read out of its frequency table
  (`depth_unit`), where the record's phased notes are one pitch.

With both: `bend` .94 -> .99, `depth` .99 -> 1.00, `travel` 1.04 -> .99, `tie`
1.37 -> 1.01, `vib` .98 -> .985, `aud` .9348 -> .9383, nothing printed falling.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DELTA_MIX = CORPUS / "Delta_Mix-E-Load_loader.sid"
PORTAUP, PORTADOWN = 0xF1, 0xF2


def _song():
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, DELTA_MIX.name)
    opts["vibrato_phase"] = True
    return songview.parse_sng(
        convert_module.convert(str(DELTA_MIX), log=lambda m: None, **opts))


def _tie_rows(song):
    """`(row 0 instrument, tie row instrument)` of every pattern that holds a
    phased note: the pattern's first note and the toneporta row after it."""
    out = []
    for pat in song.patterns:
        rows = [(pat[r * 4], pat[r * 4 + 1], pat[r * 4 + 2])
                for r in range(len(pat) // 4)]
        ties = [r for r, (_n, _k, c) in enumerate(rows) if c == 3]
        if ties and rows[0][1]:
            out.append((rows[0][1], rows[ties[0]][1]))
    return out


def _steps(song):
    """The speed-table entry behind every `$F1`/`$F2` row of the wavetable."""
    wtbl, stbl = song.tables["WTBL"], song.tables["STBL"]
    return {stbl[right - 1] for left, right in wtbl
            if left in (PORTAUP, PORTADOWN)}


def _words(sid):
    d = sid.data
    return {i: d[i] | d[i + 1] << 8 for i in range(len(d) - 1)}


@pytest.fixture(scope="module")
def song():
    return _song()


@needs_corpus
def test_every_tie_row_of_a_phased_note_names_the_notes_clone(song):
    pairs = _tie_rows(song)
    assert len(pairs) >= 16
    phased = [(a, b) for a, b in pairs if a > 3]       # a clone, not the record
    assert len(phased) >= 16
    assert all(a == b for a, b in phased), phased


@needs_corpus
def test_with_the_tie_row_left_to_the_pattern_it_names_the_record(monkeypatch):
    """The negative control."""
    monkeypatch.setattr(vp, "TIE_KEEPS_CLONE", False)
    pairs = [(a, b) for a, b in _tie_rows(_song()) if a > 3]
    assert pairs and all(a != b and b in (2, 3) for a, b in pairs), pairs


@needs_corpus
def test_the_swing_step_is_the_gap_below_the_note_over_the_shift(song):
    """Read independently of `depth_unit`: the player's table holds the words
    `$20DC`, `$22D0` side by side (index 59, 60 of 96, entry 0 first), and voice
    1's record carries the vibrato byte $22 (shift 2)."""
    sid = load_sid(str(DELTA_MIX))
    w = _words(sid)
    at = next(i for i in w if w[i] == 0x20DC and w.get(i + 2) == 0x22D0)
    base = at - 2 * 59
    below, here = (w[base + 2 * 59], w[base + 2 * 60])
    assert (here - below) >> 2 == 125
    # voice 0's pitch: GT note 0x88 - 0x60 = 40, record 2's byte $23 (shift 3)
    voice0 = (w[base + 80] - w[base + 78]) >> 3
    assert voice0 == 19
    steps = _steps(song)
    absolute = {(l << 8 | r) for l, r in steps if l < 0x80}
    assert 125 in absolute and voice0 in absolute, (steps, voice0)
    assert not [s for s in steps if s[0] >= 0x80], steps


@needs_corpus
def test_with_the_depth_note_relative_the_steps_are_the_gap_above(monkeypatch):
    """The negative control: Goattracker's own step, which is 1.0595 of it."""
    monkeypatch.setattr(vp, "ABSOLUTE_DEPTH", False)
    steps = _steps(_song())
    assert steps and all(l >= 0x80 for l, _r in steps), steps


def test_depth_unit_is_none_for_two_pitches_and_for_no_table():
    class Bare:
        data = bytes(64)
        name = "x"

        def to_offset(self, a):
            return a

    assert vp.depth_unit(Bare(), [10, 11], 2) is None
    assert vp.depth_unit(Bare(), [10], 2) is None

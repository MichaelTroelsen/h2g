"""Wiz's swing in the original's phase: the pattern room it needs, the note its
records come back to, and a waveform the packed player took for a command.

At v0.5.766 the forced phase pass gave 248 of Wiz's 2447 vibrating notes their
class (202 of 208 patterns in use, the copies 94 over) and the packed tune then
crawled at 95 calls a row: the drum frame `$DF` is `$EF` in a table with a
delay, which the packed player reads as a command once the table holds one.
"""
import json
import pathlib
import re
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fidelity                                              # noqa: E402
from corpus import CORPUS                                    # noqa: E402
from h2g import convert as cv                                # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g import vibrato_long_patterns as lp                  # noqa: E402
from h2g.goatwriter.constants import PACKED_PATTERN_LIMIT    # noqa: E402
from h2g.goatwriter.pulse import (packed_pattern_size,       # noqa: E402
                                  pattern_rows)
from h2g.goatwriter.pulse_dwell import GT_MAX_PATTERN_ROWS   # noqa: E402
from h2g.goatwriter.pulse_resync import _rs_read             # noqa: E402
from h2g.goatwriter.vibrato_rows import _vw_plays            # noqa: E402

WIZ = CORPUS / "Wiz.sid"


def _convert():
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, "Wiz.sid"), vibrato_phase=True)
    said, seen = [], {}
    phase = cv.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        seen["in"] = (bytes(blob), sid, det)
        return phase(blob, sid, det, multiplier, log)
    cv.phase_classic_vibrato = spy
    try:
        seen["out"] = bytes(cv.convert(str(WIZ), log=said.append, **opts))
    finally:
        cv.phase_classic_vibrato = phase
    seen["phased"] = [tuple(map(int, m.groups())) for line in said
                      if (m := re.search(r"(\d+) of (\d+) vibrating", line))]
    return seen


@pytest.fixture(scope="module")
def wiz():
    if not WIZ.exists():
        pytest.skip("corpus absent")
    return _convert()


def _sounded(blob, track):
    """The rows a track plays, each note at the pitch it sounds, and the row
    the orderlist's end goes back to."""
    rows, back = [], None
    for play in _vw_plays(_rs_read(blob), track):
        if play.first:
            back = len(rows)
        rows += [((c + play.transpose if lp._pitched(c) else c), i, cm, d)
                 for c, i, cm, d in play.rows]
    return rows, back


def test_long_patterns_play_the_same_rows(wiz):
    blob = wiz["in"][0]
    out = lp.long_patterns(blob, [0, 2, 1])
    before, after = _rs_read(blob), _rs_read(out)
    assert len(after.patterns) < len(before.patterns)
    for track in range(len(before.tracks)):
        if _vw_plays(before, track):
            assert _sounded(out, track) == _sounded(blob, track), track
    for pattern in after.patterns:
        rows = pattern_rows(pattern)
        assert len(rows) <= GT_MAX_PATTERN_ROWS
        assert packed_pattern_size(rows) <= PACKED_PATTERN_LIMIT


def test_no_track_named_is_the_song_itself(wiz):
    assert lp.long_patterns(wiz["in"][0], []) == wiz["in"][0]


def test_the_notes_of_wiz_start_in_phase(wiz):
    got, of = wiz["phased"][-1]
    assert got >= .9 * of, wiz["phased"]


def test_the_room_and_the_rebase_are_what_phases_them(wiz, monkeypatch):
    blob, sid, det = wiz["in"]

    def phased():
        said = []
        vp.phase_classic_vibrato(blob, sid, det, 1, said.append)
        return max((int(m[1]) for line in said
                    if (m := re.search(r"(\d+) of \d+ vibrating", line))),
                   default=0)
    kept = phased()
    monkeypatch.setattr(lp, "LONG_PATTERNS_VERIFIED", frozenset())
    assert phased() < kept / 2


def test_wiz_is_age_gated_and_not_the_ungated_dialect(wiz):
    # `$326E LDA $372B,X / CMP #$04 / BCC`: Sigma_Seven has no such test.
    _blob, sid, det = wiz["in"]
    assert bytes(sid.data).find(bytes.fromhex("BD2B37C90490")) >= 0
    assert vp._age_gate_at(sid, det) == vp.FIRST_ACTIVE
    assert not vp._ungated(sid, det)


def test_no_waveform_of_the_song_packs_as_a_command(wiz):
    lefts = [left for left, _r in _rs_read(wiz["out"]).tables[0]]
    assert any(0 < x < 0x10 for x in lefts)              # a delay
    assert any(0xF0 <= x < 0xFF for x in lefts)          # and a command
    assert not any(0xD0 <= x < 0xE0 for x in lefts)
    assert any(x == 0xDF for x, _r in _rs_read(wiz["in"][0]).tables[0])


@pytest.mark.parametrize("others, moved", [
    ([(0x02, 0x80), (0xF1, 1)], True), ([(0x02, 0x80)], False),
    ([(0xF1, 1)], False), ([(0xFF, 1)], False)])
def test_a_tested_waveform_moves_only_beside_a_delay_and_a_command(
        wiz, others, moved):
    song = _rs_read(wiz["in"][0])
    song.tables[0] = [(0xDF, 0x05), (0xE1, 0x00)] + others
    blob = song.blob()
    got = _rs_read(lp.packed_waves(blob)).tables[0]
    assert got == ([(0xCF if moved else 0xDF, 0x05), (0xE1, 0x00)] + others)
    if not moved:
        assert lp.packed_waves(blob) == blob

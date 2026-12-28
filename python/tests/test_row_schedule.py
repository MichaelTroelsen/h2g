"""Rows at the length the player's counters give them
(h2g.goatwriter.row_schedule).

Kings_of_the_Beach_ingame's start subtune counts two work calls a row under a
gate that skips one call in four: rows of 3, 3 and 2 frames. At -S3 that is 9,
9 and 6 calls, where one tempo can only say 8, 8 and 8.
"""
import inspect
import json
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

import fidelity  # noqa: E402
from corpus import CORPUS as SIDS, needs_corpus  # noqa: E402
from h2g import convert as convert_module  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import row_schedule as rs  # noqa: E402
from h2g.goatwriter.constants import (CMD_SETTEMPO, GT_FIRST_NOTE,  # noqa: E402
                                      GT_KEYOFF, GT_LAST_NOTE)
from h2g.goatwriter.tempo import find_song_speeds  # noqa: E402
from h2g.instrument_drop import (_GATETIMER_AT, _GATETIMER_MASK,  # noqa: E402
                                 _RECORD_LEN)
from h2g.sidfile import load_sid  # noqa: E402

KINGS = SIDS / "Kings_of_the_Beach_ingame.sid"


def _rows(name, subtune, count=12):
    sid = load_sid(str(SIDS / name))
    return rs.gate_rows(sid, find_song_speeds(sid), subtune, count)


@needs_corpus
@pytest.mark.parametrize("name, subtune, period", [
    ("Kings_of_the_Beach_ingame.sid", 4, [3, 3, 2]),
    ("Chain_Reaction.sid", 0, [3, 2, 3]),
    ("Zoolook.sid", 0, [3, 2, 3]),
    ("Lightforce.sid", 0, [3, 4]),
])
def test_the_rows_come_from_the_players_two_counters(name, subtune, period):
    assert _rows(name, subtune) == (period * 12)[:12]


@needs_corpus
def test_a_skip_the_init_primes_otherwise_is_not_read():
    # The init loads subtune 2's outer skip from a table (8), and the speeds
    # the tempo was written from hold the image's immediate (3).
    assert _rows("Kings_of_the_Beach_ingame.sid", 2) is None


def _kings(row_schedule=False):
    # Stated either way, so a preset key for the song changes no comparison.
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, KINGS.name),
                row_schedule=row_schedule, row_schedule_gap=False)
    return convert(str(KINGS), log=lambda _m: None, **opts)


def _subtune(blob, group):
    """[(calls before the row, [each voice's row and its gatetimer])] over
    one pass of one subtune."""
    song = rs._RgSong(blob)
    orders = rs._sched_orders(blob)[3 * group:3 * group + 3]
    lap = max(rs._rg_lane(o, b, song.bodies, 1 << 16)[1] for o, b in orders)
    lanes = [rs._rg_lane(o, b, song.bodies, lap)[0] for o, b in orders]
    ticks = {k + 1: blob[song.instr_at + 1 + k * _RECORD_LEN + _GATETIMER_AT]
             & _GATETIMER_MASK for k in range(blob[song.instr_at])}
    out, calls, tempo, held = [], 0, None, [1, 1, 1]
    for i in range(lap):
        row = []
        for v, lane in enumerate(lanes):
            _entry, p, r = lane[i]
            note, ins, cmd, data = song.bodies[p][r * 4:r * 4 + 4]
            held[v] = ins or held[v]
            if cmd == CMD_SETTEMPO:
                tempo = data
            row.append((note, cmd, ticks[held[v]]))
        out.append((calls, row))
        calls += tempo
    return out


def _struck(note):
    return GT_FIRST_NOTE <= note <= GT_LAST_NOTE


@needs_corpus
def test_every_row_of_the_start_subtune_starts_on_the_players_call():
    walked = _subtune(_kings(row_schedule=True), 4)
    frames = _rows("Kings_of_the_Beach_ingame.sid", 4, len(walked))
    music = max(i for i, (_c, row) in enumerate(walked)
                if any(_struck(n) for n, _cmd, _t in row))
    want = [3 * sum(frames[:i]) for i in range(music + 1)]
    assert [c for c, _row in walked[:music + 1]] == want


@needs_corpus
def test_a_released_note_ends_on_its_last_row_one_call_early_at_most():
    walked = _subtune(_kings(row_schedule=True), 4)
    released = 0
    for v in range(3):
        for (_c, row), (_d, after) in zip(walked, walked[1:]):
            if _struck(after[v][0]) and after[v][1] != 3:       # 3: a tie
                if not _struck(row[v][0]):
                    assert row[v][0] == GT_KEYOFF
                    assert row[v][2] == 1
                    released += 1
    assert released >= 3 * 27


@needs_corpus
def test_the_other_subtunes_keep_their_rows_and_gatetimers():
    off, on = _kings(), _kings(row_schedule=True)
    for group in (0, 1, 2, 3, 5, 6):
        assert _subtune(on, group) == _subtune(off, group)


@needs_corpus
def test_every_pattern_still_packs():
    song = rs._RgSong(_kings(row_schedule=True))
    assert all(rs._fits(body) for body in song.bodies)


def test_off_by_default():
    assert inspect.signature(convert).parameters["row_schedule"].default is False


@needs_corpus
def test_without_the_pass_the_rows_are_one_length(monkeypatch):
    monkeypatch.setattr(convert_module, "_schedule_rows",
                        lambda blob, *_a, **_k: blob)
    walked = _subtune(_kings(row_schedule=True), 4)
    assert {b - a for (a, _r), (b, _s) in zip(walked, walked[1:])} == {8}


@needs_corpus
@pytest.mark.parametrize("name", ["Chain_Reaction.sid", "Zoolook.sid"])
def test_voices_that_loop_inside_the_pass_keep_the_players_rows(name):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, name), row_schedule=True,
                row_schedule_gap=False)
    blob = convert(str(SIDS / name), log=lambda _m: None, **opts)
    walked = _subtune(blob, 0)
    music = max(i for i, (_c, row) in enumerate(walked)
                if any(_struck(n) for n, _cmd, _t in row))
    frames = _rows(name, 0, music)
    assert [c for c, _row in walked[:music + 1]] == \
        [3 * sum(frames[:i]) for i in range(music + 1)]
    # Rows on the player's counters need no startup record (instrument 63).
    assert blob[rs._RgSong(blob).instr_at] < 63

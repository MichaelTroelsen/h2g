"""The slide a rest chain carries runs at the player's rate and to its end.

Battle_of_Britain's voices 0 and 1 end a sliding note tied and play a chain of
rests; the player keeps the slide in `$841A,X` and adds `$841A & $7E` (4) to
the frequency every frame until a note clears it (`$8249`; voice 0 rises
0990 -> 126C between frames 192 and 768, voice 1 to frame 640). Carried
through the rest at the speed-table entry `build_speed_table` rounds to
(8/3 a call -> 3), the slide ran 4.5 a frame and, where a rest pattern is
shared with a place that follows a plain rest or opens with the clock's
`CMD_SETTEMPO`, stopped at the end of the last pattern that was private to it
(frame ~520 of ~768). `dither_slide` spends the remainder over the rows,
`rest_ring_pass` copies a shared rest pattern for the positions that follow
the slide, and `CMD_SETTEMPO` rows keep the slide (gplay.c:500 leaves
`cptr->command` alone).
"""
import pytest

from h2g.goatwriter import rest_ring
from h2g.goatwriter.rest_ring import _carry_slide, rest_ring_pass
from h2g.patterns import (CMD_SETSR, CMD_TONEPORTA, GT_KEYOFF, GT_NO_NOTE,
                          SpeedTable, build_speed_table)
from h2g.goatwriter.constants import CMD_SETTEMPO

REST, KEYOFF, END = GT_NO_NOTE, GT_KEYOFF, 0xFF
NOTE = 0x70
UP = (rest_ring.CMD_PORTAUP, 1)
RING = {1: (0x00, 0xFF)}
CUT = {1: (0x00, 0xF0)}


def _flat(rows):
    return [v for r in rows for v in r]


def _rows(flat):
    return [tuple(flat[k:k + 4]) for k in range(0, len(flat), 4)]


def _speeds(rows, run):
    return [rows[r * 4 + 3] for r in run]


def _table_steps(table, picks):
    return [(table[i - 1][0] << 8) | table[i - 1][1] for i in picks]


def test_the_scaled_table_keeps_the_unrounded_step():
    """4 a frame at -S2 on 4-call rows is 8/3 a call; the entry is 3."""
    pats = [[REST, 0, rest_ring.CMD_PORTAUP, 1]]
    table = build_speed_table(pats, 2, None, 4)
    assert isinstance(table, SpeedTable) and table == [(0, 3)]
    assert table.exact == [pytest.approx(8 / 3)]


def test_the_table_is_what_it_was_without_the_exact_column():
    pats = [[REST, 0, rest_ring.CMD_PORTAUP, 1, REST, 0, rest_ring.CMD_PORTAUP, 2]]
    assert list(build_speed_table([list(p) for p in pats], 2, None, 4)) == [
        (0, 3), (0, 5)]
    assert list(build_speed_table([list(p) for p in pats], 1, None, 0)) == [
        (0, 4), (0, 8)]


@pytest.mark.parametrize("exact", [8 / 3, 2.25, 4.5, 1.2])
def test_the_dither_keeps_the_player_step_on_average(exact):
    n = 90
    rows = _flat([(REST, 0) + (rest_ring.CMD_PORTAUP, 1)] * n)
    table: list = []
    assert rest_ring.dither_slide(rows, list(range(n)), exact, table)
    steps = _table_steps(table, _speeds(rows, range(n)))
    assert abs(sum(steps) - n * exact) <= 0.5
    run = 0
    for k, s in enumerate(steps):          # never half a step off its line
        run += s
        assert abs(run - (k + 1) * exact) <= 0.5 + 1e-9
    assert set(steps) <= {int(exact), int(exact) + 1}


def test_the_dither_is_8_over_3_as_3_2_3():
    rows = _flat([(REST, 0) + UP] * 6)
    table: list = []
    rest_ring.dither_slide(rows, list(range(6)), 8 / 3, table)
    assert _table_steps(table, _speeds(rows, range(6))) == [3, 2, 3, 3, 2, 3]


def test_a_whole_step_is_left_to_the_table():
    rows = _flat([(REST, 0) + UP] * 4)
    assert not rest_ring.dither_slide(rows, [0, 1, 2, 3], 3.0, [])
    assert _speeds(rows, range(4)) == [1] * 4


def test_the_dither_is_all_or_nothing_when_the_table_is_full(monkeypatch):
    from h2g.goatwriter import constants
    monkeypatch.setattr(constants, "GT_MAX_TABLELEN", 1)
    rows = _flat([(REST, 0) + UP] * 4)
    table = [(0, 3)]
    assert not rest_ring.dither_slide(rows, [0, 1, 2, 3], 8 / 3, table)
    assert _speeds(rows, range(4)) == [1] * 4 and table == [(0, 3)]


def test_a_tempo_row_keeps_the_slide_and_is_not_written():
    """gplay.c:500: `CMD_SETTEMPO` leaves `cptr->command` alone, and its
    column is the clock's."""
    rows = _flat([(KEYOFF, 0, CMD_SETTEMPO, 4), (REST, 0, 0, 0), (END, 0, 0, 0)])
    wrote, whole = _carry_slide(rows, 0, UP, {}, 0, set(), head=False)
    assert (wrote, whole) == (1, True)
    assert _rows(rows)[:2] == [(KEYOFF, 0, CMD_SETTEMPO, 4), (REST, 0) + UP]


def test_predecessors_name_the_wrap_the_repeat_and_the_start():
    got = rest_ring._ring_preds([[0, 1, 0xFF, 0], [2, 0xD1, 1, 0xFF, 1]], 3)
    assert got[(0, 0)] == (0, 1, {1}), "the restart target follows the last"
    assert got[(0, 1)] == (1, 1, {0})
    assert got[(1, 0)] == (2, 1, {None}), "nothing plays before a first"
    assert got[(1, 2)] == (1, 2, {1, 2}), "a repeat follows itself too"


# A tied slide ending in a chain that runs off its pattern, the clock's rest
# pattern that follows, and a plain note a third place plays it after.
OPENER = ([(NOTE, 1, CMD_TONEPORTA, 0)] + [(REST, 0) + UP] * 3
          + [(KEYOFF, 0, CMD_TONEPORTA, 0), (REST, 0, 0, 0), (END, 0, 0, 0)])
CLOCK = ([(KEYOFF, 0, CMD_SETTEMPO, 4)] + [(REST, 0, 0, 0)] * 3
         + [(END, 0, 0, 0)])
PLAIN = [(NOTE, 1, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]
THEN = [(NOTE, 1, 0, 0), (REST, 0, 0, 0), (END, 0, 0, 0)]


def _pass(patterns, tracks, **kw):
    out, trk = rest_ring_pass([_flat(p) for p in patterns], RING, CUT, tracks,
                              **kw)
    return [_rows(p) for p in out], trk


def test_a_shared_clock_pattern_is_copied_for_the_slide_that_reaches_it():
    tracks = [[0, 1, 3, 0xFF, 0], [2, 1, 3, 0xFF, 0]]
    pats, trk = _pass([OPENER, CLOCK, PLAIN, THEN], tracks)
    carried = [i for i, p in enumerate(pats) if i >= 4]
    assert len(carried) == 1, "one copy, for the one position that slides"
    c = carried[0]
    assert pats[c][0] == (KEYOFF, 0, CMD_SETTEMPO, 4), "the clock's row stays"
    assert pats[c][1:4] == [(REST, 0) + UP] * 3
    assert pats[1] == CLOCK, "the shared pattern is what it was"
    assert trk[0][1] == c and trk[1][1] == 1


def test_the_copy_is_the_behaviour(monkeypatch):
    """Without the copies the slide stops where the pattern is shared."""
    monkeypatch.setattr(rest_ring, "_SONG_MAX_PATTERNS", 4)
    tracks = [[0, 1, 3, 0xFF, 0], [2, 1, 3, 0xFF, 0]]
    pats, trk = _pass([OPENER, CLOCK, PLAIN, THEN], tracks)
    assert len(pats) == 4 and trk[0][1] == 1
    assert all(r[2:] in ((0, 0), (CMD_SETTEMPO, 4)) for r in pats[1])


def test_the_carried_rows_run_at_the_players_rate_end_to_end():
    exact = [8 / 3]
    table = [(0, 3)]
    pats, _ = _pass([OPENER, CLOCK], [[0, 1, 0xFF, 0]],
                    speed_table=table, slide_exact=exact)
    assert len(table) == 2, "the 2 entry joined the 3"
    steps = [(table[r[3] - 1][1]) for p in pats for r in p
             if r[2] == rest_ring.CMD_PORTAUP]
    assert set(steps) == {2, 3}


@pytest.mark.parametrize("name,copies,runs", [("Battle_of_Britain", 5, 12),
                                              ("Samantha_Fox_Strip_Poker", 0, 2)])
def test_the_corpus_slides_carried_through_a_rest(name, copies, runs):
    """The two corpus files that carry a slide through a rest (census over the
    95: no other file's ring pass writes one). Battle_of_Britain's voices end
    in the clock's pattern 0 and the shared rest pattern, both copied; the
    slide steps 2 or 3 a call, 8/3 on average, where the table said 3. The
    twelfth run is the one `event_fetch_share` lays on a whole-step slide
    (pattern $29's 0020 entry): its KEYOFF rows now take half of it."""
    import re
    from corpus import CORPUS
    from test_note_rise import _converted
    if not (CORPUS / f"{name}.sid").exists():
        pytest.skip("no corpus on this machine")
    # pulse_dwell off: with no phase copies the runs are counted on fewer
    # patterns, the frequencies played being the same.
    _sng, lines, _ = _converted(name, pulse_dwell=False)
    line = next(m for m in lines if m.startswith("Rest ring-out"))
    got_c = re.search(r"(\d+) copy\(ies\) carrying a slide on", line)
    got_r = re.search(r"(\d+) slide run\(s\) at the player's rate", line)
    assert (int(got_c.group(1)) if got_c else 0) == copies, line
    assert int(got_r.group(1)) == runs, line

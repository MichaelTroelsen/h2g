"""A rest event's fetch frame skips the slide's add, so its KEYOFF row owes less.

The player's slide add (`$8249`, `$841A & $7E` a frame) is the one effect an
event's fetch leaves by `JMP $831F` past (Battle_of_Britain `$8034`/`$8054`/
`$8114`), and a rest is an event like a note. Voice 1 from frame 648, the
original: `+8` a frame, and the register stands still on frames 704, 768 and
832 -- the three KEYOFF rows (pattern $52 rows 32 and 64, pattern $5D row 2).
Ours laid the KEYOFF row a whole row (16 over two frames), so it ran 8 units
ahead per event: +27 over 640 frames, a sawtooth that never closed.

`rest_ring.event_fetch_share` gives a KEYOFF row `(frames - 1) / frames` of a
row and every hold row a whole one; `dither_slide` lays the entries on the
running line `exact * sum(shares)`.
"""
import pytest

from h2g.goatwriter import rest_ring
from h2g.goatwriter.constants import GT_KEYOFF, GT_REST

UP = (rest_ring.CMD_PORTAUP, 1)
EXACT = 16 / 3          # Battle_of_Britain: 8 a frame, 3 slide calls a row


def _flat(rows):
    return [v for r in rows for v in r]


def _steps(table, rows, run):
    return [(table[rows[r * 4 + 3] - 1][0] << 8) | table[rows[r * 4 + 3] - 1][1]
            for r in run]


def _slide_rows(keyoffs, n=12):
    return [(GT_KEYOFF if k in keyoffs else GT_REST, 0) + UP for k in range(n)]


def test_a_keyoff_row_owes_the_frames_minus_one_over_frames():
    rows = _flat(_slide_rows({3}))
    assert rest_ring.event_fetch_share(rows, list(range(12)), 2, 4) == (
        [1.0] * 3 + [0.5] + [1.0] * 8)
    assert rest_ring.event_fetch_share(rows, list(range(12)), 1, 3) == (
        [1.0] * 3 + [2 / 3] + [1.0] * 8)
    assert rest_ring.event_fetch_share(rows, list(range(12)), 3, 12) == (
        [1.0] * 3 + [0.75] + [1.0] * 8)


@pytest.mark.parametrize("m,calls", [(2, 5), (4, 15), (2, 2), (1, 1)])
def test_a_row_that_is_not_whole_frames_of_two_or_more_is_left_alone(m, calls):
    rows = _flat(_slide_rows({3}))
    assert rest_ring.event_fetch_share(rows, list(range(12)), m, calls) is None


def test_no_keyoff_in_the_run_is_no_share():
    rows = _flat(_slide_rows(set()))
    assert rest_ring.event_fetch_share(rows, list(range(12)), 2, 4) is None


def test_the_dither_follows_the_line_through_the_event_boundaries():
    n = 96
    keyoffs = {31, 63, 95}
    rows = _flat(_slide_rows(keyoffs, n))
    run = list(range(n))
    shares = rest_ring.event_fetch_share(rows, run, 2, 4)
    table: list = []
    assert rest_ring.dither_slide(rows, run, EXACT, table, shares)
    steps = _steps(table, rows, run)
    line = 0.0
    for w, s, k in zip(shares, steps, range(n)):
        line += w * EXACT
        assert abs(sum(steps[:k + 1]) - line) <= 0.5 + 1e-9
    whole = sum(steps[:31]) / 31
    assert abs(whole - EXACT) < 0.1
    for k in keyoffs:                       # the row that skipped a frame
        assert steps[k] <= 3 and steps[k] < EXACT * 0.75


def test_without_the_shares_the_dither_is_what_it_was():
    rows = _flat(_slide_rows({3}, 6))
    table: list = []
    assert rest_ring.dither_slide(rows, list(range(6)), 8 / 3, table)
    assert _steps(table, rows, range(6)) == [3, 2, 3, 3, 2, 3]


def test_a_whole_step_is_still_laid_where_a_keyoff_owes_less():
    """An integral step is left to the table only when every row is whole."""
    rows = _flat(_slide_rows({2}, 4))
    assert not rest_ring.dither_slide(rows, [0, 1, 2, 3], 4.0, [])
    shares = rest_ring.event_fetch_share(rows, [0, 1, 2, 3], 2, 4)
    table: list = []
    assert rest_ring.dither_slide(rows, [0, 1, 2, 3], 4.0, table, shares)
    assert _steps(table, rows, range(4)) == [4, 4, 2, 4]


def _pass():
    from h2g.goatwriter.constants import CMD_TONEPORTA
    pats = [_flat([(0x70, 1, CMD_TONEPORTA, 0)] + [(GT_REST, 0) + UP] * 3
                  + [(GT_KEYOFF, 0, CMD_TONEPORTA, 0)]
                  + [(GT_REST, 0, 0, 0)] * 6 + [(0xFF, 0, 0, 0)])]
    table = [(0, 5)]
    out, _t = rest_ring.rest_ring_pass(
        pats, {1: (0x00, 0xFF)}, {1: (0x00, 0xF0)}, [[0, 0xFF, 0]],
        speed_table=table, slide_exact=[EXACT], row_calls=4, multiplier=2)
    rows = out[0]
    run = [r for r in range(11) if rows[r * 4 + 2] == rest_ring.CMD_PORTAUP]
    return rows, table, run


def test_the_pass_lays_the_keyoff_row_a_frame_short():
    """Three sliding hold rows, then the KEYOFF row that carries the slide
    on through the rests: 8 units for it, 16 for every row after."""
    rows, table, run = _pass()
    assert 4 in run and len(run) >= 8
    st = _steps(table, rows, run)
    assert st[run.index(4)] <= 3, "the KEYOFF row's entry is its half row"
    assert min(x for r, x in zip(run, st) if r != 4) >= 5


def test_the_seam_gives_the_keyoff_row_a_whole_row_again(monkeypatch):
    monkeypatch.setattr(rest_ring, "EVENT_FETCH_SKIP", False)
    rows, table, run = _pass()
    st = _steps(table, rows, run)
    assert min(st) >= 5


def test_battle_of_britain_keyoff_rows_slide_half_a_row():
    """From the converted file: voice 1's three KEYOFF rows carry the slide
    at half the entry of the hold rows around them."""
    from corpus import CORPUS
    from songview import parse_sng
    from test_note_rise import _converted
    if not (CORPUS / "Battle_of_Britain.sid").exists():
        pytest.skip("no corpus on this machine")
    # pulse_dwell off: it lays pattern copies of its own, renumbered.
    sng, _lines, _opts = _converted("Battle_of_Britain", pulse_dwell=False)
    s = parse_sng(sng)
    table = s.tables["STBL"]

    def step(i):
        t = table[i - 1]
        return (t[0] << 8) | t[1]

    keyoff, hold = [], []
    for pat in s.patterns:
        for k in range(0, len(pat), 4):
            if pat[k] == 0xFF:
                break
            if pat[k + 2] == rest_ring.CMD_PORTAUP and pat[k + 3]:
                (keyoff if pat[k] == GT_KEYOFF else hold).append(
                    (pat[k] == GT_KEYOFF, step(pat[k + 3]), pat))
    # Pattern $52, voice 1's rise: its KEYOFF rows (32 and 64) at 3, the hold
    # rows 5 and 6, which the dither lays at 16/3 a call.
    pat = s.patterns[0x52]
    assert [step(pat[r * 4 + 3]) for r in (32, 64)] == [3, 3]
    assert {step(pat[r * 4 + 3]) for r in range(5, 31)} == {5, 6}

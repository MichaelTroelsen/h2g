"""A note row that opens a slide keeps the calls after its onset frame.

Battle_of_Britain's voice 1 note at frame 648 (record `$0D`: noise, `81 / 81 /
81 / stop`) reads, in the original, `01F0` on the fetch frame and `0200` on
the next -- the fetch skips the slide's add (`$8034`/`$8054` -> `JMP $831F`
past `$8249`), every later frame adds 8. Ours wrote the frequency on all three
slide calls of the 4-call row (a relative note 0 is `cptr->freq = ...` then
`goto PULSEEXEC`, gplay.c:706-723), delivered nothing, and ran the whole slide
one frame behind (`01F0 01F0 01FC`, a steady -8 units).

`goatwriter.note_row_slide` holds the slide off for the calls of the onset
frame only, turns the later restating writes into `WAVE_NOTE_KEEP` and spends
the original's one add over the calls the row keeps.
"""
import pytest

from h2g.goatwriter import note_row_slide as N
from h2g.goatwriter.constants import WAVE_NOTE_KEEP

NOTE = 0x70
REST = 0xBD
UP = 1
PLAIN = [(0x41, 0), (0x41, 0), (0x41, 0), (0xFF, 0)]


def _song(rows):
    flat = [v for r in rows for v in r]
    return [flat], [[0, 0xFF, 0]]


def _run(entries=None, rows=None, m=2, calls=4, onset=0, table=None,
         exact=None, vib=frozenset(), starts=(1,)):
    rows = rows or [(NOTE, 1, UP, 6), (REST, 0, UP, 6), (REST, 0, UP, 6),
                    (0xFF, 0, 0, 0)]
    patterns, tracks = _song(rows)
    table = [(0, v) for v in (3, 4, 5, 3, 3, 5)] if table is None else table
    exact = [16 / 3] * 6 if exact is None else exact
    out = N.note_row_slide_pass(
        patterns, tracks, list(PLAIN if entries is None else entries),
        list(starts), table, exact, m, calls, onset, vib)
    return out, table


def _entry(table, patterns, row=0):
    i = patterns[0][row * 4 + 3]
    return (table[i - 1][0] << 8) | table[i - 1][1]


def test_the_note_row_spends_the_originals_one_add_on_the_calls_it_keeps():
    """Onset on the first call of its frame, 2 calls a frame, 4-call rows: the
    onset frame's calls 1 and 2 stay writes, the slide runs on call 3 alone
    and carries the whole 8 (16/3 a call * 2 * 3/4 = 8 a frame, one frame)."""
    (pats, entries, edited), table = _run()
    assert edited == 1
    assert entries == [(0x41, 0), (0x41, 0), (0x41, WAVE_NOTE_KEEP), (0xFF, 0)]
    assert _entry(table, pats) == 8
    assert pats[0][4 * 1 + 3] == 6          # the hold rows keep their entry


def test_onset_on_the_second_call_frees_one_more_call():
    """Call 1 is the frame's last call, so calls 2 and 3 are both past it:
    two writes released, the same 8 over two calls (4 each)."""
    (pats, entries, edited), table = _run(onset=1)
    assert edited == 1
    assert entries[:3] == [(0x41, 0), (0x41, WAVE_NOTE_KEEP),
                           (0x41, WAVE_NOTE_KEEP)]
    assert _entry(table, pats) == 4


def test_a_block_a_vibrato_instrument_shares_is_left_alone():
    (pats, entries, edited), _t = _run(vib=frozenset({1}))
    assert edited == 0 and entries == PLAIN


def test_a_block_another_instrument_vibrates_on_is_left_alone():
    rows = [(NOTE, 1, UP, 6), (REST, 0, UP, 6), (NOTE, 2, 4, 1),
            (0xFF, 0, 0, 0)]
    (pats, entries, edited), _t = _run(rows=rows, starts=(1, 1))
    assert edited == 0 and entries == PLAIN


def test_a_program_that_is_not_plain_is_left_alone():
    odd = [(0x41, 0), (0x41, 3), (0xFF, 0)]
    (_p, entries, edited), _t = _run(entries=odd)
    assert edited == 0 and entries == odd


def test_rows_that_are_not_whole_frames_are_left_alone():
    (_p, entries, edited), _t = _run(calls=5)
    assert edited == 0 and entries == PLAIN


def test_an_unknown_onset_position_leaves_everything():
    (_p, entries, edited), _t = _run(onset=None)
    assert edited == 0 and entries == PLAIN


def test_a_row_with_no_slide_is_not_a_site():
    rows = [(NOTE, 1, 0, 0), (REST, 0, 0, 0), (0xFF, 0, 0, 0)]
    (_p, entries, edited), _t = _run(rows=rows)
    assert edited == 0 and entries == PLAIN


def test_the_seam_turns_the_pass_off(monkeypatch):
    monkeypatch.setattr(N, "ENABLED", False)
    (_p, entries, edited), _t = _run()
    assert edited == 0 and entries == PLAIN


def test_a_program_that_already_leaves_the_slide_calls_is_not_rewritten():
    """`wave, stop` writes call 1 only: the onset frame's second call is free,
    which this pass does not hold (it only turns writes into keeps)."""
    short = [(0x41, 0), (0xFF, 0)]
    (_p, entries, edited), _t = _run(entries=short)
    assert edited == 0 and entries == short


# --- Battle_of_Britain, from the converted file -----------------------------

def _converted_bob():
    from corpus import CORPUS
    from test_note_rise import _converted
    if not (CORPUS / "Battle_of_Britain.sid").exists():
        pytest.skip("no corpus on this machine")
    sng, _lines, _opts = _converted("Battle_of_Britain")
    return sng


def _slide_note_rows(sng):
    """`(note row, its speed-table step)` for every note that opens a slide."""
    from songview import parse_sng
    s = parse_sng(sng)
    table = s.tables["STBL"]
    out = []
    for pat in s.patterns:
        for k in range(0, len(pat), 4):
            if pat[k] == 0xFF:
                break
            if 0x60 <= pat[k] <= 0xBC and pat[k + 2] == UP and pat[k + 3]:
                t = table[pat[k + 3] - 1]
                out.append(((t[0] << 8) | t[1]))
    return s, out


def test_battle_of_britain_voice_one_note_opens_the_slide_one_frame_late(monkeypatch):
    """Voice 1's note at frame 648: the program `81 / 81 / 81` restated the
    pitch on every slide call. Now only the onset frame's two calls do, and
    the row carries the 8 the original adds on the frame after its fetch."""
    s, steps = _slide_note_rows(_converted_bob())
    wt = s.tables["WTBL"]
    block = [(a, b) for a, b in wt if a == 0x81]
    assert (0x81, 0) in block and block.count((0x81, WAVE_NOTE_KEEP)) == 1
    assert 8 in steps


def test_battle_of_britain_is_as_it_was_with_the_pass_off(monkeypatch):
    monkeypatch.setattr(N, "ENABLED", False)
    s, steps = _slide_note_rows(_converted_bob())
    wt = s.tables["WTBL"]
    assert (0x81, WAVE_NOTE_KEEP) not in wt
    assert 8 not in steps

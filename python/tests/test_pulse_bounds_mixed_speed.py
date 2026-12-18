"""A per-record-bounds sweep whose per-call rate an integer speed misses by
over 5% is laid as a MIX of the two speeds either side of it, as the triangle
engine's already is (`pulse._mixed_legs`, `_pulse_program(frac=True)`); a rate
under 1 a call whose first ascent outlasts every note the song holds on the
record is laid as a one-period LOOP instead (`pulse._fine_loop`), because the
coarse mix leaves the width still on half of the player's moving frames (the
printed `pul`, W_A_R 13931 -> 12852).

W_A_R record 3 (GT 4, the long voice-1 pad of the first minute) sweeps 2 a
frame; at -S4 that is HALF a unit a call, which `max(1, round(2 / 4))` clamped
to 1 -- twice the player's sweep, so the pad's pulse width ran at 4 a frame
against the original's 2 for the 40 seconds the note sounds (aud-gap-w-a-r).
"""
import sys
from fractions import Fraction
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.detect import detect                                 # noqa: E402
from h2g.goatwriter import pulse as P                         # noqa: E402
from h2g.sidfile import load_sid                              # noqa: E402

WAR = "W_A_R.sid"
RECORD = 3          # rate byte 2, bounds $FE, opens on width 0
MULT = 4


def _quiet(*_a, **_k):
    pass


def _widths(entries, loop, calls):
    """Width after each call of a Goattracker pulse program (gplay.c:872-902)."""
    out, ptr, width = [], 0, 0
    while len(out) < calls:
        if ptr >= len(entries):
            ptr = loop
        a, b = entries[ptr]
        ptr += 1
        if a >= 0x80:
            width = ((a & 0x0F) << 8) | b
            out.append(width)
            continue
        spd = b - 256 if b >= 128 else b
        for _ in range(a):
            width = (width + spd) & 0xFFF
            out.append(width)
    return out[:calls]


# --- the leg rows, no corpus needed ------------------------------------------

@pytest.mark.parametrize("calls,travel", [(7680, 3840), (512, 256), (301, 150)])
def test_a_rate_under_one_a_call_plays_exactly_its_travel_in_its_calls(
        calls, travel):
    rows = P._mixed_rows(+1, calls, travel, 0)
    assert all(0 < t <= 127 for t, _ in rows)
    assert {s for _, s in rows} <= {0, 1}
    assert sum(t for t, _ in rows) == calls
    assert sum(t * s for t, s in rows) == travel


def test_a_half_unit_leg_takes_twice_the_calls_of_its_distance():
    rows = P._mixed_leg(+1, 256, Fraction(1, 2))
    assert sum(t for t, _ in rows) == 512
    assert sum(t * s for t, s in rows) == 256
    down = P._mixed_leg(-1, 256, Fraction(1, 2))
    assert sum(t * (s - 256 if s >= 128 else s) for t, s in down) == -256


# --- the record ---------------------------------------------------------------

@pytest.fixture(scope="module")
def war():
    sid = load_sid(str(CORPUS / WAR))
    return sid, detect(sid, _quiet)


@needs_corpus
def test_the_rate_is_half_a_unit_a_call_and_one_misses_it_by_100_percent(war):
    sid, det = war
    base = det.instr_start + RECORD * det.instr_stride
    assert sid.data[base + det.pulse_rate_field] == 2
    assert det.pulse_bounds >= 0
    plain, _ = P._pulse_program(sid, det, RECORD, True, MULT)
    w = _widths(plain, 0, 400)
    assert w[-1] - w[0] > 350, "the integer program sweeps 1 a call"


@needs_corpus
def test_the_mixed_program_sweeps_half_a_unit_a_call(war):
    sid, det = war
    entries, loop = P._pulse_program(sid, det, RECORD, True, MULT, frac=True)
    w = _widths(entries, loop, 3000)
    for k in (500, 1000, 2000, 3000):
        assert abs(w[k - 1] - k / 2) < 64, (k, w[k - 1])


@needs_corpus
def test_the_layout_carries_the_mixed_program_not_the_clamp(war):
    sid, det = war
    entries, starts = P._pulse_layout(sid, det, det.instr_used, True, MULT)
    # `starts` is each GT instrument's 1-based first entry; GT instrument
    # 1 is the init record, so source record i is instrument i + 1.
    start = starts[RECORD + 1] - 1
    w = _widths(entries[start:], 0, 2000)
    assert abs(w[1999] - 1000) < 64, w[1999]


def test_a_half_unit_stair_is_centred_on_the_line():
    # each cell holds then moves; the leg's first hold is split with its end
    # so the width strays about a quarter cell either side, not half one way
    rows = P._mixed_rows(+1, 7680, 3840, 0)
    w = _widths([P._setrow(0)] + rows, 1, 7680)
    worst = max(abs(x - (k + 1) / 2) for k, x in enumerate(w))
    assert worst < 40, worst


# --- the loop: a rate under 1 a call that no note outlasts the ascent of --------

LONGEST = 1452      # W_A_R's longest note on record 3, in calls (record_note_calls)


def _play_table(table, start, calls):
    """Width after each call of the block at 0-based `start` of a finished
    pulse table, following its jump rows ($FF, 1-based target)."""
    out, ptr, width = [], start, 0
    while len(out) < calls:
        a, b = table[ptr]
        if a == 0xFF:
            ptr = b - 1
            continue
        ptr += 1
        if a >= 0x80:
            width = ((a & 0x0F) << 8) | b
            out.append(width)
            continue
        spd = b - 256 if b >= 128 else b
        for _ in range(a):
            width = (width + spd) & 0xFFF
            out.append(width)
    return out[:calls]


def _frames_moved(widths, per_frame=MULT):
    """Frames whose last call's width differs from the frame before's: what
    siddump prints and `pul` counts."""
    ends = widths[per_frame - 1::per_frame]
    return sum(1 for a, b in zip(ends, ends[1:]) if a != b), len(ends) - 1


def test_a_half_unit_rate_is_a_two_row_loop_that_moves_every_frame():
    entries, loop = P._fine_loop(0, Fraction(1, 2), 0xF00, LONGEST)
    assert loop == 1 and len(entries) == 3
    w = _widths(entries, loop, 4000)
    assert abs(w[3999] - 2000) <= 1
    moved, of = _frames_moved(w)
    assert moved == of, (moved, of)


def test_the_loop_stands_only_while_the_first_ascent_outlasts_the_note():
    # 0 -> $F00 at half a unit a call is 7680 calls
    assert P._fine_loop(0, Fraction(1, 2), 0xF00, 7680) is not None
    assert P._fine_loop(0, Fraction(1, 2), 0xF00, 7681) is None
    assert P._fine_loop(0, Fraction(1, 2), 0, LONGEST) is None   # no ascent
    assert P._fine_loop(0, Fraction(3, 2), 0xF00, LONGEST) is None  # not < 1


def test_a_three_call_period_spreads_its_moves():
    entries, loop = P._fine_loop(0, Fraction(2, 3), 0xF00, 100)
    w = _widths(entries, loop, 3000)
    assert abs(w[2999] - 2000) <= 1
    assert max(b - a for a, b in zip(w, w[1:])) == 1


@needs_corpus
def test_the_record_loops_where_the_notes_are_known_and_mixes_where_not(war):
    sid, det = war
    looped = P._pulse_program(sid, det, RECORD, True, MULT, frac=True,
                              note_calls=LONGEST)
    assert looped[1] == 1 and len(looped[0]) == 3
    unknown = P._pulse_program(sid, det, RECORD, True, MULT, frac=True)
    assert unknown == P._pulse_program(sid, det, RECORD, True, MULT,
                                       frac=True, note_calls=None)
    assert len(unknown[0]) > 20, "no note data: the coarse mix stands"
    long_note = P._pulse_program(sid, det, RECORD, True, MULT, frac=True,
                                 note_calls=9000)
    assert long_note == unknown


@needs_corpus
def test_a_converted_w_a_r_lays_its_pad_as_the_loop(monkeypatch):
    import json
    import fidelity
    from h2g import goatwriter as gw
    from h2g.convert import convert
    presets = Path(__file__).resolve().parents[2] / "presets.json"
    if not presets.exists():
        pytest.skip("presets.json not available here")
    doc = json.loads(presets.read_text(encoding="utf-8"))
    seen: list = []
    real_notes, real_layout = gw.pulse.record_note_calls, gw.build._pulse_layout

    def notes(*a, **k):
        out = real_notes(*a, **k)
        seen.append(("notes", out))
        return out

    def layout(*a, **k):
        out = real_layout(*a, **k)
        seen.append(("layout", out, k.get("note_calls"), k.get("lead", 1)))
        return out

    monkeypatch.setattr(gw.pulse, "record_note_calls", notes)
    monkeypatch.setattr(gw.build, "_pulse_layout", layout)
    convert(str(CORPUS / WAR), log=_quiet,
            **fidelity._preset_opts(doc, WAR))
    note_calls = [x for x in seen if x[0] == "notes"][-1][1]
    assert note_calls[RECORD] == LONGEST
    _, (entries, starts), passed, lead = [
        x for x in seen if x[0] == "layout"][-1]
    assert passed[RECORD] == LONGEST
    start = starts[RECORD + lead] - 1
    w = _play_table(entries, start, 2000)
    assert abs(w[1999] - 1000) <= 2
    moved, of = _frames_moved(w)
    assert moved == of, (moved, of)

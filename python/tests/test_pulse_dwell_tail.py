"""`pulse_dwell_tail`: the passes a dwelling plan has no patterns left for,
played by the stored patterns whose widths stand nearest
(thing-on-a-spring-late-loss-r2, base 967f79b).

Thing_on_a_Spring's 208 patterns say the pulse width for 454 s. The orderlists
then started over, and voice 2 replayed the first pass's phases, its width $20F
and $29F a call off in the ninth and tenth minutes. The orderlists still have room, and
the same rows are stored on several phases (`goatwriter.pulse_dwell_tail`).

SABOTAGE TARGET: `tail_orders` returning {}.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import pulse_dwell_tail as dt  # noqa: E402
from h2g.goatwriter import pulse_dwell_ticks as dt_ticks  # noqa: E402
from h2g.goatwriter.constants import CMD_SETPULSEPTR  # noqa: E402
from h2g.goatwriter.pulse import pattern_rows  # noqa: E402
from h2g.goatwriter.pulse_resync import _rs_read  # noqa: E402
from h2g.vibrato_phase import GT_MAX_SONG_LEN  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
SPRING = CORPUS / "Thing_on_a_Spring.sid"
CALLS, LAG = 2, 6                  # play calls a frame, our trace's lag

# Two widths held still, and a sweep of $10 a call: rows 1, 3 and 5.
TABLE = [(0x88, 0x00), (0xFF, 0x00), (0x89, 0x00), (0xFF, 0x00),
         (0x02, 0x10), (0xFF, 0x05)]
RECORDS = [[0] * 9]
PLAIN = (0x60, 1, 0, 0)


def _piece(row: int, slot: int, pointer: int) -> dt.Piece:
    return dt.Piece(row, slot, ((0x60, 1, CMD_SETPULSEPTR, pointer),), 0xF0)


def _voice(wanted: list, shift: int = 0xF0, least: int = 0x100
           ) -> dt.TailVoice:
    """A lap of one row, stored on $800 (pattern 0) and on $900 (pattern 1);
    `wanted` is the original's width on each row."""
    rows = len(wanted)
    pieces = [_piece(0, 0, 1)._replace(shift=shift),
              _piece(1, 1, 3)._replace(shift=shift)]
    return dt.TailVoice(0, 4, 1, 0, [PLAIN] * rows, [(1, (0, 0))] * rows,
                        [shift] * rows,
                        {4 * r + c: w for r, w in enumerate(wanted)
                         for c in (1, 2, 3)}, pieces, pieces, 0,
                        least, 0xF00)


def _tail(v: dt.TailVoice, rows: int, room: int = 254) -> dict:
    # `first` is ONSET_CALL, so row r runs the calls 4r to 4r + 3.
    return dt.tail_orders([v], {0: rows}, TABLE, RECORDS, 1, room, 0xF0)


def test_a_later_pass_is_played_by_the_pattern_whose_width_is_nearest():
    v = _voice([0x800, 0x900, 0x8F0, 0x8E0, 0x810, 0x8F0, 0x8F0])
    track, back, end, off, was, _ = _tail(v, 5)[0]
    assert track == [0, 1, 1, 1, 0]
    assert end == 5 and back == 1        # and on where the next one is nearest
    assert off < was


def test_a_width_the_original_never_has_is_the_last_choice():
    wanted = [0x900, 0x900, 0x870, 0x870, 0x870, 0x870]
    assert _tail(_voice(wanted), 4)[0][0] == [0, 1, 0, 0]
    # $800 is under the voice's range: farther off than any width inside it.
    assert _tail(_voice(wanted, least=0x870), 4)[0][0] == [0, 1, 1, 1]


def test_the_list_holds_the_tail():
    v = _voice([0x800, 0x900] + [0x900] * 8)
    assert len(_tail(v, 8)[0][0]) == 8
    assert len(_tail(v, 8, room=4)[0][0]) == 4


def test_a_transposition_is_named_where_the_list_comes_back_to():
    track, back, *_ = _tail(_voice([0x800] + [0x900] * 6, 0xF2), 4)[0]
    assert track[back] == 0xF2 and track[0] == 0xF2
    assert [b for b in track if b < 0xD0] == [0, 1, 1, 1]


def test_the_pulse_table_is_read_as_the_player_runs_it():
    s = dt._TableRun(TABLE)
    assert s.step(0x123, 1, 0) == 0x800          # sets on its first call
    assert s.step(0x800, 1, 7) == 0x800          # and stops
    assert [s.step(0x100, 5, n) for n in range(5)] == [0x110] * 5   # endless


def test_a_list_that_stands_on_the_right_widths_is_left_alone():
    assert _tail(_voice([0x800, 0x900] * 5), 6) == {}


def _build(on: bool) -> bytes:
    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, SPRING.name)
    opts.update(pulse_dwell_tail=on)
    return bytes(convert(str(SPRING), log=lambda m: None, **opts))


@pytest.fixture(scope="module")
def builds():
    return _build(False), _build(True)


@needs_corpus
def test_it_costs_orderlist_entries_alone(builds):
    was, now = map(_rs_read, builds)
    assert now.patterns == was.patterns
    assert now.tables == was.tables and now.records == was.records
    for a, b in zip(was.tracks, now.tracks):
        # The planned entries stand: two calls a tick, two ticks a row.
        rows = n = 0
        while rows < 454 * 25:
            rows += len(pattern_rows(was.patterns[a[n]]))
            n += 1
        assert b[:n - 1] == a[:n - 1]
        assert a.index(0xFF) < b.index(0xFF) <= GT_MAX_SONG_LEN
        assert b[b.index(0xFF) + 1] < b.index(0xFF)


@needs_corpus
def test_only_the_width_moves_and_it_comes_nearer(builds, tmp_path):
    for tool in (fidelity.SIDDUMP, fidelity.GT2RELOC):
        if not pathlib.Path(tool).exists():
            pytest.skip(f"{tool} not built")
    seconds = 600
    frames = seconds * 50
    theirs = [fidelity.register_timeline(v.pulse_events, frames) for v in
              fidelity.run_siddump(SPRING, seconds, 0, fidelity.SIDDUMP)]
    sides = []
    for name, blob in zip(("off", "on"), builds):
        work = tmp_path / name
        work.mkdir()
        packed = fidelity.pack_sid(fidelity.legalise_restarts(blob)[0], work,
                                   fidelity.GT2RELOC, CALLS, original=SPRING)
        got = fidelity.run_siddump(packed, seconds, 0, fidelity.SIDDUMP,
                                   calls=CALLS)
        sides.append([[fidelity.register_timeline(events, frames)
                       for events in (v.freq_events, v.wf_events,
                                      v.pulse_events)] for v in got])
    was, now = sides
    end = 454 * 50                       # the plan's

    def off_by(side, v):
        return sum(abs(side[v][2][t + LAG] - theirs[v][t]) for t in
                   range(end, frames - LAG)) / (frames - LAG - end)

    for v in range(3):
        assert now[v][:2] == was[v][:2]
        assert now[v][2][:end] == was[v][2][:end]
        assert off_by(now, v) < off_by(was, v)
    assert off_by(now, 2) < .75 * off_by(was, 2)


V8 = CORPUS / "Last_V8.sid"


@needs_corpus
def test_the_band_stops_at_the_seconds_the_tail_plays():
    """The walk a tail is planned from runs two laps past its ten minutes.
    Last_V8's voice 1 reaches $040 and $FE0 there and $8A0-$EC0 inside them,
    so without `pulse_dwell_tail_band` a later pass turned a step past $EC0
    (last-v8-late-loss). SABOTAGE TARGET: `_tail_voices` ignoring
    `covered`."""
    if not pathlib.Path(fidelity.SIDDUMP).exists():
        pytest.skip("siddump not built")
    seen: list = []
    real = dt.tail_orders

    def spy(voices, *args):
        seen.append({v.ti: (v.least, v.most) for v in voices})
        return real(voices, *args)

    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, V8.name)
    opts.update(pulse_dwell_tail=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dt_ticks, "tail_orders", spy)
        for band in (False, True):
            opts.update(pulse_dwell_tail_band=band)
            convert(str(V8), log=lambda m: None, **opts)
    wide, held = seen[-2][0], seen[-1][0]
    theirs = fidelity.run_siddump(V8, 600, 0, fidelity.SIDDUMP)[0]
    heard = [w for _, w in theirs.pulse_events]
    assert wide[0] < held[0] and held[1] < wide[1]
    assert held[1] == max(heard) == 0xEC0

"""The gate is off for exactly a note's last row (`--row-schedule-gap`,
h2g.goatwriter.row_schedule).

Zoolook counts two work calls a row under a gate that skips one call in four:
rows of 3, 2 and 3 frames. Its player clears the gate as a note's last row
starts, so a note that ends on a row of 3 frames is silent for 3 and one that
ends on a row of 2 for 2 (806 and 403 notes in 180 s). At -S3 that is 9 and 6
calls, where one gatetimer on rows of 8 said 8 of every note.
"""
import inspect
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
from h2g import vibrato_phase as vp  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import row_schedule as rs  # noqa: E402
from h2g.goatwriter.arpeggio import _init_cells  # noqa: E402
from h2g.goatwriter.constants import (CMD_SETTEMPO,  # noqa: E402
                                      CMD_SETWAVEPTR, CMD_TONEPORTA,
                                      CMD_VIBRATO)
from h2g.goatwriter.pre_note_hr import find_hr_pair  # noqa: E402
from h2g.instrument_drop import _RECORD_LEN  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402
import h2g.convert as cv  # noqa: E402
from test_row_schedule import _rows, _struck, _subtune  # noqa: E402

_BUILT: dict = {}


def _build(name, **opts):
    """(blob, log) under the shipped presets, both options stated."""
    key = (name, tuple(sorted(opts.items())))
    if key not in _BUILT:
        doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
        kw = dict(fidelity._preset_opts(doc, name), row_schedule=False,
                  row_schedule_gap=False)
        kw.update(opts)
        lines: list = []
        _BUILT[key] = (bytes(convert(str(SIDS / name), log=lines.append,
                                     **kw)), lines)
    return _BUILT[key]


def _on(name):
    return _build(name, row_schedule=True, row_schedule_gap=True)


def _lengths(walked):
    return [b - a for (a, _r), (b, _s) in zip(walked, walked[1:])]


@needs_corpus
@pytest.mark.parametrize("name", ["Zoolook.sid", "Deep_Strike.sid"])
def test_a_note_is_silent_for_its_own_last_row(name):
    # One pass of the loop: `vibrato_rows` (Deep_Strike, Zoolook) can write
    # three into the orderlist, and the last row of a pass is a row of the
    # cycle's other length, with or without it.
    walked = _subtune(_build(name, row_schedule=True, row_schedule_gap=True,
                             vibrato_rows=False)[0], 0)
    calls = _lengths(walked)
    gaps = {}
    for v in range(3):
        for i, ((_c, row), (_d, after)) in enumerate(zip(walked, walked[1:])):
            struck, cmd, _t = after[v]
            if (not _struck(struck) or cmd == CMD_TONEPORTA
                    or _struck(row[v][0])):
                continue                # a tie, or a note of one row
            if _struck_since(walked, v, i):
                gaps.setdefault(calls[i], []).append(row[v][2] + 1)
    assert set(gaps) == {6, 9}
    for length, seen in gaps.items():
        assert len(seen) > 100 and set(seen) == {length}


def _struck_since(walked, v, i):
    """Whether a note is still held on row `i` (no KEYOFF since it)."""
    while i >= 0:
        note = walked[i][1][v][0]
        if _struck(note):
            return True
        if note == 0xBE:
            return False
        i -= 1
    return False


@needs_corpus
@pytest.mark.parametrize("name", ["Zoolook.sid", "Food_Feud.sid",
                                  "Thanatos.sid"])
def test_no_row_is_shorter_than_the_gatetimer_in_force(name):
    # The packed player fetches a row where the counter meets the gatetimer:
    # a shorter row never does, and the voice stops for good.
    walked = _subtune(_on(name)[0], 0)
    for (_c, row), calls in zip(walked, _lengths(walked)):
        assert all(t < calls for _n, _cmd, t in row)


@needs_corpus
def test_a_row_with_no_free_cell_is_made_up_on_the_next():
    # Row 112 of Food_Feud carries a command on every voice.
    walked = _subtune(_on("Food_Feud.sid")[0], 0)
    music = max(i for i, (_c, row) in enumerate(walked)
                if any(_struck(n) for n, _cmd, _t in row))
    frames = _rows("Food_Feud.sid", 0, music)
    off = [i for i in range(music + 1)
           if walked[i][0] != 3 * sum(frames[:i])]
    assert 0 < len(off) < 10
    assert walked[music][0] == 3 * sum(frames)


@needs_corpus
def test_a_second_pass_out_of_step_is_left_alone():
    # 4672 rows, one more than the three-row cycle holds: the player's second
    # pass starts on another row of the cycle and ours could not.
    blob, log = _on("Thundercats.sid")
    assert any("its second pass starts elsewhere" in line for line in log)
    assert set(_lengths(_subtune(blob, 0))) == {8}


@needs_corpus
@pytest.mark.parametrize("name, subtune, period", [
    ("Go_Go_Dash.sid", 0, [4, 3, 4, 4]),            # BIT abs in its init
    ("Lion_Heart.sid", 0, [3, 2, 3]),
    ("Dragons_Lair_Part_II.sid", 9, [3, 2, 3]),     # the song subtune 0 starts
])
def test_the_counters_of_inits_the_first_reading_gave_up_on(name, subtune,
                                                            period):
    assert _rows(name, subtune) == (period * 12)[:12]


@needs_corpus
def test_bit_is_read_for_this_pass_alone():
    sid = load_sid(str(SIDS / "Go_Go_Dash.sid"))
    assert _init_cells(sid, 0, stack_ops=True, extra_ops=True) is None
    assert _init_cells(sid, 0, stack_ops=True, extra_ops=True, bit_ops=True)


@needs_corpus
def test_the_vibrato_chains_start_on_the_rows_as_scheduled(monkeypatch):
    # ACE_II's phase chains start on a note's second row: call 5 or 8 of the
    # program (rows of 6 and 9), never the 7 a row of 8 gave them.
    seen = set()
    real = vp.stem_rows

    def spy(kept, nb, t_row, null_row, nulls_to=None):
        seen.add((t_row, nulls_to))
        return real(kept, nb, t_row, null_row, nulls_to)

    monkeypatch.setattr(vp, "stem_rows", spy)
    _BUILT.pop(("ACE_II.sid", (("row_schedule", True),
                               ("row_schedule_gap", True))), None)
    _blob, log = _on("ACE_II.sid")
    assert (8, 5) in seen
    said = [line for line in log if "vibrating note(s)" in line]
    assert said


@needs_corpus
def test_the_option_does_nothing_without_the_schedule():
    assert (_build("Zoolook.sid", row_schedule_gap=True)[0]
            == _build("Zoolook.sid")[0])


def test_off_by_default():
    assert (inspect.signature(convert).parameters["row_schedule_gap"].default
            is False)


@needs_corpus
def test_the_timer_record_strikes_nothing():
    blob = _on("Zoolook.sid")[0]
    song = rs._RgSong(blob)
    count = blob[song.instr_at]
    last = blob[song.instr_at + 1 + (count - 1) * _RECORD_LEN:][:_RECORD_LEN]
    assert last[0] == 0                 # an AD in number 63 sets a tempo
    named = [body[r * 4] for body in song.bodies
             for r in range(len(body) // 4) if body[r * 4 + 1] == count]
    assert named and not any(_struck(n) for n in named)


# --- what a command column says when it is empty -------------------------

def _effects(blob, laps=2):
    """Per voice, `((effect, parameter), instrument, struck)` after each row's
    tick 0 over `laps` passes of subtune 0 (player.s: `mt_newnoteinit` clears
    the effect, command 0 is the named record's vibrato, 5-F leave it)."""
    song = rs._RgSong(blob)
    param = {k + 1: blob[song.instr_at + 1 + k * _RECORD_LEN + 5]
             for k in range(blob[song.instr_at])}
    orders = rs._sched_orders(blob)[:3]
    lap = max(rs._rg_lane(o, b, song.bodies, 1 << 16)[1] for o, b in orders)
    out = []
    for o, b in orders:
        ins, state, seen = 1, (0, 0), []
        for _entry, p, r in rs._rg_lane(o, b, song.bodies, laps * lap)[0]:
            note, named, cmd, data = song.bodies[p][r * 4:r * 4 + 4]
            ins = named or ins
            if _struck(note):
                state = (0, param[ins])
            if cmd == 0:
                state = (0, param[ins])
            elif cmd <= CMD_VIBRATO:
                state = (cmd, data)
            # Parameter 0 is no vibrato, by either command.
            seen.append(((0, 0) if state in ((0, 0), (CMD_VIBRATO, 0))
                         else state, ins, _struck(note)))
        out.append(seen)
    return out


def _both_sides(name):
    """The song as the schedule got it and as it left it."""
    key = ("sides", name)
    if key not in _BUILT:
        sides = []
        real = cv._schedule_rows

        def spy(blob, *args, **kw):
            res = real(blob, *args, **kw)
            sides.append((bytes(blob), bytes(res)))
            return res

        cv._schedule_rows = spy
        try:
            _BUILT.pop((name, (("row_schedule", True),
                               ("row_schedule_gap", True))), None)
            _on(name)
        finally:
            cv._schedule_rows = real
        _BUILT[key] = sides[-1]
    return _BUILT[key]


@needs_corpus
@pytest.mark.parametrize("name, spoken", [
    ("Shockway_Rider.sid", 0), ("Lightforce.sid", 0), ("ACE_II.sid", 0),
    ("Food_Feud.sid", 0), ("Deep_Strike.sid", 0), ("Zoolook.sid", 0),
    # Rows whose three voices all need their cell, two passes of them.
    ("Saboteur_II.sid", 24),
])
def test_the_schedule_leaves_every_voice_its_effect(name, spoken):
    """A tempo command in the cell that ends a tie kept the voice still for as
    long as the tempos went on: Shockway_Rider's voice 0 missed 7248 of the
    original's pitch changes in 600 s, 0 with the option off."""
    before, after = map(_effects, _both_sides(name))
    off = 0
    for voice, was in enumerate(before):
        first = next(i for i, (_s, _i, note) in enumerate(was) if note)
        for (state, _i, _n), (now, _j, _m) in zip(was[first:],
                                                  after[voice][first:]):
            # `4 p` is the instrument's vibrato without its delay (no number
            # was left for the record that would hold it).
            if now != state and now != (CMD_VIBRATO, state[1]):
                off += 1
    assert off <= spoken


@needs_corpus
def test_the_second_pass_opens_on_the_record_the_first_left():
    # ACE_II's voice 0 opens on 136 rows of rest. Named there, record 1 took
    # the vibrato from the note the second pass comes in on: 177 changes.
    before, after = _both_sides("ACE_II.sid")
    was, now = _effects(before)[0], _effects(after)[0]
    lap = len(was) // 2
    first = next(i for i, (_s, _i, note) in enumerate(was) if note)
    assert first == 136
    assert was[lap + first - 2][0][1] and was[first - 2][0] == (0, 0)
    assert [s for s, _i, _n in now[lap:lap + first]] \
        == [s for s, _i, _n in was[lap:lap + first]]


@needs_corpus
def test_a_tied_notes_vibrato_starts_on_the_players_frame():
    # ACE_II's gate is 4 frames: call 13 at -S3. The delay of a tie counts
    # from the row behind it, where the record's own 10 made that call 20
    # after a row of 9 calls and 17 after one of 6.
    blob = _on("ACE_II.sid")[0]
    song = rs._RgSong(blob)
    recs = [blob[song.instr_at + 1 + k * _RECORD_LEN:][:_RECORD_LEN]
            for k in range(blob[song.instr_at])]
    orders = rs._sched_orders(blob)[:3]
    calls = _lengths(_subtune(blob, 0))
    lane = rs._rg_lane(*orders[0], song.bodies, len(calls))[0]
    cells = [song.bodies[p][r * 4:r * 4 + 4] for _e, p, r in lane]
    starts, ins = {}, 1
    for i, (note, named, cmd, data) in enumerate(cells):
        ins = named or ins
        if not (_struck(note) and (cmd, data) == (CMD_TONEPORTA, 0)
                and recs[ins - 1][5]):
            continue
        left, call, counting = recs[ins - 1][6], calls[i], False
        for j in range(i + 1, len(calls)):
            if _struck(cells[j][0]) or 0 < cells[j][2] <= CMD_VIBRATO:
                break
            counting = counting or cells[j][2] == 0
            if counting and left <= calls[j] - 1:
                starts.setdefault(calls[i], set()).add(call + left)
                break
            left -= (calls[j] - 1) * counting
            call += calls[j]
    assert starts[9] == {13} and starts[6] == {13}


@needs_corpus
def test_a_tempo_is_said_where_nothing_else_is():
    # Every length of Shockway_Rider's rows is still said, by some voice.
    before, after = _both_sides("Shockway_Rider.sid")
    song = rs._RgSong(after)
    said = {body[r * 4 + 3] for body in song.bodies
            for r in range(len(body) // 4) if body[r * 4 + 2] == CMD_SETTEMPO}
    assert {4, 6} <= said
    assert set(_lengths(_subtune(after, 0))) >= {4, 6}


# --- what was timed from the row's old length ----------------------------

@needs_corpus
def test_a_row_that_pays_back_a_debt_is_silent_for_the_players_own_row():
    # Go_Go_Dash plays 53 rows of 16 calls at 20 (a row before them had no
    # free cell): the gate falls as the player's row starts, 16 calls before
    # the next one, not 20.
    walked = _subtune(_on("Go_Go_Dash.sid")[0], 0)
    calls = _lengths(walked)
    music = max(i for i, (_c, row) in enumerate(walked)
                if any(_struck(n) for n, _cmd, _t in row))
    frames = _rows("Go_Go_Dash.sid", 0, music)
    longer = 0
    for v in range(3):
        for i, ((_c, row), (_d, after)) in enumerate(
                zip(walked[:music], walked[1:music + 1])):
            struck, cmd, _t = after[v]
            if (not _struck(struck) or cmd == CMD_TONEPORTA
                    or _struck(row[v][0]) or not _struck_since(walked, v, i)):
                continue
            gap = row[v][2] + 1
            assert gap <= min(calls[i], 4 * frames[i]), (v, i)
            longer += calls[i] > 4 * frames[i] and gap == 4 * frames[i]
    assert longer > 50


@needs_corpus
@pytest.mark.parametrize("name, base, lead, opts", [
    ("Go_Go_Dash.sid", 15, 8, {}),
    # `release_row` puts a gate-off of its own a row early: off beside the gap.
    ("Lion_Heart.sid", 8, 6, {"release_row": False}),
])
def test_the_pre_note_pair_is_timed_on_the_row_as_played(name, base, lead,
                                                         opts):
    # `pre_note_hr` waits from the row's start to 2 frames before the next
    # note: the wait is the row's own length less the lead (a note's gate edge
    # shows a call after its tick 0, and the write takes one), 1 at least.
    blob = _build(name, row_schedule=True, row_schedule_gap=True, **opts)[0]
    pair = find_hr_pair(load_sid(str(SIDS / name)).data)
    song = rs._RgSong(blob)
    at = song.tables_at
    wtbl = list(zip(blob[at + 1:at + 1 + blob[at]],
                    blob[at + 1 + blob[at]:at + 1 + 2 * blob[at]]))
    orders = rs._sched_orders(blob)[:3]
    calls = _lengths(_subtune(blob, 0))
    lanes = [rs._rg_lane(o, b, song.bodies, len(calls))[0] for o, b in orders]
    visits: dict = {}
    for lane in lanes:
        for i, (entry, p, r) in enumerate(lane[:len(calls)]):
            _note, _ins, cmd, data = song.bodies[p][r * 4:r * 4 + 4]
            waited = (rs._hr_delay(wtbl, data, pair)
                      if cmd == CMD_SETWAVEPTR else None)
            if waited is not None:
                visits.setdefault((entry, r), set()).add((waited, calls[i]))
    seen = [next(iter(s)) for s in visits.values() if len(s) == 1]
    # Rows of other lengths than the one tempo the pass counted with.
    assert len(seen) > 100 and {n for _w, n in seen} - {base}
    assert all(waited == max(1, n - lead) for waited, n in seen)


def test_a_debt_is_no_part_of_the_players_gap():
    # A row with no free cell keeps the row before it (12 for 16); the next
    # pays it back (20 for 16), and the one after is on time.
    assert rs._player_gaps([12, 16, 16, 16], [12, 12, 20, 16]) \
        == [12, 12, 16, 16]

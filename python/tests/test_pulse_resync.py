"""The bounds engine's pulse sweep re-aligned after ties and rests on the
finished song (h2g.goatwriter.pulse_resync), and the pulse rows nothing plays.

Knucklebusters' subtune 0 (the report's extra row Knucklebusters_1) holds
notes for up to 4000 frames in ties, and its player holds the width one frame
at each tie; ours ran on. The original's width model is checked against a
trace of the original, ours against the packed file's.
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
import presets  # noqa: E402
from h2g import convert as convert_module  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import pulse_resync as pr  # noqa: E402
from h2g.goatwriter.rest_reseed import (  # noqa: E402
    rest_reaches_bounds_reseed as pr_rest_reseeds)

CORPUS = pathlib.Path(
    "C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
KNUCKLE = CORPUS / "Knucklebusters.sid"
WINDOW = 9000

needs_corpus = pytest.mark.skipif(not KNUCKLE.exists(),
                                  reason="corpus not on this machine")
needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(), reason="siddump not built")


def test_the_option_is_off_and_per_song():
    assert inspect.signature(convert).parameters["pulse_resync"].default \
        is False
    assert "pulse_resync" in presets.EXCLUDED_FROM_ALWAYS


# --- the table's arithmetic, on programs small enough to read ----------------

def test_a_program_plays_as_the_packed_player_does():
    prog = pr._RsPrograms([(0x81, 0x00), (3, 5), (2, 0xFF), (0xFF, 2)])
    assert prog.widths(1, 0, 8) == [0x100, 0x105, 0x10A, 0x10F, 0x10E, 0x10D,
                                    0x112, 0x117]
    stops = pr._RsPrograms([(0x80, 0x10), (0xFF, 0)])
    assert stops.widths(1, 0, 4) == [0x10] * 4


def test_an_entry_stands_where_the_program_does_one_call_on():
    rows = [(0x80, 0x00), (24, 21), (27, 0xEB), (27, 21), (0xFF, 3)]
    prog = pr._RsPrograms(rows)
    want = prog.widths(1, 0, 60)
    for n in (5, 24, 30, 50):
        up = want[n + 1] > want[n]
        entry = pr._rs_entry_rows(prog, 1, want[n], 1 if up else -1)
        assert entry is not None and len(entry) <= 3
        with_it = pr._RsPrograms(rows + list(entry))
        got = with_it.widths(len(rows) + 1, 0, 60)
        # The pointer's own call plays the set row; the frame's sample is the
        # call after it.
        assert got[1] == want[n]
        # The same turn of the cycle, from there on.
        first = next(k for k in range(len(want)) if want[k] == want[n]
                     and (want[k + 1] > want[k]) == up)
        assert got[1:30] == prog.widths(1, 0, first + 40)[first:first + 29]


def _song(tracks, patterns, pulse=()):
    record = bytearray(25)
    record[9:11] = b"02"
    return pr._RsSong(b"", [bytes(t) for t in tracks], [record],
                   [[], list(pulse), [], []], [list(p) for p in patterns])


def test_a_split_repeat_moves_the_restart_with_it():
    """`$D3 01` is four plays; the second gets a copy, and the restart that
    pointed behind the repeat points at the same entry after it."""
    row = [0xBD, 0, 0, 0]
    end = [0xFF, 0, 0, 0]
    song = _song([[0xD3, 1, 0, 0xFF, 2]], [row * 2 + end, row * 2 + end])

    class Play:
        def __init__(self, *place):
            self.place = place

    placed = [(1, [Play(0, 1, k) for k in (0, 2, 3)], {0: 7}),
              (1, [Play(0, 1, 1)], {1: 9}),
              (0, [Play(0, 2, 0)], {})]
    assert pr._rs_apply(song, placed) == 4
    assert song.tracks[0] == bytes([1, 2, 1, 1, 0, 0xFF, 4])
    assert song.patterns[1][2:4] == [9, 7] and song.patterns[1][6:8] == [0, 0]
    assert song.patterns[2][2:4] == [0, 0] and song.patterns[2][6:8] == [9, 9]


# --- Knucklebusters -----------------------------------------------------------

@pytest.fixture(scope="module")
def knuckle():
    """(sid, det, multiplier, the song before the pass, after it, log)."""
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, KNUCKLE.name), pulse_resync=True)
    seen, log = {}, []
    real = convert_module._pulse_resync_pass

    def spy(blob, sid, det, multiplier, say=None):
        seen.update(args=(sid, det, multiplier), before=blob)
        seen["after"] = real(blob, sid, det, multiplier, say)
        return seen["after"]

    convert_module._pulse_resync_pass = spy
    try:
        out = convert(KNUCKLE, log=log.append, **opts)
    finally:
        convert_module._pulse_resync_pass = real
    return (*seen["args"], seen["before"], seen["after"], log, out)


def _error(blob, sid, det, m):
    """Mean width error of each lane in the window, ours modelled."""
    song = pr._rs_read(blob)
    lanes, _turned = pr._rs_lanes(song, sid, det, True)
    plan = pr._RsPlanner(song, lanes, m)
    out = {}
    for t, lane in lanes.items():
        at = pr._RsState(0, 0, 0, 0)
        total = frames = 0
        for row in lane:
            if row.frame >= WINDOW:
                break
            if row.cmd == pr.CMD_SETPULSEPTR:
                at = pr._RsState(row.data, plan.before(at, row.frame),
                               row.frame, 1)
            elif row.ours:
                at = pr._RsState(row.ours, plan.width(at, row.frame),
                               row.frame, 0)
            if row.rec and row.rec[1]:
                total += pr._rs_off(plan.width(at, row.frame),
                                 row.width) * row.length
                frames += row.length
        out[t] = total / max(1, frames)
    return out


@needs_corpus
def test_the_ties_and_rests_are_laid(knuckle):
    sid, det, m, before, after, log, _out = knuckle
    assert any("Pulse resync............: 427 CMD_SETPULSEPTR" in s
               for s in log), [s for s in log if "resync" in s]
    was, now = (_error(b, sid, det, m) for b in (before, after))
    # Subtune 0's three voices: the drift is gone.
    for t in range(3):
        assert now[t] < was[t] / 5, (t, was[t], now[t])
    # Nobody pays for it inside the first 180 s: a fetch is laid only where it
    # is no worse off for it (under one width step over what follows it).
    for t in was:
        assert now[t] <= was[t] + 1, (t, was[t], now[t])


@needs_corpus
def test_only_free_command_cells_are_written(knuckle):
    _sid, _det, _m, before, after, _log, out = knuckle
    a, b = pr._rs_read(before), pr._rs_read(after)
    written = 0
    for t in range(len(a.tracks)):
        for (_i, _p, _k, was), (_j, _q, _l, now) in zip(
                a.plays(t), b.plays(t), strict=True):
            for x, y in zip(was, now, strict=True):
                assert x[:2] == y[:2]
                if x[2:] != y[2:]:
                    assert x[2:] == [0, 0] or x[2] == pr.CMD_SETPULSEPTR
                    assert y[2] == pr.CMD_SETPULSEPTR and y[3]
                    written += x[2] == 0
    assert written == 427
    assert len(b.tables[1]) <= 255 and len(b.patterns) <= 208
    assert max(len(t) for t in b.tracks) <= 255
    # Every other table is untouched.
    assert [a.tables[k] for k in (0, 2, 3)] == [b.tables[k] for k in (0, 2, 3)]
    # `add_startup_tempo` runs after it and finds the song it made.
    assert pr._rs_read(out).tables[1] == b.tables[1]


@needs_corpus
def test_the_cut_changes_no_played_call(knuckle):
    """The rows cut from the song as it was: every program a note starts, for
    as long as any play of it lasts, reads the same widths before and after."""
    sid, det, m, before, _after, _log, _out = knuckle
    a, b = pr._rs_read(before), pr._rs_read(before)
    cut = pr._rs_cut_unplayed(b, sid, det, m)
    assert cut > 0 and len(b.tables[1]) == len(a.tables[1]) - cut
    lanes, _turned = pr._rs_lanes(a, sid, det, True)
    longest = {}
    for lane in lanes.values():
        starts = [r for r in lane if r.ours or r.cmd == pr.CMD_SETPULSEPTR]
        for r, nxt in zip(starts, starts[1:]):
            key = (r.instr, r.data if r.cmd == pr.CMD_SETPULSEPTR else 0)
            longest[key] = max(longest.get(key, 0), nxt.frame - r.frame)
    pa, pb = pr._RsPrograms(a.tables[1]), pr._RsPrograms(b.tables[1])
    checked = 0
    for (instr, data), frames in longest.items():
        if data:
            continue
        s, t = (x.records[instr - 1][3] for x in (a, b))
        if s:
            assert pa.widths(s, 0, m * frames) == pb.widths(t, 0, m * frames)
            checked += 1
    assert checked > 10


@needs_corpus
@needs_siddump
def test_the_width_model_is_the_original_s(knuckle):
    """The modelled width against `$D402/$D403` of the original, subtune 0,
    every row of the three voices in the first 100 s."""
    sid, det, _m, before, _after, _log, _out = knuckle
    lanes, _turned = pr._rs_lanes(pr._rs_read(before), sid, det, True)
    voices = fidelity.run_siddump(KNUCKLE, 100, 0)
    for v in range(3):
        line = fidelity.register_timeline(voices[v].pulse_events, 5000)
        rows = [r for r in lanes[v] if r.rec and r.rec[1]
                and 10 < r.frame < 4990]
        off = min(sum(line[r.frame + d] != r.width for r in rows)
                  for d in (-1, 0, 1))
        assert rows and off <= len(rows) // 50, (v, off, len(rows))


def test_a_player_without_the_engine_keeps_its_bytes():
    sid = ROOT / "Commando.sid"
    ref = (ROOT / "Commando.sng").read_bytes()
    assert convert(sid, log=lambda *_: None, pulse_resync=True) == ref


# --- the other songs on the engine -------------------------------------------

def _lanes(name):
    """(sid, det, the lanes) as the pass reads them on the song `name` under
    its presets, the writer's own gate-offs included."""
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, name), pulse_resync=True)
    seen = {}
    real = convert_module._pulse_resync_pass

    def spy(blob, sid, det, multiplier, say=None, **kw):
        seen.update(blob=blob, sid=sid, det=det, kw=kw)
        return blob

    convert_module._pulse_resync_pass = spy
    try:
        convert(CORPUS / name, log=lambda *_: None, **opts)
    finally:
        convert_module._pulse_resync_pass = real
    sid, det = seen["sid"], seen["det"]
    read = pr._rs_lanes(pr._rs_read(seen["blob"]), sid, det,
                        pr_rest_reseeds(sid, det), **seen["kw"])
    assert read is not None, name
    return sid, det, read[0]


@needs_corpus
@needs_siddump
@pytest.mark.parametrize("name, sub, init", [
    # A clock only the wider init run reads (`ROR A`), and a rest after a tie
    # that only holds (the gate's one shared cell).
    ("Flash_Gordon.sid", 0, 0),
    # `release_row`'s KEYOFFs are not fetches; the shared cell again.
    ("W_A_R.sid", 0, 0),
    # A rest that reaches no reseed still holds its frame.
    ("ACE_II.sid", 0, 0),
    # The init starts another song than the number it is given, and subtunes
    # 2-8 of the header load other pattern data: our subtune 9 is PSID 0.
    ("Dragons_Lair_Part_II.sid", 9, 0),
    ("Dragons_Lair_Part_II.sid", 2, 5),
    # `SEI`/`CLI` in the init.
    ("Tarzan.sid", 0, 0),
    # An init that waits on its NMI: the cells are the image's.
    ("I_Ball.sid", 0, 0),
])
def test_the_model_holds_on_the_other_songs(name, sub, init):
    _sid, _det, lanes = _lanes(name)
    voices = fidelity.run_siddump(CORPUS / name, 60, init)
    total = 0
    for v in range(3):
        line = fidelity.register_timeline(voices[v].pulse_events, 3000)
        rows = [r for r in lanes[3 * sub + v] if r.rec and r.rec[1]
                and 10 < r.frame < 2990]
        if not rows:
            continue
        off = min(sum(line[r.frame + d] != r.width for r in rows)
                  for d in (-1, 0, 1))
        assert off <= len(rows) // 50, (v, off, len(rows))
        total += len(rows)
    assert total > 200


def test_a_subtune_loading_other_pattern_data_is_left_alone():
    _sid, _det, lanes = _lanes("Dragons_Lair_Part_II.sid")
    swept = {sub for sub in range(10) for v in range(3)
             for r in lanes[3 * sub + v] if r.rec}
    assert swept == {2, 7, 8, 9}


def test_a_rest_reseeds_only_where_the_shared_note_cell_is_clear():
    def row(note, cmd, frame, kind):
        got = pr._RsRow(note, cmd, 0, (0, 0, 0, 0), 0, frame)
        got.kind = kind
        return got

    # Voice 2 ties at frame 6; voice 0's rests at 0 and 6 and 12 follow it in
    # that order, and voice 1's note at 9 clears the cell again. Inside a
    # frame the voices run 2, 1, 0.
    low = [row(pr.GT_KEYOFF, 0, f, "rest") for f in (0, 6, 12)]
    mid = [row(0x90, 0, 9, "note")]
    high = [row(0x90, pr.CMD_TONEPORTA, 6, "tie")]
    pr._rs_tied_cell([low, mid, high])
    assert [r.kind for r in low] == ["rest", "hold", "rest"]


def test_the_keyoffs_of_a_song_are_named_by_place():
    end = [0xFF, 0, 0, 0]
    song = _song([[0xD1, 0, 0xFF, 0], [0, 0xFF, 0], [0, 0xFF, 0]],
                 [[pr.GT_KEYOFF, 0, 0, 0] + [0xBD, 0, 0, 0] + end])
    song.head = b"GTS5" + bytes(96) + b"\x01"
    places = pr.keyoff_places(song.blob())
    assert places == {(0, 1, 0, 0), (0, 1, 1, 0), (1, 0, 0, 0), (2, 0, 0, 0)}

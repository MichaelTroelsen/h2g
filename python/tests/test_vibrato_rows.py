"""The duration-gated classic vibrato from the command column
(h2g.goatwriter.vibrato_rows).

Knucklebusters' other two subtunes (the main report row and its extra row
Knucklebusters_3) swing at five eighths of the player's depth from an
instrument vibrato, and from the note whatever the player's counter says. The
pass is read on the packed song's traces, the original's beside them.
"""
import inspect
import json
import math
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
from h2g.goatwriter import vibrato_rows as vw  # noqa: E402
from h2g.goatwriter.pulse import packed_pattern_size, pattern_rows  # noqa: E402
from h2g.goatwriter.pulse_recut import CutVoice  # noqa: E402

CORPUS = pathlib.Path(
    "C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
KNUCKLE = CORPUS / "Knucklebusters.sid"
SUBTUNE, FRAMES = 2, 2900               # Knucklebusters_3, one lap

needs_corpus = pytest.mark.skipif(not KNUCKLE.exists(),
                                  reason="corpus not on this machine")
needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(), reason="siddump not built")


def test_the_option_is_off_and_per_song():
    assert inspect.signature(convert).parameters["vibrato_rows"].default \
        is False
    assert "vibrato_rows" in presets.EXCLUDED_FROM_ALWAYS


# --- the pieces --------------------------------------------------------------

def test_a_call_turns_past_the_turning_point():
    """player.s `mt_effect_4`: up while the oscillator is under the compare
    byte, down while its bit 0 is set."""
    vibtime = offset = 0
    path = []
    for _ in range(12):
        vibtime, offset = vw._vw_step(vibtime, offset, (4, 10))
        path.append(offset)
    assert (min(path), max(path)) == (-30, 30)
    turns = [b for a, b, c in zip(path, path[1:], path[2:])
             if (b - a) * (c - b) < 0]
    assert turns == [30, -30]


def _song(records, wave, patterns=(), tracks=()):
    return pr._RsSong(b"", list(tracks), records, [wave, [], [], []],
                      [list(p) for p in patterns])


def test_a_wavetable_row_that_names_the_note_again_names_none():
    record = [0, 0, 1, 0, 0, 0, 0, 0, 0]
    wave = [(0x41, 0), (0x01, 0x80), (0x11, 0), (0xFF, 0)]
    assert vw._vw_unpin(_song([record], wave)).tables[0] == [
        (0x41, 0), (0x01, 0x80), (0x11, 0x80), (0xFF, 0)]
    # Back from another note, or entered there by another record: it says so.
    away = [(0x41, 0), (0x01, 0x0C), (0x11, 0), (0xFF, 0)]
    assert vw._vw_unpin(_song([record], away)).tables[0] == away
    second = [0, 0, 3, 0, 0, 0, 0, 0, 0]
    assert vw._vw_unpin(_song([record, second], wave)).tables[0] == wave


def test_an_end_under_another_transpose_names_its_own():
    """Deep_Strike: without it the second lap plays at the end's transpose."""
    slot = {0: 5, 1: 6}
    assert vw._vw_track(CutVoice([(0, 0xF0), (1, 0xF2)], 0, True), slot) \
        == bytes([0xF0, 5, 0xF2, 6, 0xFF, 0])
    assert vw._vw_track(CutVoice([(0, 0xF0), (1, 0xF0)], 0, True), slot) \
        == bytes([5, 6, 0xFF, 0])


def _lane(track, cmds, back=0, ends=None, cell=0xBD):
    rows = [vw._VwRow(cell, 0, cmd, 6, 0, 0, r) for r, cmd in enumerate(cmds)]
    starts = [6 * r for r in range(len(rows) + 1)]
    if ends is not None:
        starts[-1] = ends
    return vw._VwLane(track, [], rows, starts, [], [], back)


def _swinging(track, cmds):
    lane = _lane(track, cmds)
    lane.swings = [vw._VwSwing(lane.rows, [], 8, [8], 4, [], False, False, 3)]
    lane.spans = [(0, len(cmds))]
    return lane


def test_a_tempo_goes_only_to_a_voice_that_comes_round_with_it():
    """Chain_Reaction: a voice three laps long says a moved tempo once in
    three, and the song stood still from its second."""
    tempo = [0, vw.CMD_SETTEMPO, 0]
    swing = _swinging(0, tempo)
    vw._vw_spare([swing, _lane(1, [0, 0, 0])], [0, 1])
    assert swing.rows[1].spare == (1, 1)
    for other in (_lane(1, [0, 0, 0], ends=60), _lane(1, [0, 0, 0], back=1),
                  _lane(1, tempo)):
        swing = _swinging(0, tempo)
        vw._vw_spare([swing, other], [0, 1])
        assert swing.rows[1].spare is None
    # The tempo a lap opens with is the subtune's clock and stays voice 0's.
    swing = _swinging(0, [vw.CMD_SETTEMPO, 0, 0])
    vw._vw_spare([swing, _lane(1, [0, 0, 0])], [0, 1])
    assert swing.rows[0].spare is None


def test_a_swing_before_a_one_shot_runs_on():
    """Zoolook: its last swing swung on through the pattern it parks on."""
    lane = _lane(0, [0, 0, 8, 0])
    lane.spans = [(0, 2), (2, 3), (3, 4)]
    assert [lane.runs_on(j) for j in range(3)] == [True, False, False]
    lane.back = 2
    assert lane.runs_on(2)


# --- Knucklebusters ----------------------------------------------------------

@pytest.fixture(scope="module")
def knuckle():
    """(sid, det, multiplier, the song before the pass, after it, log)."""
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, KNUCKLE.name), vibrato_rows=True)
    seen, log = {}, []
    real = convert_module._vibrato_rows_pass

    def spy(blob, sid, det, multiplier, say=None):
        seen.update(args=(sid, det, multiplier), before=bytes(blob))
        seen["after"] = real(blob, sid, det, multiplier, say)
        return seen["after"]

    convert_module._vibrato_rows_pass = spy
    try:
        convert(KNUCKLE, log=log.append, **opts)
    finally:
        convert_module._vibrato_rows_pass = real
    return (*seen["args"], seen["before"], seen["after"], log)


@needs_corpus
def test_every_play_keeps_its_notes_records_and_commands(knuckle):
    """The pass writes free command columns and moves tempos sideways; no
    note, record or other command moves."""
    sid, det, m, before, after, log = knuckle
    a, b = pr._rs_read(before), pr._rs_read(after)
    assert before != after and any("Vibrato by rows" in x for x in log)
    laid = 0
    for sub in range(len(a.tracks) // 3):
        lost, gained = [], []
        for t in range(3 * sub, 3 * sub + 3):
            x, y = _rows(a, t), _rows(b, t)
            assert len(x) == len(y)
            for r, (one, two) in enumerate(zip(x, y)):
                assert one[:2] == two[:2] and one[4] == two[4], (t, r)
                if one[2:4] == two[2:4]:
                    continue
                laid += two[2] == vw.CMD_VIBRATO
                assert one[2] == 0 or (one[2] == vw.CMD_SETTEMPO
                                       and two[2] == vw.CMD_VIBRATO), (t, r)
                if one[2]:
                    lost.append(one[3])
                if two[2] == vw.CMD_SETTEMPO:
                    gained.append(two[3])
        assert sorted(lost) == sorted(gained)
    assert laid > 4000


@needs_corpus
def test_no_loop_of_the_song_is_written_out(knuckle):
    """A lap of 1003 s and two that park on a silent pattern: its rows stay
    the ones it was keyed with."""
    from h2g.goatwriter.vibrato_row_laps import later_passes
    song = pr._rs_read(knuckle[3])
    assert later_passes(song, *knuckle[:3]) is song
    assert knuckle[0].name in vw._VW_FIRST_READING


def _rows(song, t):
    return [(*row, play.transpose) for play in vw._vw_plays(song, t)
            for row in play.rows]


@needs_corpus
def test_the_song_stays_inside_goattrackers_limits(knuckle):
    song = pr._rs_read(knuckle[4])
    assert len(song.patterns) <= 208
    assert all(len(table) <= 255 for table in song.tables)
    assert max(packed_pattern_size(pattern_rows(p))
               for p in song.patterns) <= 256
    assert all(len(pattern_rows(p)) <= 128 for p in song.patterns)
    assert all(t.index(0xFF) <= 254 for t in song.tracks)


@needs_corpus
@needs_siddump
def test_the_pitch_follows_the_players(knuckle, tmp_path):
    """Voice 0 of subtune 2, frame by frame: the travel, the cents apart and
    the turns come nearer, and no change of pitch is lost or added."""
    sid, det, m, before, after, _log = knuckle

    def freqs(path, calls):
        voices = fidelity.run_siddump(path, FRAMES // 50 + 2, SUBTUNE,
                                      calls=calls)
        return fidelity.register_timeline(voices[0].freq_events, FRAMES)

    want = freqs(KNUCKLE, 1)
    got = {}
    for tag, blob in (("was", before), ("now", after)):
        (tmp_path / tag).mkdir()
        blob, _n = fidelity.legalise_restarts(blob)
        packed = fidelity.pack_sid(blob, tmp_path / tag, multiplier=m,
                                   original=KNUCKLE)
        assert packed
        ours = freqs(packed, m)
        lag = max(range(12), key=lambda k: sum(
            a == b for a, b in zip(want, ours[k:])))
        got[tag] = _beside(want[20:FRAMES - 20], ours[20 + lag:])
    was, now = got["was"], got["now"]
    assert was["travel"] < 0.80 and now["travel"] > 0.88, got
    assert now["cents"] < 0.75 * was["cents"], got
    assert abs(now["turns"] - 1) < abs(was["turns"] - 1), got
    assert now["missed"] <= was["missed"] and now["extra"] <= was["extra"], got


def _beside(want, ours):
    pairs = list(zip(want, ours))
    a, b = [p[0] for p in pairs], [p[1] for p in pairs]

    def moves(x):
        return [0] + [q - p for p, q in zip(x, x[1:])]

    def turns(x):
        way = [d > 0 for d in moves(x) if d]
        return sum(p != q for p, q in zip(way, way[1:]))

    def alone(x, y):
        return sum(bool(d) and not any(y[max(0, k - 1):k + 2])
                   for k, d in enumerate(x))

    da, db = moves(a), moves(b)
    return {"travel": sum(map(abs, db)) / sum(map(abs, da)),
            "turns": turns(b) / turns(a),
            "cents": sum(abs(1200 * math.log2(max(1, q) / max(1, p)))
                         for p, q in pairs) / len(pairs),
            "missed": alone(da, db), "extra": alone(db, da)}


def test_commando_is_untouched():
    out = convert(ROOT / "Commando.sid", vibrato_rows=True,
                  log=lambda *_: None)
    assert out == (ROOT / "Commando.sng").read_bytes()

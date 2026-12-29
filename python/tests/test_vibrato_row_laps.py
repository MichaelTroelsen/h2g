"""A loop's later passes under `vibrato_rows` (h2g.goatwriter.vibrato_row_laps).

The player's vibrato counter runs on through a tune's loop. W_A_R_Preview's
voice 0 opens its passes at (2, down), (4, up), (0, down) and (4, down), so the
rows of the first, replayed, stood further from the second than the vibrato
they replaced. Read on the packed song's trace beside the original's.
"""
import json
import math
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

import fidelity  # noqa: E402
from h2g import convert as convert_module  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import pulse_resync as pr  # noqa: E402
from h2g.goatwriter import vibrato_row_laps as vl  # noqa: E402
from h2g.goatwriter import vibrato_rows as vw  # noqa: E402

CORPUS = pathlib.Path(
    "C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
SONG = CORPUS / "W_A_R_Preview.sid"
LAP, SECONDS = 8929, 360                # frames of a pass; two of them

needs_corpus = pytest.mark.skipif(
    not SONG.exists() or not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="corpus not on this machine or siddump not built")


# --- the pieces --------------------------------------------------------------

UP, DOWN = [((1, 0),)], [((2, 255),)]


def test_the_end_goes_to_the_pass_the_next_one_is():
    """Delta's twelfth subtune: a first pass of its own, then two in turn."""
    assert vl._vl_cut([[[((4, 0),)], UP, DOWN, UP, DOWN]], 4) == (3, 1, True)
    assert vl._vl_cut([[UP, UP]], 1) == (1, 0, True)


def test_voices_come_round_together_or_not_at_all():
    assert vl._vl_cut([[UP, DOWN, UP, DOWN, UP], [UP, UP, UP, UP, UP]], 4) \
        == (2, 0, True)
    assert vl._vl_cut([[UP, DOWN, UP], [UP, UP, DOWN]], 2)[2] is False


def test_an_end_no_pass_repeats_goes_to_the_nearest():
    passes = [[((n, 0),)] for n in (0, 9, 4, 5)]
    assert vl._vl_cut([passes], 3) == (3, 2, False)


def test_a_written_out_track_keeps_its_restart_beside_it():
    """The restart of a list longer than 255 entries is no byte."""
    track = bytes([0xF0, 1, 2, 0xFF, 1])
    song = vl._VlSong(b"", [vl._vl_track(track, 3)], [], [[], [], [], []],
                      [[], [0xBD, 0, 0, 0], [0xBD, 0, 0, 0]],
                      restarts={0: 5})
    assert song.tracks[0][:-1] == bytes([0xF0, 1, 2, 1, 2, 1, 2, 0xFF])
    plays = vw._vw_plays(song, 0)
    assert [p.pattern for p in plays] == [1, 2, 1, 2, 1, 2]
    assert [p.first for p in plays] == [False, False, False, False, True,
                                        False]


def test_a_song_the_rom_would_hide_is_not_written(monkeypatch):
    """Deep_Strike in full ended at $A35F and played at half the loudness."""
    song = pr._RsSong(b"", [bytes([0, 0xFF, 0])] * 3, [], [[], [], [], []],
                      [[0xBD, 0, 0, 0, 0xFF, 0, 0, 0]])
    assert vw._vw_data_bytes(song) == 3 * 5 + 1 + 3
    assert vw._vw_write(song, [], {}) is not None
    monkeypatch.setattr(vw, "_VW_DATA_ROOM", 18)
    assert vw._vw_write(song, [], {}) is None


def test_a_filling_pattern_measures_as_the_packer_does():
    from h2g.goatwriter.pulse import packed_pattern_size
    rows = [(0x60 + r % 24, 1 + r % 5, 4, 1 + r % 7) for r in range(200)]
    body = vw._VwBody()
    taken = [row for row in rows if body.takes(row)]
    whole = next(n for n in range(200) if packed_pattern_size(
        rows[:n + 1]) > vw.PACKED_PATTERN_LIMIT)
    assert taken[:whole] == rows[:whole] and body.rows[:whole] == rows[:whole]
    assert packed_pattern_size(body.rows) <= vw.PACKED_PATTERN_LIMIT


# --- W_A_R_Preview -----------------------------------------------------------

@pytest.fixture(scope="module")
def traces(tmp_path_factory):
    """Voice 0's pitch, frame by frame: the original's, and ours without the
    option, with the first pass replayed and with every pass its own."""
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    m = fidelity._preset_multiplier(doc, SONG.name)
    frames = SECONDS * 50

    def freqs(path, calls):
        voice = fidelity.run_siddump(path, SECONDS + 2, 0, calls=calls)[0]
        return fidelity.register_timeline(voice.freq_events, frames)

    out = {"orig": freqs(SONG, 1)}
    for tag, on, later in (("off", False, True), ("first", True, False),
                           ("laps", True, True)):
        opts = dict(fidelity._preset_opts(doc, SONG.name), vibrato_rows=on)
        was, vl.LATER_PASSES = vl.LATER_PASSES, later and vl.LATER_PASSES
        try:
            blob = convert(SONG, log=lambda *_: None, **opts)
        finally:
            vl.LATER_PASSES = was
        blob, _n = fidelity.legalise_restarts(blob)
        packed = fidelity.pack_sid(blob, tmp_path_factory.mktemp(tag),
                                   multiplier=m, original=SONG)
        assert packed
        out[tag] = freqs(packed, m)
    lag = max(range(12), key=lambda k: sum(
        abs(a - b) < 9 for a, b in zip(out["orig"], out["off"][k:LAP])))
    return {tag: (x if tag == "orig" else x[lag:]) for tag, x in out.items()}


def _near(traces, tag, a, b):
    """The share of frames within 50 cents."""
    pairs = list(zip(traces["orig"][a:b], traces[tag][a:b]))
    return sum(abs(1200 * math.log2(max(1, y) / max(1, x))) < 50
               for x, y in pairs) / len(pairs)


@needs_corpus
def test_the_second_pass_has_its_own_phase(traces):
    first, second = (20, LAP), (LAP, 2 * LAP - 20)
    assert _near(traces, "off", *second) < 0.94
    assert _near(traces, "first", *first) > 0.99
    # The first pass's rows are further off than no rows at all ...
    assert _near(traces, "first", *second) < _near(traces, "off", *second)
    # ... and rows of its own are as near as the first's.
    assert _near(traces, "laps", *first) > 0.99
    assert _near(traces, "laps", *second) > 0.99


@needs_corpus
def test_no_change_of_pitch_is_lost_or_added(traces):
    """The note's row waits where the player's voice stands (`stands`)."""
    def moves(x):
        return [bool(a - b) for a, b in zip(x[20:2 * LAP - 20], x[21:])]

    def alone(x, y):
        return sum(p and not any(y[max(0, k - 1):k + 2])
                   for k, p in enumerate(x))

    want = moves(traces["orig"])
    was, now = moves(traces["off"]), moves(traces["laps"])
    assert alone(want, now) <= alone(want, was)
    assert alone(now, want) <= alone(was, want)


@needs_corpus
def test_a_loop_that_comes_round_in_phase_is_left_alone():
    """Chain_Reaction's passes all open at (1, up)."""
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    seen = {}
    real = convert_module._vibrato_rows_pass

    def spy(blob, sid, det, multiplier, log=None):
        seen["args"] = pr._rs_read(blob), sid, det, multiplier
        return blob

    convert_module._vibrato_rows_pass = spy
    try:
        convert(CORPUS / "Chain_Reaction.sid", log=lambda *_: None,
                **dict(fidelity._preset_opts(doc, "Chain_Reaction.sid"),
                       vibrato_rows=True))
    finally:
        convert_module._vibrato_rows_pass = real
    song = seen["args"][0]
    assert vl.later_passes(*seen["args"]) is song


@needs_corpus
def test_a_vibrato_other_commands_run_on_under_turns_as_the_instruments(
        monkeypatch):
    """Lightforce's voice 0 has one free row in 32 from 378 s: the entry laid
    on it turned every other call and held the voice still for the rest."""
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    seen = {}
    real = vw._vw_fit

    def spy(song, lanes, *rest):
        seen["lanes"], got = lanes, real(song, lanes, *rest)
        seen["laid"] = got[1]
        return got

    monkeypatch.setattr(vw, "_vw_fit", spy)
    convert(CORPUS / "Lightforce.sid", log=lambda *_: None,
            **dict(fidelity._preset_opts(doc, "Lightforce.sid"),
                   vibrato_rows=True))
    assert seen["laid"]
    for (i, j), path in seen["laid"].items():
        lane = seen["lanes"][i]
        sw, a = lane.swings[j], lane.spans[j][0]
        for x, entry in path.items():
            if x - a + 1 < len(sw.rows) and x + 1 not in path:
                assert entry[0] == sw.own[x - a][0][0]
        # The swing from 378 s, laid with (0, 30) before.
        assert not (lane.track == 0 and lane.spans[j] == (5408, 5440))

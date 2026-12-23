"""The duration-gated classic vibrato held through ties and rests on looping
wavetable programs (h2g.goatwriter.vibrato_resync).

Knucklebusters' subtune 0 (the report's extra row Knucklebusters_1) runs one
swing through ties for 4000 frames. The player's own counter gives the pitch of
every frame; both sides are checked against it on traces: the original's, so
that the model is the player's, and the packed song's, so that ours follows.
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
from h2g.goatwriter import vibrato_resync as vr  # noqa: E402

CORPUS = pathlib.Path(
    "C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
KNUCKLE = CORPUS / "Knucklebusters.sid"
WINDOW = 9000
SPEED = {0xF1: 1, 0xF2: -1}

needs_corpus = pytest.mark.skipif(not KNUCKLE.exists(),
                                  reason="corpus not on this machine")
needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(), reason="siddump not built")


def test_the_option_is_off_and_per_song():
    assert inspect.signature(convert).parameters["vibrato_resync"].default \
        is False
    assert "vibrato_resync" in presets.EXCLUDED_FROM_ALWAYS


# --- the loop, played by the packed player's rules ---------------------------

def _play(rows, at, calls):
    """The pitch in steps from the note after each call: a delay row of `d` is
    current for `d + 1` calls and writes its note on the last, a command row
    takes its call (player.s mt_waveexec)."""
    out, pitch, wait = [], 0, 0
    for _ in range(calls):
        left, right = rows[at - 1]
        step = True
        if left in SPEED:
            pitch += SPEED[left]
        elif wait < left:
            wait += 1
            step = False
        else:
            wait = 0
            if right != vr.GT_WAVE_NO_NOTE:
                pitch = 0
        if step:
            at += 1
            if rows[at - 1][0] == vr.GT_WAVE_JUMP:
                at = rows[at - 1][1]
        out.append(pitch)
    return out


@pytest.mark.parametrize("byte", [0x2B, 0x22, 0x29, 0x21])
def test_the_loop_is_the_players_cycle_whatever_it_is_entered_at(byte):
    from h2g.unison_vibrato import step
    bound, m = vr._vr_bound(byte), 3
    rows, entry = vr._vr_loop(bound, m, 1, 1, 1)
    assert len(entry) == 2 * bound - 2      # every state but the two on it
    for state, at in entry.items():
        got = _play(rows, at, m * 6 * bound)[::m]       # the step's own call
        want, now = [], state
        for _ in got:
            want.append(now[0] - (bound >> 1))
            now = step(*now, bound)
        # About the note from the first pass over it, and one cycle is the
        # player's 2 * bound frames.
        assert got[bound + 1:] == want[bound + 1:]
        assert got[bound + 1:3 * bound + 1] == got[3 * bound + 1:5 * bound + 1]


@pytest.mark.parametrize("calls", [3, 9, 18, 40])
def test_a_slides_program_writes_the_note_on_the_slides_second_call(calls):
    rows = vr._vr_slide_rows(calls)
    assert rows[-1] == (vr.GT_WAVE_JUMP, 0)
    assert sum(d + 1 for d, _n in rows[:-1]) == calls + 2
    assert [n for _d, n in rows[:-1]][-1] == 0
    assert all(n == vr.GT_WAVE_NO_NOTE for _d, n in rows[:-2])
    assert all(0 <= d < 16 for d, _n in rows[:-1])


# --- patterns -----------------------------------------------------------------

ROW, END = [0xBD, 0, 0, 0], [0xFF, 0, 0, 0]


def _song(tracks, sizes):
    record = bytearray(25)
    record[9:11] = b"02"
    return pr._RsSong(b"", [bytes(t) for t in tracks], [record],
                      [[], [], [], []],
                      [([0xBD, 0, 0, p] + ROW * (n - 1) + END)
                       for p, n in enumerate(sizes)])


def _flat(song, track):
    body, _tail = vr._vr_order(song.tracks[track])
    return [tuple(song.patterns[p][r:r + 4]) for p in body
            for r in range(0, len(song.patterns[p]) - 4, 4)]


def test_a_join_plays_the_same_rows_and_moves_the_restart():
    song = _song([[0, 1, 2, 0, 1, 2, 0xFF, 2]], [90, 4, 90])
    was = _flat(song, 0)
    assert vr._vr_join(song)
    assert len(song.patterns) == 2
    assert _flat(song, 0) == was
    assert song.tracks[0] == bytes([0, 1, 0, 1, 0xFF, 1])


@pytest.mark.parametrize("track", [
    [0, 1, 0, 0, 1, 0xFF, 0],           # a leader played without its follower
    [0xD1, 0, 1, 0xFF, 0],              # a repeated leader
    [0, 1, 0xFF, 1],                    # the restart enters behind the leader
])
def test_a_pattern_is_not_joined_where_a_play_would_change(track):
    song = _song([track], [90, 4])
    assert not vr._vr_join(song) and len(song.patterns) == 2


def test_a_join_keeps_inside_the_pattern_length():
    assert not vr._vr_join(_song([[0, 1, 0xFF, 0]], [90, 60]))


# --- Knucklebusters -----------------------------------------------------------

@pytest.fixture(scope="module")
def knuckle():
    """(sid, det, multiplier, the song before the pass, after it, log, out)."""
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, KNUCKLE.name), vibrato_resync=True)
    seen, log = {}, []
    real = convert_module._vibrato_resync_pass

    def spy(blob, sid, det, multiplier, say=None):
        seen.update(args=(sid, det, multiplier), before=blob)
        seen["after"] = real(blob, sid, det, multiplier, say)
        return seen["after"]

    convert_module._vibrato_resync_pass = spy
    try:
        out = convert(KNUCKLE, log=log.append, **opts)
    finally:
        convert_module._vibrato_resync_pass = real
    return (*seen["args"], seen["before"], seen["after"], log, out)


@needs_corpus
def test_every_play_keeps_its_notes_and_records(knuckle):
    """The pass joins, copies and points; it moves no fetch in time. A tie that
    moves nothing may become the hold row it is."""
    sid, det, m, before, after, log, _out = knuckle
    a, b = pr._rs_read(before), pr._rs_read(after)
    assert before != after and any("Vibrato resync" in x for x in log)
    assert len(b.patterns) <= 208 and len(b.tables[0]) <= 255
    for t in range(len(a.tracks)):
        x, y = _rows(a, t), _rows(b, t)
        assert len(x) == len(y)
        note = None
        for (n, i, c, d), (n2, i2, c2, d2) in zip(x, y):
            if (n, i) != (n2, i2):
                assert (n2, i2, c, d) == (0xBD, 0, 3, 0) and n == note
            if 0x60 <= n <= 0xBC:
                note = n
            # What a play already carried is not overwritten; a wavetable
            # pointer is renumbered with its table.
            if c not in (0, 3) and (c != c2 or c != 8 and d != d2):
                pytest.fail(f"lane {t}: {c:X}{d:02X} -> {c2:X}{d2:02X}")


def _rows(song, track):
    body, _tail = vr._vr_order(song.tracks[track])
    out, repeat = [], 1
    for b in body:
        if 0xD0 <= b < 0xE0:
            repeat = b - 0xD0 + 1
        elif b < 0xD0:
            pat = song.patterns[b]
            rows = [tuple(pat[r:r + 4]) for r in range(0, len(pat), 4)]
            out += [r for r in rows if r[0] != 0xFF] * repeat
            repeat = 1
    return out


@needs_corpus
def test_a_pass_that_finds_no_gated_vibrato_returns_the_song(knuckle):
    sid, det, m, before, _after, _log, _out = knuckle
    assert vr.resync_vibrato(before, sid, det, 2) == before


@needs_corpus
@needs_siddump
def test_the_pitch_follows_the_players_counter(knuckle, tmp_path):
    """Semitones off the player's counter on the held swings of voices 0 and 1
    of subtune 0: the original's trace is the model's, the song's was not."""
    import math
    sid, det, m, before, after, _log, _out = knuckle
    song = pr._rs_read(before)
    lanes = vr._vr_lanes(song, sid, det, m)

    def error(trace, lag, v):
        rows, got = trace[v], []
        for s in lanes[v]:
            if not (s.byte in (0x2B, 0x22) and s.whole) or s.frames < 48:
                continue
            for k in range(24, s.frames):       # past a tie's own row
                f = s.frame + k
                if f + lag < min(len(rows), WINDOW):
                    got.append((rows[f + lag], s, k))
        return got

    def cents(trace, lag, v):
        """Against the swing's own middle, so no note table is read."""
        by = {}
        for freq, s, k in error(trace, lag, v):
            by.setdefault(id(s), []).append(
                (12 * math.log2(max(1, freq)), vr._vr_off(s.byte, s.states[k])))
        off = n = 0
        for pairs in by.values():
            mid = sum(p - q for p, q in pairs) / len(pairs)
            off += sum(abs(p - q - mid) for p, q in pairs)
            n += len(pairs)
        assert n > 2500
        return 100 * off / n

    def freqs(path, calls):
        voices = fidelity.run_siddump(path, 182, 0, calls=calls)
        return [fidelity.register_timeline(voices[v].freq_events, WINDOW)
                for v in (0, 1)]

    model = freqs(KNUCKLE, 1)
    lag = min(range(-3, 4), key=lambda x: cents(model, x, 0))
    packed = {}
    for tag, blob in (("was", before), ("now", after)):
        (tmp_path / tag).mkdir()
        got = fidelity.pack_sid(blob, tmp_path / tag, multiplier=m,
                                original=KNUCKLE)
        assert got
        packed[tag] = freqs(got, m)
    for v in (0, 1):
        assert cents(model, lag, v) < 1.0
        was, now = (min(cents(packed[t], x, v) for x in range(-4, 9))
                    for t in ("was", "now"))
        assert was > 12 and now < 5, (v, was, now)


@needs_corpus
def test_the_song_stays_inside_goattrackers_limits(knuckle):
    out = knuckle[-1]
    song = pr._rs_read(out)
    from h2g.goatwriter.pulse import packed_pattern_size, pattern_rows
    assert max(packed_pattern_size(pattern_rows(p))
               for p in song.patterns) <= 256
    assert all(len(vr._vr_order(t)[0]) <= 254 for t in song.tracks)


def test_commando_is_untouched():
    out = convert(ROOT / "Commando.sid", vibrato_resync=True,
                  log=lambda *_: None)
    assert out == (ROOT / "Commando.sng").read_bytes()

"""`pulse_phase_lap_recut`: every pass of a loop's pulse phases the table
holds, in patterns cut anew (`goatwriter.pulse_recut`).

Human_Race's triangle accumulators are never reseeded and its 9856-tick loop
does not divide by them, so every pass opens its notes on other widths. The
208 patterns held 53 of the 137 second-pass plays. Joining neighbouring
patterns makes room for three passes of the start subtune's two sweeping
voices and two of the others', in the same 208, with the same rows played.
"""
import io
import json
import pathlib
import sys
from contextlib import redirect_stdout

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import presets                                               # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import patterns                                     # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter.pulse_recut import (CutVoice,            # noqa: E402
                                        _split_passes, fold_patterns,
                                        lap_distance)
from h2g.goatwriter.pulse_dwell_ticks import _Order          # noqa: E402

HUMAN = CORPUS / "Human_Race.sid"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
KEY = "pulse_phase_lap_recut"
# Play calls (= ticks) one pass of subtune 0 takes, and our trace's lag.
PASS, LAG = 9856, 8

needs_tools = pytest.mark.skipif(
    not (pathlib.Path(fidelity.SIDDUMP).exists()
         and pathlib.Path(fidelity.GT2RELOC).exists()),
    reason="needs siddump (tools/siddump-rt) and gt2reloc")


def _build(on: bool):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, HUMAN.name)
    opts[KEY] = on
    lines: list = []
    with redirect_stdout(io.StringIO()):
        blob = bytes(convert(str(HUMAN), log=lines.append, **opts))
    return blob, lines


@pytest.fixture(scope="module")
def builds():
    return _build(False), _build(True)


def _rows(song, t: int, count: int) -> list:
    """The first `count` rows a track plays, transposed."""
    track = song.tracks[t]
    end = track.index(patterns.GT_ORDER_RESTART)
    out, shift, at = [], 0xF0, 0
    while len(out) < count:
        if at == end:
            at = track[end + 1]
        b = track[at]
        at += 1
        if b >= 0xE0:
            shift = b
            continue
        assert b < len(song.patterns), "a repeat: not written by this pass"
        body = song.patterns[b]
        for r in range(0, len(body), 4):
            if body[r] == 0xFF:
                break
            note = body[r]
            if 0x60 <= note <= 0xBC:
                note += shift - 0xF0
            out.append((note, *body[r + 1:r + 4]))
    return out[:count]


def test_a_pattern_is_folded_only_where_no_row_moves():
    row = lambda n: (0x60 + n, 1, 0, 0)                     # noqa: E731
    bodies = [(row(k),) * 4 for k in range(4)]
    plays = [(0, 0xF0), (1, 0xF0), (2, 0xF0), (0, 0xF0), (1, 0xF0),
             (3, 0xF0)]
    voice = CutVoice(plays, 3, True)

    def played(v):
        return [r for b, _ in v.plays for r in bodies[b]]

    rows, loop = played(voice), 3 * 4
    got = fold_patterns({0: voice}, bodies, 2)
    assert got is not None
    assert len({b for b, _ in got[0].plays}) == 2
    assert played(got[0]) == rows
    # The orderlist's end still comes back to the same row.
    assert sum(len(bodies[b]) for b, _ in got[0].plays[:got[0].restart]) == loop
    # A voice that may not be touched is not, and one pattern never holds two
    # sides of the restart.
    assert fold_patterns({0: voice._replace(free=False)}, bodies, 2) is None
    assert fold_patterns({0: voice}, bodies, 1) is None


def test_passes_are_compared_from_their_ends():
    assert lap_distance([9, 9, 1, 2, None], [1, 4, 7]) == 1.0
    assert lap_distance([None], [3]) == 0.0


def test_an_orderlist_that_opens_apart_is_read_as_passes():
    # Pattern 0 is played once and 1 in its place on every repeat
    # (Hunter_Patrol's voices 0 and 1): a pass is 0 2 3, and then 1 2 3.
    bodies = [[0x60 + k, 1, 0, 0] * 4 + [0xFF, 0, 0, 0] for k in range(4)]
    order = _Order([0, 2, 3, 1, 0xFF, 1], bodies, 0)
    got = _split_passes(order, 12, bodies)
    assert [b for b, _, _ in got.first] == [0, 2, 3]
    assert [(b, at) for b, _, at in got.loop] == [(1, 0), (2, 4), (3, 8)]
    assert [b for b, _, _ in got.tail] == [1] and got.rejoin == 1
    # The plain orderlist is one pass, and one of another length is none.
    plain = _split_passes(_Order([0, 2, 3, 0xFF, 0], bodies, 0), 12, bodies)
    assert plain.first == plain.loop and not plain.tail
    assert _split_passes(order, 10, bodies) is None


@needs_corpus
def test_the_rows_played_are_the_same_but_for_the_pointers(builds):
    (off, _), (on, log) = builds
    a, b = songview.parse_sng(off), songview.parse_sng(on)
    line = next(x for x in log if "Pulse lap recut" in x)
    assert "orderlist 0 holds 3 passes, its end goes to pass 2" in line
    assert "orderlist 1 holds 3 passes" in line
    assert a.tables == b.tables and a.instruments == b.instruments
    assert len(b.patterns) <= patterns.MAX_PATTERNS
    assert max(len(p) for p in b.patterns) <= 4 * 129
    pointer = patterns.CMD_SETPULSEPTR
    for t in range(len(a.tracks)):
        for old, new in zip(_rows(a, t, 12000), _rows(b, t, 12000)):
            if old != new:
                assert old[:2] == new[:2]
                assert old[2] in (0, pointer) and new[2] == pointer


@needs_corpus
@needs_tools
def test_the_second_and_third_pass_read_the_originals_widths(builds, tmp_path):
    (off, _), (on, _) = builds
    calls = 3 * PASS

    def rows(sid: pathlib.Path, count: int) -> list:
        trace = fidelity.run_siddump(sid, count // 50 + 2, 0,
                                     fidelity.SIDDUMP)
        return [list(zip(fidelity.register_timeline(v.freq_events, count),
                         fidelity.register_timeline(v.wf_events, count),
                         fidelity.register_timeline(v.pulse_events, count)))
                for v in (trace[0], trace[1])]

    want, got = rows(HUMAN, calls), []
    for name, blob in (("off", off), ("on", on)):
        sng, _ = fidelity.legalise_restarts(blob)
        work = tmp_path / name
        work.mkdir()
        packed = fidelity.pack_sid(sng, work, fidelity.GT2RELOC, 1,
                                   original=HUMAN)
        got.append([v[LAG:] for v in rows(packed, calls + LAG)])
    was, now = got
    for v in (0, 1):
        # Nothing but the pulse width differs, on any pass.
        assert [r[:2] for r in now[v]] == [r[:2] for r in was[v]]

        def off_by(side, n):
            return sum(abs(side[v][t][2] - want[v][t][2])
                       for t in range(n * PASS, (n + 1) * PASS)) / PASS

        assert off_by(now, 0) <= off_by(was, 0)
        # Our mean-rate sweeps stand up to a step beside the player's own.
        for n in (1, 2):
            assert off_by(now, n) < off_by(was, n) / 3


def test_the_option_is_per_song():
    assert KEY in presets.EXCLUDED_FROM_ALWAYS

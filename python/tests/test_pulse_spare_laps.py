"""`pulse_phase_spare_laps`: the second pass of a loop's pulse phases, written
into the pattern slots nothing else took (`goatwriter.pulse_lap`).

Human_Race's sweep accumulator lives in the record and is never reseeded, and
its 9856-tick loop does not divide by the triangle, so the second pass opens on
other widths than the first: our loop replays the first pass's pointers and
voice 0 reads the original's width on 2207 of the second pass's 9856 ticks.
The finished song has 20 free pattern slots. They carry the second pass's
pointers, and nothing the first pass plays changes.
"""
import io
import json
import pathlib
import sys
from contextlib import redirect_stdout

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import patterns                                     # noqa: E402
from h2g.convert import convert                              # noqa: E402

HUMAN = CORPUS / "Human_Race.sid"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
KEY = "pulse_phase_spare_laps"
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
    # Writes the passes out itself and leaves this one nothing to do.
    opts.pop("pulse_phase_lap_recut", None)
    lines: list = []
    with redirect_stdout(io.StringIO()):
        blob = bytes(convert(str(HUMAN), log=lines.append, **opts))
    return blob, lines


@pytest.fixture(scope="module")
def builds():
    return _build(False), _build(True)


def _order(song, t: int):
    """A track's plays up to its restart: (pattern, transpose)."""
    out, shift, times = [], 0xF0, 1
    for b in song.tracks[t]:
        if b == patterns.GT_ORDER_RESTART:
            return out
        if b >= 0xE0:
            shift = b
        elif b >= patterns.GT_REPEAT:
            times = b - patterns.GT_REPEAT + 1
        else:
            out += [(b, shift)] * times
            times = 1
    raise AssertionError("no restart")


@needs_corpus
def test_the_first_pass_and_the_tables_are_the_ones_without_it(builds):
    (off, _), (on, log) = builds
    a, b = songview.parse_sng(off), songview.parse_sng(on)
    assert any("Pulse spare laps" in line and "orderlist(s)" in line
               for line in log)
    assert a.tables == b.tables and a.instruments == b.instruments
    assert len(b.patterns) <= patterns.MAX_PATTERNS
    # Only copies are added: every pattern of the song without it stands.
    assert b.patterns[:len(a.patterns)] == a.patterns
    grown = [t for t in range(len(a.tracks)) if a.tracks[t] != b.tracks[t]]
    assert grown[:2] == [0, 1]
    for t in grown:
        first, both = _order(a, t), _order(b, t)
        assert both[:len(first)] == first
        second = both[len(first):]
        assert len(second) == len(first)
        for (p, shift), (q, other) in zip(first, second):
            assert shift == other
            old, new = a.patterns[p], b.patterns[q]
            assert len(old) == len(new)
            for r in range(0, len(old), 4):
                assert old[r:r + 2] == new[r:r + 2]
                if old[r + 2:r + 4] != new[r + 2:r + 4]:
                    assert old[r + 2] in (0, patterns.CMD_SETPULSEPTR)
                    assert new[r + 2] == patterns.CMD_SETPULSEPTR


def _rows(sid: pathlib.Path, calls: int):
    """Per voice, the (frequency, waveform, pulse) of each of `calls` calls."""
    trace = fidelity.run_siddump(sid, calls // 50 + 2, 0, fidelity.SIDDUMP)
    return [list(zip(fidelity.register_timeline(v.freq_events, calls),
                     fidelity.register_timeline(v.wf_events, calls),
                     fidelity.register_timeline(v.pulse_events, calls)))
            for v in (trace[0], trace[1])]


@needs_corpus
@needs_tools
def test_the_second_pass_reads_more_of_the_originals_widths(builds, tmp_path):
    (off, _), (on, _) = builds
    want = _rows(HUMAN, 2 * PASS)
    got = []
    for name, blob in (("off", off), ("on", on)):
        sng, _ = fidelity.legalise_restarts(blob)
        work = tmp_path / name
        work.mkdir()
        packed = fidelity.pack_sid(sng, work, fidelity.GT2RELOC, 1,
                                   original=HUMAN)
        got.append([v[LAG:] for v in _rows(packed, 2 * PASS + LAG)])
    off_rows, on_rows = got
    for v in (0, 1):
        # The first pass is register for register the one without the laps.
        assert on_rows[v][:PASS] == off_rows[v][:PASS]

        def widths(side):
            return sum(side[v][t][2] == want[v][t][2]
                       for t in range(PASS, 2 * PASS))

        # Nothing but the pulse width differs on the second pass, and more of
        # its ticks read the original's.
        assert [r[:2] for r in on_rows[v]] == [r[:2] for r in off_rows[v]]
        assert widths(on_rows) > widths(off_rows) + 900

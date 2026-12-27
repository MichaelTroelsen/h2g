"""`pulse_dwell_long` where the orderlists, not the patterns, run out
(pulse-recut-first-pass-cost-master-of-magic-hunter-patrol, base 3c62e86).

Two laps of Master_of_Magic are 178 patterns of 208, but 288 and 282 entries
of the 254 an orderlist holds. The width runs free over the lap's end, so the
second pass, from 338 s on, replayed the first one's turns up to $126 a frame
off. `pulse_dwell_ticks._join` now joins the plays of a list that is too long,
and `pulse_phase_lap_recut` names the pointers of the one swept record that
does not dwell, in the rows that wrote the second pass.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import pulse_dwell_ticks as pt  # noqa: E402
from h2g.goatwriter.pulse import PACKED_PATTERN_LIMIT  # noqa: E402
from h2g.patterns import MAX_PATTERNS  # noqa: E402
from h2g.vibrato_phase import GT_MAX_SONG_LEN  # noqa: E402
from songview import parse_sng  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
MAGIC = CORPUS / "Master_of_Magic.sid"
KEYS = ("pulse_dwell_long", "pulse_phase_lap_recut")
# Play calls a frame, and our trace's lag in frames.
CALLS, LAG = 2, 6


def _body(k: int, rows: int = 4) -> list:
    return [0x60 + k, 1, 0, 0] * rows


def test_a_list_that_is_too_long_has_its_plays_joined():
    # Voice 0 plays pattern 0 between all others, voice 1 once more.
    voices = [[_body(b) for b in (1, 0, 2, 0, 3, 0, 4, 0)], [_body(0)]]
    played = [[x for p in v for x in p] for v in voices]
    cuts = [{4}, set()]

    def holds(v, starts):
        return len(starts) <= 4

    assert pt._join([list(v) for v in voices], cuts, 9,
                    PACKED_PATTERN_LIMIT) == [list(range(8)), [0]]
    starts = pt._join(voices, cuts, 9, PACKED_PATTERN_LIMIT, holds)
    assert starts[1] == [0] and len(starts[0]) <= 4 and 4 in starts[0]
    assert [[x for p in v for x in p] for v in voices] == played
    # Room for one pattern more than is played: the shared one stands beside
    # each joined copy only as far as the table goes.
    assert len({bytes(p) for v in voices for p in v}) <= 9


def test_a_list_nothing_can_shorten_is_left_to_the_caller():
    voices = [[_body(0, 128), _body(1, 128)]]
    assert pt._join(voices, [set()], 9, PACKED_PATTERN_LIMIT,
                    lambda v, starts: False) == [[0, 1]]


def _build(on: bool):
    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, MAGIC.name)
    opts.update(dict.fromkeys(KEYS, on))
    lines: list = []
    return bytes(convert(str(MAGIC), log=lines.append, **opts)), lines


@pytest.fixture(scope="module")
def builds():
    return _build(False), _build(True)


@needs_corpus
def test_ten_minutes_are_planned_and_every_list_holds_them(builds):
    on, log = builds[1]
    assert any("planned for 600 s" in x for x in log)
    song = parse_sng(on)
    assert len(song.patterns) <= MAX_PATTERNS
    assert max(t.index(0xFF) for t in song.tracks) <= GT_MAX_SONG_LEN


@needs_corpus
def test_the_second_pass_reads_the_originals_widths(builds, tmp_path):
    for tool in (fidelity.SIDDUMP, fidelity.GT2RELOC):
        if not pathlib.Path(tool).exists():
            pytest.skip(f"{tool} not built")
    seconds = 480
    want = fidelity.run_siddump(MAGIC, seconds, 0, fidelity.SIDDUMP)
    sides = []
    for name, (blob, _) in zip(("off", "on"), builds):
        work = tmp_path / name
        work.mkdir()
        packed = fidelity.pack_sid(fidelity.legalise_restarts(blob)[0], work,
                                   fidelity.GT2RELOC, CALLS, original=MAGIC)
        got = fidelity.run_siddump(packed, seconds, 0, fidelity.SIDDUMP,
                                   calls=CALLS)
        sides.append([[fidelity.register_timeline(events, seconds * 50)
                       for events in (v.freq_events, v.wf_events,
                                      v.pulse_events)] for v in got])
    was, now = sides
    theirs = [fidelity.register_timeline(v.pulse_events, seconds * 50)
              for v in want]

    def off_by(side, v, lo, hi):
        return sum(abs(side[v][2][t + LAG] - theirs[v][t])
                   for t in range(lo, hi)) / (hi - lo)

    for v in range(3):
        # Nothing but the pulse width moves, and nothing before the lap ends.
        assert now[v][:2] == was[v][:2]
        assert now[v][2][:17000] == was[v][2][:17000]
    # 360 to 440 s, on the grid the lag is read on (see 0-340 s).
    assert off_by(now, 0, 18000, 22000) < 1 < 50 < off_by(was, 0, 18000, 22000)
    assert off_by(now, 2, 18000, 22000) < 8 < 50 < off_by(was, 2, 18000, 22000)

"""`goatwriter.pulse_dwell_said` and `pulse_dwell_laps.fill_laps`: Mozart's
later laps play patterns priced against each other by the distance to the
original's width register.

The ten minutes want 427 patterns of the 208 there are, and hardly any two of
them are the same but for a transpose or a width. Under one exchange of a
stretch at a time the three voices stood 9479936 off, summed over the ticks
past the third minute.
"""
import json
import pathlib
import sys
from types import SimpleNamespace as Row

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g.goatwriter import pulse_dwell as pd                 # noqa: E402
from h2g.goatwriter import pulse_dwell_laps as laps          # noqa: E402
from h2g.goatwriter.pulse_dwell_said import say_lap          # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
EXCHANGED = 9479936
STEP = 0x40
UP, DOWN = pd.Loop(STEP, 1, 0), pd.Loop(STEP, -1, 0)


def _rows(widths, free=True):
    """A note on the first tick and a step on every other."""
    return [Row(loop=UP, moves=k > 0, note=k == 0, free=free, num=1, width=w)
            for k, w in enumerate(widths)]


def _ways(*widths):
    """Both loops at any tick, and `widths` to set on the upward one."""
    return lambda x: ((pd.Entry(UP, 0, 0, None),
                       tuple(pd.Entry(UP, 0, 0, w) for w in widths)),
                      (pd.Entry(DOWN, 0, 0, None), ()))


def test_a_lap_is_said_from_no_width_at_all():
    widths = [0x900, 0x940, 0x980, 0x940, 0x900]
    got = say_lap(_rows(widths), _ways(0x900, 0xA00), {}, 0x800, 0xE00)
    assert got.cost == 0
    # The width where the record comes on, one turn, and nothing else.
    assert got.entries == [pd.Entry(UP, 0, 0, 0x900), None, None,
                           pd.Entry(DOWN, 0, 0, None), None]


def test_a_width_the_table_has_not_is_the_nearest_and_stays_in_range():
    widths = [0x900, 0x940, 0x980, 0x940, 0x900]
    got = say_lap(_rows(widths), _ways(0x920, 0xA00), {}, 0x800, 0xE00)
    assert got.entries[0].width == 0x920 and got.cost == 5 * 0x20
    # A way out of the voice's own range is none.
    got = say_lap(_rows([0xDC0, 0xE00, 0xDC0]), _ways(0xE00), {}, 0x800, 0xE00)
    assert got.entries[1] == pd.Entry(DOWN, 0, 0, None)


def test_a_row_whose_command_is_taken_names_nothing():
    rows = _rows([0x900, 0x940, 0x980], free=False)
    got = say_lap(rows, _ways(0x900), {}, 0x800, 0xE00)
    assert got.entries == [None] * 3 and got.cost == 3 * (0x600 // 3)


def _voice(count=3):
    """Laps of one four-tick pattern, the second lap's turn elsewhere."""
    turns = [0, 2, 0][:count]
    ticks, song, plain, width = [], [], [], 0x800
    for lap, at in enumerate(turns):
        for k in range(4):
            sign = (1 if k >= at else -1) if at else 1
            named = sign if k in (0, at) else None
            width = 0xA00 if k == 0 else width + sign * STEP
            ticks.append(laps.Tick(named, STEP if k else 0,
                                   0xA00 if k == 0 else None, width))
            song.append(bytes([k, 0, 9 if named else 0, (named or 0) % 3]))
            plain.append((k, 0))
    return laps.LapVoice(0, [0, 4], count, ticks, song, plain, 1, 4)


def test_a_pattern_is_bought_where_it_takes_more_away_than_it_costs():
    voice = _voice()
    first = frozenset(voice.own[:1])
    off = voice.parse(first).cost
    assert voice.first == 1 and off > 0
    assert laps.price_laps(voice, off - 1) == {voice.own[1]}
    assert laps.price_laps(voice, off + 1) == frozenset()
    assert laps.fill_laps([voice], 0) is None            # not the window's own
    assert laps.fill_laps([voice], 1) == ([off], [[voice.own[0]] * 3])
    assert laps.fill_laps([voice], 2) == ([0], [voice.own])


@pytest.fixture(scope="module")
def mozart():
    """(the voices, the room, what `fill_laps` gave, the orderlists laid)."""
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    seen = {}
    real, lay = pd.fill_laps, convert_module.lay_dwelling_loops

    def fill(voices, room):
        seen["voices"], seen["room"] = voices, room
        seen["got"] = real(voices, room)
        return seen["got"]

    def spy(sid, det, used, mult, plan, sims, tracks, patterns, *a):
        got = lay(sid, det, used, mult, plan, sims, tracks, patterns, *a)
        seen["song"] = [[bytes(patterns[b])[:-4] for b in t[:t.index(0xFF)]]
                        for t in tracks]
        return got
    pd.fill_laps, convert_module.lay_dwelling_loops = fill, spy
    try:
        convert_module.convert(str(CORPUS / "Mozart.sid"), log=lambda m: None,
                               **fidelity._preset_opts(doc, "Mozart.sid"))
    finally:
        pd.fill_laps, convert_module.lay_dwelling_loops = real, lay
    return seen


@needs_corpus
def test_mozarts_copies_are_shared_by_what_each_costs(mozart):
    far, plays = mozart["got"]
    assert mozart["song"] == plays
    assert sum(far) < 0.87 * EXCHANGED
    stored = {p for voice in plays for p in voice}
    assert len(stored) <= mozart["room"] == 208
    wanted = {p for v in mozart["voices"] for p in v.own}
    assert len(wanted) > 2 * mozart["room"]
    for v, voice in zip(mozart["voices"], plays):
        # The first three minutes are the original's, tick by tick.
        assert v.places[v.first][0] >= 6000
        assert voice[:v.first] == v.own[:v.first]


@needs_corpus
def test_a_pattern_with_a_width_of_its_own_is_worth_more(mozart):
    """Some of the laps are played said over, and without those the same
    search leaves the voices further off."""
    far, plays = mozart["got"]
    assert any(voice[n] == p and p != v.own[n]
               for v, voice in zip(mozart["voices"], plays)
               for n, p in v.said.items())
    said = [v.said for v in mozart["voices"]]
    held = [v.serves for v in mozart["voices"]]
    try:
        for v in mozart["voices"]:
            over, v.said = set(v.said.values()) - set(v.own), {}
            v.serves = [{p: w for p, w in pool.items() if p not in over}
                        for pool in v.serves]
        without, _ = laps.fill_laps(mozart["voices"], mozart["room"])
    finally:
        for v, s, h in zip(mozart["voices"], said, held):
            v.said, v.serves = s, h
    assert sum(far) < sum(without)

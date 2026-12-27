"""`goatwriter.pulse_dwell_laps`: past the window `pulse_dwell` plays a lap
pattern by pattern, the width carried from one to the next.

Mozart's blocks -- what lies between two rows every lap sets a width on, up to
twenty-seven patterns -- stood $113, $140 and $B9 a tick off the original's width
from the third minute to the tenth, and minutes 3-10 of the 600 s run scored
.9384 against .9618 before them. The replay with the original's pulse
registers put in scores minutes 3-10 as high as the first three, so all of
that fall is this distance.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g.goatwriter import pulse_dwell as pd                 # noqa: E402
from h2g.goatwriter import pulse_dwell_laps as laps          # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
STEP = 0x40


def _voice(widths, turns, count, window=4, width=0x800):
    """`count` laps of two four-tick patterns of the same rows. `turns` is per
    pattern the tick of it that names a loop and the way it goes; `widths` is
    the original's."""
    ticks, song = [], []
    for n, (at, sign) in enumerate(turns):
        for k in range(4):
            named = sign if k == at else None
            t = 4 * n + k
            ticks.append(laps.Tick(named, STEP, width if t == 0 else None,
                                   widths[t]))
            song.append(bytes([k, 0, 9 if named or t == 0 else 0,
                               4 * (t == 0) + (named or 0) % 3]))
    plain = [(k % 4, 0) for k in range(len(ticks))]
    return laps.LapVoice(0, [0, 4, 8], count, ticks, song, plain, 1, window)


def _run(turns, width=0x800):
    out, sign = [], 1
    for n, (at, way) in enumerate(turns):
        for k in range(4):
            sign = way if k == at else sign
            width = width if not out else width + sign * STEP
            out.append(width)
    return out


TURNS = [(0, 1), (0, -1), (0, -1), (0, -1), (0, 1), (0, -1)]


def test_the_width_is_carried_from_pattern_to_pattern():
    """Up, down | down, down | up, down: the first sets the width, and one
    more up and the window's down say the other two laps, whichever they were
    written for."""
    voice = _voice(_run(TURNS), TURNS, 3, window=8)
    got = voice.parse(frozenset(voice.own[:2]))
    # All that goes up is the pattern that sets the width.
    assert voice.first == 2 and got.cost > 0
    exact = voice.parse(frozenset(voice.own))
    assert exact.cost == 0
    assert exact.plays == voice.own[2:]
    assert len(set(voice.own[1:4] + voice.own[5:])) == 1
    assert voice.parse(frozenset(voice.own[3:])).cost == 0


def test_a_pattern_is_spent_where_it_brings_the_width_nearest():
    voice = _voice(_run(TURNS), TURNS, 3, window=8)
    stored = frozenset(voice.own[:2])
    assert laps.carry_laps([voice], stored, 1) is None     # not even those
    (tight,), _ = laps.carry_laps([voice], stored, 2)
    (free,), (plays,) = laps.carry_laps([voice], stored, 3)
    assert tight == voice.parse(stored).cost
    assert free == 0 < tight and plays == voice.own
    assert len(set(plays)) == 3


def test_a_width_the_voice_never_has_is_not_carried_on():
    widths = _run(TURNS)
    voice = _voice(widths, TURNS, 3, window=8)
    far, after = voice._play(2, voice.own[4], (max(widths), 1))
    assert after == (max(widths) + 4 * STEP, 1)
    assert far >= 4 * laps.OUTSIDE


@needs_corpus
def test_mozarts_later_laps_stand_nearer_the_original(monkeypatch):
    """The summed distance is under the blocks' by a twentieth and more, in
    the same patterns, with the first three minutes' orderlists untouched and
    no width the voice never has."""
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Mozart.sid")
    opts["pulse_dwell"] = True
    seen = {}
    real, choose = pd.carry_laps, pd._choose_blocks
    blocks = []

    def pick(b, *a):
        got = choose(b, *a)
        if got:
            blocks.append((sum(x.off(y) for x, y in zip(b, got)), b, got))
        return got

    def carry(voices, held, room):
        seen["got"] = real(voices, held, room)
        seen["voices"], seen["room"] = voices, room
        return seen["got"]
    monkeypatch.setattr(pd, "_choose_blocks", pick)
    monkeypatch.setattr(pd, "carry_laps", carry)
    laid = {}
    lay = convert_module.lay_dwelling_loops

    def spy(sid, det, used, mult, plan, sims, tracks, patterns, *a):
        got = lay(sid, det, used, mult, plan, sims, tracks, patterns, *a)
        laid["song"] = [[bytes(patterns[b])[:-4] for b in t[:t.index(0xFF)]]
                        for t in tracks]
        return got
    monkeypatch.setattr(convert_module, "lay_dwelling_loops", spy)
    convert_module.convert(str(CORPUS / "Mozart.sid"), log=lambda m: None,
                           **opts)
    far, plays = seen["got"]
    assert laid["song"] == plays                # what was chosen is played
    was = min(blocks, key=lambda b: b[0])[0]
    assert sum(far) < 0.95 * was
    assert len({p for voice in plays for p in voice}) <= seen["room"]
    for v, voice in zip(seen["voices"], plays):
        assert v.first * 128 >= 6000 and voice[:v.first] == v.own[:v.first]
        # Played through, tick by tick: the distance, and the voice's range.
        width = v.start
        total = 0
        for n in range(v.first, len(voice)):
            off, width = v._play(n, voice[n], width)
            assert off < laps.OUTSIDE
            total += off
        assert total == far[v.ti]

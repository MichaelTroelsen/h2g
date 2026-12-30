"""`$83 b d`, the digi dialect's delayed vibrato, as wavetable classes of its
own (`vibrato_phase.delayed_start`, `delayed_rows`).

Pygmies_Revenge's `$83` puts vibrato byte `b` on the event it stands before
after `d + 1` flat frames (`$1681,X` / the `$1684,X` countdown, `$1229-$123C`):
21 events a lap, all of voice 0. Our note took its instrument's vibrato
instead, swinging through the flat part and by the wrong depth after it.
C:/t/pygmies-revenge-pitch-changes-by-record, historical.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _offsets(bound, counter, life):
    """The player's triangle, 0..bound..0, `counter` of its cycle on frame 1."""
    cycle = list(range(bound)) + list(range(bound, 0, -1))
    return {j: cycle[(counter + j - 1) % (2 * bound)] - (bound >> 1)
            for j in range(1, life)}


@pytest.mark.parametrize("bound,shift", [(4, 1), (4, 2), (6, 2), (6, 3), (7, 3)])
def test_the_loop_steps_as_the_player_from_the_call_it_starts_on(bound, shift):
    found = 0
    for counter in range(2 * bound):
        offs = _offsets(bound, counter, 128)
        note = dict(offsets=offs, bound=bound, shift=shift, first=20, life=128)
        got = vp.delayed_start(note)
        if got is None:
            continue
        found += 1
        t, x = got
        assert 20 <= t < 20 + 2 * bound and offs[t - 1] == x
        at = x
        for j, step in enumerate(vp.gt_directions(
                bound - vp.VIBRATO_CMP_BIAS, 128 - t)):
            at += step
            assert at == offs[t + j]
    assert found >= 2 * bound - 1


def test_the_chain_takes_the_calls_up_to_the_swing():
    kept = {0: (0x41, 0), 1: (0x21, 0x80), 5: (0x41, 0x80)}
    for start in range(20, 60):
        for x in (0, 1):
            rows = vp.delayed_rows(kept, start, x, 3)
            calls = [r[0] + 1 if r[0] <= vp.GT_WAVE_LAST_DELAY else 1
                     for r in rows]
            assert 3 + sum(calls) == start
            wave = [i for i, r in enumerate(rows) if r[0] == 0x41]
            assert 3 + sum(calls[:wave[0]]) == 5    # the record's own frame
            assert (rows[-1][0] == vp._SYM_UP) == bool(x)


@needs_corpus
def test_the_events_are_classes_and_the_flag_restores_the_bytes(monkeypatch):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Pygmies_Revenge.sid")
    opts["pitch_seq_laps"] = True
    calls = []
    real = vp.delayed_rows
    monkeypatch.setattr(vp, "delayed_rows",
                        lambda *a: calls.append(a) or real(*a))

    def run():
        calls.clear()
        out = bytes(convert_module.convert(str(CORPUS / "Pygmies_Revenge.sid"),
                                           log=lambda *_: None, **opts))
        return out, {a[1] for a in calls}

    on, starts = run()
    # `d + 2` at the least, `d` the smallest delay a note is long enough for.
    assert len(starts) >= 10 and min(starts) >= 0x0C + 2
    monkeypatch.setattr(vp, "DELAYED", False)
    off, none = run()
    assert not none and off != on

"""`-t` is a floor for a never-ending original too: the window widens to one
pass of its own loop (`fidelity.loop_window`), capped at 540 s.

Bangkok_Knights is the file that forced it: a 383.6 s pass, 78 vibrating notes
at 271-314 s, so at `-t 180` they score nothing. The pass is read off the
probe's own trace -- never a constant -- so these tests build traces with a
known loop and ask for it back.
"""
import pathlib
import random

import pytest

import fidelity
from corpus import CORPUS, needs_corpus


class _V:
    def __init__(self, pairs):
        self.attack_frames = [f for f, _ in pairs]
        self.attacks = [n for _, n in pairs]


NOTES = ["C-3", "D-3", "E-3", "G-3", "A-3", "C-4", "D#3", "F-3"]


def _looping(period_s: float, probe_s: int = 1800, intro_s: float = 0.0,
             jitter: bool = False, voices: int = 3, seed: int = 1):
    """A trace whose every voice plays a fixed random phrase of `period_s`
    seconds on a loop, after an intro of `intro_s` seconds that is not part of
    it. `jitter` lands every repeat one frame late on alternate passes, as
    Bangkok_Knights' 19177.5-frame period does."""
    rnd = random.Random(seed)
    horizon = probe_s * 50
    P = int(period_s * 50)
    out = []
    for v in range(voices):
        phrase = sorted({rnd.randrange(P) for _ in range(P // 12)})
        notes = {f: rnd.choice(NOTES) for f in phrase}
        intro = sorted({rnd.randrange(int(intro_s * 50)) for _ in range(40)}) \
            if intro_s else []
        pairs = [(f, rnd.choice(NOTES)) for f in intro]
        base = int(intro_s * 50)
        k = 0
        while base + k * P < horizon:
            shift = 1 if (jitter and k % 2) else 0
            pairs += [(base + k * P + f + shift, notes[f]) for f in phrase
                      if base + k * P + f + shift < horizon]
            k += 1
        out.append(_V(sorted(pairs)))
    return out


def test_the_window_is_one_pass_of_the_loop_plus_the_release_margin():
    got = fidelity.loop_window(_looping(300), 1800, 180)
    assert got is not None
    assert got["extent"] == pytest.approx(300, abs=0.1)
    # `original_ended`'s +2 s margin past the pass (a period read to +-1 frame)
    assert got["window"] in (301, 302)
    assert got["capped"] is False


def test_a_one_frame_jitter_between_passes_still_reads_the_loop():
    got = fidelity.loop_window(_looping(300, jitter=True), 1800, 180)
    assert got is not None and got["window"] in (301, 302)


def test_an_intro_that_is_not_part_of_the_loop_is_included_in_the_pass():
    """Intro + one loop is the first pass: every position played once."""
    got = fidelity.loop_window(_looping(200, intro_s=60), 1800, 180)
    assert got is not None
    assert got["extent"] == pytest.approx(260, abs=0.5)
    assert 260 < got["window"] <= 262


def test_the_floor_holds_for_a_pass_shorter_than_t():
    got = fidelity.loop_window(_looping(60), 1800, 180)
    assert got is not None
    assert got["extent"] == pytest.approx(60, abs=0.1)
    assert got["window"] == 180, "-t is a floor: never shortened"


def test_the_cap_binds_and_says_so():
    got = fidelity.loop_window(_looping(700), 1800, 180)
    assert got is not None
    assert got["extent"] == pytest.approx(700, abs=0.1)
    assert got["window"] == fidelity.LOOP_WINDOW_CAP == 540
    assert got["capped"] is True


def test_a_tune_that_does_not_repeat_is_unread_not_guessed():
    rnd = random.Random(7)
    frames = sorted(rnd.sample(range(1800 * 50), 5000))
    noise = [_V([(f, rnd.choice(NOTES)) for f in frames]), _V([]), _V([])]
    assert fidelity.loop_window(noise, 1800, 180) is None


def test_the_slowest_voice_decides():
    """Each voice's orderlist runs once in its own time; the pass is the
    longest one."""
    a = _looping(120, voices=1, seed=2)[0]
    b = _looping(330, voices=1, seed=3)[0]
    got = fidelity.loop_window([a, b, _V([])], 1800, 180)
    assert got is not None and got["extent"] == pytest.approx(330, abs=0.1)


def test_measure_widens_only_on_the_never_ends_branch_and_honours_the_flag():
    """The seam: `_measure` reaches `loop_window` inside the `length_never_ends`
    branch, hands the widened window to the local `seconds` every later trace
    reads, records `window_looped_to`, widens only under `--loop-window`, and the
    coverage branch reads the pass rather than the probe bound."""
    src = pathlib.Path(fidelity.__file__).read_text(encoding="utf-8")
    call = src.index("loop_window(a_long, long_seconds, seconds)")
    never = src.index('row["length_never_ends"] = True')
    ends = src.index('row.update(length_compare(\n                    a_long')
    assert never < call < ends, "loop_window left the never-ends branch"
    region = src[call - 200:call + 900]
    assert 'if getattr(args, "loop_window", False):' in region
    assert 'row["window_looped_to"] = lw["window"]' in region
    assert "seconds = lw[\"window\"]" in region
    assert 'row["window_seconds"] = seconds' in src[call:call + 4000]
    assert 'elif row.get("loop_extent_seconds"):' in src


def test_the_loop_window_is_opt_in():
    # User, 2026-11-30: land it OFF by default, so a default refresh keeps
    # every never-ending row at -t and FIDELITY.md stays comparable.
    src = pathlib.Path(fidelity.__file__).read_text(encoding="utf-8")
    assert '"--loop-window"' in src and '"--no-loop-window"' not in src
    import argparse
    real = argparse.ArgumentParser.parse_args
    got = {}

    def grab(self, args=None, namespace=None):
        got["p"] = self
        raise SystemExit(0)
    argparse.ArgumentParser.parse_args = grab
    try:
        with pytest.raises(SystemExit):
            fidelity.main(["x"])
    finally:
        argparse.ArgumentParser.parse_args = real
    assert real(got["p"], ["x"]).loop_window is False
    assert real(got["p"], ["x", "--loop-window"]).loop_window is True


@needs_corpus
@pytest.mark.skipif(not pathlib.Path(fidelity.SIDDUMP).exists(),
                    reason="siddump not built")
def test_bangkok_knights_window_reaches_its_late_vibrato():
    """383.6 s pass; the 78 vibrating notes end at 313.7 s, so the window must
    contain them and stop short of the cap."""
    sid = CORPUS / "Bangkok_Knights.sid"
    tr = fidelity.run_siddump(sid, 1800, 0, fidelity.SIDDUMP)
    got = fidelity.loop_window(tr, 1800, 180)
    assert got is not None
    assert 380 < got["extent"] < 387
    assert 314 < got["window"] <= 540 and got["capped"] is False

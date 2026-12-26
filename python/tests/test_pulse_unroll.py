"""`pulse_phase_passes`: the triangle engine's pulse phase for every pass of a loop.

The original's sweep is one accumulator per record that steps only while the
record sounds. 5_Title_Tunes' lead voices sweep 1024 frames of a 3072-frame
pass against a 96-frame triangle, so each pass leaves the next 64 frames
further round and the phases come back every third pass; the bass sweeps on
its own longer cycle. `_anchor_first_pass` plans the first pass's phases and
plays them for ever, so from the second pass (61 s) the pulse registers
disagree on 2-9% of frames at every sweep (aud .9516, the gap to a register
replay floor of .9767 sitting at 102-121 s, 165-171 s and 174-179 s).
`_unroll_passes` writes the orderlist out as many laps as the phases need
and gives each its own `CMD_SETPULSEPTR`s.

Per song and off by default: 5_Title_Tunes ships it (aud .9516 -> .9750).
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import presets                                               # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_mod                       # noqa: E402
from h2g import patterns                                     # noqa: E402

TITLE = CORPUS / "5_Title_Tunes.sid"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
RESTART = patterns.GT_ORDER_RESTART
REACH = (patterns.PULSE_PHASE_WINDOW_SECONDS
         * patterns.PULSE_PHASE_FRAMES_PER_SECOND)


def _pass(width: int, rows=(0, 2)) -> dict:
    """One pass's plan: two positions, a note on each of two rows."""
    return {pos: {r: (5, (width + 64 * pos + 32 * r, 1)) for r in rows}
            for pos in (0, 1)}


def _run(per_pass, ends, track=None, restart=0):
    track = [0, 1, RESTART, restart] if track is None else track
    tracks = [list(track), [0, RESTART, 0], [0, RESTART, 0]]
    phases: dict = {}
    writes: list = []
    ok = patterns._unroll_passes(0, 0, tracks, per_pass, restart, ends,
                                 phases, writes, None)
    return ok, tracks[0], phases, writes


def test_a_period_of_three_writes_three_laps_and_closes_the_loop():
    widths = [0x900, 0xA00, 0xB00]
    per_pass = [_pass(widths[k % 3]) for k in range(9)]
    ok, track, phases, writes = _run(per_pass, [3072 * (k + 1) for k in range(9)])
    assert ok
    # pass 0 and its two copies, then the restart byte pointing at the start
    assert track == [0, 1, 0, 1, 0, 1, RESTART, 0]
    assert sorted({pos for (_, pos, _) in writes}) == [0, 1, 2, 3, 4, 5]
    # each lap's own phase, not the first pass's three times over
    lap_phases = [writes[2 * k][2][0][1][0] for k in range(3)]
    assert lap_phases == widths
    assert phases[5] == {ph for (_, _, rows) in writes
                         for (_, ph) in rows.values()}


def test_phases_that_already_agree_stay_anchored():
    per_pass = [_pass(0x900) for _ in range(9)]
    ok, track, _, writes = _run(per_pass, [3072 * (k + 1) for k in range(9)])
    assert not ok
    assert track == [0, 1, RESTART, 0] and writes == []


def test_no_period_still_covers_the_window_and_returns_to_the_first_pass():
    # Every pass opens elsewhere, so no period shows: the passes the window
    # reaches (3072-frame passes: 3) get their own phases.
    per_pass = [_pass(0x900 + 32 * k * k) for k in range(9)]
    ok, track, _, writes = _run(per_pass, [3072 * (k + 1) for k in range(9)])
    assert ok
    assert track == [0, 1, 0, 1, 0, 1, RESTART, 0]
    assert sorted({pos for (_, pos, _) in writes}) == [0, 1, 2, 3, 4, 5]


def test_no_period_and_a_window_the_probe_cannot_reach_declines():
    per_pass = [_pass(0x900 + 32 * k * k) for k in range(9)]
    ok, track, _, writes = _run(per_pass, [int(REACH / 100) * (k + 1)
                                           for k in range(9)])
    assert not ok
    assert track == [0, 1, RESTART, 0] and writes == []


def test_an_orderlist_the_laps_would_overflow_declines():
    body = list(range(0, 90))
    track = body + [RESTART, 0]
    per_pass = [{pos: {0: (5, (0x900 + 32 * k, 1))} for pos in range(90)}
                for k in range(9)]
    ok, out, _, writes = _run(per_pass, [3072 * (k + 1) for k in range(9)],
                              track=track)
    assert not ok and out == track and writes == []


def test_the_counter0_flag_is_part_of_the_pass_signature():
    plain = _pass(0x900)
    flagged = {pos: {r: (num, patterns.Counter0Phase(ph[0], ph[1], True))
                     for r, (num, ph) in rows.items()}
               for pos, rows in plain.items()}
    assert plain == flagged                       # the tuple subclass hides it
    assert (patterns._pass_signature(plain, 0)
            != patterns._pass_signature(flagged, 0))


def _doc() -> dict:
    return json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))


def _title(**kw):
    """(bytes, voice orderlist lengths, and writes) of one conversion, read
    from the walk's own return."""
    seen = {}
    real = convert_mod.collect_pulse_phases

    def spy(new_patterns, tracks, *a, **k):
        plan = real(new_patterns, tracks, *a, **k)
        # The first walk is the start player's; the compilation's further
        # players are converted on their own afterwards.
        if "plan" not in seen:
            seen["lens"] = [len(t) for t in tracks[:3]]
            seen["plan"] = plan
        return plan
    convert_mod.collect_pulse_phases = spy
    try:
        opts = fidelity._preset_opts(_doc(), TITLE.name)
        # v0.5.709: the preset now ships the key; these tests are about the
        # option's own default, so take it out before applying `kw`.
        opts.pop("pulse_phase_passes", None)
        # pulse_carry_stair (five-title-tunes-later-loop-passes) replaces the plan of entries this test pins.
        opts.pop("pulse_carry_stair", None)
        blob = convert_mod.convert(str(TITLE), log=lambda m: None,
                                   **{**opts, **kw})
    finally:
        convert_mod.collect_pulse_phases = real
    return blob, seen


@needs_corpus
def test_off_anchors_the_first_pass_and_changes_no_byte():
    default, seen = _title()
    explicit, _ = _title(pulse_phase_passes=False)
    assert default == explicit
    assert all(pos < 22 for (ti, pos, _) in seen["plan"][1] if ti < 3)


@needs_corpus
def test_on_writes_each_voice_three_laps_with_phases_of_their_own():
    off, seen_off = _title()
    on, seen_on = _title(pulse_phase_passes=True)
    assert on != off
    assert all(b > a for a, b in zip(seen_off["lens"], seen_on["lens"]))
    # voice 0's phases come round every third pass: three laps of the
    # 14-entry body, no two of them writing the same phases
    assert seen_on["lens"][0] == 14 * 3 + 2
    by_pos: dict = {}
    for (ti, pos, rows) in seen_on["plan"][1]:
        if ti == 0:
            by_pos[pos] = tuple(sorted(rows.items()))
    laps = [[by_pos[p] for p in sorted(by_pos) if lo <= p < lo + 14]
            for lo in (0, 14, 28)]
    assert all(laps) and len({tuple(l) for l in laps}) == 3


def test_the_option_is_per_song_never_a_default():
    assert "pulse_phase_passes" in presets.EXCLUDED_FROM_ALWAYS
    assert "pulse_phase_passes" not in _doc()["always"]

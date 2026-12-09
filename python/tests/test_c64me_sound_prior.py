"""`sound.align` is handed the startup lag in SECONDS; for a CIA-timed original that is
rows / 59.996 Hz, not rows * 0.02.

Commodore_64_Music_Examples (traced s1, speed bit set, 8 rows of startup lag) rendered
original and ours 134.5 ms apart (first |x| > .05 at 29.5 ms against 163.9 ms), while the
prior `0.02 * 8` said 160 ms: ours was scored 25.5 ms (9 hops) out of line, aud .9189
against .9678 at the lag its own call rate gives. Human_Race (8 rows) and Confuzion (6 rows)
are the same shape; no other single-speed corpus file moves.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import call_rate as C                                        # noqa: E402
import fidelity as F                                         # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402

HOP_S = 128 / 44100          # sound.HOP at the renderer's 44.1 kHz


def hops(seconds: float) -> int:
    return int(round(seconds / HOP_S))


def test_cia_timed_row_lags_by_its_own_call_period():
    row = {"startup_lag": 8, "orig_call_hz": 59.996}
    assert hops(F.sound_prior_s(row)) == 46          # not the 55 that 0.02 * 8 reads
    assert abs(F.sound_prior_s(row) - 8 * 16422 / C.PAL_CLOCK) < 1e-4


def test_vbi_row_keeps_its_hop():
    # 19656 cycles a call: 8 rows = 159.6 ms = 55 hops, as 0.02 * 8 gave
    row = {"startup_lag": 8, "orig_call_hz": 50.125}
    assert hops(F.sound_prior_s(row)) == 55
    row = {"startup_lag": 6, "orig_call_hz": 50.125}
    assert hops(F.sound_prior_s(row)) == hops(0.02 * 6) == 41


def test_unread_rate_falls_back_to_the_frame_constant():
    assert F.sound_prior_s({"startup_lag": 8}) == 0.02 * 8
    assert F.sound_prior_s({"startup_lag": 8, "call_rate": None}) == 0.02 * 8
    assert F.sound_prior_s({}) == 0.0


@needs_corpus
def test_the_corpus_header_gives_commodore_64_music_examples_its_59_996_hz():
    sid = CORPUS / "Commodore_64_Music_Examples.sid"
    per = C.original_call_period(sid, 1)
    assert per == 16422
    hz = round(C.PAL_CLOCK / per, 3)
    assert hz == 59.996
    assert hops(F.sound_prior_s({"startup_lag": 8, "orig_call_hz": hz})) == 46

#!/usr/bin/env python3
"""The rendered-audio measure: does our conversion SOUND like the original?

Every other column of FIDELITY.md reads SID registers through siddump. This
reads the WAV `sidplayfp` renders from each side, so it sees what those
cannot: timbre, filter movement, envelope shape and the volume nibble.

NAMING NOTE: this module's names (`sound_frames`, `sound_lag_ms`,
`sound_cache`, `sound_failed`, `aud`, `loud`) share only the plain `sound_`
prefix with fidelity.py's `sound_note_runs` / `sound_runs` /
`sound_run_agreement` / `sound_run_delta` / `sound_run_instruments` /
`sound_run_matched` -- that family is a register-based note-length reduction
feeding the `hold` column and is unrelated to the rendered audio here. See
the note above `sound_note_runs` in fidelity.py.

Two numbers, deliberately separated:

* `aud`  -- timbre. Log-mel spectrogram per side (64 bands, 20 Hz-8 kHz,
  2048-point FFT, 128-sample hop, ~345 frames/s), each frame peak-normalised
  so level cancels, then a per-frame L1 distance in dB over SPEC_RANGE_DB,
  averaged over the frames either side sounds. 1.0 is identical.
* `loud` -- level. Per-frame RMS in dB; `loud` is the envelope agreement over
  LOUD_RANGE_DB and `loud_ratio` the overall level of ours over the original's
  (1.0 is the same level). The first instrument in this repo that reads the
  master-volume nibble.

Shared silence carries no weight (`_graded_agreement`'s rule): a rest both
sides keep is not agreement. A frame silent on one side only scores 0 --
unless the other side is no louder than ONE_SIDED_SILENCE_DB there, which is
the packed player's idle floor against the original's digital zero, and is
silence on both sides.

**Alignment is estimated from the traces or the loudness envelope, never
fitted to the score.** A multispeed pair's lag is read off both sides' per-call
traces (`traced_lag_s`). Elsewhere `align` cross-correlates the two RMS
envelopes inside a bounded window around a prior (the packed player's startup lag, when the caller has
it) and returns the lag that maximises envelope correlation -- not the lag
that maximises `aud`, which could only ever raise it.

Blind spots, stated so nobody reads a number here as a listening test: it
does not know which side is WRONG; it cannot see a right note at the wrong
time beyond the alignment window (`drift` and `len` do); and a change that
removes events can raise it, the same trap as `wave` (section 7.eee), so it
is read beside both sides' attack counts.

**A stopped packed player is not silence to this instrument, and `aud`
scores its idle floor as music.** Measured at v0.5.488 on the calibration's
own renders (`build/audio/ours.f6930e8afa4c.s0.t60.wav`, the v0.5.401
Las_Vegas_Video_Poker build, against `orig.31c0315e706a`): the tune's music
ends around 25 s, and from there to 60 s the render sits at a flat
-52.4 dB RMS (min -52.8, max -52.0), 78% of it DC offset (0.00187 of an
RMS 0.00241, 149 distinct sample values) -- the SID's resting output under
a gated-off player that never zeroes the volume nibble. The Hubbard
original's own end reads -174 dB (digital zero), so the two sides stop
differently. -52 dB is ABOVE `SILENCE_DB`, so every tail frame is `both`
sounding; peak normalisation then lifts that residual to full scale and the
tail alone scores `aud` 0.8749 -- as high as the music (head 0-20 s: 0.8701;
whole 0.8727) -- while `loud_ratio` reads 0.0164 on the tail and 0.0743 over
the whole. That is the "a thirteenth as loud while scoring aud 0.87" pair
`sound_calibrate.comparable` records as an incomparable render: `aud`
cannot see a tune that has stopped, only `loud`/`loud_ratio` can, and the
docstring's "half the window scores our silence" is wrong in one word --
the frames are not silent, they are the idle floor. Nothing here is changed
on that evidence: raising `SILENCE_DB` above -52 dB or DC-filtering the RMS
would move `aud`/`loud` for every file and the calibration's floors with
them, which is a corpus re-measure, not a docstring.
`tests/test_sound.py::test_an_idle_floor_above_silence_db_scores_aud_as_music`
reproduces the mechanism synthetically.

numpy is a HARNESS dependency only. `python/h2g/` stays stdlib.
"""
from __future__ import annotations

import hashlib
import json
import math
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

N_FFT = 2048
# THE HOP IS THE NOISE FLOOR. Measured at v0.5.453 and changed 512 -> 128 on
# the strength of it. `aud` compares log-mel frames on a fixed grid, and
# `align` can only correct by a WHOLE hop -- so two renders whose time origins
# differ by less than one hop carry a residue no alignment can remove, and
# that residue IS what sound_calibrate.py's shift check measures. Proved
# rather than argued: shifting a real render by an EXACT multiple of the hop
# moves `aud` by **0.0000** on all four approved tunes, while the 3 ms and
# 20 ms shifts the calibration uses (0.26 and 1.72 hops at the old 512) moved
# it by up to 0.0343.
#
# So the floor scales with the grid, and it does:
#
#     HOP  512 (11.61 ms)  floor 0.0343      HOP  128 (2.90 ms)  floor 0.0069
#     HOP  256 ( 5.80 ms)  floor 0.0143      HOP   64 (1.45 ms)  floor 0.0052
#
# 128 is the knee, and the reason is DETECTION POWER rather than any
# threshold: the three documented fixes sound_calibrate.py tests against move
# `aud` by 0.005 to 0.019, which a 0.0343 floor cannot see at all. It is not
# a metric change bought with a score change -- over the 89 cached corpus
# pairs, `aud` moves by a mean of **+0.0007** and is flat (|d| <= 0.005) on
# **84 of 89**, so the columns say what they said before at four times the
# time resolution. The cost is CPU: featurise-plus-compare over the corpus
# goes 31 s -> 119 s, against a corpus pass whose 15m46s is dominated by
# rendering.
#
# RETRACTED IN PART: "THE HOP IS THE NOISE FLOOR" names the GRID's floor, and
# the grid's floor is not the floor. Two things were measured at d2160e0
# (HISTORICAL; the live figures are check 2 of docs/SOUND-CALIBRATION.md).
# First, the 3 ms and 20 ms shifts the calibration used are 132 and 882
# samples -- 4 and 14 samples off a 128-sample grid node -- so the 0.0018 they
# read was the residue of nearly-whole-hop shifts, not of the half-hop one
# the table above is about: a shift of exactly HOP/2 samples reads 0.0040-
# 0.0077 on the four approved originals, in line with the 0.0069 above.
# Second, and larger: two renders of the SAME .sid through
# `listen.render_sidplayfp` read 0.0031-0.0202 apart (up to 0.0326 in an
# earlier sample), because sidplayfp's power-on delay is random unless
# `--delay=<n>` is passed -- see `render_repeat`. The floor under any score
# taken against a cached render is the render's reproducibility, and the grid
# only bounds it from below. Since `listen.SIDPLAYFP_POWER_ON_DELAY` landed
# (after v0.5.491) `render_sidplayfp` passes `--delay=<it>` and a fresh pair
# reads 0.0000;
# and since `content_key` folds that delay into the cache key, a render
# cached in build/audio BEFORE the flag is a cache miss (re-rendered), not a
# random-delay render served under a still-valid key.
HOP = 128
N_MELS = 64
F_MIN, F_MAX = 20.0, 8000.0
SILENCE_DB = -60.0      # a frame below this RMS is silent
# A frame that sounds on ONE side only, and there no louder than this, is
# silent on that side too: the packed player's idle floor, not music.
#
# The case it exists for (measured at 17f201f on the cached renders of
# build/fidelity.json and build/fidelity_subtunes.json, 314 pairs): when the
# original stops it goes to digital zero (-180 dB), while our packed player
# rests at a DC-dominated idle floor near -52 to -57 dB (see the module doc's
# Las_Vegas note) -- above SILENCE_DB, so every such frame scored 0 and `aud`
# read the TUNE'S LENGTH, not its timbre: Delta s1 .089 (music 0-5.6 s, idle
# floor to 60 s), Las_Vegas_Video_Poker s1 .047, Confuzion .801 (the original
# ends at 261 s of 307). One-sided frames by level over all 314 pairs: 652k
# ours-only frames between -60 and -50 dB, then 2.6k in -50..-48, 1.5k in
# -48..-45 -- the idle floor ends at -50. The census of movers saturates
# there too: a floor of -55 moves 13 pairs past the 0.0095 noise floor,
# -52 moves 43, and -50, -48 and -45 all move the same 45.
#
# Chosen over the other candidate, "stop scoring at the original's last
# sounding frame", because that one forgives by POSITION and this by LEVEL:
# it would stop charging a conversion that keeps playing real music after
# the original ends (the `len` rule's defect, which `aud` should still see),
# and it misses Confuzion's 2161 idle-floor frames that sit in the
# original's own rests before its end. This rule touches only frames that
# already scored 0, so it can only RAISE aud/loud -- it flatters, like
# fidelity.original_ended, and the expected movers are recorded rather than
# discovered at the next refresh (runs.jsonl, aud-silent-tail-scoring-rule).
# Frames that sound on BOTH sides are untouched, so the idle floor under a
# sounding original (test_an_idle_floor_above_silence_db_scores_aud_as_music)
# is still scored as music: that blind spot is `loud_ratio`'s, not this.
ONE_SIDED_SILENCE_DB = -50.0
SPEC_RANGE_DB = 60.0    # the dynamic range a log-mel frame is read over
LOUD_RANGE_DB = 40.0    # the range an envelope difference is scored over


@dataclass
class Features:
    logmel: np.ndarray   # [T, N_MELS], dB, per-frame peak at 0
    rms_db: np.ndarray   # [T]
    hop_s: float


def read_wav_mono(path: Path) -> tuple[np.ndarray, int]:
    """16-bit PCM to float32 in [-1, 1], channels averaged."""
    with wave.open(str(path), "rb") as w:
        nch, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
        raw = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"{path}: {8 * width}-bit PCM, expected 16")
    pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if nch > 1:
        pcm = pcm.reshape(-1, nch).mean(axis=1)
    return pcm, rate


def _hz_to_mel(f):
    return 2595.0 * np.log10(1.0 + np.asarray(f) / 700.0)


def _mel_to_hz(m):
    return 700.0 * (10.0 ** (np.asarray(m) / 2595.0) - 1.0)


def _mel_filterbank(rate: int) -> np.ndarray:
    """[N_MELS, N_FFT // 2 + 1] triangular filters, HTK mel scale."""
    edges = _mel_to_hz(np.linspace(_hz_to_mel(F_MIN), _hz_to_mel(F_MAX), N_MELS + 2))
    bins = np.floor((N_FFT + 1) * edges / rate).astype(int)
    fb = np.zeros((N_MELS, N_FFT // 2 + 1))
    for m in range(N_MELS):
        lo, mid, hi = bins[m], bins[m + 1], bins[m + 2]
        if mid == lo:
            mid += 1
        if hi <= mid:
            hi = mid + 1
        fb[m, lo:mid] = (np.arange(lo, mid) - lo) / (mid - lo)
        fb[m, mid:hi] = (hi - np.arange(mid, hi)) / (hi - mid)
    return fb


# Frames featurised per block. **THE WHOLE-RENDER FRAME MATRIX WAS 6 GB**: a
# 307 s render is ~105k frames of N_FFT samples, and framing, windowing, the
# complex128 rfft, its power and the RMS squares each held a full copy at
# once -- `compare_sids` peaked at 6044 MB on Confuzion and 6655 MB on Sanxion
# (tracemalloc, v0.5.500), which is what filled 32 GB at `fidelity.py --jobs
# 10` and paged the disk. Every per-frame step is independent of the other
# frames, so blocks change only the peak; `features_reference` is the
# unblocked form, kept for the test that holds the two equal.
FEATURE_BLOCK = 2048


def features(samples: np.ndarray, rate: int) -> Features:
    x = np.asarray(samples, dtype=np.float32)
    if len(x) < N_FFT:
        x = np.pad(x, (0, N_FFT - len(x)))
    n = 1 + (len(x) - N_FFT) // HOP
    win = np.hanning(N_FFT)[None, :]
    fbt = _mel_filterbank(rate).T
    cols = np.arange(N_FFT)[None, :]
    logmel = np.empty((n, N_MELS))
    rms = np.empty(n, dtype=np.float32)
    for lo in range(0, n, FEATURE_BLOCK):
        hi = min(n, lo + FEATURE_BLOCK)
        raw = x[cols + HOP * np.arange(lo, hi)[:, None]]
        power = np.abs(np.fft.rfft(raw * win, axis=1)) ** 2
        logmel[lo:hi] = 10.0 * np.log10(power @ fbt + 1e-12)
        rms[lo:hi] = np.sqrt(np.mean(raw ** 2, axis=1))
    logmel -= logmel.max(axis=1, keepdims=True)               # level cancels
    rms_db = 20.0 * np.log10(rms + 1e-9)
    return Features(logmel, rms_db, HOP / rate)


def features_reference(samples: np.ndarray, rate: int) -> Features:
    """`features` without blocks: the form every published figure came from."""
    x = np.asarray(samples, dtype=np.float32)
    if len(x) < N_FFT:
        x = np.pad(x, (0, N_FFT - len(x)))
    n = 1 + (len(x) - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(n)[:, None]
    frames = x[idx] * np.hanning(N_FFT)[None, :]
    power = np.abs(np.fft.rfft(frames, axis=1)) ** 2
    mel = power @ _mel_filterbank(rate).T
    logmel = 10.0 * np.log10(mel + 1e-12)
    logmel = logmel - logmel.max(axis=1, keepdims=True)       # level cancels
    rms = np.sqrt(np.mean(x[idx] ** 2, axis=1))
    rms_db = 20.0 * np.log10(rms + 1e-9)
    return Features(logmel, rms_db, HOP / rate)


def _sounding(f: Features) -> np.ndarray:
    return f.rms_db > SILENCE_DB


def _scored_sounding(ra: np.ndarray, rb: np.ndarray
                     ) -> tuple[np.ndarray, np.ndarray]:
    """Which frames each side SOUNDS in for scoring: above SILENCE_DB, except
    that a frame sounding on one side only and no louder than
    ONE_SIDED_SILENCE_DB there is silent on both (see the constant)."""
    on_a, on_b = ra > SILENCE_DB, rb > SILENCE_DB
    faint_a = on_a & ~on_b & (ra <= ONE_SIDED_SILENCE_DB)
    faint_b = on_b & ~on_a & (rb <= ONE_SIDED_SILENCE_DB)
    return on_a & ~faint_a, on_b & ~faint_b


# How far the alignment may move, in seconds either side of its starting
# point. **PRIOR_WINDOW_S is one frame and that is not a tuned number**: a
# supplied prior is `0.02 * startup_lag`, a whole-FRAME count, so +-1 frame is
# the prior's own quantisation and searching inside it resolves the estimate
# rather than replacing it. Measured over the 89 corpus renders (scoring `aud`
# at every hop from the cache, so no re-render): choosing the best hop within
# +-0.02 s of the attack prior loses a mean 0.0022 of `aud` against the best
# hop anywhere in +-0.5 s, with a MEDIAN of 0.0000 and only 7 of 89 files over
# the 0.006932 noise floor -- against the old correlation search's mean 0.0075
# and 23 of 89, and the bare prior's 0.0057 and 26 of 89. So the narrow
# residual search is better than both the thing it replaces and the thing it
# refines.
PRIOR_WINDOW_S = 0.02
WIDE_WINDOW_S = 0.5


def align(a: Features, b: Features, prior_s: float | None = None,
          window_s: float | None = None, subframe: bool = False) -> int:
    """Hops to delay `a` by so its envelope lines up with `b`'s.

    `subframe` (multispeed files only, `fidelity._measure` passes it for
    `multiplier >= 2`; the fallback of `traced_lag_s`, which reads the lag off
    the traces wherever the original states its call rate) estimates the
    prior's SUB-FRAME remainder from the two loudness envelopes, inside the prior's own +-`PRIOR_WINDOW_S` and not on
    `aud`. The prior is whole frames of `startup_lag`, read off traces that
    group a frame's `-S` calls and sample after the last; the packed player's
    real onsets sit at call `c` of those `S`, so the rendered sound trails the
    whole-frame prior by up to a frame that no per-frame register column can
    see. Measured on the 52 multispeed rows of build/fidelity.json at v0.5.685
    (C:/t/listen-r2-las-vegas-video-poker/census_lag2.py): the envelope lag
    moves 48 of 52 by +4..+7 hops, `aud` rises beyond the 0.0069 noise floor on
    26 and falls on none, and `loud` -- not the objective -- falls on none (the
    test the v0.5.459 removal below set: "a true alignment does not degrade an
    independent measure of the same two signals"). Las_Vegas_Video_Poker
    34 -> 40 hops, aud .9184 -> .9484. A one-call-per-frame file has no
    sub-frame remainder, and there the envelope search is the noisy one (4 of
    the 5 downs over all 93 rows, Crazy_Comets -.0246), so it keeps the prior.

    Bounded search around `prior_s`. **The objective is `aud` ITSELF, the
    residual this alignment is used for** -- changed at v0.5.455 from the
    normalised cross-correlation of the baseline-removed envelopes, which is a
    DIFFERENT reduction of the same signal and demonstrably not maximised by
    the same hop. Measured over all 89 corpus renders from the cache: the
    correlation search lost a mean 0.0075 of `aud` against the best hop in its
    own window, over the 0.006932 noise floor on 23 of 89 files and by up to
    0.0613 (Last_V8_C128_version). It was not fitting to the score either --
    scored at the attack prior instead it was HIGHER on 47 files and LOWER on
    40 -- it was simply optimising the wrong thing.
    **This is not a free fit, and the window is what keeps it honest**: with a
    prior it may move +-1 frame, the prior's own quantisation. Without one
    (`prior_s is None`) it searches +-0.5 s, and the paragraph below is why
    that wide case still needs care.
    The retracted note that follows concerns the ENVELOPE objective and is
    kept because the wide search still has to behave on the case it names.

    The old objective was the normalised
    cross-correlation of the baseline-removed envelopes, clipped at
    SILENCE_DB so a long rest does not dominate -- with `b` extended by
    SILENCE_DB beyond its own recorded extent, so a candidate lag that would
    slide the compared window off either end of `b` is scored against real
    silence there, not against a shortened window.

    RETRACTED from a first version that subtracted each side's own MEAN
    before correlating, per-signal, which is the textbook normalisation for
    this kind of search. It fails outright on a sustained, un-faded tone --
    a real corpus case (a note that starts the instant the packed player's
    startup lag ends): such a tone's envelope has no variance anywhere
    inside its own extent, so subtracting ITS OWN mean drives it to
    (numerically) the zero vector, discarding the one fact the envelope
    carries -- that it is uniformly loud -- and leaving the search to pick a
    lag from floating-point noise. Measured on exactly that construction (a
    plain 440 Hz tone against a copy delayed by 0.2 s): the old form
    returned a lag translating to 0.49 s, 20x its own 2-hop tolerance, and
    every re-run inside the same bounded window landed on a different wrong
    answer as the noise pattern shifted. Subtracting the fixed SILENCE_DB
    floor instead keeps a uniformly-loud signal uniformly large (not zeroed
    by its own constancy), and padding `b` with real silence rather than
    cropping the window is what lets that constant signal anchor against
    `b`'s onset at all: cropping (the first version's other habit) discards
    precisely the tail of `a` that would otherwise line up with the padding.
    Re-run on the same construction this returns 0.197 s, within tolerance,
    and the corpus case this exists for -- delayed, unfading onsets -- is
    exactly what a per-signal mean would fail hardest on.

    Negative means `b` is the late one.
    """
    # **`prior_s is None` means NO ESTIMATE WAS SUPPLIED, which is a different
    # thing from an estimate of zero** -- and conflating the two is the
    # sentinel confusion this repo has been caught by before. With no prior
    # the search must be wide, because the offset could be anything; with one
    # it is a frame count from `fidelity.startup_lag` and the only thing left
    # to resolve is that count's own quantisation.
    ea = np.maximum(a.rms_db, SILENCE_DB) - SILENCE_DB
    eb = np.maximum(b.rms_db, SILENCE_DB) - SILENCE_DB
    n = len(ea)
    prior = int(round((prior_s or 0.0) / a.hop_s))
    # **Refine only when the caller gave an estimate AND no opinion about the
    # window.** Tying the mode to the window rather than to the prior alone is
    # what keeps `align(a, b, prior_s=0.0, window_s=0.5)` meaning what it says
    # -- search widely from zero -- instead of being read as "refine an
    # estimate of zero". A caller that names the window is asking for a
    # search; one that supplies a prior and leaves the window to us is asking
    # for that prior to be resolved.
    refine = prior_s is not None and window_s is None and not subframe
    if window_s is None:
        window_s = PRIOR_WINDOW_S if prior_s is not None else WIDE_WINDOW_S
    span = int(math.ceil(window_s / a.hop_s))
    if n < 4:
        return prior
    if refine:
        # **THE REFINEMENT IS GONE AT v0.5.459: a supplied prior is USED, not
        # searched around.** It scored candidate hops on `aud` and returned the
        # best, so the published `aud` was a MAXIMUM OVER ALIGNMENTS -- exactly
        # what CLAUDE.md forbids for `startup_lag`: "estimated from that
        # signal, never fitted, because a shift chosen to maximise agreement
        # can only raise the score." Its own A/B over all 89 cached render
        # pairs is what settled it, and two numbers did the work.
        #
        # **37 of 89 rows sat AT the window bound** (24 at +7 hops, 13 at -7).
        # The window is one frame, and the stated job was to resolve the
        # prior's own frame quantisation -- a sub-frame offset is by definition
        # inside that. Landing on the edge on 42% of the corpus says `aud`
        # wanted to keep going and was merely clipped, which is a search
        # sliding rather than a quantisation being resolved. The docstring
        # below already records the objective wandering when given room.
        #
        # **And `loud` -- an independent reduction of the same pair, not the
        # objective -- got WORSE at the chosen hop on 18 of 89 rows.** A true
        # alignment does not degrade an independent measure of the same two
        # signals; a fit to one of them does.
        #
        # What it cost to remove, measured rather than assumed: `aud` mean
        # -0.0038, median -0.0018, above the 0.006932 noise floor on 17 rows,
        # worst -0.0240 (Samantha_Fox_Strip_Poker). `loud` mean -0.0019 and
        # BETTER on 18. The column reads lower and means more.
        return prior
    # **FINDING an unknown offset: the envelope correlation, unchanged.** It
    # is the right tool for a search that has to locate the offset at all, and
    # the paragraphs below are the record of what it took to get right.
    pad = span + n + 1
    eb_p = np.pad(eb, (pad, pad), constant_values=0.0)
    ea_norm = float(np.linalg.norm(ea))
    best, best_lag = -np.inf, prior
    for lag in range(prior - span, prior + span + 1):
        start = pad + lag
        y = eb_p[start: start + n]
        denom = ea_norm * float(np.linalg.norm(y))
        c = float(np.dot(ea, y) / denom) if denom > 0 else 0.0
        if c > best:
            best, best_lag = c, lag
    return best_lag


# ---------------------------------------------------------------------------
# A MULTISPEED PAIR'S LAG IS READ OFF THE TWO TRACES, NOT OFF THE ENVELOPES.
#
# The level envelopes of two loud renders correlate to within 1e-6 of each
# other over several hops, so `align`'s argmax is a near tie: Knucklebusters_3
# read `aud` .9512 or .9488 as it fell on hop 35 or 34, on identical registers.
# The lag has a right answer, and both sides' .sid hold it: the renderer's first
# play call falls at a fixed instant (`PLAY_ORIGIN_S`), call k follows it by k
# call periods, and a note starts on the call whose trace row raises the gate.
# Measured at v0.5.756 against cycle-exact write times (the median over every
# matched note) on the 43 multispeed rows whose original states its call rate,
# root-mean-square error in ms, a hop being 2.90: the level envelope 4.06 (22
# rows more than a hop out, worst 9.3), its first difference 3.05 (14, 8.0),
# this 0.98 on the hop grid (1, 3.8: Lion_Heart). A pitch-jump reading that
# never looks at the gate agrees with that truth within half a hop on 41 of 43.
# Over renders of identical registers (two other data layouts, one other
# oscillator start) the level lag moves a hop or more on 13 of the 43, the first
# difference's on 27, this one's on none. An envelope lag also absorbs a real difference in attack
# speed (Mozart: ours swells ~8 ms sooner after the gate, so the level search
# read 139.3 where all three voices' gates say 147). Judged on that and never on
# `aud`, which falls on 12 of the 43 (worst Knucklebusters_1 .9491 -> .9452)
# and rises on 15. C:/t/sound-lag-that-is-not-a-near-tie/finding.md.
#
# The rows it does not reach (9 of 52: an original that does not state its
# rate) keep `align`; the first difference is no nearer VICE's lag there.
# ---------------------------------------------------------------------------

# Seconds into a render at which sidplayfp makes the FIRST play call of a PSID,
# by what drives it: the raster interrupt (False) or CIA timer A (True, the
# header's speed bit). Read off marker renders (the tune's play routine
# replaced by one step of $D418): 10.10 ms on each of 70 VBI originals of the
# corpus and 17.62 ms on its 4 CIA ones, whatever the init's length (12-2105
# cycles), and within 0.1 ms of that on packed files from -S2 to -S10.
# `tests/test_sound_traced_lag.py` measures both again. A property of `listen.SIDPLAYFP_BUILD`, as the cache
# key's delay is; only the difference between the two sides reaches a lag.
PLAY_ORIGIN_S = {False: 0.01010, True: 0.01762}


def _call_seconds(b: bytes, sub: int, period) -> tuple[float, float]:
    """(origin, period) in seconds of a PSID subtune's play calls."""
    cia = bool(call_rate._speed_bit(int.from_bytes(b[0x12:0x16], "big"), sub))
    return PLAY_ORIGIN_S[cia], float(period) / call_rate.PAL_CLOCK


def note_onsets(voice, period_s: float, origin_s: float) -> np.ndarray:
    """Seconds at which `voice` (one trace row per play call) starts to sound:
    the gate set with a waveform selected and no test bit, where the call
    before had not all three. GoatTracker's `$09` init call is not a note."""
    out, prev = [], False
    for call, ctrl in sorted(voice.wf_events):
        on = bool(ctrl & 0x01) and bool(ctrl & 0xF0) and not ctrl & 0x08
        if on and not prev:
            out.append(call)
        prev = on
    return origin_s + period_s * np.asarray(out, dtype=float)


def onset_lag(orig: list, ours: list, expect_s: float,
              window_s: float = PRIOR_WINDOW_S) -> float | None:
    """The median of (our onset - the original's) over the notes that pair.

    `orig` and `ours` are onset times per voice. Each original onset pairs with
    our nearest one to `expect_s` later on the same voice, if that is within
    `window_s` of it. None when nothing pairs. The median, because a row that
    is not a whole number of calls lands its notes a call early or late in
    turn, and the middle of that spread is what one lag can be right about.
    """
    diffs = []
    for a, b in zip(orig, ours):
        if not len(a) or not len(b):
            continue
        want = a + expect_s
        i = np.searchsorted(b, want)
        lo, hi = b[np.clip(i - 1, 0, len(b) - 1)], b[np.clip(i, 0, len(b) - 1)]
        near = np.where(np.abs(lo - want) <= np.abs(hi - want), lo, hi)
        diffs.append((near - a)[np.abs(near - want) <= window_s])
    got = np.concatenate(diffs) if diffs else np.array([])
    return float(np.median(got)) if len(got) else None


def traced_lag_s(orig: Path, ours: Path, seconds: int, sub_orig: int,
                 sub_ours: int, prior_s: float) -> float | None:
    """Seconds by which our notes trail the original's in the two renders.

    Both sides traced one row per PLAY CALL, placed on the renderer's clock,
    and `onset_lag` taken around the whole-frame prior. None where the
    original's header does not state its call rate (an RSID, or a CIA latch
    `call_rate` cannot read) or a trace pairs no note: the caller then has only
    the envelopes.
    """
    import fidelity as F                    # noqa: PLC0415 -- see _measure
    a, b = Path(orig).read_bytes(), Path(ours).read_bytes()
    period = call_rate.original_call_period(orig, sub_orig)
    if period is None or b[:4] != b"PSID":
        return None
    sides = []
    for path, data, sub, per in (
            (orig, a, sub_orig, period),
            (ours, b, sub_ours, call_rate.packed_call_period(b, sub_ours))):
        origin, per_s = _call_seconds(data, sub, per)
        # siddump counts 50 rows a second whatever a row is; here it is a call.
        rows = math.ceil(seconds / per_s)
        trace = F.run_siddump(path, math.ceil(rows / 50), sub)
        sides.append((origin, [note_onsets(v, per_s, origin) for v in trace]))
    (oa, na), (ob, nb) = sides
    return onset_lag(na, nb, prior_s + ob - oa)


def _overlap(a: Features, b: Features, lag: int):
    """The frame ranges of `a` and `b` that coincide once `a` is delayed by `lag`."""
    if lag >= 0:
        n = min(a.logmel.shape[0], b.logmel.shape[0] - lag)
        return slice(0, n), slice(lag, lag + n)
    n = min(a.logmel.shape[0] + lag, b.logmel.shape[0])
    return slice(-lag, -lag + n), slice(0, n)


def _prefix(sa: slice, sb: slice, keep: int) -> tuple[slice, slice]:
    """The first `keep` frames of an aligned overlap, on both sides at once.

    `_overlap` returns two slices of equal length that start where the two
    sides coincide, so cutting both at `start + keep` keeps them aligned; a
    `keep` past the overlap's end leaves the overlap as it was.
    """
    keep = max(0, keep)
    return (slice(sa.start, min(sa.stop, sa.start + keep)),
            slice(sb.start, min(sb.stop, sb.start + keep)))


def compare_features(a: Features, b: Features, lag_hops: int,
                     window_s: float | None = None) -> dict:
    """Score two aligned feature sets.

    `window_s` SCORES A FIXED PREFIX OF THE ALIGNED OVERLAP -- the alignment
    is the caller's and was found on the whole render; only the scoring is
    cut. It exists because every column here is a MEAN OVER FRAMES, so a
    defect of fixed length is diluted in proportion to the window it is
    measured in: sound_calibrate.py's W_A_R pair (a ~40 s event in 20-60 s
    of the render, measured at 50a6178, HISTORICAL) read `aud` +0.167 over a
    60 s window and +0.066 over 180 s -- its share of the mean halved as the
    window tripled, and would read ~0.02 at 600 s. A check whose margin
    shrinks with the render length is a check on the render length. `None`
    scores the whole overlap, which is what every FIDELITY column does.

    The cut is on the OVERLAP, not on either side's own timeline: after
    `_overlap` the two slices begin where the sides coincide, so the prefix
    is the first `window_s` seconds of material both sides have. With the
    lags this repo sees (a few hops, the packed player's startup) that is
    the original's first `window_s` seconds to within a hop.

    THE BAND DENOMINATOR IS THE BANDS THAT SOUND, NOT ALL 64 -- and the plan
    this module was transcribed from (`docs/superpowers/plans/
    2026-09-01-ab-fidelity-automation.md`, prose at :234 and code at :391-394)
    says `np.mean(..., axis=1)` over all of them. RETRACTED, on the plan's own
    stated rule: its docstring for this module reads "Shared silence carries no
    weight (`_graded_agreement`'s rule): a rest both sides keep is not
    agreement", and the all-bands mean breaks exactly that rule one level down.
    Each frame is peak-normalised, so a harmonically sparse signal -- a sine, or
    a SID voice -- leaves most of a 64-band spectrum at the `-SPEC_RANGE_DB`
    floor on BOTH sides, where it contributes perfect agreement it has not
    earned. Measured on the plan's own 440 Hz-vs-880 Hz case: **53 of 64 bands
    per frame, 82.8% of all band-frames, are shared floor**; the 11 live bands
    disagree by a mean of 33.2 dB, which diluted over 64 bands is 5.706 dB and
    reads `aud` 0.9049 -- above the plan's own `< 0.9` assertion for two tones
    an octave apart. Over the live bands it reads 0.447.

    Neither test that must read exactly 1.0 can be affected, which is why this
    is safe as well as right: the peak normalisation makes a scaled copy's
    log-mel identical to its original's, so identity and half-amplitude are
    band-for-band equal and score 1.0 whatever the denominator counts.

    A frame silent on ONE side still scores 0 outright (the `both` mask), and a
    frame silent on both still leaves numerator and denominator alike (`either`)
    -- the frame-level rules are the plan's, except that a one-sided frame no
    louder than ONE_SIDED_SILENCE_DB counts as silent on both sides
    (`_scored_sounding`).
    """
    sa, sb = _overlap(a, b, lag_hops)
    if window_s is not None:
        sa, sb = _prefix(sa, sb, int(window_s / a.hop_s))
    la, lb = a.logmel[sa], b.logmel[sb]
    ra, rb = a.rms_db[sa], b.rms_db[sb]
    on_a, on_b = _scored_sounding(ra, rb)
    either = on_a | on_b
    n = int(either.sum())
    if n == 0:
        return {"aud": None, "loud": None, "loud_ratio": None, "sound_frames": 0,
                "per_second": [], "per_second_frames": []}
    both = on_a & on_b
    # Timbre: per-frame L1 in dB over the read range, 0 where one side is silent.
    la_c = np.maximum(la, -SPEC_RANGE_DB)
    lb_c = np.maximum(lb, -SPEC_RANGE_DB)
    live = (la > -SPEC_RANGE_DB) | (lb > -SPEC_RANGE_DB)
    n_live = live.sum(axis=1)
    d = (np.sum(np.abs(la_c - lb_c) * live, axis=1)
         / np.maximum(n_live, 1) / SPEC_RANGE_DB)
    agree = np.where(both, 1.0 - np.minimum(d, 1.0), 0.0)
    aud = float(agree[either].mean())
    # Level: envelope distance, and the overall ratio over frames both sound.
    ra_c = np.maximum(ra, SILENCE_DB)
    rb_c = np.maximum(rb, SILENCE_DB)
    ld = np.minimum(np.abs(ra_c - rb_c) / LOUD_RANGE_DB, 1.0)
    loud = float(np.where(both, 1.0 - ld, 0.0)[either].mean())
    ratio = (float(10.0 ** ((rb_c[both].mean() - ra_c[both].mean()) / 20.0))
             if both.any() else 0.0)
    per_second, per_second_frames = _per_second(agree, either, a.hop_s)
    return {"aud": aud, "loud": loud, "loud_ratio": ratio, "sound_frames": n,
            "per_second": per_second, "per_second_frames": per_second_frames}


def _per_second(agree: np.ndarray, either: np.ndarray,
                hop_s: float) -> tuple[list, list]:
    """`aud` read one second of the aligned overlap at a time.

    Second `s` holds the frames whose offset from the overlap's start falls in
    `[s, s+1)`; its value is the mean of `agree` over the frames that SOUND on
    either side in it -- the same frames `aud` averages -- so the per-second
    values weighted by `per_second_frames` (their counts) recombine to `aud`
    exactly. A second with no sounding frame is `None`, not 0: shared silence
    is not disagreement. The scored window is the caller's (`compare_features`
    cuts it first), so second 0 is the start of the scored overlap.
    """
    sec = (np.arange(len(agree)) * hop_s).astype(int)
    size = int(sec.max()) + 1 if len(sec) else 0
    cnt = np.bincount(sec[either], minlength=size)
    tot = np.bincount(sec[either], weights=agree[either], minlength=size)
    vals = [float(t / c) if c else None for t, c in zip(tot, cnt)]
    return vals, [int(c) for c in cnt]


# Where is the song worst relative to ITSELF over a sustained stretch, and does
# that stretch stand out from per-second scatter at all?  The stretch is the
# lowest mean over `STRETCH_SECONDS` consecutive sounding seconds.  It is
# reported only when it sits below the series' median by more than
# `STRETCH_K` times `second_scatter` (a second's MAD about its own 9-second
# rolling median, x1.4826): that scatter is not inflated by a deficit that
# fills half the window (the MAD about the global median is: W_A_R 0.5.399 at
# the 60 s prefix reads 0.076 that way, 0.014 this way), and not deflated by
# slow drift (second-to-second differences are).  A series with no such
# stretch is FLAT: a uniform deficit (Action_Biker 0.5.371, .81-.88 all the
# way) cannot be placed in time from its own series, so it reads None and its
# deficit stays in `aud`.
# Chosen on the four real pairs of sound_calibrate.KNOWN_BAD (60 s and whole
# render): gap/scatter is 9.5-45.6 where a stretch is real and 0.7-4.9 where it
# is not, so K=7 sits between them; the margin is thin on the high side
# (9.5 vs 7), see tests/test_sound.py.
STRETCH_SECONDS = 8
STRETCH_K = 7.0
SCATTER_SPAN = 9      # seconds in the rolling median `second_scatter` uses


def second_scatter(per_second: list) -> float:
    """1.4826 x the median |second - rolling median over `SCATTER_SPAN` s|."""
    a = np.array([np.nan if v is None else v for v in per_second], dtype=float)
    h = SCATTER_SPAN // 2
    res = []
    for i, v in enumerate(a):
        if np.isnan(v):
            continue
        w = a[max(0, i - h):i + h + 1]
        res.append(abs(v - np.nanmedian(w)))
    return 1.4826 * float(np.median(res)) if res else 0.0


def locate_stretch(per_second: list, seconds: int = STRETCH_SECONDS,
                   k: float = STRETCH_K) -> dict:
    """Locate the song's weakest sustained stretch, or say there is none.

    Returns `{"kind", "start", "mean", "median", "gap", "scatter"}`. `kind` is
    "located" (`start` is the first second of the lowest `seconds`-second run),
    "flat" (the lowest run is not below the median by more than `k` x scatter:
    nothing to place in time), or "short" (fewer than `seconds` consecutive
    sounding seconds). `start` is None unless "located". Runs containing a
    silent second (`None`) are not candidates.
    """
    vals = [v for v in per_second if v is not None]
    out = {"kind": "short", "start": None, "mean": None, "median": None,
           "gap": None, "scatter": None}
    if not vals:
        return out
    med = float(np.median(vals))
    out["median"] = med
    best = None
    for i in range(len(per_second) - seconds + 1):
        run = per_second[i:i + seconds]
        if any(v is None for v in run):
            continue
        m = float(np.mean(run))
        if best is None or m < best[1]:
            best = (i, m)
    if best is None:
        return out
    scat = second_scatter(per_second)
    gap = med - best[1]
    out.update(mean=best[1], gap=gap, scatter=scat)
    if gap > k * scat:
        out.update(kind="located", start=best[0])
    else:
        out["kind"] = "flat"
    return out


def first_dip(per_second: list) -> int | None:
    """First second of the located weakest stretch (`locate_stretch`), or None."""
    return locate_stretch(per_second)["start"]


def compare_wavs(a: Path, b: Path, prior_s: float | None = None,
                 window_s: float | None = None, subframe: bool = False,
                 lag_s: float | None = None) -> dict:
    """`a` is the original, `b` ours. Aligns on the envelope, then scores.

    `lag_s` is a lag already KNOWN (`traced_lag_s`): it is used, not searched.

    `window_s` cuts the SCORING to a prefix of the aligned overlap; the
    alignment itself is always found on the whole render (see
    `compare_features`).
    """
    xa, ra = read_wav_mono(a)
    xb, rb = read_wav_mono(b)
    if ra != rb:
        raise ValueError(f"sample rates differ: {ra} vs {rb}")
    fa, fb = features(xa, ra), features(xb, rb)
    if lag_s is not None:
        lag = int(round(lag_s / fa.hop_s))
    else:
        lag = align(fa, fb, prior_s=prior_s, subframe=subframe)
    got = compare_features(fa, fb, lag, window_s=window_s)
    got["sound_lag_ms"] = round(1000.0 * lag * fa.hop_s, 1)
    return got


def solo_mute(voice: int) -> tuple:
    """The `-u<n>` set (1-based) that leaves only 1-based `voice` sounding."""
    if voice not in (1, 2, 3):
        raise ValueError(f"voice must be 1, 2 or 3, got {voice!r}")
    return tuple(v for v in (1, 2, 3) if v != voice)


def content_key(path: Path, delay: int | None = None,
                mute: tuple = ()) -> str:
    """sha1[:12] of a file's bytes AND the renderer's power-on delay -- the
    cache key for a render of it.

    The delay is folded in because it is part of what the WAV is a render
    OF: until `listen.SIDPLAYFP_POWER_ON_DELAY` existed sidplayfp drew a
    random start state per render, so a WAV keyed on the bytes alone could
    be a pre-flag render under a key a post-flag reader would hit. With the
    delay in the key (default: the constant `listen.render_sidplayfp`
    passes), every pre-flag render is a cache miss and is re-rendered, and a
    future change of the constant misses again rather than serving renders
    made under the old one. Still content-keyed, never version- or
    path-keyed -- the rule `approved.json` keys its verdicts by
    (`sng_sha256`, the bytes); an approval names the .sng, not a render, so
    no approval reads this key.

    **The mute set is part of what the WAV is a render OF**, exactly as the
    delay is: a solo-voice render of a file and its full mix are different
    audio under the same bytes. An EMPTY set adds nothing to the hash, so
    every full-mix key already in `build/audio` stays valid.
    """
    if delay is None:
        delay = listen.SIDPLAYFP_POWER_ON_DELAY
    h = hashlib.sha1(Path(path).read_bytes())
    h.update(b"\0sidplayfp-delay=%d" % delay)
    # The build is part of what the WAV is a render OF: 2.15.2 repeats the
    # head of some buffers (see `listen.SIDPLAYFP_BUILD`), so a WAV it made
    # is not 2.16.2's under the same bytes.
    h.update(b"\0sidplayfp-build=" + listen.SIDPLAYFP_BUILD.encode())
    if mute:
        h.update(b"\0mute=" + ",".join(str(v) for v in sorted(mute)).encode())
    if listen.forced_pal_flags(path):
        # The clock the render was pinned to is part of what the WAV is a
        # render OF, exactly as the delay and the mute set are. Added only
        # where it applies, so every other file's key stays valid.
        h.update(b"\0clock=pal-forced")
    return h.hexdigest()[:12]


import sys as _sys
_sys.path.insert(0, str(Path(__file__).resolve().parent))
import call_rate  # noqa: E402
import listen  # noqa: E402  -- the renderer, so both sides use one engine

ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = ROOT / "build" / "audio"


def render_cached(sid: Path, seconds: int, subtune: int, tag: str,
                  cache: Path = AUDIO_DIR,
                  renderer=listen.render_sidplayfp,
                  mute: tuple = ()) -> Path | None:
    """The WAV of `sid`, rendered once per distinct set of bytes.

    `mute` (1-based voices, `-u<n>`) is part of the key and is handed to the
    renderer, which must silence the voices in the EMULATOR
    (`listen.render_sidplayfp`); an empty set calls the renderer exactly as
    before, so a renderer without a `mute` parameter still works.

    Keyed on CONTENT, never on a version or a path: a `.sng` that converts
    identically on two commits is one render, and one that changed is a new
    one however it is named. That is the same rule `approved.json` keys its
    verdicts by, and for the same reason.
    """
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"{tag}.{content_key(sid, mute=mute)}.s{subtune}.t{seconds}.wav"
    if out.exists() and out.stat().st_size > listen.EMPTY_WAV:
        return out
    if mute:
        ok = renderer(Path(sid), out, seconds, subtune, mute=mute)
    else:
        ok = renderer(Path(sid), out, seconds, subtune)
    if not ok or not out.exists() or out.stat().st_size <= listen.EMPTY_WAV:
        out.unlink(missing_ok=True)
        return None
    return out


# How many repeat renders of one file `render_repeat` keeps beside each other.
# Each is CHECK_WINDOW_S of mono 16-bit PCM (5.3 MB at 60 s); six of four
# tunes is 127 MB, and six samples of a random start state is enough to see
# its range where one is not (measured at d2160e0, HISTORICAL: three renders
# of Devils_Galop read 0.0202 and 0.0109 against the cached one).
REPEAT_KEEP = 6


def render_repeat(sid: Path, seconds: int, subtune: int, tag: str,
                  cache: Path = AUDIO_DIR,
                  renderer=listen.render_sidplayfp,
                  keep: int = REPEAT_KEEP) -> list[Path]:
    """A FRESH render of `sid` on every call, kept beside the earlier ones.

    `render_cached` answers "what does this .sid sound like" once per distinct
    set of bytes, so it can never measure how far two renders of the SAME
    bytes sit apart -- and they did. sidplayfp's `--delay=<num>` ("simulate
    c64 power on delay (default: random)", its --help-debug) was left at its
    default by `listen.render_sidplayfp` until after v0.5.491 (see
    `listen.SIDPLAYFP_POWER_ON_DELAY`), so every render
    started the C64 a different number of cycles into its own timeline:
    measured at d2160e0 (HISTORICAL; the live figure is check 2 of
    docs/SOUND-CALIBRATION.md), three 60 s renders of each approved original
    differ in length by 0-220 samples, align 0-6 hops apart, and read
    `aud`/`loud` 0.0031-0.0202 off each other, where the same three under
    `--delay=0` are the same length every time and read 0.0000-0.0001. That
    movement is a property of the RENDER, not of the feature grid, and it
    was the floor under every score taken against a cached render.
    `listen.render_sidplayfp` now passes `--delay=<SIDPLAYFP_POWER_ON_DELAY>`
    (0.0186 -> 0.0000 on Devils_Galop, the pair's samples at most 6 LSB of
    dither apart); this function is still what MEASURES that. The content
    key carries the delay (`content_key`), so a cached render made before
    the flag is no longer found under the current key and cannot set the
    floor a repeat render is compared against.

    Each call renders again to `<tag>.<key>.s<sub>.t<seconds>.r<k>.wav`,
    numbered after the renders of these bytes already on disk, drops the
    oldest beyond `keep`, and returns every one still there, oldest first.
    A failed render adds nothing and returns what was already there.
    """
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    stem = f"{tag}.{content_key(sid)}.s{subtune}.t{seconds}"

    def _have() -> list[Path]:
        got = []
        for p in cache.glob(f"{stem}.r*.wav"):
            k = p.name[len(stem) + 2:-4]
            if k.isdigit() and p.stat().st_size > listen.EMPTY_WAV:
                got.append((int(k), p))
        return [p for _, p in sorted(got)]

    have = _have()
    k = (int(have[-1].name[len(stem) + 2:-4]) + 1) if have else 1
    out = cache / f"{stem}.r{k}.wav"
    ok = renderer(Path(sid), out, seconds, subtune)
    if not ok or not out.exists() or out.stat().st_size <= listen.EMPTY_WAV:
        out.unlink(missing_ok=True)
        return have
    have = _have()
    for p in have[:-keep] if keep > 0 else have:
        p.unlink(missing_ok=True)
    return _have()


def compare_sids(orig: Path, ours: Path, seconds: int, sub_orig: int,
                 sub_ours: int, prior_s: float | None = None,
                 cache: Path = AUDIO_DIR,
                 renderer=listen.render_sidplayfp,
                 window_s: float | None = None,
                 mute: tuple = (), mute_ours: tuple | None = None,
                 subframe: bool = False) -> dict:
    """Render both sides with ONE renderer and score them.

    `mute` silences those voices (1-based) on the original's render, and on
    ours too unless `mute_ours` says otherwise -- a solo comparison of
    original voice i against OUR voice j is `mute=solo_mute(i+1),
    mute_ours=solo_mute(j+1)`. Both are in the cache key.

    A pair split across two emulators would measure the emulators; the
    `renderer` is a single callable for exactly that reason (listen.py's
    `pick_renderer` rule). A failed render names its side rather than
    scoring a silent WAV against music.

    `window_s` scores a prefix of the aligned overlap (`compare_features`);
    the render is still `seconds` long, so the cache key does not move.

    `subframe` (a multispeed file) takes the lag from the two sides' per-call
    traces (`traced_lag_s`) wherever the original states its call rate, and
    from `align`'s envelope search elsewhere; `sound_lag_from` says which.
    """
    if mute_ours is None:
        mute_ours = mute
    a = render_cached(orig, seconds, sub_orig, "orig", cache, renderer, mute)
    if a is None:
        return {"sound_failed": "orig"}
    b = render_cached(ours, seconds, sub_ours, "ours", cache, renderer,
                      mute_ours)
    if b is None:
        return {"sound_failed": "ours"}
    lag_s = (traced_lag_s(orig, ours, seconds, sub_orig, sub_ours, prior_s)
             if subframe and prior_s is not None else None)
    got = compare_wavs(a, b, prior_s=prior_s, window_s=window_s,
                       subframe=subframe, lag_s=lag_s)
    if subframe:
        got["sound_lag_from"] = "envelope" if lag_s is None else "trace"
    got["sound_cache"] = [a.name, b.name]
    return got


# --------------------------------------------------------------------------
# Superseded renders. `render_cached` keys a WAV on the CONTENT of what it
# renders, so an `orig.*` render is valid forever (the original .sid never
# changes) while every converter change leaves the previous `ours.*` render
# behind: measured at 4b5d7f0, 133 `ours` renders at t60 against 88 files
# and 97 at t180 against 83 -- roughly 45 + 14 superseded, growing with every
# commit that moves conversion bytes. A cleanup is a DELETION, and the wrong
# premise for one cannot be walked back (a cold re-render of the t60 set was
# 58 minutes), so this never guesses which renders are live: it takes the
# keys that are still IN USE from the artefacts that name them and the
# builds that reproduce them, and calls everything else under the `ours`
# tag superseded. Three sources, each a different reader:
#
#   * `build/fidelity.json` -- every measured row's `sound_cache` names the
#     CURRENT conversion's render (`compare_sids` writes it);
#   * the calibration's historical builds -- `sound_calibrate.INAUDIBLE_PAIRS`
#     and `KNOWN_BAD` are rebuilt through `convert_at` and packed, and their
#     packed content keys are the renders the next calibration run reads
#     (the calibration JSON records `sound_cache` only for the inaudible
#     pair, so the rest have to be REPRODUCED rather than read);
#   * `approved.json` -- an approved build recovered by
#     `approvals.recover_approved_sng` and packed. A build that cannot be
#     recovered keeps EVERY render, because nothing can then say which
#     `ours` key was the listener's.
#
# `repeat.*` renders (`render_repeat`) are per-original, not per-conversion,
# and are never touched. The CLI QUARANTINES (moves) rather than deletes, so a
# wrong keep-set costs a move back and not a re-render.
# --------------------------------------------------------------------------

OURS_TAG, REPEAT_TAG_PREFIX = "ours", "repeat."


def render_key_of(name: str) -> str | None:
    """The 12-hex content key of a cache filename, or None for a foreign one."""
    parts = name.split(".")
    if len(parts) != 5 or parts[-1] != "wav" or len(parts[1]) != 12:
        return None
    return parts[1]


def superseded_renders(cache: Path, live_keys: set[str]) -> list[Path]:
    """Every `ours.*` render in `cache` whose content key is not live.

    Pure: no rendering, no deletion. `orig.*` and `repeat.*` files are never
    returned, and a file whose name does not parse as a cache key is left
    alone rather than guessed at.
    """
    out = []
    for p in sorted(Path(cache).iterdir()):
        if not p.name.startswith(OURS_TAG + "."):
            continue
        key = render_key_of(p.name)
        if key is not None and key not in live_keys:
            out.append(p)
    return out


def live_keys_from_fidelity(fidelity_json: Path) -> set[str]:
    """The `ours` keys the fidelity artefact's rows were scored against."""
    keys = set()
    for row in json.loads(Path(fidelity_json).read_text(encoding="utf-8")):
        for name in row.get("sound_cache") or []:
            key = render_key_of(name)
            if name.startswith(OURS_TAG + ".") and key:
                keys.add(key)
    return keys


def live_keys_from_history(sid_dir: Path, workdir: Path, gt2reloc: str,
                           presets: dict) -> tuple[set[str], list[str]]:
    """The packed content keys of every historical build the calibration
    renders (INAUDIBLE_PAIRS and KNOWN_BAD, both versions of each), plus the
    pairs that could NOT be rebuilt -- a caller must refuse to prune while
    that list is non-empty, since an unreproducible build's render cannot be
    told from a superseded one."""
    import sound_calibrate as SC            # noqa: PLC0415 -- SC imports this module
    import fidelity as F                    # noqa: PLC0415
    keys, missing = set(), []
    for name, *versions in SC.INAUDIBLE_PAIRS + SC.KNOWN_BAD:
        sid = Path(sid_dir) / name
        mult = F._preset_multiplier(presets, name)
        for v in versions:
            got = SC.convert_at(v, sid, Path(workdir), gt2reloc, mult)
            if got is None:
                missing.append(f"{name} {v}")
            else:
                keys.add(content_key(got.sid))
    return keys, missing


def live_keys_from_approvals(sid_dir: Path, workdir: Path, gt2reloc: str,
                             presets: dict) -> tuple[set[str], list[str]]:
    """The packed keys of every approved build `approvals.recover_approved_sng`
    can rebuild, plus the tunes it cannot. Unlike the calibration's builds
    these do NOT refuse a prune: a render whose key no reader can construct
    is unreachable already (see `_prune_main`)."""
    import approvals as A                   # noqa: PLC0415
    import fidelity as F                    # noqa: PLC0415
    keys, missing = set(), []
    for stem, entry in A.approved_tunes().items():
        sid = Path(sid_dir) / f"{stem}.sid"
        if not sid.exists():
            missing.append(f"{stem} (no .sid)")
            continue
        mult = F._preset_multiplier(presets, sid.name)
        sng = A.recover_approved_sng(stem, sid, entry["version"], entry["sng_sha256"],
                                     Path(workdir), gt2reloc, mult)
        if sng is None:
            missing.append(f"{stem} {entry['version']}")
            continue
        blob, _ = F.legalise_restarts(sng)
        pack_dir = Path(workdir) / "approved" / stem
        pack_dir.mkdir(parents=True, exist_ok=True)
        packed = F.pack_sid(blob, pack_dir, gt2reloc, mult, original=sid)
        if packed is None:
            missing.append(f"{stem} {entry['version']} (pack failed)")
        else:
            keys.add(content_key(packed))
    return keys, missing


def prune_superseded(cache: Path, live_keys: set[str], quarantine: Path,
                     dry_run: bool = True) -> list[Path]:
    """Move (never delete) every superseded `ours` render into `quarantine`.
    Returns what was, or would be, moved."""
    victims = superseded_renders(cache, live_keys)
    if not dry_run and victims:
        Path(quarantine).mkdir(parents=True, exist_ok=True)
        for p in victims:
            p.replace(Path(quarantine) / p.name)
    return victims


def _prune_main(argv=None) -> int:
    import argparse                          # noqa: PLC0415
    import fidelity as F                     # noqa: PLC0415
    ap = argparse.ArgumentParser(prog="sound.py --prune",
                                 description="Quarantine superseded `ours` renders in build/audio.")
    ap.add_argument("sid_dir")
    ap.add_argument("--fidelity-json", default=str(ROOT / "build" / "fidelity.json"))
    ap.add_argument("--presets", default=str(ROOT / "presets.json"))
    ap.add_argument("--gt2reloc", default=F.GT2RELOC)
    ap.add_argument("--cache", default=str(AUDIO_DIR))
    ap.add_argument("--quarantine", required=True,
                    help="directory the superseded renders are MOVED to (never deleted)")
    ap.add_argument("--workdir", default=None, help="scratch for the historical rebuilds")
    ap.add_argument("--apply", action="store_true", help="move; the default only lists")
    args = ap.parse_args(argv)
    presets = json.loads(Path(args.presets).read_text(encoding="utf-8"))
    workdir = Path(args.workdir) if args.workdir else Path(F.make_workdir(None)[0])
    live = live_keys_from_fidelity(Path(args.fidelity_json))
    n_fid = len(live)
    hist, miss_h = live_keys_from_history(Path(args.sid_dir), workdir, args.gt2reloc, presets)
    appr, miss_a = live_keys_from_approvals(Path(args.sid_dir), workdir, args.gt2reloc, presets)
    live |= hist | appr
    print(f"live keys: {n_fid} from {args.fidelity_json}, {len(hist)} historical "
          f"(calibration), {len(appr)} approved -> {len(live)} distinct")
    if miss_h:
        print("REFUSING to prune: these calibration builds could not be reproduced, "
              "so their renders cannot be told from superseded ones and the next "
              "calibration run would pay a cold re-render:")
        for m in miss_h:
            print("  ", m)
        return 2
    if miss_a:
        # An approved build that cannot be recovered has no reachable render:
        # approvals.py needs the .sng before it can construct the key to look
        # a render up, so whatever render it once had is orphaned already.
        # Reported, not protected -- re-staging the .sng later costs one
        # render, not the cold set the calibration case would.
        print("approved builds that could not be recovered (their renders are "
              "unreachable by any reader and are NOT protected):")
        for m in miss_a:
            print("  ", m)
    victims = prune_superseded(Path(args.cache), live, Path(args.quarantine),
                               dry_run=not args.apply)
    size = sum(p.stat().st_size for p in victims) if not args.apply else None
    verb = "moved" if args.apply else "would move"
    print(f"{verb} {len(victims)} superseded `ours` render(s)"
          + (f", {size / 1e6:.0f} MB" if size is not None else "")
          + f" -> {args.quarantine}")
    for p in victims:
        print("  ", p.name)
    return 0


if __name__ == "__main__" and "--prune" in _sys.argv:
    _sys.argv.remove("--prune")
    raise SystemExit(_prune_main())

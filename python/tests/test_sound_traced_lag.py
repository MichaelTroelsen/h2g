"""A multispeed pair's sound lag is read off the two sides' per-call traces.

`sound.align(subframe=True)` takes the top of a level-envelope correlation that
is flat to 1e-6 over neighbouring hops, so `aud` moved without the music:
Knucklebusters_3 read .9512 or .9488 as the argmax fell on hop 35 or 34, on
identical registers. A lag is right or wrong, so the pairs here have a KNOWN
one: two tiny PSIDs whose notes start on a call that is chosen, placed on the
renderer's clock. Measured over the corpus in
C:/t/sound-lag-that-is-not-a-near-tie.
"""
import math
import struct
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import call_rate
import fidelity
import listen
import sound

FRAME = call_rate.PAL_FRAME
LOAD = 0x1000

needs_siddump = pytest.mark.skipif(
    not Path(fidelity.SIDDUMP).exists(), reason="siddump not built")
needs_sidplayfp = pytest.mark.skipif(
    not Path(listen.SIDPLAYFP).exists(), reason="sidplayfp not installed")


def _psid(play: bytes, period: int = FRAME, magic: bytes = b"PSID") -> bytes:
    """A one-tune PSID calling `play` every `period` cycles."""
    cia = period != FRAME
    latch = period - 1
    init = (bytes([0xA2, latch & 255, 0x8E, 0x04, 0xDC,     # gt2reloc's stub
                   0xA2, latch >> 8, 0x8E, 0x05, 0xDC]) if cia else b"")
    init += bytes([0xA9, 0xF0, 0x8D, 0x06, 0xD4,            # SR: full sustain
                   0xA9, 0x20, 0x8D, 0x01, 0xD4,            # a pitch
                   0xA9, 0x0F, 0x8D, 0x18, 0xD4, 0x60])     # volume
    at = LOAD + len(init)
    h = bytearray(124)
    h[:4] = magic
    struct.pack_into(">7H", h, 4, 2, 124, 0, LOAD, at, 1, 1)
    struct.pack_into(">I", h, 0x12, int(cia))
    struct.pack_into(">H", h, 0x76, 0x14)                   # PAL, 6581
    return bytes(h) + struct.pack("<H", LOAD) + init + play


def _notes(every: int, held: int, first: int) -> bytes:
    """A play routine striking a triangle note on call `first` and every
    `every` calls from there, gated for `every - held + 1` of them."""
    assert first < held <= every < 256
    code = bytes([0xA6, 0xFB, 0xD0, 0x04,                   # LDX $FB / BNE
                  0xA2, first + 1, 0x86, 0xFB,              # first call: seed
                  0xCA, 0xD0, 0x02, 0xA2, every, 0x86, 0xFB,
                  0xA9, 0x10, 0xE0, held, 0x90, 0x02, 0xA9, 0x11,
                  0x8D, 0x04, 0xD4, 0x60])
    return code


S = 3                       # our calls a frame
CALL = FRAME // S


def _pair(tmp_path, first_ours: int):
    """The original strikes on frame 1 and every 15; ours on `first_ours` of
    its thirds of a frame and every 45. Returns the lag that makes, and the
    whole-frame prior `startup_lag` would give."""
    o, u = tmp_path / "Orig.sid", tmp_path / "Ours.sid"
    o.write_bytes(_psid(_notes(15, 8, 1)))
    u.write_bytes(_psid(_notes(45, 23, first_ours), CALL))
    true = (sound.PLAY_ORIGIN_S[True] - sound.PLAY_ORIGIN_S[False]
            + (first_ours * CALL - FRAME) / call_rate.PAL_CLOCK)
    return o, u, true, (first_ours // S - 1) * FRAME / call_rate.PAL_CLOCK


def _write(path: Path, x: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(44100)
        w.writeframes(np.clip(x * 32767, -32768, 32767).astype("<i2").tobytes())


def _drone(sid, out, seconds, subtune, exe="", mute=()):
    """A loud render that never falls silent and swells the way a mix does:
    its level envelope says nothing about where a note starts."""
    t = np.arange(seconds * 44100) / 44100
    _write(Path(out), (0.2 + 0.1 * t / seconds) * np.sin(2 * math.pi * 330 * t))
    return True


@needs_siddump
@pytest.mark.parametrize("first_ours", [15, 16, 17])
def test_compare_sids_uses_the_lag_the_traces_hold(tmp_path, first_ours):
    """SABOTAGE TARGET: `lag_s = None` in `compare_sids` (the estimator this
    replaces) answers all three with one hop of the envelope's own."""
    o, u, true, prior = _pair(tmp_path, first_ours)
    got = sound.compare_sids(o, u, 10, 0, 0, prior_s=prior, subframe=True,
                             cache=tmp_path / "c", renderer=_drone)
    hop_ms = 1000.0 * sound.HOP / 44100
    assert abs(got["sound_lag_ms"] - 1000 * true) <= hop_ms / 2 + 0.06
    assert got["sound_lag_from"] == "trace"


@needs_siddump
@needs_sidplayfp
def test_the_traced_lag_is_where_the_notes_sound(tmp_path):
    """The model against the renderer: the first sample each side's note moves,
    in real renders, is the traced lag apart to a quarter of a hop."""
    o, u, true, prior = _pair(tmp_path, 17)
    starts = []
    for p in (o, u):
        wav = p.with_suffix(".wav")
        assert listen.render_sidplayfp(p, wav, 2, 0)
        x, rate = sound.read_wav_mono(wav)
        k0 = int(0.022 * rate)              # past the volume step of the init
        rest = x[k0 - 100:k0]
        moved = np.abs(x[k0:] - rest.mean()) > 0.01 + 3 * np.abs(rest - rest.mean()).max()
        starts.append((k0 + int(np.argmax(moved))) / rate)
    got = sound.traced_lag_s(o, u, 2, 0, 0, prior)
    assert got == pytest.approx(true, abs=1e-6)
    assert starts[1] - starts[0] == pytest.approx(got, abs=0.25 * sound.HOP / 44100)


@needs_sidplayfp
@pytest.mark.parametrize("period", [FRAME, FRAME // 2, FRAME // 5])
def test_the_first_play_call_falls_at_play_origin(tmp_path, period):
    """`PLAY_ORIGIN_S`, measured again: a play routine that only steps $D418
    from 0 to 15 on call 20 (of a frame's)."""
    n = 20 * (FRAME // period)
    step = bytes([0xE6, 0xFB, 0xA9, 0x00, 0xA6, 0xFB, 0xE0, n + 1, 0x90, 0x02,
                  0xA9, 0x0F, 0x8D, 0x18, 0xD4, 0x60])
    sid, wav = tmp_path / "m.sid", tmp_path / "m.wav"
    sid.write_bytes(_psid(step, period))
    assert listen.render_sidplayfp(sid, wav, 2, 0)
    x, rate = sound.read_wav_mono(wav)
    lo = int(0.7 * n * period / call_rate.PAL_CLOCK * rate)
    d = np.abs(np.diff(x[lo:]))
    at = (lo + int(np.argmax(d > 0.4 * d.max()))) / rate
    origin = at - (n * period + 22) / call_rate.PAL_CLOCK
    assert origin == pytest.approx(sound.PLAY_ORIGIN_S[period != FRAME], abs=5e-4)


def test_an_original_that_does_not_state_its_rate_keeps_the_envelope(tmp_path):
    o, u = tmp_path / "O.sid", tmp_path / "U.sid"
    o.write_bytes(_psid(_notes(15, 8, 1), magic=b"RSID"))
    u.write_bytes(_psid(_notes(45, 23, 17), CALL))
    assert sound.traced_lag_s(o, u, 10, 0, 0, 0.08) is None
    got = sound.compare_sids(o, u, 3, 0, 0, prior_s=0.08, subframe=True,
                             cache=tmp_path / "c", renderer=_drone)
    assert got["sound_lag_from"] == "envelope"


def test_a_single_speed_pair_is_not_traced(tmp_path, monkeypatch):
    monkeypatch.setattr(sound, "traced_lag_s",
                        lambda *a: pytest.fail("the prior is used as it is"))
    o, u, _, _ = _pair(tmp_path, 17)
    got = sound.compare_sids(o, u, 3, 0, 0, prior_s=0.1,
                             cache=tmp_path / "c", renderer=_drone)
    assert got["sound_lag_ms"] == pytest.approx(100.0, abs=1.5)
    assert "sound_lag_from" not in got


def test_onsets_are_sounding_gate_rises():
    """`$09` (gate and test, GoatTracker's init call) starts nothing; the
    waveform on the next call does, and a held gate does not start it twice."""
    v = SimpleNamespace(wf_events=[(0, 0x00), (4, 0x09), (5, 0x41), (7, 0x43),
                                   (9, 0x40), (12, 0x81)])
    assert sound.note_onsets(v, 0.01, 0.5) == pytest.approx([0.55, 0.62])


def test_the_lag_is_the_middle_of_notes_that_land_a_call_early_or_late():
    a = np.arange(1, 100) * 0.2
    late = np.where(np.arange(99) % 3 == 0, 0.10667, np.where(
        np.arange(99) % 3 == 1, 0.11333, 0.12))
    assert sound.onset_lag([a], [a + late], 0.105) == pytest.approx(0.11333)
    # a note of ours the window does not reach pairs with nothing
    assert sound.onset_lag([a], [a + 0.15], 0.105) is None
    assert sound.onset_lag([a, []], [[], a], 0.0) is None

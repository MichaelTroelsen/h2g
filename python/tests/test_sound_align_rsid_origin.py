"""`sound.align` is handed the right prior for an RSID original.

The prior is `0.02 * startup_lag`: the trace rows by which our first attack
trails the original's. It puts row 0 of both traces at the same instant of the
two renders, which is true of a PSID (the packed player's driver always writes
the chip first on rasterline 2503) and false of an RSID original, whose first
play call falls wherever its own init ends. I_Ball and Mega_Apocalypse read
`aud` .8710 / .9188 at the prior and .9229 / .9507 at the best hop, -15 and +6
hops from it in every 10 s window and in all three solo voices (measured at
9f96d6f, -t 180, scratch C:/t/sound-align-i-ball-mega-apocalypse). The shift is
read from a VICE trace of each side: where the anchor attack's gate rise falls
in it, less the siddump row the same attack was printed on.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import vicetrace                                             # noqa: E402

LINES = vicetrace.PAL_LINES_PER_FRAME


def _v(*attacks):
    return fidelity.Voice(attack_frames=list(attacks))


def _trace(nframes, notes):
    """A VICE trace with each `(voice, ctrl, frame)` written at that frame."""
    samples = [vicetrace.Sample(voices=[vicetrace.VoiceLine() for _ in range(3)])
               for _ in range(int(nframes * LINES))]
    for voice, ctrl, frame in notes:
        for s in samples[int(round(frame * LINES)):]:
            s.voices[voice].ctrl = ctrl
    return samples


def test_the_shift_is_the_difference_of_where_row_zero_falls():
    """I_Ball as measured: the original's voice 1 attacks on row 2 and its gate
    rises at VICE frame 5.28 (row 0 at 3.28); ours attacks on row 8 and rises
    at 9.03 (row 0 at 1.03). The renders sit 2.25 frames closer than the rows
    say, which is the 26 hops `aud` wants against the prior's 41."""
    orig = [_v(389), _v(2, 8, 14), _v(3, 9, 15)]
    ours = [_v(395), _v(8, 14, 20), _v(9, 15, 21)]
    vo = _trace(20, [(1, 0x41, 5.28), (2, 0x41, 5.22)])
    vu = _trace(20, [(1, 0x41, 9.03), (2, 0x41, 9.05)])
    got = fidelity.rsid_origin_shift_frames(orig, ours, vo, vu)
    assert got is not None
    assert abs(got - (-2.25)) < 0.02, got


def test_mega_apocalypse_shifts_the_other_way():
    """The same mechanism with the opposite sign: its original's first gate
    rise is at VICE frame 1.2 (row 1), ours at 9.03 (row 8): +0.83 frames."""
    orig = [_v(), _v(1, 13, 19), _v(193)]
    ours = [_v(), _v(8, 20, 26), _v(200)]
    vo = _trace(20, [(1, 0x41, 1.2)])
    vu = _trace(20, [(1, 0x41, 9.03)])
    got = fidelity.rsid_origin_shift_frames(orig, ours, vo, vu)
    assert abs(got - 0.83) < 0.02, got


def test_a_test_bit_gate_rise_is_not_the_anchor():
    """Chimera: GoatTracker's init writes `$09` (gate under the test bit) to a
    voice on call 0, a rise siddump never prints as an attack. Anchoring on it
    read row 0 a frame early and cost `aud` .0217; the note's own rise at
    frame 9 (row 8) is the anchor."""
    orig = [_v(2), _v(), _v()]
    ours = [_v(8), _v(), _v()]
    vo = _trace(12, [(0, 0x41, 3.04)])
    vu = _trace(12, [(0, 0x09, 8.01), (0, 0x41, 9.03)])
    got = fidelity.rsid_origin_shift_frames(orig, ours, vo, vu)
    assert abs(got - (1.03 - 1.04)) < 0.02, got


def test_no_matching_rise_leaves_the_prior_alone():
    """A trace that never shows the anchor's gate rise says nothing."""
    orig = [_v(2), _v(), _v()]
    ours = [_v(8), _v(), _v()]
    vo = _trace(12, [])
    vu = _trace(12, [(0, 0x41, 9.03)])
    assert fidelity.rsid_origin_shift_frames(orig, ours, vo, vu) is None
    assert fidelity.rsid_origin_shift_frames([_v(), _v(), _v()], ours, vu, vu) is None


def _header(magic):
    h = bytearray(0x7C)
    h[0:4] = magic
    h[4:6] = (2).to_bytes(2, "big")
    h[6:8] = (0x7C).to_bytes(2, "big")
    return bytes(h) + b"\0\0\x60\x00\x60"


def test_only_an_rsid_original_is_shifted(tmp_path, monkeypatch):
    """A PSID's first call is its driver's, at the same line as ours, so VICE is
    never asked; an RSID's is its own init's."""
    ran = []
    monkeypatch.setattr(vicetrace, "run",
                        lambda *a, **k: ran.append(a) or [])
    psid = tmp_path / "p.sid"
    psid.write_bytes(_header(b"PSID"))
    rsid = tmp_path / "r.sid"
    rsid.write_bytes(_header(b"RSID"))
    voices = [_v(2), _v(), _v()]
    assert fidelity.is_rsid(rsid) and not fidelity.is_rsid(psid)
    assert fidelity.rsid_origin_shift_s(psid, psid, 0, 0, voices, voices,
                                        tmp_path, 10) is None
    assert ran == []
    # an RSID is traced (here: a stub returning nothing, so no shift)
    assert fidelity.rsid_origin_shift_s(rsid, psid, 0, 0, voices, voices,
                                        tmp_path, 10) is None
    assert len(ran) >= 1


def test_the_shift_in_seconds_is_frames_of_the_pal_clock(tmp_path, monkeypatch):
    traces = {"orig": _trace(20, [(1, 0x41, 5.28)]),
              "ours": _trace(20, [(1, 0x41, 9.03)])}
    monkeypatch.setattr(
        vicetrace, "run",
        lambda path, secs, st, exe=None, out=None:
            traces["orig" if "r.sid" in str(path) else "ours"])
    rsid = tmp_path / "r.sid"
    rsid.write_bytes(_header(b"RSID"))
    ours = tmp_path / "o.sid"
    ours.write_bytes(_header(b"PSID"))
    orig_v = [_v(), _v(2), _v()]
    ours_v = [_v(), _v(8), _v()]
    got = fidelity.rsid_origin_shift_s(rsid, ours, 0, 0, orig_v, ours_v,
                                       tmp_path, 10)
    assert got is not None
    assert abs(got - (-2.25) * 19656 / 985248.0) < 0.0006, got

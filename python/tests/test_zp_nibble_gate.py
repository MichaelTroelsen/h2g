"""The gated nibble arp's frame model reads a zero-page gate and counter
(Samantha_Fox_Strip_Poker `$EA` / `$E8`).

Opened by aud-gap-samantha-fox-strip-poker (base d89e954, v0.5.721). The
replay-floor hybrid (the original's frame-by-frame register image against ours,
call by call) put the aud gap in FREQUENCY on all three voices, and its octave
flips (voice 1: 77 frames, voice 2: 99, over 300 cents off) in the original's
outer-gate lattice: the player's `DEC $EA / BPL / LDA #4 / STA $EA / RTS` runs
nothing on one frame in five, and the nibble counter `INC $E8` sits behind it.
Its flips therefore fall on frames k % 5 in {1, 2, 4} -- 3 and 2 frames apart --
where our evenly spread half of 10 calls put every flip 0, 2 or 4 calls early
(flips2.py: voice 2 leads -4 x32, -2 x32, 0 x32 over a 108-flip song).

`nibble_gate_phases` / `_nibble_gate_shape` -- the clone-per-residue machinery
Kentilla, Las_Vegas_Video_Poker and Formula_1_Simulator already use -- declined
on two readings a zero-page cell has no byte for: the gate cell's starting
value (`nibble_gate_start`: 0, as `call_phase.zp_entry_gate` already reads it
for `startup_phase`) and the counter's base (`nibble_arp_counter_test`: a
zero-page cell nothing stores to starts at 0, so the first read after the
`INC` is 1), plus the speed counter's first fetch
(`call_phase.zp_speed_first_fetch`, via `nibble_arp_first_fetch`).

Measured at -t 180 --presets --sound (C:/t/aud-gap-samantha-fox-strip-poker/
ab1.md): Samantha aud .9451 -> .9531, tie_agreement .9077 -> .9379, cents
.9261 -> .9340; the corpus byte-hash moves that one file (89 converted, 6
refused, 89 compared). Spellbound has the same two zero-page cells but its
gate reload (10) is no multiple of its octave's 4-step period and its
one-step cycle is ten halves, over `NIBBLE_GATE_MAX_HALVES`: it reads and
declines, and its bytes do not move.
"""
import json
import pathlib
import sys

import pytest

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.detect import detect                                # noqa: E402
from h2g.goatwriter import (NIBBLE_GATE_MAX_HALVES,          # noqa: E402
                            _nibble_gate_shape, _zp_cell_untouched,
                            fixed_arp_up, nibble_arp_counter_test,
                            nibble_arp_first_fetch, nibble_arp_phases,
                            nibble_gate_byte, nibble_gate_phases,
                            nibble_gate_runs, nibble_gate_start,
                            outer_gate_skip)
from h2g.sidfile import load_sid                             # noqa: E402

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")

NAME = "Samantha_Fox_Strip_Poker"
SUBTUNE = 9      # the scored one: PSID startSong 10, build/fidelity.json


def _det(name):
    sid = load_sid(str(CORPUS / f"{name}.sid"))
    return sid, detect(sid, lambda *a: None)


@needs_corpus
def test_the_zero_page_readings():
    sid, det = _det(NAME)
    per = det.arp_nibble_period
    assert per.counter == 0xE8 and (per.on_interval, per.otherwise) == (2, 1)
    assert nibble_gate_byte(sid) is None          # the other readers' None stays
    assert nibble_gate_start(sid) == 0
    assert nibble_arp_counter_test(sid, per)[0] == 1
    assert nibble_arp_first_fetch(sid, det) == 0
    assert outer_gate_skip(sid, SUBTUNE) == 4


@needs_corpus
def test_spellbound_reads_and_declines():
    """Same two zero-page cells; its gate (10) is not a multiple of the
    octave's period (4) and a one-step cycle is ten halves."""
    sid, det = _det("Spellbound")
    per = det.arp_nibble_period
    assert nibble_gate_start(sid) == 0
    base, branch = nibble_arp_counter_test(sid, per)
    assert base == 0                              # a reset, not the untouched cell
    assert all(nibble_gate_runs(r, per.half(0x0C), branch, base, 10) is None
               for r in range(40))
    assert _nibble_gate_shape(sid, det, 0x07, 1, 10, 0) is None
    assert 10 > NIBBLE_GATE_MAX_HALVES


@needs_corpus
def test_a_gate_that_is_an_absolute_cell_keeps_its_byte():
    for name, g0 in (("Formula_1_Simulator", 0), ("Kentilla", 3)):
        sid, _ = _det(name)
        assert nibble_gate_start(sid) == nibble_gate_byte(sid) == g0, name


@pytest.mark.parametrize("extra, want", [
    (b"", True),
    (bytes([0x85, 0xE8]), False),            # STA zp to the counter
    (bytes([0x8D, 0xE8, 0x00]), False),      # STA abs to the same address
    (bytes([0x84, 0xE8]), False),            # STY zp
    (bytes([0xE6, 0xE8]), False),            # a second INC
])
def test_any_other_store_or_second_inc_declines_the_zero_page_counter(extra,
                                                                      want):
    inc = bytes([0xE6, 0xE8])
    data = bytes([0xA5, 0xE8, 0x29, 0x01]) + inc + extra
    assert _zp_cell_untouched(data, 0xE8, inc) is want


def _trace_check(seconds):
    """(agree, disagree, notes) of the frame model over every two-valued
    arpeggio note of the scored subtune: the gate cell starts at
    `nibble_gate_start`, a skipped call holds the frame before it, the
    counter steps on a passing call from `nibble_arp_counter_test`'s base."""
    sid, det = _det(NAME)
    per = det.arp_nibble_period
    base, branch = nibble_arp_counter_test(sid, per)
    gate, g0 = outer_gate_skip(sid, SUBTUNE), nibble_gate_start(sid)
    n = seconds * 50
    skip, pidx, v, p = [], [], g0, 0
    for _ in range(n):
        v = (v - 1) & 0xFF
        pidx.append(p)
        if v >= 0x80:
            v = gate
            skip.append(True)
        else:
            skip.append(False)
            p += 1
    tr = fidelity.run_siddump(CORPUS / f"{NAME}.sid", seconds, SUBTUNE)

    def timeline(ev):
        out, cur, ev = [None] * n, None, sorted(ev)
        k = 0
        for f in range(n):
            while k < len(ev) and ev[k][0] <= f:
                cur = ev[k][1]
                k += 1
            out[f] = cur
        return out
    agree = disagree = notes = 0
    for voice in tr:
        fq, wf = timeline(voice.freq_events), timeline(voice.wf_events)
        starts = [f for f in range(1, n) if wf[f] is not None and wf[f] & 1
                  and not ((wf[f - 1] or 0) & 1)] + [n]
        for a, b in zip(starts, starts[1:]):
            e = a
            while e < b and (wf[e] or 0) & 1:
                e += 1
            vals = set(fq[a:e])
            if len(vals) != 2 or skip[a]:
                continue
            b0 = fq[a]
            o = (vals - {b0}).pop()
            ratio = max(b0, o) / min(b0, o)
            if ratio < 1.05:
                continue                    # a two-valued vibrato
            mask = (per.on_interval if abs(ratio - 2) < 0.02
                    else per.otherwise)
            notes += 1
            prev = False
            for f in range(a + 1, e):
                if not skip[f]:
                    prev = fixed_arp_up(mask, branch, base + pidx[f])
                if (fq[f] != b0) == prev:
                    agree += 1
                else:
                    disagree += 1
    return agree, disagree, notes


@needs_corpus
@needs_siddump
def test_the_frame_model_is_re_measured_against_the_original():
    """Every frame after every arpeggio attack of subtune 9 in the original
    against `nibble_gate_frames`' clock: 3344 agree and 0 disagree over 409
    notes at 90 s (2024/0 over 258 at 60 s), measured at v0.5.721."""
    agree, disagree, notes = _trace_check(60)
    assert disagree == 0 and agree >= 2000 and notes >= 250, (
        agree, disagree, notes)


def _converted():
    import h2g.convert as C
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text())
    opts = fidelity._preset_opts(doc, f"{NAME}.sid")
    got, lines = {}, []
    real = C.build_sng

    def spy(sid, det, tracks, patterns, **kw):
        got["tracks"] = [list(t) for t in tracks]
        got["patterns"] = [list(p) for p in patterns]
        got["gate_skip"] = kw.get("gate_skip")
        return real(sid, det, tracks, patterns, **kw)
    C.build_sng = spy
    try:
        sng = C.convert(str(CORPUS / f"{NAME}.sid"), log=lines.append, **opts)
    finally:
        C.build_sng = real
    return sng, got, lines


@needs_corpus
def test_the_conversion_clones_the_gated_records_by_residue():
    if not (PYTHON_ROOT.parent / "presets.json").exists():
        pytest.skip("presets.json not present")
    _, got, lines = _converted()
    sid, det = _det(NAME)
    gate = nibble_gate_phases(sid, det, got["tracks"], got["patterns"],
                              got["gate_skip"])
    arp = nibble_arp_phases(sid, det, got["tracks"], got["patterns"])
    assert gate and set(gate) == set(arp)
    assert got["gate_skip"] == 4
    plan = [m for m in lines if m.startswith("gate phase split:")
            and "clone(s) [" in m]
    assert plan, [m for m in lines if "split" in m]


@needs_corpus
def test_the_frame_model_is_off_when_the_cell_has_no_start(monkeypatch):
    """The seam: with the zero-page start unread, the walk is empty and the
    conversion is the evenly spread one it was."""
    sid, det = _det(NAME)
    import h2g.goatwriter.arpeggio as A
    monkeypatch.setattr(A, "nibble_gate_start", lambda sid: None)
    assert nibble_gate_phases(sid, det, [[0xFF]] * 3, [[0xFF] * 4], 4) == {}

"""International_Karate's aud deficit is the packed call clock, not a voice.

`-S10` asks gt2reloc for 19656 / 10 = 1965.6 cycles a call; the CIA latch is an
integer, so the stub carries 1965 (a 1966-cycle call) and every call comes
0.0203% late: 36 ms over 180 s, invisible to every siddump column. Measured at
v0.5.704, `-t 180 --sound`: the rendered voice-2 attacks sit 116 ms behind the
original's at 0-10 s and 148 ms at 170-180 s, voice 2's aud falls .93 -> .81,
and the whole-file aud/loud read .9100/.9644 against .9227/.9723 once the
average period is exact (voices .8834/.8708/.8977 -> .8950/.9051/.9148).
`call_rate.exact_clock` points the play entry at a trampoline that alternates
the latch so `multiplier` calls span exactly `period` cycles.

The test executes the trampoline's own bytes (the ten opcodes it uses) and
counts the cycles the latches it writes add up to, so no constant in it was
tuned: the total is `multiplier` x 19656 / `multiplier`, to the cycle.
"""
import pathlib
import struct
import sys
from fractions import Fraction

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import call_rate as C                                        # noqa: E402
import fidelity as F                                         # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[2]
needs_gt2reloc = pytest.mark.skipif(
    not pathlib.Path(F.GT2RELOC).exists(), reason="no gt2reloc on this machine")


def packed(multiplier: int, load: int = 0x1000, body: int = 64) -> bytes:
    """A gt2reloc-shaped PSID at `-S<multiplier>`: header, stub, `JMP init`,
    `JMP play`, filler."""
    h = bytearray(0x7C)
    h[0:4] = b"PSID"
    latch = 0x4CC7 // multiplier
    struct.pack_into(">HHHHHHHI", h, 4, 2, 0x7C, 0, load, load + 3, 1, 1,
                     0xFFFFFFFF)
    s = bytearray(C.STUB)
    s[1], s[6] = latch & 0xFF, latch >> 8
    return (bytes(h) + bytes([load & 0xFF, load >> 8]) + bytes(s)
            + b"\x4C\x00\x20" * 2 + b"\xEA" * body)


def run_trampoline(b: bytes, calls: int, onward: int | None = None) -> list[int]:
    """Execute the play entry `calls` times; the latch (lo, hi) pairs it
    writes to $DC04/$DC05, as `latch + 1` cycles each."""
    off = int.from_bytes(b[6:8], "big")
    load = b[off] | b[off + 1] << 8
    mem = bytearray(0x10000)
    mem[load:load + len(b) - off - 2] = b[off + 2:]
    play = int.from_bytes(b[0x0C:0x0E], "big")
    cycles: list[int] = []
    for _ in range(calls):
        pc, a, c = play, 0, 0
        lo = hi = None
        while True:
            op = mem[pc]
            if op == 0xAD:                      # LDA abs
                a = mem[mem[pc + 1] | mem[pc + 2] << 8]; pc += 3
            elif op == 0x18:                    # CLC
                c = 0; pc += 1
            elif op == 0x69:                    # ADC #
                t = a + mem[pc + 1] + c; a, c = t & 0xFF, t >> 8; pc += 2
            elif op == 0xC9:                    # CMP #
                c = int(a >= mem[pc + 1]); pc += 2
            elif op == 0x90:                    # BCC
                pc += 2 + (0 if c else mem[pc + 1])
            elif op == 0xE9:                    # SBC #
                t = a - mem[pc + 1] - (1 - c); a, c = t & 0xFF, int(t >= 0); pc += 2
            elif op == 0x8D:                    # STA abs
                addr = mem[pc + 1] | mem[pc + 2] << 8
                if addr == 0xDC04:
                    lo = a
                elif addr == 0xDC05:
                    hi = a
                else:
                    mem[addr] = a
                pc += 3
            elif op == 0xA9:                    # LDA #
                a = mem[pc + 1]; pc += 2
            elif op == 0x4C:                    # JMP abs: on to the player
                assert onward is None or (mem[pc + 1] | mem[pc + 2] << 8) == onward
                break
            else:
                raise AssertionError(f"unexpected opcode {op:#x} at {pc:#x}")
        cycles.append((lo | hi << 8) + 1)
    return cycles


@pytest.mark.parametrize("multiplier", [5, 10, 11, 17])
def test_the_trampoline_spends_exactly_the_original_period(multiplier):
    got = C.retime_packed(packed(multiplier), [C.PAL_FRAME], multiplier)
    cycles = run_trampoline(got, 5 * multiplier, 0x1003)
    assert sum(cycles) == 5 * C.PAL_FRAME
    assert sum(cycles[:multiplier]) == C.PAL_FRAME
    assert set(cycles) == {C.PAL_FRAME // multiplier,
                           C.PAL_FRAME // multiplier + 1}
    assert C.packed_call_period(got, 0) == Fraction(C.PAL_FRAME, multiplier)


def test_stub_alone_is_off_by_a_fifth_of_a_percent_at_s10():
    """What gt2reloc's own stub does: 1966 cycles a call, 0.0203% slow."""
    b = packed(10)
    assert C.packed_call_period(b, 0) == 1966
    assert 1 - Fraction(C.PAL_FRAME, 10 * 1966) == pytest.approx(0.000203, abs=1e-6)


@pytest.mark.parametrize("multiplier", [1, 2, 3, 4, 6, 7, 9, 12])
def test_a_multiplier_that_divides_the_period_keeps_gt2relocs_bytes(multiplier):
    assert C.PAL_FRAME % multiplier == 0
    b = packed(multiplier)
    assert C.retime_packed(b, [C.PAL_FRAME], multiplier) == b


def test_an_unread_original_rate_is_left_alone():
    b = packed(10)
    assert C.retime_packed(b, [None], 10) == b


def test_a_second_pass_changes_nothing():
    once = C.retime_packed(packed(10), [C.PAL_FRAME], 10)
    assert C.retime_packed(once, [C.PAL_FRAME], 10) == once


@needs_corpus
@needs_gt2reloc
def test_international_karate_packs_to_the_originals_exact_clock(tmp_path):
    import json
    sid = CORPUS / "International_Karate.sid"
    doc = json.loads((REPO / "presets.json").read_text(encoding="utf-8"))
    opts = F._preset_opts(doc, sid.name)
    sng, _ = F.legalise_restarts(convert(str(sid), log=lambda m: None, **opts))
    (tmp_path / "plain").mkdir()
    out = F.pack_sid(sng, tmp_path, F.GT2RELOC, 10, original=sid)
    assert out is not None
    plain = F.pack_sid(sng, tmp_path / "plain", F.GT2RELOC, 10)
    assert plain is not None and plain.read_bytes() != out.read_bytes()
    row = F.call_rate_compare(sid, out, 0, 0, 10)
    assert row["call_rate"] == 1.0
    assert row["our_tick_hz"] == row["orig_call_hz"] == pytest.approx(50.125, abs=1e-3)
    onward = int.from_bytes(plain.read_bytes()[0x0C:0x0E], "big")
    assert sum(run_trampoline(out.read_bytes(), 10, onward)) == C.PAL_FRAME

"""The accumulate engine's vibrato carry (`goatwriter.lo_phase.PulseLoSim`).

Hunter_Patrol record 0 (rate $40, +5 vibrato byte 4, effect $08) was declined
by `lo_params`: its `ADC rate` is not exact. The note-state load leaves the
carry clear only for a zero +5 byte; with a vibrato byte the block at `$A154`
folds the play-call counter (`$A426`, one `INC` at the play address, image 30)
to 0 1 2 3 3 2 1 0, and on a call where the fold is 0 and the voice's note
byte `& $1F` reaches 8 (`CMP #$08`) `LDY cnt / DEY / BMI` leaves the CMP's
carry set, so the step is rate + 1 (`detect._pulse_lo_vib_carry`).

MEASURED against the original's own trace (siddump, 180 s): voice 0 at call
919 (A426 = 950, fold 0) steps 1002 -> 811 = +$40 +1 -$100, and at 920 steps
+65 again, where the notes before it (duration 2) step a plain +$40. The note
byte's duration field is the event's length in rows less one (`_NoteDur`).
The record's widths at note fetch on voice 0 in that trace -- frames 865,
883, 946, 964, 1000, 1027, 1081: $3AA $3EA $372 $3B2 $338 $3BF $30C -- are
what the walk plans only with the carry ($3BF and $338 are off the $40 lattice
the exact step stays on).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pulse_phase import _corpus_and_presets  # noqa: E402

from h2g.goatwriter import PulseLoSim  # noqa: E402
from h2g.patterns import _NoteDur  # noqa: E402

CARRY = (30, 7, 4, 8, (17, 17, 1))        # Hunter_Patrol's `pulse_lo_carry`


def test_the_carry_is_the_folded_counter_zero_on_a_long_enough_note():
    sim = PulseLoSim(0x3AA, 0x40, CARRY)
    folds = {}
    for frame in range(16):
        folds[frame] = [sim.carry_for(frame, dur) for dur in (7, 8, 31)]
    for frame in range(16):
        counter = (30 + frame + 1) & 7          # the INC happens first
        zero = counter in (0, 7)
        assert folds[frame] == ([0, 1, 1] if zero else [0, 0, 0]), frame


def test_a_step_adds_the_carry_once_and_keeps_the_high_nibble():
    sim = PulseLoSim(0x3EA, 0x40, CARRY)
    sim.pending_carry = 1
    sim.advance(1)
    assert sim.width == 0x32B              # $EA + $40 + 1 wraps, $3xx stays
    sim.advance(1)                         # the carry was spent
    assert sim.width == 0x36B
    exact = PulseLoSim(0x3EA, 0x40)
    assert not exact.VIB_CARRY and exact.carry_for is not None
    exact.advance(1)
    assert exact.width == 0x32A


def _rows(fetches):
    """(pass, pos, row, kind, instr, fetch) rows, one per tick."""
    return [(0, 0, r, "note", 1, f) for r, f in enumerate(fetches)]


def test_the_duration_field_is_the_rows_to_the_next_fetch_less_one():
    pattern = [True] + [False] * 8 + [True, False, False, True]
    it = _NoteDur(_rows(pattern), 5)
    got = [(next(it)[2], it.last_dur) for _ in pattern]
    assert [d for _, d in got] == [8] * 9 + [2] * 3 + [0]


def test_a_row_before_the_first_fetch_has_the_images_duration():
    it = _NoteDur(_rows([False, False, True, False]), 17)
    seen = [(next(it)[2], it.last_dur) for _ in range(4)]
    assert [d for _, d in seen] == [17, 17, 1, 1]


def _hunter():
    corpus, doc = _corpus_and_presets()
    path = corpus / "Hunter_Patrol.sid"
    if not path.exists():
        pytest.skip("Hunter_Patrol not in the corpus here")
    return path, doc


def test_detect_reads_the_carry_off_the_player_bytes():
    from h2g.detect import detect
    from h2g.sidfile import load_sid
    path, _ = _hunter()
    det = detect(load_sid(str(path)), lambda *a, **k: None)
    assert det.pulse_lo_carry == CARRY


def test_a_player_that_resets_its_frame_counter_is_not_read():
    """Zoids zeroes its counter on the reset path at the first call, a phase
    this model does not carry: no carry, and its record keeps declining."""
    from h2g.detect import detect
    from h2g.sidfile import load_sid
    corpus, _ = _corpus_and_presets()
    path = corpus / "Zoids.sid"
    if not path.exists():
        pytest.skip("Zoids not in the corpus here")
    det = detect(load_sid(str(path)), lambda *a, **k: None)
    assert det.pulse_lo_carry == ()


def test_hunter_record_0_opens_its_notes_on_the_widths_the_player_does():
    import fidelity
    from h2g.convert import convert
    from h2g.goatwriter import pulse
    path, doc = _hunter()
    seen: list = []
    real = pulse._lo_phase.lo_phase_block

    def spy(base, num, want, width, rate, multiplier, grid=1):
        if num == 1:
            seen.append(set(w for (w, _d) in want))
        return real(base, num, want, width, rate, multiplier, grid)

    pulse._lo_phase.lo_phase_block = spy
    try:
        opts = fidelity._preset_opts(doc, "Hunter_Patrol.sid")
        convert(str(path), log=lambda m: None, **{
            **opts, "pulse_phase": True, "pulse_lo_phase": True})
    finally:
        pulse._lo_phase.lo_phase_block = real
    assert seen, "instrument 1 (record 0) was not laid"
    for w in (0x3AA, 0x3EA, 0x372, 0x3B2, 0x338, 0x3BF, 0x30C):
        assert w in seen[0], hex(w)

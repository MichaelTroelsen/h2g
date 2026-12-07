"""Mozart's nibble arpeggio alternates once per COUNTER STEP, not once a frame
(`below-99-mozart`, measured at 7516e50; figures historical).

Mozart's arp block (`$0B05`) is the nibble dialect with a constant mask:

    LDA $0C3C / LSR x4 / STA $0B1B      ; the record's nibble -> the SBC operand
    LDA $0C3E / AND #$01 / BNE plain    ; the counter's parity picks the half

`detect.nibble_arp_period` read no period code there (the other nibble files
store a mask over the `AND` operand; Mozart's is an immediate), so every
record kept the one-frame half: at -S2 the converter toggled the interval
every 2 calls. The counter `$0C3E` is stepped by `INC` at `$0834`, behind the
outer gate `$0829 DEC $0C33 / BPL` (reload 2: two passing calls in three), so
a half is ONE PASSING CALL, 1.5 frames, and where the half sits in the note is
fixed by the counter's parity on the attack (reset to 0 by the new-song call,
the first row fetched on that call -- no inner speed gate to read a first
fetch off).

Measured, `fidelity.py -t 180 --presets --sound`, Mozart, before -> after:
tiefr 49% -> 97%, cents 93% -> 99%, vib (reversal ratio) 1.61x -> 1.28x, tie
2.05x -> 1.03x, aud .9314 -> .9340; melody, retrig, wave, adsr, gate, ctrl,
pphase unmoved; slides 15699 -> 15803 and travel 1.28x -> 1.29x moved the
wrong way (the vibrato of voice 0 now shows on frames the old per-frame
toggle overwrote; see the run record). The corpus byte-hash under presets
moves Mozart.sid and nothing else.
"""
from __future__ import annotations

import json
import sys
import warnings
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from corpus import CORPUS, needs_corpus  # noqa: E402

PRESETS = Path(__file__).resolve().parent.parent.parent / "presets.json"
BNE = 0xD0


def _mozart():
    path = CORPUS / "Mozart.sid"
    if not path.exists():
        pytest.skip("Mozart.sid not in the corpus here")
    from h2g.detect import detect
    from h2g.sidfile import load_sid
    sid = load_sid(str(path))
    return sid, detect(sid, lambda *a, **k: None)


@needs_corpus
def test_the_constant_mask_block_reads_as_one_counter_step_a_half():
    sid, det = _mozart()
    per = det.arp_nibble_period
    assert per is not None
    assert per.counter == 0x0C3E
    assert per.interval < 0                      # no record is "the interval"
    assert {per.half(n) for n in range(16)} == {1}


@needs_corpus
def test_the_counter_is_read_with_its_reset_and_the_first_row_on_call_zero():
    from h2g.goatwriter import nibble_arp_counter_gated
    from h2g.goatwriter import arpeggio as A
    sid, det = _mozart()
    assert nibble_arp_counter_gated(sid, det.arp_nibble_period)
    assert A.nibble_arp_counter_test(sid, det.arp_nibble_period) == (0, BNE)
    assert A.nibble_arp_first_fetch(sid, det) == 0
    # Only the nibble dialect's helper supplies it: the speed-gate reading
    # the other players use finds no inner gate in this file.
    assert A.fixed_arp_first_fetch(sid, det) is None


@needs_corpus
def test_a_half_is_three_calls_at_s2_not_two():
    from h2g.goatwriter import nibble_arp_half_calls
    sid, det = _mozart()
    # one passing call = 1.5 frames = 3 calls of a 2-calls-a-frame player
    for nibble in (3, 5, 12):
        assert nibble_arp_half_calls(sid, det, nibble, 2, 2) == 3


def _per_call_offsets(song, instrument_number, calls):
    """The relative note a nibble record's wavetable plays on each call."""
    import songview as S
    ins = song.instruments[instrument_number - 1]
    out, cur = [], 0
    for _idx, left, right, kind, _m, first, last in S.wave_program(
            song, ins.wave_ptr):
        if kind == "wave":
            if right == 0x80:
                pass                         # absolute C-0: "no note change"
            elif right == 0:
                cur = 0
            else:
                cur = right - 0x80
            out += [cur] * (last - first + 1)
        elif kind == "delay":
            out += [cur] * (last - first + 1)
        else:
            break
    return out[:calls]


def _convert_sng():
    import fidelity as F
    from h2g import convert as C
    if not PRESETS.exists():
        pytest.skip("presets.json not found")
    doc = json.loads(PRESETS.read_text(encoding="utf8"))
    opts = F._preset_opts(doc, "Mozart.sid")
    opts["pack"] = False
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        blob = C.convert(str(CORPUS / "Mozart.sid"),
                         log=lambda *a, **k: None, **opts)
    import songview as S
    return S.parse_sng(blob)


@needs_corpus
def test_the_minus_five_record_holds_each_half_for_the_originals_calls():
    """Record `08` (nibble 5, instrument 7). The original's note on voice 1
    reads, a frame at a time from the attack, F F F C C F (C = five semitones
    down: siddump `22D0 (C-5 BC)` at +3 and `2E72 (F-5 C1)` at +5, every
    note, 1534 of 1534 same-frame ties at lag 7). A call-pair frame samples
    its LAST call, so in calls the up half runs 6 calls, the lowered half 4
    and the note is back up on call 11 -- not the per-frame toggle
    `0 0 -5 -5 0 0 -5 -5 ...` the unphased two-call half gave."""
    song = _convert_sng()
    assert song.instruments[6].name.startswith("08:")
    got = _per_call_offsets(song, 7, 12)
    assert got == [0] * 6 + [-5] * 4 + [0] * 2, got


@needs_corpus
def test_no_nibble_record_still_toggles_every_frame():
    """No Mozart arpeggio record alternates on a two-call period any more."""
    song = _convert_sng()
    for number, ins in enumerate(song.instruments, 1):
        eff = ins.effect_byte
        if not eff or not eff & 0x04 or eff >> 4 == 0:
            continue
        offs = _per_call_offsets(song, number, 12)
        runs, last = [], None
        for o in offs:
            if o == last:
                runs[-1] += 1
            else:
                runs.append(1)
                last = o
        assert max(runs) >= 3, (ins.name, offs)


@needs_corpus
def test_the_other_nibble_players_keep_their_period_codes():
    """Only Mozart reads through the new spelling (census over the corpus at
    7516e50: 12 files with a period code, 1 constant mask)."""
    from h2g.detect import detect
    from h2g.sidfile import load_sid
    for name in ("Warhawk.sid", "International_Karate.sid",
                 "Formula_1_Simulator.sid", "Proteus.sid"):
        path = CORPUS / name
        if not path.exists():
            continue
        det = detect(load_sid(str(path)), lambda *a, **k: None)
        per = det.arp_nibble_period
        assert per is not None and per.interval >= 0, name

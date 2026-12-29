"""A NAMED gate-clear record closes its gate on call 1, with the pitch.

`gate_off_firstwave_instruments` opens a named record's gate on call 1, the
call its frequency lands. A record whose own waveform has the gate CLEAR
(Chimera `$BF05`, waveform `$10`) kept writing that byte on the init call, so
it shut the gate a call BEFORE the pitch and the note before it sounded a
frame short: on Chimera's voice 1 the gate-on edges sat at lag 6 and the
gate-off edges at 5 (tests/test_gate_clear_record.py's one-lag pin failed
under the key). `fetch_gate_firstwave` gives such a record `$FF` -- the
player's per-fetch mask write and no waveform -- so its first wavetable entry
closes the gate.
"""
import json
import pathlib
import sys
import warnings

import pytest

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import (GATE_ON_NO_WAVE,                 # noqa: E402
                            fetch_gate_firstwave)
from h2g.goatwriter.constants import GATETIMER_LEGATO        # noqa: E402
from h2g.goatwriter.wave_eor import program_waves            # noqa: E402

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")
needs_gt2reloc = pytest.mark.skipif(
    not pathlib.Path(fidelity.GT2RELOC).exists(),
    reason="no gt2reloc on this machine")

PRESETS = PYTHON_ROOT.parent / "presets.json"
# Every number the preset key can name: the gate-clear record and all the rest.
EVERY = tuple(range(1, 63))
RECORD_8_ADSR = 0xBF05
# The regate ranges, original frames, subtune 0, voice 1.
RANGES = ((5618, 5888), (6194, 6464), (8210, 8354), (8498, 8624))


def test_only_a_plain_gate_clear_byte_over_a_gate_clear_program_moves():
    closes, opens = [(0x10, 0x00)], [(0x11, 0x00)]
    assert fetch_gate_firstwave(0x10, 0x10, closes, 1) == GATE_ON_NO_WAVE
    # The program would leave the gate open, or does not open on a waveform.
    assert fetch_gate_firstwave(0x10, 0x10, opens, 1) == 0x10
    assert fetch_gate_firstwave(0x10, 0x10, [(0x02, 0x00)], 1) == 0x10
    assert fetch_gate_firstwave(0x10, 0x10, closes, 0) == 0x10
    assert fetch_gate_firstwave(0x10, 0x10, None, 1) == 0x10
    # The test-bit spellings keep their byte; so does a gated record.
    assert fetch_gate_firstwave(0x18, 0x10, closes, 1) == 0x18
    assert fetch_gate_firstwave(0x40, 0x41, closes, 1) == 0x40


def test_the_no_wave_byte_is_not_read_as_a_waveform():
    assert program_waves([(0x10, 0x00)], 1, 3, GATE_ON_NO_WAVE) == [0, 0x10,
                                                                    0x10]


def _keyed_chimera():
    if not PRESETS.exists():
        pytest.skip("presets.json not generated")
    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        opts = fidelity._preset_opts(doc, "Chimera.sid")
    opts["gate_off_firstwave_instruments"] = EVERY
    return convert(str(CORPUS / "Chimera.sid"), log=lambda m: None, **opts)


def _edges(voice, n, on):
    wf = fidelity.register_timeline(voice.wf_events, n)
    return [f for f in range(1, n)
            if bool(wf[f] & 1) is on and bool(wf[f - 1] & 1) is not on]


@needs_corpus
def test_chimeras_named_gate_clear_record_writes_no_waveform_on_init():
    song = songview.parse_sng(_keyed_chimera())
    clear = [i for i in song.instruments
             if (i.ad << 8 | i.sr) == RECORD_8_ADSR]
    assert clear
    for ins in clear:
        assert ins.firstwave == GATE_ON_NO_WAVE, ins
        assert ins.gatetimer & GATETIMER_LEGATO, ins


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_keyed_voice_1_gates_on_and_off_at_one_lag(tmp_path):
    seconds, n = 180, 180 * 50
    orig = fidelity.run_siddump(CORPUS / "Chimera.sid", seconds, 0, calls=1)
    packed = fidelity.pack_sid(_keyed_chimera(), tmp_path)
    assert packed is not None and packed.exists()
    ours = fidelity.run_siddump(packed, seconds, 0, calls=1)
    lags = set()
    for on in (True, False):
        o_all, u_all = _edges(orig[1], n, on), _edges(ours[1], n, on)
        for a, b in RANGES:
            lo = a if on else a - 3
            o = [f for f in o_all if lo <= f <= b]
            u = [f for f in u_all if lo <= f <= b + 8]
            assert len(o) >= 8 and len(u) == len(o), (on, a, b, o, u)
            lags |= {y - x for x, y in zip(o, u)}
    assert lags == {6}, lags

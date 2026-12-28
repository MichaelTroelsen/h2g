"""`testbit_firstwave`: `aligned_firstwave` with a silent note-init frame.

`aligned_firstwave`'s init call writes the new record's waveform with the gate
clear while the pitch is still the old note's. This spells the same call with
no waveform: the test bit, the record's own sync and ring bits, gate clear.
The gate, the gatetimer trim and the wavetable are `aligned_firstwave`'s.

On Rasputin with `max_hard_restart`, 180 s: gate .742 -> .897, sync .81 ->
.999 (historical, v0.5.761). The scorer half is `fidelity._ctrl_stats`
forgiving that frame as it forgives `$09`, but only where it is our own init
frame and silent.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import silent_gate_off_firstwave        # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
COMMANDO = REPO_ROOT / "Commando.sid"


def _records(sng: bytes) -> list[int]:
    """Byte offsets of every instrument record (25 bytes each)."""
    pos = songview.HEADER_LEN
    subtunes = sng[pos]
    pos += 1
    for _ in range(subtunes * 3):
        pos += sng[pos] + 2
    count = sng[pos]
    return [pos + 1 + k * 25 for k in range(count)]


def _quiet(sid, **kw) -> bytes:
    return convert(str(sid), log=lambda m: None, **kw)


def test_the_byte_keeps_sync_and_ring_and_drops_waveform_and_gate():
    assert silent_gate_off_firstwave(0x41) == 0x08
    assert silent_gate_off_firstwave(0x43) == 0x0A
    assert silent_gate_off_firstwave(0x15) == 0x0C
    assert silent_gate_off_firstwave(0x17) == 0x0E
    assert silent_gate_off_firstwave(0x88) == 0x08


def test_off_by_default_changes_no_byte():
    assert _quiet(COMMANDO, testbit_firstwave=False) == _quiet(COMMANDO)


def _against_aligned(sid, **kw) -> list[tuple[int, int]]:
    """The (aligned, testbit) firstwave pairs that differ; nothing else does."""
    aligned = _quiet(sid, aligned_firstwave=True, **kw)
    got = _quiet(sid, testbit_firstwave=True, **kw)
    assert len(aligned) == len(got)
    fw = [r + 8 for r in _records(aligned)]
    diff = [i for i, (a, b) in enumerate(zip(aligned, got)) if a != b]
    assert set(diff) <= set(fw), "only firstwave bytes move"
    # Every aligned gate-off waveform byte moves, and no other.
    moved = [(aligned[i], got[i]) for i in fw
             if aligned[i] & 0xF0 and aligned[i] < 0xFE and not aligned[i] & 1]
    assert len(moved) == len(diff)
    return moved


def test_it_implies_aligned_and_moves_only_the_firstwave_byte():
    moved = _against_aligned(COMMANDO)
    assert moved, "no record was respelled; proves nothing"
    assert all(b == 0x08 | (a & 0x06) for a, b in moved), moved
    assert (_quiet(COMMANDO, testbit_firstwave=True, no_test_restart=True)
            == _quiet(COMMANDO, testbit_firstwave=True))


@needs_corpus
def test_rasputin_keeps_its_records_sync_and_ring():
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, "Rasputin.sid"),
                max_hard_restart=True)
    for key in ("aligned_firstwave", "testbit_firstwave"):
        opts.pop(key, None)
    moved = _against_aligned(CORPUS / "Rasputin.sid", **opts)
    assert {b for _, b in moved} == {0x08, 0x0A, 0x0C}
    assert all(b == 0x08 | (a & 0x06) for a, b in moved), moved


# -- the scorer --------------------------------------------------------------


def _wv(events, attacks=()):
    return [fidelity.Voice(wf_events=list(events),
                           attack_frames=list(attacks)),
            fidelity.Voice(), fidelity.Voice()]


ORIG = _wv(((0, 0x40),))


@pytest.mark.parametrize("byte", (0x08, 0x0A, 0x0C))
def test_our_silent_init_frame_is_not_charged(byte):
    ours = _wv(((0, 0x40), (3, byte), (4, 0x41)), attacks=(4,))
    got = fidelity.ctrl_bits_compare(ORIG, ours, 10, 0)
    assert got["our_test_firstwave_frames"] == 1
    assert got["our_test_frames"] == 0


@pytest.mark.parametrize("events,attacks", (
    # No attack of ours on the next frame.
    (((0, 0x40), (3, 0x08), (4, 0x40)), ()),
    (((0, 0x40), (3, 0x08), (5, 0x41)), (5,)),
    # The same byte was already there: a held test bit, not an init call.
    (((0, 0x40), (2, 0x08), (4, 0x41)), (4,)),
    # A waveform selected: not silent by this rule.
    (((0, 0x40), (3, 0x48), (4, 0x41)), (4,)),
))
def test_any_other_gate_clear_test_frame_is_charged(events, attacks):
    got = fidelity.ctrl_bits_compare(ORIG, _wv(events, attacks), 10, 0)
    assert got["our_test_firstwave_frames"] == 0
    assert got["our_test_frames"] >= 1


@pytest.mark.parametrize("lag", (0, 2))
def test_a_frame_where_the_original_sets_test_too_is_agreement(lag):
    """Thundercats voice 3: both sides write `40 08 81`. Clearing ours would
    charge us the original's own bit."""
    orig = _wv(((0, 0x40), (3, 0x08), (4, 0x81)))
    ours = _wv(((0, 0x40), (3 + lag, 0x08), (4 + lag, 0x81)),
               attacks=(4 + lag,))
    got = fidelity.ctrl_bits_compare(orig, ours, 10, lag)
    assert got["our_test_firstwave_frames"] == 0
    assert got["orig_test_frames"] == got["our_test_frames"] == 1
    assert got["ctrl"] == 1.0

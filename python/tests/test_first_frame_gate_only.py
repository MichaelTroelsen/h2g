"""A `+2` of gate alone (`$01`..`$0F`, bit 0 set) has a frame 0, and it is `$E0 | +2`.

Tarzan's record 05 (`+2 $01`, effect `$44`, voice 2's drum, 72 hits in the
first 180 s of subtune 0) plays on the ORIGINAL, from the note's frame e:

    e      wf $01  pitch = the played note   (gate alone: AD/SR written, a gate edge)
    e+1    wf $15  pitch = fixed $3426        (the attack)
    e+2    wf $01  pitch = the played note

`_first_frame_entry` said a `+2` below `$10` has no frame 0 and dropped the
entry, on the strength of the `$00` case (no gate, so siddump sees no edge and
calls the SECOND frame the onset). That is true only of `$00` and the even
`$02`-`$0E`; a `+2` with bit 0 set carries the gate, the player writes it, and
`_wave_byte` already spells it `$E0 | +2`. Dropped, the wave program opened on
the attack and ours read `15 @3429, 01 @045A` where the original reads
`01 @045A, 15 @3426`: the click one frame early on all 72 hits
(`onset_timing_early` 67, `ctrl` .925, aud .9391 at v0.5.724; after, 0 early,
.970, .9423).

Own file: reads no shared fixture. Short-circuit it by making
`_first_frame_entry` return `not written and bool(wave & 0xF0)` again.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter.primitives import (_first_frame_entry,   # noqa: E402
                                       _first_frame_lead)
from songview import parse_sng                                # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
TARZAN = "Tarzan.sid"


def test_a_gate_alone_waveform_has_a_first_frame_entry():
    for wave in range(0x01, 0x10, 2):
        assert _first_frame_entry(wave), hex(wave)
        left, right = _first_frame_lead(wave)
        assert left == [0xE0 | wave] and right == [0x00], hex(wave)


def test_a_waveform_with_no_gate_has_none():
    # $00: no waveform and no gate, no edge for siddump to name (the old rule).
    for wave in range(0x00, 0x10, 2):
        assert not _first_frame_entry(wave), hex(wave)
        assert _first_frame_lead(wave) == ([], []), hex(wave)


def test_every_waveform_from_10_up_is_unchanged():
    for wave in range(0x10, 0x100):
        assert _first_frame_entry(wave), hex(wave)
        assert _first_frame_lead(wave) == ([wave], [0x00]), hex(wave)
    # a multispeed frame is `multiplier` calls: the entry, then one delay
    assert _first_frame_lead(0x41, multiplier=3) == ([0x41, 1], [0x00, 0x80])
    assert _first_frame_lead(0x01, multiplier=3) == ([0xE1, 1], [0x00, 0x80])


def test_no_test_restart_still_removes_the_entry():
    assert not _first_frame_entry(0x01, written=True)
    assert _first_frame_lead(0x01, written=True) == ([], [])


@needs_corpus
def test_tarzan_record_05_opens_on_its_own_gate_alone_frame():
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, TARZAN)
    opts["pack"] = False
    song = parse_sng(convert(str(CORPUS / TARZAN), log=lambda m: None, **opts))
    ins = next(i for i in song.instruments if i.name.startswith("07:"))
    wtbl = song.tables["WTBL"]
    prog = []
    at = ins.wave_ptr - 1
    while wtbl[at][0] != 0xFF:
        prog.append((wtbl[at][0], wtbl[at][1]))
        at += 1
    # frame 0 gate alone at the played note, the attack at the fixed pitch,
    # then gate alone again
    assert [p[0] for p in prog] == [0xE1, 0x15, 0xE1], prog
    assert prog[0][1] == 0x00 and prog[2][1] == 0x00

"""Formula_1_Simulator: the player kills AD/SR at the note end, so the record keeps Goattracker's hard restart.

The original's note-end routine (`$C18A`) runs on every voice three frames
before the next note: unless the voice's status has bit 5 or its tie counter is
set, it clears the gate and writes the envelope pair to zero,

    C19E  STA $D404,Y        ; ctrl & $FE
    C1A1  LDA #$00
    C1A3  STA $D405,Y        ; AD = 0
    C1A6  STA $D406,Y        ; SR = 0

so a noise or hi-hat record that was keyed off a frame or two after its attack
(`$80`, release 9/10 still running) has its release cut at "next note - 3
frames" -- 387 of 656 gate-offs in the first 3000 calls are such a delayed kill
(a zero SR write two or more calls after the gate fell, over a release nibble
that was not zero; 58 more kill in the call that clears the gate). Goattracker has a call that
does the same: the hard restart, which writes `adparam` into $D405/$D406
`gatetimer` calls before the next row, but `no_hard_restart` (in presets'
`always`) sets gatetimer bit $80 on every record, so ours kept the ringing
release up to the next note's own SR write: `adsr_gated_off_audible` 3176
frames. `keep_hard_restart` clears the bit: 3176 -> 568, and with the key
`aud` .9271 -> .9392 (loud .9816 -> .9819, no other printed column moves;
printed `aud` includes a lag flip 48 -> 46 hops of the harness's +7 window --
at a FIXED lag the content gain is +.0017 (48) / +.0021 (44), measured at
v0.5.736).

The preset key itself is pinned here (`presets.json` is written by the
orchestrator; `H2G_PRESETS` points the pin at another file).
"""
import contextlib
import io
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from songview import parse_sng                               # noqa: E402

NAME = "Formula_1_Simulator.sid"
REPO = pathlib.Path(__file__).resolve().parents[2]
PRESETS = pathlib.Path(os.environ.get("H2G_PRESETS", REPO / "presets.json"))

# LDA #$00 / STA $D405,Y / STA $D406,Y : the note-end kill, at $C1A1.
KILL = bytes([0xA9, 0x00, 0x99, 0x05, 0xD4, 0x99, 0x06, 0xD4])


def _opts():
    import fidelity as F
    doc = json.loads(PRESETS.read_text("utf-8"))
    return F._preset_opts(doc, NAME)


def _build(**over):
    with contextlib.redirect_stdout(io.StringIO()):
        return convert(str(CORPUS / NAME), log=lambda m: None,
                       **dict(_opts(), **over))


@needs_corpus
def test_the_original_kills_ad_and_sr_in_its_note_end_routine():
    data = (CORPUS / NAME).read_bytes()
    hits = [m.start() for m in re.finditer(re.escape(KILL), data)]
    assert len(hits) == 1, hits
    load = int.from_bytes(data[0x7C:0x7E], "little")
    assert hits[0] - 0x7E + load == 0xC1A1


@needs_corpus
def test_the_preset_carries_keep_hard_restart():
    assert _opts().get("keep_hard_restart") is True


@needs_corpus
def test_keep_hard_restart_clears_the_no_hard_restart_bit_on_every_ringing_record():
    """Every record whose release nibble is nonzero keeps the hard restart that
    zeroes it before the next note; the off arm carries gatetimer bit $80."""
    on = parse_sng(_build(keep_hard_restart=True)).instruments
    off = parse_sng(_build(keep_hard_restart=False)).instruments
    ringing = [i for i in on if i.sr & 0x0F]
    assert len(ringing) >= 4, "no record with a release; proves nothing"
    assert all(not i.gatetimer & 0x80 and i.gatetimer & 0x3F for i in ringing)
    assert all(off[i.number - 1].gatetimer & 0x80 for i in ringing)


@needs_corpus
def test_the_option_is_not_inert_on_formula_1():
    assert _build(keep_hard_restart=True) != _build(keep_hard_restart=False)

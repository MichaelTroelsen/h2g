"""The early classes go in until the room runs out, not until a count of five.

`vibrato_phase`'s duration-gated dialect makes one instrument clone a class
(a record, a rotation of the original's triangle, the offset it starts at) and
used to take at most `EARLY_MAX_CLONES` = 5 of them, a sweep made on Zoolook
whose sixth class filled its wavetable. Thanatos has 19 classes, covering 229 of
its 253 vibrating notes (181 before a repeated pattern's first note stopped
giving its notes up, `test_a_repeated_pattern_...`), in 179 of the wavetable's
255 rows; the cap left it 155 notes and 96 rows, and the voice-2 vibrato then started in the original's
direction on one note in two (aud-gap-thanatos: voice 2's frequency is +.0052
of the +.0133 a per-call replay of the original over ours recovers).

Measured with `fidelity.py -t 180 --presets --sound` against the shipped bytes
(v0.5.720, C:/t/aud-gap-thanatos; historical): Thanatos `aud` .9573 -> .9605
(the cap alone; .9614 with the repeated pattern below),
Deep_Strike .9495 -> .9518, Dragons_Lair_Part_II .9559 -> .9562, Zoolook
unchanged; those four are the corpus files whose bytes move.
"""
import json
import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.instrument_drop import _layout                      # noqa: E402
from h2g.vibrato_hold import _read_tables                    # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
THANATOS = CORPUS / "Thanatos.sid"


@pytest.fixture(scope="module")
def seam():
    """`(blob, sid, det, multiplier)` as `phase_classic_vibrato` receives them,
    Thanatos converted with its shipped options."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, THANATOS.name)
    assert opts["vibrato_phase"]
    caught = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det, multiplier))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        convert_module.convert(str(THANATOS), log=lambda m: None, **opts)
    finally:
        convert_module.phase_classic_vibrato = real
    return caught[0]


def _phased(seam_, cap, monkeypatch):
    blob, sid, det, m = seam_
    monkeypatch.setattr(vp, "EARLY_MAX_CLONES", cap)
    lines = []
    out = vp.phase_classic_vibrato(blob, sid, det, m, lines.append)
    line = next(ln for ln in lines if "Phased vibrato" in ln
                and "vibrating note(s)" in ln)
    notes, clones, rows = (int(x) for x in re.search(
        r"(\d+) of \d+ vibrating note\(s\).*? by (\d+) clone\(s\).*?"
        r"wavetable (\d+)/255", line).groups())
    return out, notes, clones, rows


@needs_corpus
def test_the_room_takes_every_class_thanatos_has(seam, monkeypatch):
    blob = seam[0]
    assert vp.EARLY_MAX_CLONES is None
    out, notes, clones, rows = _phased(seam, None, monkeypatch)
    assert out != blob
    assert (notes, clones) == (229, 19)
    # the wavetable has the room: 179 of 255 rows, nothing else displaced
    assert rows == 179
    _ia, ta, pa, _pats = _layout(out)
    wtbl, _p, _f, _s = _read_tables(out, ta, pa)
    assert len(wtbl) <= vp.GT_MAX_TABLELEN


@needs_corpus
def test_the_old_cap_of_five_left_the_rest_of_the_notes(seam, monkeypatch):
    """Short-circuited -- the cap of five restored -- the pass phases 155
    notes in 96 rows, which the room test above must see as a failure."""
    _out, notes, clones, rows = _phased(seam, 5, monkeypatch)
    assert (notes, clones, rows) == (155, 5, 96)


@needs_corpus
def test_a_repeated_pattern_whose_first_note_names_its_instrument_is_phased(
        seam, monkeypatch):
    """Voice 0's pattern 7 (orderlist position 7 of track 0, three plays, 16 notes a play)
    left a clone live at its end, and was given up whole for being repeated:
    48 notes, 181 phased of the 229 in a class. Its own first note names an
    instrument, so each later play replaces the clone there and no copy is
    needed. A repeated pattern whose first note names nothing is still given
    up (the next play would inherit the clone)."""
    blob, sid, det, m = seam
    monkeypatch.setattr(vp, "EARLY_MAX_CLONES", None)
    lines = []
    vp.phase_classic_vibrato(blob, sid, det, m, lines.append)
    line = next(ln for ln in lines if "Phased vibrato" in ln
                and "vibrating note(s)" in ln)
    assert "229 of 253 vibrating" in line
    assert "live at the end 0" in line

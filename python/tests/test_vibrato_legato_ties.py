"""The digi dialect's instant ties as notes on legato records behind the
vibrato phase pass (`h2g.vibrato_ties`).

Pygmies_Revenge's phased notes were stopped on the row before a tie, so the
swing stood still five frames early at each, and the toneporta row ran one call
of pulse the player's own fetch frame does not.
C:/t/pygmies-revenge-catch-up-loses-voice-1-reversals, historical.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g import vibrato_ties as vt                           # noqa: E402
from h2g.goatwriter.constants import (CMD_SETWAVEPTR, CMD_TONEPORTA,  # noqa: E402
                                      GATETIMER_LEGATO)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("rows,last", [
    ([(0x41, 0), (0x43, 0), (0x0F, 0x80), (0x41, 0), (0xFF, 0)], 18),
    ([(0x00, 0), (0xFF, 0)], -1),
    # A cycle of moves behind the last waveform, and one that writes them.
    ([(0x21, 0), (0x41, 0x80), (0xF1, 1), (0xF2, 1), (0xFF, 3)], 1),
    ([(0x21, 0), (0x41, 0x80), (0xFF, 1)], None),
])
def test_the_last_waveform_of_a_program(rows, last):
    assert vt._last_wave_call(rows, 1) == last


def _rows(blob):
    """Every pattern row in play order of the three voices, two laps each."""
    _i, _t, _p, pats = vp._layout(blob)
    for track in vp._tracks_of(blob)[1]:
        for p in vt._plays(track):
            start, nrows = pats[p]
            for r in range(nrows):
                row = tuple(blob[start + 4 * r:start + 4 * r + 4])
                if row[0] == 0xFF:
                    break
                yield p, r, row


@needs_corpus
def test_the_ties_are_legato_notes_and_no_note_is_stopped_for_one(monkeypatch):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Pygmies_Revenge.sid")
    made = []
    real = vt.legato_ties

    def spy(blob, *args):
        made.append((bytes(blob), real(blob, *args)))
        return made[-1][1]

    monkeypatch.setattr(vp, "legato_ties", spy)

    def run():
        return bytes(convert_module.convert(
            str(CORPUS / "Pygmies_Revenge.sid"), log=lambda *_: None, **opts))

    on = run()
    before, after = made[-1]
    count = before[vp._layout(before)[0]]
    instr_at, tables_at, patt_at, _pats = vp._layout(after)
    recs = [after[instr_at + 1 + k * vp._RECORD_LEN:][:vp._RECORD_LEN]
            for k in range(after[instr_at])]
    wave = vp._read_tables(after, tables_at, patt_at)[0]
    assert len(recs) > count and len(wave) <= 255
    ties = live_was = live = stopped = 0
    for (_p, _r, was), (_p2, _r2, now) in zip(_rows(before), _rows(after)):
        live_was, live = was[1] or live_was, now[1] or live
        stopped = was[2:] == (CMD_SETWAVEPTR, 0) and now[2:] == (0, 0)
        if was == now:
            assert live == live_was
            continue
        if was[2:] == (CMD_TONEPORTA, 0):
            ties += 1
            assert now[0] == was[0] and now[2:] == (0, 0) and live > count
            rec = recs[live - 1]
            assert (rec[vt._FIRSTWAVE] == rec[vt._PULSE] == rec[vt._FILTER] == 0
                    and rec[vt._GATETIMER] & GATETIMER_LEGATO)
            at = rec[vt._WAVE] - 1
            assert wave[at:at + 2] == vt.TIE_PROGRAM
            # The vibrato the tie row's own record had.
            assert rec[5:7] == recs[live_was - 1][5:7]
        else:
            # The latch put back behind a tie, or a stop taken out.
            assert live == live_was and (stopped or now[2:] == was[2:])
    assert ties > 100
    monkeypatch.setattr(vp, "LEGATO_TIES", False)
    assert run() != on and len(made) == 1

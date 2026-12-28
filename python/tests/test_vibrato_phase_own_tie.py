"""A phased note that runs to its pattern's end into an instant tie to its own
pitch keeps its phase (h2g.vibrato_phase, `OWN_TIE_THROUGH`;
Nemesis_the_Warlock `$14A9`, -S1).

Opened as aud-gap-nemesis-the-warlock-r2: the hybrid replay (the original's
register for one family at a time, the rest ours) put Nemesis' remaining
frequency gap on voice 0's `$14A9` notes. Seven of its notes in the first 9000
frames were left on the record's own vibrato (`lost["next row"]`): each runs to
the end of its pattern, and the entry after it opens on an instant tie
(`CMD_TONEPORTA`, data 0) to the note's own pitch, which no chain of its own
carries (`CARRY_VERIFIED` leaves Nemesis out). The pass stopped such a note on
the row before the follow-up it could not read, so the record's vibrato -- a
plateau at every row boundary, two steps on one side and one on the other --
played where the original swings a clean triangle.

The cycle is a run of wavetable commands (`$F1`/`$F2`), and a call that runs one
ends in `PULSEEXEC` before the tick-N effect (gplay.c:693-715), so the tie,
which sets the pitch the note already has, is starved rather than harmful; the
next NOTE row that is no tie restarts the wavetable and ends the program. A
follow-up pattern with no note in it runs the program on to the next
(`_quiet_ahead`).

Under `pass_fill` the copies need patterns joined (`_phase_with_joins`), and the
tie is then a row of the note's own pattern (`JOINED_TIE_THROUGH`). The switch
off, such a note still has its phase, and is stopped on the row before the tie:
it stands still from there on, not at every row boundary. So the two songs are
pinned apart, each on what the switch is worth to it.
"""
import json
import pathlib
import sys

import pytest

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.goatwriter.constants import (CMD_TONEPORTA,         # noqa: E402
                                      GT_FIRST_NOTE)

NAME = "Nemesis_the_Warlock.sid"
NOTE = GT_FIRST_NOTE + 12
HOLD = (0xBD, 0, 0)


def _entry(rows, repeat=1, trans=0, i=0, p=0):
    return (i, p, repeat, trans, rows)


def test_a_pattern_with_no_note_runs_on_to_the_next():
    quiet = [HOLD, (0xBE, 0, 0)]
    entries = [_entry([HOLD]), _entry(quiet), _entry([HOLD, (NOTE, 1, 0)])]
    assert vp._quiet_ahead(entries[1][4], entries, 2) is True
    assert vp._quiet_ahead(entries[1][4], entries, 3) is None
    slide = [HOLD, (HOLD[0], 0, 1)]
    assert vp._quiet_ahead(slide, entries, 2) is False


def _tie_entries(tail, pitch=NOTE, trans=0, repeat=1, cmd=CMD_TONEPORTA,
                 data=0):
    rows = [HOLD, HOLD, (pitch, 1, cmd)] + tail
    # pats: (offset, nrows); the tie's data byte is the 4th of its row
    blob = bytearray()
    for n, k, c in rows:
        blob += bytes([n, k, c, data if c == cmd else 0])
    pats = [(0, len(rows))]
    entries = [_entry([HOLD]), _entry(rows, repeat=repeat, trans=trans)]

    def instant_tie(row, at):
        return row[2] == CMD_TONEPORTA and blob[at + 3] == 0
    return entries, pats, instant_tie


def test_an_instant_tie_to_the_own_pitch_runs_through():
    entries, pats, tie = _tie_entries([HOLD, (NOTE + 5, 2, 0)])
    # the entry list's entry 1 is the one after entry 0
    assert vp._tie_runs_through(entries, 0, 0, NOTE, pats, tie)


@pytest.mark.parametrize("kw, tail", [
    (dict(pitch=NOTE + 2), [(NOTE + 5, 2, 0)]),       # another pitch
    (dict(trans=2), [(NOTE + 5, 2, 0)]),              # another transposition
    (dict(data=7), [(NOTE + 5, 2, 0)]),               # a real slide, not instant
    (dict(), [HOLD]),                                 # no note ever follows
    (dict(), [(HOLD[0], 0, 1), (NOTE + 5, 2, 0)]),    # a slide before the note
])
def test_anything_else_is_stopped(kw, tail):
    entries, pats, tie = _tie_entries(tail, **kw)
    assert not vp._tie_runs_through(entries, 0, 0, NOTE, pats, tie)


def _opts(fill):
    import fidelity
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text())
    return {**fidelity._preset_opts(doc, NAME), "pass_fill": fill}


def _phased_count(fill=False):
    from h2g.convert import convert
    logs = []
    sng = convert(str(CORPUS / NAME), logs.append, **_opts(fill))
    line = next(m for m in logs if m.startswith("Phased vibrato")
                and " of " in m)
    return int(line.split(":", 1)[1].split(" of ")[0]), bytes(sng)


@needs_corpus
def test_nemesis_phases_the_notes_that_run_into_their_own_tie(monkeypatch):
    on, sng_on = _phased_count()
    monkeypatch.setattr(vp, "OWN_TIE_THROUGH", False)
    off, sng_off = _phased_count()
    assert on - off >= 7, (on, off)
    assert sng_on != sng_off


needs_siddump = pytest.mark.skipif(not pathlib.Path(
    __import__("fidelity").SIDDUMP).exists(), reason="no siddump")


def _plateaus(tmp_path, seconds=135, fill=False, to=41):
    """Per `$14A9` note on voice 0 that lasts 100+ frames: the number of frames
    from 5 to before `to` (None: the note's last) on which the register did not
    move (the record's own vibrato holds one step at every row boundary; the
    original's triangle never does)."""
    import fidelity
    from h2g.convert import convert
    sng = convert(str(CORPUS / NAME), lambda m: None, **_opts(fill))
    sng, _ = fidelity.legalise_restarts(bytes(sng))
    packed = fidelity.pack_sid(sng, tmp_path, fidelity.GT2RELOC, 1)
    assert packed is not None
    v = fidelity.run_siddump(packed, seconds, 0, fidelity.SIDDUMP,
                             calls=1)[0]
    nf = seconds * 50
    fq = fidelity.register_timeline(v.freq_events, nf)
    ad = fidelity.register_timeline(v.adsr_events, nf)
    atk = sorted(v.attack_frames)
    out = {}
    for j, f0 in enumerate(atk):
        end = atk[j + 1] if j + 1 < len(atk) else nf
        if ad[min(f0 + 1, nf - 1)] != 0x14A9 or end - f0 < 100:
            continue
        out[f0] = sum(1 for k in range(5, to or end - f0 - 1)
                      if fq[f0 + k] == fq[f0 + k - 1])
    return out


@needs_corpus
@needs_siddump
@pytest.mark.parametrize("fill, to", [(False, 41), (True, 41), (True, None)])
def test_the_long_14a9_notes_swing_a_triangle(tmp_path, fill, to):
    notes = _plateaus(tmp_path, fill=fill, to=to)
    assert len(notes) >= 5, notes
    assert all(p == 0 for p in notes.values()), notes


@needs_corpus
@needs_siddump
def test_the_plateaus_return_with_the_run_through_off(tmp_path, monkeypatch):
    """The pin: with `OWN_TIE_THROUGH` off the same notes hold a step at each
    row boundary again."""
    monkeypatch.setattr(vp, "OWN_TIE_THROUGH", False)
    notes = _plateaus(tmp_path)
    assert any(p > 0 for p in notes.values()), notes


@needs_corpus
@needs_siddump
def test_joined_the_notes_stand_still_from_the_tie_with_it_off(tmp_path,
                                                              monkeypatch):
    """Under `pass_fill` three of the five long notes have their tie in their
    own pattern, 124 frames in; either switch off stops the program there, and
    the first 40 frames swing on."""
    sng = _phased_count(True)[1]
    for switch in ("OWN_TIE_THROUGH", "JOINED_TIE_THROUGH"):
        with monkeypatch.context() as mp:
            mp.setattr(vp, switch, False)
            assert _phased_count(True)[1] != sng
            whole = _plateaus(tmp_path, fill=True, to=None)
            assert sum(p >= 10 for p in whole.values()) >= 3, (switch, whole)
            start = _plateaus(tmp_path, fill=True)
            assert all(p == 0 for p in start.values()), (switch, start)

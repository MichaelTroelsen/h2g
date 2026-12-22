"""A record that sets the rise and no arpeggio climbs in TIES, not a glide
(`goatwriter.rise_stair`, the rise-only kind). Thrust, `bend` 2.56x.

Bit $02 makes the player step the voice's note index up one semitone every
fourth counter step and rewrite `$D400/$D401` from its note table. Thrust's
`$04` (effect $02) and `$13` (effect $03) set it with no arpeggio block after
it, so the note simply stays at each step: the trace prints each step as a
TIE (the nearest note changes), 3-6 of them across a note's 20-27 frames.
The converter used to give those two programs `15 00 / 01 00 / F1 08 / FF`
-- a note-relative `CMD_PORTAUP` glide -- and the trace prints every call of
a glide as a `(+ xxxx)` bend: 247 of them on the 690 frames after the first
rise note of voice 1, against the original's none.

The climb is on the pattern side now, as it already was for the rise+arp
records: a note per semitone on `CMD_TONEPORTA 00` (a tie). The program
stops gliding (`Detection.rise_tie_records`), so a record is never left
with both or with neither.

Measured at 7cd9f0a + this change (historical; C:/t/below-99-thrust,
`-t 180`, presets): Thrust bend 2.56x -> 2.27x, travel 0.77x -> 0.81x, tie
1.14x -> 1.15x; every other printed column flat. Corpus byte-hash under
presets: the only mover is Thrust (89 converted, 6 refused, Commando
unmoved). Kentilla `$05` (effect $03) is the other rise-only record in the
corpus and is NOT moved: it is on the drum's own program, which never
glided, and giving it the stair moved its past-table pins and cost it
melody 100% -> 98% (`test_kentilla_drum_shaped_rise_record_is_not_touched`).
"""
import json
import pathlib
import sys

import pytest

from corpus import CORPUS, needs_corpus

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

import fidelity                                              # noqa: E402
from h2g.convert import _detect_tables, convert              # noqa: E402
from h2g.goatwriter import rise_stair as RS                  # noqa: E402
from h2g.goatwriter.constants import (CMD_TONEPORTA,         # noqa: E402
                                      GT_FIRST_NOTE, GT_LAST_NOTE)
from h2g.sidfile import load_sid                             # noqa: E402
from songview import parse_sng                               # noqa: E402

PRESETS = PYTHON_ROOT.parent / "presets.json"
WAVECMD_PORTAUP = 0xF1
RISE_ONLY = (0x04, 0x13)         # Thrust's rise-only records, 0-based

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")
needs_gt2reloc = pytest.mark.skipif(
    not pathlib.Path(fidelity.GT2RELOC).exists(),
    reason="no gt2reloc on this machine")


def _det(name):
    sid = load_sid(str(CORPUS / f"{name}.sid"))
    _, det = _detect_tables(sid, lambda *a, **k: None)
    return sid, det


def _song(name):
    if not PRESETS.is_file():
        pytest.skip("presets.json not generated")
    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, f"{name}.sid")
    lines = []
    sng = convert(str(CORPUS / f"{name}.sid"), log=lines.append, **opts)
    return sng, lines, doc


def _record_of(ins):
    """The 0-based record an instrument plays, from `NN:b5-b6-b7` (NN the
    record + 2); None for anything else."""
    try:
        return int(ins.name.split(":")[0], 16) - 2
    except ValueError:
        return None


def _program(song, ins):
    """The wavetable rows of `ins` from its pointer to the first `$FF`."""
    wtbl = song.tables["WTBL"]
    out = []
    for k in range(ins.wave_ptr - 1, len(wtbl)):
        out.append(wtbl[k])
        if wtbl[k][0] == 0xFF:
            break
    return out


def _tie_rows_in_notes_of(song, records):
    """(pattern, row) of every note-carrying `CMD_TONEPORTA 00` row played
    inside a note of one of `records`, after that note's first row."""
    seen = set()
    for track in song.tracks:
        cur, in_note = 0, False
        for _v, _pos, p, r, _t in RS._played_rows(track, len(song.patterns),
                                                   song.patterns):
            n, ins, cmd, data = song.patterns[p][4 * r:4 * r + 4]
            if ins:
                cur = ins
            if cmd == CMD_TONEPORTA and data == 0 and \
                    GT_FIRST_NOTE <= n <= GT_LAST_NOTE:
                if in_note:
                    seen.add((p, r))
            elif GT_FIRST_NOTE <= n <= GT_LAST_NOTE:
                in_note = (cur and
                           _record_of(song.instruments[cur - 1]) in records)
    return seen


# --- reading the player ------------------------------------------------------

@needs_corpus
@pytest.mark.parametrize("name,records", [
    ("Thrust", [0x04, 0x13]),
    ("Kentilla", [0x05]),
    ("Warhawk", []),
    ("Spellbound", []),
    ("Bump_Set_Spike", []),
])
def test_the_records_that_set_the_rise_and_no_arpeggio(name, records):
    """Bit $02 set, bit $04 clear: the five rise files' census (the only
    corpus files whose player has the rise block)."""
    sid, det = _det(name)
    assert RS.rise_only_records(sid, det, det.instr_used) == records


@needs_corpus
def test_the_stair_is_only_read_ahead_where_every_input_it_needs_is_there():
    sid, det = _det("Thrust")
    assert RS.rise_only_stair_records(sid, det) == frozenset(RISE_ONLY)
    # `effects` off reproduces the VB6 original, which knew no rise.
    assert RS.rise_only_stair_records(sid, det, effects=False) == frozenset()


# --- what is emitted ---------------------------------------------------------

@needs_corpus
def test_thrust_rise_only_programs_no_longer_glide():
    sng, lines, _ = _song("Thrust")
    song = parse_sng(sng)
    rows = [i for i in song.instruments if _record_of(i) in RISE_ONLY]
    assert {_record_of(i) for i in rows} == set(RISE_ONLY)
    for ins in rows:
        assert not any(left == WAVECMD_PORTAUP
                       for left, _right in _program(song, ins)), ins.name


@needs_corpus
def test_thrust_rise_only_notes_climb_on_tie_rows():
    sng, lines, _ = _song("Thrust")
    assert any(l.startswith("Rise stair (bit $02)") and "(tie)" in l
               for l in lines), lines
    song = parse_sng(sng)
    ties = _tie_rows_in_notes_of(song, set(RISE_ONLY))
    # 157 voice-1 notes of $04 and 20 of $13 in the first 180 s alone, three
    # to six steps each; the pattern rows are written once and played often.
    assert len(ties) >= 40, len(ties)


@needs_corpus
def test_short_circuited_the_glide_and_no_ties_come_back(monkeypatch):
    """The seam: with it off Thrust is the build it was -- both programs
    glide and the notes carry no step rows."""
    monkeypatch.setattr(RS, "RISE_ONLY_STAIR", False)
    sng, lines, _ = _song("Thrust")
    song = parse_sng(sng)
    for ins in (i for i in song.instruments if _record_of(i) in RISE_ONLY):
        assert any(left == WAVECMD_PORTAUP
                   for left, _right in _program(song, ins)), ins.name
    assert not _tie_rows_in_notes_of(song, set(RISE_ONLY))
    assert not any("(tie)" in l for l in lines
                   if l.startswith("Rise stair"))


@needs_corpus
def test_kentilla_drum_shaped_rise_record_is_not_touched(monkeypatch):
    """Kentilla `$05` (effect $03) sits on the drum's program, which never
    glided: the stair there moved its past-table pins and cost melody 100%
    -> 98%, pitch 100% -> 96%. It is only given the rise-only ties where the
    glide was taken out, and here none was. (Its held notes' rests get the
    TAIL's ties, after the program stops, under a seam of their own:
    tests/test_rise_tail.py -- so this seam still moves nothing.)"""
    on, _, _ = _song("Kentilla")
    monkeypatch.setattr(RS, "RISE_ONLY_STAIR", False)
    off, _, _ = _song("Kentilla")
    assert on == off


# --- against the original ----------------------------------------------------

def _window_bend(v, lo, hi):
    ev = [b for f, b in v.bend_events if lo <= f < hi]
    return sum(ev), len(ev)


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_voice_one_rise_notes_step_like_the_original(tmp_path, monkeypatch):
    """Frames 1300-1990 of voice 1 hold its first $04 rise notes (3-6 ties
    each in the original, no slide at all). Packed at the preset -S3 and
    traced at -m3, the glide printed 247 slides and 40848 of bend there;
    the ties print a handful and under 1% of it."""
    sid = CORPUS / "Thrust.sid"
    sng, _, doc = _song("Thrust")
    m = fidelity._preset_multiplier(doc, "Thrust.sid")
    orig = fidelity.run_siddump(sid, 40, 0)

    (tmp_path / "on").mkdir()
    packed = fidelity.pack_sid(sng, tmp_path / "on", multiplier=m)
    assert packed is not None and packed.exists()
    on = fidelity.run_siddump(packed, 40, 0, calls=m)

    monkeypatch.setattr(RS, "RISE_ONLY_STAIR", False)
    sng_off, _, _ = _song("Thrust")
    (tmp_path / "off").mkdir()
    packed_off = fidelity.pack_sid(sng_off, tmp_path / "off", multiplier=m)
    assert packed_off is not None and packed_off.exists()
    off = fidelity.run_siddump(packed_off, 40, 0, calls=m)

    bend_o, _ = _window_bend(orig[1], 1300, 1990)
    bend_on, slides_on = _window_bend(on[1], 1300, 1990)
    bend_off, slides_off = _window_bend(off[1], 1300, 1990)
    assert bend_o == 0
    assert slides_off > 100 and bend_off > 20000
    assert slides_on < 20 and bend_on < bend_off // 20, (bend_on, bend_off)
    ties_o = sum(1 for f in orig[1].tie_frames if 1300 <= f < 1990)
    ties_on = sum(1 for f in on[1].tie_frames if 1300 <= f < 1990)
    assert abs(ties_on - ties_o) <= 0.25 * ties_o, (ties_on, ties_o)

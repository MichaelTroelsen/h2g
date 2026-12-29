"""`vibrato_exact_speed` and `vibrato_phase` compose, and Food_Feud's nine-frame
age gate is read (h2g.vibrato_phase).

Food_Feud under `vibrato_exact_speed` alone lost `cents` (.9824 -> .9750 at
-t 180): the original's vibrato counter free-runs per voice (`$9000,X`), so a
note opens in one of six phases, and a full-depth swing in the wrong one is
more than 50 cents out where the shallow note-relative one was not. Its update
waits for age 9 (`$9247 LDA $9557,X / CMP #$09 / BCC`), which the phase pass
did not read; and the exact speeds, written by `build_sng`, made that pass
decline the whole song, as a pattern-commanded vibrato.

Measured with both keys (`-t 180 --presets --sound`, historical, v0.5.741,
C:/t/exact-speed-food-feud-knucklebusters-cents): `cents` .9824 -> .9864,
`aud` .9513 -> .9517, `depth` .56 -> .85, `bend` .64 -> .86, `travel` .63 ->
.91, `tiefr` 93 -> 96%.
"""
import json
import pathlib
import sys

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter.constants import (CMD_SETWAVEPTR,        # noqa: E402
                                      CMD_VIBRATO, GT_FIRST_NOTE,
                                      GT_LAST_NOTE, GT_REST)

NAME = "Food_Feud.sid"


def _convert(**keys):
    from fidelity import _preset_opts
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text())
    opts = _preset_opts(doc, NAME)
    opts.update(keys)
    lines = []
    blob = convert(str(CORPUS / NAME), log=lines.append, **opts)
    return blob, lines


def _phased(lines):
    return [m for m in lines if m.startswith("Phased vibrato....")
            and "started in the original's phase" in m]


def _exact(lines):
    return [m for m in lines if m.startswith("Exact vibrato speed")]


@needs_corpus
def test_both_options_phase_notes_and_write_exact_speeds():
    blob, lines = _convert(vibrato_phase=True, vibrato_exact_speed=True)
    assert _phased(lines) and _exact(lines)
    # every pattern vibrato left is an absolute speed, in a column the classes
    # did not take
    instr_at, tables_at, patt_at, pats = vp._layout(blob)
    stbl = vp._read_tables(blob, tables_at, patt_at)[3]
    rows = [blob[at + 4 * r:at + 4 * r + 4]
            for at, n in pats for r in range(n)]
    vibrato = [row for row in rows if row[2] == CMD_VIBRATO and row[3]]
    # 78 with the programs fitted: 421 of 435 notes are phased and take none
    assert len(vibrato) > 50
    assert all(stbl[row[3] - 1][0] < 0x80 for row in vibrato)
    assert any(row[2] == CMD_SETWAVEPTR for row in rows)


@needs_corpus
def test_a_phased_note_takes_no_exact_speed():
    blob, _ = _convert(vibrato_phase=True, vibrato_exact_speed=True)
    _instr_at, _tables_at, _patt_at, pats = vp._layout(blob)
    seen = 0
    for at, n in pats:
        rows = [blob[at + 4 * r:at + 4 * r + 4] for r in range(n)]
        phased = False
        for r, (note, _instr, cmd, _data) in enumerate(rows):
            if GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                # the class's chain starts from the note's fourth row, the
                # last before the swing (`vibrato_phase.OWN_ROWS_EXPLICIT`)
                phased = (r + 3 < n and rows[r + 3][2] == CMD_SETWAVEPTR
                          and all(row[0] == GT_REST
                                  for row in rows[r + 1:r + 4]))
                if phased:
                    seen += 1
            if phased:
                assert cmd != CMD_VIBRATO
    assert seen > 10


@needs_corpus
def test_the_nine_frame_gate_is_the_players_operand():
    from h2g.detect import detect
    from h2g.sidfile import load_sid
    sid = load_sid(str(CORPUS / NAME))
    det = detect(sid, lambda message: None)
    assert vp.first_active(sid, det) == det.vibrato_gate.gate == 9

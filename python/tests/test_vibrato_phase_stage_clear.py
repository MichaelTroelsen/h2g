"""`vibrato_phase` starts its row clock from what the NEW-SONG CALL leaves
(`vibrato_phase.STAGE_CLEARS`, `_clock_cells`).

Auf_Wiedersehen_Monty's image holds `$19` at the outer gate's counter
(`$EA46`), the PSID init does not write it, and the play routine's set-up
stage clears it (`$E419 LDA #$00 / ... / $E430 STA $EA46`): the first ordinary
call underflows it (`DEC $EA46 / BPL / LDA #$7F / STA $EA46 / JMP`), so the one
call in 128 the clock skips is call 1, 129, ... `tempo.step_durations` has
read that since the re-grid (`tests/test_step_durations_stage_clear.py`);
`_clock_cells` handed the counter model the image's 25, so the model's
lengthened rows fell 34 rows early and its counter was one step off the
original's for most notes.

Measured with the cell read as 0 (C:/t/arm-awm-fable, -t 180 --presets
--sound, the file's `vibrato_phase` key forced, 2e13b5d, historical): the
model's flat frames and swing signs match a siddump of the original on 345 of
345 in-window notes (13 of 345 before), `tiefr` 88% -> 94% where the key alone
left it at 88%, `aud` .9629 -> .9643.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.goatwriter import step_durations                    # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MONTY = CORPUS / "Auf_Wiedersehen_Monty.sid"


def _row_frames(monkeypatch):
    """The frame each row starts on, as `note_phases` models it during a
    conversion of Monty with the key forced."""
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, MONTY.name)
    opts["vibrato_phase"] = True
    seen = {}
    real = vp.note_phases

    def spy(*args, **kwargs):
        kwargs["trace"] = seen
        return real(*args, **kwargs)

    monkeypatch.setattr(vp, "note_phases", spy)
    convert_module.convert(str(MONTY), log=lambda m: None, **opts)
    return seen["frames"]


@needs_corpus
def test_the_clock_starts_from_the_cleared_counter():
    assert vp._clock_cells(load_sid(str(MONTY)), 0) == (0, 0, 3, 127)


@needs_corpus
def test_the_image_value_is_what_the_flag_restores(monkeypatch):
    monkeypatch.setattr(vp, "STAGE_CLEARS", False)
    assert vp._clock_cells(load_sid(str(MONTY)), 0) == (25, 0, 3, 127)


@needs_corpus
def test_the_models_rows_are_the_re_grids_rows(monkeypatch):
    # Two readers of one clock: the rows `note_phases` phases its notes on
    # and the schedule `step_durations` gives the re-grid.
    frames = _row_frames(monkeypatch)
    model = [b - a for a, b in zip(frames, frames[1:])]
    regrid = list(step_durations(load_sid(str(MONTY)), len(model)))
    assert len(model) > 6000
    assert [i for i, d in enumerate(model) if d == 4][:5] == [41, 84, 126,
                                                             168, 211]
    assert model == regrid


@needs_corpus
def test_the_image_value_puts_the_long_rows_elsewhere(monkeypatch):
    monkeypatch.setattr(vp, "STAGE_CLEARS", False)
    frames = _row_frames(monkeypatch)
    model = [b - a for a, b in zip(frames, frames[1:])]
    regrid = list(step_durations(load_sid(str(MONTY)), len(model)))
    assert model != regrid
    assert [i for i, d in enumerate(model) if d == 4][:3] == [7, 50, 92]


@needs_corpus
@pytest.mark.parametrize("name", [
    "IK_plus.sid", "Trans-Atlantic_Balloon_Challenge.sid", "Nineteen.sid",
    "Bangkok_Knights.sid", "Pygmies_Revenge.sid", "Wiz.sid"])
def test_a_player_whose_stage_clears_nothing_reads_as_before(name, monkeypatch):
    sid = load_sid(str(CORPUS / name))
    on = vp._clock_cells(sid, 0)
    monkeypatch.setattr(vp, "STAGE_CLEARS", False)
    assert vp._clock_cells(sid, 0) == on

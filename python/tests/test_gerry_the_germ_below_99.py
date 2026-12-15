"""Gerry_the_Germ bend 0.44x: the bit-$01 drum's `$0100`-a-frame fall on voice 1.

Gerry_the_Germ record 24 (`00 08 17 09 0F 01 00 01`, a bit-$01 drum, -S1, rows
of three calls) is played at four rows (32 plays) and at two (64): the median
is two, so its own wavetable program sweeps nothing. The original's four-row
notes read `17 80 80 16` and then fall `$0100` on each of the next five
frames (`4E20 -> 4920`, frames 3857-3861 of subtune 6): 128 bend lines, 32768 of
the file's 47543 bend travel, and ours wrote none (bend 0.44x).

`drum_long` plans that sweep (`goatwriter/drum_long.py`), but at -S1 it
declined both four-row notes as "command column taken": the row after the note
carries `4 00`, the vibrato damp, and the head's SETWAVEPTR is written on that
row. The record has no vibrato (`drum_long_records` excludes it), so the head
may take the column. The chain is sized by the RECORD's own row (three calls),
not the file's shortest (two): `(4 - 2) * 3 - 1 = 5` steps.

The option stays off per song; forced on, Gerry's voice-1 bend is 32768 =
32768 and the file's bend 0.44x -> 1.13x (`docs/LESSONS.md`).
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import drum_long                         # noqa: E402
from h2g.goatwriter.constants import (CMD_SETWAVEPTR,       # noqa: E402
                                      GT_WAVE_JUMP, WAVECMD_PORTADOWN)
from songview import parse_sng                                # noqa: E402

GERRY = CORPUS / "Gerry_the_Germ.sid"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
RECORD_24_GATE_OFF = 0x16          # `$17 & $FE`: the record's first waveform


def _doc() -> dict:
    return json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))


def _convert(**kw):
    opts = fidelity._preset_opts(_doc(), GERRY.name)
    # v0.5.709: held off -- the preset now ships pulse_phase_passes, which adds
    # pattern copies and renumbers; these tests pin the anchored pattern 122.
    return convert(str(GERRY), log=lambda m: None,
                   **{**opts, "pulse_phase_passes": False,
                      # v0.5.718: held off -- the preset now ships pulse_lo_phase,
                      # whose segment block moves the anchored sweep rows.
                      "pulse_lo_phase": False, **kw})


def _heads(blob):
    """(pattern, row, head second entry, chain steps) of every SETWAVEPTR that
    enters a gate-off hold, a jump, and a PORTADOWN chain ending in a stop."""
    song = parse_sng(blob)
    wave = song.tables["WTBL"]
    found = []
    for pi, pat in enumerate(song.patterns):
        for r in range(0, len(pat) - 3, 4):
            if pat[r + 2] != CMD_SETWAVEPTR:
                continue
            at = pat[r + 3]                       # 1-based wavetable row
            holds = 0
            while (wave[at - 1 + holds][1] == 0x80
                   and wave[at - 1 + holds][0] < 0xF0):
                holds += 1
            if not holds or wave[at - 1 + holds][0] != GT_WAVE_JUMP:
                continue
            target = wave[at - 1 + holds][1]
            n = 0
            while wave[target - 1 + n][0] == WAVECMD_PORTADOWN:
                n += 1
            if n and wave[target - 1 + n][0] == GT_WAVE_JUMP:
                found.append((pi, r // 4, wave[at - 1 + holds - 1][0], n))
    return found


def _record_24_heads(blob):
    return [h for h in _heads(blob) if h[2] == RECORD_24_GATE_OFF]


@needs_corpus
def test_shipped_presets_emit_no_record_24_head():
    # The option is off for Gerry: nothing is adopted.
    assert _record_24_heads(_convert()) == []


@needs_corpus
def test_forced_on_both_four_row_notes_get_a_five_step_sweep():
    heads = _record_24_heads(_convert(drum_long=True))
    # Two four-row notes in pattern 122 (`4E20 -> 4920` on the next five
    # frames), each followed by the vibrato damp the head replaces.
    assert [(p, n) for p, _r, _w, n in heads] == [(122, 5), (122, 5)]


@needs_corpus
def test_short_circuited_vibrato_damp_declines_both(monkeypatch):
    monkeypatch.setattr(drum_long, "CMD_VIBRATO", -1)
    assert _record_24_heads(_convert(drum_long=True)) == []


@needs_corpus
def test_short_circuited_record_row_sizes_the_chain_by_the_file(monkeypatch):
    # With the file's shortest row (two calls) the same notes would sweep
    # (4 - 2) * 2 - 1 = 3 steps, not the original's five.
    monkeypatch.setattr(drum_long, "_record_row_calls",
                        lambda _calls, _gt, default: default)
    steps = [n for _p, _r, _w, n in _record_24_heads(_convert(drum_long=True))]
    assert steps == [3, 3]


@needs_corpus
def test_short_circuited_plan_emits_nothing(monkeypatch):
    monkeypatch.setattr(drum_long, "drum_long_plan", lambda *a, **k: None)
    assert _heads(_convert(drum_long=True)) == []

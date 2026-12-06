"""Kentilla's two big classic-vibrato records give up eight calls of period
for the original's depth (`below-99-kentilla`; figures historical, -t 180 at
v0.5.699, one song at a time under `presets.json`).

Records 2 (voice 2, AD/SR $086A) and 7 (voices 0/1, AD/SR $096F) both carry
vibrato byte $22 and so the entry `($A9, 5)`: 43 calls a half-period at -S10
(gate stretch 11/10, tick-0 compensation 32/33), swinging `43 * (I >> 5)`
where the original swings `4 * (I >> 2)` per 11 calls of ours -- the
`_rate_shift(11)` rounding takes 11 down to 8, so ours is 1.375 deep.
Played on the original's own notes the 1.375 puts the first six frames of
317 of 832 notes on another semitone, and `heard.py` `instr` reads 0.382
(pitch 317, gate 157, wave 116; the gate and wave ones are the gated noise
tick, a ceiling).

`CLASSIC_DEPTH_CMP_TRIM` keyed on those two records takes 8 off the `cmp`:
`($A9, 5)` -> `($A1, 5)`. `instr` 0.382 -> 0.761 (pitch 317 -> 2), `depth`
1.24 -> 0.97, `tie` 1.15 -> 0.98, `tiefr` 75% -> 83%, `cents` 90% -> 91%,
`slides` 3235 -> 4886 (original 4508); `bend` 0.89 -> 1.18, `travel` 0.98 ->
0.97 and `vib` 0.99 -> 1.02 are the price. Records 11, 15, 16, 18, 21, 25 and
26 and every other file keep their bytes.
"""
import json
import pathlib
import sys

from corpus import CORPUS, needs_corpus

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))
import h2g.goatwriter.vibrato as V                            # noqa: E402
from h2g.goatwriter import _classic_vibrato_entry             # noqa: E402

KENTILLA = CORPUS / "Kentilla.sid"
NAME = "Kentilla"
PRESETS = PYTHON_ROOT.parent / "presets.json"
FORMULA = (0xA9, 5)                       # byte $22 at -S10, gate_skip 10, 33-call rows
TRIMMED = (0xA1, 5)


def test_the_formula_gives_a9_and_the_trim_takes_eight_calls_off_records_2_and_7():
    formula = _classic_vibrato_entry(0x22, 10, 33, gate_skip=10)
    assert formula == FORMULA
    assert V._depth_trimmed(NAME, 2, formula) == TRIMMED
    assert V._depth_trimmed(NAME, 7, formula) == TRIMMED
    for record in (0, 11, 15, 16, 18, 21, 25, 26):
        assert V._depth_trimmed(NAME, record, formula) == formula
    assert V._depth_trimmed("Thrust", 2, formula) == formula


@needs_corpus
def test_convert_trims_exactly_records_2_and_7_and_no_other_record(monkeypatch):
    import fidelity
    from h2g.convert import convert

    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Kentilla.sid")
    seen: dict = {}
    real = V._depth_trimmed

    def spy(name, record, entry):
        out = real(name, record, entry)
        if name == NAME and entry is not None:
            seen[record] = (entry, out)
        return out

    monkeypatch.setattr(V, "_depth_trimmed", spy)
    convert(str(KENTILLA), **opts)
    assert seen, "Kentilla reached no classic-vibrato record"
    trimmed = {r: pair for r, pair in seen.items() if pair[0] != pair[1]}
    assert sorted(trimmed) == [2, 7]
    assert trimmed[2] == trimmed[7] == (FORMULA, TRIMMED)
    # the untrimmed records keep the entries the formula gives
    assert {r: p[0] for r, p in seen.items() if r not in (2, 7)} == \
           {r: p[1] for r, p in seen.items() if r not in (2, 7)}

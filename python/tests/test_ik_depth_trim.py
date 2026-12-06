"""International_Karate's records 5 and 17 give up 5 calls of period for the
original's depth (`international-karate-classic-depth-trim`; figures
historical, -t 180 at v0.5.700, one song under `presets.json`).

Both carry a small classic vibrato (bytes $10 and $11: bound 2, shift 0 and 1).
At -S10 with the gate stretch 11/10 and 33-call rows the entry is `($93, n)`:
21 calls a half-period. `_rate_shift(11)` rounds 11 down to 8, so the swing
`(cmp + 2) * (I >> rshift)` is 11/8 of the original's. The trim is derived,
not swept: `bound * 2**rshift` = 2 * 8 = 16 calls, 21 - 16 = 5.

`bend` 1.10 -> 1.05, `travel` 1.06 -> 1.00, `vib` 0.87 -> 0.88; no printed
column falls. `heard.py` instr 0.854 -> 0.851 (pitch 45 -> 49) is the price.
The byte-$2B records 6, 8 and 18 (13 calls by the same rule) are refused: the
printed frame-sampled `depth` falls 1.08 -> 0.87 although the per-call read
goes 1.18 -> 0.98. Records 2 and 19 move no scored column and keep their bytes.
"""
import json
import pathlib
import sys

from corpus import CORPUS, needs_corpus

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))
import h2g.goatwriter.vibrato as V                            # noqa: E402
from h2g.goatwriter import _classic_vibrato_entry, _rate_shift  # noqa: E402

SID = CORPUS / "International_Karate.sid"
NAME = "International Karate"
PRESETS = PYTHON_ROOT.parent / "presets.json"
MULT, GATE, ROWS = 10, 10, 33
TRIMMED_RECORDS = {5: 0x10, 17: 0x11}          # record -> vibrato byte


def _formula(byte):
    return _classic_vibrato_entry(byte, MULT, ROWS, gate_skip=GATE)


def test_trim_is_calls_minus_bound_times_two_to_the_rate_shift():
    shift = _rate_shift(MULT * (GATE + 1) / GATE)
    assert shift == 3                           # 11 rounds to 8
    for record, byte in TRIMMED_RECORDS.items():
        bound = (byte & 0x78) >> 3
        calls = (_formula(byte)[0] & 0x7F) + 2
        assert V.CLASSIC_DEPTH_CMP_TRIM[(NAME, record)] == calls - bound * 2 ** shift
        assert calls - V.CLASSIC_DEPTH_CMP_TRIM[(NAME, record)] == 16


def test_the_trim_takes_five_calls_off_records_5_and_17_only():
    for record, byte in TRIMMED_RECORDS.items():
        formula = _formula(byte)
        out = V._depth_trimmed(NAME, record, formula)
        assert out == (formula[0] - 5, formula[1])
    for record in (2, 6, 8, 18, 19, 0, 20):
        entry = _formula(0x2B)
        assert V._depth_trimmed(NAME, record, entry) == entry
    assert V._depth_trimmed("Kentilla", 5, _formula(0x10)) == _formula(0x10)


@needs_corpus
def test_convert_trims_exactly_records_5_and_17_and_no_other_record(monkeypatch):
    import fidelity
    from h2g.convert import convert

    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "International_Karate.sid")
    seen: dict = {}
    real = V._depth_trimmed

    def spy(name, record, entry):
        out = real(name, record, entry)
        if name == NAME and entry is not None:
            seen[record] = (entry, out)
        return out

    monkeypatch.setattr(V, "_depth_trimmed", spy)
    convert(str(SID), **opts)
    assert seen, "International_Karate reached no classic-vibrato record"
    trimmed = {r: pair for r, pair in seen.items() if pair[0] != pair[1]}
    assert sorted(trimmed) == [5, 17]
    assert trimmed[5][0] == _formula(0x10) and trimmed[17][0] == _formula(0x11)
    assert trimmed[5][1][0] == trimmed[5][0][0] - 5
    assert trimmed[17][1][0] == trimmed[17][0][0] - 5
    # the refused records keep the entries the formula gives
    assert sorted(r for r in seen if r not in (5, 17)) == [2, 6, 8, 18, 19]

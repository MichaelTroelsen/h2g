"""table_ledger.py: every refusal for lack of table room is seen, the grants
add up to the finished song, and the song is the one the converter writes.

The tool loads its own rewritten `h2g`, so it runs in a process of its own.
"""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import table_ledger
from corpus import CORPUS, THRUST_BUDGETS, needs_corpus

PYTHON = Path(table_ledger.__file__).resolve().parent

# Songs that convert in a second or two, and between them are refused in every
# table but the pattern table: (pass, table) -> the comparisons that say no. A
# pass that gets its room, or a new preset, takes a line out on purpose; a line
# that goes while the song's bytes stay is a refusal nobody sees.
REFUSED = {
    "Commando": {
        ("pulse.build_pulse_phase_table", "pulse"): [
            "goatwriter/pulse.py:_lay_pulse_phase_pass: len(entries) + len(block) + held_back(i) > _gw_constants.GT_MAX_TABLELEN",
        ],
    },
    "Delta_Mix-E-Load_loader": {
        ("filters._filter_entries", "filter"): [
            "goatwriter/filters.py:_filter_entries_once: len(entries) + len(block) > GT_MAX_FILT - (loop.size if loop else 0)",
        ],
    },
    "International_Karate": {
        ("wavetable._wavetable_layout_guarded [record programs]", "wave"): [
            "goatwriter/wavetable.py:_drum_entries: min(want, room)",
        ],
        ("drum_held.drum_held_plan", "wave"): [
            "goatwriter/drum_held.py:drum_held_plan: used + size <= room",
        ],
        ("drum_pre_onset.write_drum_pre_onset", "wave"): [
            "goatwriter/drum_pre_onset.py:write_drum_pre_onset: room < 1",
        ],
        ("past_table_wave.pin_past_table_wave_notes", "wave"): [
            "past_table_wave.py:retarget_mixed_steps: used + size <= wave_room",
        ],
    },
    "Pandora": {
        ("regrid_passes.write_regrid_passes", "order"): [
            "regrid_passes.py:_loop_passes: min(period // gcd(period, rows), (MAX_TRACK_LEN - 3 - back) // (stop - back))",
        ],
    },
    "Rock_Tells_the_Tale": {
        ("pulse._pulse_layout", "pulse"): [
            "goatwriter/pulse.py:_lay_out_pulse: len(entries) + len(block) + reserve > _gw_constants.GT_MAX_TABLELEN",
            "goatwriter/pulse.py:_lay_out_pulse: len(entries) + len(block) > _gw_constants.GT_MAX_TABLELEN",
        ],
    },
    "Sanxion": {
        ("vibrato_phase.phase_classic_vibrato", "wave"): [
            "vibrato_s1.py:_choose: len(table.wtbl) + cost > GT_MAX_TABLELEN",
        ],
        ("pulse.build_pulse_phase_table", "pulse"): [
            "goatwriter/pulse.py:_lay_pulse_phase_pass: len(entries) + len(block) + held_back(i) > _gw_constants.GT_MAX_TABLELEN",
            "goatwriter/pulse.py:_lay_pulse_phase_pass: len(entries) + len(block) + held_back(i, laying=(program, loop)) > _gw_constants.GT_MAX_TABLELEN",
            "goatwriter/pulse.py:_lay_pulse_phase_pass: len(entries) + len(block) > _gw_constants.GT_MAX_TABLELEN",
        ],
    },
    "Thrust": {
        ("wavetable._wavetable_layout_guarded [record programs]", "wave"): [
            "goatwriter/arpeggio.py:nibble_arp_entries: len(left) > budget",
            "goatwriter/arpeggio.py:ticked_nibble_arp_entries: len(left) > budget",
            "goatwriter/arpeggio.py:ticked_arp_entries: len(frame0) + len(tl2) + 1 + sum((1 + len(h) for h in cycle_holds)) > budget",
            "goatwriter/wavetable.py:_wavetable_entries: len(frame0) + len(tl) + 4 <= budget",
            "goatwriter/wavetable.py:_drum_entries: min(want, room)",
            "goatwriter/arpeggio.py:gateoff_nibble_arp_entries: len(left) > budget",
        ],
        ("drum_long.drum_long_plan", "wave"): [
            "goatwriter/drum_long.py:drum_long_plan: room < 0",
            "goatwriter/drum_long.py:drum_long_plan: min(k, chain)",
        ],
        ("vibrato_phase.phase_classic_vibrato", "wave"): [
            "vibrato_phase.py:lay: len(wtbl) + cost > GT_MAX_TABLELEN - row_reserve",
        ],
        ("vibrato_phase.phase_classic_vibrato", "instr"): [
            "vibrato_phase.py:lay: count + len(bases) < limit",
        ],
    },
}


def _presets():
    doc = json.loads((PYTHON.parent / "presets.json").read_text(encoding="utf-8"))
    doc["songs"]["Thrust.sid"].update(THRUST_BUDGETS)
    return doc


@pytest.fixture(scope="module")
def ledger(tmp_path_factory):
    out = tmp_path_factory.mktemp("ledger") / "ledger.json"
    doc = _presets()
    presets = out.with_name("presets.json")
    presets.write_text(json.dumps(doc), encoding="utf-8")
    subprocess.run([sys.executable, str(PYTHON / "table_ledger.py"), str(CORPUS),
                    "--songs", *REFUSED, "--json", str(out),
                    "--presets", str(presets)],
                   check=True, cwd=PYTHON, capture_output=True, text=True)
    return {r["file"][:-4]: r for r in json.loads(out.read_text(encoding="utf-8"))}


@needs_corpus
@pytest.mark.parametrize("song", REFUSED)
def test_the_refusals_of_a_song_are_seen(ledger, song):
    seen = {(p["pass"], p["table"], site)
            for p in ledger[song]["passes"] if p["requests"] for site in p["sites"]}
    want = {(*key, site) for key, sites in REFUSED[song].items() for site in sites}
    assert want - seen == set()
    for p in ledger[song]["passes"]:
        assert not p["requests"] or (p["refused"] > 0 and p["short"] > 0), p


@needs_corpus
@pytest.mark.parametrize("song", REFUSED)
def test_the_grants_add_up_to_the_finished_song(ledger, song):
    row = ledger[song]
    assert row["mismatch"] == []
    assert row["granted"] == row["used"]
    writer = {p["table"]: p["granted"] for p in row["passes"]
              if p["pass"] == "(writer)"}
    assert writer == ({"filter": 2} if row["empty_filter_default"] else {})


@needs_corpus
@pytest.mark.parametrize("song", REFUSED)
def test_the_ledger_converts_to_the_converters_own_bytes(ledger, song):
    import inspect

    import fidelity
    from h2g.convert import convert
    presets = _presets()
    keys = inspect.signature(convert).parameters
    opts = {k: v for k, v in
            fidelity._preset_opts(presets, song + ".sid").items() if k in keys}
    blob = convert(str(CORPUS / f"{song}.sid"), log=lambda _m: None, **opts)
    assert ledger[song]["sha1"] == hashlib.sha1(blob).hexdigest()


def test_the_registries_match_the_source():
    assert table_ledger.audit() == []


def test_every_line_that_tests_a_limit_by_name_is_a_site():
    """Read off the text, not the syntax tree the tool reads."""
    sites = table_ledger.all_sites()
    seen = {(s.file, n) for s in sites for n in range(s.line, s.line + 6)}
    names = "|".join(n for n, t in table_ledger.LIMITS.items() if t != "rows")
    test = re.compile(rf"^\s*(if|elif|while|or|and)\b[^#]*(<=?|>=?)\s*({names})\s*"
                      r"(:|\)|and\b|or\b|$)")
    lost, tested = [], 0
    for file in sorted((PYTHON / "h2g").rglob("*.py")):
        rel = file.relative_to(PYTHON / "h2g").as_posix()
        for n, line in enumerate(file.read_text("utf-8").splitlines(), 1):
            if test.match(line):
                tested += 1
                if (rel, n) not in seen:
                    lost.append(f"{rel}:{n}: {line.strip()}")
    assert tested > 60
    assert lost == []


def test_a_priced_pass_is_one_the_ledger_can_name():
    """A worth under a misspelt pass would read `unknown` for ever."""
    names = ({(p, t) for p, t, _s in table_ledger.WORTH}
             | {(p, None) for p in table_ledger.GAVE})
    for label, table in names:
        module, function = label.split(".")
        files = [f for f in (PYTHON / "h2g").rglob(f"{module}.py")]
        assert any(re.search(rf"^def {function}\(", f.read_text("utf-8"), re.M)
                   for f in files), label
        assert table is None or table in table_ledger.TABLES

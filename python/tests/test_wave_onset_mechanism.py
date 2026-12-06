"""Dragons_Lair_Part_II's startup call phase: a JMP-form gate whose init PRIMES
its cell (`call_phase.primed_gate_byte`).

    CC25  LDA $C4F7,X / STA $C06A / STA $C502         ; the init: reload and cell
    C0E2  DEC $C502 / BPL +8 / LDA #$03 / STA $C502 / JMP past   ; the gate

The gate's reload `STA` is NOT the one store to the cell: the init stores the
subtune's skip into it as well (`arpeggio._init_primes_outer`). So the image
byte at `$C502` belongs to no subtune, `arpeggio.nibble_gate_byte` declines
(`writes != 1`), and `startup_phase` -- which needs the cell's start byte to
place the packed song's first row on the original's frame grid -- declined with
it, leaving the song on gt2reloc's default call phase. The start subtune's row
is exact (8 calls at -S3 == 2 frames x 4 x 3 / 3), so ours ticked the right
RATE on the wrong PHASE: the original's rows run 5,6,5 frames, ours 6,5,5, and
one attack in three on every voice sat a frame late (onset_timing .666 at
-t 180, wave .947, gate .487 -- the 556 `gate_ours_silent` frames equal the 556
`onset_timing_late` attacks).

The init interpreter (`arpeggio._init_cells`) reads the byte the cell holds
when the subtune starts (3); `best_startup` then picks instrument 63's AD 17
where the default is 18. Measured with --presets --sound at -t 180 against the
v0.5.698 index: wave .9468 -> .9953, otime .6661 -> 1.0000, gate .5204 -> .6680,
tiefr 83 -> 91%, ctrl .77 -> .83, cents .978 -> .991; no printed column falls.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import _detect_tables, convert              # noqa: E402
from h2g.goatwriter import arpeggio, call_phase, tempo       # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Dragons_Lair_Part_II.sid"

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")
needs_gt2reloc = pytest.mark.skipif(
    not pathlib.Path(fidelity.GT2RELOC).exists(),
    reason="no gt2reloc on this machine")


def _presets() -> dict:
    return json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))


def _read(name):
    sid = load_sid(str(CORPUS / name))
    sid, det = _detect_tables(sid, lambda *_: None)
    speeds = tempo.find_song_speeds(sid, det)
    m = tempo.file_multiplier(sid, speeds, True)
    tempos = [tempo.tempo_command_value(sid, s, speeds, m, True)
              for s in range(max(sid.subtunes, 1))]
    return sid, det, m, tempos


@needs_corpus
def test_the_image_byte_is_not_the_cell_and_the_init_run_reads_it():
    sid = load_sid(str(CORPUS / NAME))
    assert call_phase.jmp_gate(sid)
    assert arpeggio.nibble_gate_byte(sid) is None       # a second store: the init
    cells = call_phase.jmp_gate_cells(sid)
    assert cells[0] == 0xC502
    # The start subtune (PSID index 0, player song 9) starts the cell at its
    # own skip, 3; the image holds 1.
    assert sid.data[sid.to_offset(0xC502)] == 1
    assert call_phase.primed_gate_byte(sid, sid.start_song - 1) == 3
    assert tempo.outer_gate_skip(sid, 9) == 3


@needs_corpus
def test_the_start_subtune_gets_a_one_call_shorter_startup_row(monkeypatch):
    sid, det, m, tempos = _read(NAME)
    assert m == 3
    s0 = tempo.pack_subtune(tempo.find_song_speeds(sid, det), sid.start_song)
    assert (s0, tempos[s0]) == (9, 8)                    # 8 * 3 == 2 * 4 * 3 : exact
    phase = call_phase.startup_phase(sid, det, m, tempos)
    assert phase is not None
    assert (phase.tempo, phase.default) == (17, 18)
    assert phase.mismatched == 0 and phase.default_mismatched > 0
    monkeypatch.setattr(call_phase, "PRIMED_GATE_BYTE", False)
    assert call_phase.startup_phase(sid, det, m, tempos) is None


@needs_corpus
def test_where_both_readings_exist_they_agree_across_the_corpus():
    """`primed_gate_byte` is the init run's reading of the cell the image byte
    stands for; wherever `nibble_gate_byte` reads one, the two are equal, so
    taking the init run only where the image declines moves nothing else."""
    seen = []
    for path in sorted(CORPUS.glob("*.sid")):
        sid = load_sid(str(path))
        if not call_phase.jmp_gate(sid):
            continue
        image = arpeggio.nibble_gate_byte(sid)
        primed = call_phase.primed_gate_byte(sid, max(0, sid.start_song - 1))
        if image is not None and primed is not None:
            assert image == primed, path.name
            seen.append(path.name)
        if image is None and primed is not None:
            seen.append("only:" + path.name)
    assert len(seen) > 20
    only = sorted(s[5:] for s in seen if s.startswith("only:"))
    assert only == ["Auf_Wiedersehen_Monty.sid", "Dragons_Lair_Part_II.sid",
                    "Kings_of_the_Beach_ingame.sid", "Knucklebusters.sid"]


@needs_corpus
def test_only_dragons_lair_part_ii_changes_among_the_files_the_init_run_newly_reads(monkeypatch):
    """The four files the init run reads and the image does not:
    Auf_Wiedersehen_Monty runs at -S1 (no phase to be on),
    Kings_of_the_Beach_ingame's default is already as good as any phase and
    Knucklebusters' start subtune row is not the gate's exact average, so their
    startup rows stay as they were."""
    changed = []
    for name in ("Auf_Wiedersehen_Monty.sid", "Dragons_Lair_Part_II.sid",
                 "Kings_of_the_Beach_ingame.sid", "Knucklebusters.sid"):
        sid, det, m, tempos = _read(name)
        on = call_phase.startup_phase(sid, det, m, tempos)
        monkeypatch.setattr(call_phase, "PRIMED_GATE_BYTE", False)
        off = call_phase.startup_phase(sid, det, m, tempos)
        monkeypatch.undo()
        if on != off:
            changed.append(name)
    assert changed == [NAME]


@needs_corpus
def test_the_record_reaches_the_converted_song():
    import songview
    opts = fidelity._preset_opts(_presets(), NAME)
    blob = convert(str(CORPUS / NAME), log=lambda m: None, **opts)
    song = songview.parse_sng(blob)
    last = song.instruments[-1]
    assert last.name == "Startup tempo" and last.ad == 17


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_onsets_land_on_the_originals_frames_through_the_packed_file(
        tmp_path, monkeypatch):
    """onset_timing at 60 s through fidelity.main: 1.000 with the init-primed
    cell, .666 without it."""
    (tmp_path / "in").mkdir()
    (tmp_path / "in" / NAME).write_bytes((CORPUS / NAME).read_bytes())
    got = {}
    for primed in (False, True):
        monkeypatch.setattr(call_phase, "PRIMED_GATE_BYTE", primed)
        out = tmp_path / str(primed)
        out.mkdir()
        rc = fidelity.main([str(tmp_path / "in"), "-t", "60",
                            "--presets", str(REPO_ROOT / "presets.json"),
                            "--workdir", str(out / "wd"),
                            "--json", str(out / "row.json"),
                            "-o", str(out / "row.md")])
        assert rc == 0
        row = json.loads((out / "row.json").read_text(encoding="utf-8"))[0]
        got[primed] = row["onset_timing"]
        monkeypatch.undo()
    assert got[False] < 0.8 and got[True] >= 0.99, got

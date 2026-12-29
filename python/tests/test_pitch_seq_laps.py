"""`pitch_seq_laps`: a loop whose laps fetch their bit-$10 notes on other
phases, written out lap by lap on a file with no tie to phase.

Pygmies_Revenge's loop is 3712 rows of four calls, 14848 frames, and the cell
its pitch sequence reads (`$16A6`, DEC every call, reloaded with 2) has a
period of three and runs on over the restart: 14848 mod 3 = 1, so every lap
fetches every note one step further on. One lap of pattern copies replayed the
first lap's phases for ever; at 600 s, 3904 frames of the second lap stood over
50 cents off, none of the first (v0.5.766 + round 78, historical, C:/t/pygmies-
revenge-pitch-changes-by-record).

`pitch_tie_phase` with `phase_split_over_passes` writes the laps out too, but
only where legato ties are phased; this file has none, and the pair moved no
byte of it. The vibrato's own classes are read lap by lap with the same rows
(`vibrato_phase._note_phases`): the player's `$83` rows repeat, its counter
does not.
"""
import json
import pathlib
import re
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import presets                                               # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.patterns import MAX_PATTERNS                        # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
LAP = 14848                     # frames, 3712 rows of four calls
FIRST_CYCLE = 3                 # laps the three-step cell takes to come round

pytestmark = needs_corpus
needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")


def _convert(name="Pygmies_Revenge.sid", **extra):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name)
    opts.update(extra)
    seen = []
    real = convert_module.phase_classic_vibrato

    def spy(blob, sid, det, multiplier, log=None):
        seen.append((bytes(blob), sid, det))
        return real(blob, sid, det, multiplier, log)

    convert_module.phase_classic_vibrato = spy
    try:
        out = bytes(convert_module.convert(str(CORPUS / name),
                                           log=lambda *_: None, **opts))
    finally:
        convert_module.phase_classic_vibrato = real
    return out, seen[0]


@pytest.fixture(scope="module")
def lapped():
    return _convert(pitch_seq_laps=True)


@pytest.fixture(scope="module")
def one_lap():
    return _convert(pitch_seq_laps=False)


def _voice(blob, v):
    """The patterns a voice of subtune 0 plays from its restart to its end."""
    at = 101                    # GTS5: the header, then the subtune count
    for _ in range(v):
        at += 2 + blob[at]
    track = list(blob[at + 1:at + 2 + blob[at]])
    end = track.index(0xFF)
    return [b for b in track[track[end + 1]:end] if b < MAX_PATTERNS]


def test_the_loop_is_written_out_until_the_cell_comes_round(lapped, one_lap):
    for v in (0, 1, 2):
        once, laps = _voice(one_lap[0], v), _voice(lapped[0], v)
        assert len(laps) == FIRST_CYCLE * len(once)
    # Voice 1 holds the sequence's records; its laps are not one another's.
    body = _voice(lapped[0], 1)
    n = len(body) // FIRST_CYCLE
    assert len({tuple(body[i * n:(i + 1) * n])
                for i in range(FIRST_CYCLE)}) == FIRST_CYCLE


def test_every_lap_has_its_vibrating_notes(lapped, one_lap):
    notes = vp.note_phases(*lapped[1], slides=True)
    per_lap = [sum(LAP * k <= n["frame"] < LAP * (k + 1) for n in notes)
               for k in range(FIRST_CYCLE)]
    # A lap's last notes have no follower to end them where the file stops.
    once = len(vp.note_phases(*one_lap[1], slides=True))
    assert 1000 < once and 0 <= per_lap[0] - once <= 3
    # The first lap alone opens on the rows voice 1 has no instrument for.
    assert max(per_lap) - min(per_lap) <= 40


@needs_siddump
def test_the_later_laps_are_read_on_from_the_players_counter(lapped):
    """The model's counter against `$1003,X` of the original on the frames of
    the second lap."""
    seconds = 340
    out = subprocess.run(
        [str(fidelity.SIDDUMP), str(CORPUS / "Pygmies_Revenge.sid"), "-a0",
         f"-t{seconds}", "-w1003,1004,1005"],
        capture_output=True, text=True).stdout
    rows = {}
    for line in out.splitlines():
        m = re.match(r"\|\s*(\d+) \|", line)
        if m:
            rows[int(m.group(1))] = [int(x, 16)
                                     for x in line.split("|")[-2].split()]
    checked = bad = 0
    for note in vp.note_phases(*lapped[1], slides=True):
        if note["frame"] < LAP:
            continue
        for j, off in note["offsets"].items():
            f = note["frame"] + j
            if f < seconds * 50 - 1:
                checked += 1
                bad += (rows[f][note["place"][0] % 3]
                        != off + (note["bound"] >> 1))
    assert checked > 1000
    assert bad == 0


def test_a_file_with_no_pitch_sequence_is_unmoved():
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Commando.sid")
    got = [bytes(convert_module.convert(str(CORPUS / "Commando.sid"),
                                        log=lambda *_: None,
                                        **{**opts, "pitch_seq_laps": on}))
           for on in (False, True)]
    assert got[0] == got[1]


def test_the_option_is_declared_per_song_and_never_a_default():
    assert "pitch_seq_laps" in presets.EXCLUDED_FROM_ALWAYS
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    assert "pitch_seq_laps" not in doc["always"]

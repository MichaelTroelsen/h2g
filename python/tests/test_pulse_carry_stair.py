"""`pulse_carry_stair` (five-title-tunes-later-loop-passes, base 51680b3).

5_Title_Tunes' voices 2 and 3 bring their pulse sweeps round after 11 laps of
the song; `pulse_phase_passes` writes the 3 the pattern table holds, so from
183.9 s the orderlist replays the first lap's phases while the original's sweep
has moved on: over 600 s, voice 3's width matched the original on 9% of the
frames of passes 4-9 and `aud` stood at .939 after minute three against .973
before. `goatwriter.pulse_carry_stair` lays the player's own staircase as a
running loop, so a later lap costs no pattern and all 11 are written.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import presets                                               # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_mod                       # noqa: E402
from h2g import patterns                                     # noqa: E402
from h2g.goatwriter import pulse_carry_stair as stair_mod    # noqa: E402

TITLE = CORPUS / "5_Title_Tunes.sid"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
# One lap of the song is 3072 frames; frames 9216.. are passes 4 and 5, the
# first the 3-lap orderlist replays.
LATE = range(9216, 15360)


def _doc() -> dict:
    return json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))


def _title(stair: bool):
    lines: list = []
    opts = fidelity._preset_opts(_doc(), TITLE.name)
    opts.update(pulse_phase=True, pulse_phase_passes=True,
                pulse_carry_stair=stair)
    blob = convert_mod.convert(str(TITLE), log=lines.append, **opts)
    return fidelity.legalise_restarts(bytes(blob))[0], lines


@pytest.fixture(scope="module")
def both():
    return _title(False), _title(True)


def test_a_loop_is_the_staircase_and_a_wait_is_an_entry():
    st = stair_mod.Stair(0x880, 2, 0x80, 2)
    rows, at = stair_mod.stair_rows(st, 10)
    assert [st.width(s) for s in range(st.length)] == [
        0x880, 0x880, 0x900, 0x900, 0x980, 0x980, 0x900, 0x900]
    # a set row and a one-call wait a step, then the jump to the first
    assert rows == [(0x88, 0x80), (1, 0), (0x89, 0x00), (1, 0),
                    (0x89, 0x80), (1, 0), (0x89, 0x00), (1, 0), (0xFF, 11)]
    assert [at[s] for s in range(st.length)] == list(range(11, 19))


def test_an_entry_inside_a_wait_is_not_charged_its_held_call():
    st = stair_mod.Stair(0x880, 2, 0x80, 2)
    body = [(True, [0x800, 0x800, 0x900, 0x900])]
    # the note's first call runs no row; position 1 is step 0's wait, so the
    # next writes nothing either, and $900 follows for two calls
    assert stair_mod._play(st, 1, body, True) == (0, 4)
    assert stair_mod._play(st, 1, body)[0] == 0x80


def test_the_option_is_per_song_never_a_default():
    assert "pulse_carry_stair" in presets.EXCLUDED_FROM_ALWAYS
    assert "pulse_carry_stair" not in _doc()["always"]


@needs_corpus
def test_off_it_changes_no_byte(both):
    (off, lines), _ = both
    opts = fidelity._preset_opts(_doc(), TITLE.name)
    opts.update(pulse_phase=True, pulse_phase_passes=True)
    opts.pop("pulse_carry_stair", None)
    plain = fidelity.legalise_restarts(bytes(convert_mod.convert(
        str(TITLE), log=lambda m: None, **opts)))[0]
    assert off == plain
    assert not any("Pulse stair" in m for m in lines)


@needs_corpus
def test_every_lap_of_the_period_is_written_and_every_player_kept(both):
    (off, off_lines), (on, on_lines) = both
    assert on != off
    laid = next(m for m in on_lines if m.startswith("Pulse stair"))
    said, heard = (int(x) for x in
                   laid.split("call late) on ")[1].split(" calls")[0]
                   .split(" of "))
    assert said > heard * 0.999, laid
    assert any("voice 1 loops its sweep every 11 pass" in m for m in on_lines)
    assert any("voice 2 loops its sweep every 11 pass" in m for m in on_lines)
    for lines in (off_lines, on_lines):
        assert any(m.startswith("Players.") and "4 of 4" in m
                   for m in lines), [m for m in lines if "Players" in m]
    assert (next(m for m in on_lines if "4 of 4" in m)
            == next(m for m in off_lines if "4 of 4" in m))


@needs_corpus
def test_the_later_passes_keep_the_originals_width(both, tmp_path):
    if not (pathlib.Path(fidelity.SIDDUMP).exists()
            and pathlib.Path(fidelity.GT2RELOC).exists()):
        pytest.skip("siddump or gt2reloc not built")
    seconds = LATE.stop // 50 + 1

    def widths(path):
        trace = fidelity.run_siddump(path, seconds, 0, fidelity.SIDDUMP)
        return [fidelity.register_timeline(trace[v].pulse_events,
                                           LATE.stop + 8) for v in range(3)]

    original = widths(TITLE)
    shares = {}
    for name, (sng, _) in zip(("off", "on"), both):
        (tmp_path / name).mkdir()
        ours = widths(fidelity.pack_sid(sng, tmp_path / name,
                                        fidelity.GT2RELOC, 1, original=TITLE))
        # ours is 5 rows behind the original: the packed player's start
        shares[name] = [sum(original[v][f] == ours[v][f + 5] for f in LATE)
                        / len(LATE) for v in range(3)]
    assert shares["off"][2] < 0.2, shares
    assert all(s > 0.95 for s in shares["on"]), shares

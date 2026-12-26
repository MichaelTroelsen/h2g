"""master_fade on a LOOPING tune: the volume comes back, and the loop's later
passes keep their pulse phases (Thing_on_a_Spring).

`$C0C0`: `LDA #$47 / SEC / SBC $C46F / CMP #$0F / BCC +2 / LDA #$0F / STA
$D418`, on every row fetch. Voice 2's list holds 80 positions, so the fade is
positions $39..$47 and the fetch at $48 writes $0F again. Without that write
every pass after the first is silent.

`pulse_dwell_long` is the other half of the same two files' difference: one
lap of loops replays the first pass's widths, and the player's run free.
"""
import json
from pathlib import Path

import fidelity as F
from corpus import CORPUS, needs_corpus
from h2g import patterns as P
from h2g.convert import convert
from h2g.detect import master_fade_every_fetch
from h2g.sidfile import load_sid

REPO = Path(__file__).resolve().parents[2]
NAME = "Thing_on_a_Spring.sid"


def _opts(**over):
    doc = json.loads((REPO / "presets.json").read_text("utf-8"))
    return dict(F._preset_opts(doc, NAME), **over)


def _flat(track):
    out, rep = [], 1
    for b in track:
        if b == 0xFF:
            break
        if 0xD0 <= b < 0xE0:
            rep = b - 0xCF
        elif b < 0xD0:
            out += [b] * rep
            rep = 1
    return out


@needs_corpus
def test_the_write_follows_the_status_byte_except_behind_the_instrument():
    assert master_fade_every_fetch(load_sid(str(CORPUS / NAME)))
    assert not master_fade_every_fetch(load_sid(str(CORPUS / "Confuzion.sid")))


@needs_corpus
def test_the_volume_is_restored_at_the_position_past_the_fade():
    """SABOTAGE TARGET: dropping the `marks[min(after)] = 0x0F` of
    `convert._master_fade_positions`."""
    from songview import parse_sng                          # noqa: PLC0415
    song = parse_sng(convert(str(CORPUS / NAME), log=lambda m: None,
                             **_opts(master_fade=True, pulse_dwell=False)))
    level = {p: pat[3] for p, pat in enumerate(song.patterns)
             if len(pat) > 3 and pat[2] == P.CMD_SETMASTERVOL}
    voice2 = [level[p] for p in _flat(song.tracks[2]) if p in level]
    assert voice2 == list(range(14, -1, -1)) + [15]


@needs_corpus
def test_the_dwell_loops_are_planned_past_one_lap_of_the_song():
    """One lap is 11424 frames (228 s). SABOTAGE TARGET: `_furthest`
    returning None."""
    lines: list = []
    long = convert(str(CORPUS / NAME), log=lines.append,
                   **_opts(pulse_dwell_long=True))
    planned = [int(line.split()[-2]) for line in lines
               if "planned for" in line]
    assert planned and 228 < planned[0] <= 600
    assert long != convert(str(CORPUS / NAME), log=lambda m: None,
                           **_opts(pulse_dwell_long=False))

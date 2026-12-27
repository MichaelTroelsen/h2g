"""master_fade_fetch_row: each fade `D0v` on the row the original writes it.

The row-fetch spelling writes `$D418` on every fetch, on any voice, and the
position it subtracts steps on the fetch of a pattern's LAST row. So a new
level reaches the chip while the previous pattern is still playing wherever
another voice fetches during that last row. `master_fade` alone puts the `D0v`
on row 0 of the next pattern.

The expected ticks are the originals' own `$D418` writes (siddump, 600 s,
start subtune, v0.5.751 task master-fade-on-four-more-songs), in rows of the
song: `frame // frames_per_row`, 2 for Master_of_Magic, 2.2 for Spellbound
(its outer gate skips a call), 3 for Zoids, 8/3 for Chain_Reaction.
"""
import json
from pathlib import Path

import pytest

import fidelity as F
from corpus import CORPUS, needs_corpus
from h2g import patterns as P
from h2g.convert import convert
from h2g.master_fade import apply_fetch_fades, fetch_places
from songview import parse_sng

REPO = Path(__file__).resolve().parents[2]

# name: (frames per row, the original's (frame, level) writes, first pass)
TRACE = {
    "Master_of_Magic": (2, [
        (13425, 14), (13521, 13), (13617, 12), (13713, 11), (14465, 10),
        (15233, 9), (15329, 8), (15425, 7), (15521, 6), (15617, 5),
        (15713, 4), (15809, 3), (15905, 2), (16001, 1), (16097, 0),
        (16193, 15)]),
    "Spellbound": (2.2, [
        (15066, 14), (15207, 13), (15348, 12), (15489, 11), (15629, 10),
        (15770, 9), (15911, 8), (16052, 7), (16193, 6), (16333, 5),
        (16474, 4), (16615, 3), (16756, 2), (16897, 1), (17037, 0),
        (17108, 15)]),
    "Zoids": (3, [
        (12457, 14), (12649, 13), (12841, 12), (13033, 11), (13225, 10),
        (13417, 9), (13609, 8), (13729, 7), (13921, 6), (14113, 5),
        (14305, 4), (14497, 3), (14689, 2), (14881, 1), (15073, 0),
        (15265, 15)]),
    "Chain_Reaction": (8 / 3, [
        (11863, 14), (11938, 13), (12034, 12), (12109, 11), (12205, 10),
        (12279, 9), (12375, 8), (12450, 7), (12546, 6), (12621, 5),
        (12717, 4), (12791, 3), (12887, 2), (12962, 1), (13058, 0),
        (13229, 15)]),
}

# Levels whose row is a tied note (`CMD_TONEPORTA` 0 holds the command
# column), so the `D0v` takes the next row: one row after the original.
ONE_ROW_LATE = {"Master_of_Magic": {10, 9, 8, 7}, "Zoids": set(range(8))}


def _convert(name, **over):
    doc = json.loads((REPO / "presets.json").read_text("utf-8"))
    opts = dict(F._preset_opts(doc, name + ".sid"), **over)
    return convert(str(CORPUS / (name + ".sid")), log=lambda m: None, **opts)


def _writes(song, track):
    """[(row, level)] of every `CMD_SETMASTERVOL` along one orderlist."""
    out, t, rep = [], 0, 1
    for b in song.tracks[track]:
        if b == 0xFF:
            break
        if 0xD0 <= b < 0xE0:
            rep = b - 0xCF
            continue
        if b >= 0xD0:
            continue
        pat = song.patterns[b]
        for _ in range(rep):
            for r in range(len(pat) // 4):
                if pat[4 * r] == P.GT_END_PATTERN:
                    break
                if pat[4 * r + 2] == P.CMD_SETMASTERVOL:
                    out.append((t, pat[4 * r + 3]))
                t += 1
        rep = 1
    return out


@needs_corpus
@pytest.mark.parametrize("name", sorted(TRACE))
def test_each_level_lands_on_the_row_the_original_wrote_it(name):
    """SABOTAGE TARGET: `fetch_places` returning {} (every level back on row 0
    of its pattern), or the version-9 gate in `convert`."""
    per_row, trace = TRACE[name]
    # One pass a list: the options that write the later ones out write its
    # fades again as well.
    song = parse_sng(_convert(name, master_fade=True,
                              master_fade_fetch_row=True,
                              pulse_dwell_long=False,
                              pulse_phase_lap_recut=False))
    late = ONE_ROW_LATE.get(name, set())
    assert _writes(song, 2) == [(int(f // per_row) + (lv in late), lv)
                                for f, lv in trace]


@needs_corpus
@pytest.mark.parametrize("name", ["Zoids", "Thing_on_a_Spring"])
def test_the_row_option_alone_changes_nothing(name):
    assert (_convert(name, master_fade=False, master_fade_fetch_row=True)
            == _convert(name, master_fade=False, master_fade_fetch_row=False))


@needs_corpus
def test_chain_reaction_is_read_only_with_the_row_option():
    """Its restore lies past the last position, which row 0 cannot hold: a
    fade without it would leave the looping tune silent."""
    assert (_convert("Chain_Reaction", master_fade=True,
                     master_fade_fetch_row=False)
            == _convert("Chain_Reaction", master_fade=False,
                        master_fade_fetch_row=False))


def test_a_write_before_the_position_starts_belongs_to_the_one_before():
    places = fetch_places({1: 3, 2: 2, 3: 15}, {1: 4, 2: 6, 3: 11},
                          {0: 0, 1: 4, 2: 8, 3: 12})
    assert places == {1: (1, 0, 4), 2: (1, 2, 4), 3: (2, 3, 4)}


def test_a_taken_command_column_hands_the_write_to_the_next_row():
    blank = [P.GT_NO_NOTE, 0, 0, 0]
    pat = [0x60, 1, 0, 0] + blank + [P.GT_NO_NOTE, 0, 1, 5] + blank
    pats = [pat]
    new = [0, 0]
    n = apply_fetch_fades(new, {0: 0, 1: 1}, {1: 7}, {1: (0, 2, 4)}, pats, {})
    assert n == 1 and new == [1, 0]
    assert pats[1][4 * 3 + 2:4 * 3 + 4] == [P.CMD_SETMASTERVOL, 7]
    assert pats[1][4 * 2 + 2:4 * 2 + 4] == [1, 5]

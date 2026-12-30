"""Attacks that only went missing past the three minutes `FIDELITY.md` traces.

A notes check at `-t 600` (task notes-lost-after-the-third-minute) found four
tunes whose notes matched at `-t 180` and not at ten minutes, from three
causes: a drum-record rest no note follows (`goatwriter.sfx_trail_rest`), a
tie after a program that ends gate-off (`goatwriter.tie_gate`), and a one-call
gate-off arpeggio attack (`goatwriter.gateoff_attack`). Each test here reads
the converted file for the property its cause removes, so it fails with that
pass short-circuited.
"""
import json
import pathlib
import sys

from corpus import CORPUS, THRUST_BUDGETS, needs_corpus

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                                # noqa: E402
import songview                                                # noqa: E402
from h2g.convert import convert                                # noqa: E402
from h2g.goatwriter import (gate_lost_on_tie,                  # noqa: E402
                            gateoff_block, hold_gateoff_attack)
from test_call_rate import wave_timeline                       # noqa: E402

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]

# Thrust's record 26 as `gateoff_nibble_arp_entries` lays it out at -S3:
# attack, tail, the octave on the first half's last call, the base, the jump.
BLOCK = [(0x41, 0x00), (0x40, 0x00), (0x05, 0x74), (0x05, 0x00), (0xFF, 0x02)]


def _sng(name, **over):
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text())
    return songview.parse_sng(convert(
        str(CORPUS / f"{name}.sid"), log=lambda m: None,
        **{**fidelity._preset_opts(doc, f"{name}.sid"), **over}))


def test_the_attack_is_held_one_frame_and_each_half_keeps_its_length():
    entries, row_map = hold_gateoff_attack(BLOCK, 1, 3)
    assert entries == [(0x41, 0x00), (0x01, 0x80), (0x40, 0x00),
                       (0x03, 0x74), (0x05, 0x00), (0xFF, 0x02)]
    assert row_map == {1: 1, 2: 3, 3: 4, 4: 5, 5: 6}
    before = wave_timeline(*zip(*BLOCK), 1, 60)
    after = wave_timeline(*zip(*entries), 1, 60)
    # The note column moves on the same calls, first pass and loop alike.
    assert [n for _p, _w, n in after] == [n for _p, _w, n in before]
    assert [w for _p, w, _n in after[:4]] == [0x41, 0x41, 0x41, 0x40]


def test_a_full_table_or_single_speed_is_left_alone():
    assert hold_gateoff_attack(BLOCK, 1, 1) is None
    full = BLOCK + [(0x41, 0x00)] * (255 - len(BLOCK))
    assert hold_gateoff_attack(full, 1, 3) is None
    assert gateoff_block([(0x41, 0x00), (0x41, 0x00), (0x05, 0x74),
                          (0x05, 0x00), (0xFF, 0x02)], 1) is None


def test_only_a_gate_the_original_dropped_is_written_on_a_tie():
    assert gate_lost_on_tie(0x10, 0x11) == 0x10
    assert gate_lost_on_tie(0x11, 0x11) is None     # both still gated
    assert gate_lost_on_tie(0x10, 0x10) is None     # both already released
    assert gate_lost_on_tie(None, 0x11) is None


@needs_corpus
def test_thrust_gate_off_arpeggio_attack_lasts_a_frame():
    song = _sng("Thrust", **THRUST_BUDGETS)
    ins = next(i for i in song.instruments if i.name == "1B:00-80-C5")
    left, right = zip(*song.tables["WTBL"][ins.wave_ptr - 1:])
    # -S3: the gate is up on all three calls of the attack frame.
    waves = [w for _p, w, _n in wave_timeline(list(left), list(right),
                                              ins.wave_ptr, 8)]
    assert waves[:4] == [0x41, 0x41, 0x41, 0x40]


@needs_corpus
def test_trans_atlantic_ties_open_on_the_predecessors_gate_off():
    song = _sng("Trans-Atlantic_Balloon_Challenge")
    ties = {i.number for i in song.instruments
            if i.firstwave == 0x10 and i.gatetimer & 0x40}
    assert ties
    named = {pat[4 * r + 1] for pat in song.patterns
             for r in range(len(pat) // 4)}
    assert ties <= named


@needs_corpus
def test_i_ball_closing_rests_keep_the_drum():
    song = _sng("I_Ball")
    track = list(song.tracks[2])
    last = track[track.index(0xFF) - 1]
    pat = song.patterns[last]
    assert any(0x60 <= pat[4 * r] <= 0xBC for r in range(len(pat) // 4))


@needs_corpus
def test_ik_plus_is_held_off_the_trailing_rests(monkeypatch):
    from h2g.goatwriter import sfx_trail_rest
    held = _raw("IK_plus")
    monkeypatch.setattr(sfx_trail_rest, "TRAIL_REST_HELD", frozenset())
    assert _raw("IK_plus") != held


def _raw(name):
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text())
    return convert(str(CORPUS / f"{name}.sid"), log=lambda m: None,
                   **fidelity._preset_opts(doc, f"{name}.sid"))

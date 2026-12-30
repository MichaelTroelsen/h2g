"""A record that writes a waveform on or behind the swing's first call at -S1
(`vibrato_phase.catch_up_rows`).

A packed wavetable row is a waveform or a move, never both, so
Pygmies_Revenge's `$19C9` record (`$11` on frame 4, the frame its swing first
shows) and `$A9C9` (`$41` on frame 5) had no class: 2600 of its 6600 vibrating
notes swung in the instrument vibrato's phase. The chain takes the moves the
waveform leaves it and enters the cycle where the player's triangle stands.
C:/t/pygmies-revenge-pitch-changes-by-record, historical.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
RECORDS = [                     # bound, shift, the record's rows by call
    (4, 2, {0: (0x11, 0), 1: (0x15, 0x80), 4: (0x11, 0x80)}),
    (7, 4, {0: (0x41, 0), 1: (0x21, 0x80), 5: (0x41, 0x80)}),
]


@pytest.mark.parametrize("bound,shift,kept", RECORDS)
def test_the_chain_ends_on_the_players_triangle(bound, shift, kept):
    cycle = [1] * bound + [-1] * bound
    late = max(kept)
    for rot in range(2 * bound):
        at = sum(cycle[:rot]) - (bound >> 1)
        rows, entry = vp.catch_up_rows(kept, bound, shift, rot, at, 4, 3)
        call, stand, waves = 3, 0, {}
        for left, right in rows:
            if left <= vp.GT_WAVE_LAST_DELAY:
                call += left + 1
                continue
            if left in (vp._SYM_UP, vp._SYM_DOWN):
                step = 1 << (right - 1)
                stand += step if left == vp._SYM_UP else -step
            elif left < 0xE0:
                waves[call] = left
            call += 1
        assert waves[late] == kept[late][0]
        # The player's offset one call before the loop, and its next step.
        true = at + sum(cycle[(rot + i) % (2 * bound)]
                        for i in range(call - 1 - 4))
        assert stand == true and entry == (rot + call - 5) % (2 * bound)
        # Back in the cycle within four calls of the waveform.
        assert late < call <= late + 5


def test_one_shape_of_steps_is_one_class():
    """A note cut short of its turn is the same steps from several rows."""
    bound = 4
    cycle = [1] * bound + [-1] * bound
    for row in range(2 * bound):
        at = sum(cycle[:row]) - (bound >> 1)
        offs = {4: at}
        for j in range(5, 8):
            offs[j] = offs[j - 1] + cycle[(row + j - 5) % (2 * bound)]
        note = dict(bound=bound, first=4, offsets=offs, life=8)
        got = vp._lattice_row(note, (row + 1) % 8, at)
        assert got == row


@needs_corpus
def test_more_notes_are_phased_and_the_flag_restores_the_bytes(monkeypatch):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Pygmies_Revenge.sid")
    opts["pitch_seq_laps"] = True

    def run():
        lines = []
        out = bytes(convert_module.convert(str(CORPUS / "Pygmies_Revenge.sid"),
                                           log=lines.append, **opts))
        line = next(ln for ln in lines if ln.startswith("Phased vibrato"))
        return out, int(line.split(":")[1].split()[0])

    on, many = run()
    assert len(on) and many > 4500
    monkeypatch.setattr(vp, "CATCH_UP", False)
    off, few = run()
    assert few < 3500 and off != on

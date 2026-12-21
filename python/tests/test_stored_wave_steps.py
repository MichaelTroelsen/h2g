"""A `$68` stored-wave note's relative wavetable step reads the table at the
PLAYER's index, not at the stand-in the row's note column holds
(`stored_wave_steps`).

Proteus's player (`$0BC4-$0C09`) patches the effect nibble into `SBC #n` and
plays the second arpeggio pitch from `table[index - n]` on the BYTE it was
given. For the `$68` (104) notes of instrument 4 (Hubbard record 5, nibble
`$0F`) that is entry 89 (`$B9C8`); the converter's row carries the nearest
entry to the stored cells' frequency (71, `$41B8`), and the record's relative
step `$71` (-15) added to THAT lands on entry 56 (`$1BA2`). Measured in a
hybrid replay against the original's own trace (2026-12-21,
`C:/t/aud-gap-proteus`): replacing ours' `$1BA2` frames with `$B9C8` lifts
aud .9379 -> .9399; the harness A/B under the option, aud .9370 -> .9393,
pitch agreement .9381 -> .9596.
"""
import json
import pathlib
import sys

from corpus import CORPUS, needs_corpus

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import fidelity  # noqa: E402
import songview  # noqa: E402
from h2g.convert import convert  # noqa: E402

CMD_SETWAVEPTR = 8
ABS_89 = 0x80 | 89      # absolute step to table entry 89 (`$B9C8`)
STAND_IN = 71           # the nearest entry the note column carries


def _build(on):
    doc = json.loads((ROOT.parent / "presets.json").read_text(encoding="utf-8"))
    opts = dict(fidelity._preset_opts(doc, "Proteus.sid"))
    opts["stored_wave_steps"] = on
    return songview.parse_sng(
        convert(str(CORPUS / "Proteus.sid"), log=lambda m: None, **opts))


def _rows(song, note, instr):
    for pat in song.patterns:
        for k in range(0, len(pat) - 3, 4):
            if pat[k] == note and pat[k + 1] == instr:
                yield pat[k + 2], pat[k + 3]


def _program(song, start):
    steps, i = [], start
    while 0 < i <= len(song.tables["WTBL"]):
        left, right = song.tables["WTBL"][i - 1]
        steps.append((left, right))
        if left == 0xFF:
            break
        i += 1
    return steps


def _program_of(song, note_row, instr):
    cmd, data = note_row
    start = data if cmd == CMD_SETWAVEPTR else song.instruments[instr - 1].wave_ptr
    return _program(song, start)


def _has(song, rows, instr, right):
    return [any(l < 0xF0 and r == right for l, r in _program_of(song, row, instr))
            for row in rows]


@needs_corpus
def test_stored_wave_rows_play_the_players_absolute_step_not_the_relative_one():
    # note 167 on instrument 4 is the `$68` row (stand-in 71) wherever
    # `stored_wave.stored_wave_notes` found it. Without the option the six
    # rows of patterns 0-2 play record 5's relative `$71` (-15); with it
    # none does, and those rows play the absolute entry 89.
    off, on = _build(False), _build(True)
    a, b = list(_rows(off, 167, 4)), list(_rows(on, 167, 4))
    assert sum(_has(off, a, 4, 0x71)) >= 6
    assert not any(_has(off, a, 4, ABS_89))
    assert not any(_has(on, b, 4, 0x71))
    assert sum(_has(on, b, 4, ABS_89)) >= 6


@needs_corpus
def test_ordinary_notes_of_the_same_instrument_keep_their_program():
    on, off = _build(True), _build(False)
    # 139 and 188 are ordinary table notes on instrument 4: the relative
    # step is right for them, so no row of theirs gains the absolute step
    # and the relative one stays where it was.
    for note in (139, 188):
        a, b = list(_rows(off, note, 4)), list(_rows(on, note, 4))
        assert a and b
        assert _has(off, a, 4, ABS_89) == _has(on, b, 4, ABS_89)
        assert _has(off, a, 4, 0x71) == _has(on, b, 4, 0x71)

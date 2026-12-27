"""`drum_two_row`: a two-row drum note whose end the player leaves uncut holds
its noise to the next fetch (international-karate-late-loss, base 18c61e0).

International_Karate `$B15F-$B198`: the drum block leaves on `remaining` = 0
before it writes the record's own wave, and the cut at `$AFA6` leaves on status
bit 5. Record 12 plays 276 such notes a pass, all after the third minute, and
41 longer ones that do go on to the pulse.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g import convert as convert_module  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter.drum_two_row import (TwoRowReading,  # noqa: E402
                                         ring_two_row_drums, ringing_program)
from h2g.goatwriter.pulse_resync import _rs_read, _RsSong  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
END = [0xFF, 0, 0, 0]
REST = [0xBD, 0, 0, 0]
HIT = [0x80, 1, 0, 0]
DRUM = [(0x41, 0), (0x08, 0x80), (0x81, 0), (0x0F, 0x80), (0x40, 0), (0xFF, 0)]
HELD = DRUM[:4] + [(0x80, 0x80), (0xFF, 0)]


def _song(tracks, patterns, wavetable=DRUM):
    head = b"GTS5" + bytes(96) + bytes([len(tracks) // 3])
    record = bytes([0x0F, 0x0B, 1, 0, 0, 0, 0, 2, 9]) + bytes(16)
    return _RsSong(head, [bytes(t) for t in tracks], [bytearray(record)],
                   [list(wavetable), [], [], []],
                   [[v for row in p for v in row] + END
                    for p in patterns]).blob()


def test_the_noise_stays_and_a_loop_of_pitches_goes_on_under_it():
    assert ringing_program(DRUM, 1) == HELD
    # What falls behind the noise has no tick on a note of two units.
    assert ringing_program(DRUM[:4] + [(0xF2, 7), (0xFF, 5)], 1) == HELD
    lead = [(0x11, 0)] * 3                   # rows of another program
    loop = [(0x81, 0), (0x10, 0x80), (0x04, 0x80), (0x10, 0), (0x08, 0x80),
            (0x10, 0x0C), (0x08, 0x80), (0xFF, 6)]
    assert ringing_program(lead + loop, 4) == [
        (0x81, 0), (0x80, 0x80), (0x04, 0x80), (0x80, 0), (0x08, 0x80),
        (0x80, 0x0C), (0x08, 0x80), (0xFF, 3)]
    assert ringing_program([(0x41, 0), (0xFF, 0)], 1) is None


def test_only_the_rows_read_are_pointed_at_the_held_noise():
    blob = _song([[0, 0xFF, 0], [1, 0xFF, 0], [1, 0xFF, 0]],
                 [[HIT, REST, HIT, REST, REST, REST], [REST] * 6])
    song = _rs_read(ring_two_row_drums(
        blob, TwoRowReading({0: frozenset({0})}, {0: 6}, 3)))
    assert song.tables[0] == DRUM + HELD
    assert song.patterns[0][:4] == [0x80, 1, 8, len(DRUM) + 1]
    assert song.patterns[0][8:12] == HIT


@pytest.mark.parametrize("track, hit, lap", [
    ([0, 0, 0xFF, 0], HIT, 12),              # the second play is no such note
    ([0, 0xFF, 0], [0x80, 1, 0xF, 4], 6),    # the row has a command
    ([0, 0xFF, 0], HIT, 7),                  # the rows are not the player's
])
def test_a_row_that_cannot_say_it_is_left_alone(track, hit, lap):
    blob = _song([track, [1, 0xFF, 0], [1, 0xFF, 0]],
                 [[hit, REST, HIT, REST, REST, REST], [REST] * 6])
    assert ring_two_row_drums(
        blob, TwoRowReading({0: frozenset({0})}, {0: lap}, 3)) == blob


@needs_corpus
@pytest.mark.parametrize("name, notes", [
    ("International_Karate.sid", 276), ("Formula_1_Simulator.sid", 72)])
def test_every_such_note_of_the_song_holds_its_noise(monkeypatch, name,
                                                     notes):
    opts = fidelity._preset_opts(json.loads(PRESETS.read_text()), name)
    seen = []
    real = convert_module.read_two_row
    monkeypatch.setattr(convert_module, "read_two_row",
                        lambda *a: seen.append(real(*a)) or seen[-1])
    song = _rs_read(bytes(convert(str(CORPUS / name), log=lambda m: None,
                                  **dict(opts, drum_two_row=True))))
    reading, = seen
    assert sum(len(rows) for rows in reading.rows.values()) == notes
    table = song.tables[0]

    def waves(start):
        said, seen = [], set()
        while start and start not in seen:
            seen.add(start)
            left, right = table[start - 1]
            if 0x0F < left < 0xF0:
                said.append(left & 0xF1)
            start = right if left == 0xFF else start + 1
        return said

    held, sounding, others = 0, set(), set()
    for t in range(3):
        live, at = 0, 0
        for _, _, _, rows in song.plays(t):
            for r, (note, named, command, data) in enumerate(rows):
                live = named or live
                if not 0x60 <= note <= 0xBC:
                    continue
                start = data if command == 8 else song.records[live - 1][2]
                if at + r in reading.rows.get(t, ()):
                    # nothing but noise once it has begun, and the gate shut
                    said = waves(start)
                    assert set(said[said.index(0x81):]) == {0x81, 0x80}
                    held += 1
                    sounding.add(live)
                elif start and at + r < reading.lap.get(t, 1 << 30):
                    others.add((live, start))
            at += len(rows)
    assert held == notes
    # and the records' longer notes still go over to their own wave
    longer = [waves(start)[-1] for live, start in others if live in sounding]
    assert longer and set(longer) <= {0x10, 0x40}

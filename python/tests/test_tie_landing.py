"""`tie_landing`: a tie into another record's envelope, struck on a legato
clone at the plays that land so (aud-gap-chimera-r2, base 967f79b).

Chimera's pattern 6 is entered on its own record at two plays of voice 1 and
behind the triangle lead's at a third (frame 7490), where ours kept the lead's
envelope, pulse and wave program for 571 frames of every pass.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import pulse_dwell_ticks as pt  # noqa: E402
from h2g.goatwriter.constants import GATETIMER_LEGATO  # noqa: E402
from h2g.goatwriter.pulse import pattern_rows  # noqa: E402
from h2g.goatwriter.pulse_resync import _rs_read, _RsSong  # noqa: E402
from h2g.goatwriter.tie_landing import strike_landings  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
END = [0xFF, 0, 0, 0]


def _song(tracks, patterns, records):
    head = b"GTS5" + bytes(96) + bytes([len(tracks) // 3])
    return _RsSong(head, [bytes(t) for t in tracks],
                   [bytearray(r) for r in records],
                   [[(0x41, 0), (0xFF, 0)], [], [], []],
                   [[v for row in p for v in row] + END
                    for p in patterns]).blob()


def _record(ad, sr, wave=1, firstwave=0x09):
    return bytes([ad, sr, wave, 0, 0, 0, 0, 2, firstwave]) + bytes(16)


REST = [0xBD, 0, 0, 0]
LEAD, OWN = [0x80, 1, 0, 0], [0x82, 2, 0, 0]
TIES = [[0x84, 2, 3, 0], [0x85, 2, 3, 0]]
IDLE = [[2, 0xFF, 0]] * 2


def test_only_the_play_that_lands_on_another_envelope_is_struck():
    # 0: the lead. 1: the record itself. 3: its ties, entered behind each.
    records = [_record(0x79, 0x80), _record(0x00, 0x60)]
    blob = _song([[1, 3, 0, 3, 0xFF, 0]] + IDLE,
                 [[LEAD, REST], [OWN, REST], [REST], TIES], records)
    song = _rs_read(strike_landings(blob))
    assert list(song.tracks[0]) == [1, 3, 0, 4, 0xFF, 0]
    assert pattern_rows(song.patterns[4]) == [(0x84, 3, 0, 0),
                                              tuple(TIES[1])]
    clone = song.records[2]
    # The gate stays open, and the init call writes no waveform: the wave
    # program opens on one.
    assert clone[:7] == records[1][:7]
    assert clone[7] & GATETIMER_LEGATO and clone[8] == 0


def test_the_same_envelope_or_two_ways_in_changes_nothing():
    same = _song([[1, 3, 0, 3, 0xFF, 0]] + IDLE,
                 [[LEAD, REST], [OWN, REST], [REST], TIES],
                 [_record(0x00, 0x60)] * 2)
    assert strike_landings(same) == same
    # `$D1`: one orderlist entry played twice, the second time on its own.
    twice = _song([[0, 0xD1, 3, 0xFF, 0]] + IDLE,
                  [[LEAD, REST], [OWN, REST], [REST], TIES],
                  [_record(0x79, 0x80), _record(0x00, 0x60)])
    assert strike_landings(twice) == twice


@needs_corpus
def test_chimeras_third_entry_sounds_the_record_it_names():
    name = "Chimera.sid"
    opts = fidelity._preset_opts(json.loads(PRESETS.read_text()), name)
    opts.update(pulse_dwell=False, pulse_lo_run=False)

    def landing(on):
        song = _rs_read(bytes(convert(str(CORPUS / name), log=lambda m: None,
                                      **dict(opts, tie_landing=on))))
        order, at = pt._Order(list(song.tracks[1]), song.patterns, 0), 0
        for pattern, _, _ in order.plays:
            rows = pattern_rows(song.patterns[pattern])
            if at <= 2496 < at + len(rows):         # frame 7490, 3 a row
                note, instr, command, _ = rows[2496 - at]
                return note, command, bytes(song.records[instr - 1][:2])
            at += len(rows)

    note, command, envelope = landing(False)
    assert command == 3
    assert landing(True) == (note, 0, bytes((0x00, 0x60))) and (
        envelope == bytes((0x00, 0x60)))

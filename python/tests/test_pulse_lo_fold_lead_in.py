"""A folded-accumulate record that seeds OFF its own sweep's orbit, and what
laying it must not take from the rest of the song.

Phantoms_of_the_Asteroid's record 2 seeds at width $100; the player's sweep is
`(lo + 4) | $40` (`$C6E6 ORA #$40`), so the first tick after the fetch lands on
$144 and $100 never comes back. Its chunk layout opens on a lead-in row
(`lo_fold_phase.lead_in_records`): the set row held for the tick, then a jump
to the chunk of the player's next width.

Laid with every other record its pattern copies filled Goattracker's table:
the pre-note wave found no slot for its two copies (wave .9998 -> .9715) and
subtune 1 lost pulse commands. The record therefore takes only the slots the
others and the later passes leave.
"""
import json
from pathlib import Path

import pytest

import fidelity
from corpus import CORPUS, needs_corpus
from h2g.convert import convert
from h2g.detect import detect
from h2g.goatwriter.lo_fold_phase import lead_in_records
from h2g.patterns import CMD_SETPULSEPTR, MAX_PATTERNS
from h2g.sidfile import load_sid
from songview import parse_sng

NAME = "Phantoms_of_the_Asteroid.sid"
RECORD_INSTRUMENT = 3           # record 2
CALLS = 2                       # -S2, no outer gate
SEED, RATE, FOLD = 0x100, 4, 0x40


def _sid(stem):
    sid = load_sid(str(CORPUS / f"{stem}.sid"))
    return sid, detect(sid, lambda *_a, **_k: None)


def _convert(keyed: bool):
    doc = json.loads((Path(__file__).parents[2] / "presets.json").read_text())
    opts = fidelity._preset_opts(doc, NAME)
    opts["pulse_lo_phase"] = keyed
    lines: list = []
    return parse_sng(convert(str(CORPUS / NAME), log=lines.append,
                             **opts)), lines


@pytest.fixture(scope="module")
def built():
    return _convert(False), _convert(True)


def _stream(song, track):
    """The (note, instrument, command, data) rows one orderlist plays."""
    out, repeat = [], 1
    for b in song.tracks[track]:
        if b == 0xFF:
            break
        if 0xD0 <= b < 0xE0:
            repeat = b - 0xD0 + 1
        elif b < 0xD0:
            pattern = song.patterns[b]
            rows = [tuple(pattern[r:r + 4]) for r in range(0, len(pattern), 4)]
            out += [row for row in rows if row[0] != 0xFF] * repeat
            repeat = 1
    return out


@needs_corpus
def test_only_the_off_orbit_record_asks_for_a_lead_in():
    sid, det = _sid("Phantoms_of_the_Asteroid")
    assert lead_in_records(sid, det, 0, CALLS) == {RECORD_INSTRUMENT}
    # One call a tick lays such a phase as a head already.
    sid, det = _sid("Human_Race")
    assert lead_in_records(sid, det, 0, 1) == frozenset()


@needs_corpus
def test_the_record_opens_on_its_seed_and_joins_the_players_orbit(built):
    _off, (song, _log) = built
    ptbl = song.tables["PTBL"]
    at = song.instruments[RECORD_INSTRUMENT - 1].pulse_ptr
    assert ptbl[at - 1] == (0x80 | (SEED >> 8), SEED & 0xFF)
    assert ptbl[at] == (CALLS - 1, 0)           # held for the rest of the tick
    jump, to = ptbl[at + 1]
    assert jump == 0xFF
    left, right = ptbl[to - 1]
    speed = ptbl[to][1]
    assert left & 0xF0 == 0x80 and speed == RATE // CALLS
    # The chunk's set row is written under its width by what the tick's other
    # calls add back.
    width = (((left & 0x0F) << 8) | right) + speed * (CALLS - 1)
    assert width == (SEED & 0xF00) | (((SEED & 0xFF) + RATE) & 0xFF) | FOLD


@needs_corpus
def test_laying_it_takes_nothing_from_the_rest_of_the_song(built):
    (off, _), (on, log) = built
    assert len(on.patterns) <= MAX_PATTERNS
    for voice in (0, 2):
        assert any(line.startswith("Pre-note wave") and f"voice {voice} " in line
                   and "latches $40" in line for line in log)
    assert not any("Row gatetimers" in line and "declined" in line
                   for line in log)
    added = 0
    for track in range(off.subtunes * 3):
        before, after = _stream(off, track), _stream(on, track)
        assert len(before) == len(after)
        for a, b in zip(before, after):
            assert a[:2] == b[:2]
            if a != b:
                assert a[2:] == (0, 0) and b[2] == CMD_SETPULSEPTR
                added += 1
    assert added > 0

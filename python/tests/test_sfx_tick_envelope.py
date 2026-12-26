"""The envelope rest kind's drum tick fired by a record on ANOTHER voice
(`goatwriter.sfx_tick_voice.sfx_tick_envelope_plan`), and the filter program a
testbit-kind trailing-rest click keeps.

Mega_Apocalypse's block (`$4E43-$4E61`) tests bit 7 of the processed voice's
record and writes voice 3's registers, so voice 1 holding record `$0E` ticks
voice 3 while voice 3 rests (`sfx_tick_voice`). I_Ball's closing rest restarts
the drum's filter program as any rest fetch does (`sfx_trail_rest`).
"""
import json
import pathlib

from corpus import CORPUS, needs_corpus

import fidelity
import songview
from h2g.convert import convert
from h2g.goatwriter.constants import GT_FIRST_NOTE, GT_KEYOFF, GT_LAST_NOTE, GT_REST
from h2g.goatwriter.sfx_tick_voice import counter_ticks, plays, record_rows

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
N = GT_FIRST_NOTE + 27
DRUM, OTHER, CLICK = 15, 2, 30


def _row(note, ins=0):
    return [note, ins, 0, 0]


def _pattern(*rows):
    return [b for r in rows for b in r] + [0xFF, 0, 0, 0]


def _stream(pn, rows):
    return [(0, 0, 0, pn, r, 0) for r in range(rows)]


def _ticks(voice3):
    pats = [_pattern(_row(N, DRUM), _row(GT_REST), _row(GT_REST), _row(GT_REST),
                     _row(GT_REST), _row(GT_REST)),
            _pattern(*[_row(GT_REST)] * 6), voice3]
    streams = [_stream(0, 6), _stream(1, 6), _stream(2, 6)]
    return counter_ticks(streams, pats, {DRUM}, {DRUM}, 2, set(), 6)


def test_the_counter_runs_under_the_sfx_voices_rests():
    assert _ticks(_pattern(*[_row(GT_REST)] * 6)) == {6, 12}


def test_a_note_on_the_sfx_voice_zeroes_the_counter():
    rows = [_row(GT_REST)] * 6
    rows[3] = _row(N, OTHER)            # frame 9
    assert _ticks(_pattern(*rows)) == {6, 9, 15}


def test_a_click_is_a_rest_of_the_record_before_it():
    pats = [_pattern(_row(N, DRUM), _row(N, CLICK), _row(GT_KEYOFF),
                     _row(N, OTHER))]
    assert record_rows(_stream(0, 4), pats, {DRUM}, {CLICK}) == {0, 1, 2}
    assert record_rows(_stream(0, 4), pats, {DRUM}) == {0}


def _convert(name, lines=None):
    doc = json.loads(PRESETS.read_text())
    log = (lines.append if lines is not None else lambda m: None)
    return songview.parse_sng(convert(
        str(CORPUS / f"{name}.sid"), log=log,
        **fidelity._preset_opts(doc, f"{name}.sid")))


def _named(song, voice):
    """[instrument number] of every note `voice` plays in one lap."""
    out = []
    for _ei, _k, pn, _first, rows in plays(song.tracks[voice],
                                           song.patterns)[0]:
        pat = song.patterns[pn]
        out += [pat[4 * r + 1] for r in range(rows)
                if GT_FIRST_NOTE <= pat[4 * r] <= GT_LAST_NOTE
                and pat[4 * r + 1]]
    return out


@needs_corpus
def test_mega_apocalypse_ticks_voice_three_for_voice_one():
    lines = []
    song = _convert("Mega_Apocalypse", lines)
    assert any(m.startswith("Sfx envelope tick") for m in lines)
    drum = {i.number for i in song.instruments if i.name == "10:00-00-80"}
    first, third = _named(song, 0), _named(song, 2)
    # Voice 1 holds the record and never sounds its hit: it names a clone.
    assert drum & set(first)
    assert not drum & set(first) & set(third)
    assert sum(i in drum for i in third) >= 40


@needs_corpus
def test_i_ball_closing_rest_click_keeps_the_drums_filter():
    song = _convert("I_Ball")
    drum = next(i for i in song.instruments
                if i.name == "0B:00-00-A0" and (i.ad or i.sr))
    clicks = [i for i in song.instruments
              if i.name == drum.name and not (i.ad or i.sr)]
    assert drum.filt_ptr
    assert [i.filt_ptr for i in clicks] == [drum.filt_ptr]

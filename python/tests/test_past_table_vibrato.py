"""Crazy_Comets' `$7F` vibrates off the frequency table, one-sided and wide.

The global-triangle player takes its step from `freq(n+1) - freq(n)` with no
bound on `n`, so the byte `$7F` reads `$2003` and `$0000` past the table and
steps `$37FF`: the note sounds `$2003 $5802 $9001 $C800`, all of it above the
note. `h2g.past_table_vibrato` spells that as a wavetable program of one
portamento a call. This file re-derives the two words and their writers from
the player's bytes, and walks the emitted program the way the packed player
does against the frequencies the original writes.

Measured (600 s siddump of subtune 0 under presets): voice 0 writes
`$2003 $9001 $C800 $C800 $9001 $5802 $2003 $2003` from frame 2689, and the
same from each later `$7F` note on voices 0 and 2; with the option every
frame of those notes matches.
"""
import json
import pathlib
import sys

import pytest

from corpus import CORPUS, needs_corpus

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
from h2g import past_table_vibrato as ptv  # noqa: E402
from h2g import patterns  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.detect import detect  # noqa: E402
from h2g.goatwriter.appending import _parse_song  # noqa: E402
from h2g.goatwriter.skydive import GT_FREQ_TABLE  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
ARKIV = REPO_ROOT / "arkiv" / "Crazy_Comets.sid"
RIPS = [pytest.param(ARKIV, id="arkiv"),
        pytest.param(CORPUS / "Crazy_Comets.sid", id="corpus",
                     marks=needs_corpus)]

# The original's frequency on calls 1..8 of the note, as siddump reads them.
PERIOD = [0x9001, 0xC800, 0xC800, 0x9001, 0x5802, 0x2003, 0x2003, 0x5802]
REST, CMD_SETWAVEPTR, B_4 = 0xBD, 0x8, 0x60 + 59


def _load(path):
    sid = load_sid(str(path))
    return sid, detect(sid, log=lambda m: None)


@pytest.mark.parametrize("path", RIPS)
def test_both_words_are_constant_during_music(path):
    sid, det = _load(path)
    assert ptv.drone_words(sid, det) == {0x7F: (0x2003, 0x0000)}
    after = det.freq_table.addr + 2 * 0x7F + 2
    assert after == 0x550F
    guard, writers = ptv.NEXT_CELL[sid.name][0x7F]
    assert (guard, writers) == (0x550A, frozenset({0x5541, 0x5546}))
    assert patterns.cell_writer_sites(sid, after) == writers
    # Both sit in the SFX start: straight-line code from $5514, no branch,
    # jump or return before the second store.
    pc, seen = sid.to_offset(0x5514), {}
    while pc < sid.to_offset(0x5549):
        op = sid.data[pc]
        assert op not in (0x60, 0x4C, 0x6C, 0x40) and op & 0x1F != 0x10
        seen[sid.to_address(pc)] = bytes(sid.data[pc:pc + 3])
        pc += (1 if op in (0x0A, 0xA8, 0xC8, 0xE8)
               else 2 if op in (0xA9, 0x29, 0xA2, 0xE0) else 3)
    assert seen[0x5541] == b"\x8D\x10\x55"
    assert seen[0x5546] == b"\x8D\x0F\x55"


@pytest.mark.parametrize("path", RIPS)
def test_the_row_clock_is_read_off_the_player(path):
    sid, det = _load(path)
    first, frames = ptv.row_clock(sid, det)
    assert (first, frames[0]) == (1, 3)


def _play(wave, speed, ptr, note_freq, state, calls):
    """`calls` calls of the packed player's wavetable from 1-based `ptr`."""
    at, freq = ptr, state
    out = []
    for _ in range(calls):
        left, right = wave[at - 1]
        if left >= 0xF0:
            assert left in (0xF1, 0xF2)
            move = (speed[right - 1][0] << 8 | speed[right - 1][1]) if right \
                else 0
            freq = (freq + (move if left == 0xF1 else -move)) & 0xFFFF
        else:
            assert right == 0x00
            freq = note_freq
        at += 1
        if wave[at - 1][0] == 0xFF:
            at = wave[at - 1][1]
        out.append(freq)
    return out


def _options():
    doc = json.loads((REPO_ROOT / "presets.json").read_text())
    return dict(fidelity._preset_opts(doc, "Crazy_Comets.sid"))


@needs_corpus
def test_the_program_sounds_what_the_original_writes():
    opts = _options()
    # Two later passes lay out tables and instruments by what is left, so with
    # them on the two songs differ in rows this pass never wrote.
    opts["drum_note_fall"] = opts["triangle_swing"] = False
    songs = []
    for on in (False, True):
        opts["past_table_vibrato"] = on
        songs.append(_parse_song(bytes(convert(
            str(CORPUS / "Crazy_Comets.sid"), log=lambda m: None, **opts))))
    off, song = songs
    changed = {}
    for p, (a, b) in enumerate(zip(off.patterns, song.patterns)):
        for k in range(0, len(a), 4):
            if a[k:k + 4] != b[k:k + 4]:
                assert a[k:k + 2] == b[k:k + 2]
                assert b[k + 2] == CMD_SETWAVEPTR
                changed[(p, k // 4)] = (b[k], b[k + 3])
    notes = {rk: ptr for rk, (note, ptr) in changed.items() if note != REST}
    ends = {rk: ptr for rk, (note, ptr) in changed.items() if note == REST}
    assert notes and ends
    assert {song.patterns[p][4 * r] for p, r in notes} == {B_4}
    # Every note row is followed, 31 rows on, by the row that ends it.
    assert set(ends) == {(p, r + 31) for p, r in notes}
    wave, speed = song.tables[0], song.tables[3]
    here = GT_FREQ_TABLE[59]
    for (p, r), ptr in notes.items():
        # Rows are three calls; the last row is fetched at call 31*3 - 1.
        loop = _play(wave, speed, ptr, here, here, 92)
        assert loop[0] == here
        assert loop[1:] == [PERIOD[k % 8] for k in range(91)]
        end = _play(wave, speed, ends[(p, r + 31)], here, loop[-1], 12)
        assert end[:4] == [PERIOD[(k - 1) % 8] for k in range(92, 96)]
        assert end[4:] == [0x2003] * 8


@needs_corpus
def test_the_shipped_song_keeps_the_drone_program():
    # The later passes on, as shipped: both `$7F` notes still play the period.
    opts = _options()
    assert opts["past_table_vibrato"]
    song = _parse_song(bytes(convert(
        str(CORPUS / "Crazy_Comets.sid"), log=lambda m: None, **opts)))
    wave, speed = song.tables[0], song.tables[3]
    here = GT_FREQ_TABLE[59]
    ptrs = [p[k + 3] for p in song.patterns for k in range(0, len(p), 4)
            if p[k] == B_4 and p[k + 2] == CMD_SETWAVEPTR]
    assert len(ptrs) == 2
    for ptr in ptrs:
        loop = _play(wave, speed, ptr, here, here, 92)
        assert loop == [here] + [PERIOD[k % 8] for k in range(91)]


@needs_corpus
def test_a_runtime_word_is_left_alone():
    # Gerry_the_Germ's long `$68` reads stored waveforms.
    sid, det = _load(CORPUS / "Gerry_the_Germ.sid")
    assert 0x68 not in ptv.drone_words(sid, det)
    assert ptv.lay_past_table_vibrato(b"unread", sid, det, 1) == b"unread"

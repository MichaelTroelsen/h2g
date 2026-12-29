"""Voice 0's filter write is the frame's last, so its clearing record always clears.

The classic player's voice loop runs 2, 1, 0 (`LDX $C503` = 2 ... `DEX / BMI`,
Dragons_Lair_Part_II `$C3F1`) and the filter block inside it stores `$D416` /
`$D417` per voice (`$C3A4`, `$C3AA`), so of the voices that write a frame the
lowest-numbered stands. `_classic_clearing_instruments` admits a clear on the
INSTRUMENT, which fires on every voice that names it, and for a union that
routes several voices refuses the records that voice 1 or 2 may play over a
sweep that is still running. Dragons' record `$0A6C` is the clear, struck by
all three voices together at eleven breaks of 43 frames: the original's `$D417`
goes `$F2 -> $00` on the frame after the fetch (voice 0 writes last) and stays
0, where ours kept routing for 470 frames (`route` 94%).

The refused clear is now made by a `CMD_SETFILTERPTR` on voice 0's own note
rows, to a program that is `_strike_lag_head` (one frame held: the block
writes nothing on the fetch frame) and a stop.

Measured, `-t 180 --presets --sound`, v0.5.734 (historical,
C:/t/aud-gap-dragons-lair-part-ii-r2): Dragons_Lair_Part_II `aud` .9562 ->
.9577, `loud` .9857 -> .9865, `route`/`res` 94% -> 100%, `band` 94% -> 100%,
filtered frames 7415 -> 6957 (the original's 6950), no printed column falls.
Corpus byte-hash: converted 89, refused 6, moved exactly Dragons_Lair_Part_II.
"""
import json
from pathlib import Path

import pytest

from corpus import needs_corpus
from h2g.goatwriter import (CMD_SETFILTERPTR, CMD_TONEPORTA, apply_stops,
                            classic_voice0_clear_records, filters,
                            voice0_clear_sites)

NOTE, REST, END = 0x60, 0xBD, 0xFF
CLEAR = 7                      # a clearing record's GT number in the synthetic songs
BASE = 1                       # instr_base: GT number = record + BASE
REC = CLEAR - BASE


def _pattern(rows):
    flat = []
    for note, ins, cmd, dat in rows:
        flat += [note, ins, cmd, dat]
    return flat + [END, 0, 0, 0]


def _tracks(per_voice):
    """One subtune: three orderlists playing pattern n for voice n."""
    return [[v, END, 0] for v in range(3)], per_voice


# --- where the clear goes -----------------------------------------------------

def test_voice_zero_note_rows_naming_the_clear_are_sites():
    patterns = [_pattern([(NOTE, CLEAR, 0, 0), (REST, 0, 0, 0),
                          (NOTE, CLEAR, 0, 0)]),
                _pattern([(NOTE, CLEAR, 0, 0)]),
                _pattern([(NOTE, CLEAR, 0, 0)])]
    tracks, _ = _tracks(None)
    sites, stats = voice0_clear_sites(tracks, patterns, {REC}, BASE)
    assert sites == {(0, 0): frozenset({0, 2})}, sites
    assert stats["wanted"] == 2 and stats["placed"] == 2


def test_voices_one_and_two_are_never_sites():
    """SABOTAGE TARGET: dropping the `ti % 3` skip clears from the voices a
    lower voice's sweep overrides (the band 94% -> 32% the static gate saw)."""
    patterns = [_pattern([(REST, 0, 0, 0)]),
                _pattern([(NOTE, CLEAR, 0, 0)]),
                _pattern([(NOTE, CLEAR, 0, 0)])]
    tracks, _ = _tracks(None)
    sites, stats = voice0_clear_sites(tracks, patterns, {REC}, BASE)
    assert sites == {} and stats["wanted"] == 0


def test_an_instrument_the_voice_inherits_still_counts():
    """`instr 00` keeps the running instrument (gplay.c:914), so the clear is
    played by a note that names nothing after one that named it."""
    patterns = [_pattern([(NOTE, CLEAR, 0, 0), (NOTE, 0, 0, 0)]),
                _pattern([(REST, 0, 0, 0)]), _pattern([(REST, 0, 0, 0)])]
    tracks, _ = _tracks(None)
    sites, _ = voice0_clear_sites(tracks, patterns, {REC}, BASE)
    assert sites == {(0, 0): frozenset({0, 1})}


def test_a_tie_and_an_occupied_column_are_not_sites():
    patterns = [_pattern([(NOTE, CLEAR, 8, 9), (NOTE, CLEAR, 0, 0),
                          (NOTE, CLEAR, CMD_TONEPORTA, 0)]),
                _pattern([(REST, 0, 0, 0)]), _pattern([(REST, 0, 0, 0)])]
    tracks, _ = _tracks(None)
    sites, stats = voice0_clear_sites(tracks, patterns, {REC}, BASE)
    assert sites == {(0, 0): frozenset({1})}
    assert stats["no column"] == 1 and stats["wanted"] == 2


def test_a_record_that_is_not_a_clear_gets_no_site():
    patterns = [_pattern([(NOTE, CLEAR + 1, 0, 0)]),
                _pattern([(REST, 0, 0, 0)]), _pattern([(REST, 0, 0, 0)])]
    tracks, _ = _tracks(None)
    assert voice0_clear_sites(tracks, patterns, {REC}, BASE)[0] == {}
    assert voice0_clear_sites(tracks, patterns, set(), BASE)[0] == {}


def test_apply_stops_writes_the_program_pointer_as_the_data():
    patterns = [_pattern([(NOTE, CLEAR, 0, 0), (REST, 0, 0, 0)]),
                _pattern([(REST, 0, 0, 0)]), _pattern([(REST, 0, 0, 0)])]
    tracks, _ = _tracks(None)
    sites, _ = voice0_clear_sites(tracks, patterns, {REC}, BASE)
    new_patterns, new_tracks, written = apply_stops(
        tracks, patterns, sites, data=25)
    assert written == 1
    assert new_patterns[0][2:4] == [CMD_SETFILTERPTR, 25]
    assert new_tracks == tracks


# --- the corpus ----------------------------------------------------------------

# The classic files whose routing union names several voices and which carry an
# enabled unrouted (clearing) record, and the refused clears voice 0 now makes
# (`classic_voice0_clear_records`, shipped presets, v0.5.734). Knucklebusters'
# and Lightforce's clears are admitted by the instrument gate already;
# Bangkok_Knights' 14, Delta_Mix's 23 and Powerplay's 13 are named on no voice.
VOICE0_CLEARS = {
    "Dragons_Lair_Part_II": {23},
    "Knucklebusters": set(),
    "Lightforce": set(),
    "Bangkok_Knights": set(),
    "Delta_Mix-E-Load_loader": set(),
    "Powerplay_Hockey_USA_vs_USSR": set(),
}


@needs_corpus
@pytest.mark.parametrize("stem", sorted(VOICE0_CLEARS))
def test_the_refused_clears_voice_zero_makes_are_exactly_the_measured_records(
        stem, monkeypatch):
    from test_filter import _emitter_inputs
    sid, det, tracks, patterns, instr_base = _emitter_inputs(stem, monkeypatch)
    got = classic_voice0_clear_records(sid, det, tracks, patterns, instr_base)
    assert got == VOICE0_CLEARS[stem], (stem, got)
    monkeypatch.setattr(filters, "VOICE0_CLEAR", False)
    assert classic_voice0_clear_records(
        sid, det, tracks, patterns, instr_base) == set(), stem


@needs_corpus
def test_dragons_clear_rows_are_written_and_the_short_circuit_removes_them(
        monkeypatch):
    """SABOTAGE TARGET: with `filters.VOICE0_CLEAR` False the file carries no
    clear program (three filter-table rows fewer) and no row names it."""
    import fidelity as F
    from corpus import CORPUS
    from h2g.convert import convert
    import songview

    repo = Path(__file__).resolve().parents[2]
    doc = json.loads((repo / "presets.json").read_text("utf-8"))
    opts = F._preset_opts(doc, "Dragons_Lair_Part_II.sid")

    def build():
        blob = convert(str(CORPUS / "Dragons_Lair_Part_II.sid"),
                       log=lambda m: None, **opts)
        song = songview.parse_sng(blob)
        rows = []
        for ti, track in enumerate(song.tracks):
            # Behind the $FF stands the restart position, which is no pattern.
            order = list(track)[:list(track).index(0xFF)]
            for p in dict.fromkeys(b for b in order if b < 0xD0):
                pat = song.patterns[p]
                for r in range(len(pat) // 4):
                    if pat[4 * r + 2] == CMD_SETFILTERPTR and pat[4 * r + 3]:
                        rows.append((ti % 3, pat[4 * r + 3]))
        return song, rows

    song, rows = build()
    ftbl = song.tables["FTBL"]
    assert rows and {v for v, _ in rows} == {0}, rows
    pointers = {d for _, d in rows}
    assert len(pointers) == 1
    (ptr,) = pointers
    # The program: one frame held (`m` = 3 calls), the params row routing
    # nothing, the stop.
    assert ftbl[ptr - 1] == (3, 0x00)
    assert ftbl[ptr][0] & 0x80 and ftbl[ptr][1] == 0x00
    assert ftbl[ptr + 1][0] == 0xFF and ptr + 2 == len(ftbl)

    monkeypatch.setattr(filters, "VOICE0_CLEAR", False)
    song_off, rows_off = build()
    assert rows_off == []
    assert len(song_off.tables["FTBL"]) == len(ftbl) - 3

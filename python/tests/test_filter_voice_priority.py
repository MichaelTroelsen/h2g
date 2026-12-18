"""A filtered note on a higher voice leaves a lower voice's sweep alone.

The classic player's filter block runs once a voice, X = 2, 1, 0, and each
filtered record writes `$D416`: voice 0's write is the one that stays. Lightforce's
voice 0 holds record 7 (3 a frame) across many notes of voice 1, whose records
15 and 16 are filtered too; traced on the original, `$D416` steps 3 a frame
straight through voice 1's strikes (1488 of 9026 frames carry two writes and
the chip reads voice 0's). Goattracker has one filter pointer, so voice 1's
strike replaced voice 0's program and the cutoff jumped to record 15's start
and swept at record 15's rate: `cfrm` 79%, `cut` 1.05x. A dominated strike now
names a clone of its instrument with the filter pointer cleared.

Measured at 4554040 (-t 180, presets, --sound), before -> after: Lightforce
aud .9538 -> .9565, cfrm 79% -> 87%, cut 1.05x -> 0.99x.
"""
import json
from pathlib import Path

import pytest

from corpus import CORPUS, needs_corpus
from h2g.convert import convert
from h2g.goatwriter import (apply_priority, priority_sites,
                            voice_loop_descends)
from h2g.goatwriter import filter_priority as fp

REPO = Path(__file__).resolve().parents[2]
NOTE, REST, END = 0x60, 0xBD, 0xFF
TIE = 3                                     # CMD_TONEPORTA
# instruments 3 and 4 filter (pointers 7 and 9), instrument 5 does not
PTR = {3: 7, 4: 9, 5: 0}


def _pattern(rows):
    flat = []
    for note, ins, cmd, dat in rows:
        flat += [note, ins, cmd, dat]
    return flat + [END, 0, 0, 0]


def _song(v0, v1, v2):
    """Three one-pattern voices."""
    patterns = [_pattern(v0), _pattern(v1), _pattern(v2)]
    return [[0, END, 0], [1, END, 0], [2, END, 0]], patterns


QUIET = [(REST, 0, 0, 0)] * 4


def test_a_filtered_strike_under_a_sweeping_lower_voice_is_dominated():
    """SABOTAGE TARGET: `ENABLED` / the `any(filtered[:v])` test."""
    tracks, patterns = _song(
        [(NOTE, 3, 0, 0), (REST, 0, 0, 0), (REST, 0, 0, 0), (REST, 0, 0, 0)],
        [(REST, 0, 0, 0), (REST, 0, 0, 0), (NOTE, 4, 0, 0), (REST, 0, 0, 0)],
        QUIET)
    sites, stats = priority_sites(tracks, patterns, PTR)
    assert sites == {(1, 0): {2: 4}}
    assert (stats["dominated"], stats["placed"]) == (1, 1)


def test_the_lowest_voice_is_never_dominated():
    tracks, patterns = _song(
        [(REST, 0, 0, 0), (REST, 0, 0, 0), (NOTE, 3, 0, 0), (REST, 0, 0, 0)],
        [(NOTE, 4, 0, 0), (REST, 0, 0, 0), (REST, 0, 0, 0), (REST, 0, 0, 0)],
        QUIET)
    sites, stats = priority_sites(tracks, patterns, PTR)
    assert sites == {} and stats["dominated"] == 0


def test_an_unfiltered_lower_voice_dominates_nothing():
    tracks, patterns = _song(
        [(NOTE, 5, 0, 0), (REST, 0, 0, 0), (REST, 0, 0, 0), (REST, 0, 0, 0)],
        [(REST, 0, 0, 0), (REST, 0, 0, 0), (NOTE, 4, 0, 0), (REST, 0, 0, 0)],
        QUIET)
    assert priority_sites(tracks, patterns, PTR)[0] == {}


def test_a_lower_voice_that_moved_to_an_unfiltered_record_gives_way():
    tracks, patterns = _song(
        [(NOTE, 3, 0, 0), (NOTE, 5, 0, 0), (REST, 0, 0, 0), (REST, 0, 0, 0)],
        [(REST, 0, 0, 0), (REST, 0, 0, 0), (NOTE, 4, 0, 0), (REST, 0, 0, 0)],
        QUIET)
    assert priority_sites(tracks, patterns, PTR)[0] == {}


def test_a_strike_on_the_same_row_as_the_lower_voices_is_dominated():
    """The lower voice's strike loads its pointer first; the higher voice's
    would replace it."""
    tracks, patterns = _song(
        [(NOTE, 3, 0, 0)] + [(REST, 0, 0, 0)] * 3,
        [(NOTE, 4, 0, 0)] + [(REST, 0, 0, 0)] * 3, QUIET)
    assert priority_sites(tracks, patterns, PTR)[0] == {(1, 0): {0: 4}}


def test_a_tie_strikes_nothing():
    tracks, patterns = _song(
        [(NOTE, 3, 0, 0)] + [(REST, 0, 0, 0)] * 3,
        [(REST, 0, 0, 0), (NOTE, 4, TIE, 1), (REST, 0, 0, 0), (REST, 0, 0, 0)],
        QUIET)
    assert priority_sites(tracks, patterns, PTR)[0] == {}


def test_a_row_without_its_own_instrument_is_counted_and_left():
    tracks, patterns = _song(
        [(NOTE, 3, 0, 0)] + [(REST, 0, 0, 0)] * 3,
        [(REST, 0, 0, 0), (NOTE, 4, 0, 0), (NOTE, 0, 0, 0), (REST, 0, 0, 0)],
        QUIET)
    sites, stats = priority_sites(tracks, patterns, PTR)
    assert sites == {(1, 0): {1: 4}}
    assert stats["no instrument"] == 1 and stats["dominated"] == 2


def test_a_position_played_twice_needs_both_plays_dominated():
    """A REPEAT shares its rows between plays: one dominated, one not, so the
    row is left alone (counted, never guessed)."""
    p0 = _pattern([(NOTE, 3, 0, 0), (REST, 0, 0, 0)])      # voice 0, play 1
    p1 = _pattern([(NOTE, 5, 0, 0), (REST, 0, 0, 0)])      # voice 0, play 2
    v1 = _pattern([(REST, 0, 0, 0), (NOTE, 4, 0, 0)])
    v2 = _pattern([(REST, 0, 0, 0), (REST, 0, 0, 0)])
    tracks = [[0, 1, END, 0], [0xD1, 2, END, 0], [0xD1, 3, END, 0]]
    sites, stats = priority_sites(tracks, [p0, p1, v1, v2], PTR)
    assert sites == {} and stats["disagree"] == 1
    assert stats["dominated"] == 1


# --- the write ------------------------------------------------------------------

def _instruments(count):
    """`count` 25-byte records; record g's filter pointer (byte 4) is PTR's."""
    out = bytearray([count])
    for g in range(1, count + 1):
        rec = bytearray([g] * 25)
        rec[4] = PTR.get(g, 0)
        out += rec
    return out


def test_the_clone_is_the_record_with_its_filter_pointer_cleared():
    """SABOTAGE TARGET: leaving `c[_FILTER_PTR] = 0` out keeps the pointer."""
    out = _instruments(5)
    tracks, patterns = _song(
        [(NOTE, 3, 0, 0)] + [(REST, 0, 0, 0)] * 3,
        [(NOTE, 4, 0, 0)] + [(REST, 0, 0, 0)] * 3, QUIET)
    sites, _ = priority_sites(tracks, patterns, PTR)
    new_patterns, new_tracks, written, clones = apply_priority(
        tracks, patterns, sites, out, 0, 5)
    assert written == 6 and clones == [(4, 6)] and out[0] == 6
    rec = out[1 + 5 * 25:1 + 6 * 25]
    assert rec[4] == 0 and rec[:4] == bytes([4] * 4) and rec[5:] == bytes([4] * 20)
    assert new_patterns[1][1] == 6          # the row names the clone
    assert patterns[1][1] == 4              # the input is not edited in place
    assert new_patterns[0][1] == 3          # the lower voice keeps its own


def test_a_pattern_wanted_at_one_of_two_positions_is_copied():
    out = _instruments(5)
    p0 = _pattern([(NOTE, 3, 0, 0), (REST, 0, 0, 0)])
    q = _pattern([(REST, 0, 0, 0), (NOTE, 4, 0, 0)])        # voice 1, twice
    z = _pattern([(REST, 0, 0, 0), (REST, 0, 0, 0)])
    # voice 0 sweeps for the first pattern of voice 1 only
    tracks = [[0, 2, END, 0], [1, 1, END, 0], [2, 2, END, 0]]
    patterns = [p0, q, z]
    sites = {(1, 1): {1: 4}}
    new_patterns, new_tracks, written, clones = apply_priority(
        tracks, patterns, sites, out, 0, 5)
    assert len(new_patterns) == 4 and new_patterns[:3] == patterns
    assert new_tracks[1] == [1, 3, END, 0]  # the edited copy at position 1
    assert new_patterns[3][4 * 1 + 1] == 6
    assert clones == [(4, 6)]


def test_no_instrument_number_left_keeps_the_rows():
    out = _instruments(5)
    tracks, patterns = _song(
        [(NOTE, 3, 0, 0)] + [(REST, 0, 0, 0)] * 3,
        [(NOTE, 4, 0, 0)] + [(REST, 0, 0, 0)] * 3, QUIET)
    # an instrument byte above the written ones is a dangling reference: the
    # clone may not take its number (`clone_number_ceiling`)
    patterns[2][1] = 6
    sites, _ = priority_sites(tracks, patterns, PTR)
    new_patterns, _t, written, clones = apply_priority(
        tracks, patterns, sites, out, 0, 5)
    assert clones == [] and written == 5 and new_patterns[1][1] == 4


# --- the corpus -------------------------------------------------------------------

def _convert(stem, log=None):
    import fidelity as F
    doc = json.loads((REPO / "presets.json").read_text("utf-8"))
    return convert(str(CORPUS / f"{stem}.sid"), log=log or (lambda m: None),
                   **F._preset_opts(doc, f"{stem}.sid"))


def _twin_rows(blob):
    """(rows naming a filter-less twin of a filtered record, twins) per
    voice: an instrument with pointer 0 whose generated name equals a
    filtered instrument's."""
    from songview import parse_sng
    from h2g.goatwriter.filters import _ilv_voice_rows
    song = parse_sng(blob)
    filtered = {i.name for i in song.instruments if i.filt_ptr}
    twins = {i.number for i in song.instruments
             if not i.filt_ptr and i.name in filtered}
    rows = 0
    for t in song.tracks:
        for _pos, _n, p, r in _ilv_voice_rows(t, song.patterns):
            if song.patterns[p][4 * r + 1] in twins:
                rows += 1
    return rows, twins


@needs_corpus
def test_lightforces_voice_loop_descends():
    from h2g import sidfile
    assert voice_loop_descends(sidfile.load_sid(CORPUS / "Lightforce.sid"))


@needs_corpus
def test_lightforces_voice_one_strikes_under_record_seven_name_a_twin(
        monkeypatch):
    """SABOTAGE TARGET: `filter_priority.ENABLED = False` leaves the rows on
    the filtered instruments (0 twin rows) and this fails."""
    rows, twins = _twin_rows(_convert("Lightforce"))
    assert rows > 0 and twins
    monkeypatch.setattr(fp, "ENABLED", False)
    assert _twin_rows(_convert("Lightforce"))[0] == 0


@needs_corpus
def test_the_log_says_how_many_rows_were_renamed():
    seen = []
    _convert("Lightforce", log=seen.append)
    line = [m for m in seen if m.startswith("Filter voice priority")
            and "clone" in m]
    assert line and "dominated note row(s)" in line[0]


@needs_corpus
def test_the_option_is_per_song_and_off_by_default():
    """SABOTAGE TARGET: build.py's `getattr(det, "filter_priority", False)`
    gate. Without the option Lightforce names no twin; Food_Feud, which the
    pass reaches but trades on (cfrm), is not in presets.json for it."""
    import fidelity as F
    doc = json.loads((REPO / "presets.json").read_text("utf-8"))
    opts = F._preset_opts(doc, "Lightforce.sid")
    assert opts["filter_priority"] is True
    opts["filter_priority"] = False
    blob = convert(str(CORPUS / "Lightforce.sid"), log=lambda m: None, **opts)
    assert _twin_rows(blob)[0] == 0
    assert F._preset_opts(doc, "Food_Feud.sid")["filter_priority"] is False

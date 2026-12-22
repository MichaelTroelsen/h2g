"""A rise record whose own program stops keeps climbing in the player for as
long as the voice holds it (`goatwriter.rise_stair`, the tail).

Kentilla `$05` (effect $03, drum + rise, no arpeggio) is on the drum's own
wavetable program, which lays the first three rise steps round the sweep and
stops (`_sweep_with_rise`). Voice 1 holds two of its notes through long rests
(643 and 314 frames, gate off, an exponential release still sounding): the
player's rise block (`$AE3D`-`$AE99`: `INC $AFC2,X / LDA $AFC2,X / ASL / TAY /
LDA $AEEF,Y`) raises the note index every fourth working frame the whole time,
climbs off the top of the table, reads the 32 entries of player bytes after it
(the `ASL` makes it a 128-entry table) and starts again at entry 0. Ours
parked on the third step.

The rest rows now carry `CMD_TONEPORTA 00` ties -- from the first row the
program has stopped by, so a tie never meets a program entry -- each the note
the player's table names for that step; the repeated position the first rest
is played from (`$D3 $00`, four plays of pattern 0) is written out as four.

Measured at 3ef7e6e (v0.5.739) + this change (`-t 180`, presets, --sound):
Kentilla aud .93675 -> .93830, loud .97944 -> .97941, melody 100% unmoved;
`travel` 0.98 -> 1.07 and `tie` 1.00 -> 1.02, because a surplus outside the
two held notes was there before and their shortfall cancelled it (voice 1
alone: travel .94x -> 1.05x, ties 3709 -> 3911 against 3942). The corpus
byte-hash under presets moves Kentilla alone (89 converted, 6 refused).
Historical figures; re-measure before quoting.
"""
import json
import pathlib
import sys

import pytest

from corpus import CORPUS, needs_corpus

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

import fidelity                                              # noqa: E402
from h2g.convert import _detect_tables, convert              # noqa: E402
from h2g.goatwriter import rise_stair as RS                  # noqa: E402
from h2g.goatwriter.constants import (CMD_TONEPORTA,         # noqa: E402
                                      GT_FIRST_NOTE, GT_LAST_NOTE)
from h2g.sidfile import find_freq_table, load_sid            # noqa: E402
from songview import parse_sng                               # noqa: E402

PRESETS = PYTHON_ROOT.parent / "presets.json"
DRUM_RISE = 0x05        # Kentilla's drum + rise record, 0-based
LONG = 20               # rest rows after a note that make it a held one


def _det(name):
    sid = load_sid(str(CORPUS / f"{name}.sid"))
    _, det = _detect_tables(sid, lambda *a, **k: None)
    return sid, det


def _song(name):
    if not PRESETS.is_file():
        pytest.skip("presets.json not generated")
    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, f"{name}.sid")
    lines = []
    sng = convert(str(CORPUS / f"{name}.sid"), log=lines.append, **opts)
    return sng, lines


def _record_of(ins):
    try:
        return int(ins.name.split(":")[0], 16) - 2
    except ValueError:
        return None


def _held_notes(song, voice=1):
    """[(note, instrument, [tie note or None per later row])] for every note
    of the drum+rise record on `voice`, first lap, followed by `LONG` or
    more rows with no new note."""
    track = song.tracks[voice]
    rows = list(RS._played_rows(track, len(song.patterns), song.patterns))
    out = []
    cur = 0
    for a, (_v, _pos, p, r, t) in enumerate(rows):
        n, ins, cmd, _d = song.patterns[p][4 * r:4 * r + 4]
        if ins:
            cur = ins
        if not (GT_FIRST_NOTE <= n <= GT_LAST_NOTE) or cmd == CMD_TONEPORTA:
            continue
        if _record_of(song.instruments[cur - 1]) != DRUM_RISE:
            continue
        later = []
        for _v2, _pos2, p2, r2, t2 in rows[a + 1:]:
            n2, ins2, cmd2, d2 = song.patterns[p2][4 * r2:4 * r2 + 4]
            if GT_FIRST_NOTE <= n2 <= GT_LAST_NOTE:
                if cmd2 == CMD_TONEPORTA and d2 == 0:
                    later.append(n2 + t2)
                    continue
                break
            later.append(None)
        if len(later) >= LONG:
            out.append((n + t, cur, later))
        if len(out) == 2:
            break
    return out


# --- reading the player ------------------------------------------------------

@needs_corpus
def test_the_rise_block_reads_a_128_entry_table():
    """`ASL / TAY / LDA $AEEF,Y` after the increment: two-byte entries, the
    index's bit 7 dropped -- the same table `find_freq_table` validates."""
    sid, det = _det("Kentilla")
    block = RS.rise_block(sid, det)
    lookup = RS.rise_lookup(sid, block)
    assert lookup == RS.RiseLookup(0xAEEF, 128, False)
    assert find_freq_table(sid).addr == lookup.addr


@needs_corpus
def test_past_the_table_the_climb_reads_the_bytes_after_it_and_wraps():
    sid, det = _det("Kentilla")
    lookup = RS.rise_lookup(sid, RS.rise_block(sid, det))
    table = find_freq_table(sid)
    assert table.length == 96
    # in the table: the entry itself
    assert RS.rise_tail_note(sid, lookup, table, 40, 0) == 40
    # above G#7 no pattern note can say it
    assert RS.rise_tail_note(sid, lookup, table, 93, 0) is None
    # entry 96 is the word after the table, $0700 in the image: nearest
    # G#2 ($06E8, Goattracker note 32)
    off = sid.to_offset(lookup.addr + 2 * 96)
    assert sid.data[off] | sid.data[off + 1] << 8 == 0x0700
    assert RS.rise_tail_note(sid, lookup, table, 96, 0) == 32
    # 128 is entry 0 again
    assert RS.rise_tail_note(sid, lookup, table, 128, 0) == 0


def test_a_repeated_position_is_written_out_and_the_restart_follows():
    track = [0x01, 0xD3, 0x00, 0x02, 0xFF, 0x03]
    new, moved = RS._written_out([track], {(0, 2): 4})
    # the restart named position 3 (pattern 2), which is now position 5
    assert new == [[0x01, 0x00, 0x00, 0x00, 0x00, 0x02, 0xFF, 0x05]]
    assert moved[0][2] == [1, 2, 3, 4]
    assert moved[0][3] == [5]
    full = [0x01] * 250 + [0xD3, 0x00, 0xFF, 0x00]
    assert RS._written_out([full], {(0, 251): 4})[1] is None
    # a repeat with a transpose between it and its pattern is not written out
    assert RS._written_out([[0xD3, 0xF2, 0x00, 0xFF, 0x00]],
                           {(0, 2): 4})[1] is None


# --- what is emitted ---------------------------------------------------------

@needs_corpus
def test_kentilla_held_drum_notes_climb_through_their_rests():
    sng, lines = _song("Kentilla")
    assert any(l.startswith("Rise stair (bit $02)") and "tail:" in l
               for l in lines), lines
    song = parse_sng(sng)
    held = _held_notes(song)
    assert len(held) == 2, [len(h[2]) for h in held]
    for note, ins, later in held:
        ties = [n for n in later if n is not None]
        # 192 and 96 rest rows: three steps in four rows
        assert len(ties) >= len(later) // 2, (note, len(ties), len(later))
        # the first ties climb a semitone each, from above the program's
        # last step (+3), until the top of the pattern range
        run = ties[:40]
        assert run[0] > note + 3, (note, run[:4])
        assert all(b - a == 1 for a, b in zip(run, run[1:])), run
        # no tie while the record's own program is still running
        wtbl = song.tables["WTBL"]
        calls = RS._gw_pre_note_hr.program_calls(
            wtbl, song.instruments[ins - 1].wave_ptr)
        first = next(j for j, n in enumerate(later, start=1) if n is not None)
        assert first * 33 >= calls, (first, calls)


@needs_corpus
def test_the_four_plays_of_the_first_rest_are_four_positions():
    """`$D3 $00` played pattern 0 four times after the first held note; the
    four plays now want different ties, so they are four patterns."""
    def fours(track):
        end = track.index(0xFF)
        return sum(1 for i in range(end - 1)
                   if track[i] == 0xD3 and track[i + 1] == 0x00)

    sng, _ = _song("Kentilla")
    on = parse_sng(sng).tracks[1]
    sng_off, _ = _song_off("Kentilla")
    off = parse_sng(sng_off).tracks[1]
    assert fours(on) == fours(off) - 1
    assert len(on) == len(off) + 2


def _song_off(name):
    old = RS.RISE_TAIL
    RS.RISE_TAIL = False
    try:
        return _song(name)
    finally:
        RS.RISE_TAIL = old


@needs_corpus
def test_short_circuited_the_rests_park_again(monkeypatch):
    """The seam: with it off Kentilla is the build it was -- the two held
    notes sit on their program's last step for the whole rest."""
    monkeypatch.setattr(RS, "RISE_TAIL", False)
    sng, lines = _song("Kentilla")
    held = _held_notes(parse_sng(sng))
    assert held and all(all(n is None for n in later)
                        for _n, _i, later in held)
    assert not any("tail:" in l for l in lines)

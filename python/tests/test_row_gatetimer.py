"""A track that shortens its rows mid-song keeps every voice playing
(h2g.goatwriter.row_gatetimer).

Knucklebusters' subtune 0 (the report's extra row Knucklebusters_1) opens on
18-call rows. Its voice 2 track reads `$FD 01 02` after 3008 rows: 9 calls a
row, which a gatetimer of 17 never reaches, and the voice stops fetching.
"""
import json
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

import fidelity  # noqa: E402
from h2g import convert as convert_module  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import row_gatetimer as rg  # noqa: E402
from h2g.goatwriter.constants import CMD_SETTEMPO, HEADER_LEN  # noqa: E402

CORPUS = pathlib.Path(
    "C:/Users/mit/claude/c64server/SIDM2/SID/Hubbard_Rob")
KNUCKLE = CORPUS / "Knucklebusters.sid"
# The rows the player's `$FD 01 02` comes after, and the seconds that see all
# three voices past it (voice 2's rows shorten below its gatetimer last).
FD_ROW, WINDOW = 3008, 600

needs_corpus = pytest.mark.skipif(not KNUCKLE.exists(),
                                  reason="corpus not on this machine")
needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(), reason="siddump not built")

REC, NAME = 25, 16
NOTE, REST = 0x90, 0xBD


def _record(ticks, name=b"02:00-00-00"):
    return (bytes([9, 0, 1, 1, 0, 0, 0, 0x80 | ticks, 9])
            + name.ljust(NAME, b"\0"))


def _song(records, patterns, orders):
    """A GTS5 song of one subtune with empty tables."""
    out = bytearray(b"GTS5".ljust(HEADER_LEN, b"\0")) + bytes([1])
    for order in orders:
        out += bytes([len(order) + 1, *order, 0xFF, 0])
    out += bytes([len(records)]) + b"".join(records) + bytes(4)
    out += bytes([len(patterns)])
    for rows in patterns:
        rows = rows + [(0xFF, 0, 0, 0)]
        out += bytes([len(rows)]) + b"".join(bytes(r) for r in rows)
    return bytes(out)


def _columns(blob):
    from h2g.instrument_drop import _layout
    at, _tables, _patt, patterns = _layout(blob)
    ticks = [blob[at + 1 + k * REC + 7] & 0x3F for k in range(blob[at])]
    return ([[blob[s + r * 4 + 1] for r in range(n)] for s, n in patterns],
            ticks)


def _ticks(calls):
    return calls - 1


# --- on a song written here --------------------------------------------------

LONG = [(NOTE, 1, CMD_SETTEMPO, 18), (REST, 0, 0, 0)]
SHORT = [(NOTE, 1, CMD_SETTEMPO, 9), (REST, 0, 0, 0)]
REST2 = [(REST, 0, 0, 0)] * 2


def test_a_column_on_short_rows_takes_a_clone_and_the_long_rows_keep_theirs():
    # Record 1 is the one a voice opens on, so the clone is of record 2.
    two = [[(n, i and 2, c, d) for n, i, c, d in p] for p in (LONG, SHORT)]
    blob = _song([_record(5), _record(17)], two + [REST2],
                 [[0, 1], [2, 2], [2, 2]])
    out = rg.fit_row_gatetimers(blob, 3, _ticks)
    columns, ticks = _columns(out)
    assert ticks == [5, 17, 8]
    assert columns[0][0] == 2 and columns[1][0] == 3


def test_a_record_only_short_rows_play_is_lowered_where_it_stands():
    two = [[(n, i and 2, c, d) for n, i, c, d in SHORT], REST2]
    blob = _song([_record(5), _record(17)], two, [[0], [1], [1]])
    columns, ticks = _columns(rg.fit_row_gatetimers(blob, 3, _ticks))
    assert ticks == [5, 8] and columns[0][0] == 2


def test_the_songs_own_shorter_record_is_taken_before_a_number_is_spent():
    two = [[(n, i and 2, c, d) for n, i, c, d in p] for p in (LONG, SHORT)]
    three = [(NOTE, 3, 0, 0), (REST, 0, 0, 0)]
    blob = _song([_record(5), _record(17), _record(8)], two + [REST2, three],
                 [[0, 1], [3, 2], [2, 2]])
    columns, ticks = _columns(rg.fit_row_gatetimers(blob, 3, _ticks))
    assert ticks == [5, 17, 8] and columns[1][0] == 3


def test_the_command_reaches_the_voices_that_do_not_carry_it():
    held = [(NOTE, 2, 0, 0)] + [(REST, 0, 0, 0)] * 3
    blob = _song([_record(5), _record(17)],
                 [[(NOTE, 1, *r[2:]) for r in LONG + SHORT], held],
                 [[0], [1], [1]])
    _columns_out, ticks = _columns(rg.fit_row_gatetimers(blob, 3, _ticks))
    assert ticks[1] == 8


def test_a_pattern_both_rows_play_is_copied_for_the_short_ones():
    both = [(NOTE, 2, 0, 0), (REST, 0, 0, 0)]
    lead = [[(n, i and 2, c, d) for n, i, c, d in p] for p in (LONG, SHORT)]
    blob = _song([_record(5), _record(17)], lead + [both],
                 [[0, 1], [2, 2], [2, 2]])
    columns, ticks = _columns(rg.fit_row_gatetimers(blob, 3, _ticks))
    assert len(columns) == 4 and ticks == [5, 17, 8]
    assert columns[0][0] == columns[2][0] == 2
    assert columns[1][0] == columns[3][0] == 3


def test_a_song_whose_rows_reach_their_gatetimers_keeps_its_bytes():
    blob = _song([_record(5), _record(8)],
                 [[(n, i and 2, c, d) for n, i, c, d in p]
                  for p in (LONG, SHORT)] + [REST2], [[0, 1], [2, 2], [2, 2]])
    assert rg.fit_row_gatetimers(blob, 3, _ticks) == blob


# --- on Knucklebusters -------------------------------------------------------

def _knuckle(monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setattr(convert_module, "_fit_row_gatetimers",
                            lambda blob, *_a, **_k: blob)
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, KNUCKLE.name)
    sng, _ = fidelity.legalise_restarts(
        bytes(convert(str(KNUCKLE), log=lambda m: None, **opts)))
    return sng, doc["songs"][KNUCKLE.name]["multiplier"], opts


def _stalls(sng, multiplier):
    from h2g.instrument_drop import _layout
    at = _layout(sng)[0]
    return {col.record
            for col, (short, _n) in rg.held_calls(sng, multiplier).items()
            if sng[at + 1 + (col.record - 1) * REC + 7] & 0x3F > short - 1}


@needs_corpus
@needs_siddump
def test_no_voice_of_the_first_subtune_stops_before_the_original(tmp_path):
    sng, multiplier, opts = _knuckle()
    assert not _stalls(sng, multiplier)
    packed = fidelity.pack_sid(sng, tmp_path, fidelity.GT2RELOC, multiplier,
                               original=KNUCKLE)
    if packed is None:
        pytest.skip("gt2reloc not on this machine")
    cal, _ = fidelity.table_calibration(KNUCKLE, opts)
    theirs = fidelity.run_siddump(KNUCKLE, WINDOW, 0, fidelity.SIDDUMP, cal)
    ours = fidelity.run_siddump(packed, WINDOW, 0, fidelity.SIDDUMP,
                                calls=multiplier)
    for a, b in zip(theirs, ours):
        n = len(a.attack_frames)
        assert abs(len(b.attack_frames) - n) <= 1
        assert max(abs(x - y) for x, y in zip(
            a.attack_frames, b.attack_frames)) <= 25


@needs_corpus
def test_without_the_pass_the_same_records_stall(monkeypatch):
    sng, multiplier, _opts = _knuckle(monkeypatch)
    assert len(_stalls(sng, multiplier)) > 20


@needs_corpus
def test_the_rows_before_the_command_keep_every_gatetimer(monkeypatch):
    """The first 3008 rows play the same gatetimers with the pass as without
    it: the pattern both kinds of row play has a copy."""
    def early(sng):
        song, ticks, out = rg._RgSong(sng), rg._rg_ticks(sng), []
        for at, order in song.orders[:3]:
            ins = 1
            for _entry, p, r in rg._rg_lane(at, order, song.bodies, FD_ROW)[0]:
                ins = song.bodies[p][r * 4 + 1] or ins
                out.append(ticks[ins])
        return out
    fitted = early(_knuckle()[0])
    assert fitted == early(_knuckle(monkeypatch)[0])
    assert len(fitted) == 3 * FD_ROW and max(fitted) == 17

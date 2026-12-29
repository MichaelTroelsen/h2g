"""Task `orphan-patterns-after-copy-remap`: `prune` leaves no unplayed pattern.

`convert_patterns(used=...)` prunes against the RAW orderlists. The passes that
run after it (`reindex_tracks`' tempo / fraction / tie copies, pulse phase)
repoint orderlist positions at COPIES appended past the table, so a source
whose every position moved stayed in the table unplayed and cost a pattern
number: at 3b1c66d C64ME reached `build_sng` with 136 patterns, ten of which
no orderlist plays (01 02 03 0A 0B 0D 0E 3A 3B 3E). Measured 2026-10-06 at
6e467ff, under presets: 12 files with `prune` on carried unplayed patterns
(5_Title_Tunes 19, Rasputin 14, C64ME 10, Star_Paws 8, ...);
`patterns.drop_unplayed_patterns` now runs last before the writer.

The renumbering is not meant to move a sound: the 12 movers resolve, per
orderlist position, to the same pattern bytes before and after (checked
outside this file against a base copy). What this file pins is the
mechanism, where a corpus-free test can, and the C64ME property.
"""
import json
import sys
from pathlib import Path

import pytest

from corpus import CORPUS, needs_corpus

PYTHON_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PYTHON_ROOT))

from h2g import convert as convert_module  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.patterns import (GT_COMMAND_FLOOR, GT_ORDER_RESTART,  # noqa: E402
                          PatternList, drop_unplayed_patterns,
                          pattern_references)
from h2g.goatwriter.note_passes import note_bit7_rows  # noqa: E402
import songview  # noqa: E402

C64ME = "Commodore_64_Music_Examples.sid"


def _pat(note):
    return [note, 1, 0, 0]


def test_unreferenced_patterns_are_dropped_and_the_rest_renumbered():
    pats = [_pat(10), _pat(11), _pat(12), _pat(13)]
    tracks = [[0, 1, 3, 3, GT_ORDER_RESTART, 0],
              [3, 0xD2, 1, GT_ORDER_RESTART, 1]]
    tracks, pats, dropped = drop_unplayed_patterns(tracks, pats)
    assert dropped == [2]
    assert pats == [_pat(10), _pat(11), _pat(13)]
    # pattern 3 -> 2; the repeat byte and BOTH restart operands are not
    # pattern references and must come through untouched
    assert tracks == [[0, 1, 2, 2, GT_ORDER_RESTART, 0],
                      [2, 0xD2, 1, GT_ORDER_RESTART, 1]]


def test_the_arguments_are_not_edited():
    """The walks and a caller's captures hold these lists: a renumbering
    in place is what failed 11 tests in the first attempt."""
    pats = PatternList([_pat(10), _pat(11), _pat(12)], {0: frozenset(), 2: None})
    tracks = [[0, 2, GT_ORDER_RESTART, 0]]
    pats_before, tracks_before = [list(p) for p in pats], [list(t) for t in tracks]
    out_tracks, out_pats, dropped = drop_unplayed_patterns(tracks, pats)
    assert dropped == [1]
    assert out_pats is not pats and out_tracks is not tracks
    assert [list(p) for p in pats] == pats_before and tracks == tracks_before
    assert pats.note_bit7 == {0: frozenset(), 2: None} and pats.decoded == 3
    assert pats.ghosts == ()


def test_a_restart_operand_naming_a_dropped_number_is_not_a_reference():
    pats = [_pat(10), _pat(11), _pat(12)]
    tracks = [[0, 2, GT_ORDER_RESTART, 1]]      # `1` is a position, not a pattern
    tracks, pats, dropped = drop_unplayed_patterns(tracks, pats)
    assert dropped == [1]
    assert tracks == [[0, 1, GT_ORDER_RESTART, 1]]
    # ...and one naming a number that IS a kept pattern, which moves:
    # the operand 2 is a position, so it stays 2 though pattern 2 becomes 1
    pats = [_pat(10), _pat(11), _pat(12)]
    tracks = [[0, 2, 2, GT_ORDER_RESTART, 2]]
    tracks, pats, dropped = drop_unplayed_patterns(tracks, pats)
    assert dropped == [1]
    assert tracks == [[0, 1, 1, GT_ORDER_RESTART, 2]]


def test_everything_played_changes_nothing():
    pats = [_pat(10), _pat(11)]
    tracks = [[0, 1, GT_ORDER_RESTART, 0]]
    out_tracks, out_pats, dropped = drop_unplayed_patterns(tracks, pats)
    assert dropped == []
    assert out_pats == [_pat(10), _pat(11)] and out_tracks == [[0, 1, GT_ORDER_RESTART, 0]]


def test_a_dangling_reference_refuses_the_whole_pass():
    """Renumbering would make an index past the table land on a real pattern."""
    pats = [_pat(10), _pat(11), _pat(12)]
    tracks = [[0, 7, GT_ORDER_RESTART, 0]]
    out_tracks, out_pats, dropped = drop_unplayed_patterns(tracks, pats)
    assert dropped == []
    assert len(out_pats) == 3 and out_tracks == [[0, 7, GT_ORDER_RESTART, 0]]


def test_pattern_list_side_tables_follow_the_renumbering():
    pats = PatternList([_pat(10), _pat(11), _pat(12), _pat(13)],
                       {0: frozenset({1}), 1: frozenset({2}), 2: None})
    pats.decoded = 3        # entry 3 is a pass's copy
    tracks = [[0, 2, 3, GT_ORDER_RESTART, 0]]
    tracks, pats, dropped = drop_unplayed_patterns(tracks, pats)
    assert dropped == [1]
    assert pats.note_bit7 == {0: frozenset({1}), 1: None}
    assert pats.decoded == 2
    # The dropped decoded pattern stays a candidate for the note-column match
    assert pats.ghosts == (((11,), frozenset({2})),)


def test_a_dropped_decoded_pattern_still_blocks_a_lone_match():
    """Dropping S must not attribute a copy of S to the one pattern T that
    shares its note column: with S present the two disagree, so the copy is
    unattributed; the ghost keeps it that way."""
    s, t, copy = _pat(10), _pat(10), _pat(10)
    known = {0: frozenset({0}), 1: frozenset({1})}
    before = note_bit7_rows([s, t, copy], known, 2)
    assert before[2] is None
    pats = PatternList([s, t, copy], known)
    pats.decoded = 2
    tracks = [[1, 2, GT_ORDER_RESTART, 0]]      # pattern 0 (S) is unplayed
    tracks, pats, dropped = drop_unplayed_patterns(tracks, pats)
    assert dropped == [0]
    after = note_bit7_rows(pats, pats.note_bit7, pats.decoded, pats.ghosts)
    assert after[1] is None
    # ...which is exactly the bug the ghost prevents:
    assert note_bit7_rows(pats, pats.note_bit7, pats.decoded)[1] == frozenset({1})


def _played(s):
    return {int(w[1:], 16) for t in s.tracks
            for kind, w, _ in songview.decode_orderlist(t) if kind == "pattern"}


def _preset_convert(name, log=None, **over):
    from fidelity import _preset_opts
    doc = json.load(open(PYTHON_ROOT.parent / "presets.json"))
    opts = _preset_opts(doc, name)
    # pulse_resync runs last, and copies patterns while the song has room: the
    # drops' two arms leave it different room. Off in both, and so is
    # vibrato_resync, which joins and copies patterns after it, and
    # vibrato_rows, which cuts them anew.
    opts["pulse_resync"] = False
    opts["vibrato_resync"] = False
    opts["vibrato_rows"] = False
    opts.update(over)
    with pytest.MonkeyPatch.context() as patch:
        # The mid-song row pass (goatwriter.row_gatetimer) is last of all and
        # copies patterns in what room is left: off in both arms as well.
        patch.setattr(convert_module, "_fit_row_gatetimers",
                      lambda blob, *_a, **_k: blob)
        return convert(str(CORPUS / name), log=log or (lambda *a, **k: None),
                       **opts)


def _declined_filter_stops(lines):
    """Rows the classic filter stop declined at the pattern-table limit."""
    import re
    for ln in lines:
        m = re.search(r"Classic filter stop.*?(\d+) DROPPED \(pattern table", ln)
        if m:
            return int(m.group(1))
    return 0


def _filter_stop_only_diff(kept, undropped):
    """Count rows where the two builds differ, provided every difference is a
    CMD_SETFILTERPTR 0 the dropped build has and the undropped one lacks."""
    from h2g.goatwriter.constants import CMD_SETFILTERPTR
    n = 0
    assert len(kept) == len(undropped)
    for a, b in zip(kept, undropped):
        assert len(a) == len(b)
        for x, y in zip(a, b):
            if x == y:
                continue
            assert isinstance(x, tuple) and isinstance(y, tuple) and len(x) == len(y), (x, y)
            for r in range(0, len(x), 4):
                if x[r:r + 4] != y[r:r + 4]:
                    assert (x[r], x[r + 1]) == (y[r], y[r + 1]), (x[r:r + 4], y[r:r + 4])
                    if x[r + 2] == CMD_SETFILTERPTR and x[r + 3]:
                        # a restart (`fetch_restart`): the kept arm has room
                        # for the pattern copy the capped arm declined, or
                        # takes the row a declined stop left free. Not a
                        # stop, so not counted.
                        assert y[r + 2:r + 4] in ((0, 0), (CMD_SETFILTERPTR, 0)),                             y[r:r + 4]
                        continue
                    assert x[r + 2:r + 4] == (CMD_SETFILTERPTR, 0), x[r:r + 4]
                    assert y[r + 2:r + 4] == (0, 0), y[r:r + 4]
                    n += 1
    return n


@needs_corpus
def test_c64me_no_pattern_is_unplayed_by_every_orderlist():
    s = songview.parse_sng(_preset_convert(C64ME))
    unplayed = sorted(set(range(len(s.patterns))) - _played(s))
    assert unplayed == [], (
        f"{len(unplayed)} of {len(s.patterns)} patterns unplayed: "
        + " ".join(f"{i:02X}" for i in unplayed))


@needs_corpus
def test_c64me_without_prune_still_carries_them():
    """The pass belongs to `prune`: with it off the table is untouched."""
    # pulse_dwell off: it writes its own patterns over the unplayed ones, last.
    s = songview.parse_sng(_preset_convert(C64ME, prune=False,
                                           pulse_dwell=False))
    assert set(range(len(s.patterns))) - _played(s)


@needs_corpus
@pytest.mark.parametrize("name", ["Thanatos.sid", "Delta_Mix-E-Load_loader.sid",
                                  "Star_Paws.sid"])
def test_other_prune_files_that_carried_orphans_are_clean(name):
    # The drop's own claim, with `vibrato_phase` off: Thanatos ships it since
    # v0.5.689, and that pass clones patterns after the drop has run (the
    # orphans it leaves are pinned below, not forgiven here).
    s = songview.parse_sng(_preset_convert(name, vibrato_phase=False))
    assert set(range(len(s.patterns))) <= _played(s)


@needs_corpus
def test_thanatos_ships_vibrato_phase_and_leaves_no_unplayed_pattern():
    # `phase_classic_vibrato` repoints positions at copies after `convert`'s
    # drop has run; it drops its own orphans (`drop_unplayed_from`).
    doc = json.load(open(PYTHON_ROOT.parent / "presets.json"))
    assert doc["songs"]["Thanatos.sid"].get("vibrato_phase") is True
    s = songview.parse_sng(_preset_convert("Thanatos.sid"))
    assert sorted(set(range(len(s.patterns))) - _played(s)) == []


@needs_corpus
def test_thanatos_orphans_return_when_the_vibrato_phase_drop_is_short_circuited():
    import h2g.vibrato_phase as V
    real = V.drop_unplayed_from
    V.drop_unplayed_from = lambda blob, before=None: (blob, 0)
    try:
        s = songview.parse_sng(_preset_convert("Thanatos.sid"))
    finally:
        V.drop_unplayed_from = real
    # [0, 1, 4] under the five classes the early cap allowed; the room-limited
    # 19 classes, and the repeated pattern they no longer give up, copy more
    # patterns (34 against the shipped 20) and orphan the originals 3 and 9-18
    # as well
    assert (sorted(set(range(len(s.patterns))) - _played(s))
            == [0, 1, 3, 4] + list(range(9, 19)))


def _resolved(sng):
    """Per orderlist position, the pattern BYTES it plays: numbering-free."""
    s = songview.parse_sng(sng)
    out = []
    for t in s.tracks:
        r, operand = [], False
        for b in t:
            if operand:
                r.append(("pos", b))
                operand = False
            elif b == GT_ORDER_RESTART:
                r.append("RST")
                operand = True
            elif b < GT_COMMAND_FLOOR:
                r.append(tuple(s.patterns[b]))
            else:
                r.append(b)
        out.append(r)
    return out, s.instruments, s.tables


@needs_corpus
@pytest.mark.parametrize("name", ["Thanatos.sid", "Star_Paws.sid",
                                  "Knucklebusters.sid", C64ME])
def test_the_drop_moves_numbering_only_not_what_any_position_plays(name):
    """The seam test for `PatternList.ghosts`: with the drop switched off,
    every orderlist position plays the same bytes. Without the ghosts
    reaching `note_bit7_rows`, Thanatos, Star_Paws and Knucklebusters turn
    restarted notes into ties here."""
    from h2g import convert as C
    over = {}
    if name == "Knucklebusters.sid":
        # vibrato_phase (shipped here since v0.5.692) repoints positions at
        # class copies after this drop and drops what it orphaned itself
        # (`drop_unplayed_from`, its own seam test below): off in both arms.
        doc = json.load(open(PYTHON_ROOT.parent / "presets.json"))
        assert doc["songs"][name].get("vibrato_phase") is True
        over = {"vibrato_phase": False}
    kept = _resolved(_preset_convert(name, **over))
    real = C.drop_unplayed_patterns
    C.drop_unplayed_patterns = lambda tracks, patterns: (tracks, patterns, [])
    lines = []
    try:
        undropped = _resolved(_preset_convert(name, log=lines.append, **over))
    finally:
        C.drop_unplayed_patterns = real
    # The undropped arm keeps every pattern the drop removes, so on a crowded
    # file it is at Goattracker's 208 when the classic filter stop runs (after
    # the drop) and that pass declines its copies -- Knucklebusters since
    # rest_two_stage (v0.5.670), 2 rows. A pattern number past 208 cannot be
    # spelt in an orderlist, so the reference cannot be uncapped: allow exactly
    # the rows its own log declined, as CMD_SETFILTERPTR 0 and nothing else.
    declined = _declined_filter_stops(lines)
    if any(l.startswith("Row gatetimers") and "declined" in l for l in lines):
        # The longer-row gatetimer pass (`funk_gatetimers`) copies patterns,
        # and the undropped arm's ghosts put it at the 208 cap where it
        # declines: the arms then differ by its clones, not by the drop
        # (Knucklebusters, 8 records split in the kept arm). Compare both
        # with that pass off.
        import h2g.funk_gatetimers as FG
        keep_row = C.split_funk_gatetimers
        C.split_funk_gatetimers = (
            lambda blob, rows, t, log=None: FG._split_class(blob, rows, t, log))
        try:
            kept = _resolved(_preset_convert(name, **over))
            C.drop_unplayed_patterns = lambda tracks, patterns: (tracks, patterns, [])
            lines = []
            undropped = _resolved(_preset_convert(name, log=lines.append, **over))
        finally:
            C.drop_unplayed_patterns = real
            C.split_funk_gatetimers = keep_row
        declined = _declined_filter_stops(lines)
    assert kept[1:] == undropped[1:]
    if declined == 0:
        assert kept == undropped
    else:
        assert _filter_stop_only_diff(kept[0], undropped[0]) == declined


@needs_corpus
@pytest.mark.parametrize("name", ["Thanatos.sid", "Saboteur_II.sid",
                                  "Chain_Reaction.sid", "Zoolook.sid",
                                  "Knucklebusters.sid"])
def test_the_vibrato_phase_drop_moves_numbering_only(name):
    import h2g.vibrato_phase as V
    kept = _resolved(_preset_convert(name))
    real = V.drop_unplayed_from
    V.drop_unplayed_from = lambda blob, before=None: (blob, 0)
    try:
        undropped = _resolved(_preset_convert(name))
    finally:
        V.drop_unplayed_from = real
    assert kept == undropped


def test_drop_unplayed_from_only_drops_what_the_pass_orphaned():
    import h2g.vibrato_phase as V
    from h2g.goatwriter import HEADER_LEN

    def sng(order, npat):
        b = bytearray(b"GTS5" + bytes(HEADER_LEN - 4))
        b += bytes([1])
        for t in range(3):
            o = order if t == 0 else [GT_ORDER_RESTART, 0]
            b += bytes([len(o) - 1]) + bytes(o)
        b += bytes([0])                       # no instruments
        for _ in range(4):
            b += bytes([0])                   # empty tables
        b.append(npat)
        for i in range(npat):
            b += bytes([1, 10 + i, 1, 0, 0])
        return bytes(b)
    # 4 patterns; before the pass 1 and 3 are unplayed (the song's own)
    before = sng([0, 2, GT_ORDER_RESTART, 0], 4)
    # the pass repoints position 1 at copy 3 and orphans 2
    after = sng([0, 3, GT_ORDER_RESTART, 0], 4)
    out, n = V.drop_unplayed_from(after, before)
    assert n == 1                       # only 2; 1 was unplayed already
    assert out[-3 * 5 - 1] == 3         # pattern count
    assert V.drop_unplayed_from(after)[1] == 2     # without `before`: 1 and 2

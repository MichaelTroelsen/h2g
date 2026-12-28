"""The classic vibrato's free-running phase where the age gate is 3 and the
record's own program slides (h2g.vibrato_phase, "Gate 3 and the slide record";
Nemesis_the_Warlock, -S1).

Nemesis' update is the classic one with `CMP #3 / BCC` for its age gate, and its
`$0C0A` record opens on a three-row slide and a `65 00` re-base on frame 4, so
the swing's first call is the one after the last row. Four pieces are pinned:

* the gate is read for the file named and for no other value,
* a `+0` waveform row after a slide or an absolute-note row keeps its note,
* a one-depth move that is the cycle's own step is no row (`folded`): the same
  swing in one row fewer, frame for frame in gplay.c's wavetable loop, and
* Nemesis itself: the model's phase is the one siddump of the original shows,
  and the copies that would pass `MAX_PATTERNS` take the slots the sources free
  instead of declining the pass.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import detect                                       # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter.constants import (SPEED_NOTE_RELATIVE,   # noqa: E402
                                      WAVECMD_PORTADOWN, WAVECMD_PORTAUP)
from h2g.instrument_drop import _layout                      # noqa: E402
from h2g.patterns import MAX_PATTERNS, pattern_references    # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NEM = CORPUS / "Nemesis_the_Warlock.sid"
ROW = 4                      # Nemesis' tempo: calls in a row
T_ROW = ROW - 1             # the program time the second row's pointer takes
SLIDE = 0xF2
STEP = 0x41


def test_a_row_on_plus_zero_after_a_slide_keeps_its_note():
    prog = {0: (STEP, 0), 1: (SLIDE, 5), 2: (SLIDE, 6), 3: (SLIDE, 7),
            4: (STEP, 0)}
    assert vp._kept_events(prog, slides=True)[4] == (STEP, 0)
    # Left alone it is "no note", as the held program reads every record.
    assert vp._kept_events(prog)[4] == (STEP, 0x80)


def test_a_row_on_plus_zero_after_an_absolute_note_keeps_its_note():
    prog = {0: (STEP, 0), 1: (0x21, 0xBF), 2: (STEP, 0xBF), 3: (STEP, 0)}
    assert vp._kept_events(prog, slides=True)[3] == (STEP, 0)
    assert vp._kept_events(prog)[3] == (STEP, 0x80)


def test_a_row_on_plus_zero_with_nothing_to_undo_stays_no_note():
    prog = {0: (STEP, 0), 1: (STEP, 0), 2: (STEP, 0)}
    kept = vp._kept_events(prog, slides=True)
    assert kept[1] == (STEP, 0x80) and kept[2] == (STEP, 0x80)


def chains(bound, shift, kept, first):
    """The loop, and per `(j, a)` of one-depth moves the chain the pass lays
    with the move's row and the chain it lays without it (`folded`)."""
    null_row = (vp._WAVECMD_VIBRATO, 1)
    # Entries 1-2 the cycle's and null's, 3-7 the record's own absolute slides
    # (no note-relative bit: the model counts them no depth).
    stbl = [(bound - 2, 0), (SPEED_NOTE_RELATIVE, shift)] + [(0, 32)] * 6
    up, down = (WAVECMD_PORTAUP, 2), (WAVECMD_PORTADOWN, 2)
    moves = {1: up, -1: down}
    wtbl = [up] * bound + [down] * bound + [(0xFF, 1)]
    stem = len(wtbl) + 1
    wtbl += vp.stem_rows(kept, 0, T_ROW, null_row) + [(0xFF, 1)]
    out = {}
    for j in range(2 * bound):
        for a in (-1, 1):
            plain = vp.chain_rows(kept, 0, a, 1, T_ROW, null_row, moves,
                                  first) + [(0xFF, 1 + j)]
            fold = vp.chain_rows(kept, 0, 0, 1, T_ROW, null_row, {}, first,
                                 ends_at_move=True) + [
                (0xFF, 1 + (j - 1) % (2 * bound))]
            cyc = [1] * bound + [-1] * bound
            out[(j, a)] = (plain, fold, cyc[(j - 1) % (2 * bound)] == a)
    return wtbl, stbl, stem, out


@pytest.mark.parametrize("bound", [2, 4])
def test_a_folded_chain_swings_as_the_move_and_cycle_do(bound):
    """Where the cycle's row before the entry steps the move's way, the chain
    that jumps there with no move row is one row shorter and puts the swing
    on the same offset on every call."""
    shift, first = 2, 5
    kept = {0: (STEP, 0), 1: (SLIDE, 5), 2: (SLIDE, 6), 3: (SLIDE, 7),
            4: (STEP, 0)}
    wtbl0, stbl, stem, cases = chains(bound, shift, kept, first)
    folded = 0
    for (j, a), (plain, fold, ok) in cases.items():
        if not ok:
            continue
        folded += 1
        assert len(fold) == len(plain) - 1
        sims = []
        for rows in (plain, fold):
            wtbl = list(wtbl0)
            at = len(wtbl) + 1
            wtbl += rows
            sims.append(vp.simulate(wtbl, stbl, stem, 40, shift,
                                    switch=(T_ROW, at)))
        assert sims[0][first:] == sims[1][first:], (j, a)
    assert folded >= bound            # a one-depth move folds in half the rotations


def test_a_chain_of_a_jump_alone_is_never_asked_for():
    """`CMD_SETWAVEPTR` onto a jump row skips it, so a class with no event in
    the chain's span keeps its move row."""
    kept = {0: (STEP, 0), 1: (STEP, 0x80), 2: (STEP, 0x80)}
    rows = vp.chain_rows(kept, 0, 0, 1, T_ROW, (vp._WAVECMD_VIBRATO, 1), {},
                         3, ends_at_move=True)
    assert rows == []


def opts_for(name):
    doc = json.load(open(REPO_ROOT / "presets.json"))
    return {**fidelity._preset_opts(doc, name), "vibrato_phase": True}


def says(logs):
    return [x for x in logs if x.startswith("Phased vibrato")]


@needs_corpus
def test_the_gate_is_three_for_the_file_named_and_nothing_else(monkeypatch):
    sid = load_sid(str(NEM))
    det = detect.detect(sid, lambda m: None)
    assert vp._age_gate_at(sid, det) == 3 and vp.first_active(sid, det) == 3
    monkeypatch.setattr(vp, "GATE3_VERIFIED", frozenset())
    assert vp._age_gate_at(sid, det) is None
    assert vp.first_active(sid, det) is None
    # The four-frame gate is the pass's own and needs no naming.
    ace = load_sid(str(CORPUS / "ACE_II.sid"))
    ace_det = detect.detect(ace, lambda m: None)
    assert vp._age_gate_at(ace, ace_det) == vp.FIRST_ACTIVE


@needs_corpus
def test_nemesis_model_phase_is_the_one_siddump_shows():
    """Voice 2's note fetched on frame 2744 (record `$0C0A`; siddump of the
    original, `calls=1`): 1768 on frame 4, then 1792 1768 1744 1768 1792 --
    0, +1, 0, -1, 0, +1 depths of 24."""
    sid = load_sid(str(NEM))
    det = detect.detect(sid, lambda m: None)
    blob = convert(str(NEM), log=lambda m: None,
                   **{**opts_for(NEM.name), "vibrato_phase": False})
    notes = vp.note_phases(blob, sid, det, slides=True)
    assert len(notes) > 1200
    note = next(n for n in notes
                if n["frame"] == 2744 and n["place"][0] % 3 == 2)
    assert note["bound"] == 2 and note["first"] == 3
    assert [note["offsets"][j] for j in range(5, 11)] == [1, 0, -1, 0, 1, 0]


def tables_ok(blob):
    from h2g.vibrato_phase import _tracks_of
    _i, _t, _p, pats = _layout(blob)
    assert len(pats) <= MAX_PATTERNS
    refs = pattern_references(_tracks_of(blob)[1])
    assert refs and max(refs) < len(pats)


@needs_corpus
def test_nemesis_is_phased_within_its_room():
    base = convert(str(NEM), log=lambda m: None,
                   **{**opts_for(NEM.name), "vibrato_phase": False})
    logs = []
    on = convert(str(NEM), log=logs.append, **opts_for(NEM.name))
    assert on != base
    said = says(logs)
    assert said and "wavetable chain(s)" in said[0]
    covered = int(said[0].split(" of ")[0].split(":")[-1])
    assert covered > 900
    tables_ok(on)
    tables_ok(base)


@needs_corpus
def test_the_gate_the_room_and_the_compact_rows_are_load_bearing(monkeypatch):
    # The song without `pass_fill`: the cutoff is what is pinned here, and a
    # filled song has no number left for it (the test after this one).
    opts = {**opts_for(NEM.name), "pass_fill": False}
    base = convert(str(NEM), log=lambda m: None,
                   **{**opts, "vibrato_phase": False})
    logs = []
    on = convert(str(NEM), log=logs.append, **opts)
    full = int(says(logs)[0].split(" of ")[0].split(":")[-1])

    with monkeypatch.context() as mp:
        mp.setattr(vp, "GATE3_VERIFIED", frozenset())
        assert convert(str(NEM), log=lambda m: None, **opts) == base

    with monkeypatch.context() as mp:
        # The copies pass MAX_PATTERNS. Without the freed slots only the
        # notes before a cutoff frame fit (where no two patterns are written
        # as one either: `JOIN_PATTERNS` finds Nemesis all it needs) ...
        mp.setattr(vp, "REUSE_SLOTS", False)
        mp.setattr(vp, "JOIN_PATTERNS", False)
        logs3 = []
        cut = convert(str(NEM), log=logs3.append, **opts)
        assert cut != on and cut != base
        assert int(says(logs3)[0].split(" of ")[0].split(":")[-1]) < full
        tables_ok(cut)
        # ... and with neither the pass declines, as it used to.
        mp.setattr(vp, "TRIM_TO_FIT", False)
        declined = []
        assert convert(str(NEM), log=declined.append, **opts) == base
        assert any("declined" in x for x in declined)

    with monkeypatch.context() as mp:
        # Without the compact rows the wavetable holds fewer classes.
        mp.setattr(vp, "COMPACT", False)
        logs2 = []
        less = convert(str(NEM), log=logs2.append, **opts)
        assert less != on
        assert int(says(logs2)[0].split(" of ")[0].split(":")[-1]) < full


@needs_corpus
def test_a_filled_song_has_room_for_its_copies_in_the_freed_slots_only(
        monkeypatch):
    """Under `pass_fill` the re-grid's clones take all 208 pattern numbers
    before the copies ask for one, so without the freed slots not even the
    earliest cutoff fits and the pass declines; and the compact rows are worth
    classes there too."""
    opts = {**opts_for(NEM.name), "pass_fill": True}
    base = convert(str(NEM), log=lambda m: None,
                   **{**opts, "vibrato_phase": False})
    assert len(_layout(bytes(base))[3]) == MAX_PATTERNS
    logs = []
    on = convert(str(NEM), log=logs.append, **opts)
    assert on != base
    tables_ok(on)
    full = int(says(logs)[0].split(" of ")[0].split(":")[-1])
    with monkeypatch.context() as mp:
        mp.setattr(vp, "REUSE_SLOTS", False)
        mp.setattr(vp, "JOIN_PATTERNS", False)
        declined = []
        assert convert(str(NEM), log=declined.append, **opts) == base
        assert any("declined" in x for x in declined)
    with monkeypatch.context() as mp:
        mp.setattr(vp, "COMPACT", False)
        logs2 = []
        assert convert(str(NEM), log=logs2.append, **opts) != on
        assert int(says(logs2)[0].split(" of ")[0].split(":")[-1]) < full

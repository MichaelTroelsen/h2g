"""`pulse_phase_thin` (aud-gap-mozart, base 71eef66, v0.5.730).

Mozart's instrument 3 -- the voice-2 workhorse, 7814 of the 9026 pulse frames
of the first 180 s -- walks 42 pulse phases and asks 130 table rows for them;
the table (255 rows) holds 253 for seven other records, so the build drops it
to a static width and every note of it opens on one width where the original's
is anywhere on a 1344-wide band (mean |dPW| 523 over the record's frames).
`goatwriter.phase_thin.thin_plan` keeps the few phases that serve a record's
notes best and re-points every other note at the nearest kept phase of its direction.
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.goatwriter import phase_thin  # noqa: E402


def _writes(num, phases):
    return [(0, 0, {r: (num, p) for r, p in enumerate(phases)})]


def test_nothing_changes_where_the_table_holds_every_phase():
    ph = {3: {(2304, 1), (2368, 1)}}
    assert phase_thin.thin_plan(ph, _writes(3, sorted(ph[3])),
                                lambda p: 10) is None


def _flat(limit, per=3):
    """A table that takes `per` rows a phase and `limit` rows in all."""
    def rows(p):
        n = per * sum(len(v) for v in p.values())
        return n if n <= limit else None
    return rows


def test_thinning_keeps_the_phases_the_notes_use_and_repoints_the_rest():
    # one record on a lattice of 8 up phases; the table holds 3
    lattice = [2304 + 64 * k for k in range(8)]
    ph = {3: {(w, 1) for w in lattice}}
    # the notes use the first and last phase ten times each, the rest once
    notes = [(lattice[0], 1)] * 10 + [(lattice[-1], 1)] * 10 \
        + [(w, 1) for w in lattice[1:-1]]
    writes = _writes(3, notes)

    kept, new = phase_thin.thin_plan(ph, writes, _flat(9))
    assert len(kept[3]) == 3
    assert (lattice[0], 1) in kept[3] and (lattice[-1], 1) in kept[3]
    for (_ti, _pos, rows) in new:
        for (num, p) in rows.values():
            assert p in kept[3]           # every note names a kept phase
    # a note on a kept phase is untouched; one between two is moved to the
    # nearer one, never past it
    old = writes[0][2]
    for r, (_num, p) in new[0][2].items():
        assert abs(p[0] - old[r][1][0]) <= 64 * 3


def test_a_phase_never_moves_to_the_other_direction():
    ph = {3: {(2304, 1), (2368, 1), (2368, -1), (2432, -1)}}
    notes = sorted(ph[3])
    kept, new = phase_thin.thin_plan(
        ph, _writes(3, notes), _flat(6))
    assert sorted(d for (_w, d) in kept[3]) == [-1, 1]
    old = writes_by_row = {r: p for r, p in enumerate(notes)}
    for r, (_num, p) in new[0][2].items():
        assert p[1] == old[r][1]


def test_a_hold_or_counter0_plan_is_left_alone():
    ph = {3: {(2304, 1), (2368, 9)}}          # 9: a HOLD direction
    assert phase_thin.thin_plan(ph, _writes(3, sorted(ph[3])),
                                lambda p: None) is None


def test_rows_are_the_builders_not_a_flat_three_a_phase():
    # Two records of 6 phases each, the same notes. Record 1's phases are
    # cheap (2 rows each: a dense chain), record 2's dear (6 each). A table of
    # 24 rows holds 12 dense phases or 4 dear ones: the budget goes to the
    # record whose rows buy the most width.
    lat = [2304 + 64 * k for k in range(6)]
    ph = {1: {(w, 1) for w in lat}, 2: {(w, 1) for w in lat}}
    writes = [(0, 0, {r: (1, (w, 1)) for r, w in enumerate(lat)}),
              (0, 1, {r: (2, (w, 1)) for r, w in enumerate(lat)})]
    price = {1: 2, 2: 6}

    def rows(p):
        n = sum(price[k] * len(v) for k, v in p.items())
        return n if n <= 24 else None

    kept, _new = phase_thin.thin_plan(ph, writes, rows)
    assert len(kept[1]) == 6 and len(kept[2]) < 6      # dense record whole
    assert rows(kept) is not None


def test_note_span_is_the_rows_to_the_next_note():
    from h2g.goatwriter.constants import GT_FIRST_NOTE
    n = GT_FIRST_NOTE
    pat = [n, 1, 0, 0,  0, 0, 0, 0,  0, 0, 0, 0,  n, 1, 0, 0,  0xFF, 0, 0, 0]
    assert phase_thin.note_span([[0]], [pat], 0, 0, 0) == 3
    assert phase_thin.note_span([[0]], [pat], 0, 0, 3) == 1   # to the end
    assert phase_thin.note_span([[5]], [pat], 0, 0, 0) == 1   # no such pattern


def _mozart(**override):
    import json
    import fidelity as F
    from h2g.convert import convert
    doc = json.loads((pathlib.Path(__file__).resolve().parents[2]
                      / "presets.json").read_text(encoding="utf-8"))
    opts = F._preset_opts(doc, "Mozart.sid")
    # Shipped since: the thinning is not consulted where running loops apply.
    opts.update(pulse_carry=False, pulse_dwell=False,
                pulse_phase_passes=False)
    opts.update(override)
    logs = []
    sng = convert(str(CORPUS / "Mozart.sid"), log=logs.append, **opts)
    return sng, logs


@needs_corpus
def test_mozart_places_every_record_under_the_option():
    sng, logs = _mozart(pulse_phase_thin=True)
    assert any("Pulse phase thin" in m for m in logs)
    placed = [m for m in logs if "shared ramps" in m]
    assert placed and "place 14 of 14" in placed[0], placed
    assert not any("LOSE THEIR PHASE ENTRIES" in m for m in logs)
    # instrument 3 is on the table now: no fall-back to a static width
    assert not any("INSTRUMENT 3," in m for m in logs)


@needs_corpus
def test_mozart_without_the_option_still_drops_instrument_3():
    sng, logs = _mozart(pulse_phase_thin=False)
    assert any("NEEDS 130 TABLE ROWS FOR INSTRUMENT 3" in m for m in logs)
    sng_on, _ = _mozart(pulse_phase_thin=True)
    assert sng != sng_on

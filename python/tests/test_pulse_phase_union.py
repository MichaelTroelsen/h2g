"""The shared pulse-phase layout's UNION BLOCKS (`_lay_pulse_phase_table`,
`_union_groups`, `_union_kind`).

Records whose sweeps agree on (speed, lo, hi, wrap) can share one
`_phase_block` laid over the union of their phase sets, each record's start
and index pointing into it. Three properties hold that up, one test each:

* every entry point the union ships plays, call for call, what the same
  phase plays from the unlimited per-phase layout -- including on
  5_Title_Tunes' first table, where records 3 and 6 share a sweep but not a
  `_union_kind`, and a union across kinds plays 22 of 56 entries off;
* a union is never taken where it silences a record -- on Gremlins, with
  the triangle's out-of-band ramps laid empty as before `_leg_ramps`, both
  unions together put record 22 (1344 note rows) on pointer 0;
* the unions are taken where they help: fewer rows, fewer records degraded.

Figures measured under forced `pulse_phase` at be0aeb1 + this change.

**Re-pinned at the phase blocks' lattice legs** (task
`phase-block-legs-on-the-nibble-lattice`): a union is laid over ONE loop, so
records join one only if they turn on the same cycle (`_phase_cycle` is part
of `_union_groups`' key). Records of one step whose seeds sit on different
lattices -- Gremlins 3 / 7, Commando 1 / 7, 5_Title_Tunes 3 / 6 -- no longer
share; the rest of the corpus's groups are as they were.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pulse_phase import (_corpus_and_presets,  # noqa: E402
                              _play_pulse_table)

_CALLS = 3200


def _table_calls(name: str) -> list:
    """Every `build_pulse_phase_table` call convert.py makes on `name` under
    its presets with `pulse_phase` forced, as its positional arguments --
    a compilation makes one per player."""
    corpus, doc = _corpus_and_presets()
    path = corpus / name
    if not path.exists():
        import pytest
        pytest.skip(f"{name} not in the corpus here")
    import fidelity
    from h2g import convert as C
    kwargs = fidelity._preset_opts(doc, name)
    # pulse_carry_stair (five-title-tunes-later-loop-passes) replaces the plan of entries this test pins.
    kwargs.pop("pulse_carry_stair", None)
    kwargs["pulse_phase"] = True
    # v0.5.709: pulse_phase_passes (shipped on this song) unrolls the laps; this test pins the anchored plan.
    kwargs["pulse_phase_passes"] = False
    # v0.5.718: pulse_lo_phase (shipped on Master_of_Magic) appends rows; this test pins the planner alone.
    kwargs["pulse_lo_phase"] = False
    calls: list = []
    real = C.build_pulse_phase_table

    def spy(*a, **kw):
        calls.append(a)
        return real(*a, **kw)
    C.build_pulse_phase_table = spy
    try:
        C.convert(str(path), log=lambda m: None, **kwargs)
    finally:
        C.build_pulse_phase_table = real
    assert calls, f"{name} never reached the phase table"
    return calls


def _layouts(args: tuple) -> tuple:
    """(shared layout, unlimited per-phase reference) for one call."""
    import h2g.goatwriter as G
    from h2g.goatwriter import pulse as P
    sid, det, iu, pulse, mult, phases, _, lead = args
    shared = P._lay_pulse_phase_table(sid, det, iu, pulse, mult, phases,
                                      None, lead, True)
    limit = G.GT_MAX_TABLELEN
    G.constants.GT_MAX_TABLELEN = 10 ** 6
    try:
        ref = P._lay_pulse_phase_table(sid, det, iu, pulse, mult, phases,
                                       None, lead, False)
    finally:
        G.constants.GT_MAX_TABLELEN = limit
    assert ref[3] == 0, "the unlimited reference degraded"
    return shared, ref


def test_union_blocks_play_the_widths_each_record_played_alone():
    """Every file whose first table has a sweep group: each index entry of
    the shared layout, and each phase-tracked record's own pointer, plays
    over 3200 calls exactly the widths the same phase plays from the
    per-phase layout with no table limit. 5_Title_Tunes is the case that
    needs `_union_kind` (3 "plain" and 6 "chained" on one sweep)."""
    from h2g.goatwriter import pulse as P
    files = ["5_Title_Tunes.sid", "Battle_of_Britain.sid", "Commando.sid",
             "Flash_Gordon.sid", "Game_Killer.sid", "Gremlins.sid",
             "Human_Race.sid", "Master_of_Magic.sid",
             "Phantoms_of_the_Asteroid.sid", "Sanxion.sid", "Sigma_Seven.sid"]
    for name in files:
        args = _table_calls(name)[0]
        sid, det, iu, pulse, mult, phases, _, lead = args
        # 5_Title_Tunes' pair is the next test's; Commando's records 1 and 7
        # turn on $820..$E40 and $840..$E60 and so no longer share a loop.
        if name not in ("5_Title_Tunes.sid", "Commando.sid"):
            assert P._union_groups(sid, det, iu, mult, phases, lead), name
        shared, ref = _layouts(args)
        entries, starts, index = shared[0], shared[1], shared[2]
        for key, at in index.items():
            assert (_play_pulse_table(entries, at, _CALLS)
                    == _play_pulse_table(ref[0], ref[2][key], _CALLS)), (name, key)
        for num in {k[0] for k in index}:
            assert (_play_pulse_table(entries, starts[num - 1], _CALLS)
                    == _play_pulse_table(ref[0], ref[1][num - 1], _CALLS)), (name, num)


def test_5_title_tunes_records_3_and_6_share_a_sweep_not_a_cycle():
    """Was `..._share_a_sweep_not_a_kind` (3 "plain", 6 "chained" on one
    sweep: a union across kinds played 22 of 56 entries off). On the
    lattice legs both are "chained" and they differ in the CYCLE instead:
    record 3 turns on $8E0..$E60, record 6 on $880..$E00, from seeds on
    different lattices of the same step, so `_union_groups` still offers no
    union of them -- one loop cannot turn on both. (The kind half of the key
    is kept for soundness; no two corpus records of one cycle differ in kind
    any more -- 11 groups of two or more, all one kind, at f75cc7f + the
    lattice legs.)"""
    from h2g.goatwriter import pulse as P
    sid, det, iu, pulse, mult, phases, _, lead = _table_calls("5_Title_Tunes.sid")[0]
    params = {n: P._phase_sweep_params(sid, det, n - 1 - lead, mult) for n in (3, 6)}
    assert params[3][1:] == params[6][1:]
    want = {n: set(phases[n]) | {(params[n][0], +1)} for n in (3, 6)}
    kinds = {n: P._union_kind(want[n], *params[n][1:]) for n in (3, 6)}
    assert kinds == {3: "chained", 6: "chained"}, kinds
    cycles = {n: P._phase_cycle(want[n], params[n][2], params[n][3], params[n][5])
              for n in (3, 6)}
    assert cycles == {3: (0x8E0, 0xE60), 6: (0x880, 0xE00)}, cycles
    assert P._union_groups(sid, det, iu, mult, phases, lead) == {}


def test_no_union_silences_a_record(monkeypatch):
    """Gremlins, with its triangle phases outside the band laid as the
    clamp laid them (empty ramps -- the table before `_leg_ramps`): unioning
    (3, 7) and (6, 20) together keeps 10 and 20 swept but puts record 22 --
    1344 note rows -- on pointer 0; (6, 20) alone keeps 20 swept and
    degrades only 10, to its static width. The layout takes the one that
    silences nothing.

    The clamp is put back by hand because the real file no longer poses the
    choice: with wrap ramps record 10's block is 113 rows, not 92, it
    degrades in either layout, and both unions then fit with nothing
    silenced (168 rows, pinned below). The selection rule under test is
    `_lay_pulse_phase_table`'s, which `_leg_ramps` does not touch."""
    from h2g.goatwriter import pulse as P
    sid, det, iu, pulse, mult, phases, _, lead = _table_calls("Gremlins.sid")[0]
    # On the lattice legs records 3 and 7 turn on different cycles and no
    # longer share, so only (6, 20) is offered, and the real file poses no
    # choice at all.
    groups = P._union_groups(sid, det, iu, mult, phases, lead)
    assert sorted(sorted(m) for m in groups.values()) == [[6, 20]]
    both = P._lay_pulse_phase_pass(sid, det, iu, pulse, mult, phases, None,
                                   lead, True, groups)
    assert [i + 1 for i, v in enumerate(both[1]) if v == 0] == []
    # Put the layout back as the choice was measured: the clamp, loops on the
    # bounds and whole-tick legs.
    real = P._leg_ramps
    monkeypatch.setattr(P, "_leg_ramps", lambda w, d, lo_v, hi_v, wrap, step:
                        real(w, d, lo_v, hi_v, wrap, None))
    monkeypatch.setattr(P, "_phase_cycle", lambda want, lo_v, hi_v, step:
                        (lo_v, hi_v))
    monkeypatch.setattr(P, "_nearest_ticks", lambda distance, speed:
                        distance // speed)
    monkeypatch.setattr(P, "_minority_cycles", lambda want, cycle, step: {})
    groups = P._union_groups(sid, det, iu, mult, phases, lead)
    assert sorted(sorted(m) for m in groups.values()) == [[3, 7], [6, 20]]
    both = P._lay_pulse_phase_pass(sid, det, iu, pulse, mult, phases, None,
                                   lead, True, groups)
    assert [i + 1 for i, v in enumerate(both[1]) if v == 0] == [22]
    shared = P._lay_pulse_phase_table(sid, det, iu, pulse, mult, phases,
                                      None, lead, True)
    assert 0 not in shared[1], shared[1]
    assert (shared[4], shared[3]) == (0, 1)
    assert {k[0] for k in shared[2]} == {3, 6, 7, 20}


def test_unions_buy_rows_and_records():
    """Where a union helps it is taken: the shared layout's rows and the
    records it keeps swept, against the per-record shared layout (no union),
    which is what shipped before."""
    from h2g.goatwriter import pulse as P
    want = {  # name: ((rows, kept) with unions, (rows, kept) without)
        # Re-pinned at the lattice legs (was 103/172, 59/200, 147/225): the
        # loops are 56 to 64 ticks shorter than the bound-to-bound ones.
        "Master_of_Magic.sid": ((102, {11, 14}), (170, {11, 14})),
        "Phantoms_of_the_Asteroid.sid": ((58, {1, 7, 16, 17}), (196, {1, 7, 16, 17})),
        "Battle_of_Britain.sid": ((143, {7, 8, 9, 10, 11, 15, 16}),
                                  (215, {7, 8, 9, 10, 11, 15, 16})),
        # Re-pinned at the triangle's wrap ramps (was ((252, {3, 6, 7,
        # 20}), ...)): record 10's out-of-band ramps grow its block to 113
        # rows, it degrades either way, and both unions now fit.
        # Re-pinned again at the lattice legs (was ((168, ...), (254, ...))):
        # records 3 and 7 turn on different cycles and no longer union, so
        # the shared layout is 248 rows and the no-union one 250.
        "Gremlins.sid": ((248, {3, 6, 7, 20}), (250, {3, 6, 7})),
        # Re-pinned at the lockstep triangle walk (was ((252, {1, 4, 18,
        # 21, 23}), (249, {1, 4, 18, 21}))): subtune 0 voice 1 is walked,
        # record 2 joins the plan, 21 no longer fits, and record 2 lays its
        # plain loop (`_phase_block` chains only a "chained" record).
        # Re-pinned again at the wrap ramps (was ((237, ...), (234, ...))):
        # record 2's ($080, down) now ramps $880 and lands ON $800, so the
        # record's kind goes from None to "chained" (its own shared block
        # 77 -> 54 rows) and it unions with record 1; records 18 and 23
        # each pay 3 rows for their wrap ramps (55 -> 58, 58 -> 61).
        # Re-pinned at the lattice legs (was ((179, {1, 2, 4, 18, 23}),
        # (214, ...))): record 23's 61 rows no longer fit behind 21's 87, so
        # 21 is kept in its place (5 of 7 swept either way).
        # Re-pinned at phase-seed-minority-lattice (was ((245, {1, 2, 4, 18,
        # 21}), (200, {1, 2, 4, 18}))): records 18 and 23 chain, their seed
        # phase on its own loop, and union.
        "Human_Race.sid": ((242, {1, 2, 4, 18, 21, 23}),
                           (237, {1, 2, 4, 18, 23})),
    }
    for name, (with_u, without) in want.items():
        sid, det, iu, pulse, mult, phases, _, lead = _table_calls(name)[0]
        got = P._lay_pulse_phase_table(sid, det, iu, pulse, mult, phases,
                                       None, lead, True)
        alone = P._lay_pulse_phase_pass(sid, det, iu, pulse, mult, phases,
                                        None, lead, True, {})
        assert (len(got[0]), {k[0] for k in got[2]}) == with_u, name
        assert (len(alone[0]), {k[0] for k in alone[2]}) == without, name
        assert got[4] == 0 and alone[4] == 0, name


import pytest  # noqa: E402
from corpus import folds_unread  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _folds_as_measured(folds_unread):
    """The layouts here were measured before the folded accumulate spelling
    was read; see `corpus.folds_unread`."""

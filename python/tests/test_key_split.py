"""Two original instruments that `--cut-release` makes one of ours.

Ninja's record 3 (`$3800`, pulse onset) and record 9 (`$380A`, triangle onset)
differ only in the release nibble the cut zeroes, so ours writes `$3800` for
both. `paired_keys` joins exact keys first: the original's `$3800` met our
`$3800` -- both records' notes, modal shape triangle -- and `$380A` was left
with no partner, so `onset`, `hold` and `holdnf` read 91% on a file whose every
note opens and lasts as its original's does. `key_split` reads our notes under
the key of the original note each pairs with.
"""
import fidelity as F

NF = 240
LAG = 3
PULSE, TRI = 0x41, 0x11


def _voices(notes, lag=0, key_of=lambda k: k):
    """One voice: `(start, key, wave, held)` per note, our side shifted by
    `lag` frames and keyed by `key_of`."""
    wf, ad, at = [], [], []
    for start, key, wave, held in notes:
        s = start + lag
        wf += [(s, wave), (s + held, 0x00)]
        ad.append((s, key_of(key)))
        at.append(s)
    return [F.Voice(wf_events=wf, adsr_events=ad, attack_frames=at),
            F.Voice(), F.Voice()]


def _cut(key):
    return key & 0xFFF0


# three of record 3 (pulse, held 6) among six of record 9 (triangle, held 10);
# the last note runs to the window's end and `hold` drops it
NOTES = [(10 + 20 * i, 0x3800 if i in (1, 4, 7) else 0x380A,
          PULSE if i in (1, 4, 7) else TRI,
          6 if i in (1, 4, 7) else 10) for i in range(9)]


def _sides():
    return _voices(NOTES), _voices(NOTES, LAG, _cut)


def test_the_collision_is_found_and_each_note_gets_its_originals_key():
    orig, ours = _sides()
    split = F.key_split(orig, ours, NF, LAG)
    assert split is not None
    assert {(0, 10 + 20 * i + LAG): (0x3800 if i in (1, 4, 7) else 0x380A)
            for i in range(9)} == split.ours
    assert split.raw == {0x3800: 0x3800, 0x380A: 0x3800}


def test_onset_reads_each_record_against_its_own_notes():
    """Unsplit, the original's `$3800` (pulse) meets our merged `$3800`
    (modal triangle): 0 of 1. Split, both records agree: 2 of 2."""
    orig, ours = _sides()
    got = F.onset_agreement(orig, ours, NF, LAG)
    assert (got["onset_instruments"], got["onset_matched"]) == (2, 2)
    kinds = {r["adsr"]: r["kind"] for r in F.onset_census(orig, ours, NF,
                                                          lag=LAG)}
    assert kinds == {0x3800: "match", 0x380A: "match"}


def test_hold_and_holdnf_read_each_record_against_its_own_notes():
    orig, ours = _sides()
    got = F.sound_run_agreement(orig, ours, NF, LAG)
    assert (got["sound_run_instruments"], got["sound_run_matched"]) == (2, 2)
    assert F.sound_run_agreement_nofetch(orig, ours, NF,
                                         LAG)["sound_run_agreement_nofetch"] == 1.0
    recs = F.hold_census(orig, ours, NF, lag=LAG)
    assert {r["adsr"]: (r["kind"], r["orig_notes"], r["our_notes"])
            for r in recs} == {0x3800: ("match", 3, 3),
                               0x380A: ("match", 5, 5)}


def test_holdn_counts_the_notes_of_the_key_the_pairing_used_to_drop():
    orig, ours = _sides()
    got = F.hold_note_agreement(orig, ours, NF, lag=LAG)
    assert (got["holdn"], got["holdn_notes"]) == (1.0, 8)


def test_a_note_of_ours_with_no_partner_is_left_out_not_misread():
    orig, ours = _sides()
    ours[0].attack_frames.append(231)               # a retrigger of ours
    ours[0].wf_events += [(231, TRI), (237, 0)]
    ours[0].adsr_events.append((231, 0x3800))
    split = F.key_split(orig, ours, NF, LAG)
    assert split.ours[(0, 231)] is None


def test_a_family_paired_keys_resolves_is_not_touched():
    """Original `$0A09` and `$0A0C` against ours `$0A09` and `$0A00`: the
    masked fallback pairs the leftover, there is nothing to split."""
    notes = [(10 + 20 * i, 0x0A09 if i % 2 else 0x0A0C, TRI, 8)
             for i in range(8)]
    orig = _voices(notes)
    ours = _voices(notes, LAG, lambda k: k if k == 0x0A09 else _cut(k))
    assert F.key_split(orig, ours, NF, LAG) is None


def test_a_single_instrument_is_not_touched():
    notes = [(10 + 20 * i, 0x3800, PULSE, 6) for i in range(8)]
    assert F.key_split(_voices(notes), _voices(notes, LAG, _cut), NF,
                       LAG) is None

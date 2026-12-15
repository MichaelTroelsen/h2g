"""A two-stage counter no played note outlasts never reaches the second stage.

Dragons_Lair_Part_II's record `$A8C9` (`60 00 43 A8 C9 22 28 04`) counts 240
frames (`$C613`), its `+2` is `$43` (pulse + SYNC) and its attack `$41`. 720
calls at -S3 is 45 delays, past `TWO_STAGE_CHAIN_MAX`, so the stage was cut to
one delay and the record fell to `$43` for the rest of the note and `$42`
through the release: 1583 frames of sync on the chip against the original's
104 (`sync` 15.2). No note of it lasts 240 frames (the original holds `$41`
for 85 and then re-fetches), so the stage ends in the attack waveform.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from corpus import CORPUS, needs_corpus
from h2g.goatwriter import _two_stage_entries, longest_note_calls

WAVE, ATTACK = 0x43, 0x41


def _terminal(entries):
    left, _ = entries
    assert left[-1] == 0xFF
    return left[-2]


def test_a_counter_no_note_outlasts_ends_in_the_attack():
    """SABOTAGE TARGET: `outlasts` in `attack._two_stage_entries` forced False."""
    got = _two_stage_entries(WAVE, ATTACK, 240, 3, longest_calls=576)
    assert _terminal(got) == ATTACK
    assert got[0] == [ATTACK, 0x0F, ATTACK, 0xFF]  # same entries, same length


def test_a_note_that_reaches_the_counter_keeps_the_cut():
    for longest in (None, 721, 5000):
        got = _two_stage_entries(WAVE, ATTACK, 240, 3, longest_calls=longest)
        assert _terminal(got) == WAVE, longest


def test_a_counter_a_note_exactly_fills_is_still_never_passed():
    """The note's first frame is the record's own waveform and the counter
    starts after it, so a note of `calls` calls ends inside the stage."""
    assert _terminal(_two_stage_entries(
        WAVE, ATTACK, 240, 3, longest_calls=720)) == ATTACK


def test_a_stage_that_is_spelled_out_is_untouched():
    """Ten frames at -S3 are three delays: exact already, whatever the notes."""
    plain = _two_stage_entries(WAVE, ATTACK, 10, 3)
    assert _two_stage_entries(WAVE, ATTACK, 10, 3, longest_calls=5) == plain
    assert _terminal(plain) == WAVE


def test_a_fixed_attack_pitch_keeps_its_return():
    """The pitch comes back with the second stage, which still has to run."""
    plain = _two_stage_entries(WAVE, ATTACK, 240, 3, attack_note=0x30)
    got = _two_stage_entries(WAVE, ATTACK, 240, 3, attack_note=0x30,
                             longest_calls=576)
    assert got == plain


def test_longest_note_calls_is_the_longest_span_times_the_longest_row():
    spans = {2: {4: 10, 32: 1}, 10: {8: 3}, 11: {}}
    assert longest_note_calls(spans, (7, 6, 18, 8), 6) == {2: 32 * 18,
                                                           10: 8 * 18}
    assert longest_note_calls(spans, (), 6) == {2: 32 * 6, 10: 8 * 6}
    assert longest_note_calls(spans, ((3, 4), 6), 5) == {2: 32 * 6, 10: 8 * 6}
    assert longest_note_calls(None, (7,), 6) is None
    assert longest_note_calls({}, (7,), 6) is None
    assert longest_note_calls(spans, (), 0) is None


PRESETS = Path(__file__).resolve().parents[2] / "presets.json"


@needs_corpus
def test_dragons_lair_ii_record_a8c9_holds_its_attack():
    """The real file: the instrument for record `60 00 43 A8 C9 22 28 04`
    sounds `$43` for its first frame and `$41` from then on."""
    import fidelity as F
    import songview as S
    from h2g.convert import convert

    doc = json.loads(PRESETS.read_text())
    opts = F._preset_opts(doc, "Dragons_Lair_Part_II.sid")
    song = S.parse_sng(convert(str(CORPUS / "Dragons_Lair_Part_II.sid"),
                               log=lambda m: None, **opts))
    wtbl = song.tables["WTBL"]
    found = 0
    for ins in song.instruments:
        if (ins.ad, ins.sr) != (0xA8, 0xC9) or not ins.name.endswith(
                ":22-28-04"):
            continue
        found += 1
        walk = []
        for left, _right in wtbl[ins.wave_ptr - 1:]:
            if left == 0xFF:
                break
            walk.append(left)
        waves = [w for w in walk if w >= 0x10]
        assert waves[0] == WAVE and waves[-1] == ATTACK, [hex(w) for w in walk]
        assert WAVE not in waves[1:], [hex(w) for w in walk]
    assert found

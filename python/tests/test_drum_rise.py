"""A drum record that also rises keeps the rise where the arpeggio overwrites
the sweep (task listen-sub99-kentilla).

Kentilla `$04` (`+7 = $07`: drum `$01` + rise `$02` + arpeggio `$04`, nibble 0,
ADSR `$340B`) is played by voice 1 on 48 notes in 180 s. The player runs the
drum block, the rise block (`INC note,X` once in four working frames) and the
arpeggio block, whose zero-nibble write takes the frequency from the note
index the rise has just raised, so the note climbs a semitone at a time,
`G-6 G#6 A-6 ... E-7`, 9 steps in 38 frames. `_wavetable_entries` took the
drum-only shape for it (the sweep is overwritten, the rise had no slots) and
the climb never sounded: 99,408 units of voice-1 travel against the
original's 1,021,013, `travel` 0.27x on the file.

The climb is emitted as note entries, one `+k` semitone step each, because a
looped `CMD_PORTAUP` glide has the right travel but siddump prints each of its
calls as a `(+ xxxx)` bend where the original's steps are ties (`bend` read
0.96x -> 3.76x on the same file). Figures are historical (v0.5.674 + this
change, -t 180 under presets); the assertions are the mechanism.
"""
import json
import pathlib
import sys

import pytest

from corpus import CORPUS, needs_corpus

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

from h2g.goatwriter import FORMAT_GTS5                          # noqa: E402
from h2g.goatwriter import wavetable                            # noqa: E402
from h2g.goatwriter.wavetable import (_drum_entries,            # noqa: E402
                                      _drum_rise_step_calls)

# Kentilla at -S10: a 12-row note of 33-call rows, outer gate reload 10.
STEPS = _drum_rise_step_calls(10, 10, 12 * 33)


def _entries(rise_calls, budget=118):
    return _drum_entries(0x15, FORMAT_GTS5, [], 10, 12, sustain=0,
                         budget=budget, tick_frames=2, note_rows=12,
                         row_calls=33, gate_skip=10, sweep=False,
                         rise_calls=rise_calls)


def _walk(left, right):
    """{call: right byte} for each note entry the program reaches, calls
    counted from the note's first. A delay entry (1..15) holds for value + 1
    calls and its right side is read on the last; the waveform and note
    entries take one; $FF with right 0 stops."""
    out, call = {}, 0
    for l, r in zip(left, right):
        if l == 0xFF:
            break
        if 0 < l <= 15:
            call += l
        if r != 0x80:
            out[call] = r
        call += 1
    return out


def test_the_steps_follow_the_players_cadence():
    """Working frames 2, 6, 10, ... of 11 calls each (O 10 at -S10)."""
    assert STEPS == [11 * w for w in range(2, 36, 4)]


def test_one_program_reads_as_the_five_patterns_of_the_original():
    """The frame each step is first seen on, for an attack on call 0, 2, 4, 6
    or 8 of its frame, is one of the five step-frame patterns traced on the
    original's 48 notes (-t 180, 10/10/10/9/9 notes; the counts are
    historical). The mode per step reproduced none of them whole but one."""
    original = {(2, 6, 11, 15, 19, 24, 28, 33, 37),
                (2, 6, 11, 15, 20, 24, 28, 33, 37),
                (2, 7, 11, 15, 20, 24, 29, 33, 37),
                (2, 7, 11, 16, 20, 24, 29, 33, 38),
                (3, 7, 11, 16, 20, 25, 29, 33, 38)}
    seen = {tuple((phase + at) // 10 for at in STEPS)
            for phase in range(0, 10, 2)}
    assert seen == original


def test_no_note_length_no_steps():
    assert _drum_rise_step_calls(10, 10, None) is None
    assert _drum_rise_step_calls(10, 10, 0) is None


def test_a_note_too_short_for_the_first_step_has_none():
    assert _drum_rise_step_calls(10, 10, 20) is None


def test_every_step_lands_on_its_call_with_its_semitone():
    left, right = _entries(STEPS)
    pitch, seen = 0, {}
    for call, r in _walk(left, right).items():
        if r != pitch:
            pitch = seen[call] = r
    assert seen == {c: k for k, c in enumerate(STEPS, start=1)}


def test_the_first_step_is_inside_the_noise_tick():
    """The player's rise block runs on the noise frames too; the tick keeps its
    20 calls and the step waits for nothing."""
    left, right = _entries(STEPS)
    base_l, _ = _entries(None)
    off = left.index(0x14)
    assert wavetable._calls_of(left[:off]) == wavetable._calls_of(
        base_l[:base_l.index(0x14)]) > STEPS[0]
    assert 1 in right[:off] and right[off] == 1


def test_the_seam_restores_the_step_after_the_tick(monkeypatch):
    monkeypatch.setattr(wavetable, "_DRUM_RISE_WORKING_FRAMES", False)
    steps = _drum_rise_step_calls(10, 10, 12 * 33)
    assert steps == [f * 10 for f in (2, 7, 11, 15, 20, 24, 29, 33, 37)]
    first = min(c for c, r in _walk(*_entries(steps)).items() if r)
    assert first > steps[0]


def test_the_program_stops_after_the_last_step_and_fits_its_budget():
    left, right = _entries(STEPS)
    assert left[-1] == 0xFF or 0xFF in left
    assert left.index(0xFF) <= 118


def test_a_small_budget_drops_the_late_steps_not_the_early_ones():
    left, right = _entries(STEPS, budget=20)
    got = sorted({r for r in _walk(left, right).values() if r})
    assert got == list(range(1, len(got) + 1)) and 0 < len(got) < len(STEPS)
    assert left.index(0xFF) <= 20


def test_without_rise_calls_the_shape_is_the_flat_drum():
    flat_l, flat_r = _entries(None)
    assert not [r for r in _walk(flat_l, flat_r).values() if r]
    base = _drum_entries(0x15, FORMAT_GTS5, [], 10, 12, sustain=0, budget=118,
                         tick_frames=2, note_rows=12, row_calls=33,
                         gate_skip=10, sweep=False)
    assert (flat_l, flat_r) == base


def _converted(name):
    import fidelity
    from h2g.convert import convert
    doc = json.loads((PYTHON_ROOT.parent / "presets.json").read_text())
    sng = convert(str(CORPUS / f"{name}.sid"), log=lambda m: None,
                  **fidelity._preset_opts(doc, f"{name}.sid"))
    return sng[0] if isinstance(sng, tuple) else sng


def _program(song, ad, sr):
    ins = [i for i in song.instruments
           if (i.ad, i.sr) == (ad, sr) and not i.gatetimer & 0x40]
    assert len(ins) == 1, [(i.number, i.adsr) for i in song.instruments]
    wt = song.tables["WTBL"]
    k = ins[0].wave_ptr - 1
    left, right = [], []
    while wt[k][0] != 0xFF:
        left.append(wt[k][0])
        right.append(wt[k][1])
        k += 1
    return left + [0xFF], right + [0x00]


@needs_corpus
def test_kentilla_record_4_climbs_nine_semitones():
    sys.path.insert(0, str(PYTHON_ROOT))
    import songview
    left, right = _program(songview.parse_sng(_converted("Kentilla")),
                           0x34, 0x0B)
    steps = {c: r for c, r in _walk(left, right).items() if r}
    # the gate-off entry after the noise writes the first step's note again
    assert sorted(set(steps.values())) == list(range(1, 10)), (left, right)
    assert [min(c for c, r in steps.items() if r == k)
            for k in range(1, 10)] == [22 + 44 * k for k in range(9)]


@needs_corpus
def test_the_seam_restores_the_flat_drum(monkeypatch):
    sys.path.insert(0, str(PYTHON_ROOT))
    import songview
    monkeypatch.setattr(wavetable, "_DRUM_RISE", False)
    left, right = _program(songview.parse_sng(_converted("Kentilla")),
                           0x34, 0x0B)
    assert not [r for r in _walk(left, right).values() if r], (left, right)


@needs_corpus
def test_the_record_is_what_the_docstring_says():
    from h2g.detect import detect
    from h2g.sidfile import load_sid
    sid = load_sid(str(CORPUS / "Kentilla.sid"))
    det = detect(sid, lambda m: None)
    assert det.effect_drum and det.effect_rise and det.effect_arp
    assert not det.arp_fixed_up
    rec = bytes(sid.data[det.instr_start + 4 * det.instr_stride:
                         det.instr_start + 5 * det.instr_stride])
    assert (rec[3], rec[4], rec[7]) == (0x34, 0x0B, 0x07), rec

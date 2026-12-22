"""A drum record that also rises, with no arpeggio, keeps the rise after its
sweep (task aud-gap-kentilla).

Kentilla `$05` (`+7 = $03`: drum `$01` + rise `$02`, ADSR `$3709`) is played
by voice 1 on 60 notes in 180 s. Read off the player (`$AE3D`-`$AE99`): the
drum block counts the frequency's high byte down once a frame while it is
non-zero and writes it, then the rise block writes the whole frequency from
the table once in four working frames. So a note reads `03A9 03E0 03E0 02E0
01E0 041B ...`: the note, the first rise step, the high byte falling to zero,
and the second rise step writing the frequency back.

`_drum_entries` swept the record all the way down (38 steps, to `$0028`) and
parked there: the rise was dropped (`rise_calls` was only given where the
arpeggio overwrites the sweep), so the tail the original rings at 60 Hz was a
sub-audible 2 Hz one. Replay-floor hybrid, voice-1 frequency on the 57
wf-$14 drum tails: aud +.0043 of a +.0117 gap. Figures are historical
(v0.5.722 + this change, -t 180 under presets); the assertions are the
mechanism.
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
from h2g.goatwriter.constants import WAVECMD_PORTADOWN          # noqa: E402
from h2g.goatwriter.wavetable import (_drum_entries,            # noqa: E402
                                      _drum_rise_step_calls)

# Kentilla $05 at -S10: min note 21, outer gate reload 10, a 4-row note of
# 33-call rows, so three rise steps fit (working frames 2 6 10).
STEPS = _drum_rise_step_calls(10, 10, 4 * 33)


def _entries(rise_calls, budget=82):
    return _drum_entries(0x15, FORMAT_GTS5, [(0x00, 0x17)], 10, 21, sustain=0,
                         budget=budget, tick_frames=2, note_rows=4,
                         row_calls=33, gate_skip=10, sweep=True,
                         rise_calls=rise_calls)


def _walk(left, right):
    """[(call, kind, right)] for each entry the program reaches, calls counted
    from the note's first; kind is 'note' (right 1.., where it first sounds)
    or 'sweep'. A delay's right side is read on its last call."""
    out, call = [], 0
    for l, r in zip(left, right):
        if l == 0xFF:
            break
        if 0 < l <= 15:
            call += l
        if l == WAVECMD_PORTADOWN:
            out.append((call, "sweep", r))
        elif 0 < r < 0x80 and ("note", r) not in [x[1:] for x in out]:
            out.append((call, "note", r))
        call += 1
    return out


def test_the_steps_are_the_cadence_of_the_arpeggio_records():
    assert STEPS == [22, 66, 110]


def test_first_step_goes_in_before_the_sweep_and_on_its_call():
    left, right = _entries(STEPS)
    walk = _walk(left, right)
    first = walk[0]
    assert first == (STEPS[0], "note", 1)
    assert all(kind == "sweep" for _, kind, _ in walk[1:-2])


def test_the_sweep_stops_where_the_second_step_lands():
    left, right = _entries(STEPS)
    walk = _walk(left, right)
    notes = {r: c for c, k, r in walk if k == "note"}
    sweeps = [c for c, k, _ in walk if k == "sweep"]
    assert notes[2] == STEPS[1] and notes[3] == STEPS[2]
    assert max(sweeps) < notes[2] and sweeps == list(range(sweeps[0],
                                                           sweeps[-1] + 1))


def test_the_sweep_starts_where_the_flat_record_starts_it():
    flat_l, flat_r = _entries(None)
    left, right = _entries(STEPS)
    flat = [c for c, k, _ in _walk(flat_l, flat_r) if k == "sweep"]
    got = [c for c, k, _ in _walk(left, right) if k == "sweep"]
    assert flat[0] == got[0]


def test_the_program_fits_its_budget_and_a_small_one_keeps_the_first_step():
    for budget in (82, 20, 12):
        left, right = _entries(STEPS, budget=budget)
        assert 0xFF in left and left.index(0xFF) <= max(budget, 5)
    got = [r for _, k, r in _walk(*_entries(STEPS, budget=20)) if k == "note"]
    assert got[:1] == [1]


def test_without_rise_calls_the_shape_is_the_flat_sweep():
    left, right = _entries(None)
    assert not [1 for _, k, _ in _walk(left, right) if k == "note"]
    assert len([1 for _, k, _ in _walk(left, right) if k == "sweep"]) > 20


def test_a_sustaining_record_keeps_dropping_the_rise():
    """`sustain` is the existing rule that a held tone is not swept; the rise
    branch stays the arpeggio records' (`sweep` False)."""
    base = _drum_entries(0x15, FORMAT_GTS5, [(0x00, 0x17)], 10, 21, sustain=15,
                         budget=82, tick_frames=2, note_rows=4, row_calls=33,
                         gate_skip=10, sweep=True)
    rise = _drum_entries(0x15, FORMAT_GTS5, [(0x00, 0x17)], 10, 21, sustain=15,
                         budget=82, tick_frames=2, note_rows=4, row_calls=33,
                         gate_skip=10, sweep=True, rise_calls=STEPS)
    assert base == rise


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
def test_kentilla_record_5_climbs_three_semitones_after_a_short_sweep():
    sys.path.insert(0, str(PYTHON_ROOT))
    import songview
    left, right = _program(songview.parse_sng(_converted("Kentilla")),
                           0x37, 0x09)
    walk = _walk(left, right)
    assert [r for _, k, r in walk if k == "note"] == [1, 2, 3], (left, right)
    sweeps = [c for c, k, _ in walk if k == "sweep"]
    second = [c for c, k, r in walk if k == "note" and r == 2][0]
    assert 20 <= len(sweeps) <= 38 and max(sweeps) < second


@needs_corpus
def test_the_seam_restores_the_sweep_that_runs_to_the_floor(monkeypatch):
    sys.path.insert(0, str(PYTHON_ROOT))
    import songview
    monkeypatch.setattr(wavetable, "_DRUM_SWEEP_RISE", False)
    left, right = _program(songview.parse_sng(_converted("Kentilla")),
                           0x37, 0x09)
    walk = _walk(left, right)
    assert not [1 for _, k, _ in walk if k == "note"], (left, right)
    assert len([1 for _, k, _ in walk if k == "sweep"]) >= 38


@needs_corpus
def test_the_record_is_what_the_docstring_says():
    from h2g.detect import detect
    from h2g.sidfile import load_sid
    sid = load_sid(str(CORPUS / "Kentilla.sid"))
    det = detect(sid, lambda m: None)
    assert det.effect_drum and det.effect_rise
    rec = [bytes(sid.data[det.instr_start + n * det.instr_stride:
                          det.instr_start + (n + 1) * det.instr_stride])
           for n in range(12)]
    five = [r for r in rec if (r[3], r[4]) == (0x37, 0x09)]
    assert five and all(r[7] == 0x03 for r in five), five

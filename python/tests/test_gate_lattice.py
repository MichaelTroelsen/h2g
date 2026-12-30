"""The wavetable's steps on the outer gate's passing calls
(`--arp-gate-lattice`, h2g.goatwriter.gate_lattice): Thrust, whose entered gate
skips one frame in ten at -S3, so that a passing call is 10/3 of our calls."""
import json
import pathlib
import sys
import tempfile
from types import SimpleNamespace

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fidelity  # noqa: E402
from corpus import CORPUS as SIDS, needs_corpus  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import drum_tick_fall as tf  # noqa: E402
from h2g.goatwriter import gate_lattice as gl  # noqa: E402
from h2g.goatwriter.constants import (GT_WAVE_JUMP,  # noqa: E402
                                      GT_WAVE_LAST_DELAY)
from h2g.goatwriter.arpeggio import ticked_nibble_arp_entries  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402
from h2g.vibrato_phase import _entry_clock, entry_grid  # noqa: E402

NAME = "Thrust.sid"
KEYS = dict(arp_gate_lattice=True, drum_note_fall=True, drum_long=False,
            vibrato_exact_speed=True)
SECONDS = 180
LAG = 3                         # our render's frames behind the original


def _grid(name=NAME, multiplier=3):
    return entry_grid(_entry_clock(load_sid(str(SIDS / name)), 0), multiplier)


def _calls(rows):
    return sum(left + 1 if left <= GT_WAVE_LAST_DELAY else 1
               for left, _right in rows if left != GT_WAVE_JUMP)


# --- the grid -----------------------------------------------------------------

@needs_corpus
def test_the_halves_are_counted_from_the_fetch():
    grid = _grid()
    assert [grid.at(n) for n in range(9)] == [0, 3, 6, 10, 13, 16, 20, 23, 26]
    # One pass a half: `6 10 13 16 20`, the long half where the gate skips.
    first, halves = gl.arp_halves(grid, 1, 1)
    assert (first, halves) == (3, (4, 3, 3, 4, 3, 3))
    # Two passes a half, the first run of one.
    assert gl.arp_halves(grid, 1, 2) == (3, (7, 7, 6, 7, 7, 6))


@needs_corpus
def test_the_noise_tick_ends_on_a_passing_call():
    grid = _grid()
    assert [gl.tick_on_grid(grid, 3, n) for n in (1, 2, 3)] == [0, 1, 1]
    assert gl.tick_on_grid(None, 3, 2) == 0


@needs_corpus
def test_the_grid_wants_the_option_and_rows_of_whole_calls():
    sid = load_sid(str(SIDS / NAME))
    on = SimpleNamespace(arp_gate_lattice=True)
    assert gl.pass_grid(sid, on, 3, 10) is not None
    assert gl.pass_grid(sid, on, 3, 9) is None
    assert gl.pass_grid(sid, SimpleNamespace(arp_gate_lattice=False), 3,
                        10) is None


def test_the_ticks_second_frame_shuts_the_gate():
    # Bump_Set_Spike's $090A holds one half through the tick's seven calls:
    # the first frame's three keep the gate, the rest is the player's `$80`.
    args = ([0x41, 1], [0x00, 0x80], 7, 0x81, 0x40, 0x74, (7, 7), True, 10, 1,
            99)
    left, right = ticked_nibble_arp_entries(*args, multiplier=3, split=True)
    assert left[2:7] == [0x81, 1, 0x80, 2, 0x40]
    assert right[2:7] == [0x74, 0x80, 0x80, 0x80, 0x80]
    whole = ticked_nibble_arp_entries(*args, multiplier=3)[0]
    assert whole[2:5] == [0x81, 5, 0x40]


# --- the table ----------------------------------------------------------------

def test_a_loop_begun_elsewhere_is_one_loop():
    loop = [(2, 0x00), (3, 0x74), (4, 0x00), (5, 0x74)]
    turned = loop[2:] + loop[:2]
    table = loop + [(GT_WAVE_JUMP, 1)] + turned + [(GT_WAVE_JUMP, 6)]
    rows, to = gl.share_loops(table, [6])
    assert to == {6: 3} and rows[5] == (GT_WAVE_JUMP, 3)
    assert gl._laid(loop + [(GT_WAVE_JUMP, 1)], [(0x41, 0x00)] + turned,
                    1) == [(0x41, 0x00), (GT_WAVE_JUMP, 3)]


@needs_corpus
def test_the_fall_a_pointer_starts_steps_on_the_ticks():
    grid = _grid()
    rows = tf.tick_fall_loop(grid.at, 3, grid.period, 0x40, 1)
    # The pointer's first row runs one call before the row's first tick.
    assert rows[0] == (0, 0x80) and rows[1] == (0x40, 0x80)
    assert rows[-1] == (GT_WAVE_JUMP, 3)
    assert _calls(rows[2:-1]) == grid.at(3 + grid.period) - grid.at(3)
    assert tf.tick_fall_loop(grid.at, 3, grid.period, 0x40)[0] == (0x40, 0x80)


# --- the song -----------------------------------------------------------------

def _song(name, **opts):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    return bytes(convert(str(SIDS / name), log=lambda _m: None, **dict(
        fidelity._preset_opts(doc, name), **opts)))


def _freqs(path, calls=1):
    got = fidelity.run_siddump(path, SECONDS + 1, 0, fidelity.SIDDUMP,
                               calls=calls)
    return [fidelity.register_timeline(got[v].freq_events, SECONDS * 50)
            for v in range(3)]


def _ours(blob):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    m = fidelity._preset_multiplier(doc, NAME)
    song, _ = fidelity.legalise_restarts(blob)
    with tempfile.TemporaryDirectory() as tmp:
        packed = fidelity.pack_sid(song, pathlib.Path(tmp), fidelity.GT2RELOC,
                                   m, original=SIDS / NAME)
        assert packed is not None
        return _freqs(packed, m)


def _unmatched(a, b):
    """The pitch changes of `a` with none of `b` within a frame."""
    moves = {f for f in range(1, len(b)) if b[f] != b[f - 1]}
    return sum(1 for f in range(20, len(a) - 20) if a[f] != a[f - 1]
               and not {f - 1, f, f + 1} & moves)


@needs_corpus
@pytest.mark.skipif(not (pathlib.Path(fidelity.SIDDUMP).exists()
                         and pathlib.Path(fidelity.GT2RELOC).exists()),
                    reason="needs siddump-rt and gt2reloc")
def test_thrust_changes_pitch_where_the_original_does():
    orig = _freqs(SIDS / NAME)
    found = {}
    for keyed in (False, True):
        opts = KEYS if keyed else dict(arp_gate_lattice=False,
                                       drum_note_fall=False, drum_long=True,
                                       vibrato_exact_speed=False)
        ours = [v[LAG:] for v in _ours(_song(NAME, **opts))]
        found[keyed] = (
            sum(_unmatched(o[:len(u)], u) for o, u in zip(orig, ours)),
            sum(_unmatched(u, o[:len(u)]) for o, u in zip(orig, ours)))
    missed, extra = zip(found[False], found[True])
    assert missed[1] * 2 < missed[0] and extra[1] * 2 < extra[0], found


@needs_corpus
def test_a_song_off_the_grid_keeps_its_bytes():
    name = "Commando.sid"
    assert _song(name, arp_gate_lattice=True) == _song(name)

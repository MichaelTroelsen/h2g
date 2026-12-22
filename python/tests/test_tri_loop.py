"""The global triangle's plateaus, and the fall past $7F steps.

Battle_of_Britain's ours-only pitch changes sat on the two frames in eight
where the player's folded counter (`$8157 AND #7 / CMP #4 / BCC / EOR #7`)
reads the phase it read the frame before: the pitch holds there and
Goattracker's vibrato moves it. `goatwriter.tri_loop` plays the triangle as a
looping wavetable program instead. The second half is `note_rise`: a store of
more than $7F high-byte steps is the opposite portamento by what is left of
the 16-bit circle.
"""
import collections
import json
import pathlib
import re
import sys

import pytest

from corpus import CORPUS, needs_corpus
from test_note_rise import needs_gt2reloc, needs_siddump

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "python"))

import fidelity                                              # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import note_rise as R                    # noqa: E402
from h2g.goatwriter import tri_loop as T                     # noqa: E402

BOB = "Battle_of_Britain.sid"
SECONDS = 60


def test_the_loop_stands_where_the_folded_counter_does():
    # Frame `c` of the counter ends on the loop's call `2c + 1`.
    assert [T.folded(c) for c in range(8)] == [0, 1, 2, 3, 3, 2, 1, 0]
    for c in range(8):
        assert T.loop_offset(T.FRAME_CALLS * c + 1) == T.folded(c), c
    moves = [T.loop_offset(2 * c + 1) != T.loop_offset(2 * c - 1)
             for c in range(8)]
    assert moves == [False, True, True, True, False, True, True, True]


@pytest.mark.parametrize("u0", range(T.LOOP_CALLS))
@pytest.mark.parametrize("cur", range(4))
def test_an_entry_is_on_the_loop_from_its_join_on(u0, cur):
    prefix, join = T.entry_program(u0, cur, False)
    at = cur
    for step in prefix:
        assert abs(step) <= 2
        at += step
    assert join == (u0 + len(prefix)) % T.LOOP_CALLS
    assert at == T.loop_offset(join - 1)
    assert join in T.LOOP_STARTS


def test_compact_keeps_what_every_pointer_plays():
    J = T.GT_WAVE_JUMP
    rows = [(0x41, 0), (J, 0),              # 1: stop
            (0x21, 0), (0x21, 12), (J, 3),  # 3: loop of two
            (0x11, 0), (J, 0),              # 6: nobody
            (0x21, 0), (0x21, 12), (J, 8),  # 8: the same loop
            (0x41, 0), (J, 0)]              # 11: the same stop
    out, at = T.compact(rows, [1, 3, 8, 11])
    assert at[3] == at[8] and at[1] == at[11] and at[1] != at[3]
    assert len(out) == 5

    def play(table, row, n=9):
        said = []
        while row and len(said) < n:
            left, right = table[row - 1]
            if left == J:
                row = right
            else:
                said.append((left, right))
                row += 1
        return said
    for r in (1, 3, 8, 11):
        assert play(rows, r) == play(out, at[r])


def test_a_song_on_another_grid_is_left_byte_for_byte():
    # Commando is the dialect at one call a frame, and the fixture.
    sid = ROOT / "Commando.sid"
    said = lambda *_a: None                                  # noqa: E731
    assert (convert(str(sid), log=said, triangle_loop=True)
            == (ROOT / "Commando.sng").read_bytes())
    assert (convert(str(sid), log=said, fmt="gts5", triangle_loop=True)
            == convert(str(sid), log=said, fmt="gts5"))


def _bob(loop: bool):
    doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
    said = []
    opts = dict(fidelity._preset_opts(doc, BOB), triangle_loop=loop)
    return convert(str(CORPUS / BOB), log=said.append, **opts), said


def _slides_by_counter(tmp_path, blob):
    """({counter & 7: our pitch changes on frames the original holds}, our
    slides, the original's), over the three voices."""
    original = CORPUS / BOB
    packed = fidelity.pack_sid(blob, tmp_path, multiplier=2,
                               original=original)
    assert packed is not None
    a = fidelity.run_siddump(original, SECONDS, 0, fidelity.SIDDUMP, calls=1)
    b = fidelity.run_siddump(packed, SECONDS, 0, fidelity.SIDDUMP, calls=2)
    lag = min(b[0].attack_frames) - min(a[0].attack_frames)
    extra, ours, theirs = collections.Counter(), 0, 0
    for va, vb in zip(a, b):
        held = {f for f, _d in va.bend_events}
        moved = {f - lag for f, _d in vb.bend_events}
        ours, theirs = ours + len(moved), theirs + len(held)
        extra.update(f & 7 for f in moved - held)
    return extra, ours, theirs


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_battle_of_britain_holds_its_pitch_on_the_plateau_frames(tmp_path):
    (tmp_path / "on").mkdir()
    (tmp_path / "off").mkdir()
    blob, said = _bob(True)
    on, ours, theirs = _slides_by_counter(tmp_path / "on", blob)
    off, without, _ = _slides_by_counter(tmp_path / "off", _bob(False)[0])
    top = {c for c, _n in off.most_common(2)}
    # The two frames of the period nearly all of the excess was on.
    assert sum(off[c] for c in top) > 0.7 * sum(off.values())
    assert sum(on[c] for c in top) < 0.2 * sum(off[c] for c in top)
    assert abs(ours - theirs) < 0.25 * abs(without - theirs)
    assert any(str(x).startswith("Triangle loop") for x in said)


def test_a_fall_past_7f_steps_goes_the_other_way_round():
    assert [R._wrapped(k) for k in (1, 0x7F, 0x80, 0x81, 0x9C)] == [
        1, 0x7F, 0x7F, -0x7F, -0x64]
    for k in range(0x81, 0x100):
        assert (-0x100 * k) % 0x10000 == (-0x100 * R._wrapped(k)) % 0x10000
    down, up = R.WAVECMD_PORTADOWN, R.WAVECMD_PORTAUP
    near = R.program_entries(1, 2, down, 9, 1)
    far = R.program_entries(1, 2, down, -9, 1)
    assert (down, 9) in near and (up, 9) in far
    assert [e for e in near if e != (down, 9)] == [
        e for e in far if e != (up, 9)]


@needs_corpus
def test_battle_of_britains_fall_runs_to_its_note_end(monkeypatch):
    # Voice 0 frames 960-1279: `$9C40` falls a step every second frame for
    # 156 steps. Capped at $7F, the last stores were left to the vibrato.
    def values(said):
        return [int(re.search(r"of (\d+) store value", str(x)).group(1))
                for x in said if str(x).startswith("Note rise")][-1]
    assert values(_bob(True)[1]) > R.NOTE_RISE_MAX_STEP + 1
    monkeypatch.setattr(R, "NOTE_RISE_WRAP", False)
    assert values(_bob(True)[1]) <= R.NOTE_RISE_MAX_STEP

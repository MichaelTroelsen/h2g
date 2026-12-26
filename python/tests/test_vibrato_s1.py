"""The duration-gated classic vibrato at one call a frame (h2g.vibrato_s1):
Sanxion's triangle, one wavetable row a frame, in the original's phase.

What is pinned, with where it was read (C:/t/sanxion-duration-gated-vibrato-at-
one-call-a-frame, v0.5.749, historical):

* a program played a row a call (gplay.c's loop) shows the model's offset on
  every frame it is not catching up behind a waveform row, and the loop's
  period is `2 * bound` frames;
* the counter's record changes at a FETCH: a row that only names one leaves the
  bound alone (`RECORD_AT_FETCH`). Without it voice 0 turned at the wrong bound
  from frame 10792 to the end of the lap;
* Sanxion's converted bytes: phased notes and ties, within every table limit.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g import vibrato_s1 as s1                             # noqa: E402
from h2g.goatwriter.constants import (CMD_SETWAVEPTR, CMD_TONEPORTA,  # noqa: E402
                                      GT_MAX_TABLELEN)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SANXION = CORPUS / "Sanxion.sid"
JUMP = s1.GT_WAVE_JUMP


def _triangle(bound, start, n):
    """`n` frames of offsets, frame 0 on the note, then the triangle from
    position `start` (0 is the note going up)."""
    wave = (list(range(0, bound // 2 + 1)))
    cycle, pos, up = [], 0, True
    for _ in range(2 * bound):
        cycle.append(pos)
        pos += 1 if up else -1
        if pos == bound - bound // 2 or pos == -(bound // 2):
            up = not up
    assert wave[0] == 0
    return [0] + [cycle[(start + i) % (2 * bound)] for i in range(n - 1)]


def _play(rows, bound, shift, frames):
    """The pitch in depths on each frame: a row a call, the jump free."""
    loop = s1.loop_rows(bound, shift)
    table, at, cur, out = list(rows), 0, 0, []
    for _ in range(frames):
        left, right = table[at]
        if left == JUMP:
            table, at = loop, right[1]
            left, right = table[at]
        if left in (s1.WAVECMD_PORTAUP, s1.WAVECMD_PORTADOWN):
            speed, by = right
            depth = 0 if not speed else 1 << (shift - by)
            cur += depth if left == s1.WAVECMD_PORTAUP else -depth
        elif left <= s1._PLAIN_WAVE_LAST:
            cur = right
        out.append(cur)
        at += 1
        if table is loop and at == len(loop):
            at = 0
    return out


@pytest.mark.parametrize("bound,shift", [(2, 2), (3, 2), (4, 2), (6, 3)])
def test_every_phase_reaches_the_triangle_and_stays_on_it(bound, shift):
    for start in range(2 * bound):
        offs = _triangle(bound, start, 8 * bound)
        for events in ({0: (0x41, 0)}, {0: (0x43, 0), 1: (0x41, 0)}):
            rows = s1.program_rows(events, offs, bound, shift)
            assert rows is not None and rows[-1][0] == JUMP
            got = _play(rows, bound, shift, len(offs))
            # On the triangle from the program's last row on.
            assert got[len(rows) - 1:] == offs[len(rows) - 1:], (start, events)


def test_a_program_that_opens_on_no_note_is_refused():
    assert s1.program_rows({0: (0x41, 0x0C)}, [0] * 40, 2, 2) is None
    assert s1.program_rows({1: (0x41, 0)}, [0] * 40, 2, 2) is None


def test_programs_share_a_loop_and_a_tail():
    table = s1._Rows([(0x41, 0)], [])
    a = table.add([(0x41, 0), (JUMP, ("L", 1))], (2, 2))
    size = len(table.wtbl)
    assert table.wtbl[a - 1:] == [(0x41, 0), (JUMP, table.loops[2, 2] + 1)]
    assert table.add([(0x41, 0), (JUMP, ("L", 1))], (2, 2)) == a
    assert len(table.wtbl) == size                      # held, nothing laid
    b = table.add([(0x43, 0), (0x41, 0), (JUMP, ("L", 1))], (2, 2))
    assert table.wtbl[b - 1:] == [(0x43, 0), (JUMP, a)]


def _convert(**extra):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Sanxion.sid")
    opts.update(extra)
    lines = []
    out = convert_module.convert(str(SANXION), log=lines.append, **opts)
    return out, [ln for ln in lines if ln.startswith("Phased vibrato")]


@pytest.fixture(scope="module")
def keyed():
    return _convert(vibrato_phase=True)


@needs_corpus
def test_sanxion_is_phased_at_one_call_a_frame(keyed):
    out, lines = keyed
    assert len(lines) == 1 and "at one call a frame" in lines[0], lines
    taken, total = (int(w) for w in lines[0].split(":")[1].split()[:3:2])
    assert (taken, total) == (309, 317)
    instr_at, tables_at, patt_at, pats = s1._layout(out)
    assert out[tables_at] <= GT_MAX_TABLELEN
    assert len(pats) <= s1.MAX_PATTERNS
    clones = [i + 1 for i in range(out[instr_at])
              if out[instr_at + 1 + i * s1._RECORD_LEN + s1._FIRSTWAVE_AT] == 0
              and out[instr_at + 1 + i * s1._RECORD_LEN + s1._GATETIMER_AT]
              & s1._LEGATO]
    rows = [out[a + r * 4:a + r * 4 + 4] for a, n in pats for r in range(n)]
    legato = [r for r in rows if r[1] in clones and r[2] == CMD_SETWAVEPTR]
    assert legato
    # A legato clone starts notes; none of its rows is a toneporta tie.
    assert not [r for r in rows if r[1] in clones and r[2] == CMD_TONEPORTA
                and vp.GT_FIRST_NOTE <= r[0] <= vp.GT_LAST_NOTE]


@needs_corpus
def test_without_the_verified_set_sanxion_keeps_its_bytes(keyed, monkeypatch):
    """The negative control: `phase_classic_vibrato` as it was, under three
    calls a frame a refusal."""
    monkeypatch.setattr(vp, "EARLY_ONE_CALL_VERIFIED", frozenset())
    out, lines = _convert(vibrato_phase=True)
    assert lines == [] and out != keyed[0]
    assert out == _convert(vibrato_phase=False)[0]


@needs_corpus
def test_a_named_record_waits_for_the_fetch(monkeypatch):
    seen = []
    real = s1.phase_one_call
    monkeypatch.setattr(s1, "phase_one_call",
                        lambda *a: seen.append(a[:3]) or real(*a))
    _convert(vibrato_phase=True)
    blob, sid, det = seen[0]

    def model():
        return {n["place"]: n["offsets"] for n in vp.note_phases(
            blob, sid, det, slides=True, ties=True)}
    on = model()
    monkeypatch.setattr(vp, "RECORD_AT_FETCH", False)
    off = model()
    assert len(on) == len(off) == 317
    assert sum(on[p] != off[p] for p in on) > 0

"""`vibrato_phase` on Thrust: the clock behind its two play flags
(`vibrato_phase._ENTRY_PLAY_FLAGS`), the wavetable said in fewer rows
(`fit_programs`) and the stair on Goattracker's `$F4`
(`goatwriter.held_stair`).

`READ_PLAY_FLAGS = False` restores the pass that returned the song unchanged.
"""
import json
import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, THRUST_BUDGETS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.goatwriter import held_stair as hs                  # noqa: E402
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SID = CORPUS / "Thrust.sid"
M = 3                           # its shipped multiplier
SECONDS = 60
THRUST_TICKS = (0, 3, 6)        # calls of a row's ticks, ten calls a row

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")
needs_gt2reloc = pytest.mark.skipif(
    not pathlib.Path(fidelity.GT2RELOC).exists(), reason="no gt2reloc")


def _convert(on, log=lambda m: None, **over):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Thrust.sid")
    opts["vibrato_phase"] = on
    opts.update(over)
    return convert_module.convert(str(SID), log=log, **opts)


def _seam(monkeypatch, **over):
    caught = []

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det))
        return blob

    with monkeypatch.context() as patch:
        patch.setattr(convert_module, "phase_classic_vibrato", spy)
        _convert(True, **over)
    return caught[0]


def _dump(path, *args):
    return subprocess.run([str(fidelity.SIDDUMP), str(path), *args],
                          capture_output=True, text=True, check=True).stdout


def at(tick):
    return tick // 3 * 10 + THRUST_TICKS[tick % 3]


# --- the clock ----------------------------------------------------------------

@needs_corpus
def test_the_flags_are_read_and_the_switch_turns_them_off(monkeypatch):
    sid = load_sid(str(SID))
    clock = vp._entry_clock(sid, 0)
    # `$0CD9`, `$0CD7`, `$0CD8` + 1 and the gate's `LDA #$09`.
    assert clock == vp.EntryClock(2, 2, 3, 9, flags=True)
    monkeypatch.setattr(vp, "READ_PLAY_FLAGS", False)
    assert vp._entry_clock(sid, 0) is None


@needs_corpus
def test_flags_that_say_stop_are_not_a_clock():
    import dataclasses
    sid = load_sid(str(SID))
    for cell, value in ((0x0820, 0), (0x0821, 1)):
        data = bytearray(sid.data)
        data[sid.to_offset(cell)] = value
        assert vp._entry_clock(dataclasses.replace(sid, data=bytes(data)),
                               0) is None


@needs_corpus
@needs_siddump
def test_the_model_steps_the_players_own_counter(monkeypatch):
    blob, sid, det = _seam(monkeypatch)
    clock = vp._entry_clock(sid, 0)
    trace = {}
    assert vp.note_phases(blob, sid, det, trace=trace)
    counter, direction = vp._counter_cells(sid, det)
    cells = ",".join("%04x" % (c + v) for c in (counter, direction)
                     for v in range(3))
    rows = [[int(x, 16) for x in p[-2].split()]
            for p in (line.split("|") for line in
                      _dump(SID, "-a0", f"-t{SECONDS}", "-v1",
                            "-w" + cells).splitlines())
            if len(p) > 7 and p[1].strip().isdigit()]
    seen = 0
    for v in range(3):
        for tick, state in trace["after"][v].items():
            frame = clock.frame(tick)
            if frame < len(rows):
                assert (rows[frame][v], rows[frame][3 + v]) == tuple(state)
                seen += 1
    assert seen > 7500


# --- the room -----------------------------------------------------------------

def _plays(rows, back, calls):
    """Per call (waveform, note, wrote a note), gplay.c's wavetable loop."""
    out, wave, note, i, waited = [], None, None, 0, 0
    for _ in range(calls):
        wrote = False
        if i is not None and i == len(rows):
            i = back
        if i is not None:
            left, right = rows[i]
            if left <= 0x0F and waited < left:
                waited += 1
            else:
                waited = 0
                if left >= 0xF0:
                    note = (note, left, right)
                    wrote = True
                else:
                    wave = left if left > 0x0F else wave
                    if right != 0x80:
                        note, wrote = right, True
                i += 1
        out.append((wave, note, wrote))
    return out


ARP = [(0x41, 0), (1, 0x80), (0x41, 0), (1, 0x80), (0x41, 0x7B), (1, 0x80),
       (0x41, 0), (1, 0x80), (0x41, 0x7B), (2, 0x80), (0x41, 0), (1, 0x80),
       (0x41, 0x7B), (1, 0x80), (0x41, 0), (2, 0x80)]


@pytest.mark.parametrize("rows, back, calls, quiet, most", [
    (ARP, 4, None, vp._LONG, 8),                    # the loop's rows halved
    (ARP, 4, 20, vp._LONG, 6),                      # no note goes round
    (ARP, 4, None, 10, 16),                         # a pattern moves the pitch
    ([(0x15, 0), (1, 0), (0x15, 0x71), (1, 0x80)], 0, None, 10, 4),
    ([(0x15, 0), (1, 0), (0x15, 0x71), (1, 0x80)], 0, None, vp._LONG, 4),
    ([(0x81, 0), (1, 0x80), (0x81, 0), (4, 0x80), (0x80, 0)], None, 40,
     vp._LONG, 3)])
def test_a_program_plays_the_same_in_fewer_rows(rows, back, calls, quiet, most):
    out, back2 = hs.fit_program(rows, back, calls, quiet)
    assert len(out) <= most
    span = calls or 200
    was, now = _plays(rows, back, span), _plays(out, back2, span)
    assert [x[:2] for x in was] == [x[:2] for x in now]
    # Once a pattern command has moved the pitch, a note said again counts.
    assert [t for t, x in enumerate(was) if x[2] and t >= quiet] == [
        t for t, x in enumerate(now) if x[2] and t >= quiet]


def test_a_run_is_ended_by_the_pattern_row_it_ends_in():
    rows = [(0x40, 0x80)] * 4 + [(0xF2, 7)] * 41
    assert hs.split_run(rows, 10) == ([(0x40, 0x80), (2, 0x80)], 4, 5,
                                      (0xF2, 7))
    assert hs.split_run([(0x40, 0x80), (0xF2, 7), (0xF2, 7)], 10) is None


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_the_fitted_song_writes_the_same_registers(monkeypatch, tmp_path):
    blob, sid, det = _seam(monkeypatch, **THRUST_BUDGETS)
    shared = vp.share_programs(blob, getattr(det, "drums_own", False))
    fitted = vp.fit_programs(shared, 10)
    assert vp.wave_rows(shared) > 240 and vp.wave_rows(fitted) < 145
    dumps = []
    for tag, song in (("was", blob), ("now", fitted)):
        wd = tmp_path / tag
        wd.mkdir()
        packed = fidelity.pack_sid(song, wd, multiplier=M, original=SID)
        dumps.append(_dump(packed, "-a0", f"-t{SECONDS * M}", "-m1", "-v1"))
    assert dumps[0].count("\n") > 50 * M * SECONDS
    assert dumps[0] == dumps[1]


# --- the stair ----------------------------------------------------------------

def _swing(rows, loop, entry, shift, compare, calls):
    """The offset in depths after each call; a note row is its semitones."""
    table = [(r if r[0] != hs.GT_WAVE_JUMP else (r[0], ("loop", 1)))
             for r in loop]
    where, i, waited, vt, pos, out = rows, 0, 0, 0, 0, []
    while len(out) < calls:
        if where is rows and i == len(rows):
            where, i = table, entry
        left, right = where[i]
        if left == hs.GT_WAVE_JUMP:
            i = 1
            continue
        if left <= 0x0F and waited < left:
            waited += 1
            out.append(pos)
            continue
        waited = 0
        if left in (hs.SYM_NULL, hs.SYM_TURN, hs.SYM_STEP):
            vt = hs.null_state(vt, 0 if left == hs.SYM_TURN else compare)
            if left == hs.SYM_STEP:
                pos += -1 if vt & 1 else 1
        elif left in (hs.SYM_UP, hs.SYM_DOWN):
            pos += right if left == hs.SYM_UP else -right
        elif right != 0x80:
            vt, pos = 0, 0 if right == 0 else (right - 0x80) << shift
        i += 1
        out.append(pos)
    return out


@pytest.mark.parametrize("bound, shift",
                         [(2, 0), (2, 1), (4, 2), (6, 0), (6, 3)])
def test_every_phase_is_the_triangle_on_every_tick(bound, shift):
    ticks = 6 * bound
    loop = hs.held_loop(at, 3, 1)
    assert len(loop) == 8
    cycle = [1] * bound + [-1] * bound
    for turn in range(2 * bound):
        pos = sum(cycle[:turn]) - bound // 2
        offsets = {1: pos}
        for j in range(2, ticks + 2):
            pos += cycle[(turn + j - 2) % len(cycle)]
            offsets[j] = pos
        rows, entry = hs.held_program({0: (0x41, 0)}, bound, shift, offsets,
                                      at, 3)
        got = _swing(rows, loop, entry, shift, bound - 2, at(ticks + 1))
        for j in range(1, ticks + 1):
            assert got[at(j + 1) - 1] == offsets[j], (turn, j)
            if abs(offsets[j]) < 2 or j > 1:
                assert got[at(j)] == offsets[j], (turn, j)


@needs_corpus
def test_the_song_is_phased_and_the_switch_restores_it(monkeypatch):
    lines = []
    song = _convert(True, lines.append)
    said = [x for x in lines if "started in the original's phase" in str(x)]
    assert said and int(said[0].split(": ")[1].split()[0]) > 100
    assert vp.wave_rows(song) <= 255
    monkeypatch.setattr(vp, "READ_PLAY_FLAGS", False)
    assert _convert(True) == _convert(False) != song


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_the_opening_chord_moves_with_the_original(tmp_path):
    """The held chord of frames 3 to 428, three voices each in a phase of its
    own over three rests: ours steps with the original on every frame, the
    swing a sixteenth deeper (the semitone above the note for the one below)."""
    packed = fidelity.pack_sid(_convert(True), tmp_path, multiplier=M,
                               original=SID)

    def pitches(path, *args):
        now, out = [0, 0, 0], []
        for line in _dump(path, "-a0", "-t10", "-v1", *args).splitlines():
            p = line.split("|")
            if len(p) > 6 and p[1].strip().isdigit():
                for v in range(3):
                    if p[2 + v][1:5].strip("."):
                        now[v] = int(p[2 + v][1:5], 16)
                out.append(tuple(now))
        return out

    theirs, ours = pitches(SID), pitches(packed, f"-m{M}")
    lag = next(f for f, x in enumerate(ours) if x[0]) - 3
    note = theirs[3][0]
    assert note == 0x3A8C
    for f in range(4, 428):
        for v in range(3):
            a, b = theirs[f][v] - note, ours[f + lag][v] - note
            assert abs(a - b) <= 0.07 * abs(a) + 8, (f, v, a, b)

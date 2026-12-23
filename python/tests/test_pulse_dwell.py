"""`pulse_dwell` (mozart-pulse-carry-dwell, base 18c46d7).

Mozart's width stands still on the frame its entry gate skips and on the tick
that fetches. `goatwriter.pulse_dwell` lays a loop a direction that steps on
the original's ticks and waits on the others, and commands the turns.
"""
import copy
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
import h2g.convert as convert_module  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.goatwriter import pulse_dwell as pd  # noqa: E402
from h2g.goatwriter.pulse import PulsePhaseSim, PulseVoiceCell  # noqa: E402
from h2g.patterns import CMD_SETPULSEPTR, MAX_PATTERNS  # noqa: E402
from songview import parse_sng  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
END, REST = 0xFF, 0xBD


class PulseVoice:
    """player.s's pulse execution for one voice: every call but a note's init,
    a command's pointer taken before it on a row's first call."""

    def __init__(self, rows):
        self.rows, self.ptr, self.time, self.width = rows, 0, 0, 0

    def name(self, ptr):
        self.ptr, self.time = ptr, 0

    def call(self):
        if not self.ptr:
            return
        left, right = self.rows[self.ptr - 1]
        if not self.time and left >= 0x80:
            self.width = (left & 0x0F) << 8 | right
        else:
            self.time = self.time or left
            self.width = (self.width + (right ^ 0x80) - 0x80) & 0xFFF
            self.time -= 1
            if self.time:
                return
        self.ptr += 1
        if self.rows[self.ptr - 1][0] == 0xFF:
            self.ptr = self.rows[self.ptr - 1][1]


def _voice(step, lengths, first):
    """(the plan of a voice playing one record note after note, the original's
    width on every tick)."""
    sim = PulsePhaseSim(0x900, step, 1, 0x8, 0xE, PulseVoiceCell(1, 0))
    v, tick, widths = pd._Voice(0), 0, []
    for ticks in lengths:
        for k in range(ticks):
            if k:
                sim.advance(1)
            was = v.rows[-1].width if v.rows else None
            up = (sim.direction if was in (None, sim.width)
                  else 1 if 0 < (sim.width - was) % 0x1000 < 0x800 else -1)
            v.rows.append(pd._Row(0, tick, k == 0, True, tick,
                                  pd.Loop(step, up, 0), k > 0, sim.width,
                                  tick > 0, 1))
            widths.append(sim.width)
            tick += 1
    return v, widths


@pytest.mark.parametrize("step", [0x10, 0x40, 0x60, 0x80, 0xA0, 0xD0])
@pytest.mark.parametrize("first", [13, 14])
def test_every_tick_is_the_originals_and_the_rest_stands_still(step, first):
    """Two hundred notes of mixed lengths behind ONE width: on the call each
    tick's step ends our width is the original's, and it changes once a step,
    never inside a frame that has none -- a step over $7F included, which two
    calls of one frame share."""
    clock = pd.Clock(first, 3, 2)
    v, widths = _voice(step, [4, 7, 12, 8, 24, 2] * 34, first)
    speeds = {pd.Loop(step, s, 0): pd.loop_calls(pd.Loop(step, s, 0), clock)
              for s in (1, -1)}
    pd._plan_voice(v, clock, speeds)
    entries = {x.entry for x in v.rows if x.entry is not None}
    assert sum(x.entry is not None and x.entry.width is not None
               for x in v.rows) == 1
    table, index = [], {}
    for loop, calls in speeds.items():
        rows, at = pd.lay_loop(calls, sorted(
            (e for e in entries if e.loop == loop),
            key=lambda e: (e.phase, e.idle, e.width or 0)), len(table))
        table += rows
        index.update(at)
    assert len(table) <= 20
    voice, frames = PulseVoice(table), {}
    for x in v.rows:
        for c in range(3):
            if c == 0 and x.entry is not None:
                voice.name(index[x.entry])
            if c or not x.note:
                voice.call()
            frames[(clock.onset(x.tick) - 1 + c) // 2] = voice.width
    theirs = {}
    for t, w in enumerate(widths):
        theirs[clock.onset(t) // 2] = w
    late = [f for f, w in theirs.items() if f in frames and frames[f] != w]
    assert not late
    shown = [frames[f] for f in sorted(frames)][1:]
    moves = sum(a != b for a, b in zip(widths, widths[1:]))
    assert sum(a != b for a, b in zip(shown, shown[1:])) == moves


def test_a_step_no_frame_can_carry_is_declined():
    assert pd.loop_calls(pd.Loop(0x80, 1, 0), pd.Clock(8, 3, 1)) is None
    assert pd.loop_calls(pd.Loop(0x80, -1, 0), pd.Clock(8, 3, 1)) == [
        0, 0, -0x80]


def _opts(name, **kw):
    opts = fidelity._preset_opts(
        json.loads(PRESETS.read_text(encoding="utf-8")), name)
    opts.update(pulse_dwell=True, pulse_phase_passes=True, pulse_carry=False)
    opts.update(kw)
    return opts


def _rows(track, patterns):
    for b in track:
        if b == END:
            return
        for k in range(0, len(patterns[b]) - 3, 4):
            if patterns[b][k] == END:
                break
            yield tuple(patterns[b][k:k + 4])


def _frame_widths(song, seconds):
    """Each voice's width at the end of every frame, by the pulse table alone
    (rows of 3 calls, 2 calls a frame, row 0's first call 13)."""
    pointers = {i.number: i.pulse_ptr for i in song.instruments}
    out = []
    for track in song.tracks[:3]:
        voice, live, call, shown = PulseVoice(song.tables["PTBL"]), 0, 13, []
        for note, instr, cmd, data in _rows(track, song.patterns):
            live = instr or live
            init = 0x60 <= note <= 0xBC and cmd != 3
            if init and pointers.get(live):
                voice.name(pointers[live])
            if cmd == CMD_SETPULSEPTR:
                voice.name(data)
            for c in range(3):
                if c or not init:
                    voice.call()
                if (call + c) % 2:
                    shown.append(voice.width)
            call += 3
            if len(shown) > seconds * 50:
                break
        out.append(shown)
    return out


@needs_corpus
def test_mozarts_width_moves_as_often_as_the_originals():
    """150 s, every voice: the loops at the mean rate (`pulse_carry`) and the
    entry a phase both move on nearly every frame; these on two in three less
    the fetches."""
    if not pathlib.Path(fidelity.SIDDUMP).exists():
        pytest.skip("siddump not built")
    path = CORPUS / "Mozart.sid"
    theirs = fidelity.run_siddump(path, 150, 0, fidelity.SIDDUMP)
    log = []
    song = parse_sng(convert_module.convert(str(path), log=log.append,
                                            **_opts("Mozart.sid")))
    assert any(x.startswith("Pulse dwell") and "14 sweeping record(s)" in x
               for x in log), [x for x in log if "dwell" in x]
    assert len(song.tables["PTBL"]) <= 255
    assert len(song.patterns) <= MAX_PATTERNS
    ours = _frame_widths(song, 150)
    for v in range(3):
        orig = fidelity.register_timeline(theirs[v].pulse_events, 150 * 50)
        want = sum(a != b for a, b in zip(orig, orig[1:]))
        got = sum(a != b for a, b in zip(ours[v], ours[v][1:]))
        assert abs(got - want) <= 0.02 * want, (v, got, want)


@needs_corpus
def test_joining_the_plays_moves_no_note(monkeypatch):
    """Two laps of rows before and after, whatever pattern they are in: the
    note and instrument columns are the same and only an empty command column
    was written."""
    seen = {}
    real = convert_module.lay_dwelling_loops

    def spy(sid, det, used, mult, plan, sims, tracks, patterns, *a):
        seen["was"] = copy.deepcopy((tracks, patterns))
        got = real(sid, det, used, mult, plan, sims, tracks, patterns, *a)
        seen["now"], seen["got"] = copy.deepcopy((tracks, patterns)), got
        return got

    monkeypatch.setattr(convert_module, "lay_dwelling_loops", spy)
    convert_module.convert(str(CORPUS / "Mozart.sid"), log=lambda m: None,
                           **_opts("Mozart.sid"))
    assert seen["got"] is not None
    for was, now in zip(seen["was"][0], seen["now"][0]):
        a = list(_rows(was, seen["was"][1]))
        b = list(_rows(now, seen["now"][1]))
        assert len(b) == 2 * 4192 and len(a) == 3 * 4192
        named = 0
        for x, y in zip(a, b):
            assert x[:2] == y[:2]
            if x != y:
                assert x[2] == 0 and y[2] == CMD_SETPULSEPTR
                named += 1
        assert named > 300


@needs_corpus
@pytest.mark.parametrize("name", ["Gremlins.sid", "Commando.sid"])
def test_a_song_it_cannot_say_keeps_its_bytes(name):
    """Gremlins' records step every other tick and Commando's rows are three
    ticks: both declined whole."""
    path = str(CORPUS / name)
    log = []
    asked = convert_module.convert(path, log=log.append,
                                   **_opts(name))
    assert any(x.startswith("Pulse dwell") and x.endswith("not laid")
               for x in log)
    assert asked == convert_module.convert(
        path, log=lambda m: None, **_opts(name, pulse_dwell=False))

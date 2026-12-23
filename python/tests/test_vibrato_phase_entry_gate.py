"""`vibrato_phase` on the players that ENTER their outer gate
(`vibrato_phase._entry_clock`; Formula_1_Simulator `$C006 DEC $C4EB / BPL /
LDA #$04 / STA $C4EB / RTS`).

The gated call returns before the speed counter, the note fetch and the
triangle's update, so the counter steps once a passing call. The pass had
declined these songs whole; `READ_ENTRY_GATE = False` restores that.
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
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SECONDS = 60

# The songs read, by their shipped multiplier.
MULTIPLIER = {
    "Bump_Set_Spike": 3,
    "Formula_1_Simulator": 4,
    "International_Karate": 10,
    "Kentilla": 10,
    "Las_Vegas_Video_Poker": 4,
    "Proteus": 7,
    "Warhawk": 7,
}
CALLS_A_TICK = {"International_Karate": 11, "Kentilla": 11,
                "Las_Vegas_Video_Poker": 5, "Proteus": 8, "Warhawk": 8}

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")


def _opts(name, on):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name + ".sid")
    opts["vibrato_phase"] = on
    return opts


def _convert(name, on, log=lambda m: None):
    return convert_module.convert(str(CORPUS / (name + ".sid")), log=log,
                                  **_opts(name, on))


def _seam(name, monkeypatch):
    """What `phase_classic_vibrato` receives: `(blob, sid, det, multiplier)`."""
    caught = []

    def spy(blob, sid, det, multiplier, log=None):
        caught.append((bytes(blob), sid, det, multiplier))
        return blob

    with monkeypatch.context() as patch:
        patch.setattr(convert_module, "phase_classic_vibrato", spy)
        _convert(name, True)
    return caught[0]


@needs_corpus
@pytest.mark.parametrize("name", sorted(MULTIPLIER))
def test_the_gate_is_read_and_a_tick_is_the_passing_call(name):
    sid = load_sid(str(CORPUS / (name + ".sid")))
    clock = vp._entry_clock(sid, 0)
    assert clock is not None
    # `skip` frames of every `skip + 1` pass: the frames ticks land on step by
    # one, and by two over the gated frame.
    frames = [clock.frame(t) for t in range(40 * clock.skip + 1)]
    steps = [b - a for a, b in zip(frames, frames[1:])]
    assert set(steps) <= {1, 2}
    assert frames[-1] - frames[0] == 40 * (clock.skip + 1)


@needs_corpus
def test_a_player_without_the_routine_is_not_read():
    for name in ("Thrust", "Commando", "ACE_II", "Zoolook"):
        sid = load_sid(str(CORPUS / (name + ".sid")))
        assert vp._entry_clock(sid, 0) is None, name


@needs_corpus
@needs_siddump
@pytest.mark.parametrize("name", ["Formula_1_Simulator", "Warhawk"])
def test_the_model_steps_the_players_own_counter(name, monkeypatch):
    """The counter the model holds after each passing call is the byte the
    original holds after that frame, on every frame of the window."""
    import subprocess
    blob, sid, det, _m = _seam(name, monkeypatch)
    sub = vp.read_subtune(blob, sid)[0]
    clock = vp._entry_clock(sid, sub)
    trace = {}
    assert vp.note_phases(blob, sid, det, trace=trace)
    counter, direction = vp._counter_cells(sid, det)
    cells = ",".join("%04x" % (c + v) for c in (counter, direction)
                     for v in range(3))
    out = subprocess.run(
        [str(fidelity.SIDDUMP), str(CORPUS / (name + ".sid")), f"-a{sub}",
         f"-t{SECONDS}", "-v1", "-w" + cells],
        capture_output=True, text=True, check=True).stdout
    rows = [[int(x, 16) for x in p[-2].split()]
            for p in (line.split("|") for line in out.splitlines())
            if len(p) > 7 and p[1].strip().isdigit()]
    assert len(rows) >= 50 * SECONDS - 1
    seen = 0
    for v in range(3):
        for tick, state in trace["after"].get(v, {}).items():
            frame = clock.frame(tick)
            if frame < len(rows):
                assert (rows[frame][v], rows[frame][3 + v]) == tuple(state), (
                    v, tick, frame)
                seen += 1
    assert seen > 6000


@needs_corpus
@pytest.mark.parametrize("name", sorted(CALLS_A_TICK))
def test_a_whole_tick_is_the_calls_between_two_passing_calls(name):
    sid = load_sid(str(CORPUS / (name + ".sid")))
    grid = vp.entry_grid(vp._entry_clock(sid, 0), MULTIPLIER[name])
    assert [grid.at(j) for j in range(5)] == [
        CALLS_A_TICK[name] * j for j in range(5)]


@pytest.mark.parametrize("grid", [vp.TickGrid((0,), 8), vp.TickGrid((0, 2), 5),
                                  vp.TickGrid((0, 3), 5)])
@pytest.mark.parametrize("bound", [2, 4])
def test_every_rotation_of_a_class_plays_the_triangle(grid, bound):
    """A class's rows, run through gplay.c's wavetable loop, sit on the
    triangle on every tick: the move on tick 1, then `bound` up, `bound` down
    from rotation `rot`, each step on its tick's first call."""
    first, shift = 1, 4
    kept = {0: (0x41, 0)}
    cycle = [1] * bound + [-1] * bound
    for rot in range(2 * bound):
        last = vp._early_last_frame(kept, grid, first)
        after = vp.early_after(kept, max(kept) + 1, bound, rot, grid, first)
        phase = (last + 1 - after) % grid.period
        loop = vp.early_loop(bound, grid, 1, phase)
        for move in (-2, -1, 0, 1, 2):
            moves = ([(vp._SYM_UP if move > 0 else vp._SYM_DOWN, abs(move))]
                     if move else [])
            rows, entry = vp.tick_rows(kept, bound, rot, grid, first, moves,
                                       loop[:-1])
            table = loop[:-1] + [(vp.GT_WAVE_JUMP, 1)]
            start = len(table) + 1
            table += rows + [(vp.GT_WAVE_JUMP, entry + 1)]
            code = {vp._SYM_UP: 0xF1, vp._SYM_DOWN: 0xF2}
            table = [(code.get(l, l), r) for l, r in table]
            speeds = [(0x80, shift), (0x80, shift - 1)]
            calls = grid.at(4 * bound + 3)
            swing = vp.simulate(table, speeds, start, calls, shift)
            want, at = [0], move
            for tick in range(first, 4 * bound + 3):
                if tick > first:
                    at += cycle[(rot + tick - first - 1) % (2 * bound)]
                want.append(at)
            for tick, value in enumerate(want):
                held = swing[grid.at(tick):grid.at(tick + 1)]
                assert held == [value] * len(held), (rot, move, tick)


@needs_corpus
@pytest.mark.parametrize("name", ["Formula_1_Simulator", "Warhawk"])
def test_sharing_programs_changes_no_program(name, monkeypatch):
    """Each instrument's program, row by row for 400 calls of the pointer, is
    the one it had; the table is shorter and `CMD_SETWAVEPTR` follows."""
    blob = _seam(name, monkeypatch)[0]

    def programs(data):
        instr_at, tables_at, patt_at, pats = vp._layout(data)
        rows = vp._read_tables(data, tables_at, patt_at)[0]
        starts = [data[instr_at + 1 + k * vp._RECORD_LEN + vp._WAVE_AT]
                  for k in range(data[instr_at])]
        starts += [data[s + 4 * r + 3] for s, n in pats for r in range(n)
                   if data[s + 4 * r + 2] == vp.CMD_SETWAVEPTR]
        out = []
        for at in starts:
            run = []
            while at and len(run) < 400:
                left, right = rows[at - 1]
                if left == vp.GT_WAVE_JUMP:
                    at = right
                    continue
                run.append((left, right))
                at += 1
            out.append(run)
        return len(rows), out

    before, after = programs(blob), programs(vp.share_programs(blob))
    assert after[1] == before[1]
    assert after[0] < before[0]


@needs_corpus
@pytest.mark.parametrize("name", ["Proteus", "Warhawk"])
def test_the_songs_notes_start_in_the_players_phase(name, monkeypatch):
    off = _convert(name, False)
    lines = []
    on = _convert(name, True, lines.append)
    assert on != off
    assert any(l.startswith("Phased vibrato") and "original's phase" in l
               for l in lines)
    monkeypatch.setattr(vp, "READ_ENTRY_GATE", False)
    assert _convert(name, True) == off

"""A wave program's slide frame at `-S1` is the player's own 16-bit step
(`goatwriter.slide_command`, task auf-wiedersehen-monty-row-gate-init-travel,
base efa82a4).

Auf_Wiedersehen_Monty's drum program (`$EC66`: `set 81 30 / slide 11 0000 /
slide 40 04C0 / set 80 30 / ...`) subtracts `$04C0` from the note on its
frame 3. One wavetable entry names a note, so the frame was a whole semitone
count: `$22D0 -> $1F04` and `$3138 -> $2BDD` where the original reads `$1E10`
and `$2C78`. In the report's window that is 412 drum notes on voice 1, the 250
at the two higher pitches inside the `travel` column's 1/8 cutoff, and the
voice read 1.15x - 1.22x of the original's and hid what the other voice was
short of: with the row-gate counter read (`vibrato_phase.STAGE_CLEARS`) the
file's `travel` went .94 -> 1.09.

A wavetable row that leaves the frequency alone falls through to the ROW's
command in the same call (`player.s:974-977`, `gplay.c:717-730`), so the
entry is written `40 80` and the row the frame falls in carries
`CMD_PORTADOWN` with the operand as its speed.

Measured `-t 180 --presets --sound`, `vibrato_phase` forced on both sides
(C:/t/auf-wiedersehen-monty-row-gate-init-travel, historical): `travel`
1.0913 -> 0.9920, `aud` .96511 -> .96563; against the shipped file `travel`
.9367 -> .9920, `aud` .96181 -> .96563.
"""
import inspect
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
import presets                                               # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g.goatwriter import slide_command as sc               # noqa: E402
from h2g.goatwriter.skydive import GT_FREQ_TABLE             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MONTY = CORPUS / "Auf_Wiedersehen_Monty.sid"
SECONDS = 180
OPERAND = 0x04C0
PORTADOWN = 2

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="siddump not built (python/tools/siddump-rt)")
needs_gt2reloc = pytest.mark.skipif(
    not pathlib.Path(fidelity.GT2RELOC).exists(),
    reason="gt2reloc not found (H2G_GT2RELOC)")

# The drum's program as the player holds it, and as `-S1` lays it out.
DRUM = [("set", 0x81, 0x30), ("slide", 0x11, 0), ("slide", 0x40, OPERAND),
        ("set", 0x80, 0x30), ("set", 0x80, 0x15), ("hold", 0, 0)]
TABLE = [(0x11, 0x00), (0x81, 0xC2), (0x11, 0x00), (0x40, 0x7E),
         (0x80, 0xC2), (0x80, 0xB4), (0x40, 0x7E), (0xFF, 0x00)]


# ---- the site, from the program ---------------------------------------------

def test_the_site_is_the_first_slide_off_the_notes_own_pitch():
    assert sc.slide_site(DRUM) == (2, 0x40, OPERAND)


@pytest.mark.parametrize("program", [
    # a slide straight after a `set`: no exact pitch to step from
    [("set", 0x81, 0x40), ("slide", 0x41, 0x0380), ("set", 0x80, 0x30)],
    # one of a run of slides: a command a frame
    [("set", 0x81, 0x30), ("slide", 0x41, 0), ("slide", 0x41, 0x01C0),
     ("slide", 0x40, 0x0140), ("set", 0x80, 0x30)],
    # `$8000` and over is a note-relative speed to the player, not a step
    [("slide", 0x11, 0), ("slide", 0x40, 0x8000), ("set", 0x80, 0x30)],
    # nothing after it
    [("slide", 0x11, 0), ("slide", 0x40, OPERAND)],
])
def test_a_slide_the_command_cannot_carry_is_left(program):
    assert sc.slide_site(program) is None


def test_the_entry_is_found_in_the_records_block():
    site = sc.slide_site(DRUM)
    assert sc.slide_table_site(TABLE, 1, DRUM, site) == 4
    # ...and not in a block that is not the program opcode for opcode
    other = list(TABLE)
    other[3] = (0x41, 0x7E)
    assert sc.slide_table_site(other, 1, DRUM, site) is None
    # the calls after the note's init on which a note is written: the row
    # command does not run on those (player.s:974-977)
    assert sc.slide_note_writes(TABLE, 1) == [True] * 7
    kept = TABLE[:5] + [(0x80, 0x80), (0x03, 0x00)] + TABLE[5:]
    assert sc.slide_note_writes(kept, 1) == [True] * 5 + [False]


# ---- the plan, over every play ----------------------------------------------

C5 = 0x60 + GT_FREQ_TABLE.index(0x22D0)
REST, END = 0xBD, 0xFF


def _song(command_on_rest=0):
    """One pattern: a drum note under instrument 1 and three rest rows."""
    rows = [C5, 1, 0, 0, REST, 0, command_on_rest, 0, REST, 0, 0, 0,
            REST, 0, 0, 0, END, 0, 0, 0]
    return {"patterns": [bytearray(rows)]}


def _lane(*note_row_calls):
    """A voice playing the pattern once per entry, the note's row that many
    calls long and every other row 3."""
    rows, starts, at = [], [], 0
    for visit, calls in enumerate(note_row_calls):
        for r in range(4):
            rows.append((0, r, visit, 0))
            starts.append(at)
            at += calls if r == 0 else 3
    return rows, starts + [at]


def _sites(writes=None):
    # entry on the 4th call after the note's init, two semitones down
    return {1: (4, writes or sc.slide_note_writes(TABLE, 1), OPERAND, -2)}


def test_the_command_goes_on_the_row_the_frame_falls_in():
    # 3-call rows: init on call 0, the entry on call 4 = tick 1 of row 1
    assert sc.slide_plan(_song(), [_lane(3, 3)], _sites()) == {(0, 0): (1, 1)}


def test_a_tick_zero_runs_no_command():
    # a 4-call note row: the entry's call is tick 0 of the next row
    assert sc.slide_plan(_song(), [_lane(4, 4)], _sites()) == {}


def test_plays_under_two_clocks_are_weighed_not_vetoed():
    """A tick-0 play sounds the note itself, the whole slide wrong; the
    semitone entry is wrong by its remainder in EVERY play. `$22D0 - $04C0`
    is 2.54 semitones down and the entry 2: one swallowed play costs 2.54,
    against 0.54 a play."""
    assert sc.slide_plan(_song(), [_lane(3, 3, 3, 3, 3, 4)], _sites()) \
        == {(0, 0): (1, 1)}                     # 2.54 < 6 x 0.54
    assert sc.slide_plan(_song(), [_lane(3, 3, 4)], _sites()) == {}


def test_an_occupied_command_column_is_left():
    assert sc.slide_plan(_song(command_on_rest=4), [_lane(3, 3)],
                         _sites()) == {}


def test_no_other_frame_of_the_row_may_slide():
    # the call after the entry's runs a row that writes no note: the row's
    # command would run on it too
    writes = [False, True, False, False, False, True, True]
    assert sc.slide_plan(_song(), [_lane(3, 3)], _sites(writes)) == {}


def test_an_untimed_subtune_is_nobodys_candidate():
    rows, _starts = _lane(3, 3)
    assert sc.slide_plan(_song(), [(rows, None)], _sites()) == {}


def test_above_s1_the_slide_has_a_call_of_its_own():
    blob = b"GTS5" + bytes(64)
    assert sc.write_slide_commands(blob, None, None, multiplier=3) == blob


def test_the_option_is_per_song():
    assert "slide_command" in inspect.signature(
        convert_module.convert).parameters
    assert "slide_command" in presets.EXCLUDED_FROM_ALWAYS


# ---- Auf_Wiedersehen_Monty --------------------------------------------------

def _opts(**forced):
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, MONTY.name)
    opts.update(vibrato_phase=True, **forced)
    return opts


@pytest.fixture(scope="module")
def monty():
    """Monty three ways: the option on, the option on with the pass
    short-circuited, the option off."""
    out = {}
    log = []
    out["on"] = convert_module.convert(str(MONTY), log=log.append,
                                       **_opts(slide_command=True))
    out["log"] = [line for line in log if line.startswith("Slide command")]
    saved = sc.SLIDE_COMMAND
    sc.SLIDE_COMMAND = False
    try:
        out["cut"] = convert_module.convert(str(MONTY), log=lambda m: None,
                                            **_opts(slide_command=True))
    finally:
        sc.SLIDE_COMMAND = saved
    out["off"] = convert_module.convert(str(MONTY), log=lambda m: None,
                                        **_opts(slide_command=False))
    return out


def _slide_rows(blob):
    """Pattern rows carrying `CMD_PORTADOWN` at the drum's operand."""
    song = sc._sc_split(blob)
    left, right = song["tables"][3]
    hit = 0
    for pat in song["patterns"]:
        for r in range(len(pat) // 4):
            cmd, data = pat[4 * r + 2], pat[4 * r + 3]
            if (cmd == PORTADOWN and 0 < data <= len(left)
                    and (left[data - 1] << 8 | right[data - 1]) == OPERAND):
                hit += 1
    return hit, song


@needs_corpus
def test_monty_writes_the_step_and_only_under_the_option(monty):
    assert monty["cut"] == monty["off"]
    assert monty["on"] != monty["off"]
    assert _slide_rows(monty["off"])[0] == 0
    hit, song = _slide_rows(monty["on"])
    assert hit > 0 and len(monty["log"]) == 1
    assert f"{hit} pattern note(s) of 2 record(s)" in monty["log"][0]
    # each clone's block: the program up to the slide, the slide with its
    # waveform and NO note, and a jump into the record's own rows after it
    blocks = _clone_blocks(song)
    assert len(blocks) == 2 and not _clone_blocks(sc._sc_split(monty["off"]))
    wleft, wright = song["tables"][0]
    pointers = {bytes(rec)[sc._SC_WAVE_PTR] for rec in song["instr"]}
    for start, target in blocks:
        assert start in pointers
        # ...the row after the record's own whole-semitone entry
        assert wleft[target - 2] == 0x40 and wright[target - 2] < 0x80
        assert target - 4 in pointers


def _clone_blocks(song):
    """(1-based first row, jump target) of every `11 00 / 81 C2 / 11 00 /
    40 80 / FF nn` in the wavetable."""
    wleft, wright = song["tables"][0]
    rows = list(zip(wleft, wright))
    head = [(0x11, 0x00), (0x81, 0xC2), (0x11, 0x00), (0x40, 0x80)]
    return [(i + 1, rows[i + 4][1]) for i in range(len(rows) - 4)
            if rows[i:i + 4] == head and rows[i + 4][0] == 0xFF]


def _drum_steps(orig, ours):
    """(frames on which the original's voice 1 runs the slide, how many of
    them ours steps by the same `$04C0`)."""
    lag, _raw = fidelity.startup_lag(orig, ours)
    n = SECONDS * 50
    fo = fidelity.register_timeline(orig[1].freq_events, n)
    wo = fidelity.register_timeline(orig[1].wf_events, n)
    fb = fidelity.register_timeline(ours[1].freq_events, n + lag + 1)
    frames = [f for f in range(1, n - 1)
              if wo[f] == 0x40 and wo[f - 1] == 0x11
              and fo[f - 1] - fo[f] == OPERAND]
    same = sum(1 for f in frames
               if fb[f + lag - 1] - fb[f + lag] == OPERAND)
    return len(frames), same


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_monty_packed_drum_falls_by_the_players_own_step(monty, tmp_path):
    orig = fidelity.run_siddump(MONTY, SECONDS, 0)
    got = {}
    for arm in ("on", "cut"):
        work = tmp_path / arm
        work.mkdir()
        packed = fidelity.pack_sid(bytes(monty[arm]), work, multiplier=1,
                                   original=MONTY)
        assert packed is not None and pathlib.Path(packed).exists()
        got[arm] = _drum_steps(orig, fidelity.run_siddump(packed, SECONDS, 0,
                                                         calls=1))
    # The window's drum notes, at three pitches (`$1168`, `$22D0`, `$3138`).
    # Entry by entry none of them fell by the operand; now all do but 10 a
    # tick 0 swallows (the note's row is 4 calls under voice 0's
    # `CMD_SETTEMPO`, so the frame is the next row's tick 0) and 4 plays of
    # pattern notes left on the entry because most of their plays would be.
    assert got == {"on": (412, 398), "cut": (412, 0)}

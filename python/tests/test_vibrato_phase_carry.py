"""A phased note's swing carried across instant ties and into rests
(`vibrato_phase.CARRY_SEGMENTS`, `note_phases(ties=True)`, `_rest_entries`).

The player's vibrato update does not stop at a fetch: the fetch stalls the
counter one frame and resets the age, the register is flat on frames 0-3 and
from frame 4 it swings again where the counter then is -- after a tie, and
under a rest's test bit all the way to the next note (Auf_Wiedersehen_Monty
voice 0 from frame 1356: tied every 32 rows, 464 direction changes; voice 1
from 1332: 575 of 602 frames under waveform `$08`, 284 changes). Ours stopped
the cycle at the first tie or rest, so the conversion reversed less than the
original exactly where it was phased, and the figure only read 1.01 unphased
because the record's own per-call vibrato over-reversed elsewhere.

Carried (C:/t/arm-awm-fable, -t 180 --presets --sound, the file's
`vibrato_phase` key forced, 2e13b5d, historical): against the key with the
row clock's stage clear alone, `vib` .974 -> .992 (the per-note sum of
|ours - original| reversals 471 -> 328; 1112 unphased), `tiefr` 94% -> 95%,
`bend` .88 -> .91, `aud` .9643 -> .9651. `travel` reads 1.05 -> 1.09: voice 0
went .90 -> .98 of the original's and voice 1 stayed 1.22, which is its drums.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import unison_vibrato as uv                         # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.goatwriter.constants import (CMD_SETWAVEPTR,        # noqa: E402
                                      CMD_TONEPORTA, GT_FIRST_NOTE,
                                      GT_KEYOFF, GT_LAST_NOTE, GT_REST,
                                      GT_WAVE_FIRST_CMD, GT_WAVE_NO_NOTE)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MONTY = CORPUS / "Auf_Wiedersehen_Monty.sid"
PORTAUP, PORTADOWN = 0xF1, 0xF2
NOTE = GT_FIRST_NOTE + 40


# ---- the model: `_rest_entries` on a hand-built lane -----------------------

def _lane(rest_row=10, note_row=30, rows=34, after_cmd=0, rest_byte=GT_KEYOFF):
    """A voice: a note on row 0, a rest on `rest_row`, a note on `note_row`;
    3 frames a row from frame 2. `after` is the player's counter after every
    frame, stalled on the frame of each fetch."""
    lane = []
    for r in range(rows):
        n = {0: NOTE, rest_row: rest_byte, note_row: NOTE}.get(r, GT_REST)
        fetch = n != GT_REST
        cmd = after_cmd if r == note_row else 0
        lane.append((fetch, 5, 0x11, cmd, (0, 0, 0, r), n, 0, 0))
    frames = [2 + 3 * r for r in range(rows + 1)]
    return lane, frames


def _after(lane, frames, bound):
    state, after = (0, 0), {}
    fetches = {frames[r] for r, e in enumerate(lane) if e[0]}
    for f in range(frames[-1] + 1):
        if f not in fetches:
            state = uv.step(state[0], state[1], bound)
        after[f] = state
    return after


def _entries(bound, **kw):
    lane, frames = _lane(**kw)
    after = _after(lane, frames, bound)
    rest, note = kw.get("rest_row", 10), kw.get("note_row", 30)
    got = vp._rest_entries(lane, frames, after, 0, rest, {rest: note}, bound,
                           vp.FIRST_ACTIVE)
    assert len(got) < 2
    return lane, frames, after, got[0] if got else None


def test_a_rest_is_re_entered_where_the_original_passes_the_held_offset():
    for bound in (2, 4, 5):
        lane, frames, after, got = _entries(bound)
        assert got is not None and got["place"] == (0, 0, 0, 10)
        assert got["entries"]
        half = bound >> 1
        held = after[frames[10] - 2][0] - half
        cyc = [1] * bound + [-1] * bound
        for place, j in got["entries"]:
            row = place[3]
            assert 10 < row < 30
            g = frames[row] - 1
            # the original sits at the parked offset on the frame before ...
            assert after[g - 1][0] - half == held
            # ... and the cycle row named walks its steps from there on
            for x in range(g, min(g + 2 * bound, frames[30])):
                assert (after[x][0] - after[x - 1][0]
                        == cyc[(j + x - g) % (2 * bound)])


def test_no_row_before_the_rests_own_frame_4():
    lane, frames, after, got = _entries(4)
    first = min(place[3] for place, _j in got["entries"])
    assert frames[first] - 2 >= frames[10] + vp.FIRST_ACTIVE


def test_a_rest_that_does_not_run_to_a_plain_note_has_no_entry():
    assert _entries(4, after_cmd=CMD_TONEPORTA)[3] is None      # tied out of
    assert _entries(4, rest_byte=NOTE)[3] is None               # not a rest
    assert _entries(4, rest_row=10, note_row=12, rows=16)[3] is None  # short


def _run(bound, second=20):
    """The same lane with another rest on row `second`."""
    lane, _frames = _lane(note_row=40, rows=44)
    lane[second] = (True, 5, 0x11, 0, (0, 0, 0, second), GT_KEYOFF, 0, 0)
    frames = [2 + 3 * r for r in range(len(lane) + 1)]
    after = _after(lane, frames, bound)
    return frames, after, vp._rest_entries(
        lane, frames, after, 0, 10, {10: second, second: 40}, bound,
        vp.FIRST_ACTIVE)


def test_a_rest_that_follows_a_rest_is_re_entered_too():
    for bound in (2, 4, 5):
        frames, after, got = _run(bound)
        assert [g["place"][3] for g in got] == [10, 20]
        half = bound >> 1
        # The second one parks the cycle the first re-entered, at the offset
        # of two frames before its own fetch.
        held = after[frames[20] - 2][0] - half
        for place, _j in got[1]["entries"]:
            assert 20 < place[3] < 40
            assert after[frames[place[3]] - 2][0] - half == held


def test_a_second_rest_finds_the_voice_held_where_the_first_was_too_short():
    frames, after, got = _run(4, second=12)
    assert [g["place"][3] for g in got] == [12]
    held = after[frames[10] - 2][0] - 2              # the FIRST rest's park
    assert all(after[frames[p[3]] - 2][0] - 2 == held
               for p, _j in got[0]["entries"])


def test_the_flag_stops_at_the_first_rest_of_a_run(monkeypatch):
    monkeypatch.setattr(vp, "CARRY_REST_RUNS", False)
    assert _run(4)[2] == []


# ---- the conversion --------------------------------------------------------

def _convert():
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, MONTY.name)
    opts["vibrato_phase"] = True
    logs = []
    blob = convert_module.convert(str(MONTY), log=logs.append, **opts)
    return songview.parse_sng(blob), logs


def _carried(song):
    """`(tie rows whose next row starts a chain, rest rows that enter the
    cycle)` over the patterns, read off the file: a chain opens on a row
    that waits (the record's last waveform again, no note), the cycle is
    `$F1`/`$F2` rows."""
    wave = song.tables["WTBL"]
    ties = rests = 0
    for pat in song.patterns:
        rows = [tuple(pat[r * 4:r * 4 + 4]) for r in range(len(pat) // 4)]
        parked = False
        for r, (n, k, c, d) in enumerate(rows):
            if (GT_FIRST_NOTE <= n <= GT_LAST_NOTE and c == CMD_TONEPORTA
                    and d == 0 and k and r + 1 < len(rows)):
                n2, k2, c2, d2 = rows[r + 1]
                if (c2 == CMD_SETWAVEPTR and d2
                        and wave[d2 - 1][1] == GT_WAVE_NO_NOTE
                        and wave[d2 - 1][0] < GT_WAVE_FIRST_CMD):
                    ties += 1
            if n == GT_KEYOFF:
                parked = c == CMD_SETWAVEPTR
            elif GT_FIRST_NOTE <= n <= GT_LAST_NOTE:
                parked = False
            elif (parked and (n, k, c) == (GT_REST, 0, CMD_SETWAVEPTR) and d
                    and wave[d - 1][0] in (PORTAUP, PORTADOWN)):
                rests += 1
    return ties, rests


@needs_corpus
def test_monty_carries_its_ties_and_rests():
    song, logs = _convert()
    ties, rests = _carried(song)
    # 10 and 15 while the pattern budget cut the lap short of its last
    # tenths (tests/test_regrid_budget.py).
    assert (ties, rests) == (19, 28)
    assert any("carried across 19 instant tie(s)" in line
               and "into 28 rest(s)" in line for line in logs)
    assert len(song.patterns) <= 208 and len(song.tables["WTBL"]) <= 255


@needs_corpus
def test_the_flag_restores_the_note_that_ends_at_its_tie_or_rest(monkeypatch):
    monkeypatch.setattr(vp, "CARRY_SEGMENTS", False)
    song, logs = _convert()
    assert _carried(song) == (0, 0)
    assert not any("carried across" in line for line in logs)


@needs_corpus
def test_a_file_not_named_is_converted_as_before(monkeypatch):
    # IK+ ties only past the report's window and measured no gain at -t 400:
    # it is not in `CARRY_VERIFIED`, so the flag changes none of its bytes.
    ik = CORPUS / "IK_plus.sid"
    doc = json.load(open(REPO_ROOT / "presets.json"))
    opts = fidelity._preset_opts(doc, ik.name)
    assert opts.get("vibrato_phase")
    on = convert_module.convert(str(ik), log=lambda m: None, **opts)
    monkeypatch.setattr(vp, "CARRY_SEGMENTS", False)
    assert convert_module.convert(str(ik), log=lambda m: None, **opts) == on

"""The gate is off for exactly a note's last row (`--row-schedule-gap`,
h2g.goatwriter.row_schedule).

Zoolook counts two work calls a row under a gate that skips one call in four:
rows of 3, 2 and 3 frames. Its player clears the gate as a note's last row
starts, so a note that ends on a row of 3 frames is silent for 3 and one that
ends on a row of 2 for 2 (806 and 403 notes in 180 s). At -S3 that is 9 and 6
calls, where one gatetimer on rows of 8 said 8 of every note.
"""
import inspect
import json
import pathlib
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fidelity  # noqa: E402
from corpus import CORPUS as SIDS, needs_corpus  # noqa: E402
from h2g import vibrato_phase as vp  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.goatwriter import row_schedule as rs  # noqa: E402
from h2g.goatwriter.arpeggio import _init_cells  # noqa: E402
from h2g.goatwriter.constants import CMD_TONEPORTA  # noqa: E402
from h2g.instrument_drop import _RECORD_LEN  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402
from test_row_schedule import _rows, _struck, _subtune  # noqa: E402

_BUILT: dict = {}


def _build(name, **opts):
    """(blob, log) under the shipped presets, both options stated."""
    key = (name, tuple(sorted(opts.items())))
    if key not in _BUILT:
        doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
        kw = dict(fidelity._preset_opts(doc, name), row_schedule=False,
                  row_schedule_gap=False)
        kw.update(opts)
        lines: list = []
        _BUILT[key] = (bytes(convert(str(SIDS / name), log=lines.append,
                                     **kw)), lines)
    return _BUILT[key]


def _on(name):
    return _build(name, row_schedule=True, row_schedule_gap=True)


def _lengths(walked):
    return [b - a for (a, _r), (b, _s) in zip(walked, walked[1:])]


@needs_corpus
@pytest.mark.parametrize("name", ["Zoolook.sid", "Deep_Strike.sid"])
def test_a_note_is_silent_for_its_own_last_row(name):
    walked = _subtune(_on(name)[0], 0)
    calls = _lengths(walked)
    gaps = {}
    for v in range(3):
        for i, ((_c, row), (_d, after)) in enumerate(zip(walked, walked[1:])):
            struck, cmd, _t = after[v]
            if (not _struck(struck) or cmd == CMD_TONEPORTA
                    or _struck(row[v][0])):
                continue                # a tie, or a note of one row
            if _struck_since(walked, v, i):
                gaps.setdefault(calls[i], []).append(row[v][2] + 1)
    assert set(gaps) == {6, 9}
    for length, seen in gaps.items():
        assert len(seen) > 100 and set(seen) == {length}


def _struck_since(walked, v, i):
    """Whether a note is still held on row `i` (no KEYOFF since it)."""
    while i >= 0:
        note = walked[i][1][v][0]
        if _struck(note):
            return True
        if note == 0xBE:
            return False
        i -= 1
    return False


@needs_corpus
@pytest.mark.parametrize("name", ["Zoolook.sid", "Food_Feud.sid",
                                  "Thanatos.sid"])
def test_no_row_is_shorter_than_the_gatetimer_in_force(name):
    # The packed player fetches a row where the counter meets the gatetimer:
    # a shorter row never does, and the voice stops for good.
    walked = _subtune(_on(name)[0], 0)
    for (_c, row), calls in zip(walked, _lengths(walked)):
        assert all(t < calls for _n, _cmd, t in row)


@needs_corpus
def test_a_row_with_no_free_cell_is_made_up_on_the_next():
    # Row 112 of Food_Feud carries a command on every voice.
    walked = _subtune(_on("Food_Feud.sid")[0], 0)
    music = max(i for i, (_c, row) in enumerate(walked)
                if any(_struck(n) for n, _cmd, _t in row))
    frames = _rows("Food_Feud.sid", 0, music)
    off = [i for i in range(music + 1)
           if walked[i][0] != 3 * sum(frames[:i])]
    assert 0 < len(off) < 10
    assert walked[music][0] == 3 * sum(frames)


@needs_corpus
def test_a_second_pass_out_of_step_is_left_alone():
    # 4672 rows, one more than the three-row cycle holds: the player's second
    # pass starts on another row of the cycle and ours could not.
    blob, log = _on("Thundercats.sid")
    assert any("its second pass starts elsewhere" in line for line in log)
    assert set(_lengths(_subtune(blob, 0))) == {8}


@needs_corpus
@pytest.mark.parametrize("name, subtune, period", [
    ("Go_Go_Dash.sid", 0, [4, 3, 4, 4]),            # BIT abs in its init
    ("Lion_Heart.sid", 0, [3, 2, 3]),
    ("Dragons_Lair_Part_II.sid", 9, [3, 2, 3]),     # the song subtune 0 starts
])
def test_the_counters_of_inits_the_first_reading_gave_up_on(name, subtune,
                                                            period):
    assert _rows(name, subtune) == (period * 12)[:12]


@needs_corpus
def test_bit_is_read_for_this_pass_alone():
    sid = load_sid(str(SIDS / "Go_Go_Dash.sid"))
    assert _init_cells(sid, 0, stack_ops=True, extra_ops=True) is None
    assert _init_cells(sid, 0, stack_ops=True, extra_ops=True, bit_ops=True)


@needs_corpus
def test_the_vibrato_chains_start_on_the_rows_as_scheduled(monkeypatch):
    # ACE_II's phase chains start on a note's second row: call 5 or 8 of the
    # program (rows of 6 and 9), never the 7 a row of 8 gave them.
    seen = set()
    real = vp.stem_rows

    def spy(kept, nb, t_row, null_row, nulls_to=None):
        seen.add((t_row, nulls_to))
        return real(kept, nb, t_row, null_row, nulls_to)

    monkeypatch.setattr(vp, "stem_rows", spy)
    _BUILT.pop(("ACE_II.sid", (("row_schedule", True),
                               ("row_schedule_gap", True))), None)
    _blob, log = _on("ACE_II.sid")
    assert (8, 5) in seen
    said = [line for line in log if "vibrating note(s)" in line]
    assert said


@needs_corpus
def test_the_option_does_nothing_without_the_schedule():
    assert (_build("Zoolook.sid", row_schedule_gap=True)[0]
            == _build("Zoolook.sid")[0])


def test_off_by_default():
    assert (inspect.signature(convert).parameters["row_schedule_gap"].default
            is False)


@needs_corpus
def test_the_timer_record_strikes_nothing():
    blob = _on("Zoolook.sid")[0]
    song = rs._RgSong(blob)
    count = blob[song.instr_at]
    last = blob[song.instr_at + 1 + (count - 1) * _RECORD_LEN:][:_RECORD_LEN]
    assert last[0] == 0                 # an AD in number 63 sets a tempo
    named = [body[r * 4] for body in song.bodies
             for r in range(len(body) // 4) if body[r * 4 + 1] == count]
    assert named and not any(_struck(n) for n in named)

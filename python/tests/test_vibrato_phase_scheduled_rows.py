"""The vibrato's starting phase in a song whose rows follow the player
(`vibrato_phase.OWN_ROWS_EXPLICIT`).

`row_schedule_gap` starts a note's second row 6 or 9 calls after its fetch, so
a class of the free-running triangle needed a chain for each and the wavetable
ran out: of the notes that vibrate, 133 of 242 (Saboteur_II) and 69 of 403
(Food_Feud) started in the original's phase.
"""
import json
import pathlib
import re
import sys

import pytest

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import fidelity  # noqa: E402
from corpus import CORPUS as SIDS, needs_corpus  # noqa: E402
from h2g import unison_vibrato as uv  # noqa: E402
from h2g import vibrato_phase as vp  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402
import h2g.convert as cv  # noqa: E402

M = 3                                       # both pack at -S3
_BUILT: dict = {}


def _build(name, **switches):
    """(song, notes phased, whether the rows were scheduled, what the pass
    wrote, the detection), of the build that is kept, under the shipped
    presets."""
    key = (name, tuple(sorted(switches.items())))
    if key not in _BUILT:
        doc = json.loads((ROOT / "presets.json").read_text(encoding="utf-8"))
        assert fidelity._preset_multiplier(doc, name) == M
        kept: list = []
        phase = cv.phase_classic_vibrato

        def told(blob, sid, det, multiplier, log=None):
            lines: list = []
            out = phase(blob, sid, det, multiplier, lines.append)
            said = [re.search(r"(\d+) of \d+ vibrating note", ln)
                    for ln in lines]
            kept[:] = (int(next(s for s in said if s).group(1)),
                       bool(getattr(det, "rows_scheduled", False)), out, det)
            return out

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(cv, "phase_classic_vibrato", told)
            for switch, value in switches.items():
                mp.setattr(vp, switch, value)
            blob = bytes(convert(str(SIDS / name), log=lambda _line: None,
                                 **fidelity._preset_opts(doc, name)))
        _BUILT[key] = (blob, *kept)
    return _BUILT[key]


@needs_corpus
@pytest.mark.parametrize("name, least", [
    ("Saboteur_II.sid", 172), ("Food_Feud.sid", 226)])
def test_more_notes_start_in_the_players_phase(name, least):
    _song, phased, scheduled, *_rest = _build(name)
    assert scheduled and phased >= least
    assert _build(name, OWN_ROWS_EXPLICIT=False)[1] < least


def _offsets(wtbl, stbl, row, at, frames, shift):
    """The pitch, in the note's own depths, each frame below `frames` ends on
    under the program at `row` started on call `at`; None where it steps by
    anything but the explicit triangle's portamentos."""
    out, t, level, spent = {}, at, 0, 0
    while t < frames * M:
        left, right = wtbl[row - 1]
        if left == 0xFF:
            if not right:
                return None
            row, spent = right, spent + 1
            assert spent < 10 * frames
            continue
        if left in (0xF1, 0xF2):
            kind, by = stbl[right - 1]
            assert kind == 0x80
            level += (1 if left == 0xF1 else -1) << (shift - by)
        elif 0xF0 <= left <= 0xFE:
            return None
        for _ in range(left + 1 if left <= 0x0F else 1):
            out[t // M] = level
            t += 1
        row += 1
    return out


@needs_corpus
@pytest.mark.parametrize("name", ["Saboteur_II.sid", "Food_Feud.sid"])
def test_a_chain_puts_each_frame_where_the_player_has_it(name):
    """Walked on what the pass wrote: from the row that points at it, a chain
    holds the note until the swing begins and is then, on every frame, at the
    level the player's counter gives."""
    _song, _phased, scheduled, blob, det = _build(name)
    assert scheduled
    sid = load_sid(str(SIDS / name))
    _records, tables_at, _patterns, pats = vp._layout(blob)
    wtbl, _pulse, _filter, stbl = _tables(blob, tables_at)
    entries = {(ti, i): p for ti, (_off, order) in enumerate(_tracks(blob))
               for i, p, *_rest in uv._rows(order, pats, blob)}
    walked = right = 0
    for note in vp.note_phases(blob, sid, det, ties=True):
        ti, i, _play, r = note["place"]
        start = pats[entries[ti, i]][0]
        rows = min(len(note["starts"]), pats[entries[ti, i]][1] - r)
        at = next((q for q in range(1, rows) if
                   blob[start + (r + q) * 4 + 2] == vp.CMD_SETWAVEPTR), None)
        if at is None:
            continue
        got = _offsets(wtbl, stbl, blob[start + (r + at) * 4 + 3],
                       note["starts"][at] * M - 1, note["life"],
                       note["shift"])
        swing = max(note["first"], note["starts"][at] + 1)
        if got is None or swing >= note["life"]:
            continue
        walked += 1
        right += all(got[f] == note["offsets"][f]
                     for f in range(swing, note["life"])
                     if f in note["offsets"])
    print(name, walked, right)
    assert walked and right == walked


def _tracks(blob):
    pos = vp.HEADER_LEN + 1
    for _ in range(blob[pos - 1] * 3):
        n = blob[pos]
        yield pos + 1, bytes(blob[pos + 1:pos + n + 2])
        pos += n + 2


def _tables(blob, pos):
    for _ in range(4):
        n = blob[pos]
        yield list(zip(blob[pos + 1:pos + 1 + n],
                       blob[pos + 1 + n:pos + 1 + 2 * n]))
        pos += 1 + 2 * n


@needs_corpus
def test_ace_ii_is_left_out():
    """Its second lap starts in another phase, which the first lap's copies
    would replay: its bytes do not depend on the switch."""
    assert "ACE II" not in vp.OWN_ROWS_VERIFIED
    assert (_build("ACE_II.sid")[0]
            == _build("ACE_II.sid", OWN_ROWS_EXPLICIT=False)[0])


@pytest.mark.parametrize("bound", (2, 3, 4))
def test_two_swinging_frames_name_the_place_on_the_triangle(bound):
    """A note cut after two swinging frames is given the class of the note that
    swings on from there."""
    low, first = -(bound >> 1), vp.FIRST_ACTIVE
    for turn in range(2 * bound):
        level = {first + i: low + min((turn + i) % (2 * bound), 2 * bound
                                      - (turn + i) % (2 * bound))
                 for i in range(6 * bound)}
        whole = dict(bound=bound, life=first + 6 * bound, offsets=level)
        short = dict(whole, life=first + 2, offsets={
            f: o for f, o in level.items() if f < first + 2})
        assert (vp.classify(vp.on_triangle(short), explicit=True)
                == vp.classify(whole, explicit=True))

"""The vibrato's starting phase in a song whose rows follow the player
(`vibrato_phase.OWN_ROWS_EXPLICIT`, `vibrato_phase.SETTLE_LAPS`,
`vibrato_phase.TIE_RUNS`, `row_schedule.FOLD_FOR_ROOM`).

`row_schedule_gap` starts a note's second row 6 or 9 calls after its fetch, so
a class of the free-running triangle needed a chain for each and the wavetable
ran out: of the notes that vibrate, 133 of 242 (Saboteur_II), 399 of 602
(ACE_II) and 69 of 403 (Food_Feud) started in the original's phase.

ACE_II's second lap starts in another phase than its first, and its third where
the second did: the loop is written out twice and the orderlist goes back to
the second copy.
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
from h2g.goatwriter import row_schedule as rs  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402
import h2g.convert as cv  # noqa: E402

M = 3                                       # all three pack at -S3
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
                mp.setattr(rs if hasattr(rs, switch) else vp, switch, value)
            blob = bytes(convert(str(SIDS / name), log=lambda _line: None,
                                 **fidelity._preset_opts(doc, name)))
        _BUILT[key] = (blob, *kept)
    return _BUILT[key]


@needs_corpus
@pytest.mark.parametrize("name, least", [
    ("Saboteur_II.sid", 172), ("ACE_II.sid", 1074), ("Food_Feud.sid", 226)])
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
@pytest.mark.parametrize("name", ["Saboteur_II.sid", "ACE_II.sid",
                                  "Food_Feud.sid"])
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
def test_ace_ii_keeps_its_schedule_by_cutting_the_patterns_anew():
    """The copies two laps need put ACE_II's schedule past the 208 patterns a
    song has; most of them are a few rows long."""
    song, _phased, scheduled, *_rest = _build("ACE_II.sid")
    assert scheduled and len(vp._layout(song)[3]) <= rs._SONG_MAX_PATTERNS
    assert not _build("ACE_II.sid", FOLD_FOR_ROOM=False)[2]


def _lap_notes(blob, sid, det, voice, laps):
    """`voice`'s loop written out `laps` times: what each vibrating note does,
    keyed by its row in the lap, one dict a lap."""
    tracks = list(_tracks(blob))
    start, order = tracks[voice]
    loop = order[order[-1]:-2]
    pats = vp._layout(blob)[3]
    per = sum(rep * len(rows)
              for _i, _p, rep, _t, rows in uv._rows(loop, pats, blob))
    # Two neighbours in one pattern, for an orderlist that holds the laps.
    bodies = [bytes(blob[at:at + rows * 4]) for at, rows in pats]
    short, rest = b"", loop
    while rest:
        a, b = rest[0], rest[1] if len(rest) > 1 else 0xFF
        if max(a, b) < 0xD0 and len(bodies[a]) + len(bodies[b]) <= 4 * 128:
            both = bodies[a][:-4] + bodies[b]
            if both not in bodies:
                bodies.append(both)
            short, rest = short + bytes([bodies.index(both)]), rest[2:]
        else:
            short, rest = short + rest[:1], rest[1:]
    assert len(bodies) <= 0xD0
    long = short * laps + b"\xff\0"
    blob = (blob[:start - 1] + bytes([len(long) - 1]) + long
            + blob[start + len(order):pats[0][0] - 2] + bytes([len(bodies)])
            + b"".join(bytes([len(b) // 4]) + b for b in bodies))
    at, begins = 0, {}
    for i, _p, rep, _t, rows in uv._rows(long, vp._layout(blob)[3], blob):
        for play in range(rep):
            begins[i, play] = at
            at += len(rows)
    out: list = [{} for _ in range(laps)]
    for note in vp.note_phases(blob, sid, det, ties=True):
        ti, i, play, r = note["place"]
        if ti == voice:
            lap, row = divmod(begins[i, play] + r, per)
            out[lap][row] = (note["record"], note["life"], note["offsets"])
    return out


@needs_corpus
def test_ace_iis_loop_goes_back_to_its_second_lap():
    """The player's counter gives the second lap other phases than the first,
    and the third the second's; the file holds the two."""
    _alone, _was, _rows, out1, det = _build("ACE_II.sid", SETTLE_LAPS=False)
    _song, _phased, _sched, out, _det = _build("ACE_II.sid")
    one, two = (next(_tracks(b))[1] for b in (out1, out))
    assert one[-1] == 0 and two[-1] == (len(two) - 2) // 2
    pats = vp._layout(out)[3]
    first, second = (sum(rep * len(rows) for _i, _p, rep, _t, rows
                         in uv._rows(part, pats, out))
                     for part in (two[:two[-1]], two[two[-1]:-2]))
    assert first == second
    sid = load_sid(str(SIDS / "ACE_II.sid"))
    laps = _lap_notes(out1, sid, det, 0, 3)
    assert laps[0].keys() == laps[1].keys() == laps[2].keys()
    other = sum(laps[0][row] != laps[1][row] for row in laps[0])
    print(len(laps[0]), other)
    assert other > len(laps[0]) // 2
    assert laps[1] == laps[2]


@needs_corpus
def test_a_tie_to_its_own_pitch_swings_on_where_the_player_does():
    """The tie's row says a chain in place of its note: back on the note, and
    from the frame the player swings again on every frame its level."""
    song, _phased, _sched, blob, det = _build("ACE_II.sid")
    assert det.tie_marks
    assert not _build("ACE_II.sid", TIE_RUNS=False)[4].tie_marks
    laid = vp.lay_tie_chains(blob, det.tie_marks)
    _records, tables_at, _patterns, pats = vp._layout(laid)
    wtbl, _pulse, _filter, stbl = _tables(laid, tables_at)
    entries = {(ti, i): p for ti, (_off, order) in enumerate(_tracks(laid))
               for i, p, *_rest in uv._rows(order, pats, laid)}
    walked = 0
    for note in vp.note_phases(blob, load_sid(str(SIDS / "ACE_II.sid")), det,
                               ties=True):
        ti, i, _play, r = note["place"]
        cell = pats[entries[ti, i]][0] + r * 4
        if not note["tie"] or laid[cell + 2] != vp.CMD_SETWAVEPTR:
            continue
        assert laid[cell] == vp.GT_REST and blob[cell] != vp.GT_REST
        # From program time -1, `_TIE_CALL`: frame f ends on call 3f + 2.
        got = vp.simulate(wtbl, stbl, laid[cell + 3], note["life"] * M + 1,
                          note["shift"])[M::M]
        assert not any(got[:note["first"] - 1])
        assert all(got[f] == level for f, level in note["offsets"].items()
                   if f >= note["first"])
        walked += 1
    print(walked)
    assert walked == 8


def _body(*notes):
    return bytes(b for n in notes for b in (n, 1, 0, 0)) + b"\xff\0\0\0"


def _heard(patterns, order):
    out, shift = [], 0
    for p in order:
        if p < 0:
            shift = -p - 0xF0
        else:
            out += [(patterns[p][at] + shift, *patterns[p][at + 1:at + 4])
                    for at in range(0, len(patterns[p]) - 4, 4)]
    return out


def test_cutting_the_patterns_anew_plays_the_same_rows():
    patterns = [_body(0x60), _body(0x61, 0x62), _body(0x63), _body(0x64)]
    lists = [([0, 1, 2, 0, 1, 3], 3), ([2, 3], 0), ([-0xF2, 2, 3], 0)]
    was = [_heard(patterns, order) for order, _r in lists]
    tail = [_heard(patterns, order[r:]) for order, r in lists]
    assert rs._fold_plays(patterns, lists, 3)
    assert len(patterns) <= 3
    assert [_heard(patterns, order) for order, _r in lists] == was
    assert [_heard(patterns, order[r:]) for order, r in lists] == tail


@pytest.mark.parametrize("order, restart, limit", [
    ([-0xD2, 0, 1], 0, 1),                  # a repeat is not written out
    ([0, -0xF2, 1], 0, 1),                  # the loop comes back transposed
    ([0, 1], 0, 0)])                        # there is no such room
def test_a_song_that_cannot_be_cut_is_left_alone(order, restart, limit):
    patterns, lists = [_body(0x60), _body(0x61)], [(list(order), restart)]
    was = list(patterns)
    assert not rs._fold_plays(patterns, lists, limit)
    assert patterns == was and lists == [(order, restart)]


@needs_corpus
def test_the_songs_programs_play_the_same_in_fewer_rows():
    """`_fitted`, on the rows the phase pass is given."""
    given: list = []
    fitted = vp._fitted
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(vp, "_fitted", lambda blob, *rest: given.append(
            (blob, fitted(blob, *rest))) or given[-1][1])
        _BUILT.pop(("ACE_II.sid", ()), None)
        _build("ACE_II.sid")
    was, now = given[-1]
    print(vp.wave_rows(was), vp.wave_rows(now))
    assert vp.wave_rows(now) < vp.wave_rows(was) * 2 // 3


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

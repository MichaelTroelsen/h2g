"""`pitch_seq_laps` beside `regrid_phase_passes` (Nineteen).

Nineteen's loop is 11333 frames and the cell bit $10 reads (`$977C`, DEC every
call, reloaded with 2) has a period of three: 11333 mod 3 = 2, so each lap
fetches voice 0's notes on another phase and the third comes round. The loop
was in the file three times already, but as copies `write_regrid_passes` took
of the finished first lap, phases and all: at 600 s, record `$0A` stood over 50
cents off on 4 frames of the first lap and 378 of 382 of the second (v0.5.768,
historical, C:/t/nineteen-pitch-changes-by-record).
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import patterns as P                                # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.goatwriter import CMD_SETTEMPO                      # noqa: E402
from h2g.goatwriter.sfx_rest_click import _sfx_voice_record  # noqa: E402
from h2g.prev_class_firstwave import _layout, prev_class_firstwave  # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PERIOD = 3                      # laps until the cell comes round


def _convert(name="Nineteen.sid", **extra):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, name)
    opts.update(extra)
    log = []
    return bytes(convert_module.convert(str(CORPUS / name), log=log.append,
                                        **opts)), log


@pytest.fixture(scope="module")
def built():
    return _convert(pitch_seq_laps=True, pitch_tie_phase=True)


@needs_corpus
def test_voice_0_is_written_out_ahead_of_the_long_rows(built):
    log = built[1]
    laps = [i for i, m in enumerate(log) if m.startswith("Pitch phase laps")
            and "track 00" in m and "3 laps" in m]
    grid = [i for i, m in enumerate(log) if m.startswith("Re-grid (phase)")]
    assert laps and grid and laps[0] < grid[0]


@needs_corpus
def test_a_laps_notes_have_phases_of_their_own(built):
    """The laps name different patterns, and name different records in the
    rows they share: with the copies of the first lap both were equal."""
    blob = built[0]
    tracks, _i, _w, _t, _p, pats = _layout(blob)

    def named(track):
        end = track.index(0xFF)
        rows, cur = [], 0
        for b in track[track[end + 1]:end]:
            if b >= P.MAX_PATTERNS:
                continue
            start, nrows = pats[b]
            for r in range(nrows):
                note, ins = blob[start + 4 * r], blob[start + 4 * r + 1]
                if note == 0xFF:
                    break
                cur = ins or cur
                rows.append((note, cur))
        return rows

    rows = named(tracks[0])
    n, left = divmod(len(rows), PERIOD)
    assert left == 0
    laps = [rows[i * n:(i + 1) * n] for i in range(PERIOD)]
    assert [x[0] for x in laps[0]] == [x[0] for x in laps[1]]
    for a, b in ((0, 1), (0, 2), (1, 2)):
        assert sum(x != y for x, y in zip(laps[a], laps[b])) > 20


@pytest.mark.parametrize("voices,laps,ok", [
    ({2: 358, 0: 3}, None, False),
    ({2: 358, 0: 3}, {0: 3}, True),      # one stray row, three laps of it
    ({2: 358, 0: 6}, {0: 3}, True),
    ({2: 358, 0: 7}, {0: 3}, False),     # a third one in some lap
    ({2: 358, 1: 3}, {0: 3}, False),     # not the voice written out
])
def test_a_stray_row_is_counted_once_a_lap(voices, laps, ok):
    assert _sfx_voice_record(voices, 2, laps) is ok


def _pairs(near_slide):
    # Row 6 is to be a frame longer; rows 3-12 slide, and the first clean pair
    # of rows is 13.
    pat = []
    for r in range(20):
        pat += [0xBD, 1, *((1, 2) if 3 <= r <= 12 else (0, 0))]
    pats, tracks = [pat + [0xFF, 0, 0, 0]], [[0, 0xFF, 0], [0xFF, 0], [0xFF, 0]]
    P.regrid_phase_tempos(pats, tracks, [3],
                          lambda k, rows: [4 if r == 6 else 3
                                           for r in range(rows)],
                          near_slide=near_slide)
    got = pats[tracks[0][0]]
    return [r for r in range(20) if got[r * 4 + 2] == CMD_SETTEMPO]


def test_a_long_row_inside_a_slide_stays_near_its_place():
    far, near = _pairs(False), _pairs(True)
    assert len(far) == len(near) == 2
    assert abs(near[0] - 6) < abs(far[0] - 6)
    assert 3 < near[0] and near[1] <= 12


@needs_corpus
def test_the_init_frame_of_a_sync_record_shows_the_chips_sync(built, monkeypatch):
    """`42` before `43` only where the note before left sync on the chip."""
    seen = []
    real = convert_module._prev_class_firstwave

    def spy(blob, *a, **kw):
        seen.append((bytes(blob), a, kw))
        return real(blob, *a, **kw)

    monkeypatch.setattr(convert_module, "_prev_class_firstwave", spy)
    _convert(pitch_seq_laps=True, pitch_tie_phase=True)
    blob, args, kw = seen[-1]
    assert kw["sync_from_chip"] is True

    def played(out):
        _tr, at, _w, _t, _p, pats = _layout(out)
        first = {g: out[at + 1 + (g - 1) * 25 + 8]
                 for g in range(1, out[at] + 1)}
        return [first[out[s + 4 * r + 1]] for s, n in pats for r in range(n)
                if out[s + 4 * r] != 0xFF and out[s + 4 * r + 1]]

    kw = {k: v for k, v in kw.items() if k != "sync_from_chip"}
    own = played(prev_class_firstwave(blob, *args, **kw))
    chip = played(prev_class_firstwave(blob, *args, sync_from_chip=True, **kw))
    assert 0x42 in own
    assert chip.count(0x42) < own.count(0x42)


@needs_corpus
def test_a_note_before_a_pattern_of_rests_is_phased(built, monkeypatch):
    """Record $08's 72-frame note, one a lap (`WALK_QUIET_VERIFIED`)."""
    def phased(log):
        line = next(m for m in log if m.startswith("Phased vibrato")
                    and "vibrating note(s)" in m)
        return int(line.split(":", 1)[1].split()[0])

    monkeypatch.setattr(vp, "WALK_QUIET_VERIFIED", vp.OWN_TIE_THROUGH_VERIFIED)
    without = _convert(pitch_seq_laps=True, pitch_tie_phase=True)
    assert phased(built[1]) == phased(without[1]) + PERIOD

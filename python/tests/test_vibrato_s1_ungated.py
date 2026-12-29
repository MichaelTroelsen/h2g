"""The classic vibrato that nothing gates, at one call a frame (Sigma_Seven).

`vibrato_phase._ungated` reads the update behind whose counter the player tests
the slide flag alone (`$81FE LDA $848B,X / BEQ / JMP / LDA note,X`), so the
swing shows from a note's first frame to its last. Pinned here, each against
the bytes or the trace it was read from (C:/t/sigma-seven-pitch-changes-by-
record, historical):

* the shape is Sigma_Seven's and no gated player's;
* the model's counter and direction equal the player's cells on every frame;
* the notes on the re-grid's tempo rows are phased from a record of their own,
  a row the re-grid starts a call late is counted from the player's fetch, and
  the last loop stops with the tune.
"""
import dataclasses
import json
import pathlib
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g import vibrato_s1 as s1                             # noqa: E402
from h2g.goatwriter.constants import (CMD_SETTEMPO, CMD_SETWAVEPTR,  # noqa: E402
                                      GT_MAX_TABLELEN)
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SIGMA = CORPUS / "Sigma_Seven.sid"
needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(), reason="python/tools/siddump-rt not built")


def _read(name="Sigma_Seven.sid"):
    return convert_module._detect_tables(load_sid(str(CORPUS / name)),
                                         lambda *_: None, 0)


def _convert(**extra):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, "Sigma_Seven.sid")
    opts.update(extra)
    lines = []
    out = convert_module.convert(str(SIGMA), log=lines.append, **opts)
    return bytes(out), [ln for ln in lines if ln.startswith("Phased vibrato")]


def _taken(lines):
    assert len(lines) == 1 and "at one call a frame" in lines[0], lines
    return tuple(int(w) for w in lines[0].split(":")[1].split()[:3:2])


@pytest.fixture(scope="module")
def keyed():
    return _convert(vibrato_phase=True)


@needs_corpus
def test_the_ungated_update_is_read_and_a_gated_one_is_not():
    sid, det = _read()
    assert vp._ungated(sid, det)
    assert vp.first_active(sid, det) == vp.EARLY_FIRST_ACTIVE
    assert vp._min_wait(sid, det) is None
    for other in ("Sanxion.sid", "Zoolook.sid", "ACE_II.sid"):
        assert not vp._ungated(*_read(other)), other
    # A compare where the note is read: `LDA $8464,X` spelled `CMP $8464,X`.
    at = sid.data.find(bytes.fromhex("bd8b84f0034c7f82bd6484"))
    assert at > 0
    data = bytearray(sid.data)
    data[at + 8] = 0xDD
    assert not vp._ungated(dataclasses.replace(sid, data=bytes(data)), det)


@needs_corpus
def test_every_vibrating_note_but_one_is_phased(keyed):
    out, lines = keyed
    assert _taken(lines) == (180, 181)
    _instr_at, tables_at, _patt_at, pats = s1._layout(out)
    assert out[tables_at] <= GT_MAX_TABLELEN
    assert len(pats) <= s1.MAX_PATTERNS


@needs_corpus
def test_without_the_verified_name_the_bytes_stay(keyed, monkeypatch):
    monkeypatch.setattr(vp, "EARLY_ONE_CALL_VERIFIED",
                        frozenset({"Sanxion", "Tarzan"}))
    monkeypatch.setattr(vp, "EARLY_VERIFIED",
                        vp.EARLY_VERIFIED - {"Sigma Seven"})
    out, lines = _convert(vibrato_phase=True)
    assert lines == [] and out != keyed[0]
    assert out == _convert(vibrato_phase=False)[0]


def _tempo_notes(out):
    """The records named by the note rows that set the tempo, and the first
    waveform row each runs."""
    instr_at, _t, _p, pats = s1._layout(out)
    recs = instr_at + 1
    return [(out[at + 1], out[recs + (out[at + 1] - 1) * s1._RECORD_LEN
                              + s1._WAVE_AT])
            for a, n in pats for at in range(a, a + 4 * n, 4)
            if s1.GT_FIRST_NOTE <= out[at] <= s1.GT_LAST_NOTE
            and out[at + 1] and out[at + 2] == CMD_SETTEMPO
            and 3 <= out[at + 3] < 0x80]


@needs_corpus
def test_a_note_on_a_tempo_row_takes_a_record_of_its_own(keyed, monkeypatch):
    monkeypatch.setattr(s1, "TEMPO_ROW_VERIFIED", frozenset())
    without, lines = _convert(vibrato_phase=True)
    assert _taken(lines)[0] < 180
    # The tempo stays on its row; the record it names runs another program.
    own = set(_tempo_notes(keyed[0])) - set(_tempo_notes(without))
    was = {r for r, _w in _tempo_notes(without)}
    assert own and not {r for r, _w in own} & was


@needs_corpus
def test_the_last_loop_stops_with_the_tune(keyed):
    """The three tracks park on a silent pattern; the two that end on a phased
    tie carry a `CMD_SETWAVEPTR 0` behind it, the third none."""
    out = keyed[0]
    _i, _t, _p, pats = s1._layout(out)
    pos, stops = s1.HEADER_LEN + 1, []
    for _v in range(3):
        n = out[pos]
        order = out[pos + 1:pos + n + 2]
        rows = [out[pats[p][0] + 4 * r:pats[p][0] + 4 * r + 4]
                for _i2, p, repeat, _tr, rs in s1._uv._rows(order, pats, out)
                for _play in range(repeat) for r in range(len(rs))]
        last = max(q for q, r in enumerate(rows)
                   if s1.GT_FIRST_NOTE <= r[0] <= s1.GT_LAST_NOTE)
        stops.append(sum(r[2] == CMD_SETWAVEPTR and r[3] == 0
                         for r in rows[last:]))
        pos += n + 2
    assert stops == [1, 1, 0]


@needs_corpus
@needs_siddump
def test_the_models_counter_is_the_originals_on_every_frame(monkeypatch):
    seen = {}
    real = vp.note_phases

    def wrap(blob, sid, det, slides=False, trace=None, ties=False):
        seen["trace"] = {}
        seen["notes"] = real(blob, sid, det, slides=slides,
                             trace=seen["trace"], ties=ties)
        seen["sid"], seen["det"] = sid, det
        if trace is not None:
            trace.update(seen["trace"])
        return seen["notes"]

    monkeypatch.setattr(vp, "note_phases", wrap)
    _convert(vibrato_phase=True)
    ctr, dirc = vp._counter_cells(seen["sid"], seen["det"])
    assert (ctr, dirc) == (0x8004, 0x800A)
    cells = [ctr, ctr + 1, ctr + 2, dirc, dirc + 1, dirc + 2]
    text = subprocess.run(
        [str(fidelity.SIDDUMP), str(SIGMA), "-a0", "-t70",
         "-w" + ",".join("%x" % c for c in cells)],
        capture_output=True, text=True, check=True).stdout
    watched = {}
    for line in text.splitlines():
        parts = line.split("|")
        if len(parts) > 7 and parts[1].strip().isdigit():
            watched[int(parts[1])] = [int(x, 16) for x in parts[-2].split()]
    assert len(watched) > 3400
    for v in range(3):
        after = seen["trace"]["after"][v]
        frames = [f for f in after if f in watched]
        assert len(frames) > 3400
        assert not [f for f in frames
                    if (after[f][0], after[f][1] & 0x80)
                    != (watched[f][v], watched[f][3 + v] & 0x80)]


@needs_corpus
def test_a_late_row_is_counted_from_the_players_fetch(monkeypatch):
    """Four of the ties start a call after the player's fetch: their programs
    are the ones the switch moves, and no other's."""
    seen = []
    real = s1._choose

    def spy(offered, segments, table):
        seen.append({(s["v"], s["q"]): s["rows"] for s in segments
                     if s["note"] is not None})
        return real(offered, segments, table)

    monkeypatch.setattr(s1, "_choose", spy)
    _convert(vibrato_phase=True)
    on = seen[-1]
    monkeypatch.setattr(s1, "OWN_START_VERIFIED", frozenset())
    _convert(vibrato_phase=True)
    off = seen[-1]
    assert len(on) == len(off) == 181
    assert sum(on[k] != off[k] for k in on) == 4

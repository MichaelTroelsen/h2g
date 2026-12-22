"""A waveform-$00 two-stage record's second stage writes `$00`, not `$18`.

Trans-Atlantic's record `AD$0A SR$F8`, effect `$14`, plays
`00 00 00 00 11 11 11 11 11 00 ...` on `$D404`: bit $04's block writes the
record's own `+2` (`$00`: gate clear, no waveform, no TEST bit) once its
counter has run out (`LDA $10DB,Y / STA $0D5E,X`, `$0BB1`). Ours wrote `$18`
(triangle + TEST, `_wave_byte(0)`) because `$E0`, Goattracker's "silent
waveform $00", ships as a literal `$00` -- "no wave change" -- unless the
song keeps a wavetable delay (greloc.c:1270-1271, player.s:935-945). Where it
keeps one the tail rows are `$E0` (`goatwriter.zero_wave_tail`).

C:/t/aud-gap-trans-atlantic-balloon-challenge-r2: aud .9590 -> .9597, ctrl
.737 -> .778, wave .936 -> .974; corpus byte-hash moves Trans-Atlantic only.
"""
import json
import pathlib
import sys
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.goatwriter import zero_wave_tail as zwt             # noqa: E402
from h2g.goatwriter.constants import (GT_WAVE_JUMP,          # noqa: E402
                                      WAVE_SILENT_BASE,
                                      WAVE_SILENT_TESTBIT)

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Trans-Atlantic_Balloon_Challenge.sid"


# ---- the rule, on a hand-built table -------------------------------------

def _fixture(delay_in):
    """A one-record song: record 0 (GT 1) is two-stage with `+2` $00 and a
    block `[attack][tail $18][FF stop]`; GT 2 is a second record whose block
    holds a wavetable delay. `delay_in` is the GT number whose block really
    carries it (the other block carries a plain wave)."""
    data = bytearray(64)
    # record 0 at 0: +2 = $00, +7 = $04 ; record 1 at 8: +2 = $11, +7 = $00
    data[7] = 0x04
    data[8 + 2] = 0x11
    sid = SimpleNamespace(data=bytes(data))
    det = SimpleNamespace(effect_two_stage=True, two_stage_wave=1,
                          instr_start=0, instr_stride=8)
    plain = (0x11, 0x00)
    delay = (0x02, 0x00)
    entries = [(0x11, 0x00), (WAVE_SILENT_TESTBIT, 0x00),   # rows 1, 2: record 0
               (GT_WAVE_JUMP, 0x00),                        # row 3: stop
               delay if delay_in == 2 else plain,           # row 4: record 1
               (GT_WAVE_JUMP, 0x00)]                        # row 5: stop
    # GT 1 -> row 1, GT 2 -> row 4 (lead 0, so wave_starts[i] is record i)
    return sid, det, entries, [1, 4]


def _patterns(named):
    """One pattern naming the GT instruments in `named`, one orderlist."""
    rows = []
    for g in named:
        rows += [0x90, g, 0x00, 0x00]
    rows += [0xFF, 0x00, 0x00, 0x00]
    return [rows], [[0x00, 0xFF, 0x00]]


def test_a_reachable_delay_turns_the_tail_into_e0():
    sid, det, entries, starts = _fixture(delay_in=2)
    patterns, tracks = _patterns([1, 2])
    done = zwt.silent_zero_tails(sid, det, 2, entries, starts, 0, tracks,
                                 patterns, True)
    assert done == [2]
    assert entries[1] == (WAVE_SILENT_BASE, 0x00)
    assert entries[0] == (0x11, 0x00), "the attack row is not the tail"


def test_without_two_stage_or_a_delay_the_tail_stays_the_test_bit_byte():
    # `$E0` would ship as a literal `$00` ("no wave change") with no delay.
    sid, det, entries, starts = _fixture(delay_in=None)
    patterns, tracks = _patterns([1, 2])
    assert zwt.silent_zero_tails(sid, det, 2, entries, starts, 0, tracks,
                                 patterns, True) == []
    assert entries[1] == (WAVE_SILENT_TESTBIT, 0x00)
    sid, det, entries, starts = _fixture(delay_in=2)
    assert zwt.silent_zero_tails(sid, det, 2, entries, starts, 0, tracks,
                                 patterns, False) == []
    assert entries[1] == (WAVE_SILENT_TESTBIT, 0x00)


def test_a_delay_only_an_unnamed_record_reaches_does_not_count():
    # gt2reloc counts USED rows, and drop_unnamed_instruments removes GT 2:
    # its delay would leave the packed table without one.
    sid, det, entries, starts = _fixture(delay_in=2)
    patterns, tracks = _patterns([1])
    assert zwt.silent_zero_tails(sid, det, 2, entries, starts, 0, tracks,
                                 patterns, True) == []
    assert entries[1] == (WAVE_SILENT_TESTBIT, 0x00)


# ---- the corpus file --------------------------------------------------------

def _wave_rows(sng):
    song = songview.parse_sng(sng)
    return song, song.tables["WTBL"]


@needs_corpus
def test_trans_atlantic_second_stage_rows_are_e0():
    from h2g.convert import convert
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, NAME)
    assert opts["two_stage"] and opts["pitch_seq"]
    sng = convert(str(CORPUS / NAME), log=lambda m: None, **opts)
    song, wave = _wave_rows(sng)
    zero_two_stage = [i for i in song.instruments if i.name.endswith("-14")]
    assert zero_two_stage, [i.name for i in song.instruments]
    first = zero_two_stage[0]
    row, tail = first.wave_ptr, []
    while wave[row - 1][0] != GT_WAVE_JUMP:
        if wave[row - 1][0] in (WAVE_SILENT_BASE, WAVE_SILENT_TESTBIT):
            tail.append(wave[row - 1][0])
        row += 1
    assert tail, "the record has a second stage"
    assert set(tail) == {WAVE_SILENT_BASE}, [hex(t) for t in tail]


@needs_corpus
def test_trans_atlantic_is_the_only_corpus_file_with_the_signature():
    # A record with effect bit $04, `+2` $00 and the two-stage routine read.
    from h2g.detect import detect
    from h2g.sidfile import load_sid
    hit = []
    for path in sorted(CORPUS.glob("*.sid")):
        try:
            sid = load_sid(str(path))
            det = detect(sid, lambda *a, **k: None)
        except Exception:                                    # noqa: BLE001
            continue
        if not (det.effect_two_stage and det.two_stage_wave >= 0):
            continue
        d = sid.data
        for i in range(det.instr_used):
            base = det.instr_start + i * det.instr_stride
            if base + 7 < len(d) and d[base + 7] & 0x04 and d[base + 2] == 0:
                hit.append(path.name)
                break
    assert hit == [NAME], hit

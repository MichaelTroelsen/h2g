"""Devils_Galop's bit-$02 records fall a high byte a frame and stop at zero.

`$15B5` is Thing_on_a_Spring's every-frame rise with its `INC savehi,X` written
over by the init (`LDA #$DE / STA $15C1`), so `detect.FRAME_FALL_SHAPE` and
`goatwriter/frame_fall.py`. Record 10 reads `1A13 1A13 1913 1813 ... 0113` and
holds `0113`: two frames on the note's own high byte h0, then h0 - 1 steps, at
`$0080` a call and two calls a frame.

The walker below is the wavetable's own loop on the finished song: a delay
entry is current for value + 1 calls, a jump costs none, and a row's
`CMD_SETWAVEPTR` takes effect on the row's first call.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import _detect_tables, convert              # noqa: E402
from h2g.goatwriter import frame_fall                        # noqa: E402
from h2g.goatwriter.constants import (CMD_SETWAVEPTR,       # noqa: E402
                                      GT_FIRST_NOTE, GT_LAST_NOTE,
                                      GT_WAVE_JUMP, WAVECMD_PORTADOWN)
from h2g.sidfile import load_sid                             # noqa: E402
from songview import parse_sng                               # noqa: E402

DEVILS = CORPUS / "Devils_Galop.sid"
THING = CORPUS / "Thing_on_a_Spring.sid"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
ROW_CALLS = 4                    # CMD_SETTEMPO 4, packed at -S2


def _detection(path):
    return _detect_tables(load_sid(str(path)), lambda m: None)[1]


def _convert():
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, DEVILS.name)
    return parse_sng(convert(str(DEVILS), log=lambda m: None, **opts))


def _fall_instruments(song):
    """Instruments whose program is a waveform, a delay and a jump into a run
    of PORTADOWN that ends in a stop."""
    wave = song.tables["WTBL"]
    out = {}
    for ins in song.instruments:
        at = ins.wave_ptr - 1
        if at < 0 or at + 2 >= len(wave):
            continue
        first, hold, jump = wave[at:at + 3]
        if first[0] < 0x10 or not 0 < hold[0] <= 0x0F or jump[0] != GT_WAVE_JUMP:
            continue
        step = jump[1] - 1
        while 0 <= step < len(wave) and wave[step][0] == WAVECMD_PORTADOWN:
            step += 1
        if step > jump[1] - 1 and wave[step] == (GT_WAVE_JUMP, 0):
            out[ins.number] = ins
    return out


def _steps(wave, start, rows, row):
    """PORTADOWN calls the note at `rows[row]` runs, its wavetable pointer
    starting at `start`."""
    ptr, waited, steps = start, 0, 0
    r, call = row, 0
    while r < len(rows) // 4:
        note, _ins, cmd, dat = rows[4 * r:4 * r + 4]
        if call == 0:
            if r > row and GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                break
            if cmd == CMD_SETWAVEPTR:
                ptr, waited = dat, 0
        if ptr:
            left = wave[ptr - 1][0]
            if left <= 0x0F and waited < left:
                waited += 1
            else:
                steps += left == WAVECMD_PORTADOWN
                ptr, waited = ptr + 1, 0
                if wave[ptr - 1][0] == GT_WAVE_JUMP:
                    ptr = wave[ptr - 1][1]
        call += 1
        if call == ROW_CALLS:
            r, call = r + 1, 0
    return steps


def _note_falls(song):
    """{(note byte, PORTADOWN calls)} over the notes of the fall records."""
    heads = _fall_instruments(song)
    out = set()
    for pat in song.patterns:
        for r in range(len(pat) // 4):
            note, ins = pat[4 * r], pat[4 * r + 1]
            if ins in heads and GT_FIRST_NOTE <= note <= GT_LAST_NOTE:
                out.add((note, _steps(song.tables["WTBL"],
                                      heads[ins].wave_ptr, pat, r)))
    return out


@needs_corpus
def test_the_dec_form_is_detected_as_a_fall_not_a_rise():
    det = _detection(DEVILS)
    assert det.frame_fall is True and det.frame_rise is False
    det = _detection(THING)
    assert det.frame_fall is False and det.frame_rise is True


@needs_corpus
def test_record_10_falls_to_high_byte_one_and_no_further():
    # h0 $1A, $15, $3E, $34 from the player's note table: (h0 - 1) frames of
    # $0100, two calls of $0080 each. One call more would be a step past the
    # floor, $3E's and $34's a wrap a few steps later.
    assert _note_falls(_convert()) == {(0x97, 50), (0x94, 40),
                                       (0xA6, 122), (0xA3, 102)}


@needs_corpus
def test_record_12_plays_a_past_table_note_and_keeps_its_program():
    song = _convert()
    names = {ins.name.split(":")[0] for ins in _fall_instruments(song).values()}
    assert names == {"0C"}                              # record 10 alone


@needs_corpus
def test_short_circuited_plan_leaves_the_notes_held(monkeypatch):
    monkeypatch.setattr(frame_fall, "frame_fall_plan",
                        lambda *a, **k: None)
    assert _note_falls(_convert()) == set()

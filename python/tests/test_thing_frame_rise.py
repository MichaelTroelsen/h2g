"""Thing_on_a_Spring's two frequency programs: the every-frame rise and the long
drum's fall.

**Bit $02, `$C2CA`** (`detect.FRAME_RISE_SHAPE`): `LDA savehi,X / BEQ out / INC
savehi,X / STA $D401,Y`, with no duration, ticks-left or counter test. Record 13
(`80 08 41 90 F0 01 E8 02`) climbs one high byte a frame from the note's third
frame (`041B 0439 0548 0648 ... 1A1B`) where ours held the note.

**Bit $01** (`$C28E`): the noise drum falls a high byte a frame until the note's
last unit, and `_drum_entries` writes one depth per record from its median note.
Records 6 and 9 are played at three rows (one step) and six (seven), so the
six-row notes stopped after one. `convert(drum_long_outlast=True)` puts
`drum_long`'s head on them.

A head on a later row of the drum's note does not cost the record its
`drum_pre_onset` release-0: the `$F6` restore has run by then.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import detect                                       # noqa: E402
from h2g.convert import _detect_tables, convert              # noqa: E402
from h2g.goatwriter import drum_pre_onset                    # noqa: E402
from h2g.sidfile import load_sid                          # noqa: E402
from h2g.goatwriter.constants import (CMD_SETWAVEPTR,       # noqa: E402
                                      GT_WAVE_JUMP, WAVECMD_PORTADOWN,
                                      WAVECMD_PORTAUP)
from songview import parse_sng                                # noqa: E402

THING = CORPUS / "Thing_on_a_Spring.sid"
REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _convert(**kw):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, THING.name)
    # drum_fall_loop writes heads of the shape `_outlast_heads` reads.
    return parse_sng(convert(str(THING), log=lambda m: None,
                             **{**opts, "drum_fall_loop": False, **kw}))


def _rise_instruments(song):
    """(AD, SR, speed) of each instrument whose program is a waveform, a hold
    and one PORTAUP looped onto itself."""
    wave = song.tables["WTBL"]
    out = []
    for ins in song.instruments:
        at = ins.wave_ptr - 1
        if at < 0 or at + 3 >= len(wave):
            continue
        first, hold, step, jump = wave[at:at + 4]
        if (step[0] == WAVECMD_PORTAUP and first[0] == 0x41
                and jump == (GT_WAVE_JUMP, ins.wave_ptr + 2)):
            out.append((ins.ad, ins.sr, hold, song.tables["STBL"][step[1] - 1]))
    return out


def _outlast_heads(song):
    """(noise calls, gate-off calls, chain steps) of each `drum_long` head a
    pattern row names."""
    wave = song.tables["WTBL"]
    found = []
    for pat in song.patterns:
        for r in range(0, len(pat) - 3, 4):
            if pat[r + 2] != CMD_SETWAVEPTR:
                continue
            at = pat[r + 3] - 1
            noise = holds = 0
            while wave[at][0] & 0x81 == 0x81 and wave[at][1] == 0x80:
                noise, at = noise + 1, at + 1
            while wave[at][0] in (0x40, 0x80) and wave[at][1] == 0x80:
                holds, at = holds + 1, at + 1
            if not holds or wave[at][0] != GT_WAVE_JUMP:
                continue
            target, n = wave[at][1] - 1, 0
            while wave[target + n][0] == WAVECMD_PORTADOWN:
                n += 1
            if n and wave[target + n][0] == GT_WAVE_JUMP:
                found.append((noise, holds, n))
    return found


@needs_corpus
def test_record_13_rises_a_high_byte_a_frame():
    # -S2: `$0080` a call; four waveform calls (`41`, then a delay of three)
    # hold the note for the player's two unstepped frames.
    assert _rise_instruments(_convert()) == [(0x90, 0xF0, (2, 0x80),
                                              (0x00, 0x80))]


@needs_corpus
def test_devils_galop_writes_dec_over_the_step_and_is_not_matched():
    _sid, det = _detect_tables(load_sid(str(CORPUS / "Devils_Galop.sid")),
                               lambda m: None)
    assert det.can_convert and det.frame_rise is False


@needs_corpus
def test_short_circuited_detection_leaves_the_note_flat(monkeypatch):
    monkeypatch.setattr(detect, "_find_frame_rise", lambda *a: False)
    assert _rise_instruments(_convert()) == []


@needs_corpus
def test_six_row_drums_fall_for_the_note():
    heads = _outlast_heads(_convert(drum_long_outlast=True))
    # Four calls a row, two a frame: (rows - 2) * 4 - 2 calls of $0080 (six,
    # seven and twelve rows), after one call still on the noise tick and two on
    # the gate-off waveform.
    assert set(heads) == {(1, 2, 14), (1, 2, 18), (1, 2, 38)}


@needs_corpus
def test_off_leaves_the_record_its_median_sweep():
    assert _outlast_heads(_convert(drum_long_outlast=False)) == []


def _drum_releases(song):
    """Release nibbles of the noise drum instruments (records 1, 6 and 9)."""
    return {ins.number: ins.sr & 0x0F for ins in song.instruments
            if ins.name.split(":")[0] in ("03", "08", "0B")}


@needs_corpus
def test_outlast_heads_keep_the_pre_onset_release():
    releases = _drum_releases(_convert(drum_long_outlast=True))
    assert releases and set(releases.values()) == {0}


@needs_corpus
def test_without_the_note_row_rule_the_heads_cost_it(monkeypatch):
    walk = drum_pre_onset.pointed_instruments
    monkeypatch.setattr(drum_pre_onset, "pointed_instruments",
                        lambda tracks, patterns, note_rows_only=False:
                        walk(tracks, patterns))
    assert any(_drum_releases(_convert(drum_long_outlast=True)).values())


def test_a_later_row_of_a_note_does_not_point_its_instrument():
    note, later = [0x90, 3, 8, 5], [0xBD, 0, 8, 5]
    plain = [0x90, 3, 0, 0]
    track = [[0, 0xFF, 0]]
    walk = drum_pre_onset.pointed_instruments
    assert walk(track, [plain + later]) == {3}
    assert walk(track, [plain + later], True) == set()
    assert walk(track, [note], True) == {3}

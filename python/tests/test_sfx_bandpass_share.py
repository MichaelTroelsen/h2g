"""`sfx_bandpass_share`: the drum programs split the filter table's prefix rows.

Nineteen's two drum records (`$1F` hat at step -4, and the step -3 record) both
overflow the exact band-pass block (32 and 128 hits at five rows). The prefix
block took every row the later records left, so the hat -- first in the table --
wrote eight hits (41 rows) and the other record got the 7-row spread loop of
`_sfx_bandpass_block`: it writes the note's START cutoff on its first call, which
the player never does, and steps the average (-5 -5 -4 -4) where the player
steps -3. With the table shared evenly each program is four exact hits and the
relative loop, and `cutoff_frame` reads .869 -> .974, `cutoff_sweep` .780 ->
1.006, aud .9391 -> .9421 (historical, -t 180 --sound, v0.5.714 + this change).

The model below is `test_sfx_bandpass_prefix.player`'s, with Nineteen's own
`$D416` immediate for the drum's blip.
"""
import pathlib
import sys

import pytest

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import (FILT_SET_CUTOFF, FILT_SET_PARAMS,  # noqa: E402
                            FILT_STOP, GT_MAX_FILT)
from h2g.goatwriter import filters as _filters               # noqa: E402
from songview import parse_sng                               # noqa: E402
from test_sfx_drum_bandpass import (BP, LP, RES, _shipped,   # noqa: E402
                                    needs_presets, run_filter)

BLIP = 0x60          # Nineteen's drum block: LDA #$60 / STA $D416
PERIOD = 6
CALLS = 2 + 3 * PERIOD


def model(step: int, calls: int = CALLS):
    """(passband, cutoff) of play call n = 1..calls of a drum record struck at
    call 0: the accumulator steps every call from call 2 and the drum's fire
    block overwrites the hit's call (first hit on call 2) with its own blip."""
    signed = step - 256 if step >= 0x80 else step
    out = []
    for n in range(1, calls + 1):
        since = n - 2
        if since >= 0 and since % PERIOD == 0:
            out.append((BP, BLIP))
        else:
            out.append((LP, (0x40 + (n - 1) * signed) & 0xFF))
    return out


def nineteen(share: bool):
    opts = {**_shipped("Nineteen"), "sfx_bandpass_share": share}
    return parse_sng(convert(str(CORPUS / "Nineteen.sid"), log=lambda m: None,
                             **opts))


def drum_programs(song):
    """{filter pointer: (passband, cutoff) per call 1..CALLS} over the drum
    records (effect bit $80) that carry a filter program."""
    rows = song.tables["FTBL"]
    ptrs = {i.filt_ptr for i in song.instruments
            if i.filt_ptr and (i.effect_byte or 0) & 0x80}
    return {p: [(t, c) for t, c, _ in run_filter(rows, p, CALLS)]
            for p in sorted(ptrs)}


def exact_steps(song):
    """Which of the two drum sweeps (-4 hat, -3) some drum program plays frame
    for frame from call 2 on (call 1 is the strike, which holds)."""
    progs = drum_programs(song)
    return {step for step in (0xFC, 0xFD)
            if any(run[1:] == model(step)[1:] for run in progs.values())}


@needs_corpus
@needs_presets
def test_shared_table_plays_both_drum_sweeps_frame_for_frame():
    """SABOTAGE TARGET: `_prefix_share_pool` / the `fair` limit in
    `_filter_entries_once`. Both programs equal the player's over the first
    three periods, and the table is not over its bound."""
    song = nineteen(True)
    assert len(song.tables["FTBL"]) <= GT_MAX_FILT
    assert exact_steps(song) == {0xFC, 0xFD}


@needs_corpus
@needs_presets
def test_unshared_leaves_the_second_record_the_spread_loop():
    """The behaviour the option replaces, so the test above cannot pass for
    the wrong reason: off, the step -3 program is not the player's."""
    song = nineteen(False)
    assert exact_steps(song) == {0xFC}


@needs_corpus
@needs_presets
def test_the_shared_table_is_the_shipped_one_byte_for_byte():
    # v0.5.715: Nineteen ships `sfx_bandpass_share`, so the shipped bytes are
    # the shared table's and differ from the unshared one's.
    shipped = convert(str(CORPUS / "Nineteen.sid"), log=lambda m: None,
                      **_shipped("Nineteen"))
    on = convert(str(CORPUS / "Nineteen.sid"), log=lambda m: None,
                 **{**_shipped("Nineteen"), "sfx_bandpass_share": True})
    off = convert(str(CORPUS / "Nineteen.sid"), log=lambda m: None,
                  **{**_shipped("Nineteen"), "sfx_bandpass_share": False})
    assert shipped == on
    assert shipped != off


@needs_corpus
@needs_presets
def test_sharing_short_circuited_is_the_unshared_table(monkeypatch):
    """With the pool declined the option writes what it was off for, so the
    first test fails exactly when the mechanism is removed."""
    monkeypatch.setattr(_filters, "_prefix_share_pool", lambda *a, **k: None)
    assert exact_steps(nineteen(True)) == {0xFC}


@needs_corpus
@needs_presets
def test_a_file_with_one_prefix_program_is_unmoved():
    """Trans-Atlantic has one drum program on the prefix path: nothing to
    share, so the option must not touch it."""
    opts = _shipped("Trans-Atlantic_Balloon_Challenge")
    path = str(CORPUS / "Trans-Atlantic_Balloon_Challenge.sid")
    assert opts["sfx_drum_bandpass"] is True
    a = convert(path, log=lambda m: None, **opts)
    b = convert(path, log=lambda m: None, **{**opts, "sfx_bandpass_share": True})
    assert a == b


@needs_corpus
@needs_presets
def test_the_option_is_inert_without_the_band_pass():
    opts = {**_shipped("Nineteen"), "sfx_drum_bandpass": False}
    path = str(CORPUS / "Nineteen.sid")
    a = convert(path, log=lambda m: None, **opts)
    b = convert(path, log=lambda m: None, **{**opts, "sfx_bandpass_share": True})
    assert a == b


@needs_corpus
@needs_presets
def test_each_shared_program_loops_back_onto_a_blip_row():
    rows = nineteen(True).tables["FTBL"]
    jumps = [r for r in rows if r[0] == FILT_STOP and r[1]]
    assert len(jumps) >= 2, jumps
    for _, target in jumps:
        assert rows[target - 1] == (FILT_SET_PARAMS | BP, RES)
    unrolled = sum(1 for r in rows if r == (FILT_SET_CUTOFF, BLIP))
    assert unrolled >= 6, unrolled

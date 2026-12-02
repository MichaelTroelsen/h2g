"""A pattern of no musical row is never emitted: the packed player cannot play it.

A stream of exactly `max_len` rows plus its ENDPATT row left the ENDPATT ALONE
as the sliced tail -- the VB original's extra zero-length pattern, which the
track then referenced. gplay.c steps over it in no time. The packed player has
no zero-row pattern: `mt_getnewnote` tests the byte against `FX` before it
tests END (END is only peeked for AFTER a row), so the `$00` ENDPATT reads as
an instrument change to instrument 0 and the bytes after it play as rows.
Instrument 0 loads `mt_inswaveptr-1,0`, the last byte of the SR table beside
it, as its wavetable pointer.

Bangkok_Knights voice 0 plays that pattern ($16, orderlist positions 109 and
114) from 278.9 s: traced on the packed .sid, `mt_chninstr` (`$13DE`) goes
`$09 -> $00` on frame 13951, `mt_chnwaveptr` (`$13C7`) loads `$A9`, and the
voice plays waveforms `$78 $31 $30 $02` the wavetable does not hold, then the
drum program of voices 1/2, to the end of the tune; voices 1 and 2 follow from
280 s. Under `--loop-window` voice-0 `pitch_cents` read .8285 with the pattern
and .9597 without it (figures historical, v0.5.694).

Flash_Gordon subtune 7 voice 0 position 1 named a pattern with NO row at all
(the exact-multiple stream with no ENDPATT row of its own), the same fault.
"""
import json
import pathlib
import sys

from corpus import CORPUS, needs_corpus

PYTHON_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PYTHON_ROOT))

import h2g.convert  # noqa: E402,F401  (import order: patterns <-> goatwriter cycle)
from h2g.patterns import GT_END_ROW, _slice_pattern  # noqa: E402

PRESETS = PYTHON_ROOT.parent / "presets.json"
ROW = [0x60, 1, 0, 0]


def test_a_stream_of_one_full_slice_plus_its_end_is_one_slice():
    # 127 rows then ENDPATT, sliced at 127 rows: the ENDPATT used to be a
    # second, row-less pattern.
    events = ROW * 127 + GT_END_ROW
    slices = _slice_pattern(events, max_len=127 * 4)
    assert slices == [ROW * 127]


def test_the_same_stream_terminated_ends_in_one_end_row():
    events = ROW * 127 + GT_END_ROW
    slices = _slice_pattern(events, max_len=127 * 4, terminate=True)
    assert slices == [ROW * 127 + GT_END_ROW]


def test_every_other_slicing_is_unchanged():
    # short of a slice, and over one with rows to spare in the tail
    assert _slice_pattern(ROW * 5 + GT_END_ROW, max_len=127 * 4) == [ROW * 5 + GT_END_ROW]
    longer = ROW * 130 + GT_END_ROW
    assert _slice_pattern(longer, max_len=127 * 4) == [ROW * 127, ROW * 3 + GT_END_ROW]
    # a stream with no rows at all is still one (END-only) slice
    assert _slice_pattern(GT_END_ROW, max_len=127 * 4) == [GT_END_ROW]
    assert _slice_pattern([], max_len=127 * 4) == [[]]


def _row_less_patterns(sng: bytes):
    """Pattern numbers some orderlist plays that hold no musical row."""
    from songview import parse_sng
    song = parse_sng(sng)
    row_less = {i for i, p in enumerate(song.patterns) if len(p) == 0 or p[0] == 0xFF}
    return sorted({b for track in song.tracks for b in track if b in row_less})


@needs_corpus
def test_bangkok_and_flash_gordon_play_no_row_less_pattern():
    import inspect

    from fidelity import _preset_opts
    from h2g.convert import convert

    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    accepted = inspect.signature(convert).parameters
    for name in ("Bangkok_Knights.sid", "Flash_Gordon.sid"):
        opts = {k: v for k, v in _preset_opts(doc, name).items() if k in accepted}
        sng = convert(str(CORPUS / name), log=lambda m: None, **opts)
        assert _row_less_patterns(sng) == [], name

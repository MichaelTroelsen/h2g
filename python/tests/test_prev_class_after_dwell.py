"""`prev_class_after_dwell`: `prev_class_firstwave` decided on the plays
`pulse_dwell` has written (last-v8-c128-dwell-band-extra-noise-frames).

The pass makes one choice a pattern row, the majority of the row's visits.
With `pulse_dwell` on Last_V8 C128 the song it sees holds rows that are played
behind a noise tail and behind a pulse or triangle tail, so some notes of
voice 1 opened on `$80` where the original still holds `$40` or `$10`: 13
noise frames in 600 s, 3 of them in the first 130.

SABOTAGE TARGET: `class_later` in `convert.py` held False.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.convert import convert  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
SID = CORPUS / "Last_V8_C128_version.sid"
CALLS, LAG = 2, 6                  # play calls a frame, our trace's lag
SECONDS = 130
NOISE = 0x80


@needs_corpus
def test_a_note_opens_on_the_class_its_own_play_holds(tmp_path):
    for tool in (fidelity.SIDDUMP, fidelity.GT2RELOC):
        if not pathlib.Path(tool).exists():
            pytest.skip(f"{tool} not built")
    frames = SECONDS * 50

    def waves(path, **kw):
        voice = fidelity.run_siddump(path, SECONDS, 0, fidelity.SIDDUMP,
                                     **kw)[0]
        return fidelity.register_timeline(voice.wf_events, frames)

    theirs = waves(SID)
    doc = json.loads(PRESETS.read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, SID.name)
    opts.update(pulse_dwell=True, pulse_dwell_tail=True,
                pulse_dwell_tail_band=True)
    invented = {}
    for after in (False, True):
        opts.update(prev_class_after_dwell=after)
        blob = convert(str(SID), log=lambda m: None, **opts)
        work = tmp_path / str(after)
        work.mkdir()
        packed = fidelity.pack_sid(fidelity.legalise_restarts(blob)[0], work,
                                   fidelity.GT2RELOC, CALLS, original=SID)
        ours = waves(packed, calls=CALLS)
        invented[after] = [t for t in range(LAG, frames)
                           if ours[t] & NOISE and not theirs[t - LAG] & NOISE]
    # Frame 3590 is noise in both builds, and in the shipped one without the
    # dwell keys.
    assert sorted(set(invented[False]) - set(invented[True])) == [
        1798, 4358, 5894]
    assert set(invented[True]) <= {3590}

"""`regrid_phase` on Nineteen: rows start on the original's frame, wave/gate follow.

todo.md / task `aud-nineteen-wave-gate-deficit`. Nineteen's row is 6 calls plus
one stalled call every 20 rows (the sequencer gate `goatwriter.step_durations`
reads). Shipped, `regrid` pays that as evenly spread integer pairs per PATTERN
and the attack offsets scatter over 5/6/7/8 frames against the harness's lag of
6: 57% / 58% / 56% of voices 0/1/2's attacks sit on the lag, and the notes that
do not carry 3863 of the 4755 `wave` mismatches (voice 1: 2239 of 2759; voice 2:
1421 of 1682). With `regrid_phase` the same attacks sit on the lag 96-97% of
the time and `wave` .771 -> .912, `gate` .821 -> .858, `gatenf` .874 -> .936,
`otime` .572 -> .966, `aud` .9174 -> .9291 (v0.5.704, `-t 180 --sound`).

The v0.5.663 refusal ("Nineteen: forced regrid_phase lowers wave .771 -> .740")
was measured before the phased vibrato clones (v0.5.690) and the primed-gate
startup read (v0.5.699); it does not hold at v0.5.704.

The option is forced here, not shipped: `presets.json` carries it only after
the adoption step, which also owes `tests/test_output_sha.py` the new sha.
"""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import pytest                                                # noqa: E402

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import CMD_SETTEMPO, step_durations      # noqa: E402
from h2g.patterns import (GT_END_PATTERN, GT_ORDER_RESTART, GT_REPEAT,  # noqa: E402
                          GT_TRANSPOSE_DOWN, MAX_PATTERNS)
from h2g.sidfile import load_sid                             # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Nineteen"


def _convert(**force):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, NAME + ".sid")
    opts.update(force)
    logs = []
    sng = convert(str(CORPUS / (NAME + ".sid")), log=logs.append, **opts)
    return sng, logs


def _row_starts(sng_bytes):
    sng = songview.parse_sng(sng_bytes)
    plays, rep = [], 1
    for b in sng.tracks[0]:
        if b == GT_ORDER_RESTART:
            break
        if GT_REPEAT <= b < GT_TRANSPOSE_DOWN:
            rep = b - GT_REPEAT + 1
        elif b < MAX_PATTERNS:
            plays += [b] * rep
            rep = 1
    starts, frame, tempo = [], 0, None
    for p in plays:
        pat = sng.patterns[p]
        for r in range(len(pat) // 4):
            note, _ins, cmd, dat = pat[r * 4:r * 4 + 4]
            if note == GT_END_PATTERN:
                break
            if cmd == CMD_SETTEMPO and dat < 0x80:
                tempo = dat
            starts.append(frame)
            frame += tempo or 6
    return starts


def _exact_share(starts):
    dur = step_durations(load_sid(str(CORPUS / (NAME + ".sid"))), len(starts))
    ideal = [0]
    for d in dur:
        ideal.append(ideal[-1] + d)
    n = min(len(starts), len(ideal))
    off = [starts[i] - ideal[i] for i in range(n)]
    return sum(1 for x in off if x == 0) / n, max(abs(x) for x in off)


@needs_corpus
def test_rows_start_on_the_originals_frame_with_regrid_phase():
    sng, logs = _convert(regrid_phase=True)
    assert any(m.startswith("Re-grid (phase)") and "compensating" in m
               and " 0 compensating" not in m for m in logs), logs
    share, worst = _exact_share(_row_starts(sng))
    assert share >= 0.90, (share, worst)


@needs_corpus
def test_rows_scatter_without_regrid_phase():
    share, worst = _exact_share(_row_starts(_convert(regrid_phase=False)[0]))
    assert share <= 0.60 and worst >= 2, (share, worst)

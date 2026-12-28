"""The gate is off before a note for as long as the original's player keeps it
off, because the SID starts the note's swell on the clock of the gate FALL.

The envelope's rate counter is 15 bits wide, is never reset, and is compared
for equality. A note's decay leaves it above the release period, so after the
gate falls it runs on to its wrap, 32768 cycles = 33.3 ms, and nothing moves
until then. A gate that rises inside that time waits for the same wrap: the
swell begins 33 ms after the fall whenever the rise comes.

Mozart's player clears the gate one frame before each note (`$D404` = `$40` at
call 5, `$41` at call 6), so its attack starts 13.3 ms after the rise. At -S2
our gate fell three calls before it, not two: 3.3 ms after the rise, 10 ms
early on every note of every voice. The third call is the note-init call that
`gate_off_firstwave_instruments` spends with the gate clear, and
`aligned_firstwave` takes it back off the gatetimer.

The other three are off for two frames, 40 ms, and ours was three calls, 30 ms.
There the wrap comes 7 ms before the original's rise, the release lets the note
go and the next one swells from an envelope at 0-6; ours rose inside the wrap
and swelled from the level the last note had left (median 71-170 on their voices
0 and 2).
The gatetimer's default bound of half a row was the limit, and
`max_hard_restart` lifts it.

An envelope model on both players' cycle-exact `$D404`-`$D406` writes gives
these figures; siddump sees the gap itself, which is what is pinned here.
"""
import json
import os
import pathlib
import sys
from collections import Counter

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from corpus import CORPUS, needs_corpus  # noqa: E402

import fidelity  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[2]
SECONDS = 20
OFF = {"aligned_firstwave": False, "max_hard_restart": False}
# song -> (its keys, the original's gap in frames, our gap in calls without)
ADOPTED = {
    "Mozart": ({"aligned_firstwave": True}, 1, 3),
    "Devils_Galop": ({"max_hard_restart": True}, 2, 3),
    "Master_of_Magic": ({"max_hard_restart": True}, 2, 3),
    "Star_Paws": ({"max_hard_restart": True}, 2, 3),
    "Thing_on_a_Spring": ({"max_hard_restart": True}, 2, 3),
}

needs_tools = pytest.mark.skipif(
    not (os.path.exists(fidelity.SIDDUMP)
         and os.path.exists(fidelity.GT2RELOC)
         and fidelity.supports_calls_per_frame(fidelity.SIDDUMP)),
    reason="siddump-rt or gt2reloc not built")


def _doc() -> dict:
    path = os.environ.get("H2G_PRESETS_UNDER_TEST") or str(ROOT / "presets.json")
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def _gaps(trace, rows: int) -> Counter:
    """How long the gate was off before each rise, in the trace's own rows."""
    out: Counter = Counter()
    for voice in trace:
        fall = None
        wave = fidelity.register_timeline(voice.wf_events, rows)
        for i in range(1, rows):
            if wave[i - 1] & 1 and not wave[i] & 1:
                fall = i
            elif wave[i] & 1 and not wave[i - 1] & 1 and fall is not None:
                out[i - fall] += 1
    return out


def _our_gap(name: str, work: pathlib.Path, **override) -> int:
    from h2g.convert import convert
    doc = _doc()
    sid = name + ".sid"
    mult = fidelity._preset_multiplier(doc, sid)
    opts = dict(fidelity._preset_opts(doc, sid), **override)
    sng, _ = fidelity.legalise_restarts(
        bytes(convert(str(CORPUS / sid), log=lambda m: None, **opts)))
    work.mkdir()
    packed = fidelity.pack_sid(sng, work, fidelity.GT2RELOC, mult,
                               original=CORPUS / sid)
    assert packed is not None and packed.exists()
    # calls=1: one row is one play call.
    ours = fidelity.run_siddump(packed, SECONDS * mult, 0, calls=1)
    return _gaps(ours, SECONDS * mult * 50).most_common(1)[0][0]


@needs_corpus
@needs_tools
@pytest.mark.parametrize("name", sorted(ADOPTED))
def test_the_gate_is_off_for_the_originals_time(name, tmp_path):
    keys, frames, without = ADOPTED[name]
    orig = fidelity.run_siddump(CORPUS / (name + ".sid"), SECONDS, 0)
    top, count = _gaps(orig, SECONDS * 50).most_common(1)[0]
    assert top == frames and count > 40
    mult = fidelity._preset_multiplier(_doc(), name + ".sid")
    assert _our_gap(name, tmp_path / "off", **OFF) == without
    assert without != frames * mult
    assert _our_gap(name, tmp_path / "on", **dict(OFF, **keys)) == frames * mult


@needs_corpus
@pytest.mark.parametrize("name", sorted(ADOPTED))
def test_the_shipped_entry_carries_the_keys(name):
    entry = _doc()["songs"][name + ".sid"]
    for key, value in ADOPTED[name][0].items():
        assert entry.get(key) == value, (name, key)

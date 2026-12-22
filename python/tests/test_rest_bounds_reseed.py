"""The per-record-bounds player reseeds its pulse on a REST; ours ran on.

W_A_R_Preview (the `aud` gap +.0114 to the register-exact replay floor, 180 s,
`aligned_firstwave` shipped): the hybrid replay (4 sub-frame calls a frame, every
register the original's except the named family) put the largest piece on voice
0's pulse width, and 150-178 s of it in a stretch where every voice is gated
off and the render is the SID's own waveform leakage, `rms .002`: the original
sweeps 128 -> 3536 in 48 a frame and starts over at each 72-frame rest, ours
bounced between $CE0 and $F20 for the whole stretch.

The rest is status bit 6; the player's BVS target (`$0931 DEC $0CF0,X`) falls
straight into the note tail whose gate is `$0947 LDA $0D32 / BMI $0981`, so
with bit 7 of that shared cell clear (all 78 rests of this file's 180 s, hooked
in an emulator: 40 on voice 0, 18 on voice 1, 20 on voice 2) it reloads the
record's width, AD/SR and direction up (`$094C-$097A`). A Goattracker KEYOFF
clears the gate and nothing else, so the pulse program kept running.

`rest_bounds_reseed` (per song, off by default) writes `CMD_SETPULSEPTR` on the
KEYOFF row of a sweeping record, or inside the rest's wavetable block where the
row's command column already names one (`rest_wave_restart`, `rest_two_stage`).

Own file, per the optimistic-merge rule: it reads no shared fixture.
"""
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from corpus import CORPUS, needs_corpus  # noqa: E402

NAME = "W_A_R_Preview.sid"
CMD_SETPULSEPTR, GT_KEYOFF, WAVECMD_BASE = 9, 190, 240

# The files whose bit-6 rest falls straight into the bounds engine's reseed
# gate (`rest_reaches_bounds_reseed`), over all 95 corpus files.
SIGNATURE = [
    "Chain_Reaction.sid", "Deep_Strike.sid", "Delta.sid",
    "Delta_Mix-E-Load_loader.sid", "Dragons_Lair_Part_II.sid",
    "Flash_Gordon.sid", "Food_Feud.sid", "Knucklebusters.sid",
    "Lightforce.sid", "Sigma_Seven.sid", "Tarzan.sid", "Thanatos.sid",
    "W_A_R.sid", "W_A_R_Preview.sid", "Zoolook.sid"]


def _presets() -> dict:
    root = pathlib.Path(__file__).resolve().parents[2]
    path = os.environ.get("H2G_PRESETS_UNDER_TEST") or str(root / "presets.json")
    return json.load(open(path))


def _song(**override):
    import fidelity
    import songview
    from h2g.convert import convert

    opts = dict(fidelity._preset_opts(_presets(), NAME))
    opts.update(override)
    logs = []
    sng = convert(str(CORPUS / NAME), log=logs.append, **opts)
    return songview.parse_sng(sng), logs


def _reseeds(song) -> dict:
    """{'pattern': KEYOFF rows carrying CMD_SETPULSEPTR, 'wave': wavetable
    CMD_SETPULSEPTR rows}."""
    rows = 0
    for pat in song.patterns:
        for r in range(0, len(pat) - 3, 4):
            if pat[r] == GT_KEYOFF and pat[r + 2] == CMD_SETPULSEPTR:
                rows += 1
    wave = sum(1 for left, _right in song.tables["WTBL"]
               if left == WAVECMD_BASE + CMD_SETPULSEPTR)
    return {"pattern": rows, "wave": wave}


@needs_corpus
def test_the_rest_reaches_the_reseed_gate_in_exactly_the_files_censused():
    from h2g import detect as D
    from h2g.goatwriter.rest_reseed import rest_reaches_bounds_reseed
    from h2g.sidfile import load_sid

    has = []
    for path in sorted(CORPUS.glob("*.sid")):
        sid = load_sid(str(path))
        if rest_reaches_bounds_reseed(sid, D.detect(sid, lambda m: None)):
            has.append(path.name)
    assert has == SIGNATURE


@needs_corpus
def test_the_option_writes_a_pulse_reseed_on_the_rests_and_off_writes_none():
    off, _ = _song(rest_bounds_reseed=False)
    on, logs = _song(rest_bounds_reseed=True)
    assert _reseeds(off) == {"pattern": 0, "wave": 0}
    got = _reseeds(on)
    # 17 KEYOFF rows of the sweeping records (over 19 orderlist positions) and
    # the one wave block (the two-stage record's) that names a pulse.
    assert got == {"pattern": 17, "wave": 1}, got
    assert any(m.startswith("Rest pulse reseed") for m in logs), logs


@needs_corpus
def test_a_wave_block_reseeds_one_call_after_the_row_not_in_the_holds_place():
    """The block's command row follows the hold and costs a call of its own:
    one call early the sampled sweep's turns land a half step off and voice 2's
    `pul` fell 3842 -> 3570 against the original's 3842."""
    on, _ = _song(rest_bounds_reseed=True)
    off, _ = _song(rest_bounds_reseed=False)
    wt = on.tables["WTBL"]
    at = [i for i, (left, _r) in enumerate(wt)
          if left == WAVECMD_BASE + CMD_SETPULSEPTR]
    assert at
    for i in at:
        assert i > 0 and wt[i - 1][0] <= 0x0F, (i, wt[i - 1:i + 1])
    # exactly the command rows were added to the table
    assert len(wt) - len(off.tables["WTBL"]) == len(at)


@needs_corpus
def test_the_entry_in_presets_turns_it_on_for_w_a_r_preview():
    """Fails on a presets.json without `"rest_bounds_reseed": true` for this
    song (the tree before the adoption); `H2G_PRESETS_UNDER_TEST` points the
    test at another presets file."""
    entry = _presets()["songs"][NAME]
    assert entry.get("rest_bounds_reseed") is True, entry
    assert _reseeds(_song()[0]) == {"pattern": 17, "wave": 1}

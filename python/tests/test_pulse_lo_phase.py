"""`pulse_lo_phase`: the plain accumulate pulse engine's PHASE (goatwriter.lo_phase).

Master_of_Magic's note fetch only COPIES the instrument record's pulse width to
the SID (`$C128 LDA $C427,X / STA $D402,Y`); the record's low byte is stored
by the accumulate block alone (`$C216 LDA $C427,Y / ADC $C40E / STA $C427,Y`).
So a note opens on the width the sweep had reached, and the record is shared by
the voices sounding it. Record 3 (rate $10) opens 277 notes of voice 2 on
sixteen widths in 180 s; the shipped program opened every one on $110.

MEASURED (aud-gap-master-of-magic, fidelity.py -t 180 --presets <copy with
`pulse_lo_phase`> --sound --baseline build/fidelity.json): Master_of_Magic aud
.9442 -> .9513, Gerry_the_Germ .9345 -> .9406, Zoids .9423 -> .9431, and no
printed column on any of the three falls. The plan opens on the original's
exact width at the attack on 55/55 (voice 0) and 260/260 (voice 2) notes of
Master_of_Magic's record 3, paired by note against its siddump trace.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_pulse_phase import (_corpus_and_presets,  # noqa: E402
                              _play_pulse_table, _NOTE_NAMES)

from h2g.goatwriter import PulseLoSim, lo_params, lo_phase_block  # noqa: E402


# --------------------------------------------------------------------------
# The model and the table, with no corpus
# --------------------------------------------------------------------------

def test_the_sim_adds_the_rate_to_the_low_byte_alone():
    sim = PulseLoSim(0x1F0, 0x10)
    sim.advance(1)
    assert sim.width == 0x100            # wrapped inside the byte, no carry
    sim.advance(3)
    assert sim.width == 0x130
    sim.advance(2, skip_first=True)      # the fetch tick does not step it
    assert sim.width == 0x140
    assert sim.clone().width == 0x140 and sim.phase() == (0x140, +1)


def _widths(width: int, rate: int, ticks: int) -> list:
    out, lo = [], width & 0xFF
    for _ in range(ticks):
        out.append((width & 0xF00) | lo)
        lo = (lo + rate) & 0xFF
    return out


@pytest.mark.parametrize("multiplier", [1, 2, 3])
@pytest.mark.parametrize("rate,seed", [(0x10, 0x110), (0x18, 0x1A0),
                                        (0x07, 0x180), (0x40, 0x2C0)])
def test_every_phase_entry_plays_the_players_widths_on_the_first_call_of_a_tick(
        rate, seed, multiplier):
    """Each entry the block indexes plays, from its own width and over 200
    ticks (wraps included), the width the player's accumulator holds on the
    FIRST call of each of our `multiplier` calls a tick -- and never leaves
    the byte's band in between (the carry is the player's to drop)."""
    want = {(0x100 | lo, +1) for lo in range(0, 256, 5)} | {(seed, +1)}
    want = {((seed & 0xF00) | (w & 0xFF), d) for (w, d) in want}
    rows, index = lo_phase_block(0, 1, want, seed, rate, multiplier)
    ticks = 200
    for (num, w, d), at in index.items():
        got = _play_pulse_table(rows, at, ticks * multiplier)
        assert got[::multiplier] == _widths(w, rate, ticks), (hex(w), rate)
        assert all(x >> 8 == w >> 8 for x in got), (hex(w), rate, multiplier)


def test_a_phase_that_is_a_wrap_target_shares_its_segment():
    rows, index = lo_phase_block(10, 1, {(0x100, +1), (0x130, +1)}, 0x110,
                                 0x10, 2)
    # 0x100 is where every wrap lands: one segment, entered by name and by jump
    assert index[(1, 0x100, +1)] == 11
    jumps = [r for r in rows if r[0] == 0xFF]
    assert all(11 <= j[1] < 11 + len(rows) for j in jumps)


# --------------------------------------------------------------------------
# The reading, on the corpus
# --------------------------------------------------------------------------

def _master():
    corpus, doc = _corpus_and_presets()
    path = corpus / "Master_of_Magic.sid"
    if not path.exists():
        pytest.skip("Master_of_Magic not in the corpus here")
    from h2g import detect, sidfile
    sid = sidfile.load_sid(str(path))
    return path, doc, sid, detect.detect(sid, lambda *_: None)


def test_the_zero_vibrato_byte_record_is_the_exact_one():
    """`ASL ASL ASL / TAY ... LDA rec+5,Y / STA / BEQ pulse-block` leaves the
    carry clear for a record whose +5 is zero (record 3, rate $10) and runs the
    vibrato loop -- carry unmodelled -- for one that has a byte (record 12)."""
    _, _, sid, det = _master()
    assert det.pulse_lo_base >= 0 and not det.pulse_lo_fold
    assert det.pulse_lo_skip_field == 5
    assert lo_params(sid, det, 3, 2) == (0x110, 0x10)
    assert lo_params(sid, det, 12, 2) is None          # +5 = 1: vibrato
    assert lo_params(sid, det, -1, 2) is None and lo_params(sid, det, 99, 2) is None


def test_the_folded_and_the_track_gated_players_are_declined():
    corpus, doc = _corpus_and_presets()
    from h2g import detect, sidfile
    for name in ("Chimera.sid", "Rasputin.sid"):
        if not (corpus / name).exists():
            pytest.skip(f"{name} not in the corpus here")
        sid = sidfile.load_sid(str(corpus / name))
        det = detect.detect(sid, lambda *_: None)
        assert all(lo_params(sid, det, i, 1) is None
                   for i in range(det.instr_used)), name


def _convert(path, doc, **kw):
    import fidelity
    from h2g.convert import convert
    opts = fidelity._preset_opts(doc, "Master_of_Magic.sid")
    opts.update(kw)
    return convert(str(path), log=lambda m: None, **opts)


def test_the_option_needs_pulse_phase_and_is_off_by_default():
    path, doc, _, _ = _master()
    # v0.5.718: Master_of_Magic ships `pulse_lo_phase`, so "off" is forced
    # here and the shipped bytes are the option's.
    assert doc["songs"]["Master_of_Magic.sid"].get("pulse_lo_phase") is True
    assert _convert(path, doc) == _convert(path, doc, pulse_lo_phase=True)
    base = _convert(path, doc, pulse_lo_phase=False)
    assert _convert(path, doc, pulse_lo_phase=False) == base
    assert _convert(path, doc, pulse_phase=False, pulse_lo_phase=True) == \
        _convert(path, doc, pulse_phase=False)
    assert _convert(path, doc, pulse_lo_phase=True) != base


def test_the_option_lays_sixteen_phases_for_record_three():
    path, doc, _, _ = _master()
    logs: list = []
    import fidelity
    from h2g.convert import convert
    opts = fidelity._preset_opts(doc, "Master_of_Magic.sid")
    convert(str(path), log=logs.append, **{**opts, "pulse_lo_phase": True})
    assert any("instrument 4: the accumulate engine's 16 phase(s) laid as "
               "48 table row(s)" in m for m in logs), logs


def _exact_lo(name: str, seconds: int, group: int, instrs: set) -> dict:
    """{voice: (exact, paired)} over the notes of `instrs`: the plan's width at
    the attack against the original's siddump, paired by note name
    (test_pulse_phase._exact_widths' pairing)."""
    import difflib
    import fidelity as F
    from h2g import convert as C
    from h2g import patterns as P
    corpus, doc = _corpus_and_presets()
    if not Path(F.SIDDUMP).exists():
        pytest.skip("siddump not available here")
    kw = F._preset_opts(doc, name)
    kw.update(pulse_phase=True, pulse_lo_phase=True)
    cap: dict = {}
    real = C.collect_pulse_phases

    def walk(pats, tracks, *a, **k):
        r = real(pats, tracks, *a, **k)
        if "plan" not in cap:
            cap.update(patterns=pats, tracks=[list(t) for t in tracks], plan=r)
        return r
    C.collect_pulse_phases = walk
    try:
        C.convert(str(corpus / name), log=lambda m: None, **kw)
    finally:
        C.collect_pulse_phases = real
    wd = Path(tempfile.mkdtemp(prefix="lo_exact_"))
    try:
        local = wd / "o.sid"
        shutil.copyfile(corpus / name, local)
        cal, _ = F.table_calibration(corpus / name, F._preset_opts(doc, name))
        trace = F.run_siddump(local, seconds, F.resolve_subtune(corpus / name, "auto"),
                              F.SIDDUMP, cal)
    finally:
        shutil.rmtree(wd, ignore_errors=True)
    nf = seconds * 50
    planned = {(ti, pos, r): ph for ti, pos, rows in cap["plan"][1]
               for r, ph in rows.items()}
    out = {}
    for v in range(3):
        ti = 3 * group + v
        notes, live, trans = [], 0, 0
        for pos, b in enumerate(cap["tracks"][ti]):
            if b == P.GT_ORDER_RESTART:
                break
            if P.GT_TRANSPOSE_DOWN <= b < P.GT_ORDER_RESTART:
                trans = b - P.GT_TRANSPOSE_UP
                continue
            if b >= P.MAX_PATTERNS or b >= len(cap["patterns"]):
                continue
            pat = cap["patterns"][b]
            for r, kind, instr in P._phase_note_rows(pat, live, {}):
                if instr:
                    live = instr
                if kind != "note" or pat[4 * r + 2] == P.CMD_TONEPORTA:
                    continue
                n = pat[4 * r] - P.GT_FIRSTNOTE + trans
                notes.append((f"{_NOTE_NAMES[n % 12]}{n // 12}",
                              planned.get((ti, pos, r)), live))
        t = F.register_timeline(trace[v].pulse_events, nf)
        orig = [(t[f], trace[v].attacks[k])
                for k, f in enumerate(trace[v].attack_frames) if f + 1 < nf]
        sm = difflib.SequenceMatcher(None, [n for n, _, _ in notes],
                                     [o[1] for o in orig], autojunk=False)
        pairs = [(notes[m.a + k][1], orig[m.b + k][0])
                 for m in sm.get_matching_blocks() if m.size >= 8
                 for k in range(m.size)
                 if notes[m.a + k][1] is not None and notes[m.a + k][2] in instrs]
        if pairs:
            out[v] = (sum(w == ph[1][0] for ph, w in pairs), len(pairs))
    return out


def test_the_plan_opens_on_the_originals_width_paired_by_note():
    """Master_of_Magic record 3 (instrument 4 under compact instruments): every
    paired note, both voices that sound it. A change to the sim's step, its
    fetch tick or the walk's clock moves it."""
    assert _exact_lo("Master_of_Magic.sid", 180, 0, {4}) == {0: (55, 55),
                                                             2: (260, 260)}

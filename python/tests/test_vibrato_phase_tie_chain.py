"""The tied segment of Delta_Mix-E-Load_loader's phased notes as a class of its
own (h2g.vibrato_phase, `TIE_CHAINS`, `tie_chains`).

The note is held 32 rows and tied to the same pitch for 32 more. The tie row's
`CMD_TONEPORTA` (data 0) stays the voice's command until a row with none runs
its tick 0 and every call that runs no wavetable command ends in
`cptr->freq = targetfreq`, so after the tie the clone's loop shows nothing, and
then swings about the base where the original's swing resumes at its counter's
offset (a fetch frame steps none of it): the second segment's centre sat a few
depths off on most laps, 3118 of voice 1's 4558 second-segment frames over 20
cents (C:/t/delta-mix-tied-segment-phase-class, `-t 180 --presets --sound`,
v0.5.729, historical). The row after the tie (free: it only clears the
portamento) is left alone, and the row after that carries a
`CMD_SETWAVEPTR` to a chain: a waveform row on the note (the base), the move to
the original's offset on the frame it shows on, the delay to the same call of
the next frame and a jump into the record's shared loop at the cycle row of the
original's next step.

What is pinned:

* where the chain sits (the pattern copies of every phased tied note);
* what it does, run through a reading of the wavetable independent of
  `vp.simulate`, against the counter model's offsets on every frame from the
  frame it lands on (the frame fit and the call before the anchor are the
  constants below, read off the file);
* that the packed song's second segment then agrees with the original's, frame
  by frame, over the laps the first 60 s hold (siddump, voice 0 and 1).
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
import songview                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import convert as convert_module                    # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
DELTA_MIX = CORPUS / "Delta_Mix-E-Load_loader.sid"
ROW, M = 33, 10          # calls a row takes (tempo $21), calls a frame
PORTAUP, PORTADOWN = 0xF1, 0xF2
CMD_TONEPORTA, CMD_SETWAVEPTR = 3, 8
UNIT = {0: 19, 1: 125}   # the player's swing step on voice 0's and 1's notes

needs_siddump = pytest.mark.skipif(
    not pathlib.Path(fidelity.SIDDUMP).exists(),
    reason="no siddump on this machine (tools/siddump-rt, see its README)")
needs_gt2reloc = pytest.mark.skipif(
    not pathlib.Path(fidelity.GT2RELOC).exists(),
    reason="no gt2reloc on this machine")


def _opts():
    doc = json.load(open(REPO_ROOT / "presets.json"))
    return doc, fidelity._preset_opts(doc, DELTA_MIX.name)


def _build():
    """`(sng bytes, the notes `note_phases` named on the unrolled blob)`."""
    _doc, opts = _opts()
    opts["vibrato_phase"] = True
    caught = []
    real = vp.note_phases

    def spy(*a, **k):
        out = real(*a, **k)
        caught.append(out)
        return out

    vp.note_phases = spy
    try:
        blob = convert_module.convert(str(DELTA_MIX), log=lambda m: None,
                                      **opts)
    finally:
        vp.note_phases = real
    return bytes(blob), caught[-1]


@pytest.fixture(scope="module")
def built():
    return _build()


def _chains(blob, notes):
    """`[(voice, lap, tie row, pattern, chain row, note)]` for every phased
    note the final song's patterns start a chain for."""
    song = songview.parse_sng(blob)
    out = []
    for n in notes:
        t2 = n.get("tie2")
        if t2 is None:
            continue
        ti, i, _play, _r = n["place"]
        v = ti % 3
        p = song.tracks[ti][i]
        rows = song.patterns[p]
        r = n["tie_place"][3]
        cmds = [(rows[q * 4 + 2], rows[q * 4 + 3]) for q in (r, r + 1, r + 2)]
        out.append((v, i, r, p, cmds, n))
    return song, out


def _swing(song, chain, voice, calls):
    """The offset in depths about the note after each of `calls` play calls
    of the wavetable program at 1-based row `chain`, from the call its
    `CMD_SETWAVEPTR` runs on: gplay.c's wavetable loop read again here. A
    delay row `d` holds `d + 1` calls, `$FF` jumps for free, a waveform row on
    note +0 puts the pitch back on the note, `$F1`/`$F2` add or take the
    speed-table entry (absolute, in units of the swing step)."""
    wtbl, stbl = song.tables["WTBL"], song.tables["STBL"]
    unit = UNIT[voice]
    ptr, wait, pos, out = chain, 0, 0, []
    for _ in range(calls):
        left, right = wtbl[ptr - 1]
        if left <= 0x0F:
            if left != wait:
                wait += 1
                out.append(pos)
                continue
        elif left in (PORTAUP, PORTADOWN):
            hi, lo = stbl[right - 1]
            move = ((hi << 8) | lo) // unit
            pos += move if left == PORTAUP else -move
        elif left < 0xE0 and right == 0:
            pos = 0
        else:
            raise AssertionError((ptr, left, right))
        wait = 0
        ptr += 1
        if wtbl[ptr - 1][0] == 0xFF:
            ptr = wtbl[ptr - 1][1]
        out.append(pos)
    return out


@needs_corpus
def test_the_frame_fit_is_the_one_phase_that_holds_for_every_row():
    """`ROW` calls a row and a first row on the third call of its frame put
    every row of the original's clock on the frame it fetches (the lap is
    211.2 frames, the original's extra frames fall elsewhere than a flat 3.3
    a row), for 2 of the 10 phases only: the one `tie_chains` fits."""
    from h2g.sidfile import load_sid
    sid = load_sid(str(DELTA_MIX))
    frames = vp.row_frames(vp._clock_cells(sid, 0), 1300, None)
    fits = [c for c in range(M)
            if all((ROW * i + c) // M == frames[i] - frames[0]
                   for i in range(1300))]
    assert fits == [2], fits


@needs_corpus
def test_every_phased_tied_note_has_a_chain_two_rows_after_the_tie(built):
    blob, notes = built
    song, chains = _chains(blob, notes)
    assert len(chains) == 40
    for v, lap, r, _p, cmds, _n in chains:
        tie, clear, point = cmds
        assert tie[0] == CMD_TONEPORTA and tie[1] == 0, (v, lap, cmds)
        assert clear == (0, 0), (v, lap, cmds)
        assert point[0] == CMD_SETWAVEPTR and point[1], (v, lap, cmds)
        first = song.tables["WTBL"][point[1] - 1]
        # a waveform row on the note: the base the move is from
        assert 0x10 < first[0] < 0xE0 and first[1] == 0, (v, lap, first)


@needs_corpus
def test_without_the_chains_no_tie_row_is_followed_by_a_pointer(monkeypatch):
    """The negative control."""
    monkeypatch.setattr(vp, "TIE_CHAINS", False)
    blob, notes = _build()
    _song, chains = _chains(blob, notes)
    assert chains and all(c[4][2] == (0, 0) for c in chains)


@needs_corpus
def test_the_chain_is_the_originals_offset_on_every_frame_from_where_it_lands(
        built):
    blob, notes = built
    song, chains = _chains(blob, notes)
    checked = 0
    for v, lap, _r, _p, cmds, note in chains:
        t2 = note["tie2"]
        # the tie row's anchor, the pointer's row two on: the chain's first
        # row runs on the call before that row's anchor (the gate rise a
        # row's fit anchors is the call after its tick 0)
        c_tie = ROW * t2["idx"] + 2
        assert c_tie // M == t2["rel"]
        e0 = ROW * (t2["idx"] + 2) + 2 - 1
        swing = _swing(song, cmds[2][1], v, 40 * M)
        by_frame = {}
        for n, pos in enumerate(swing):
            by_frame[(e0 + n) // M - c_tie // M] = pos
        land = (e0 + 1) // M - c_tie // M
        offs = t2["offsets"]
        for j in range(land, land + 30):
            assert by_frame[j] == offs[j], (v, lap, j, by_frame[j], offs[j])
            checked += 1
    assert checked == 40 * 30


def _lap_mismatches(sid_path, seconds, tmp_path):
    """Per voice, the number of second-segment frames after the chain's
    landing (j 8 .. 100 of a lap) whose pitch is over 20 cents off, over the
    laps of the first `seconds`, and how many were read."""
    import math
    doc, opts = _opts()
    opts["vibrato_phase"] = True
    blob = convert_module.convert(str(sid_path), log=lambda m: None, **opts)
    m = doc["songs"][sid_path.name]["multiplier"]
    packed = fidelity.pack_sid(bytes(blob), tmp_path, fidelity.GT2RELOC, m,
                               original=sid_path)
    assert packed is not None and packed.exists()
    orig = fidelity.run_siddump(sid_path, seconds, 0, exe=fidelity.SIDDUMP)
    ours = fidelity.run_siddump(packed, seconds, 0, exe=fidelity.SIDDUMP,
                                calls=m)
    n = seconds * 50
    out = []
    for v in (0, 1):
        fo = fidelity.register_timeline(orig[v].freq_events, n)
        fu = fidelity.register_timeline(ours[v].freq_events, n)
        oa, ua = orig[v].attack_frames, ours[v].attack_frames
        bad = read = 0
        for lap in range(1, min(len(oa), len(ua)) - 1):
            for j in range(105 + 8, 105 + 100):
                a, b = oa[lap] + j, ua[lap] + j
                if a >= n or b >= n or fo[a] <= 0 or fu[b] <= 0:
                    continue
                read += 1
                if abs(1200 * math.log2(fu[b] / fo[a])) > 20:
                    bad += 1
        out.append((bad, read))
    return out


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_the_packed_second_segment_agrees_with_the_original_after_the_landing(
        tmp_path):
    for bad, read in _lap_mismatches(DELTA_MIX, 60, tmp_path):
        assert read > 1000
        assert bad == 0, (bad, read)


@needs_corpus
@needs_siddump
@needs_gt2reloc
def test_without_the_chains_the_second_segment_is_off(tmp_path, monkeypatch):
    """The negative control: the loop's own phase, centre a few depths off."""
    monkeypatch.setattr(vp, "TIE_CHAINS", False)
    (bad0, read0), (bad1, read1) = _lap_mismatches(DELTA_MIX, 60, tmp_path)
    assert bad0 > read0 // 5 and bad1 > read1 // 3, (bad0, read0, bad1, read1)

"""The command-table triangle steps once in the call that fetches the note.

Chicken_Song `$1150` and Hollywood_or_Bust `$0560` zero the sweep's direction
and delay counter at the note fetch and fall straight into the sweep
(`DEC counter,X / BPL`): a zero counter goes negative on its first
decrement, so the fetching call already steps and a note's first width is the
seed plus one step. Measured on the originals (gate-rising frames, first 70 s,
`detect.pulse_tri_first_step`): Chicken_Song 138 attacks on seed+step and none
on the seed alone, Hollywood_or_Bust 365 / 139. The eight per-voice triangles
whose fetch jumps past the sweep (Bump_Set_Spike, Las_Vegas_Video_Poker,
Warhawk, Proteus, Spellbound, ...) open on the seed alone, and the detector
walks the bytes to tell them apart.
"""
from pathlib import Path

import pytest

from h2g.detect import detect, pulse_tri_fetch_reaches_sweep
from h2g.goatwriter.pulse import _pulse_tri_program
from h2g.sidfile import load_sid

CORPUS = Path(r"C:\Users\mit\claude\c64server\SIDM2\SID\Hubbard_Rob")
CHICKEN = CORPUS / "Chicken_Song.sid"
BUMP = CORPUS / "Bump_Set_Spike.sid"

# Chicken_Song record 2: seed $050, rate $30 every call. The original's
# first width on a note of it is $080 (`$1155` seeds, `$12B2` adds $30 in the
# same call), where the program used to open on the seed.
RECORD, SEED, STEP = 2, 0x050, 0x30


@pytest.fixture(scope="module")
def chicken():
    if not CHICKEN.exists():
        pytest.skip("corpus not present")
    sid = load_sid(str(CHICKEN))
    return sid, detect(sid, log=lambda m: None)


def _first_set(program):
    """(width) of the program's first row, a set-width row (`0x80 | hi`, lo)."""
    entries, _loop = program
    hi, lo = entries[0]
    assert hi & 0x80, "the first row is a set"
    return ((hi & 0x0F) << 8) | lo


def test_the_record_is_the_one_the_comment_names(chicken):
    sid, det = chicken
    rec = det.instr_start + RECORD * det.instr_stride
    assert (sid.data[rec + 1] & 0x0F) << 8 | sid.data[rec] == SEED


def test_the_program_opens_on_the_seed_plus_one_step(chicken):
    sid, det = chicken
    assert det.pulse_tri_first_step
    assert _first_set(_pulse_tri_program(sid, det, RECORD, 1)) == SEED + STEP


def test_without_the_flag_it_opens_on_the_seed(chicken):
    sid, det = chicken
    det.pulse_tri_first_step = False
    try:
        assert _first_set(_pulse_tri_program(sid, det, RECORD, 1)) == SEED
    finally:
        det.pulse_tri_first_step = True


def test_the_sweep_carries_on_from_the_stepped_width(chicken):
    """The ascent that follows is measured from the stepped width, so the
    leg ends on the same turn width as before: one speed tick shorter."""
    sid, det = chicken
    on = _pulse_tri_program(sid, det, RECORD, 1)[0]
    det.pulse_tri_first_step = False
    try:
        off = _pulse_tri_program(sid, det, RECORD, 1)[0]
    finally:
        det.pulse_tri_first_step = True
    assert on[0][1] - off[0][1] == STEP
    assert off[1][0] - on[1][0] == 1, "one tick of the first leg is spent"
    assert on[1][1] == off[1][1], "same speed"


def test_the_fetch_walk_separates_the_two_fetch_shapes():
    if not (CHICKEN.exists() and BUMP.exists()):
        pytest.skip("corpus not present")
    # Bump_Set_Spike $B167: the same `LDA #$00 / STA dir,X / STA counter,X`,
    # then a fetch that jumps past the sweep to the voice-loop tail.
    assert not pulse_tri_fetch_reaches_sweep(load_sid(str(BUMP)),
                                             0xB4E9, 0xB4E6)
    # Chicken_Song $1150: dir $15AA, counter $15A7, falls into `$1298 DEC`.
    assert pulse_tri_fetch_reaches_sweep(load_sid(str(CHICKEN)),
                                         0x15AA, 0x15A7)


def test_exactly_two_corpus_files_carry_it():
    files = sorted(CORPUS.glob("*.sid")) if CORPUS.exists() else []
    if not files:
        pytest.skip("corpus not present")
    got = []
    for p in files:
        try:
            det = detect(load_sid(str(p)), log=lambda m: None)
        except Exception:                                  # refused files
            continue
        if det.pulse_tri_first_step:
            got.append(p.name)
    assert got == ["Chicken_Song.sid", "Hollywood_or_Bust.sid"]

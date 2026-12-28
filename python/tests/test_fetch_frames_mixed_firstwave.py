"""`fetch_frames` where one instrument's notes end both ways.

A record that gates off early (`gate_off_firstwave_instruments`) opens on its
own waveform with the gate clear, so the note BEFORE it keeps a waveform on
its last frame; a note before a `$09` record loses that frame to the fetch.
The `hold` census kind is a mode over the instrument's notes and reads
`match` when the first sort is the majority, and the `$09` frames of the rest
were charged by `gatenf` (Chimera).
"""
import fidelity

SLOT = 6
ADSR = 0x0A90
NOTES = 12
NFRAMES = SLOT * NOTES + 1


def voice(note_tails: list[list[int]]) -> fidelity.Voice:
    """One voice, a note every `SLOT` frames; each note is `$41` up to the
    control bytes given for its last frames."""
    frames: list[int] = []
    for tail in note_tails:
        frames += [0x41] * (SLOT - len(tail)) + tail
    frames.append(0x41)                     # the attack that ends the last note
    return fidelity.Voice(
        attack_frames=list(range(0, NFRAMES, SLOT)),
        wf_events=list(enumerate(frames)),
        adsr_events=[(0, ADSR)])


def released(n: int = 1) -> list[fidelity.Voice]:
    """The original: every note releases for its last `n` frames."""
    return [voice([[0x40] * n] * NOTES)]


def test_the_majority_of_the_instrument_is_match():
    orig, ours = released(), [voice([[0x40]] * 9 + [[0x09]] * 3)]
    [rec] = fidelity.hold_census(orig, ours, NFRAMES, lag=0)
    assert rec["kind"] == "match"


def test_the_09_frames_of_the_minority_are_forgiven():
    orig, ours = released(), [voice([[0x40]] * 9 + [[0x09]] * 3)]
    assert fidelity.fetch_frames(orig, ours, NFRAMES, 0) == [
        {10 * SLOT - 1, 11 * SLOT - 1, 12 * SLOT - 1}]
    got = fidelity.gate_nofetch_compare(orig, ours, NFRAMES, lag=0)
    assert got == {"gate_nofetch": 1.0, "gate_fetch_forgiven": 3}
    assert fidelity.gate_compare(orig, ours, NFRAMES)["gate"] == 9 / 12


def test_a_note_we_keep_sustaining_is_still_charged():
    """Gate on with a waveform on the frame the original has released."""
    orig, ours = released(), [voice([[0x40]] * 9 + [[0x41]] * 3)]
    got = fidelity.gate_nofetch_compare(orig, ours, NFRAMES, lag=0)
    assert got == {"gate_nofetch": 9 / 12, "gate_fetch_forgiven": 0}


def test_only_the_fetch_frame_of_a_late_release_is_forgiven():
    """The original releases two frames early; we ring until the fetch. The
    ringing frame is ours to answer for, the `$09` after it is not."""
    orig = released(2)
    ours = [voice([[0x40, 0x40]] * 9 + [[0x41, 0x09]] * 3)]
    got = fidelity.gate_nofetch_compare(orig, ours, NFRAMES, lag=0)
    assert got == {"gate_nofetch": 18 / 21, "gate_fetch_forgiven": 3}


def test_a_longer_hole_is_not_a_fetch():
    """Two waveform-less frames are not the one next-note fetch frame."""
    orig = released(2)
    ours = [voice([[0x40, 0x40]] * 9 + [[0x09, 0x09]] * 3)]
    got = fidelity.gate_nofetch_compare(orig, ours, NFRAMES, lag=0)
    assert got["gate_fetch_forgiven"] == 0


def test_a_09_inside_a_note_is_still_charged():
    orig = released(2)
    ours = [voice([[0x40, 0x40]] * 9 + [[0x09, 0x40]] * 3)]
    got = fidelity.gate_nofetch_compare(orig, ours, NFRAMES, lag=0)
    assert got["gate_fetch_forgiven"] == 0
    assert got["gate_nofetch"] == 21 / 24


def split_three_ways() -> tuple[list, list]:
    """Two note lengths under one instrument, both ending both ways: the
    original's mode is the long one, ours a `$09`-shortened short one."""
    def side(notes):
        frames, attacks = [], []
        for slot, last in notes:
            attacks.append(len(frames))
            frames += [0x41] * (slot - 1) + [last]
        attacks.append(len(frames))
        frames.append(0x41)
        return [fidelity.Voice(attack_frames=attacks,
                               wf_events=list(enumerate(frames)),
                               adsr_events=[(0, ADSR)])], len(frames)

    orig, n = side([(18, 0x40)] * 9 + [(9, 0x40)] * 8)
    ours, _ = side([(18, 0x09)] * 6 + [(18, 0x40)] * 3 + [(9, 0x09)] * 7
                   + [(9, 0x40)])
    return orig, ours, n


def test_a_third_length_taking_the_mode_is_still_the_fetch():
    orig, ours, n = split_three_ways()
    [rec] = fidelity.hold_census(orig, ours, n, lag=0)
    assert rec["kind"] == "slot"
    got = fidelity.gate_nofetch_compare(orig, ours, n, lag=0)
    assert got == {"gate_nofetch": 1.0, "gate_fetch_forgiven": 13}
    hold = fidelity.sound_run_agreement_nofetch(orig, ours, n, lag=0)
    assert hold == {"sound_run_agreement_nofetch": 1.0, "sound_run_fetch": 1}


def test_holdnf_still_charges_a_note_that_is_short_without_the_fetch():
    orig = released()
    ours = [voice([[0x00, 0x00, 0x09]] * NOTES)]
    hold = fidelity.sound_run_agreement_nofetch(orig, ours, NFRAMES, lag=0)
    assert hold == {"sound_run_agreement_nofetch": 0.0, "sound_run_fetch": 0}

"""`pass_fill` on Nemesis_the_Warlock keeps the swing its classes had.

Task `nemesis-pass-fill-lost-slides`. A filled orderlist asks `h2g.vibrato_phase`
for the classes and the pattern copies of a second pass, and four things went
short: the wavetable's rows (record `$14A9` lost all its classes), the pattern
numbers for the re-grid's clones (40 plays past the eleventh minute lost their
long rows, a frame each on every lap) and for the phased copies (patterns are
joined, and a tie that opened the next pattern became a row of the note's own,
where the program was stopped; and ten copies are still over, for which the
cutoff left half the song's notes on the record's own vibrato, among them every
one of voice 0's from minute 9), and the 8-frame notes of `$0A99`, whose class
showed the swing on two frames of five.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g import vibrato_phase as vp                          # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.pass_fill import filled_track, trim_fill            # noqa: E402

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Nemesis_the_Warlock.sid"
SECONDS = 260                       # past the `$0A99` notes, frames 10581-13000
LAG = 6                             # our trace behind the original's, frames

needs_tools = pytest.mark.skipif(
    not (pathlib.Path(fidelity.SIDDUMP).exists()
         and pathlib.Path(fidelity.GT2RELOC).exists()),
    reason="needs siddump (tools/siddump-rt) and gt2reloc")

# Nemesis' `$0A99` record: waves `$41` to call 3, `$10` on call 4; bound 2,
# shift 1; the swing from frame 3, the class read from frame 5.
KEPT = {0: (0x11, 0), 1: (0x41, 0x80), 2: (0x41, 0x80), 3: (0x41, 0x80),
        4: (0x11, 0x80)}


@pytest.mark.parametrize("rot, move, held, back", [
    (0, -1, 1, True),   # the player: +1 on frame 3, 0 on 4, -1 on 5
    (1, 0, -1, False),  # 0, -1, 0
    (2, 1, -1, True),   # -1, 0, +1
    (3, 0, 1, False),   # 0, +1, 0
])
def test_the_note_is_held_at_the_outer_of_the_two_offsets(rot, move, held,
                                                          back, monkeypatch):
    """... or put back on the note by the record's own row on frame 4, which
    is the player's offsets exactly on two rotations of the four."""
    assert vp.held_offset(KEPT, 2, 1, rot, move, 3, 5, 3) == (3, held, back)
    monkeypatch.setattr(vp, "HOLD_BACK", False)
    assert vp.held_offset(KEPT, 2, 1, rot, move, 3, 5, 3) == (3, held, False)


def test_a_record_that_does_not_open_on_its_note_is_not_put_back():
    fixed = {**KEPT, 0: (0x11, 0xBF)}           # an absolute attack pitch
    assert vp.held_offset(fixed, 2, 1, 0, -1, 3, 5, 3) == (3, 1, False)


def _copy(alike, **rows):
    """A pattern copy: its chains by row, each row's frames all its own."""
    chains = {int(r[1:]): chain for r, (chain, _frames) in rows.items()}
    return dict(alike=alike, chains=chains,
                notes={int(r[1:]): {chain: frames}
                       for r, (chain, frames) in rows.items()})


def test_the_copy_that_costs_fewest_frames_goes_first():
    copies = {0: _copy("a", r0=(10, 30), r8=(20, 30)),
              1: _copy("a", r0=(11, 8), r8=(20, 30)),    # 8 frames from 0
              2: _copy("a", r0=(12, 9), r8=(21, 9)),
              3: _copy("b", r0=(10, 1))}                 # like no other
    assert vp.share_copies(copies, 1) == {1: 0}
    assert vp.share_copies(copies, 2) == {1: 0, 2: 0}
    assert vp.share_copies(copies, 3) is None


def test_a_copy_dropped_later_hands_on_the_plays_it_was_given():
    copies = {0: _copy("a", r0=(11, 5)), 1: _copy("a", r0=(12, 6)),
              2: _copy("a", r0=(10, 7))}
    assert vp.share_copies(copies, 1) == {0: 1}
    assert vp.share_copies(copies, 2) == {0: 2, 1: 2}


def test_nothing_is_held_where_no_call_is_free():
    args = (2, 1, 0, -1, 3, 5)
    # The chain starts on the call of the record's own waveform.
    assert vp.held_offset(KEPT, *args, 4) is None
    # Another waveform on frame 3, or a row that puts the note back.
    assert vp.held_offset({**KEPT, 3: (0x21, 0x80)}, *args, 3) is None
    assert vp.held_offset({**KEPT, 4: (0x11, 0)}, *args, 3) is None
    # The record's rows end before the swing.
    assert vp.held_offset({0: (0x41, 0)}, 2, 1, 0, -1, 3, 3, 3) is None


def test_the_fill_goes_no_further_than_the_patterns_do():
    track = [0xF0, 1, 2, 0xF3, 3, 0xD2, 4, 0xF0, 5, 0xFF, 0]
    full = filled_track(track, 60)
    added = len(full) - len(track)
    assert added == 9
    assert trim_fill(full, added, lambda t: 0) == full
    for most in range(5, 11):               # patterns the clones have room for
        got = trim_fill(full, added, lambda t: max(0, sum(
            b < 0xD0 for b in t[:t.index(0xFF)]) - most))
        stop = got.index(0xFF)
        assert sum(b < 0xD0 for b in got[:stop]) == most
        assert got[stop - 1] < 0xD0 and got[:stop] == full[:stop]
        assert stop - got[stop + 1] == len(track) - 2       # one lap


@needs_corpus
def test_every_long_row_of_the_filled_song_has_its_pattern():
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = {**fidelity._preset_opts(doc, NAME), "pass_fill": True}
    logs = []
    convert(str(CORPUS / NAME), log=logs.append, **opts)
    assert any("cut back" in m for m in logs)
    assert not any("past the pattern budget" in m for m in logs)


def _convert(fill):
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, NAME)
    opts["pass_fill"] = fill
    return bytes(convert(str(CORPUS / NAME), log=lambda m: None, **opts)), doc


def _off(monkeypatch):
    monkeypatch.setattr(vp, "SHARE_FILLED_VERIFIED", frozenset())
    monkeypatch.setattr(vp, "HOLD_OFFSET", False)
    monkeypatch.setattr(vp, "JOINED_TIE_THROUGH", False)
    monkeypatch.setattr(vp, "SHARE_COPIES", False)


@needs_corpus
def test_only_a_filled_song_is_changed(monkeypatch):
    plain, filled = _convert(False)[0], _convert(True)[0]
    _off(monkeypatch)
    assert _convert(False)[0] == plain
    assert _convert(True)[0] != filled


def _trace(sid, calls=1):
    line = fidelity.register_timeline
    v = fidelity.run_siddump(sid, SECONDS, 0, calls=calls)[0]
    return [line(e, SECONDS * 50)
            for e in (v.freq_events, v.wf_events, v.adsr_events)]


def _travel(freq, frames):
    return sum(abs(freq[f] - freq[f - 1]) for f in frames)


@needs_corpus
@needs_tools
def test_the_filled_songs_voice_0_swings_as_far_as_the_original(
        monkeypatch, tmp_path):
    ofreq, owave, oadsr = _trace(CORPUS / NAME)

    def ours(tag):
        sng, doc = _convert(True)
        mult = fidelity._preset_multiplier(doc, NAME)
        work = tmp_path / tag
        work.mkdir()
        packed = fidelity.pack_sid(
            fidelity.legalise_restarts(sng)[0], work, fidelity.GT2RELOC,
            mult, original=CORPUS / NAME)
        return _trace(packed, calls=mult)[0]

    rises = [f for f in range(1, SECONDS * 50 - 40)
             if owave[f] and owave[f] & 1 and not (owave[f - 1] or 0) & 1]

    def share(freq, adsr, life):
        """Our travel over the original's on voice 0's notes of the record
        whose length passes `life`, frames 3 of the note to its last but one."""
        frames = [f + j for f, g in zip(rises, rises[1:])
                  if oadsr[f + 2] == adsr and life(g - f)
                  for j in range(3, g - f - 1)]
        assert len(frames) > 300
        return (_travel(freq, [f + LAG for f in frames])
                / _travel(ofreq, frames))

    def shares(freq):
        return (share(freq, 0x14A9, lambda n: n >= 100),
                share(freq, 0x0A99, lambda n: n == 8))

    long_on, short_on = shares(ours("on"))
    _off(monkeypatch)
    long_off, short_off = shares(ours("off"))
    print(long_on, short_on, long_off, short_off)
    assert long_off < 0.85 and short_off < 0.6
    assert long_on > 0.95 and short_on > 0.9


@needs_corpus
def test_the_whole_filled_song_is_in_phase_but_for_a_few_notes(monkeypatch):
    phased, total = _filled_logged()[1:]
    assert phased > 0.85 * total
    monkeypatch.setattr(vp, "SHARE_COPIES", False)
    cut, same = _filled_logged()[1:]
    assert same == total and cut < 0.6 * total


def _filled_logged():
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    logs = []
    sng = convert(str(CORPUS / NAME), log=logs.append,
                  **{**fidelity._preset_opts(doc, NAME), "pass_fill": True})
    line = next(m for m in logs if m.startswith("Phased vibrato")
                and " of " in m)
    phased, rest = line.split(":", 1)[1].split(" of ")[:2]
    return bytes(sng), int(phased), int(rest.split()[0])


@needs_corpus
def test_the_shared_copies_and_the_joined_ties_each_do_something(monkeypatch):
    sng, phased, _total = _filled_logged()
    with monkeypatch.context() as mp:
        mp.setattr(vp, "SHARE_COPIES", False)
        assert _filled_logged()[1] < phased
    with monkeypatch.context() as mp:
        mp.setattr(vp, "JOINED_TIE_THROUGH", False)
        assert _filled_logged()[0] != sng

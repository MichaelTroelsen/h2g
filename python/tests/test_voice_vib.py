"""`voice_vib`: the carry an accumulate pulse meets in a player whose vibrato
counts per voice (international-karate-accumulate-pulse-per-voice-carry, base
7c2c3d7).

International_Karate `$B0A3 LDA rec,Y / ADC rate / STA rec,Y` has no `CLC` and
nothing reseeds the byte: record 2 stands on the sum of every tick since the
song began, one more on each tick voice 2's own counter `$B2DF` was 0. The
widths below are the originals' `$D402/$D403` after the tick, read out of an
emulated ten minutes with no part of the model: 19807 of 19807 ticks of
International_Karate, 2016 of Kentilla, 4720 of Proteus and 2240 of Warhawk
agree with the walk.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
import h2g.convert as convert_module  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.detect import detect  # noqa: E402
from h2g.goatwriter import voice_vib as vv  # noqa: E402
from h2g.goatwriter.lo_run import run_sims  # noqa: E402
from h2g.goatwriter.pulse_resync import _rs_read  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402
from test_lo_run import _off  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
# {file: (record, voice, ticks a row, {tick: the width on the chip})}
ORIGINAL = {
    "International_Karate.sid": (2, 2, 3, {
        4074: 0x109, 7018: 0x141, 9962: 0x13A, 12822: 0x12D, 15754: 0x198,
        18686: 0x143, 21498: 0x1F4, 24370: 0x161, 27266: 0x1BF}),
    "Kentilla.sid": (11, 0, 3, {
        9442: 0x2EF, 9666: 0x271, 9890: 0x2DB, 10114: 0x265, 10338: 0x2CF,
        10562: 0x2DB, 12082: 0x297, 12306: 0x210}),
    "Proteus.sid": (1, 0, 2, {
        3124: 0x846, 9576: 0x82B, 10140: 0x880, 13264: 0x8D6, 13828: 0x8BB,
        20280: 0x881, 20844: 0x866, 23968: 0x8BC, 24532: 0x811}),
    "Warhawk.sid": (1, 0, 2, {
        3725: 0x888, 4141: 0x821, 10509: 0x8B9, 10925: 0x851, 15007: 0x8EA,
        15487: 0x881, 21855: 0x81A, 22335: 0x843, 22711: 0x8DB}),
}


def _vibrato(field, least=1, counts=(0, 0, 0), downs=(0, 0, 0)):
    return vv.VoiceVibrato(bytes([field]) + bytes(8), 0, least, counts, downs,
                           (0, 0, 0), None, None)


def test_the_counter_turns_at_the_limit_and_at_nothing():
    """Limit 4 ($20 & $78 >> 3): 1 2 3 4 3 2 1 0, and the carry on the 0."""
    run = _vibrato(0x20).run()
    seen = []
    for _ in range(17):
        carry = run.carry(1, 1, 5)
        seen.append((run.count[1], carry))
    assert [c for c, _ in seen] == [1, 2, 3, 4, 3, 2, 1, 0] * 2 + [1]
    assert [k for k, (_, c) in enumerate(seen) if c] == [7, 15]
    assert run.count[0] == run.count[2] == 0         # a counter a voice


def test_a_limit_of_one_runs_the_counter_below_nothing():
    """The turn itself takes it to 0 with the direction down, and `DEC / BNE`
    then runs on through $FF: `DEY / BMI` leaves at once down to $81."""
    run = _vibrato(0x08).run()
    carries = [run.carry(0, 1, 5) for _ in range(260)]
    assert carries[:130] == [0] + [1] * 128 + [0] and run.count[0] < 2
    assert sum(carries[130:256]) == 0


def test_no_carry_on_a_short_note_and_no_step_without_a_vibrato_byte():
    run = _vibrato(0x10, least=3).run()              # limit 2: 1 2 1 0
    assert [run.carry(0, 1, 2) for _ in range(8)] == [0] * 8
    assert run.count[0] == 0
    assert [run.carry(0, 1, 3) for _ in range(8)] == [0, 0, 0, 1] * 2
    at = run.count[0], run.down[0]
    assert run.carry(0, 2, 31) == 0                  # the next record's byte
    assert (run.count[0], run.down[0]) == at


class _Read(Exception):
    pass


def _reading(name):
    """The `RunReading` `convert` is handed under `pulse_lo_run`."""
    got = []
    read = convert_module.read_lo_run

    def reads(*args, **kw):
        got.append(read(*args, **kw))
        raise _Read

    opts = fidelity._preset_opts(json.loads(PRESETS.read_text()), name)
    opts["pulse_lo_run"] = True
    try:
        convert_module.read_lo_run = reads
        with pytest.raises(_Read):
            convert_module.convert(str(CORPUS / name), log=lambda m: None,
                                   **opts)
    finally:
        convert_module.read_lo_run = read
    return got[0]


@needs_corpus
@pytest.mark.parametrize("name", sorted(ORIGINAL))
def test_the_walk_stands_on_the_originals_widths(name):
    record, x, ticks, widths = ORIGINAL[name]
    reading = _reading(name)
    assert not isinstance(reading, str), reading
    sid = load_sid(str(CORPUS / name))
    read = vv.read_voice_vibrato(sid, detect(sid, lambda m: None), 0)
    first = read.start.prefetch(ticks)
    lead = min(reading.sims) - 1 - record
    walk = reading.walk(reading.first, max(widths) // ticks + 1)[x]
    got = {}
    for tick in widths:
        row, k = divmod(tick - first, ticks)
        num, _, on_chip = walk[row]
        assert num == min(reading.sims) == record + 1 + lead
        got[tick] = on_chip[k]
    assert got == widths


@needs_corpus
def test_the_songs_the_reader_knows():
    """Read only where the first reading finds nothing: a player with one
    folded counter has no such block."""
    known = {}
    for path in sorted(CORPUS.glob("*.sid")):
        try:
            sid = load_sid(str(path))
            det = detect(sid, lambda m: None)
        except Exception:
            continue
        read = vv.read_voice_vibrato(sid, det, 0)
        if read is not None:
            assert not run_sims(sid, det, 0), path.name
            known[path.name] = sorted(run_sims(sid, det, 0, read))
    assert {n: r for n, r in known.items() if r} == {
        n: [rec + 1] for n, (rec, *_) in ORIGINAL.items()}


@needs_corpus
def test_international_karates_record_runs_on():
    """Its distance from the original's width, a call, over three minutes and
    over ten: ours restarted the sweep at every note."""
    name, log, seen = "International_Karate.sid", [], []
    read = convert_module.read_lo_run
    songs = []
    for on in (True, False):
        opts = fidelity._preset_opts(json.loads(PRESETS.read_text()), name)
        opts["pulse_lo_run"] = on
        try:
            convert_module.read_lo_run = lambda *a, **k: (
                seen.append(read(*a, **k)) or seen[-1])
            songs.append(_rs_read(bytes(convert_module.convert(
                str(CORPUS / name), log=log.append, **opts))))
        finally:
            convert_module.read_lo_run = read
    assert any("running loop(s)" in x for x in log), log
    for calls in (90000, 300000):
        with_it, without = (_off(s, seen[0], {3}, 2, calls) for s in songs)
        assert with_it < 25 and without > 60, (calls, with_it, without)

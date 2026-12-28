"""`slow_step`: a triangle step slower than one pulse unit a call is taken as
the player takes it (international-karate-accumulate-pulse-per-voice-carry,
base 7c2c3d7).

International_Karate's record 6 steps 16 units in 55 calls; a modulation row
moves at least 1 a call, 3.4 times that.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity  # noqa: E402
from corpus import CORPUS, needs_corpus  # noqa: E402
from h2g.convert import convert  # noqa: E402
from h2g.detect import detect  # noqa: E402
from h2g.goatwriter import slow_step as ss  # noqa: E402
from h2g.goatwriter.constants import GT_TEMPO_INSTRUMENT  # noqa: E402
from h2g.goatwriter.pulse_resync import _rs_read, _RsSong  # noqa: E402
from h2g.sidfile import load_sid  # noqa: E402
from test_pulse_dwell import PulseVoice  # noqa: E402

PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
STEP = ss.SlowStep(0x920, 16, 55, 11, 4290)
OLD = [(0x89, 0x20), (0x7F, 1), (0x7F, 0xFF), (0xFF, 2)]
END = [0xFF, 0, 0, 0]
REST = [0xBD, 0, 0, 0]


def test_the_loop_steps_when_the_player_does():
    """The first step a tick behind the width, then one every five ticks."""
    voice = PulseVoice(OLD + ss._step_loop(STEP, len(OLD)))
    voice.name(len(OLD) + 1)
    for call in range(1000):
        voice.call()
        want = 0x920 if call < 11 else 0x930 + 16 * ((call - 11) // 55)
        assert voice.width == want, call


def _song(patterns, tracks, records=1):
    head = b"GTS5" + bytes(96) + bytes([1])
    record = bytes([0x6D, 0x90, 0, 1, 0, 0, 0, 2, 9]) + bytes(16)
    return _RsSong(head, [bytes(t) for t in tracks],
                   [bytearray(record) for _ in range(records)],
                   [[(0x41, 0), (0xFF, 0)], list(OLD), [], []],
                   [[v for row in p for v in row] + END
                    for p in patterns]).blob()


def _laid(monkeypatch, blob, **step):
    monkeypatch.setattr(ss, "slow_steps", lambda *a: {
        1: STEP._replace(**step)})
    return _rs_read(ss.lay_slow_steps(blob, None, None, 10, 0, 33))


def test_a_note_longer_than_the_ascent_keeps_the_turns(monkeypatch):
    note = [0x80, 1, 0, 0]
    blob = _song([[note] + [REST] * 9, [note] + [REST] * 29, [REST] * 8],
                 [[0, 1, 2, 0xFF, 0], [2, 0xFF, 0], [2, 0xFF, 0]])
    short = _laid(monkeypatch, blob, ascent=33 * 38)
    assert [r[3] for r in short.records] == [len(OLD) + 1]
    song = _laid(monkeypatch, blob, ascent=33 * 38 - 1)   # 30 rows and 8 held
    assert [r[3] for r in song.records] == [len(OLD) + 1, 1]
    assert song.patterns[0][:2] == [0x80, 1]
    assert song.patterns[1][:2] == [0x80, 2]
    assert song.tables[1][:len(OLD)] == OLD


def test_what_it_cannot_say_is_left_alone(monkeypatch):
    note, bare = [0x80, 1, 0, 0], [0x80, 0, 0, 0]
    still = [[REST] * 8]
    # The note behind the long one names no instrument: it would take the copy.
    blob = _song([[note] + [REST] * 30 + [bare, REST]] + still,
                 [[0, 0xFF, 0], [1, 0xFF, 0], [1, 0xFF, 0]])
    assert _laid(monkeypatch, blob, ascent=600).blob() == blob
    blob = _song([[note] + [REST] * 9] + still,
                 [[0, 0xFF, 0], [1, 0xFF, 0], [1, 0xFF, 0]],
                 GT_TEMPO_INSTRUMENT - 1)
    assert _laid(monkeypatch, blob, ascent=33).blob() == blob
    # Nor where the table does not hold the record's own sweep.
    assert _laid(monkeypatch, blob, width=0x930).blob() == blob


@needs_corpus
def test_the_records_of_the_corpus_it_reads():
    found = {}
    songs = json.loads(PRESETS.read_text())["songs"]
    for path in sorted(CORPUS.glob("*.sid")):
        if path.name not in songs:
            continue
        try:
            sid = load_sid(str(path))
            det = detect(sid, lambda m: None)
        except Exception:
            continue
        steps = ss.slow_steps(sid, det, songs[path.name]["multiplier"], 0)
        if steps:
            found[path.name] = steps
    assert found["International_Karate.sid"] == {7: STEP}
    assert set(found) == {"International_Karate.sid", "Warhawk.sid"}


@needs_corpus
@pytest.mark.parametrize("lo_run", [False, True])
def test_international_karates_record_6_sweeps_at_its_rate(lo_run):
    name, log = "International_Karate.sid", []
    opts = fidelity._preset_opts(json.loads(PRESETS.read_text()), name)
    opts["pulse_lo_run"] = lo_run
    song = _rs_read(bytes(convert(str(CORPUS / name), log=log.append, **opts)))
    assert any("instrument(s) 7 step" in x for x in log), log
    voice = PulseVoice(song.tables[1])
    voice.name(song.records[6][3])
    for _ in range(1056):                   # its longest note but the last
        voice.call()
    # $A50 at the end of the 1056-call note, the original's at frame 630.
    assert voice.width == 0xA50 == 0x920 + 16 * (1 + (1055 - 11) // 55)

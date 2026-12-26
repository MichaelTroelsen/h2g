"""Planning `pulse_dwell`'s loops costs what it has to
(pulse-dwell-long-on-three-more-songs, base 463692a).

Monty_on_the_Run converted in minutes: `find_freq_table` scanned the file once
a note, and the planner's sums called a method a call. Both are now sums over
lists, held here to the call-by-call reading they replaced.
"""
import dataclasses
import pathlib
import random
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from h2g import sidfile  # noqa: E402
from h2g.goatwriter import pulse_dwell_ticks as pt  # noqa: E402


def _by_call(entry, uses, shape):
    """`_miss` as `_Program.speed` gives it, one call at a time."""
    total = 0
    for t, s, stop, tail in uses:
        prog, off = pt._Program(entry, s, shape), 0
        if entry.width is not None:
            off = pt._signed(entry.width - t.width[s])
            total += abs(off)
            s += 1
        for c in range(s, stop):
            off += prog.speed(c) - t.speed.get(c, 0)
            total += abs(off)
        total += abs(off) * (tail - stop)
    return total


def test_how_far_an_entry_is_off_is_the_call_by_call_sum():
    pick = random.Random(7)
    track = pt.Track()
    track.speed = {c: pick.randint(-128, 127) for c in range(0, 400, 3)}
    track.width = {c: pick.randrange(0x1000) for c in range(400)}
    for _ in range(300):
        shape = [pick.randint(-128, 127)
                 for _ in range(pick.randint(1, 9))]
        entry = pt.Lead(
            pt.STILL, pick.randrange(20),
            tuple(pick.randint(-128, 127) for _ in range(pick.randrange(6))),
            pick.choice((None, pick.randrange(0x1000))))
        uses = []
        for _ in range(pick.randint(1, 4)):
            s = pick.randrange(300)
            stop = s + pick.randrange(1, 60)
            uses.append(pt.Use(track, s, stop, stop + pick.randrange(8)))
        for some in (shape, None):
            want = _by_call(entry, uses, some)
            assert pt._miss(entry, uses, some) == want, (entry, uses, some)


def _file_with_table():
    """A SidFile whose one lookup (`ASL / TAY / LDA tbl,Y`) reads 48 rising
    semitones."""
    load, table = 0x1000, 0x1010
    data = bytearray(sidfile.HLEN - 1)
    data += bytes((0x0A, 0xA8, 0xB9, table & 0xFF, table >> 8))
    data += bytes(table - load - 5)
    for i in range(48):
        data += int(round(0x0400 * 2 ** (i / 12))).to_bytes(2, "little")
    return sidfile.SidFile(path="", data=bytes(data), name="", author="",
                           released="", load_addr=load, subtunes=1)


def test_the_note_table_is_read_once_a_file(monkeypatch):
    reads = []
    real = sidfile._read_freq_table

    def spy(sid, near):
        reads.append(near)
        return real(sid, near)

    monkeypatch.setattr(sidfile, "_read_freq_table", spy)
    monkeypatch.setattr(sidfile, "_FREQ_TABLES", {})
    sid = _file_with_table()
    first = sidfile.find_freq_table(sid)
    assert first is not None and first.run == 48
    assert [sidfile.find_freq_table(sid) for _ in range(5)] == [first] * 5
    assert reads == [None]
    # Another `near`, and other bytes, are another question.
    sidfile.find_freq_table(sid, near=0)
    short = dataclasses.replace(sid, data=sid.data[:-20])
    assert sidfile.find_freq_table(short).run == 38
    sid.data = bytearray(sid.data[:-20])
    assert sidfile.find_freq_table(sid).run == 38
    assert reads == [None, 0, None]

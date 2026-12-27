"""Trans-Atlantic under the pitch pair: the re-grid's passes keep their room.

`pitch_seq_lap_tracks` (`pitch_tie_phase` with `phase_split_over_passes`) and
`write_regrid_passes` (`regrid_phase_passes`) both write a loop out, into one
254-byte orderlist and one 208-pattern budget. Laps written first left the
passes neither: voice 0 took three laps and every later pass replayed the
first one's long rows (600 s: gate .968 -> .928, pulse_phase 1.0 -> .857).
The passes are the row clock, so voice 0 is not lapped where they will be
written (`regrid_passes.pass_tracks`), and where another voice's laps cost
the pattern copies they need, the song is built again without laps.
"""
import json
import pathlib

from h2g.convert import convert
from h2g.goatwriter.pulse_resync import _rs_read
from h2g.patterns import GT_ORDER_RESTART, _first_pass_rows

import fidelity
from corpus import CORPUS, needs_corpus

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
NAME = "Trans-Atlantic_Balloon_Challenge.sid"
LOOP = 4224           # rows of one lap of voice 0


def _voice0(**extra):
    """(rows ahead of voice 0's restart, rows of its loop, the log)."""
    doc = json.loads((REPO_ROOT / "presets.json").read_text(encoding="utf-8"))
    opts = fidelity._preset_opts(doc, NAME)
    opts.update(extra)
    lines = []
    song = _rs_read(bytes(convert(str(CORPUS / NAME), log=lines.append,
                                  **opts)))
    track = list(song.tracks[0])
    stop = track.index(GT_ORDER_RESTART)
    head = _first_pass_rows(song.patterns, track[:track[stop + 1]])
    return (head, _first_pass_rows(song.patterns, track[:stop]) - head,
            "\n".join(lines))


@needs_corpus
def test_the_pair_leaves_voice_0_its_two_passes():
    head, loop, log = _voice0(pitch_tie_phase=True,
                              phase_split_over_passes=True)
    assert "Pitch tie phase.........:" in log
    assert (head, loop) == (LOOP, LOOP), log
    assert "written out for 3 laps" not in log

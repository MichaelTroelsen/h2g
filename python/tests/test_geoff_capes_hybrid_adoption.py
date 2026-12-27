"""Per-song keys adopted for Geoff_Capes_Strongman_Challenge (measured at
169e410, v0.5.733, `-t 180 --presets --sound`, `C:/t/aud-gap-geoff-capes-
strongman-challenge`).

The attribution. The replay floor with the original's own write order is .9712
and ours .9294 (gap +.0419). Replaying the ORIGINAL's register trace with one
family of one voice swapped for ours, in that write order, the families that
cost aud were: pulse width .0206 (voice 2 alone .0131), SR .0146, frequency
.0107, AD .0026, waveform 0. Two of them are encoded by options that already
exist and were never turned on for this song:

* `pulse_phase` + `pulse_lo_phase` (`goatwriter.lo_phase`). Records 2 and 4 are
  effect-$08 records with a zero vibrato byte: the player keeps their pulse low
  byte in the record (`$1233 LDA $1596,Y / ADC $1507 / STA $1596,Y`) and a note
  fetch only copies it (`$113C LDA $1596,X / STA $D402,Y`), so a note opens
  where the last one left the sweep. Ours reseeded every note. Voice 2's pulse
  width differs from the original's by more than 64 on 455 frames before and
  22 after.
* `keep_hard_restart`. The player writes $0000 to AD/SR on the last tick of
  every untied note (`$1190 STA $D404,Y / LDA #$00 / STA $D405,Y / STA $D406,Y`,
  `detect.ENVELOPE_CUT_SHAPES`), the drum records included -- and `cut_release`
  must keep a drum's release (`EFFECT_PER_FRAME`) because the drum rings from
  its gate-off to that last tick. Without the hard restart nothing ends the
  ring, so ours rang through the last tick (3 calls) of every drum; in the
  hybrid replay those frames alone cost aud .0108 (SR family).

A/B at 169e410 (`C:/t/aud-gap-geoff-capes-strongman-challenge/r_lopp_khr0.*`):
aud .9294 -> .9394 (pulse keys alone .9345, hard restart alone .9328), loud
.9759 -> .9826; no printed column falls but `pul` 2017 -> 1985 of the
original's 2074 (a count; it was not frozen before and is not now).

Pins the shipped keys, that each one moves the converted bytes, and the
mechanism each one lays, so a key left on but made inert fails here.
"""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import fidelity                                              # noqa: E402
from corpus import CORPUS, needs_corpus                      # noqa: E402
from h2g.convert import convert                              # noqa: E402
from h2g.goatwriter import lo_phase                          # noqa: E402
from songview import parse_sng                               # noqa: E402

NAME = "Geoff_Capes_Strongman_Challenge.sid"
GEOFF = CORPUS / NAME
PRESETS = pathlib.Path(__file__).resolve().parents[2] / "presets.json"
KEYS = ("pulse_phase", "pulse_lo_phase", "keep_hard_restart")


def _doc() -> dict:
    return json.loads(PRESETS.read_text(encoding="utf-8"))


def _convert(**override):
    """(bytes, log lines) under the shipped options with the three keys forced
    on, so the mechanism tests do not depend on `presets.json`."""
    opts = {**fidelity._preset_opts(_doc(), NAME), **{k: True for k in KEYS}}
    # `pulse_lo_run` (aud-gap-chimera-r2) takes `pulse_lo_phase`'s place on
    # the same records; what that key lays is pinned here without it.
    opts["pulse_lo_run"] = False
    opts.update(override)
    lines: list = []
    return convert(str(GEOFF), log=lines.append, **opts), lines


def test_song_carries_the_keys():
    entry = _doc()["songs"][NAME]
    assert all(entry.get(k) is True for k in KEYS), entry


@needs_corpus
@pytest.mark.parametrize("key", KEYS)
def test_each_key_moves_the_converted_song(key):
    assert _convert()[0] != _convert(**{key: False})[0]


@needs_corpus
def test_every_instrument_keeps_goattrackers_hard_restart():
    on = parse_sng(_convert()[0]).instruments
    off = parse_sng(_convert(keep_hard_restart=False)[0]).instruments
    assert on and len(on) == len(off)
    # gatetimer bit $80 is Goattracker's "no hard restart" (gsong.c:381)
    assert all(not i.gatetimer & 0x80 for i in on)
    assert all(i.gatetimer & 0x80 for i in off)


def _laid(lines):
    return sorted(int(l.split("instrument ")[1].split(":")[0]) for l in lines
                  if "accumulate engine's" in l and "laid as" in l)


@needs_corpus
def test_the_accumulate_records_open_notes_on_planned_phases():
    # records 2 and 4 are the zero-vibrato-byte effect-$08 records
    # (`lo_phase.lo_params`); Goattracker numbers them 3 and 5
    _blob, lines = _convert()
    assert _laid(lines) == [3, 5]
    assert not any("keeps its ordinary sweep" in l for l in lines)


@needs_corpus
def test_short_circuited_accumulate_plan_lays_nothing(monkeypatch):
    monkeypatch.setattr(lo_phase, "lo_params", lambda *a, **k: None)
    blob, lines = _convert()
    assert _laid(lines) == []
    monkeypatch.undo()
    assert blob != _convert()[0]

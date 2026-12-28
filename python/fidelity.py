#!/usr/bin/env python3
"""Measure how closely a conversion plays like the .sid it came from.

Everything else in this repo checks *structure* -- that a .sng parses, that
patterns fit Goattracker's limits, that a fixture reproduces byte for byte.
None of that says the music survived. This does: it packs our .sng back to a
.sid with gt2reloc, traces both files with siddump, and compares what the two
players actually tell the SID chip to do.

    python fidelity.py <sid-or-dir> [-o ../FIDELITY.md]
    python fidelity.py --pair original.sid converted.sid

Three comparisons are possible; they answer different questions and are worth
running in this order (the reasoning is in SIDM2-FIDELITY-TESTER.md):

 1. **Note sequence** -- what this script does by default. Compares the order
    of note attacks with timing discarded, so it is immune to the tempo
    mismatch that currently makes every frame differ. Needs nothing but
    siddump, and it is the comparison that found the re-trigger defect.
 2. **Audio onsets** (`--audio`) -- SIDM2's audio_tightness_tool.py. Renders
    both to WAV, aligns onsets, reports timing and attack-shape divergence.
    Tolerates a constant offset, so it is meaningful before tempo is fixed.
 3. **Register frames** (`--register`) -- SIDM2's validate_sid_accuracy.py.
    The strictest measure and the eventual goal, but while our tempo differs
    it reports the offset rather than the fidelity, so it is off by default.

2 and 3 shell out to SIDM2 and inherit its dependencies; 1 is stdlib only.

What a "note attack" is, exactly
--------------------------------
siddump prints a bare note (`E-7 D8`) only when it has seen a gate rising
edge -- `siddump.c:376-380` sets `prevchn[c].note = -1` on keyoff->keyon, and
`:409` prints the bare form only when that flag is set. A note printed in
parentheses (`(F#1 92)`) is the same voice moving to another pitch *without*
re-triggering, and `(+ 0002)` is a slide. So bare notes are attacks and
nothing else is, which is the event a listener hears as a struck note.

Two numbers come out of that:

 * **retrigger ratio** -- our attacks over the original's. A tune that holds a
   note where we re-strike it eight times shows up here as 8x, and nowhere in
   any structural check.
 * **melody similarity** -- difflib ratio over the attack-note sequence with
   consecutive duplicates collapsed, which removes exactly the re-trigger
   noise and leaves the question "are these the same notes in the same
   order". Reported alongside the uncollapsed ratio (**sequence**, below).
   Because it is collapsed, melody cannot see a note that gets re-struck: a
   change that re-articulates an already-sounding note is invisible to it as
   a *wrong* note and shows up only as a *longer* sequence to align against
   -- read **retrigger ratio** and **sequence** for that, not melody.

Separately from note attacks, the **wave** metric compares the waveform
register ($D404) frame by frame: siddump's WF column, carried forward across
the frames it is not reprinted, reduced to its waveform-class nibble (see
wave_compare). It exists to measure the fabricated wavetable -- goatwriter
writes a noise-tick/arpeggio wavetable for every instrument whether or not
the source player had those semantics, and no attack-based metric can see
the difference between a pulse note and the same note opening on a frame of
noise.

What a run says about its own reach
-----------------------------------
Every dimension above declares the SID registers it is computed from (see
DIMENSIONS), every row records which of them it actually compared, and the
report prints both -- plus the registers no dimension reads, which is where a
change has to land to be invisible here. `--baseline old.json` turns that into
a verdict: it hashes the converter's output per row, so it can tell "no
dimension this report measures can see this change" apart from "this change
reaches nothing", which are the two readings of one flat table and this
project has shipped the second believing the first twice.
"""
from __future__ import annotations

import argparse
import bisect
import copy
import dataclasses
import difflib
import functools
import hashlib
import inspect
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import typing
import warnings
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from h2g import __version__
from h2g.convert import _detect_tables, convert
from h2g.detect import detect
from h2g.goatwriter import (FORMAT_GTS5, HEADER_LEN, effective_frames,
                            find_song_speeds)
from h2g.patterns import GT_ORDER_RESTART, GT_REPEAT
from h2g.sidfile import find_freq_table, load_sid

import attack_lateness
import call_rate
import vicetrace
from extra_pages import EXTRA_PAGES

# Defaults are the tools as they sit on this machine; every one is overridable
# so the harness is not pinned to one install.
# tools/siddump-rt is siddump 1.08 plus -m (playroutine calls per frame); see
# its README. Preferred when built, because a tune packed at gt2reloc -S2 is
# traced at half speed without it. Stock siddump still works for everything at
# multiplier 1 -- and run_siddump refuses to pretend otherwise for the rest.
# $02A6 is the KERNAL's PAL/NTSC flag and siddump starts it at 0, which is
# NTSC. Three corpus players branch on it and skip a frame periodically to
# compensate for a 60Hz machine, so tracing without setting it measures
# behaviour a PAL C64 never has -- and Goattracker targets PAL. 1 is PAL;
# --ntsc sets this to None and reproduces every measurement taken before
# v0.5.110.
PAL_FLAG: int | None = 1

# A default argument is bound when the function is defined, so a parameter
# defaulting to PAL_FLAG would ignore --ntsc entirely -- which it did, silently,
# until the A/B printed identical columns.
_USE_DEFAULT = object()

SIDDUMP_RT = Path(__file__).resolve().parent / "tools" / "siddump-rt" / "siddump.exe"
SIDDUMP = os.environ.get(
    "H2G_SIDDUMP",
    str(SIDDUMP_RT) if SIDDUMP_RT.exists()
    else r"C:\Users\mit\claude\c64server\SIDM2\tools\siddump.exe")
GT2RELOC = os.environ.get(
    "H2G_GT2RELOC", r"C:\Users\mit\Downloads\GoatTracker_2.77\win32\gt2reloc.exe")
SIDM2_ROOT = os.environ.get(
    "H2G_SIDM2", r"C:\Users\mit\claude\c64server\SIDM2")

# gt2reloc strcpy()s argv[1] into a 60-byte MAX_FILENAME buffer without
# reducing it to a basename, so it is run with short names and a short cwd.
WORKDIR_ROOT = os.environ.get("H2G_FIDELITY_ROOT", r"C:\t")

# The scratch directory is per-run, and unset here on purpose. Every file in
# it has a fixed name -- a.sng, b.sid, o.sid -- so two harnesses sharing one
# directory overwrite each other's input between the write and the read, and
# each measures whichever file won the race. It fails silently: the numbers
# are plausible, just not about the file named beside them. That is not
# hypothetical, it has contaminated an A/B in this repo, and this project
# forks concurrent agents as a matter of course.
#
# H2G_FIDELITY_WORK pins it to one directory for debugging, which is only
# safe for one run at a time.
WORKDIR = os.environ.get("H2G_FIDELITY_WORK")

DEFAULT_SECONDS = 8


def make_workdir(explicit: str | None = None) -> tuple[Path, bool]:
    """Return (directory, owned). `owned` means this run created it.

    An explicit path is used as given and never removed -- it is the debugging
    route, and deleting a directory the caller named is not this script's
    business. Otherwise a private one is made under WORKDIR_ROOT, which is
    short because gt2reloc's cwd matters as much as its argv; if that root is
    unavailable the system temp directory is the fallback, which is longer but
    correct, and the filenames handed to gt2reloc are bare either way.
    """
    if explicit:
        d = Path(explicit)
        d.mkdir(parents=True, exist_ok=True)
        return d, False
    try:
        Path(WORKDIR_ROOT).mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="fid", dir=WORKDIR_ROOT)), True
    except OSError:
        return Path(tempfile.mkdtemp(prefix="h2gfid")), True


# --------------------------------------------------------------------------
# siddump output
# --------------------------------------------------------------------------
# One voice cell, after splitting a row on '|', is a 4-hex frequency (or
# '....') then a 9-character note field written by one of exactly four
# sprintf formats in siddump.c:409-429, then the 2-hex waveform register
# (or '..' when the register was not written this frame), the 4-hex ADSR pair
# and the 3-hex pulse width (siddump.c:436-446). The trailing cell is global:
# 4-hex cutoff, the 2-hex $D417 byte, a 3-character passband name and the
# 1-hex master volume (siddump.c:451-467).
_ATTACK = re.compile(r" ([A-G][-#]\d) ([0-9A-F]{2})  ")
_TIE = re.compile(r"\(([A-G][-#]\d) ([0-9A-F]{2})\) ")
_SLIDE = re.compile(r"\(([+-]) ([0-9A-F]{4})\) ")
_HEX = re.compile(r"[0-9A-F]+\Z")

# $D404 waveform-register bits. The upper nibble selects the waveform(s);
# the lower nibble is gate/sync/ring/test, none of which is a timbre.
WF_GATE = 0x01
WF_NOISE = 0x80
WF_TEST = 0x08

# siddump.c:54-55, verbatim apart from the padding on "Hi ". The index is
# ($D418 >> 4) & 7, so the name is losslessly reversible into the passband
# bits and a timeline of them is a timeline of the register.
FILTER_PASSBAND = ("Off", "Low", "Bnd", "L+B", "Hi", "L+H", "B+H", "LBH")
_PASSBAND = {name: i for i, name in enumerate(FILTER_PASSBAND)}


def _hex_field(text: str, width: int) -> int | None:
    """One sparse register field, or None when siddump printed it as dots.

    siddump writes a register's value only on the frame it changed and dots of
    the same width otherwise (siddump.c:436-467), so "absent" here means *the
    chip is still holding the last value*, never zero. Returning None keeps
    that distinction; register_timeline() is what turns it back into a value.
    """
    if len(text) != width or not _HEX.match(text):
        return None
    return int(text, 16)


@dataclass
class Voice:
    attacks: list[str] = field(default_factory=list)   # note names, in order
    attack_frames: list[int] = field(default_factory=list)
    # Frames of gate edges siddump printed at freq $0000 that no later tie
    # ever named: real strikes with no pitch, dropped from `attacks` and
    # kept here so a count of gate edges can still be reconciled.
    unnamed_attack_frames: list[int] = field(default_factory=list)
    ties: int = 0
    # Frames on which siddump printed a *tie* -- a note change with no gate
    # retrigger.
    tie_frames: list[int] = field(default_factory=list)
    # Summed magnitude of every frequency move siddump printed as a bend.
    bend: int = 0
    # (frame, magnitude) for each of those bends, so `_bend_travel` can drop
    # the ones printed in a released-out tail (`_bend_tail`).
    bend_events: list[tuple[int, int]] = field(default_factory=list)
    slides: int = 0
    # (frame, value) for every frame siddump shows the register written.
    # siddump prints a value only when it changed, so between events the
    # register holds its last value -- register_timeline() expands any of
    # these into a per-frame view.
    #
    # Comparing these sparse lists directly would be wrong for all three:
    # a side that writes $0F00 on every frame and one that writes it once
    # sound identical and would score as opposites. Every consumer must go
    # through register_timeline() first.
    # The voice frequency ($D400/$D401), siddump's first per-voice field.
    # Parsed for `bend`: how far the pitch travels *within* notes, which is the
    # question a count of moved frames cannot answer -- see compare().
    freq_events: list[tuple[int, int]] = field(default_factory=list)
    wf_events: list[tuple[int, int]] = field(default_factory=list)
    adsr_events: list[tuple[int, int]] = field(default_factory=list)
    pulse_events: list[tuple[int, int]] = field(default_factory=list)
    # The chip's own ADSR pair, written sparsely like the lists above, on the
    # one reader whose `adsr_events` is NOT that: a `_vice_pitch_voices` voice
    # keeps its instrument KEYS there (siddump's ADSR at each attack, because
    # the dump's field is sign-extended), so the envelope the gate rule reads
    # needs a list of its own. Empty everywhere else, where `adsr_events` is
    # the register -- `oscillation_depths` falls back to it.
    env_adsr_events: list[tuple[int, int]] = field(default_factory=list)

    @property
    def collapsed(self) -> list[str]:
        """Attack sequence with consecutive repeats merged.

        A held note that we re-strike appears here once, as it does in the
        original, so this isolates "the right notes in the right order" from
        "the right number of strikes".
        """
        out: list[str] = []
        for n in self.attacks:
            if not out or out[-1] != n:
                out.append(n)
        return out


@dataclass
class FilterState:
    """The one global cell, which is not per voice: $D415-$D418.

    siddump prints these four fields on their own change conditions
    (siddump.c:451-467), each independent of the voices and of each other, so
    they are four sparse event lists exactly like a voice's -- and like a
    voice's they mean *held*, not zero, on the frames they are absent.

    `ctrl` is the whole $D417 byte as siddump's `RC` column prints it:
    resonance in the high nibble, filter routing (voices 1-3 and the external
    input) in the low one. siddump never separates them, so neither does this.
    `passband` is ($D418 >> 4) & 7, an index into FILTER_PASSBAND; `volume` is
    $D418 & $F.
    """
    cutoff_events: list[tuple[int, int]] = field(default_factory=list)
    ctrl_events: list[tuple[int, int]] = field(default_factory=list)
    passband_events: list[tuple[int, int]] = field(default_factory=list)
    volume_events: list[tuple[int, int]] = field(default_factory=list)


class Trace(list):
    """The three Voices, with the file-level FilterState attached.

    A list subclass so that every existing caller -- `a, b, c = parse_dump(t)`,
    `zip(orig, ours)`, `orig + ours` -- keeps working unchanged and keeps
    treating the voices as the payload. The filter is one object per dump, not
    per voice, so it cannot live on Voice; hanging it here is what lets a
    single pass over the table produce both.
    """

    def __init__(self, voices, filt: FilterState):
        super().__init__(voices)
        self.filter = filt


def parse_dump(text: str) -> Trace:
    """Three Voices and the global filter state out of siddump's table.

    Every register siddump prints is read here, and every one of them is
    sparse: a value appears on the frame it was written and dots thereafter.
    Absence means *held*, not zero, so nothing downstream may compare these
    event lists directly -- a side that rewrites the same value each frame and
    one that writes it once are the same sound and would score as opposites.
    register_timeline() is the carry-forward that makes them comparable, and
    it is the only correct way to read any of these fields.
    """
    voices = [Voice(), Voice(), Voice()]
    filt = FilterState()
    # Index into voices[v].attacks of an attack siddump printed at freq $0000,
    # waiting for the next nonzero-frequency tie of that voice to name it.
    pending: list[int | None] = [None, None, None]
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = line.split("|")
        if len(cells) < 6:
            continue
        try:
            frame = int(cells[1].strip())
        except ValueError:
            continue  # header/rule row
        for v, cell in enumerate(cells[2:5]):
            rest = cell[6:]  # past ' FREQ ' (or ' .... ')
            fval = _hex_field(cell[1:5], 4)
            if fval is not None:
                voices[v].freq_events.append((frame, fval))
            # Fixed offsets into the tail of the cell: the 9-char note field
            # is the same width in all four note formats, so the waveform,
            # ADSR and pulse fields that follow it always sit here.
            for text_slice, width, events in (
                    (rest[9:11], 2, voices[v].wf_events),
                    (rest[12:16], 4, voices[v].adsr_events),
                    (rest[17:20], 3, voices[v].pulse_events)):
                val = _hex_field(text_slice, width)
                if val is not None:
                    events.append((frame, val))
            m = _ATTACK.match(rest)
            if m:
                # A gate edge at freq $0000 is named `C-0` whatever the note
                # was (Sanxion's past-table drum, `0000 C-0 41` then
                # `41B8 (B-5 C7) 81`): the note it plays is the one the
                # NEXT nonzero-frequency tie of the voice names. Hold the
                # slot with "" until that tie arrives; a second attack first
                # leaves it "" and it is dropped below.
                if fval == 0:
                    pending[v] = len(voices[v].attacks)
                    voices[v].attacks.append("")
                else:
                    pending[v] = None
                    voices[v].attacks.append(m.group(1))
                voices[v].attack_frames.append(frame)
                continue
            m = _TIE.match(rest)
            if m:
                if pending[v] is not None and fval:
                    # The tie that names the zero-frequency attack is that
                    # attack's pitch, not a note change of its own: it is
                    # not counted in ties / tie_frames.
                    voices[v].attacks[pending[v]] = m.group(1)
                    pending[v] = None
                    continue
                voices[v].ties += 1
                voices[v].tie_frames.append(frame)
                continue
            m = _SLIDE.match(rest)
            if m:
                voices[v].slides += 1
                # siddump has already decided this frame is pitch movement
                # rather than a note, and printed how far. Summing its own
                # number is what `bend` is; see _bend_travel.
                voices[v].bend += int(m.group(2), 16)
                voices[v].bend_events.append((frame, int(m.group(2), 16)))

        glob = cells[5]  # ' FCut RC Typ V ', or dots for the unwritten fields
        for text_slice, width, events in (
                (glob[1:5], 4, filt.cutoff_events),
                (glob[6:8], 2, filt.ctrl_events),
                (glob[13:14], 1, filt.volume_events)):
            val = _hex_field(text_slice, width)
            if val is not None:
                events.append((frame, val))
        # The passband is the one field siddump prints as a name rather than
        # hex; '...' is its "unwritten" marker.
        band = _PASSBAND.get(glob[9:12].strip())
        if band is not None:
            filt.passband_events.append((frame, band))
    for vc in voices:
        # An attack at freq $0000 that no tie ever named has no pitch: drop it.
        if "" in vc.attacks:
            keep = [i for i, n in enumerate(vc.attacks) if n]
            vc.unnamed_attack_frames = [f for i, f in enumerate(vc.attack_frames)
                                        if not vc.attacks[i]]
            vc.attack_frames = [vc.attack_frames[i] for i in keep]
            vc.attacks = [vc.attacks[i] for i in keep]
    return Trace(voices, filt)


def register_timeline(events: list[tuple[int, int]], nframes: int) -> list[int]:
    """A sparse register's value on every frame 0..nframes-1.

    siddump prints a register only on the frame it is written; on every other
    frame the chip keeps whatever was latched, so the value carries forward.
    Before the first write (siddump always prints frame 0 in full, so in
    practice never) the value is 0.

    This is deliberately register-agnostic -- waveform, ADSR, pulse width,
    cutoff, $D417 and volume are all written sparsely by the same rule, so
    they all need exactly this expansion before they can be compared.
    """
    out: list[int] = []
    cur, idx = 0, 0
    for f in range(nframes):
        while idx < len(events) and events[idx][0] <= f:
            cur = events[idx][1]
            idx += 1
        out.append(cur)
    return out


def legato_starts(v: "Voice", nframes: int) -> list[int]:
    """Frames a NOTE STARTS on without the gate rising: the instrument
    register rewritten to a new value while the gate stays set.

    `Voice.attack_frames` are gate rises, and the per-note splits
    (`reversals_by_instrument`, `oscillation_depths`, `moving_frames`) keyed
    every note on one. A player that switches instrument with the gate held
    starts a new note -- new envelope, new waveform, new pitch program --
    with no rise, so the whole note was attributed to the PREVIOUS note's
    instrument. Spellbound's `$0FFF` -> `$0F0A` happens 13 times: the
    original's 159 `$0F0A` reversals were counted under `$0FFF` (172 vs 0)
    while ours, which re-attacks, counted them under `$0F0A` (375 vs 228) --
    an apparent 1.5x excess that was the split's, not the conversion's.

    "Gate held" is read off the waveform register on BOTH frames, so a gate
    rise that siddump printed at freq $0000 and `parse_dump` dropped from
    `attack_frames` (`unnamed_attack_frames`) is not mistaken for one; and a
    voice with no `wf_events` (nothing says where the gate is) has none. A
    change on an attack frame is the attack's own, and a change before the
    voice's first attack is an init write, not a note.

    Only a *split* key: `pitch_motion` and every column built on its totals
    still segment on gate rises alone, and `reversals_by_instrument` keeps
    summing to them.
    """
    if not v.wf_events or not v.attack_frames:
        return []
    adsr = register_timeline(v.adsr_events, nframes)
    wf = register_timeline(v.wf_events, nframes)
    atk = set(v.attack_frames)
    first = min(atk)
    return [f for f in range(max(1, first + 1), nframes)
            if f not in atk and adsr[f] != adsr[f - 1] and adsr[f]
            and wf[f] & WF_GATE and wf[f - 1] & WF_GATE]


def note_starts(v: "Voice", nframes: int) -> list[int]:
    """Gate rises and `legato_starts`, in frame order."""
    return sorted(set(v.attack_frames) | set(legato_starts(v, nframes)))


# siddump's own middle C, the register value it names `C-4` unless -c says
# otherwise (siddump.c prints it as "Middle C frequency is $1168").
SIDDUMP_MIDDLE_C = 0x1168


def calibration(detune: float) -> int:
    """siddump -c value for a player whose table is `detune` semitones flat.

    Note names come out of a register value, so a file whose frequency table
    was computed for another clock is named in another key: the four NTSC
    tables in the corpus sit 0.65 semitones below the PAL ones, which siddump
    rounds to a whole semitone and reports as a tune playing the wrong notes.
    Recalibrating the *original's* dump to its own table puts both sides on one
    tuning, so what is left in the comparison is the conversion.
    """
    return round(SIDDUMP_MIDDLE_C * 2 ** (detune / 12))


def engine_freq_table(sid_path, opts: dict | None = None):
    """The frequency table of the player *this conversion* reads, or None.

    A file carrying two players carries two tables, and they need not be
    tuned alike: Powerplay Hockey's cue engine sits on the semitone grid and
    its tune engine 0.63 semitones below it, so which one names the original's
    notes decides whether a row reads 99% or 12%. `find_freq_table`'s own
    tie-break -- the longest validated run -- separates those two by one entry
    out of 96, which is not a choice. Pointing it at the player `opts` selects
    is (`--engine`; see sidfile.find_freq_table).

    The detection is re-run rather than threaded through from the conversion:
    it costs ~45 ms against a trace's seconds, and re-deriving the anchor by
    hand is the shape that has published three wrong readings here.
    """
    sid = load_sid(str(sid_path))
    near = None
    try:
        det = detect(sid, log=lambda m: None,
                     engine=int((opts or {}).get("engine") or 0))
    except Exception:                                          # noqa: BLE001
        det = None
    if det is not None:
        # The pattern pointers for preference -- the anchor `_nearest_table`
        # already uses -- with the instrument table as the fallback for a
        # detection that found one and not the other.
        for anchor in (det.pattern_lo, det.instr_start):
            if anchor and anchor > 0:
                near = anchor
                break
    return find_freq_table(sid, near=near)


def table_calibration(sid_path, opts: dict | None = None) -> tuple[int, object]:
    """(siddump -c value, the table it came from) for tracing the original.

    Only a table off the semitone grid needs this -- a shifted one is a
    converter defect and gets no allowance (see sidfile.find_freq_table).
    """
    ft = engine_freq_table(sid_path, opts)
    return (calibration(ft.detune) if ft and abs(ft.detune) > 0.2 else 0), ft


@functools.lru_cache(maxsize=None)
def _usage(exe: str) -> str:
    """siddump's own usage text, which it prints when given no filename."""
    try:
        proc = subprocess.run([exe], capture_output=True, text=True, timeout=30,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout + proc.stderr


def supports_calls_per_frame(exe: str) -> bool:
    """Does this siddump build take -m (playroutine calls per frame)?

    Worth asking because siddump's option switch has no default case: an
    unknown letter is dropped without a word, so a stock binary handed -m2
    prints a trace that looks entirely normal and is half the tune. The usage
    text is the only thing that distinguishes the two builds.
    """
    return "-m<value>" in _usage(exe)


@functools.lru_cache(maxsize=None)
def reads_video_flag(sid: str) -> bool:
    """Does this file's code read $02A6, the KERNAL PAL/NTSC flag?

    Four of the 95 corpus files do, so demanding a -v-capable siddump for
    every trace would retire the stock binary for no gain. Demanding it for
    exactly these files removes the silent-NTSC hazard where it exists and
    nowhere else. Any absolute read counts: three of the four branch on the
    cell to skip frames, the fourth indexes tuning constants with it.
    """
    try:
        data = Path(sid).read_bytes()
    except OSError:
        return False
    FLAG_BYTES = bytes((0xA6, 0x02))
    reads = {0xAD, 0xAE, 0xAC, 0x2C, 0xCD, 0xEC, 0xCC,
             0x0D, 0x2D, 0x4D, 0x6D, 0xED}
    i = data.find(FLAG_BYTES)
    while i > 0:
        if data[i - 1] in reads:
            return True
        i = data.find(FLAG_BYTES, i + 1)
    return False


def supports_video_flag(exe: str) -> bool:
    """Does this build take -v (the value for $02A6, PAL/NTSC)?

    Same silent-drop hazard as -m and a worse failure: a dropped -v1 leaves
    the flag at 0, which is NTSC, and three corpus players branch on it to
    skip frames. The trace then looks entirely normal and is the wrong
    machine -- which is exactly how Phantoms_of_the_Asteroid was carried as a
    converter defect for several versions.
    """
    return "-v<value>" in _usage(exe)


def run_siddump(sid: Path, seconds: int, subtune: int,
                exe: str = SIDDUMP, calibrate: int = 0, calls: int = 1,
                video=_USE_DEFAULT, capture: list | None = None) -> Trace:
    """Trace `seconds` of real time, `calls` playroutine calls per frame.

    `calls` is the tune's call rate over 50Hz -- gt2reloc's -S multiplier for
    something this harness packed. A row is one PAL frame either way, so a
    multispeed trace lands on the same time axis as a single-speed one and the
    two stay comparable frame for frame. Without it siddump calls the play
    routine 50 times a second whatever the PSID speed field says
    (siddump.c:309/325), and a tune written to tick at 100Hz plays at half
    speed for the whole trace.
    """
    if video is _USE_DEFAULT:
        video = PAL_FLAG
    cmd = [exe, str(sid), f"-a{subtune}", f"-t{seconds}"]
    if calibrate:
        cmd.append(f"-c{calibrate:X}")
    if calls > 1:
        if not supports_calls_per_frame(exe):
            raise RuntimeError(
                f"{exe} does not support -m, so a tune at {calls} calls per "
                f"frame cannot be traced at its real rate. Build "
                f"python/tools/siddump-rt (see its README), or pass "
                f"--multiplier 1 to measure the whole corpus at 50Hz.")
        cmd.append(f"-m{calls}")
    if video is not None:
        if supports_video_flag(exe):
            cmd.append(f"-v{video}")
        elif reads_video_flag(str(sid)):
            # Only these files can be traced as the wrong machine, and for
            # them a silently dropped -v is a plausible, normal-looking,
            # wrong dump -- which is how Phantoms_of_the_Asteroid was carried
            # as a converter defect for several versions.
            raise RuntimeError(
                f"{Path(sid).name} reads $02A6 and {exe} does not support "
                f"-v, so the trace would be NTSC. Build "
                f"python/tools/siddump-rt (see its README), or pass --ntsc "
                f"to accept it.")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                          stdin=subprocess.DEVNULL)
    if capture is not None:
        # The raw table, for callers that want to publish the evidence beside
        # the conclusion (instrmap.py) rather than only the parse of it.
        capture.append(" ".join(cmd))
        capture.append(proc.stdout)
    return parse_dump(proc.stdout)


# --------------------------------------------------------------------------
# .sng -> .sid
# --------------------------------------------------------------------------
def legalise_restarts(blob: bytes) -> tuple[bytes, int]:
    """Rewrite out-of-range song restart positions to 0.

    tracks.py emits [$FF, $FD] for a version 0/1/2/3 `$FE` track byte, meaning
    "stop rather than loop". greloc.c:244 rejects any restart >= the track's
    length and writes no file at all, so a file carrying one cannot be packed
    -- see SNG2SID-FIDELITY.md. Patching it here keeps the harness usable
    whether or not the converter itself is changed, and reports how many it
    touched so the report can say which files were measured on patched bytes.
    """
    buf = bytearray(blob)
    pos = 4 + 32 * 3
    subtunes = buf[pos]
    pos += 1
    fixed = 0
    for _ in range(subtunes * 3):
        songlen = buf[pos]
        pos += 1
        end = pos + songlen + 1
        if buf[end - 1] >= songlen:
            buf[end - 1] = 0
            fixed += 1
        pos = end
    return bytes(buf), fixed


def song_lengths(blob: bytes) -> list[tuple[int, int, int]]:
    """greloc's `songlen` for each subtune's three voices, read from a .sng.

    gsong.c:1338-1349 counts orderlist bytes up to the first byte >= LOOPSONG,
    so a voice whose orderlist is only the marker `[$FF, restart]` has length
    **0**. The .sng stores `len(track) - 1` (goatwriter.build_sng), i.e. the
    orderlist including its `$FF` but not the restart operand, so greloc's
    length is the stored byte minus one.
    """
    pos = 4 + 32 * 3
    subtunes = blob[pos]
    pos += 1
    out: list[tuple[int, int, int]] = []
    for _ in range(subtunes):
        voices = []
        for _ in range(3):
            stored = blob[pos]
            pos += 1
            voices.append(stored - 1)
            pos += stored + 1
        out.append((voices[0], voices[1], voices[2]))
    return out


def subtune_content_shas(blob: bytes) -> list[str] | None:
    """One sha1 per subtune: its own 3 orderlist tracks, plus the raw bytes of
    every pattern those tracks reach.

    `output_sha` (below) hashes the whole `.sng` and so cannot tell a change
    in one subtune's patterns from a change in another's -- exactly the gap
    that let a -38pp regression print "no dimension can see this change"
    (Star_Paws, boundary-tie-loop-around-restart-position): the differing
    bytes were in a subtune `--baseline` never traced. A pattern that
    several subtunes share is bytes those subtunes all fold into their own
    hash, so a change to it is correctly attributed to all of them, not just
    the one whose orderlist happens to name it first.

    Returns None on any malformed `.sng` -- a missing per-subtune diff must
    fall back to the file-wide reading, never be reported as "no change".
    """
    try:
        pos = HEADER_LEN
        n_subtunes = blob[pos]
        pos += 1
        tracks: list[bytes] = []
        for _ in range(n_subtunes * 3):
            n = blob[pos]
            pos += 1
            tracks.append(blob[pos:pos + n + 1])
            pos += n + 1

        n_instr = blob[pos]
        pos += 1 + n_instr * 25

        n_tables = 4 if blob[0:4] == b"GTS5" else 3
        for _ in range(n_tables):
            n = blob[pos]
            pos += 1 + 2 * n

        n_patt = blob[pos]
        pos += 1
        patterns: list[bytes] = []
        for _ in range(n_patt):
            rows = blob[pos]
            pos += 1
            patterns.append(blob[pos:pos + rows * 4])
            pos += rows * 4
    except IndexError:
        return None

    def referenced_patterns(track: bytes) -> set[int]:
        out: set[int] = set()
        operand = False
        for b in track:
            if operand:
                operand = False
            elif b == GT_ORDER_RESTART:
                operand = True
            elif b >= GT_REPEAT:
                continue  # repeat count (0xD0-0xDF) or transpose (0xE0-0xFE)
            else:
                out.add(b)
        return out

    shas = []
    for s in range(n_subtunes):
        voices = tracks[s * 3:s * 3 + 3]
        h = hashlib.sha1()
        for t in voices:
            h.update(t)
        refs: set[int] = set()
        for t in voices:
            refs |= referenced_patterns(t)
        for p in sorted(refs):
            if p < len(patterns):
                h.update(patterns[p])
        shas.append(h.hexdigest()[:12])
    return shas


def greloc_export(lengths: list[tuple[int, int, int]]) -> dict:
    """Which of our subtunes gt2reloc will export, and as what.

    `greloc.c:200-255` counts `songs` = the subtunes whose three voices all
    have nonzero length. The writing loop at `:653` then runs `c < songs` over
    the **original** indices and re-tests validity, so the effect is *not* a
    compaction and nothing is renumbered:

      * a subtune with a zero-length voice keeps its index but is written with
        `songsize 0` (`:701-706`) -- an entry that exists and plays nothing;
      * every subtune whose index is >= `songs` is never written at all,
        valid or not. `NUMSONGS` is `songs` (`:1131`, `:1644`).

    Verified on Rasputin: 17 subtunes in, PSID reports 15 out; ours 0 and 1
    (each with an empty third voice) come back silent in place, and ours 15
    and 16 -- carrying 309 and 621 sounding rows -- do not come back at all.

    This matters to every number in this report: a comparison against a stub
    measures our converter against silence, and one against a shifted subtune
    would measure two different pieces of music. Only the first can happen.
    """
    valid = [all(v) for v in lengths]
    songs = sum(valid)
    return {
        "subtunes": len(lengths),
        "exported": songs,
        "stub": [i for i in range(min(songs, len(lengths))) if not valid[i]],
        "lost": [i for i in range(songs, len(lengths)) if valid[i]],
    }


def pack_sid(sng: bytes, workdir: Path, exe: str = GT2RELOC,
             multiplier: int = 1, pulse_skip: bool = False,
             original: Path | None = None) -> Path | None:
    """Run gt2reloc, the standalone form of Goattracker's F9 packer.

    Returns the packed .sid, or None if gt2reloc refused. Its exit code is
    never the signal: fatal errors go to fopen("CON") and to screen routines
    that do nothing headless, so a refusal is exit 0 with no output and no
    file. The written file is the only thing worth testing.

    `multiplier` becomes gt2reloc's -S, which prepends a CIA stub reprogramming
    timer A so the play routine is called that many times per frame -- the only
    way Goattracker reaches a row rate faster than three calls. It changes the
    packed bytes (speed field $FFFFFFFF, ten bytes at playeradr-10) and it is
    what makes the tune play at its real rate on hardware.

Stock siddump cannot see it. It calls the play routine `seconds * 50`
    times whatever the PSID speed field says (siddump.c:309/325), so the trace
    is identical with and without -S -- which is why every multiplier-2 song
    was measured at half speed until v0.5.96. `run_siddump(calls=multiplier)`
    against the tools/siddump-rt build closes that; the packed bytes here are
    unchanged either way. The two flags spend the same number and neither
    implies the other: `listen.py` packed at -S{multiplier} and traced with
    `calls` defaulted until v0.5.486, so every staging note on a
    multiplier>1 file compared the original against ours at 1/multiplier
    speed (Saboteur_II at -S3: 920 attacks against the original's 2566, and
    2564 once traced at -m3). Every caller tracing a file this packed must
    pass `calls`; grep for `run_siddump(packed` rather than for `calls=`.

    **`-O0` is passed unless `pulse_skip` says otherwise.** gt2reloc's
    pulse-optimization skipping is DEFAULT=on (readme:1225) and makes the packed
    player execute no pulse table on the note-fetch tick, so at tempo 3 the duty
    cycle advances on two calls in three where the player advances it every
    frame. Trans-Atlantic's lead covered 762 of the original's 1584 with it on
    and 1143 with it off. readme:1078-1081 already says to disable it for a fast
    tempo, and every row this converter emits is one player tick.

    Measured over the 74 files that pack: mean `pspan` 0.61x -> 0.65x, mean
    melody and mean `wave` unchanged to the decimal, no file losing melody --
    gains to +0.33 (Sanxion, Sigma Seven, Delta Mix-E-Load), worst loss -0.11
    (One Man and his Droid). It costs raster time on real hardware, which is
    what the optimization is for; `pulse_skip=True` restores it for an A/B.

    **`original` carries the original's call rate into the packed bytes.**
    gt2reloc writes every subtune on the VBI at -S1 and its stub at the VBI
    rate times -S above it (greloc.c:1606-1659), so a CIA-timed original
    (Confuzion, Human_Race: PSID speed bit set, 59.996 Hz) came back 1.1969x
    slow -- invisible to every siddump column, heard by ear 2026-10-17. Given
    the original .sid, the packed file is retimed per subtune by
    `call_rate.retime_packed`; a VBI original's bytes are untouched. Pass it
    wherever the original is known; `call_rate_compare` (the `rate` column)
    reads the result back.

    Options must follow both filenames. gt2reloc reads argv[1] and argv[2]
    positionally, so a leading `-S2` is taken as the input filename and the run
    writes nothing -- silently, indistinguishable from any other refusal.
    """
    src, dst = workdir / "a.sng", workdir / "b.sid"
    dst.unlink(missing_ok=True)
    src.write_bytes(sng)
    args = [exe, "a.sng", "b.sid"]
    if multiplier > 1:
        args.append(f"-S{multiplier}")
    if not pulse_skip:
        args.append("-O0")
    try:
        subprocess.run(args, cwd=str(workdir), timeout=120,
                       capture_output=True, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None
    if not dst.exists():
        return None
    if original is not None:
        b = dst.read_bytes()
        fixed = call_rate.retime_packed(b, original_periods(original, b),
                                        multiplier)
        if fixed != b:
            dst.write_bytes(fixed)
    return dst


def our_to_original_subtune(sid: Path, our_sub: int) -> int:
    """The original's subtune OUR subtune `our_sub` was converted from:
    the diagonal, except where `SUBTUNE_COUNTERPART` pins the pair."""
    pin = SUBTUNE_COUNTERPART.get(Path(sid).name)
    if pin is not None and our_sub == pin[1]:
        return pin[0]
    return our_sub


def original_periods(sid: Path, packed: bytes) -> list[int | None]:
    """`call_rate.original_call_period` for each subtune the packed file
    carries, read at the original subtune each was converted from."""
    songs = int.from_bytes(packed[0x0E:0x10], "big")
    return [call_rate.original_call_period(sid, our_to_original_subtune(sid, i))
            for i in range(songs)]


def call_rate_compare(sid: Path, packed: Path, sub: int, our_sub: int,
                      multiplier: int) -> dict:
    """The `rate` column: how fast OUR subtune ticks against the original's,
    under the PAL clock both are rendered at. 1.00 is right; Confuzion read
    0.84 before `pack_sid(original=...)` (its CIA speed bit was dropped).

    siddump cannot see this -- it calls both sides once per row whatever
    either header says -- so every trace column agrees on a tune played at
    the wrong speed; only this column and the renders know. None (`-`) where
    the original's rate is not in its header (`call_rate.original_call_period`).
    """
    orig = call_rate.original_call_period(sid, sub)
    if orig is None:
        return {"call_rate": None}
    ours = call_rate.packed_call_period(packed.read_bytes(), our_sub) * max(multiplier, 1)
    return {"call_rate": float(orig / ours),
            "orig_call_hz": round(call_rate.PAL_CLOCK / orig, 3),
            "our_tick_hz": round(float(call_rate.PAL_CLOCK / ours), 3)}


# --------------------------------------------------------------------------
# comparison
# --------------------------------------------------------------------------
def _ratio(a: list[str], b: list[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _bend_travel(v: Voice) -> int:
    """How far this voice's frequency moves *within* notes, in SID units.

    The pitch counterpart of `cutoff_travel`, and it exists for the same
    reason: `slides` counts the frames on which the frequency moved and a count
    cannot judge a step size. Two conversions that bend the same note over the
    same frames score identically there whether each step is the player's or
    ten times it. `slides` counts siddump's bend lines; this sums them.

    **It is siddump's own number, not a difference of the frequency column,**
    and both earlier attempts to compute it here were wrong in the same
    direction:

    * differencing every frame counted a *tie* -- a note change with no
      re-gate -- as a bend, and reported Pygmies_Revenge (493 ties in ten
      seconds) as travelling 21.7 million units against about 12 thousand of
      real bending;
    * excluding attacks and ties still counted the **bare frequency writes** a
      note start makes on a frame of its own. A Goattracker wavetable entry
      whose right side is a relative note rewrites the frequency without
      touching the gate, and siddump prints that as a frequency with an empty
      note field -- so a jump between two notes was scored as a bend. That put
      Zoolook at 121,107 units where its printed bends total about 3,400.

    siddump prints `(+ xxxx)` / `(- xxxx)` exactly when the frequency moved and
    it judged the voice to be on the same note, which is the definition this
    dimension wants. Taking its number instead of re-deriving one removes both
    failures and the whole class they belong to.

    **Bend printed under a closed gate after the release has run out is not
    counted** (`_bend_tail`), on either side -- the rule `wave` applies to a
    latched waveform (v0.5.480). The frequency register keeps moving after
    the envelope is silent, and siddump prints that movement like any other.
    IK_plus record 13 ($00C9) at -t 600: a 49-frame note followed by a 387-frame
    bit-6 rest. The original parks wave $08 / ADSR $0000 there, ours keeps wave
    $10 with its vibrato running, and siddump printed bend lines on about two
    frames in three. That silent tail was the whole of the file's 1.27x
    bend_ratio; with it excluded the ratio is 0.96 (C:/t/ik-00c9-vibrato-overbend,
    tailbend.py). The vibrato itself is shallower than the original's, not
    deeper.
    """
    return v.bend - _bend_tail(v)


def _bend_tail(v: Voice) -> int:
    """The part of `v.bend` printed in the gate-closed, released-out tail.

    Same test as `wave_compare`'s tail: the gate is clear, and the frames since
    it dropped are at least `_release_frames` of the release nibble in force.
    Like `wave`'s `since_off`, a voice whose gate has never been raised counts
    from frame 0. A voice whose bends were not parsed from a dump (no
    `bend_events`) has no tail to subtract.

    **A bend is also tail when the envelope has already died**
    (`_envelope_dead_frames`, the rule `depth` and the silent-tie counts cut
    on), whatever release nibble is in force at the frame it is printed. The
    first test reads the nibble *in force*, and Confuzion's player writes
    AD/SR = $0000 on the gate-off frame (release 0: silent in one frame) and
    puts the instrument's real SR back three frames later, with the gate
    still closed. From that write the nibble in force is 9 and the
    nibble-only test sees 38 more audible frames -- on an envelope that fell
    to zero three frames earlier and cannot climb again. Our packed player
    leaves SR at release 0, so the same vibrato frames are tail on our side
    and counted bend on the original's: bend 0.73x where the frames the
    chip can sound read 0.88x (v0.5.674, -t 180, historical: orig 105758 ->
    87934, ours 77232 unchanged; task listen-sub99-confuzion).
    """
    if not v.bend_events:
        return 0
    dead = _envelope_dead_frames(v)
    wf, ad = sorted(v.wf_events), sorted(v.adsr_events)
    i = j = tail = 0
    off: int | None = 0
    adsr = 0
    for f, d in v.bend_events:
        while i < len(wf) and wf[i][0] <= f:
            frame, val = wf[i]
            if val & WF_GATE:
                off = None
            elif off is None:
                off = frame
            i += 1
        while j < len(ad) and ad[j][0] <= f:
            adsr = ad[j][1]
            j += 1
        if ((off is not None and f - off >= _release_frames(adsr & 0x0F))
                or f in dead):
            tail += d
    return tail


def _envelope_dead_frames(v: Voice) -> set[int]:
    """Gate-closed frames on which `v`'s envelope is at zero and cannot climb
    again before the next gate rising edge (`envelope_zero_frame`, one segment
    per edge). Only closed-gate frames: the open-gate rules of
    `envelope_zero_frame` (AD/SR zero, sustain 0) are not taken here, so the
    one thing this adds to `_bend_tail` is the released-out envelope a later
    SR write cannot revive. Empty for a voice without waveform events, which
    reads audible."""
    if not v.wf_events:
        return set()
    wf_ev = sorted(v.wf_events)
    n = max(wf_ev[-1][0], v.bend_events[-1][0] if v.bend_events else 0) + 2
    wf = register_timeline(wf_ev, n)
    ad = register_timeline(sorted(v.env_adsr_events or v.adsr_events), n)
    rises = [f for f in range(n)
             if wf[f] & WF_GATE and (f == 0 or not wf[f - 1] & WF_GATE)]
    dead: set[int] = set()
    for k, s in enumerate(rises):
        e = rises[k + 1] if k + 1 < len(rises) else n
        dead.update(f for f in range(envelope_zero_frame(wf, ad, s, e), e)
                    if not wf[f] & WF_GATE)
    return dead


# A frequency step bigger than this fraction of the pitch is a NOTE change, not
# a bend: 1/8 is a little over two semitones (2**(2/12) = 1.122), past any
# vibrato's per-frame step in the corpus and under the smallest melodic leap
# that matters here.
TRAVEL_NOTE_STEP = 8

# A step under the cutoff but at least NUM/DEN of it (here 1/2, about one
# semitone) that continues, on the next frame and the same way, a step over
# the cutoff is part of that note change, not a bend (`_travel_steps`).
TRAVEL_HYSTERESIS_NUM = 1
TRAVEL_HYSTERESIS_DEN = 2


def within_note_travel(v: Voice) -> int:
    """How far this voice's frequency moves within notes, from the register.

    `bend` beside it reads siddump's `(+ xxxx)` lines, and siddump prints a
    pitch move in that form only while the new frequency stays near the note it
    already named. A swing that crosses a note boundary is printed as a *tie*
    instead, which `bend` drops by construction -- so on a vibrato whose swing
    is lopsided about its note, `bend` measures where siddump happened to put
    its labels. Mega_Apocalypse $00B9 (the expanding-vibrato loops, at
    8586101): `bend` read 1.13x per ADSR and 1.57x for the file while the
    register's own travel was 1.02x (545,426 against 535,024). Historical;
    re-measure before quoting.

    So this sums the register: |delta| of `freq_events` between consecutive
    writes, minus what is not a bend --

    * a step landing on, or leaving, a frame within one of a gate rise (the
      onset jump; the same hole `pitch_motion` skips), and
    * a step over `1/TRAVEL_NOTE_STEP` of the pitch, which is a note change
      (a wavetable note, a tie, an arpeggio leap); a step from or to
      frequency zero is the whole pitch, so the same rule takes silence.

    A third rule is its hysteresis: the step on the very next frame, the same
    way, at least half the cutoff, after a step the second rule took as a note
    change is the same sweep and is dropped with it (`TRAVEL_HYSTERESIS_*`);
    one step only, so a run of near-cutoff steps is still read step by step.
    Without it Star_Paws' drum fall 14176 -> 12384 (1.011 of the cutoff) was a
    note change in the original and 14177 -> 12604 (0.888) a bend in ours, 352
    drums x 1573 = 553,696 units of voice-1 travel that hid a real voice-0
    shortfall in the file figure (0.969 then, 0.38 on voice 0 alone after;
    v0.5.569, -t 180, historical).

    The second rule is a threshold, and the one this module otherwise avoids;
    it is here because a bare frequency write carries no marker saying whether
    it was a note or a bend (see `_bend_travel`'s Zoolook case). A step that
    size is never a vibrato's -- a swing of three semitones peak to peak is
    taken in many frames -- but a slide faster than that would be dropped.
    The sparse write list is walked directly: between writes the register
    holds, so the frame-by-frame sum is the same number.
    """
    return sum(abs(cur - prev) for _f, prev, cur in _travel_steps(v))


def _travel_steps(v: Voice) -> list[tuple[int, int, int]]:
    """`(frame, previous, new)` for every register step `within_note_travel`
    counts; the sum of their magnitudes IS that figure. Split out so the
    per-voice attribution (`travel_step_census`) reads the same steps rather
    than re-deriving the rule."""
    skip: set[int] = set()
    for a in v.attack_frames:
        skip |= {a - 1, a, a + 1}
    # Before a voice's FIRST gate-on nothing has sounded, so a register write
    # there is no pitch travel: Commodore_64_Music_Examples' packed player
    # runs its vibrato state on the voices that have not played yet and writes
    # $0640, $FFF8, $F999, ... to $D400/$D401 on all three from frame 2 while
    # the waveform register is still 0 -- 79,300 of the 112,800 units by
    # which `travel` read 1.36x (1.114x with them dropped from both sides;
    # v0.5.674, -t 180, historical). The original does it too: Off_the_Cuff
    # voice 2 sweeps $0B24 -> $2951 and back, ungated and unenveloped, for 616
    # frames (its file travel 1,061,069 -> 618,169). Keyed on the gate bit
    # rather than the first ATTACK, so a voice gated from frame 0 keeps its
    # travel before siddump names a note; a voice with no gate-on at all (or
    # no waveform write) is counted as before.
    first = min((f for f, w in v.wf_events if w & 1), default=None)
    steps = []
    # (frame, sign) of the last step taken as a note change, for the
    # hysteresis below; None once a step that is not one has intervened.
    fall: tuple[int, int] | None = None
    for (_, prev), (f, cur) in zip(v.freq_events, v.freq_events[1:]):
        d = abs(cur - prev)
        if not d:
            continue
        sign = 1 if cur > prev else -1
        if first is not None and f < first:
            fall = None
            continue
        if f in skip or f - 1 in skip:
            fall = None
            continue
        big = d * TRAVEL_NOTE_STEP > max(prev, cur)
        # Hysteresis: the step right after a note-change step, on the very
        # next frame and the same way, is the same sweep (a drum program's
        # fall) when it is at least half the cutoff. Star_Paws' drum steps
        # 17824 -> 14176 -> 12384 in the original and 17825 -> 14177 -> 12604
        # in ours are one gesture, but the second step is 1.011 of the cutoff
        # on one side and 0.888 on the other, so a bare threshold counted it
        # as a bend for ours alone (v0.5.569 tree, -t 180, historical).
        cont = (not big and fall is not None and fall[0] == f - 1
                and fall[1] == sign
                and d * TRAVEL_NOTE_STEP * TRAVEL_HYSTERESIS_DEN
                >= max(prev, cur) * TRAVEL_HYSTERESIS_NUM)
        if big:
            fall = (f, sign)
            continue
        if cont:
            # One step only: a chain of near-cutoff steps is a run, which the
            # bare threshold already reads step by step.
            fall = None
            continue
        fall = None
        steps.append((f, prev, cur))
    return steps


def travel_step_census(v: Voice, top: int = 3) -> list[tuple[int, int, int]]:
    """The `top` most-travelled distinct register steps of one voice, as
    `(previous, new, count)` ordered by the distance they add (count x
    |new - previous|). A voice whose travel is one repeated step -- a drum
    program's fall -- reads as a single entry here."""
    seen: dict[tuple[int, int], int] = {}
    for _f, prev, cur in _travel_steps(v):
        seen[(prev, cur)] = seen.get((prev, cur), 0) + 1
    ranked = sorted(seen.items(), key=lambda kv: -kv[1] * abs(kv[0][1] - kv[0][0]))
    return [(p, c, n) for (p, c), n in ranked[:top]]


def describe_voice_travel(ov: Voice, nv: Voice) -> str:
    """One `--diagnose` line: this voice's travel on each side, and what the
    heaviest steps are. `compare()` sums the voices into `travel`, which can
    cancel -- Star_Paws read 0.969 as 356,056 on voice 0 plus 553,696 on voice
    1 against an original of 938,967 on voice 0 and none elsewhere (v0.5.548;
    historical, re-measure before quoting)."""
    ot, ut = within_note_travel(ov), within_note_travel(nv)
    if not ot and not ut:
        return "travel: none on either side"
    ratio = f"{ut / ot:.2f}x" if ot else "- (the original does not travel)"
    out = f"travel: original {ot:,}, ours {ut:,}, {ratio}"
    for label, voice in (("original", ov), ("ours", nv)):
        steps = travel_step_census(voice, 2)
        if steps:
            out += f"; {label}: " + ", ".join(
                f"{n}x {p}->{c} (|{abs(c - p)}|, {abs(c - p) * TRAVEL_NOTE_STEP / max(p, c):.3f} of the 1/{TRAVEL_NOTE_STEP} cutoff)"
                for p, c, n in steps)
    return out


def compare(orig: list[Voice], ours: list[Voice]) -> dict:
    """Per-voice and whole-file note-sequence metrics.

    The file-level similarities are weighted by the original's attack count so
    that a voice carrying the tune counts for more than one playing two notes,
    and a voice silent in both does not dilute the score.
    """
    per_voice = []
    for a, b in zip(orig, ours):
        per_voice.append({
            "orig_attacks": len(a.attacks),
            "our_attacks": len(b.attacks),
            "orig_notes": len(a.collapsed),
            "our_notes": len(b.collapsed),
            "sequence": _ratio(a.attacks, b.attacks),
            # .collapsed removes consecutive repeats -- see the module
            # docstring's "melody similarity" bullet. Read `.attacks`
            # (uncollapsed) here and this stops reproducing the report.
            "melody": _ratio(a.collapsed, b.collapsed),
            "orig_pitches": sorted(set(a.attacks)),
            "our_pitches": sorted(set(b.attacks)),
            # Per voice because the one measured tie defect was ONE voice:
            # Food_Feud read [1220, 3696, 1396] against [462, 1735, 36] at
            # v0.5.485, a file-level 0.35x hiding a third voice at 0.026x.
            # Re-measured at v0.5.487 it reads [1108, 2423, 1351] -- the
            # tied-envelope work in between restored that voice -- and the
            # remaining deficit is the SECOND voice, at 0.66x. Historical
            # both times; re-measure before quoting either.
            "orig_ties": a.ties,
            "our_ties": b.ties,
            # Per voice because `travel` sums the voices and can cancel:
            # Star_Paws read 0.969 as 356,056 on voice 0 plus 553,696 on
            # voice 1 against an original of 938,967 on voice 0 alone
            # (v0.5.548; historical). `--diagnose` prints the same split.
            "orig_travel": within_note_travel(a),
            "our_travel": within_note_travel(b),
        })

    weights = [max(v["orig_attacks"], 1) if (v["orig_attacks"] or v["our_attacks"])
               else 0 for v in per_voice]
    total_w = sum(weights) or 1

    def weighted(key: str) -> float:
        return sum(v[key] * w for v, w in zip(per_voice, weights)) / total_w

    oa = sum(v["orig_attacks"] for v in per_voice)
    ua = sum(v["our_attacks"] for v in per_voice)
    ob = sum(_bend_travel(v) for v in orig)
    ub = sum(_bend_travel(v) for v in ours)
    # What `_bend_travel` left out as released-out tail, per side, so the
    # exclusion is visible in the row the way `wave_tail_frames` is.
    ob_tail = sum(_bend_tail(v) for v in orig)
    ub_tail = sum(_bend_tail(v) for v in ours)
    otv = sum(v["orig_travel"] for v in per_voice)
    utv = sum(v["our_travel"] for v in per_voice)
    ot = sum(v.ties for v in orig)
    ut = sum(v.ties for v in ours)
    op = set().union(*(set(v["orig_pitches"]) for v in per_voice)) if per_voice else set()
    up = set().union(*(set(v["our_pitches"]) for v in per_voice)) if per_voice else set()
    return {
        "orig_attacks": oa,
        "our_attacks": ua,
        "retrigger_ratio": (ua / oa) if oa else None,
        "melody": weighted("melody"),
        "sequence": weighted("sequence"),
        "pitch_jaccard": (len(op & up) / len(op | up)) if (op | up) else 1.0,
        # Frames on which the player moved a voice's frequency without
        # retriggering it -- vibrato, portamento, any pitch bend. None of the
        # metrics above can see them: an attack-based comparison is blind to
        # everything that happens *within* a note, so a change that only adds
        # or removes pitch movement leaves melody, sequence and retrigger
        # identical. Reported so that class of work is measurable at all.
        "orig_slides": sum(v.slides for v in orig),
        "our_slides": sum(v.slides for v in ours),
        # ... and how far that movement actually goes. siddump splits pitch
        # movement between two printed forms -- a bare delta and a parenthesised
        # note -- by whether the new frequency lands near a note in its table,
        # so a change in step *size* moves frames between the two buckets and
        # `slides` counts only one of them. v0.5.83's slide-dialect fix showed
        # exactly that: Flash_Gordon's slides fell 635 -> 266 while its ties
        # rose 181 -> 340 and its total pitch movement moved *toward* the
        # original. Travel is the measure that does not care which form
        # siddump chose.
        "orig_bend": ob,
        "our_bend": ub,
        "bend_ratio": (ub / ob) if ob else None,
        "orig_bend_tail": ob_tail,
        "our_bend_tail": ub_tail,
        # ... and the same travel read off the frequency register itself,
        # which does not depend on siddump's choice between its bend and tie
        # forms -- see within_note_travel. Reported as `travel`.
        "orig_travel": otv,
        "our_travel": utv,
        "travel_ratio": (utv / otv) if otv else None,
        # ... and the third form siddump prints: a note change with NO
        # re-gate -- the tie. Neither `slides` nor `bend` can see one:
        # the parser `continue`s on a tie before the bend branch, so a
        # tie contributes zero travel BY CONSTRUCTION, and a conversion
        # that re-attacks or drops every legato note reads clean on both
        # (Food_Feud at v0.5.485: bend 0.88x, retrig 1.00, melody 97%,
        # onset 100% -- and 2233 ties against the original's 6312; at
        # v0.5.487 the same file reads 4882, 0.77x, beside melody 100%,
        # retrig 1.00, onset 100% and bend 1.07x -- every other column
        # clean or above the original). A COUNT RATIO, deliberately not a
        # share of non-retriggered moves: the share's denominator holds
        # slides, and slides scale with the sampling rate (x2.7 at
        # equal calls), so on Saboteur_II at v0.5.487 the share reads
        # 0.571 at -m3 and 0.350 at equal calls for identical music
        # where the count ratio moves 0.918 -> 1.004. Historical; see
        # the `tie` Dimension for the bias.
        "orig_ties": ot,
        "our_ties": ut,
        "tie_ratio": (ut / ot) if ot else None,
        "voices": per_voice,
    }


def naming_split(orig: list[Voice], arm_a: list[Voice],
                 arm_b: list[Voice]) -> dict:
    """How much of a melody delta between two arms is RENAMING.

    A conversion option that moves `melody` can move it two ways, and they
    want opposite fixes: it can change WHICH notes are struck (a structural
    change), or it can leave the same notes and change what siddump CALLS
    them (a naming change, which may not be audible at all -- v0.5.427 found
    Powerplay's renamed attacks land on a pitch CLOSER to the original and
    score worse only because a quarter-tone crosses a naming boundary).

    The split is measured by REPAIR rather than by counting: align the two
    arms' attacks positionally, substitute arm A's names into arm B wherever
    an aligned pair disagrees, and re-score. Whatever the repair recovers was
    the naming half; whatever survives it was not.

    **`melody` comes from `compare()`, never from a reimplementation.** A
    hand-rolled per-voice weighting matched the harness on one arm BY LUCK and
    missed the other, which cost a run; the repaired arm is a `Voice` built
    with `dataclasses.replace`, whose `collapsed` is a property and so
    recomputes itself, and it goes back through `compare()` unchanged.

    **THE COUNT IS METHOD-DEPENDENT AND THE SHARE IS LESS SO.** How many
    renames you find depends entirely on how the two attack sequences are
    aligned -- the same file has been read as 3, 7 and 8 renames by three
    alignments, and on the FRAME axis rather than the sequence axis
    One_on_One reads 39% of its attacks renamed where difflib reads one
    (HISTORICAL, measured at 7bcd3fe/v0.5.470). `renames` below is therefore
    reported as the positional difflib count and must be quoted with that
    qualifier; `naming_share` is the number to reason with, because it is
    anchored on a re-score rather than on a tally.

    **The frame axis is not a clean refutation on its own -- it was measured
    on TWO files with opposite-looking results (both HISTORICAL, 7bcd3fe/
    v0.5.470, not re-derived since; HEAD is 16 commits ahead at v0.5.476, so
    treat both figures as needing a fresh run, not as current):** on
    One_on_One it OVER-renames relative to difflib (39% vs. difflib's one
    rename, above). On Powerplay it reads 36 renames, a `naming_share` of
    -39%, `rename_semitones` spanning -12..+13, and a repair that leaves
    `melody_repaired` BELOW the unrepaired arm's score -- a negative share,
    not merely a small one, meaning the frame-axis repair actively made the
    melody worse than doing nothing. Read as a pair rather than either alone:
    an alternative that renames MORE than difflib on one file and produces a
    repair that HURTS on another is not a competing method to adopt, but it
    is also not disposed of by One_on_One alone. A future reader wanting
    current numbers must re-run the frame-axis alignment experiment (not
    present in this module as shipped code -- it was an ad hoc alignment
    tried at v0.5.436/v0.5.470) against both files at HEAD.

    **AND THE THREE COUNTS ARE THREE COVERAGES OF ONE POPULATION, NOT THREE
    CRITERIA -- measured, not argued.** Powerplay's renames were censused
    independently by the `melody` Dimension at v0.5.434 as three pairs,
    `A#4->A-4` x4, `D-5->C#5` x2 and `G-5->F#5` x2: EIGHT attacks, and every
    pair exactly one semitone down. Read against that census:

        alignment                     pairs found            share
        ce27e41's positional difflib  A#4 x2, D-5 x1  = 3     67%
        this function (shipped)       A#4 x3, D-5 x2, G-5 x2 = 7   94%
        index-wise substitution       all 8                  100% by construction

    So 3, 7 and 8 are 3/8, 7/8 and 8/8 of ONE eight-attack population, and
    `rename_semitones` reads a single value, `-1`, on all of them. The 67%
    is therefore not a rival reading to reproduce -- it is the recovery of
    the alignment that paired the fewest of the same eight, and a target
    figure taken from it is a property of that alignment rather than of the
    file. **The 100% is the other end of the same artefact**: substituting by
    INDEX makes arm B equal arm A wherever the two overlap, so it recovers
    any loss whatever by construction and measures nothing.

    That is why this function reports `rename_pairs` and `rename_semitones`
    beside the share: the pairs make the population visible, and the
    distances say whether a substitution is the documented naming-boundary
    artefact (one semitone, a sub-semitone pitch shift crossing a note name)
    or a structural change this repair should never have credited to the
    naming half.
    """
    a_score = compare(orig, arm_a)["melody"]
    b_score = compare(orig, arm_b)["melody"]

    repaired: list[Voice] = []
    renames = 0
    pairs: dict[tuple[str, str], int] = {}
    for va, vb in zip(arm_a, arm_b):
        names = list(vb.attacks)
        sm = difflib.SequenceMatcher(a=va.attacks, b=vb.attacks,
                                     autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            # Only equal-length replacements are RENAMES; an unequal span is
            # an insertion or a deletion wearing a replace opcode, and
            # substituting across it would repair a structural change and
            # credit it to the naming half.
            if tag != "replace" or (i2 - i1) != (j2 - j1):
                continue
            for k in range(i2 - i1):
                if names[j1 + k] != va.attacks[i1 + k]:
                    # Named in the direction the OPTION moved the pitch --
                    # arm A's name first -- so a row reads the way the melody
                    # Dimension's own census writes it (`A#4->A-4`).
                    key = (va.attacks[i1 + k], names[j1 + k])
                    pairs[key] = pairs.get(key, 0) + 1
                    names[j1 + k] = va.attacks[i1 + k]
                    renames += 1
        repaired.append(dataclasses.replace(vb, attacks=names))

    r_score = compare(orig, repaired)["melody"]
    loss = a_score - b_score
    recovered = r_score - b_score
    return {
        "melody_a": a_score,
        "melody_b": b_score,
        "melody_repaired": r_score,
        "loss": loss,
        "recovered": recovered,
        "renames": renames,
        # WHAT was substituted, not just how much. A share alone cannot say
        # whether a substitution is a naming-boundary artefact or a different
        # note, and the two want opposite fixes -- so report the pairs and how
        # far each moved. A gap of one semitone is the signature the melody
        # Dimension documents (a sub-semitone pitch shift crossing a naming
        # boundary); anything larger is structural and this repair should not
        # have credited it to the naming half.
        "rename_pairs": sorted(((a, b), n) for (a, b), n in pairs.items()),
        "rename_semitones": sorted(
            {_semitone(b) - _semitone(a) for a, b in pairs}),
        # None rather than a number when arm B did not lose: a share of a
        # non-loss is not meaningful, and returning 0.0 there would read as
        # "none of it was naming" rather than "there was nothing to split".
        "naming_share": (recovered / loss) if loss > 1e-12 else None,
    }


def naming_census_report(recs: list[dict]) -> str:
    """The naming/non-naming split, one row per file."""
    out = ["# Naming share of a melody delta", "",
           "Each row A/Bs one file's shipped preset against the same preset "
           "plus the forced option(s), and splits the `melody` difference "
           "into the half a RENAME repair recovers and the half it does not.",
           "",
           "`renames` is a POSITIONAL DIFFLIB count and is method-dependent -- "
           "the same file has been read as 3, 7 and 8 renames by three "
           "alignments, and on the frame axis One_on_One read 39% of its "
           "attacks renamed where difflib read one (HISTORICAL, measured at "
           "7bcd3fe/v0.5.470 and not re-derived since; see naming_split's "
           "docstring for the Powerplay counterpart and what to re-run). "
           "Reason with `naming share`, which is anchored on a re-score "
           "rather than a tally.",
           "",
           "A substitution ONE SEMITONE wide is the artefact the `melody` "
           "Dimension documents -- a sub-semitone pitch shift crossing a "
           "note-naming boundary. A WIDER one is a different note, and "
           "crediting it to the naming half would be wrong, so `st` gives "
           "the distances and the pairs are listed under the table.",
           "",
           "| file | melody A | melody B | repaired | loss | recovered | "
           "naming share | renames | st |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in recs:
        if r.get("error"):
            out.append(f"| {r['file']} | {r['error']} | | | | | | | |")
            continue
        share = ("-" if r["naming_share"] is None
                 else f"{100 * r['naming_share']:.0f}%")
        out.append(
            f"| {r['file']} | {100 * r['melody_a']:.1f}% | "
            f"{100 * r['melody_b']:.1f}% | {100 * r['melody_repaired']:.1f}% | "
            f"{100 * r['loss']:+.2f}pp | {100 * r['recovered']:+.2f}pp | "
            f"{share} | {r['renames']} | "
            # `.get`, not `[]`: a record written before these fields
            # existed -- a hand-built rec, or a saved --json row -- must
            # still render rather than raise, the same fallback shape
            # `output_sha` and `subtune_shas` already use.
            f"{','.join(f'{v:+d}' for v in r.get('rename_semitones') or ()) or '-'} |")
    detail = [(r["file"], r["rename_pairs"]) for r in recs
              if r.get("rename_pairs")]        # absent on an older record
    if detail:
        out += ["", "## What was substituted", ""]
        for name, pairs in detail:
            listed = "  ".join(f"`{a}->{b}` x{n}" for (a, b), n in pairs)
            out.append(f"* **{name}** -- {listed}")
    return "\n".join(out) + "\n"


# Largest startup lag `startup_lag` will apply. A packed .sid takes a handful
# of frames to reach its first note that the original does not -- measured
# across the corpus the lag clusters at 3-8 frames and never legitimately
# exceeds ten. Chimera's raw lag is 438 (8.8 s), which is not a latency but an
# opening one side does not have; absorbing that into an alignment would hide a
# real defect and throw away a third of the window, so it is reported instead.
MAX_STARTUP_LAG = 25


def startup_lag(orig: list[Voice], ours: list[Voice]) -> tuple[int, int]:
    """(lag to apply, lag measured): frames our first note trails theirs by.

    Every per-frame agreement in this report walks the two traces frame against
    frame, and a packed `.sid` does not start where the original does: gt2reloc's
    player spends a few frames initialising before its first note. Commando's
    first attacks are at frame 8 where the original's are at frame 1, and that
    seven-frame constant was charged to the converter as disagreement -- `wave`
    read 65% for a file whose waveforms, once aligned, agree 92% of the time.
    It is why v0.5.174's drum fix looked like a 4.6pp regression while taking
    noise coverage from 49% to 92% of the original's frames.

    **Estimated, never fitted.** The lag is the difference between the two
    sides' first attack frames -- one number, from a defined signal. Searching
    the shift that maximises agreement would be a free parameter that can only
    raise the score, which is not evidence of anything. The estimator was
    validated against that search on 36 corpus files: it lands on the fitted
    optimum for 20 of them and gives a mean `wave` of 77.0% against the fit's
    77.1%, so the search buys a tenth of a point and costs the measure its
    meaning.

    OUR first attack is read by `pitched_attack_frame`: the frame the note's
    PITCH lands on, which is one later than the gate rise when the rise
    carries the previous frequency. That is GoatTracker's init call for a
    firstwave with the gate bit set -- see that function. The original's is
    taken as it stands: the mechanism is GoatTracker's, and a Hubbard player
    may load its pitch before the gate. Bangkok_Knights' voice 1 holds C#4's
    $126E from the frame before its attack and plays its drum's $486E the
    frame after, which the same test read as stale and moved its lag 6 -> 5
    when applied to both sides (corpus A/B at -t 180 under presets, on
    v0.5.513 plus the uncommitted cycle-1..4 merge).

    **An opening attack ours has no counterpart for is not read.** Pygmies_Revenge's
    original voice 1 strikes at frame 3 and again at 18, 34, 42 ...; ours
    strikes at 23, 39, 47 ... -- the opening strike has no counterpart in our
    trace (why is not established here), so the first-attack difference read 21 where
    the voice's real notes align at 5 by gate rise (18 -> 23) and voices 0 and
    2 (orig 1026 and 514, ours 1031 and 519) say 5 as well; it reads 6 here
    because our side is anchored on the pitched frame. See
    `unmatched_openings` for the defined signal; the voice's SECOND original
    attack stands in for its first, on the same one-number estimate. The
    effect on the scores is in `tests/test_startup_lag_unmatched_opening.py`.

    Returns the applied lag clamped to +/-MAX_STARTUP_LAG and the raw one, so a
    row can say the two differ rather than quietly correcting by 438 frames.
    """
    skip = unmatched_openings(orig, ours)
    fo = [sorted(v.attack_frames)[1 if i in skip else 0]
          for i, v in enumerate(orig) if v.attack_frames]
    fu = [pitched_attack_frame(v) for v in ours if v.attack_frames]
    if not fo or not fu:
        return 0, 0
    raw = min(fu) - min(fo)
    return max(-MAX_STARTUP_LAG, min(MAX_STARTUP_LAG, raw)), raw


# ---------------------------------------------------------------------------
# Where the traces' row 0 falls in RENDERED time, for an RSID original.
#
# `sound.align` is handed a prior of `0.02 * startup_lag`: the rows by which our
# first attack trails the original's, in 20 ms. That puts row 0 of both traces
# at the same instant of the two renders, which holds while the two sides' play
# routines first run at the same point after power-on: a PSID is started by
# the player's own driver, ours always at the same raster line (VICE's trace
# of every packed file first writes the chip on rasterline 2503, frame 8.02).
# An RSID original has no driver: the tune's own init sets up the interrupt
# and the first play call falls wherever that init ends and its raster line
# next comes round. Neither the header (`play_addr` 0) nor siddump (which
# calls the play routine once a row, from row 0) can say where, so the prior
# was `startup_lag` rows late or early by the difference.
#
# MEASURED, not argued (v0.5.704, build/audio renders at -t 180; scratch
# C:/t/sound-align-i-ball-mega-apocalypse). I_Ball and Mega_Apocalypse read
# `aud` .8710 / .9188 at the prior, .9229 / .9507 at the best hop, which is
# -15 and +6 hops from it in EVERY 10 s window, in all three solo voices, and
# `loud` (not the objective) peaks at -14/-15 and +6 as well: a constant
# offset, not an `aud` reward for a wrong shift. VICE's rasterline trace puts
# the first gate rise of the original 1188 lines (I_Ball) and 2443 lines
# (Mega_Apocalypse) before ours -- 26.2 and 53.8 hops against the aud-best
# 26 and 54 -- where the rows say 41 and 48.
#
# The anchor is the first attack `startup_lag` itself reads on each side. Its
# siddump row r and the rasterline of the same voice's matching gate rise in a
# VICE trace of that side give where row 0 sits in that side's own emulation,
# `rise / 312 - r` frames; the difference of the two sides' is the shift the
# prior lacks. Estimated from two traces, never searched and never scored.
# ---------------------------------------------------------------------------

def _first_attack_anchor(voices: list[Voice], skip: set[int],
                         pitched: bool) -> tuple[int, int, int] | None:
    """(voice, attack index, row) of the first attack `startup_lag` reads.

    The original skips an unmatched opening (`unmatched_openings`), so its
    anchor on such a voice is the SECOND attack; ours is the voice whose
    pitched first attack is earliest, anchored on its gate row (the row siddump
    printed the attack on, which is the one a gate rise in VICE lands in).
    """
    best = None
    for i, v in enumerate(voices):
        if not v.attack_frames:
            continue
        frames = sorted(v.attack_frames)
        k = 1 if (not pitched and i in skip and len(frames) > 1) else 0
        key = pitched_attack_frame(v) if pitched else frames[k]
        if best is None or key < best[0]:
            best = (key, i, k, frames[k])
    return None if best is None else (best[1], best[2], best[3])


def _vice_origin(samples: list, anchor: tuple[int, int, int]) -> float | None:
    """Frames from the start of a VICE trace to the trace's row 0, or None."""
    voice, k, row = anchor
    rises = _sounding_gate_rises(samples, voice)
    if k >= len(rises):
        return None
    return rises[k] / vicetrace.PAL_LINES_PER_FRAME - row


def _sounding_gate_rises(samples: list, voice: int) -> list[int]:
    """Rasterlines on which `voice` begins a gated note with a waveform.

    Not `vicetrace.gate_edges`, which also counts the gate bit rising under
    the TEST bit alone (`$09`): GoatTracker's init call writes that to
    voices it has no note for, a rise siddump never prints as an attack, so
    anchoring on it put Chimera's row 0 a frame early (shift -20.5 ms, `aud`
    -.0217). A rise here is the gate bit set with a waveform selected
    (`ctrl & $F0`) on a line where that was not already so.
    """
    out, prev = [], False
    for i, s in enumerate(samples):
        if voice < len(s.voices):
            c = s.voices[voice].ctrl
            on = bool(c & 1) and bool(c & 0xF0)
            if on and not prev:
                out.append(i)
            prev = on
    return out


def rsid_origin_shift_frames(orig: list[Voice], ours: list[Voice],
                             vice_orig: list, vice_ours: list) -> float | None:
    """Frames by which the render-time lag differs from `startup_lag`.

    `vice_orig` / `vice_ours` are the two sides' VICE traces
    (`vicetrace.run`). None when either side has no anchor attack or its VICE
    trace holds no matching gate rise -- the caller then keeps the prior it
    had, which is the harness's behaviour before this existed.
    """
    skip = unmatched_openings(orig, ours)
    ao = _first_attack_anchor(orig, skip, pitched=False)
    au = _first_attack_anchor(ours, skip, pitched=True)
    if ao is None or au is None:
        return None
    to, tu = _vice_origin(vice_orig, ao), _vice_origin(vice_ours, au)
    if to is None or tu is None:
        return None
    return tu - to


# One PAL frame in seconds: 19656 cycles at 985248 Hz.
PAL_FRAME_S = vicetrace.PAL_CYCLES_PER_FRAME / 985248.0


def is_rsid(sid: Path) -> bool:
    """True for an RSID original, whose first play call is its own init's."""
    try:
        return load_sid(str(sid)).magic == "RSID"
    except Exception:
        return False


def rsid_origin_shift_s(local_orig: Path, packed: Path, sub: int, our_sub: int,
                        orig: list[Voice], ours: list[Voice], workdir: Path,
                        seconds: int, exe: str | None = None) -> float | None:
    """Seconds to add to the sound alignment's prior for an RSID original.

    Runs `vicetrace` over each side for as long as it takes the anchor attack's
    gate rise to appear (the anchor row plus a margin, doubled until found,
    up to the row window `seconds`). A machine without VICE, a trace that never shows
    the rise, or a non-RSID original gives None and the prior stands.
    """
    if not is_rsid(local_orig):
        return None
    skip = unmatched_openings(orig, ours)
    ao = _first_attack_anchor(orig, skip, pitched=False)
    au = _first_attack_anchor(ours, skip, pitched=True)
    if ao is None or au is None:
        return None
    exe = exe or vicetrace.VSID

    def trace(path: Path, st: int, anchor, tag: str):
        secs = anchor[2] // 50 + 2
        cap = max(secs, seconds)
        while True:
            try:
                s = vicetrace.run(path, secs, st, exe=exe,
                                  out=workdir / f"vice_origin_{tag}.txt")
            except (OSError, subprocess.SubprocessError):
                return None
            if _vice_origin(s, anchor) is not None or secs >= cap:
                return s
            secs *= 2

    vo = trace(local_orig, sub, ao, "orig")
    vu = trace(packed, our_sub, au, "ours")
    if not vo or not vu:
        return None
    shift = rsid_origin_shift_frames(orig, ours, vo, vu)
    return None if shift is None else shift * PAL_FRAME_S


# How far two voices' first-attack offsets may differ and still be the same
# startup latency. A packed song's voices start within a frame or two of each
# other (the player initialises them in turn).
UNMATCHED_TOL = 2
# Attacks in the run `unmatched_openings` compares on a voice.
UNMATCHED_RUN = 4


def unmatched_openings(orig: list[Voice], ours: list[Voice]) -> set[int]:
    """Indices of original voices whose first attack our voice has no
    counterpart for.

    A defined signal, not a search. Per voice, the offset is our pitched first
    attack minus the original's first attack. Voice `v` has an unmatched
    opening when ALL of these hold:

    * it has a second original attack, `s`;
    * at least one other voice has attacks on both sides, and the other
      voices' offsets agree with each other within `UNMATCHED_TOL` -- their
      smallest is the consensus latency `c`;
    * `v`'s offset exceeds `c` by more than `UNMATCHED_TOL`;
    * our first `UNMATCHED_RUN` attacks on `v` land on the original's
      attacks 1..`UNMATCHED_RUN` shifted by `c` (the first original attack
      skipped), each within `UNMATCHED_TOL` -- a RUN of attacks, because one
      attack landing near another is chance when notes are a few frames apart;
    * and they do NOT land on the original's attacks 0..`UNMATCHED_RUN`-1
      shifted by `v`'s own offset. A voice whose notes repeat at one interval
      (Sanxion's voice 1, every 6 frames) fits both readings, which is no
      evidence for either, so it is left as it stands.

    The run is what separates "the original opens with a strike ours has no
    attack for" from "our voice starts late", which is a defect the lag must
    keep reporting (Chimera's 438 frames: its voices do not agree on a
    consensus and ours does not land on any second attack). Measured on the
    corpus (89 conversions under the shipped presets, 60 s): without the run
    the test also moved Nineteen 6 -> 0 and Sanxion 5 -> -1, both of whose
    voice 1 was aligned at its real lag all along. Nothing is moved otherwise.
    """
    n = min(len(orig), len(ours))
    off, first = {}, {}
    for i in range(n):
        if orig[i].attack_frames and ours[i].attack_frames:
            first[i] = pitched_attack_frame(ours[i])
            off[i] = first[i] - min(orig[i].attack_frames)
    out: set[int] = set()
    k = UNMATCHED_RUN
    for i in off:
        atk = sorted(orig[i].attack_frames)
        mine = sorted(ours[i].attack_frames)
        if len(atk) < k + 1 or len(mine) < k:
            continue
        others = [off[w] for w in off if w != i]
        if not others or max(others) - min(others) > UNMATCHED_TOL:
            continue
        c = min(others)
        if off[i] - c <= UNMATCHED_TOL:
            continue
        own = mine[0] - atk[0]
        skipped = all(abs(mine[j] - (atk[j + 1] + c)) <= UNMATCHED_TOL
                      for j in range(k))
        unskipped = all(abs(mine[j] - (atk[j] + own)) <= UNMATCHED_TOL
                        for j in range(k))
        if skipped and not unskipped:
            out.add(i)
    return out


def pitched_attack_frame(v: Voice) -> int:
    """The frame voice `v`'s first note sounds its own pitch: its first attack
    frame, or the frame after it when that attack carries a stale frequency.

    GoatTracker's init call for a new note (`player.s` mt_newnoteinit, line
    813) writes `$D404` alone -- the firstwave -- and jumps past mt_waveexec,
    so the frequency and pulse width are first written on the NEXT call. With
    the default `$09` firstwave that frame is below `$10` and siddump does not
    print an attack on it, so the attack lands where the pitch does. With a
    gated real waveform as the firstwave (`real_firstwave_instruments`,
    `no_test_restart`) the init call IS the attack siddump prints, one frame
    before the original's attack, which carries its pitch: Monty's first
    attacks are orig 14/2/2 and ours 19/7/7, every one of ours at the
    frequency the voice held the frame before and the note's own one frame
    later, so the first-gate estimate read 5 where the pitch and the gate
    falls align at 6.

    Stale means a defined signal: the attack's frequency equals the frequency
    held on the frame before it, and the frequency changes on the next frame
    while the gate is still on with a waveform selected. An attack that wrote
    its pitch differs from the frame before and is not moved, whatever the
    next frame does (the shape of Ninja's original voice 1, $0000 -> $684C on
    the attack and $4E20 a frame later, an arpeggio: a rule keyed on the next
    frame alone would move it). A re-strike of the held pitch whose frequency
    then stays put is not moved either. An attack on frame 0 has no frame
    before it and is taken as it stands. `startup_lag` applies this to our
    side only. Estimated, never fitted: one frame, from the trace, never a
    search.
    """
    f = min(v.attack_frames)
    if f < 1:
        return f
    fr = register_timeline(v.freq_events, f + 2)
    wf = register_timeline(v.wf_events, f + 2)
    stale = fr[f] == fr[f - 1] and fr[f + 1] != fr[f]
    still_on = bool(wf[f + 1] & 0x01) and wf[f + 1] >= 0x10
    return f + 1 if stale and still_on else f


# The SID's release time per nibble, in milliseconds from full level to zero
# (6581/8580 datasheet, envelope rate table): the time a gated-off voice keeps
# sounding on its latched waveform. In frames, rounded UP, so a release that
# ends mid-frame is still charged for that frame.
SID_RELEASE_MS = (6, 24, 48, 72, 114, 168, 204, 240,
                  300, 750, 1500, 2400, 3000, 9000, 15000, 24000)


def _release_frames(nibble: int) -> int:
    """Frames after a gate-off during which release nibble `nibble` still
    sounds -- never 0, so the frame the gate drops on is always charged."""
    return max(1, -(-SID_RELEASE_MS[nibble & 0x0F] // 20))


# The envelope rate counter's period per nibble, in cycles per envelope step
# (reSID, GoatTracker_2.77/src/resid/envelope.cpp:99-116 -- the datasheet's
# times measured off ENV3, each a cycle or so longer than the datasheet's
# figure). Attack climbs 255 steps at this period; decay and release fall 756
# period-units from $FF to $00, because the exponential divider runs at 1, 2,
# 4, 8, 16, 30 below $FF, $5D, $36, $1A, $0E, $06 (envelope.cpp:119-148:
# 162*1 + 39*2 + 28*4 + 12*8 + 8*16 + 6*30). Below a sustain of 0 the decay
# ends AT $00 and the counter freezes there (envelope.h:173-178, hold_zero).
SID_RATE_PERIOD = (9, 32, 63, 95, 149, 220, 267, 313,
                   392, 977, 1954, 3126, 3907, 11720, 19532, 31251)
SID_ATTACK_STEPS = 255
SID_DECAY_UNITS = 756
# The ADSR delay bug (envelope.h:95-104): the rate counter is never reset, so
# a rate change that drops the period below the counter's current value lets
# it run on to the 15-bit wrap before the next step -- up to 0x8000 cycles
# (~1.7 frames) of extra delay at a gate-on or an AD write.
SID_DELAY_BUG_CYCLES = 0x8000
PAL_FRAME_CYCLES = 19656                 # 63 cycles x 312 lines


def _decay_to_zero_frames(ad: int) -> int:
    """Frames, counted from the one a gate rises (or AD is written) on, after
    which an open gate at sustain 0 has decayed to silence, for AD byte `ad`.

    An upper bound: a full attack from $00 (a rising edge from a level above
    zero climbs less), a full decay from $FF, and one worst-case delay-bug
    wrap. Never 0, so the frame the bound starts on is always charged."""
    p_a = SID_RATE_PERIOD[(ad >> 4) & 0x0F]
    p_d = SID_RATE_PERIOD[ad & 0x0F]
    cycles = (SID_ATTACK_STEPS * p_a + SID_DECAY_UNITS * p_d
              + SID_DELAY_BUG_CYCLES)
    return max(1, -(-cycles // PAL_FRAME_CYCLES))


def _aligned(ta: list[int], tb: list[int], lag: int) -> tuple[list, list]:
    """The two timelines with `lag` frames of our head (or theirs) dropped."""
    if lag > 0:
        return ta[:len(ta) - lag], tb[lag:]
    if lag < 0:
        return ta[-lag:], tb[:len(tb) + lag]
    return ta, tb


def _median_or_zero(vals: list[int]) -> int:
    """`presets._noise_pitch`'s reduction, spelled once.

    Not `statistics.median`: that averages the two middle values on an even
    count, and the value here is a REGISTER reading rather than a quantity to
    interpolate. The upper-middle element is what the search has always used,
    and `tests/test_fidelity.py` pins the two against each other -- a second
    copy of a reduction is exactly the hand-maintained duplicate this repo
    keeps being bitten by, so it is guarded rather than trusted.
    """
    return sorted(vals)[len(vals) // 2] if vals else 0


def _noise_firstwave_frames(t: list[int]) -> int:
    """Frames that select no waveform with the test bit set and are followed
    by a noise frame: the firstwave `$09` (FIRSTWAVE_TESTBIT) that opens a
    note whose next frame is noise.

    It carries no noise bit, so the noise count loses it -- one frame per such
    note -- and with `no_test_restart` the replacement `$FF` carries bit 7 and
    the frame is counted again. Measured at 1dde44a (`docs/LESSONS.md`,
    runs.jsonl `the-noise-frames-column-charges-us-exactly-one-firstwave-
    frame-per-note`): Confuzion's 491-frame deficit at 180 s is 486 such
    frames plus 5 of startup.
    """
    return sum(1 for f in range(len(t) - 1)
               if not t[f] & 0xF0 and t[f] & WF_TEST and t[f + 1] & WF_NOISE)


def wave_compare(orig: list[Voice], ours: list[Voice],
                 nframes: int | None = None, lag: int = 0) -> dict:
    """Per-frame waveform-CLASS agreement, and noise-frame counts per side.

    The class of a frame is the waveform-select nibble of $D404 -- `wf & $F0`
    -- so triangle ($1x), sawtooth ($2x), pulse ($4x) and noise ($8x) are the
    four pure classes, a combined waveform ($5x tri+pulse, ...) is its own
    class distinct from either component, and $0x (no waveform selected) is
    "silent". The gate bit and the other control bits (sync, ring, test) are
    deliberately ignored: gating is what the attack metrics already measure,
    and a gate-off voice keeps its waveform latched, so folding the gate in
    would double-count every note length disagreement as a timbre one.

    Frames where *both* sides are class 0 are left out of the denominator,
    mirroring how compare() refuses to let a voice silent in both inflate the
    score; a frame where one side selects a waveform and the other selects
    none counts as a disagreement.

    Noise frames are counted on bit 7 alone (any class containing noise),
    over **all** frames per side, because the question they answer --
    "did we invent drum ticks the player never had?" -- is one-sided.

    `nframes` should be the full trace length (siddump plays seconds*50
    frames regardless of the PSID speed field); when None it is derived from
    the last waveform write seen on either side, which is exact for
    synthetic fixtures and merely truncates a constant tail otherwise.
    """
    if nframes is None:
        last = max((f for v in orig + ours for f, _ in v.wf_events), default=-1)
        nframes = last + 1
    agree = total = tail = o_noise = u_noise = o_fw = u_fw = 0
    # Pooled across voices and reduced ONCE at the end, never a median of
    # per-voice medians: `presets._noise_pitch` pools, and the whole point of
    # this field is that the two agree.
    o_pitch: list[int] = []
    u_pitch: list[int] = []
    per_voice = []
    for a, b in zip(orig, ours):
        # Noise is counted off the *unaligned* timelines: it is a one-sided
        # count of what each side does over its own window, and shifting one of
        # them would drop `lag` frames from that side's total only.
        ta = register_timeline(a.wf_events, nframes)
        tb = register_timeline(b.wf_events, nframes)
        vo_n = sum(1 for x in ta if x & WF_NOISE)
        vu_n = sum(1 for y in tb if y & WF_NOISE)
        vo_fw, vu_fw = _noise_firstwave_frames(ta), _noise_firstwave_frames(tb)
        # The noise PITCH, off the same UNALIGNED timelines and for the same
        # reason. Taken before the alignment below, which would drop `lag`
        # frames from one side only.
        fa = register_timeline(a.freq_events, nframes)
        fb = register_timeline(b.freq_events, nframes)
        o_pitch += [fa[f] for f in range(nframes) if ta[f] & WF_NOISE]
        u_pitch += [fb[f] for f in range(nframes) if tb[f] & WF_NOISE]
        ta, tb = _aligned(ta, tb, lag)
        ea, eb = _aligned(register_timeline(a.adsr_events, nframes),
                          register_timeline(b.adsr_events, nframes), lag)
        va = vt = v_tail = 0
        # Frames since OUR gate last dropped, or None while it is up. The
        # tail rule below needs it: a latched waveform under a closed gate
        # sounds only until its release has run out.
        since_off = None
        for x, y, _, sr in zip(ta, tb, ea, eb):
            cx, cy = x & 0xF0, y & 0xF0
            if y & GATE_BIT:
                since_off = None
            elif since_off is None:
                since_off = 0
            else:
                since_off += 1
            if cx == 0 and cy == 0:
                continue
            # **A waveform latched under a closed gate after its release has
            # run out is not a timbre, and is not charged** (v0.5.480). The
            # original writes $D404 = $00 when a note or the tune ends; ours
            # keeps the last waveform selected with the gate off, which is
            # what every Goattracker voice does and what the silent park
            # holds at the end of a tune. While our release is still running
            # the latched waveform SOUNDS against the original's silence, so
            # those frames stay charged; once it has expired -- the SID's
            # release time for our SR nibble, in frames -- the two are the
            # same silence and only the register differs. Kings of the Beach
            # ingame: 165 of its 192 disagreeing frames were this tail, wave
            # 0.8477 charged and 0.9738 without it; Sanxion has 0 of 14570,
            # because its original never drops the waveform. Counted in
            # `wave_tail_frames` so the exclusion is visible in the row.
            if (cx == 0 and not x & GATE_BIT and since_off is not None
                    and since_off >= _release_frames(sr & 0x0F)):
                v_tail += 1
                continue
            vt += 1
            if cx == cy:
                va += 1
        per_voice.append({
            "wave": (va / vt) if vt else None,
            "frames": vt,
            "tail_frames": v_tail,
            "orig_noise_frames": vo_n,
            "our_noise_frames": vu_n,
            "orig_noise_firstwave_frames": vo_fw,
            "our_noise_firstwave_frames": vu_fw,
        })
        agree += va
        total += vt
        tail += v_tail
        o_noise += vo_n
        u_noise += vu_n
        o_fw += vo_fw
        u_fw += vu_fw
    return {
        "wave": (agree / total) if total else None,
        "wave_frames": round(total),
        "wave_tail_frames": tail,
        "orig_noise_frames": o_noise,
        "our_noise_frames": u_noise,
        # Silent test-bit frames that open a noise run -- the firstwave `$09`
        # our conversion spends on every attack (`_noise_firstwave_frames`).
        # Not noise, so `our_noise_frames` loses each one; printed beside the
        # deficit so it is not read as an emission defect.
        "orig_noise_firstwave_frames": o_fw,
        "our_noise_firstwave_frames": u_fw,
        # 0 rather than None where a side sounds no noise at all, which is the
        # convention `presets._noise_pitch` already uses and which
        # `fidelity_better` reads as "nothing to compare" via its own
        # `cand[3][2] and cand[3][3]` guard.
        "orig_noise_pitch": _median_or_zero(o_pitch),
        "our_noise_pitch": _median_or_zero(u_pitch),
        "wave_voices": per_voice,
    }


def gate_compare(orig: list[Voice], ours: list[Voice],
                 nframes: int, lag: int = 0,
                 forgive: list[set[int]] | None = None) -> dict:
    """Per-frame agreement of the GATE bit -- $D404 bit 0 -- and its direction.

    `forgive` is `gate_nofetch_compare`'s hook and is None for the `gate`
    column, whose figures it leaves exactly as they were: per voice, the set
    of OUR frames (before alignment) whose gate-on-against-original-off
    charge is not counted. Only that charge is dropped; a forgiven frame
    where the two agree is scored as it always was.

    **The bit every other column here ignores.** `wave_compare` says so
    outright and gives a good reason: a gated-off voice keeps its waveform
    latched, so folding the gate into a timbre comparison would double-count
    every note-length disagreement as a wrong waveform. `hold` counts frames
    with a waveform *selected*, `adsr` reads the envelope registers, `tail`
    reads them after the gate closes. The consequence went unnoticed until
    v0.5.269: a change that only opens or closes the gate is invisible to the
    whole report, and `--rest-keyoff` -- 19 files' bytes -- moved one number
    on one file.

    **Scored over the frames that say anything.** Both sides hold the gate on
    for most of a tune, and counting those would put every file in the high
    nineties and move for nothing. This is the overlap of the *gate-off*
    frames -- `|both off| / |either off|`, the same Jaccard shape `pitch`
    uses -- so a conversion that never releases a note scores 0 and one that
    releases at the original's moments scores 1.

    **The direction is reported because the two errors have different fixes.**
    `gate_ours_ringing` is the original silent while we sustain, which is a
    missing note end (a rest we did not read, a release too long). Its
    opposite, `gate_ours_silent`, is a note we ended early or never played.

    Frames neither side has written at all are dropped, the rule
    `wave_compare` states for class 0: an idle voice reads `$00`, which is
    gate-off on both sides, and three silent voices would otherwise score a
    perfect trace.

    **What it can be gamed by**, stated here rather than found later: a
    conversion that plays *fewer notes* has more gate-off frames and can score
    higher for it, exactly as `wave` rises when attacks are deleted. Read it
    next to `retrig` and both sides' note counts, and never alone.

    Aligned by `lag` like the other per-frame columns, because a gate edge is
    an event in time and the packed player reaches its first note several
    frames after the original.
    """
    both = either = ringing = silent = forgiven = 0
    per_voice = []
    for vi, (a, b) in enumerate(zip(orig, ours)):
        ta = register_timeline(a.wf_events, nframes)
        tb = register_timeline(b.wf_events, nframes)
        ta, tb = _aligned(ta, tb, lag)
        # Our frame f sits at aligned index f - lag when lag > 0, else at f.
        skip = ({f - max(lag, 0) for f in forgive[vi]}
                if forgive is not None and vi < len(forgive) else set())
        vb = ve = vr = vs = 0
        sounded = False
        for i, (x, y) in enumerate(zip(ta, tb)):
            sounded = sounded or bool(x or y)
            # A voice neither side has ever written reads $00 on every frame,
            # which is "gate off" on both -- and would score as perfect
            # agreement for the whole trace. `wave_compare` drops the
            # equivalent frames for the same reason; without this a file with
            # one silent voice scored a third of its frames for free, and a
            # conversion that played nothing at all would have scored 1.00.
            #
            # **Only until the voice first sounds.** A `$00` AFTER either
            # side has selected a waveform is a WRITTEN waveform 0 -- the
            # original's player parks every voice on WF 00 when the tune
            # ends -- and both sides' gate is genuinely off there. Skipping
            # those frames too made the column move for the wrong reason:
            # Kings_of_the_Beach_ingame's gate .711 -> .554 when our silent
            # park began writing WF 00, with the disagreeing frames (111
            # ringing) unchanged and only the agreeing tail (45 a voice)
            # leaving the denominator.
            if x == 0 and y == 0 and not sounded:
                continue
            ox, oy = not (x & 0x01), not (y & 0x01)
            if not (ox or oy):
                continue
            if ox and not oy and i in skip:
                forgiven += 1                # the next-note fetch frame
                continue
            ve += 1
            if ox and oy:
                vb += 1
            elif ox:
                vr += 1                      # original silent, we sustain
            else:
                vs += 1                      # we are silent, original sounds
        per_voice.append({"gate": (vb / ve) if ve else None, "frames": ve,
                          "ringing": vr, "silent": vs})
        both += vb
        either += ve
        ringing += vr
        silent += vs
    out = {
        "gate": (both / either) if either else None,
        "gate_frames": either,
        "gate_ours_ringing": ringing,
        "gate_ours_silent": silent,
        "gate_voices": per_voice,
    }
    if forgive is not None:
        out["gate_forgiven"] = forgiven
    return out


def _one_short_notes(v: Voice, nframes: int):
    """`(attack, next attack, waveform timeline)` for every whole note of `v`
    that keeps a waveform up to exactly one frame short of its slot."""
    wf = register_timeline(v.wf_events, nframes)
    attacks = sorted(x for x in v.attack_frames if 0 <= x < nframes)
    for at, stop in zip(attacks, attacks[1:]):      # the last note is cut
        held = 0
        while at + held < stop and wf[at + held] & 0xF0:
            held += 1
        if held == stop - at - 1 and held > 0:
            yield at, stop, wf


def _fetch_given_back(voices: list[Voice], nframes: int) -> list[Voice]:
    """`voices` with every note's `$09` fetch frame (`_ours_firstwave_frame`
    on the last frame of a one-short note) replaced by the frame before it."""
    out = []
    for v in voices:
        lost = [stop - 1 for _, stop, wf in _one_short_notes(v, nframes)
                if _ours_firstwave_frame(wf, stop - 1)]
        if lost:
            wf = register_timeline(v.wf_events, nframes)
            for f in lost:
                wf[f] = wf[f - 1]
            v = dataclasses.replace(v, wf_events=list(enumerate(wf)))
        out.append(v)
    return out


def fetch_frames(orig: list[Voice], ours: list[Voice],
                 nframes: int, lag: int | None = None) -> list[set[int]]:
    """Per OUR voice, the frames a note loses to the next-note fetch.

    Goattracker fetches the next note `gatetimer & $3f` play calls early
    (gplay.c:905) and writes the instrument's firstwave then, so the note
    before it ends on a `$09`-shaped frame: no waveform selected, gate set.
    `hold_census` classifies an instrument `fetch` when its modal note is one
    frame short in an unchanged slot; this returns, for the notes of those
    instruments, the last frame of every note that is exactly one frame short
    of its slot (`held == slot - 1`). A note of a `fetch` instrument that is
    not short that way is left out, as is every note of any other kind --
    `slot`, `short`, `long` ... are real differences and keep their charge.

    **One exception: an instrument that differs by its `$09` frames only.**
    The fetch is a fact about the note that FOLLOWS -- its instrument's
    firstwave -- while the kind is a mode over the instrument's notes. Where
    only some records gate off early (`gate_off_firstwave_instruments`), a
    note followed by one of them keeps a waveform on its last frame and a
    note followed by a `$09` record does not, so the mode reads `match` (or a
    third length takes it) and the `$09` frames of the rest were charged
    (Chimera, 600 s: 553 of them, and no new disagreement). So the census is
    taken a second time with those frames given back (`_fetch_given_back`),
    and an instrument that is `match` or `fetch` there has its `$09` frames
    returned too.
    """
    def keys(side: list[Voice], kinds: tuple[str, ...]) -> set:
        # `hold_populations` is what `hold_census` is built over, one record
        # per population and in its order -- and it, not `paired_keys`, knows
        # the pairs `key_split` adds.
        return {uk for (_, uk, _, _), r
                in zip(hold_populations(orig, side, nframes, lag),
                       hold_census(orig, side, nframes, lag=lag))
                if r["kind"] in kinds}

    fetch_keys = keys(ours, ("fetch",))
    back_keys = keys(_fetch_given_back(ours, nframes), ("match", "fetch"))
    out: list[set[int]] = []
    for v in ours:
        frames: set[int] = set()
        adsr = register_timeline(v.adsr_events, nframes)
        for at, stop, wf in _one_short_notes(v, nframes):
            key = adsr[min(at + 1, nframes - 1)]
            if key in fetch_keys or (key in back_keys and
                                     _ours_firstwave_frame(wf, stop - 1)):
                frames.add(stop - 1)
        out.append(frames)
    return out


def gate_nofetch_compare(orig: list[Voice], ours: list[Voice],
                         nframes: int, lag: int = 0) -> dict:
    """`gate` with the next-note fetch frame not charged -- the `gatenf` column.

    Scored exactly as `gate_compare` (it IS `gate_compare`, given the frames
    from `fetch_frames`): the overlap of the frames each side has the voice
    released. The one frame a conversion's note loses to Goattracker's
    next-note fetch carries a set gate against the original's released one,
    which `gate` charges as a sustained voice. That frame is inaudible (user
    ruling 2026-10-31), so here it leaves the count -- from the numerator's
    complement only: a forgiven frame on which the two sides agree is scored
    as before. `gate` is left alone, as `hold` is by `holdnf`.

    `gate_fetch_forgiven` is how many frames were not charged. Equals `gate`
    on a file with none.
    """
    r = gate_compare(orig, ours, nframes, lag=lag,
                     forgive=fetch_frames(orig, ours, nframes, lag))
    return {"gate_nofetch": r["gate"],
            "gate_fetch_forgiven": r["gate_forgiven"]}


def tie_compare(orig: list[Voice], ours: list[Voice], nframes: int,
                lag: int = 0) -> dict:
    """Same-FRAME tie agreement, beside `tie_ratio`'s count.

    **The count ratio is blind to WHERE a tie lands.** `tie_ratio` is
    `our_ties / orig_ties`: a tie we place one frame off the original's is
    credited exactly as one placed on it, and a phase fix that REMOVES spurious
    ties -- Zoids voice 2 at -t 180, ours-only ties 178 -> 44 with the
    same-frame ties unchanged at 2099 (the opening measurement, d52a1bf;
    historical, re-measure) -- moves the ratio toward 1.00 only by luck of
    the totals and can read as a loss when it is the opposite. This is the
    other half: of the frames on which EITHER side ties, the share on which
    BOTH do.

    A Jaccard, `|both| / |either|`, the shape `pitch` and `gate` use, and
    for the same reason: a side that ties nothing scores 0 and a side that
    ties at exactly the original's frames scores 1. Ties we place on no
    original tie (`tie_ours_only`) and original ties we do not reproduce
    (`tie_orig_only`) are the two directions, reported because they have
    different fixes -- the first is spurious articulation (or phase), the
    second a legato we dropped or re-attacked.

    **Aligned by `lag`** like the other per-frame columns (a tie is an event
    in time), and both sides are cut to the SAME window so a tie the original
    makes past where our shifted trace ends is not charged as dropped.
    Frames are exact: no tolerance, the whole point being the frame.

    **Blind in the same two ways `tie_ratio` is**, stated here rather than
    found later: it is siddump's note-table classification, not a player
    fact; and at multiplier>1 a tie that lands and moves on inside one frame
    is never printed for us (so `tie_orig_only` is biased high there, and
    `--equal-calls` removes it). `None` when neither side ties.

    **And blind to whether anyone can HEAR the tie** -- a third blindness,
    recorded rather than corrected: siddump names a frequency step on a voice
    whose envelope is already at zero exactly as it names one on a sounding
    note. So the two one-sided counts carry their reasons, none of which
    changes any figure above:

    * `tie_orig_only_silent` / `tie_ours_only_silent`: of those ties, the
      ones on a frame where THAT side's envelope is at zero
      (`audible_frames`, the rule `depth` cuts on). A pitch change
      nobody hears; a voice without waveform events counts as audible.
    * `tie_orig_only_firstwave`: original ties on the frame our voice spends
      on its firstwave (`_is_firstwave_frame`: below $10 with the test bit,
      the frame before our attack). siddump prints no note on a frame below
      $10, so nothing we do there reads as a tie, and an original stepping
      its arpeggio there is charged to us, one per note. At -S1 the frame
      writes no frequency at all (Zoids, 135 of 135 in 60 s); at -S2 Last_V8
      writes the original's own step on it -- printed `751A  ... ..`
      against the original's `7518 (A-6 D1)` -- and is still charged.

    Measured at be0aeb1, `fidelity.py <corpus> -t 180 --presets`, 95 rows
    (89 measured), every field both carry equal to that commit's
    build/fidelity.json but the label and timings (the run omitted `--sound`
    and the censuses; task pre-attack-frame-swallows-arp-tie; historical):
    23541 of the corpus's 250840 orig-only ties are firstwave, on 53 rows;
    32484 orig-only and 9024 ours-only ties are silent. Zoids is the pure
    case -- firstwave 871, every one also silent (voice 2: 452 of 452
    orig-only; voice 3: 346 of 354): its player writes ADSR $0000 two frames
    before each attack and goes on stepping the octave arpeggio into a
    voice it has silenced, and our `$09` frame is silent too, so the two
    sound the same and the column charges us. IK_plus is the other face --
    1203 firstwave, 15 of them silent: there the frame is an audible
    release (or a held gate) that the `$09` cuts, the one-frame-per-note
    trade `instruments.py`'s `FIRSTWAVE_TESTBIT` note already prices.
    """
    lo = max(0, lag)
    hi = min(nframes, nframes + lag)
    same = ours_only = orig_only = 0
    orig_silent = ours_silent = orig_first = 0
    per_voice = []
    for a, b in zip(orig, ours):
        ot = {f + lag for f in a.tie_frames if lo <= f + lag < hi}
        ut = {f for f in b.tie_frames if lo <= f < hi}
        vs, vu, vo = len(ot & ut), len(ut - ot), len(ot - ut)
        a_aud = audible_frames(a, nframes)
        b_aud = audible_frames(b, nframes)
        b_wf = register_timeline(b.wf_events, nframes) if b.wf_events else None
        b_att = set(b.attack_frames)
        vos = sum(1 for f in ot - ut if a_aud is not None and not a_aud[f - lag])
        vus = sum(1 for f in ut - ot if b_aud is not None and not b_aud[f])
        vof = sum(1 for f in ot - ut
                  if b_wf is not None and _is_firstwave_frame(b_wf, b_att, f))
        per_voice.append({
            "tie_agreement": (vs / (vs + vu + vo)) if (vs + vu + vo) else None,
            "same": vs, "ours_only": vu, "orig_only": vo,
            "orig_only_silent": vos, "ours_only_silent": vus,
            "orig_only_firstwave": vof})
        same += vs
        ours_only += vu
        orig_only += vo
        orig_silent += vos
        ours_silent += vus
        orig_first += vof
    either = same + ours_only + orig_only
    return {
        "tie_agreement": (same / either) if either else None,
        "tie_same_frame": same,
        "tie_ours_only": ours_only,
        "tie_orig_only": orig_only,
        "tie_orig_only_silent": orig_silent,
        "tie_ours_only_silent": ours_silent,
        "tie_orig_only_firstwave": orig_first,
        "tie_voices": per_voice,
    }


def tie_audibility(orig: list[Voice], ours: list[Voice], nframes: int) -> dict:
    """`tie_ratio`'s count split by whether anyone can HEAR the tie, per side.

    **`tie_ratio` counts every frame siddump printed a note on**, and siddump
    prints one for a frequency write that lands on a note pitch even when the
    gate is off and the envelope is at zero -- a voice the player is merely
    parking, or still stepping an arpeggio into after silencing it. Those are
    ties nobody hears. Hunter_Patrol's first 60 s (task
    tie-column-counts-silent-frames; opened at 3b1c66d, historical): 215 of
    voice 1's 333 original ties and 116 of voice 2's 183 sit in the gate-off
    intro.

    Each side's ties are read against THAT side's own `audible_frames` (attack
    to `envelope_zero_frame`; every frame before the first attack is silent),
    so no `lag` is needed -- the same shift-invariance `tie_ratio` has -- and
    a tie on a frame past `nframes` is neither silent nor audible, it is not
    counted at all. Reported BESIDE `tie_ratio`, which is unchanged:

    * `orig_ties_silent` / `our_ties_silent`: ties on a frame where that
      side's envelope is at zero.
    * `tie_ratio_audible`: `(our_ties - our_ties_silent) / (orig_ties -
      orig_ties_silent)`, the ratio over ties a listener can hear. `None`
      when the original has no audible tie.
    * `tie_audible_voices`: the same four figures per voice (`orig_ties`,
      `orig_ties_silent`, `our_ties`, `our_ties_silent`, plus that voice's
      `tie_ratio_audible`), so a single-voice defect (Hunter_Patrol voices
      1 and 2) is not read only through the file total.

    A voice with no waveform events cannot show its gate, so none of its ties
    is called silent (`audible_frames` returns `None`). Omitted under
    `--equal-calls` and `--vice`, which do not walk the traces against
    `nframes`.
    """
    def one(v: Voice) -> tuple[int, int]:
        aud = audible_frames(v, nframes)
        silent = 0
        if aud is not None:
            silent = sum(1 for f in v.tie_frames
                         if 0 <= f < nframes and not aud[f])
        return v.ties, silent

    def ratio(ot: int, os_: int, ut: int, us: int):
        return ((ut - us) / (ot - os_)) if ot - os_ else None

    per_voice = []
    ot = os_ = ut = us = 0
    for a, b in zip(orig, ours):
        vo, vos = one(a)
        vu, vus = one(b)
        per_voice.append({
            "orig_ties": vo, "orig_ties_silent": vos,
            "our_ties": vu, "our_ties_silent": vus,
            "tie_ratio_audible": ratio(vo, vos, vu, vus)})
        ot += vo; os_ += vos; ut += vu; us += vus
    # A voice present on one side only still counts in the file totals.
    for extra, is_orig in ((orig[len(ours):], True), (ours[len(orig):], False)):
        for v in extra:
            t, sl = one(v)
            if is_orig:
                ot += t; os_ += sl
            else:
                ut += t; us += sl
    return {
        "orig_ties_silent": os_,
        "our_ties_silent": us,
        "tie_ratio_audible": ratio(ot, os_, ut, us),
        "tie_audible_voices": per_voice,
    }


def _is_firstwave_frame(wf: list[int], attacks: set[int], f: int) -> bool:
    """`f` is the note-init call's `FIRSTWAVE_TESTBIT` frame: no waveform
    selected, the test bit set, and the gate edge siddump names the note on
    is the very next frame. The predicate `_noise_firstwave_frames` uses,
    keyed on the attack instead of on noise."""
    return (0 <= f < len(wf) and not wf[f] & 0xF0 and bool(wf[f] & WF_TEST)
            and f + 1 in attacks)


def audible_frames(v: Voice, nframes: int) -> list[bool] | None:
    """Per frame, whether `v`'s envelope can be sounding: each note runs from
    its gate rising edge to `envelope_zero_frame`, and every frame outside
    such a span -- including all of them before the first attack -- is
    silent. `None` for a voice with no waveform events (the gate cannot be
    seen), which callers read as audible, as `oscillation_depths` does."""
    if not v.wf_events:
        return None
    wf = register_timeline(v.wf_events, nframes)
    env = register_timeline(v.env_adsr_events or v.adsr_events, nframes)
    out = [False] * nframes
    atk = sorted(f for f in v.attack_frames if 0 <= f < nframes)
    for j, s in enumerate(atk):
        e = atk[j + 1] if j + 1 < len(atk) else nframes
        for f in range(s, envelope_zero_frame(wf, env, s, e)):
            out[f] = True
    return out


GATE_KINDS = ("retrigger", "matched", "short", "held")


def gate_runs(timeline: list[int]) -> list[tuple[int, int]]:
    """(start, length) of every stretch the voice is released.

    A frame the voice has never been written at all reads `$00`, which is
    gate-off and is not a release; `gate_compare` drops those for the same
    reason and so does this.
    """
    out, start = [], None
    for i, x in enumerate(timeline):
        released = x and not (x & 1)
        if released and start is None:
            start = i
        elif not released and start is not None:
            out.append((start, i - start))
            start = None
    if start is not None:
        out.append((start, len(timeline) - start))
    return out


def gate_census(orig: list[Voice], ours: list[Voice], nframes: int,
                lag: int = 0) -> list[dict]:
    """Every release the ORIGINAL makes, classified by what we did there.

    The `gate` column says the overlap is 39% corpus-wide; this says what the
    other 61% is, which is the difference between a number and a queue. One
    record per release the original makes, on the frames it makes it:

    * `retrigger` -- one frame long, the edge a player makes closing the gate
      at the end of an untied note where the next note follows immediately.
      **944 of the corpus's 46996, 2.0%**, and that share is a statement
      about the instrument rather than the players: siddump samples the
      registers once per frame, so a gate that falls and rises inside one
      frame leaves no edge at all, and only the edges that happen to span a
      frame boundary survive. `--vice` traces at 312 samples a frame and
      would fill this bucket properly. Two files I checked first read zero
      and I nearly wrote that down as the corpus figure.

      This bucket is also where a hand-rolled probe of mine put 170 of
      Zoolook's 210 releases, by tracing the *original* at `-m3` -- the
      multiplier belongs to our side only (`_measure` traces the original at
      `-m1`), and running a 50 Hz tune three times too fast manufactures
      exactly the short edges it then reported. Take the measurement from the
      tool.
    * `matched` -- longer than a frame, and we release for at least half of
      it. The rest is a rest on both sides.
    * `short` -- we release, but for less than half. A note whose end we place
      right and whose silence we cut short.
    * `held` -- we never release at all. This is the queue: the original rests
      and we sustain straight through it.

    Aligned by `lag`, like the column.
    """
    recs = []
    for v, (a, b) in enumerate(zip(orig, ours)):
        ta = register_timeline(a.wf_events, nframes)
        tb = register_timeline(b.wf_events, nframes)
        ta, tb = _aligned(ta, tb, lag)
        for start, length in gate_runs(ta):
            if start + length > len(tb):
                break                       # runs past the aligned window
            # `not (tb[i] & 1)` and **not** `tb[i] and not (tb[i] & 1)`:
            # a voice we have never written reads `$00`, which is no waveform
            # and no gate -- released, and silent. `gate_compare` scores that
            # as agreement, and the census has to say the same thing or it is
            # explaining a different number from the one printed. Copying the
            # nonzero guard from `gate_runs`, where it belongs (a voice the
            # *original* never plays is not a release it makes), put 8889
            # frames across 38 runs into `held` -- Pygmies Revenge's 1024,
            # Master of Magic's 768 -- every one of them a voice the original
            # had not entered and we had not either.
            ours_off = sum(1 for i in range(start, start + length)
                           if not (tb[i] & 1))
            if length == 1:
                kind = "retrigger"
            elif ours_off == 0:
                kind = "held"
            elif ours_off * 2 >= length:
                kind = "matched"
            else:
                kind = "short"
            recs.append({"voice": v + 1, "frame": start, "frames": length,
                         "ours_off": ours_off, "kind": kind})
    return recs


def gate_census_by_voice(recs: list[dict]) -> dict[int, dict[str, dict[str, int]]]:
    """Split census records the file-level table collapses -- by voice.

    Returns `{voice: {kind: {"runs": n, "frames": frames_we_ring}}}`, `voice`
    being the record's own 1-indexed field (already carried by every record
    since the census was written, and never read until now). Summing every
    voice's `frames` for a kind reproduces that kind's "frames we ring" total
    from the file-level table, because this is the same quantity
    (`frames - ours_off`) grouped one level finer rather than a different
    measurement.

    This is the fix for "a per-voice question can't be answered from the
    census": Auf Wiedersehen Monty's gate row reads voice 0 (`gate_voices`
    index) at 48.06%, voice 1 at 56.90%, voice 2 at only 15.08% -- and before
    this function existed, nothing could say *which* voice the file's 219
    `held` runs belonged to. Split, they are 67 / 46 / 106 (`voice` 1/2/3
    here, i.e. `gate_voices` index 0/1/2) -- voice 2 alone carries very nearly
    half of them, which is consistent with it being the one the gate column
    reads worst. Summed across all four kinds the three voices give
    336 + 473 + 455 = 1264 frames we ring, against that row's own
    `gate_ours_ringing` of 1266: the 2-frame gap is `gate_runs` dropping a
    release that starts inside the aligned window but extends past it
    (`# runs past the aligned window`, in `gate_census`) where `gate_compare`
    instead just stops at the shorter of the two zipped traces -- a boundary
    difference between the two reductions of the same signal, not a defect in
    the split.
    """
    out: dict[int, dict[str, dict[str, int]]] = {}
    for r in recs:
        by_kind = out.setdefault(r["voice"],
                                  {k: {"runs": 0, "frames": 0} for k in GATE_KINDS})
        cell = by_kind[r["kind"]]
        cell["runs"] += 1
        cell["frames"] += r["frames"] - r["ours_off"]
    return out


def gate_census_report(rows: list[dict]) -> str:
    """The gate census over a whole run -- a queue, not a measurement."""
    recs = [dict(r, file=row["file"]) for row in rows
            for r in row.get("gate_census") or []]
    files = sum(1 for r in rows if r.get("gate_census"))
    out = ["# Gate census", "",
           f"{len(recs)} release(s) the original makes, across {files} "
           "file(s), classified by what the conversion did on those frames. "
           "`retrigger` is the one-frame edge a player makes at the end of "
           "an untied note; it is a small share because siddump samples once "
           "a frame and an edge inside a frame leaves none. `short` is a "
           "release we make and cut off early; `held` is the queue -- the "
           "original rests and we sustain straight through it.", ""]
    if not recs:
        return "\n".join(out)
    counts = Counter(r["kind"] for r in recs)
    frames = Counter()
    for r in recs:
        frames[r["kind"]] += r["frames"] - r["ours_off"]
    out += ["| kind | runs | share | frames we ring |", "|---|---:|---:|---:|"]
    for k in GATE_KINDS:
        n = counts.get(k, 0)
        out.append(f"| {k} | {n} | {100 * n / len(recs):.1f}% | {frames[k]} |")
    out += ["", "## By voice", "",
            "A gate deficit is a per-voice question -- the table above sums "
            "over the whole file, and `gate`'s own per-voice split can read "
            "wildly different voices as one number (Auf Wiedersehen Monty: "
            "48.06% / 56.90% / 15.08%). Same reduction as the table above, "
            "one level finer; `voice` is 1-indexed (`gate_voices` index + 1).",
            "", "| voice | kind | runs | share | frames we ring |",
            "|---:|---|---:|---:|---:|"]
    by_voice = gate_census_by_voice(recs)
    for v in sorted(by_voice):
        v_total = sum(c["runs"] for c in by_voice[v].values())
        for k in GATE_KINDS:
            n = by_voice[v][k]["runs"]
            share = f"{100 * n / v_total:.1f}%" if v_total else "-"
            out.append(f"| {v} | {k} | {n} | {share} | "
                       f"{by_voice[v][k]['frames']} |")
    out += ["", "## Where the held ones are", "",
            "| file | voice | runs | frames | longest |",
            "|---|---:|---:|---:|---:|"]
    per = {}
    for r in recs:
        if r["kind"] != "held":
            continue
        e = per.setdefault((r["file"], r["voice"]), [0, 0, 0])
        e[0] += 1
        e[1] += r["frames"]
        e[2] = max(e[2], r["frames"])
    for (name, v), (n, f, longest) in sorted(per.items(), key=lambda kv: -kv[1][1]):
        out.append(f"| {name} | {v} | {n} | {f} | {longest} |")
    return "\n".join(out) + "\n"


# $D404 bit 0. Gate-off does not mean silent: it starts the release
# phase, which is still sounding -- see adsr_compare's census.
GATE_BIT = 0x01


# The release nibble of the 16-bit pair ($D406 bits 0-3). `--cut-release`
# zeroes it on our side, so under that option it cannot be compared.
RELEASE_NIBBLE = 0x000F


def adsr_compare(orig: list[Voice], ours: list[Voice],
                 nframes: int, lag: int = 0,
                 mask_release: bool = False) -> dict:
    """Per-frame, per-voice agreement of the envelope registers $D405/$D406.

    Built exactly like wave_compare: the ADSR pair is sparse, so each side's
    last written value is carried forward and the two per-frame views are
    compared value for value. The whole 16-bit pair is compared -- attack,
    decay, sustain and release are one envelope and a conversion that gets
    three of the four right is not playing the same sound.

    Frames where *both* sides read $0000 are left out of the denominator, the
    same rule wave_compare uses for class 0: a voice no player has ever given
    an envelope is not evidence either way. A frame where one side has an
    envelope and the other still reads zero counts as a disagreement.

    Gating is deliberately not consulted in the SCORE, and the reason first
    written here was wrong in a way worth keeping: it said the envelope of a
    silent frame "is still the envelope the next note will open with". It is
    not -- both players reload the pair from the instrument at the next
    gate-on (gplay.c:397-398, player.s:882-892), which is what
    `patterns.py:389-393` already says. The reason that survives is the second
    one: folding the gate in here would re-measure the note lengths the attack
    columns already measure.

    **A PROPOSAL TO DROP THE GATED-OFF FRAMES WAS REFUTED BY MEASURING IT, and
    the numbers are recorded because the proposal is a natural one to have
    again.** The argument was that AD governs nothing while the gate is off,
    so those frames are unhearable and flatter nothing by leaving. On
    5_Title_Tunes that happened to be true -- its differing register is AD,
    SR-only differs on 0 frames -- and generalising from it is the trap.
    Censused over all 83 convertible files, 243436 disagreeing frames:

        both sides gated off        71945   29.6% of the deficit
          release nibble the same   23281   32.4% of those -- inaudible
          release nibble DIFFERS    48664   67.6% of those -- AUDIBLE

    **Those figures are the harness's own, and a scratch probe got them
    wrong first** -- it read 78395/49000 because it traced a flat 60 s where
    `original_ended` shortens the window for Geoff Capes and Kings of the
    Beach, and Geoff Capes alone is 6915 gated-off frames of surplus loop.
    That is the standing rule about a probe re-deriving what the harness has
    already resolved, caught here by the shipped row disagreeing with the
    probe that motivated it. Take these from `adsr_gated_off` in the row.

    **A gate-off frame is not a silent frame**: gate-off begins the RELEASE
    phase, which is still sounding, and the release nibble is what governs it.
    Dropping all 71945 would discard 48664 frames of a real, audible
    difference -- the same shape as v0.5.200, where widening a window to a
    minimum "could not depend on which frame the player writes on" and
    silently scored every instrument as cut. Only 9.6% of the column's total
    deficit (23281 of 243436) is genuinely unhearable, and that is not enough
    to be worth a denominator that can only ever move the score upward.

    The split is REPORTED instead of acted on: `adsr_gated_off` and
    `adsr_gated_off_audible` ride in the row, so a reader can see how much of
    a given file's deficit is release-phase disagreement without trusting this
    paragraph. Battle of Britain is the case that decides it: 3717 of its
    gated-off frames carry 3030 that differ in release, and every one of them
    is a tail the two sides do not share.

    **`mask_release`** (the row passes `opts["cut_release"]`) drops the release
    nibble from the compare, both sides. `--cut-release` writes $xx?0 where the
    original has $xx?F, so with it on the whole-pair compare scored a correct
    AD and sustain as a disagreement forever (Samantha Fox 380, Warhawk 1055+,
    Kentilla 1445 gate-on frames after 922c782). The cost is a stated
    blindness: with the mask on, `adsr` cannot see a wrong release. The
    unmasked figure rides in the row as `adsr_exact`, and the mask is applied
    to every frame, not only the frames cut_release touches (it cannot be told
    from them here). `adsr_gated_off_audible` still reads the release nibble.
    `vice_register_compare` applies the same mask under `--vice`.

    `lag` is the startup latency from `startup_lag`, applied for the reason
    given there: this walks the traces frame against frame, and a packed .sid
    reaches its first note a few frames after the original does.

    Baseline: v0.5.71 measured this by hand at 54.2% before its sustain-nibble
    and hard-restart fixes and 66.2% after, over the 83 convertible files.
    Both fixes are shipped and in `presets.json`'s `always` block, so this
    column reproducing the post-fix figure is the check that it measures the
    same thing. That baseline predates the alignment and so is not comparable
    to a figure taken with a nonzero lag.
    """
    agree = total = 0
    # Disagreeing frames where BOTH sides are gated off, and how many of those
    # differ in the release nibble. Counted rather than acted on -- see the
    # census above. The gate is $D404 bit 0, the bit gate_compare owns and
    # every other column here ignores.
    off = off_audible = 0
    exact = 0
    keep = ~RELEASE_NIBBLE if mask_release else -1
    per_voice = []
    for a, b in zip(orig, ours):
        ta, tb = _aligned(register_timeline(a.adsr_events, nframes),
                          register_timeline(b.adsr_events, nframes), lag)
        wa, wb = _aligned(register_timeline(a.wf_events, nframes),
                          register_timeline(b.wf_events, nframes), lag)
        va = vt = 0
        for x, y, ga, gb in zip(ta, tb, wa, wb):
            if x == 0 and y == 0:
                continue
            vt += 1
            if x == y:
                exact += 1
            if (x & keep) == (y & keep):
                va += 1
            elif not ((ga or 0) & GATE_BIT) and not ((gb or 0) & GATE_BIT):
                off += 1
                if (x & 0x0F) != (y & 0x0F):
                    off_audible += 1
        per_voice.append({"adsr": (va / vt) if vt else None, "frames": vt})
        agree += va
        total += vt
    return {
        "adsr": (agree / total) if total else None,
        "adsr_frames": total,
        "adsr_exact": (exact / total) if total else None,
        "adsr_release_masked": bool(mask_release),
        "adsr_voices": per_voice,
        "adsr_gated_off": off,
        "adsr_gated_off_audible": off_audible,
    }


class _EnvLevel:
    """A frame-stepped SID envelope level, one voice, one side.

    The cycle-budget model `adsr_audible_compare` needs ONLY to know whether a
    released voice has run down to level zero: PAL 19656 cycles a frame, the
    6581 rate periods (`SID_RATE_PERIOD`), the exponential divider (1, 2, 4,
    8, 16, 30 below $FF, $5D, $36, $1A, $0E, $06). It is an approximation, not
    reSID -- no delay bug, no sustain-below-level glitches -- and is good for
    that one question; do not widen it into a loudness model.

    Call `phase` (the state at the START of the frame, after the gate edge),
    then `step` with the frame's ADSR pair.
    """

    def __init__(self) -> None:
        self.level = 0
        self.state = "R"
        self.gate = 0
        self.acc = 0

    @staticmethod
    def _divisor(level: int) -> int:
        for above, div in ((93, 1), (54, 2), (26, 4), (14, 8), (6, 16)):
            if level > above:
                return div
        return 30

    def phase(self, adsr: int, gate: int) -> str:
        """'A' attack, 'D' decay, 'S' sustain, 'R' release, 'Z' released to 0."""
        if gate and not self.gate:
            self.state = "A"
        if not gate and self.gate:
            self.state = "R"
        self.gate = gate
        if not gate:
            return "Z" if self.level == 0 else "R"
        if self.state == "A":
            return "A"
        return "D" if self.level > ((adsr >> 4) & 15) * 17 else "S"

    def step(self, adsr: int) -> None:
        sustain = ((adsr >> 4) & 15) * 17
        if self.gate and self.state == "A":
            period = SID_RATE_PERIOD[(adsr >> 12) & 15]
            n, self.acc = divmod(PAL_FRAME_CYCLES + self.acc, period)
            if self.level + n >= 255:
                self.level, self.state, self.acc = 255, "D", 0
            else:
                self.level += n
            return
        if self.gate:
            floor, nibble = sustain, (adsr >> 8) & 15
        else:
            floor, nibble = 0, adsr & 15
        if self.level <= floor:
            return
        period = SID_RATE_PERIOD[nibble]
        budget = PAL_FRAME_CYCLES + self.acc
        while self.level > floor:
            cost = period * self._divisor(self.level)
            if budget < cost:
                break
            budget -= cost
            self.level -= 1
        self.acc = budget if self.level > floor else 0


def adsr_audible_compare(orig: list[Voice], ours: list[Voice],
                         nframes: int, lag: int = 0,
                         mask_release: bool = False,
                         forgive: list[set[int]] | None = None) -> dict:
    """`adsr` with the frames the SID cannot hear not charged -- the `adsrnf`
    column.

    Walks the frames exactly as `adsr_compare` does (same alignment, same
    `x == 0 and y == 0` skip, same `mask_release`), and leaves a DISAGREEING
    frame out of the count when the gate is off on BOTH sides and no differing
    nibble governs the sound on either:

    * `a1` -- both envelopes have released to level zero: nothing sounds, so
      no nibble governs, the release one included;
    * `a2` -- a release is still running (so only the release nibble governs)
      and only A, D or S differ. With `mask_release` the release nibble is
      never in the difference, so every gate-off frame of that shape is
      forgiven; without it a differing release nibble keeps its charge.

    Both players reload the pair from the instrument at the next gate-on
    (gplay.c:397-398, player.s:882-892), which is why a gate-off A/D/S
    difference is inaudible; the gate-on frame carries its own charge if the
    pair is still wrong there. The classes are `a1`/`a2` of the 2026-11-01
    census of the twenty songs under .80 (class (a) as a whole was 83.6% of
    their 139845 missing frames; a1 + a2 were 106821 of them, 76.4%, the rest
    of (a) being frames where the gates differ, which this does not forgive;
    historical, re-measure).

    **Frames leave the denominator rather than being credited as agreement**
    (as `gate_nofetch_compare` does), so a real miss beside them is not
    diluted. A frame where the two gates DIFFER is never forgiven -- one side
    is gated on, the nibbles of the sustaining side govern, and the `gate`
    column owns the disagreement. A gated frame is never forgiven, A/D/S
    included.

    **Blind to** whatever the level model above gets wrong at the edge of the
    release (it is a frame-stepped approximation, not reSID, so a frame
    either side of the true zero can be misfiled between a1 and a2 -- with
    the release nibble masked that moves nothing, since both are forgiven),
    and to anything the pair does AFTER the gate-off that is audible only
    through the next note (an instrument reload that never comes). `adsr` is
    unchanged and stays the strict reading.

    **The next-note fetch frame** (`forgive`, the `fetch_frames` sets; None
    leaves every figure as it was). Goattracker fetches the next note early and
    writes its instrument's pair together with the `$09` firstwave, so on that
    frame ours is gated on and carries the NEW pair while the original is still
    on its released note and writes the same pair one frame later. `gatenf` and
    `holdnf` already do not charge that frame (user ruling 2026-10-31: inaudible
    -- the `$09` selects no waveform, so the early attack starts under test and
    zero output). It is forgiven here only where the pair ours writes IS the
    pair the original has on the NEXT frame (release nibble masked as above); a
    fetch frame carrying any other pair keeps its charge. Mega_Apocalypse's
    voice 1 swaps its pair on every note, which put 638 of its 661 missing
    frames on this one frame (v0.5.685, historical).

    `adsr_nf_forgiven` is how many frames were not charged (`_zero` the a1
    share, `_ads` the a2, `_fetch` the fetch frame). Equals `adsr` on a file
    with none.
    """
    agree = total = 0
    forgiven = zero = ads = fetch = 0
    keep = ~RELEASE_NIBBLE if mask_release else -1
    per_voice = []
    for vi, (a, b) in enumerate(zip(orig, ours)):
        ta, tb = _aligned(register_timeline(a.adsr_events, nframes),
                          register_timeline(b.adsr_events, nframes), lag)
        wa, wb = _aligned(register_timeline(a.wf_events, nframes),
                          register_timeline(b.wf_events, nframes), lag)
        ea, eb = _EnvLevel(), _EnvLevel()
        skip = ({f - max(lag, 0) for f in forgive[vi]}
                if forgive is not None and vi < len(forgive) else set())
        va = vt = 0
        for i, (x, y, ga, gb) in enumerate(zip(ta, tb, wa, wb)):
            ga, gb = (ga or 0) & GATE_BIT, (gb or 0) & GATE_BIT
            pa, pb = ea.phase(x, ga), eb.phase(y, gb)
            ea.step(x)
            eb.step(y)
            if x == 0 and y == 0:
                continue
            if (x & keep) == (y & keep):
                va += 1
                vt += 1
                continue
            if (i in skip and not ga and gb and i + 1 < len(ta)
                    and (ta[i + 1] & keep) == (y & keep)):
                fetch += 1                   # the next-note fetch frame
                forgiven += 1
                continue
            if not ga and not gb:
                if pa == "Z" and pb == "Z":
                    zero += 1
                    forgiven += 1
                    continue
                if not (((x ^ y) & keep) & RELEASE_NIBBLE):
                    ads += 1
                    forgiven += 1
                    continue
            vt += 1
        per_voice.append({"adsr_nf": (va / vt) if vt else None, "frames": vt})
        agree += va
        total += vt
    return {
        "adsr_nf": (agree / total) if total else None,
        "adsr_nf_frames": total,
        "adsr_nf_forgiven": forgiven,
        "adsr_nf_forgiven_zero": zero,
        "adsr_nf_forgiven_ads": ads,
        "adsr_nf_forgiven_fetch": fetch,
        "adsr_nf_voices": per_voice,
    }


# The ADSR bits an instrument key may be built from.
#
# `$D405/$D406` is a verbatim per-instrument copy of the record on the
# original's side and **not** on ours: `--cut-release` -- in `presets.json`'s
# `always` block -- zeroes the release nibble wherever the player ends a note
# by writing both envelope registers, and `--sustain-exact` off additionally
# clears the sustain's low bit. A key holding a field the conversion alters
# cannot match across the two sides, and the columns keyed this way were
# silently comparing a fraction of what they could: Las Vegas Video Poker
# joined **1** of the 6 envelope pairs its original sounds, so `onset` printed
# 100% and `hold` 0% from a single instrument.
#
# `release_tails` has masked from the start, because it *measures* the release
# and § 7.xxxx caught it that way. Three neighbours read that lesson,
# correctly concluded it did not apply to them -- they do not measure the
# release -- and kept a key the conversion rewrites underneath them. The rule
# is wider than the case that produced it: **a key must not contain a field
# the conversion alters, whether or not the column measures it.** Named here
# so there is one of it (§ 7.uuuuu).
INSTRUMENT_KEY_MASK = 0xFFF0


def instrument_key(adsr: int) -> int:
    """An ADSR pair reduced to the bits both sides are known to preserve."""
    return adsr & INSTRUMENT_KEY_MASK


def paired_keys(a: dict, b: dict) -> list[tuple[int, int]]:
    """(their key, our key) for every instrument the two sides share.

    **Exact first, masked only as a fallback, and only when unambiguous.**
    Keying both sides masked would recover the instruments `--cut-release`
    hides -- Las Vegas Video Poker joins 1 of 6 exactly and 6 of 6 masked --
    but it also merges instruments that genuinely differ only in their
    release: 126 of the corpus's 1323, 9.5%, with Thrust losing 6 of 22. That
    is trading one attribution error for another, and § 7.zzzz is what a
    merged key costs -- a modal shape taken over two instruments compares
    neither.

    So an exact match wins wherever there is one, and a masked match is taken
    only for keys left over on both sides and only where exactly one candidate
    remains. Instruments that really do differ only in release keep their own
    identity whenever the conversion preserved it.
    """
    pairs = [(k, k) for k in a if k in b]
    rest_a = [k for k in a if k not in b]
    rest_b = [k for k in b if k not in a]
    for ka in rest_a:
        hits = [kb for kb in rest_b
                if instrument_key(kb) == instrument_key(ka)]
        if len(hits) != 1:
            continue
        kb = hits[0]
        # ...and only if no *other* leftover of theirs wants the same one.
        if sum(1 for k in rest_a
               if instrument_key(k) == instrument_key(kb)) != 1:
            continue
        pairs.append((ka, kb))
    return pairs


@dataclass
class KeySplit:
    """How to read OUR notes where one of our keys stands for several of theirs.

    `ours` maps `(voice, attack frame)` of one of our notes to the key to read
    it under: the key of the original note it pairs with, or None where it
    pairs with no original note of the family and is left out. `raw` maps an
    original key to the key our notes carry for it (the modal one), for the
    reports that name our key. See `key_split`.
    """
    ours: dict
    raw: dict


def _attack_keys(voices: list[Voice], nframes: int) -> list[list]:
    """Per voice, `[(attack, key)]` for every attack, keyed as `onset_shapes`
    and `_sound_notes` key a note: the ADSR latched one frame after it."""
    out = []
    for v in voices:
        adsr = register_timeline(v.adsr_events, nframes)
        out.append(sorted((a, adsr[min(a + 1, nframes - 1)])
                          for a in v.attack_frames if 0 <= a < nframes))
    return out


def _note_partners(theirs: list[list], ours: list[list],
                   lag: int | None = None) -> list[dict]:
    """Per voice, `{index of our note: index of their note}`, one to one.

    `onset_timing_compare`'s pairing: every original attack is paired to an
    attack of ours within `ONSET_TIMING_WINDOW` of `attack + lag`, the closest
    pair claiming first, same voice only. `lag` is the caller's
    `startup_lag` less `pitch_anchor_shift`, exactly as that column takes it.

    **Without a lag the offset is estimated, and badly on dense notes**: the
    median distance to the nearest attack of ours within `SPLIT_PAIR_REACH`.
    Ninja's notes are 9 frames apart, so the nearest attack is the right one
    (+6) for some notes and the previous one (-2) for others, and the median
    can land on either. It is the fallback for a caller that has no lag
    (`presets.py`), not the reading to prefer.
    """
    if lag is None:
        offsets = []
        for ta, ob in zip(theirs, ours):
            xs = [x for x, _ in ob]
            for at, _ in ta:
                j = bisect.bisect_left(xs, at)
                near = [xs[i] - at for i in (j - 1, j) if 0 <= i < len(xs)]
                if near:
                    d = min(near, key=lambda d: (abs(d), d))
                    if abs(d) <= SPLIT_PAIR_REACH:
                        offsets.append(d)
        if not offsets:
            return [{} for _ in theirs]
        offsets.sort()
        off = offsets[len(offsets) // 2]
    else:
        off = lag
    out = []
    for ta, ob in zip(theirs, ours):
        cands = []
        for i, (at, _) in enumerate(ta):
            lo = bisect.bisect_left(ob, (at + off - ONSET_TIMING_WINDOW,))
            for j in range(lo, len(ob)):
                d = ob[j][0] - (at + off)
                if d > ONSET_TIMING_WINDOW:
                    break
                cands.append((abs(d), i, j))
        cands.sort()
        got: dict = {}
        used: set = set()
        for _d, i, j in cands:
            if i in used or j in got:
                continue
            used.add(i)
            got[j] = i
        out.append(got)
    return out


def key_split(orig: list[Voice], ours: list[Voice],
              nframes: int, lag: int | None = None) -> KeySplit | None:
    """Split an OUR key that stands for more than one original key.

    **The collision.** `--cut-release` zeroes the release nibble on our side
    only, so two original instruments that differ ONLY in it (Ninja `$3800`
    and `$380A`, Last_V8 `$0FF0` and `$0FF8`) are one key of ours. `paired_keys`
    joins exact keys first, so `$3800` meets our `$3800` -- whose notes are
    both records' -- and `$380A` is left with no partner at all: `onset`
    compared the modal shape of 954 notes of ours with the 86 of one record,
    and read 10/11 although every one of the 954 notes opens as its original
    does (a per-note probe: 0 mismatches over ~1500 paired notes).

    **The fix is to pair note by note where the key is ambiguous.** For every
    instrument-key family (`instrument_key`) in which an original key is left
    unpaired by `paired_keys` while ours has notes, each note of ours is read
    under the key of the original note it pairs with (`_note_partners`), and a
    note that pairs with no original note of the family is left out of the
    family's comparison. A family `paired_keys` already resolves is never
    touched, so a file without the collision reads exactly as before.

    `lag` is `startup_lag`'s, as `onset_timing_compare` takes it (None: the
    offset is estimated, see `_note_partners`).

    Returns None when no family collides.
    """
    ta, ob = _attack_keys(orig, nframes), _attack_keys(ours, nframes)
    a = Counter(k for vs in ta for _, k in vs)
    b = Counter(k for vs in ob for _, k in vs)
    matched = {ka for ka, _ in paired_keys(a, b)}
    fam_b = {instrument_key(k) for k in b}
    colliding = {instrument_key(k) for k in a
                 if k not in matched and instrument_key(k) in fam_b}
    if not colliding:
        return None
    rel: dict = {}
    raw: dict = {}
    if lag is not None:
        lag -= pitch_anchor_shift(ours)
    for vi, got in enumerate(_note_partners(ta, ob, lag)):
        for j, (at, kb) in enumerate(ob[vi]):
            if instrument_key(kb) not in colliding:
                continue
            ka = ta[vi][got[j]][1] if j in got else None
            if ka is not None and instrument_key(ka) != instrument_key(kb):
                ka = None
            rel[(vi, at)] = ka
            if ka is not None:
                raw.setdefault(ka, Counter())[kb] += 1
    return KeySplit(rel, {ka: c.most_common(1)[0][0] for ka, c in raw.items()})


def _skip_span(skip_radius) -> tuple[int, int]:
    """`(before, after)` samples skipped around an attack: an int is
    symmetric, a pair is not -- see `vice_pitch_voices`."""
    if isinstance(skip_radius, tuple):
        return skip_radius
    return skip_radius, skip_radius


def pitch_motion(voices: list[Voice], nframes: int,
                 skip_radius: int | tuple[int, int] = 1) -> dict:
    """Pitch movement split into oscillation and travel, without a threshold.

    `slides` and `bend` lump every kind of pitch movement together, and on
    Commando *all* of it is vibrato: turning `--vibrato` off takes the slide
    count from 245 to zero, while `--slides` and `--effects` change it by nothing
    at all. So a corpus A/B that reads "slide count" is mostly ranking vibrato
    rates, which is not what it appears to be ranking -- the `-R0` decision in
    section 7.hhh was taken on exactly that confusion.

    The two are distinguishable without picking a threshold, because a vibrato
    *reverses* and a portamento does not:

        reversals   direction changes in the frame-to-frame pitch delta. An
                    oscillator's rate is proportional to this, so Goattracker's
                    realtime-effect skipping halves it.
        gross       total |delta| -- how far the pitch moves in all.
        net         |last - first| per note, summed -- how far it *gets*.

    `1 - net/gross` is then the share of movement that is back-and-forth: near 1
    for pure vibrato, near 0 for a clean slide. No cutoff anywhere.

    Frames within one of an attack are skipped. A note onset is a large pitch
    jump and would read as a reversal; unlike a fixed offset, though, dropping a
    frame here costs one sample of many rather than shifting the whole
    measurement (the mistake `noise_runs` exists to avoid).

    `skip_radius` is that hole, in samples either side of the attack -- or a
    `(before, after)` pair. It is 1 for a siddump trace, where a sample is a
    frame; `vice_pitch_voices` hands over a trace with a sample per PLAY
    CALL, its attacks anchored on the frame's first call, and passes
    `vice_skip_span(m)`, so the hole is the same three frames.
    """
    before, after = _skip_span(skip_radius)
    reversals = gross = net = 0
    for v in voices:
        fq = register_timeline(v.freq_events, nframes)
        skip = set()
        for a in v.attack_frames:
            skip |= set(range(a - before, a + after + 1))
        atk = sorted(v.attack_frames)
        for j, a in enumerate(atk):
            nxt = atk[j + 1] if j + 1 < len(atk) else nframes
            seg = [fq[f] for f in range(a, min(nxt, nframes)) if f not in skip]
            if len(seg) < 2:
                continue
            deltas = [seg[k + 1] - seg[k] for k in range(len(seg) - 1)]
            gross += sum(abs(d) for d in deltas)
            net += abs(seg[-1] - seg[0])
            signs = [d > 0 for d in deltas if d]
            reversals += sum(1 for k in range(1, len(signs))
                             if signs[k] != signs[k - 1])
    return {"reversals": reversals, "gross": gross, "net": net,
            "oscillation": (1 - net / gross) if gross else None}


def pitch_motion_compare(orig: list[Voice], ours: list[Voice],
                         nframes: int,
                         skip_radius: int | tuple[int, int] = 1) -> dict:
    """Our pitch oscillation *rate* over the original's, and both shares.

    The rate is the number that a call-skipping packer changes and that `slides`
    obscured: an oscillator dropped on one tick in three runs at two thirds
    speed, whatever its depth.
    """
    a = pitch_motion(orig, nframes, skip_radius)
    b = pitch_motion(ours, nframes, skip_radius)
    return {
        "orig_reversals": a["reversals"],
        "our_reversals": b["reversals"],
        "reversal_ratio": (b["reversals"] / a["reversals"]
                           if a["reversals"] else None),
        "orig_oscillation": a["oscillation"],
        "our_oscillation": b["oscillation"],
    }


# The frequency tolerance of `pitch_cents_compare`, in cents. Half a semitone:
# the distance at which a register value stops naming the same note, so the
# column asks "do the two sides sound the same NOTE on this frame", which is
# the question `melody` asks once per attack and nothing asked per frame.
# Chosen before the column was measured on a bad and a good pair, not fitted
# to them; `tests/test_fidelity.py` pins it.
PITCH_CENTS_TOLERANCE = 50.0

# Why a frame is left out of `pitch_cents_compare`, in the order the reasons
# are tried: a frame gets the FIRST that applies, once per side.
PITCH_CENTS_DECLINES = ("silent", "test", "no_waveform", "noise", "no_freq")


def _pitch_decline(wf: int, fq: int, audible: bool) -> str | None:
    """The reason one side's frame has no pitch to compare, or None.

    * `silent` -- the envelope cannot be sounding (`audible_frames`: outside a
      note's span, or past `envelope_zero_frame`); a latched frequency under
      a dead envelope is a register, not a sound.
    * `test` -- the test bit holds the oscillator at zero.
    * `no_waveform` -- no waveform selected (`$0x`), e.g. the `$09` firstwave
      frame opening each of our notes.
    * `noise` -- a waveform containing noise: the register sets a noise
      clock, not a musical pitch, and `wave`/`nrun` already score it.
    * `no_freq` -- the frequency register reads 0, which has no log.
    """
    if not audible:
        return "silent"
    if wf & WF_TEST:
        return "test"
    if not wf & 0xF0:
        return "no_waveform"
    if wf & WF_NOISE:
        return "noise"
    if not fq:
        return "no_freq"
    return None


def pitch_cents_compare(orig: list[Voice], ours: list[Voice], nframes: int,
                        lag: int = 0,
                        tolerance: float = PITCH_CENTS_TOLERANCE) -> dict:
    """Per-FRAME pitch agreement, in cents, over the frames both sides sound.

    **Nothing else in this module compares a pitch frame by frame.**
    `pitch_motion_compare` and `depth_compare` are whole-song totals
    (reversals, oscillation depth) -- an early over-bend and a late under-bend
    cancel in them -- `within_note_travel`/`bend` sum register deltas, and
    `melody`/`pitch` compare the NAME at each attack. `vice_pitch_compare`
    feeds the same totals. So a voice that plays every note at the right
    attack and then holds it a quarter-tone flat reads 100% on all of them.

    A frame counts when BOTH sides sound it (`_pitch_decline`: audible
    envelope, no test bit, a waveform selected, not noise, a non-zero
    frequency) on the `lag`-aligned timelines -- ours at frame `f + lag`
    against the original's `f`, the startup lag the other per-frame columns
    use (`startup_lag`; estimated, never fitted). It agrees when the two
    frequency registers are within `tolerance` cents,
    `1200 * |log2(fo / fu)|`. A frame either side declines is not charged;
    `pitch_cents_declined` says per side how many, and why, over the aligned
    window (a frame silent on both counts once on each).

    **What it does not see.** It compares the register at the end of the
    play call, one sample a frame, so a sub-frame difference is invisible
    (`--vice` is the instrument for those; this column is not computed there).
    A tune whose original is not tuned to the semitone grid the converter
    emits against (the four NTSC tables, 0.65 semitones flat) reads low on
    every frame, because the registers really do differ by that much.

    **It is blind to any pitch error under the tolerance, vibrato included.**
    Commando at -t 60 under its shipped preset reads 0.9786 over 5760 frames
    and reads exactly 0.9786 over the same 5760 with `vibrato` and
    `vibrato_command` switched off (`vib` 1.01 -> 0.96, `travel` 0.97 ->
    0.26): its vibrato never leaves 50 cents. `vib`/`depth`/`travel` are the
    columns for that; this one is for the notes and slides that land more
    than a quarter-tone away. It is also lag-sensitive by construction -- a
    voice that steps in semitones disagrees on every step frame a lag off by
    one (Sanxion 0.92 at its lag, 0.79 and 0.81 at lag -1 and +1) -- so read
    a drop at the neighbouring lags before believing it.
    """
    declined = {"orig": {k: 0 for k in PITCH_CENTS_DECLINES},
                "ours": {k: 0 for k in PITCH_CENTS_DECLINES}}
    agree = total = 0
    devs: list[float] = []
    per_voice = []
    for a, b in zip(orig, ours):
        tl = []
        for v in (a, b):
            aud = audible_frames(v, nframes)
            if aud is None:
                aud = [False] * nframes
            tl.append((register_timeline(v.wf_events, nframes),
                       register_timeline(v.freq_events, nframes), aud))
        # Lag-align each of the three per-side timelines the same way.
        wa, wb = _aligned(tl[0][0], tl[1][0], lag)
        fa, fb = _aligned(tl[0][1], tl[1][1], lag)
        aa, ab = _aligned(tl[0][2], tl[1][2], lag)
        va = vt = 0
        for x, fx, ax, y, fy, ay in zip(wa, fa, aa, wb, fb, ab):
            ra = _pitch_decline(x, fx, ax)
            rb = _pitch_decline(y, fy, ay)
            if ra:
                declined["orig"][ra] += 1
            if rb:
                declined["ours"][rb] += 1
            if ra or rb:
                continue
            vt += 1
            cents = abs(1200.0 * math.log2(fx / fy))
            devs.append(cents)
            if cents <= tolerance:
                va += 1
        per_voice.append({"agreement": (va / vt) if vt else None,
                          "frames": vt})
        agree += va
        total += vt
    return {
        "pitch_cents_agreement": (agree / total) if total else None,
        "pitch_cents_frames": total,
        "pitch_cents_tolerance": tolerance,
        "pitch_cents_declined": declined,
        # How far off the disagreeing frames are: the median, over the
        # frames that exceed the tolerance, of |cents|. A column at 90% whose
        # misses sit at 60 cents and one whose misses sit at 1200 are not
        # the same finding.
        "pitch_cents_miss_median": _median([d for d in devs if d > tolerance]),
        "pitch_cents_voices": per_voice,
    }


def _median(values: list[float]) -> float | None:
    """Plain median, or None for an empty list.

    A median rather than a mean everywhere below, for `_drum_max_steps`'
    reason: one instrument's notes are a distribution, and a single note whose
    "oscillation" is really a portamento would drag a mean without bound.
    """
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def vibrato_records(sid_path) -> set[int] | None:
    """ADSR pairs of the records that carry a **non-zero vibrato byte**.

    The population `depth` is measured on, and the reason it is a separate
    function rather than an inline filter: a depth measured over *every*
    oscillating note is worthless, and that is not a hypothetical. A first
    pass without this restriction reported per-note "depths" of 273% and 397%
    of pitch -- those are portamento slides and drum sweeps, not vibrato --
    and its by-multiplier medians all sat at about 1.0, i.e. it announced that
    there is no problem. This is § "a discriminator is only meaningful on the
    population the behaviour occurs in", applied before the measurement rather
    than after it.

    The byte is read from the SID through `Detection`, not from our own
    output, so it is a fact about the *original* -- and one that survives our
    emitter declining a record. All three vibrato engines are covered, since
    they are mutually exclusive and each names one record offset:
    `vibrato_offset` ($78/$07 pair), `table_vibrato.offset` (LFO table) and
    `triangle_vibrato` (bare right-shift count).

    The key is `(record+3 << 8) | record+4`, the ADSR pair the player stores
    verbatim into $D405/$D406 -- the same join key every other census here
    uses, and the one the trace can be read back on. Two records sharing a
    pair are a known ambiguity (§ 7.zzzz); they widen the population by one
    instrument rather than mis-attributing a number, which is the safe
    direction for a filter.

    **A vibrato byte is necessary and not sufficient**, which is the second
    thing measurement said rather than argument. Restricting on the byte alone
    put Commando at an "orig depth" of 59% of pitch and Zoids at 67% -- eight
    semitones and an octave, which no vibrato is -- because a record may carry
    a vibrato byte *and* a drum or an arpeggio, and then the half-cycles
    measured are the other mechanism's. So a record whose `+7` sets any bit
    **this player** reads as a pitch mover (`pitch_effect_bits`, which is the
    same per-player table `vib_census` attributes with) is excluded too: on
    Commando that is 4 records of 7, and its depth falls to a figure a vibrato
    can actually be.

    **A vibrato byte the player itself never acts on is not a population
    either**, and the triangle engine has two such bytes -- both read out of
    the player (detect.py's TRIANGLE_VIBRATO_* block, goatwriter's
    `_triangle_vibrato_entry` and `_vibrato_command_pass`), and until v0.5.489
    applied by the emitter and not by this census, which is exactly the
    disagreement that put 5_Title_Tunes in the "no shared key" bucket for
    twenty versions. See `vibrato_population` for the two exclusions and
    the third refusal they produce.

    Returns **None**, not an empty set, where the population cannot be
    established -- detection failed, or the player has no vibrato routine at
    all, or no record carries the byte. Returns an **empty set** where
    records carry the byte and the player's own gate and shift exclusions
    drop every one of them: that is a population the player never opens, and
    `depth_compare` reports it as its third refusal, `gated`, rather than as
    `no-shared-key`. Either way `depth_compare` declines rather than falling
    back to the unrestricted reading the first pass proved worthless.
    """
    return vibrato_population(sid_path)["keys"]


def vibrato_population(sid_path) -> dict:
    """`vibrato_records` with its working shown: which records it dropped, why.

    Returns `{"keys": set | None, "candidates": int, "shift_dropped": int,
    "gate_dropped": int, "engine": str | None}`. `keys` is what
    `vibrato_records` returns; the counts are what the report prints beside
    a `gated` refusal, so a reader can tell "one record, shift 16" from "six
    records, none ever played long enough" without re-running anything.

    `candidates` is the count after the competing-bit exclusion and before
    the player's own two -- the population the byte alone claims.
    `shift_dropped` and `gate_dropped` are the triangle engine's exclusions,
    applied in that order (a record the shift drops is not counted against
    the gate as well), and both are 0 on the other two engines, which have
    neither mechanism.

    **THE TWO TRIANGLE EXCLUSIONS ARE THE PLAYER'S, NOT A HEURISTIC.**

    * **Shift.** The record byte is a bare right-shift count applied to the
      16-bit semitone interval, `n + 1` times (`4A / 6E / CE / 10 F7`:
      LSR, ROR, DEC, BPL -- detect.py's TRIANGLE_VIBRATO_SHAPE), so a byte of
      `TRIANGLE_VIBRATO_MAX_SHIFT` (15) or more shifts the interval to zero
      and the record oscillates by nothing. 5_Title_Tunes record 7 stores
      `$10`; Last_V8 stores 81 and Human_Race 119 (detect.py). No player in
      the family masks the byte. The emitter's own test,
      `_triangle_vibrato_entry`'s `byte >= TRIANGLE_VIBRATO_MAX_SHIFT`,
      agrees with this census at exactly 15 (16 shifts of a 16-bit value are
      already zero). Retraction (2026-10-03): this note used to say the
      emitter's test was "`byte > TRIANGLE_VIBRATO_MAX_SHIFT` -- one off from
      this census at exactly 15"; the emitter now uses `>=`, so that is no
      longer true. No corpus record stores 15 (probe_records.py at v0.5.488:
      the dropped bytes are $10 and $17), so the two never disagreed on a
      corpus file either way.
    * **Gate.** `LDA $14EF,X / AND #$1F / CMP #gate / BCC out`: the note's
      own stored duration byte, and a note shorter than the gate gets no
      vibrato at all (detect.TRIANGLE_VIBRATO_GATE, `_find_triangle_gate`
      for the file's own constant). A record whose every *played* note is
      shorter than the gate never oscillates, whatever its byte says. The
      walk that decides this is `triangle_gate_records`, and it is the
      orderlist walk `goatwriter._vibrato_command_pass` damps by -- the same
      row arithmetic (`rows > gate` is `wait >= gate`, since `_build_raw_pattern`
      emits `wait` hold rows after a note and `wait = b1 & 0x1F` is the
      player's own `AND #$1F`), keyed on the live instrument.

    The competing-bit exclusion above them is unchanged and still folds
    into `None`: a record whose byte is a drum's is not a vibrato record at
    all, which is a fact about the byte, not about the gate. Only the two
    player exclusions can leave `keys` empty-but-not-None, because only they
    say "this record is a vibrato record and the player never opens it".

    Measured at v0.5.488 over the 25 triangle-engine corpus files
    (C:/t/vibrato-records-should-drop-/probe_all.txt): 17 lose one to three
    keys to the gate, 5_Title_Tunes is the only file whose population it
    empties (6 of 6: record 7 to the shift, records 1, 4, 5, 9, 13 to the
    gate -- the tune's longest note on any of them is two rows against a
    gate of 8, and goatwriter's own log for the same file reads `0 note(s)
    vibrated, 839 damped by length`), and the `$78/$07` and LFO engines
    are untouched by construction.
    """
    out: dict = {"keys": None, "candidates": 0, "shift_dropped": 0,
                 "gate_dropped": 0, "engine": None}
    try:
        sid, det = _detect_tables(load_sid(str(sid_path)), lambda *a, **k: None)
    except Exception:                                          # noqa: BLE001
        return out
    triangle = False
    if det.vibrato_offset is not None:
        offset = det.vibrato_offset
        out["engine"] = "pair"
    elif det.table_vibrato is not None:
        offset = det.table_vibrato.offset
        out["engine"] = "table"
    elif det.triangle_vibrato is not None:
        offset = det.triangle_vibrato
        out["engine"] = "triangle"
        triangle = True
    else:
        return out
    if det.instr_start < 0 or det.instr_used <= 0:
        return out
    # The player's own reading of its effect byte, not a fixed table: `$01` is
    # a drum in one dialect and a wave-program selector in another, and `$04`
    # is an arpeggio in some players and a two-stage *waveform* in others --
    # ACE_II's three vibrato records all carry `$04` and none of them moves a
    # pitch with it.
    competing = 0
    for bit in pitch_effect_bits(sid_path, det):
        competing |= bit
    data = sid.data
    candidates: list[tuple[int, int, int]] = []       # (record, byte, key)
    for i in range(det.instr_used):
        base = det.instr_start + i * det.instr_stride
        if base + max(offset, 7) >= len(data):
            continue
        if data[base + offset] and not data[base + 7] & competing:
            candidates.append((i, data[base + offset],
                               (data[base + 3] << 8) | data[base + 4]))
    out["candidates"] = len(candidates)
    if not candidates:
        return out
    if triangle:
        from h2g.detect import TRIANGLE_VIBRATO_MAX_SHIFT
        kept = [c for c in candidates if c[1] < TRIANGLE_VIBRATO_MAX_SHIFT]
        out["shift_dropped"] = len(candidates) - len(kept)
        reaching = triangle_gate_records(sid, det)
        if reaching is not None:
            # A walk that could not be made is no evidence about any record:
            # the exclusion is skipped, never applied to everything.
            still = [c for c in kept if c[0] in reaching]
            out["gate_dropped"] = len(kept) - len(still)
            kept = still
        candidates = kept
    out["keys"] = {key for _rec, _byte, key in candidates}
    return out


def triangle_gate_records(sid, det) -> set[int] | None:
    """Record indices some played note reaches the triangle engine's gate on.

    The player's test is on the note's own stored duration (`AND #$1F / CMP
    #gate / BCC out`), so a record oscillates only on a note whose duration
    is at least `det.triangle_gate` (TRIANGLE_VIBRATO_GATE where the file's
    own CMP was not found). This walks every orderlist the file has, in play
    order, under the player's own grammar -- `slides=True` and
    `status_bit6=True` are each gated inside `decode_entry` on the detection
    flag that says the player really makes that read, and the presets'
    `always` block converts every file with both on, so this is the row
    stream the conversion and the player agree on. Read under the fixture's
    default grammar instead, a BIT/BVS player's `$C0-$FE` status bytes
    consume three bytes where the player consumes one, and every duration
    after the first such byte is fiction.

    Mirrors `goatwriter._vibrato_command_pass`' block arithmetic: a note is its
    row plus the `$BD` hold rows that follow it with no instrument named, and
    `rows > gate` is `wait >= gate`. It differs from that walk in one
    deliberate way -- the live instrument is carried ACROSS patterns along
    the orderlist, and the orderlist is walked twice so the state a lap ends
    in seeds the next, because the player's instrument register is sticky and
    the emitter's per-pattern reset is a limitation of what it can command,
    not a fact about what the player plays (`_entry_instruments` in
    patterns.py carries the same state for the same reason).

    Returns None when the walk cannot be made (a dialect `convert_tracks`
    refuses, a decode error), so the caller skips the exclusion rather than
    applying it to every record: a rescue may never disturb a file that
    reads correctly.
    """
    from h2g.detect import TRIANGLE_VIBRATO_GATE
    from h2g.patterns import (GT_FIRSTNOTE, GT_LASTNOTE, GT_NO_NOTE,
                              command_floor, decode_entry)
    from h2g.tracks import convert_tracks
    gate = det.triangle_gate or TRIANGLE_VIBRATO_GATE
    try:
        tracks = convert_tracks(sid, det, lambda *a, **k: None, [], [])
        floor = command_floor(det.read_track_version, det.track_fd_transpose)
    except Exception:                                          # noqa: BLE001
        return None
    cache: dict[int, list | None] = {}
    reaching: set[int] = set()
    # `decode_entry`'s instrument column is `record + instr_base` with the
    # default base of 2 (patterns.py: `(b2 & instr_mask) + instr_base`).
    instr_base = 2
    for track in tracks:
        live = 0
        for _lap in range(2):
            operand = False
            for b in track:
                if operand:
                    operand = False
                    continue
                if b == GT_ORDER_RESTART:
                    operand = True
                    continue
                if b >= floor:
                    continue
                if b not in cache:
                    try:
                        cache[b] = decode_entry(sid, det, b, slides=True,
                                                status_bit6=True)
                    except Exception:                          # noqa: BLE001
                        return None
                pat = cache[b]
                if not pat:
                    continue
                i = 0
                while i + 3 < len(pat):
                    note, instr = pat[i], pat[i + 1]
                    if instr:
                        live = instr
                    if not GT_FIRSTNOTE <= note <= GT_LASTNOTE:
                        i += 4
                        continue
                    end = i + 4
                    while (end + 3 < len(pat) and pat[end] == GT_NO_NOTE
                           and pat[end + 1] == 0):
                        end += 4
                    if live >= instr_base and (end - i) // 4 > gate:
                        reaching.add(live - instr_base)
                    i = end
    return reaching


def vibrato_swings(seg: list[int]) -> list[tuple[float, float]]:
    """`(peak-to-peak swing, centre frequency)` for each full cycle in `seg`.

    The excursion an oscillator reaches -- the quantity `vib` cannot see,
    because `vib` counts the turning points and says nothing about how far
    apart they are.

    **Taken over three consecutive turning points, not two, so a slide under
    the vibrato cancels exactly.** For extremes `p`, `q`, `r` the reading is
    `|2q - p - r| / 2`. On a pure oscillation of peak-to-peak `A` that is `A`;
    add any *linear* drift `d` per half-cycle -- a portamento, a wave
    program's slide, a drum's sweep -- and `p, q, r` become `0, A + d, 2d`,
    where the same expression still gives `A`. The obvious two-point reading
    `|q - p|` gives `A + d` instead, and this project has already learnt once
    that a measure which cannot separate a vibrato from a portamento ends up
    ranking the wrong one (`slides`, section 7.hhh).

    **Only interior cycles count.** The stretch from the segment's start to
    its first turning point, and from its last to the end, are cut by the note
    boundary and understate the swing -- the same rule, for the same reason,
    as `noise_runs` dropping a run that touches the window edge. Requiring
    three extremes rather than two is the same rule applied once more.

    Zero deltas do not end a half-cycle: a frequency held for a frame is the
    same direction of travel resumed, and treating a flat frame as a reversal
    would halve every swing on a slow oscillator.
    """
    turns: list[int] = []
    last = 0
    for k in range(len(seg) - 1):
        d = seg[k + 1] - seg[k]
        if not d:
            continue
        s = 1 if d > 0 else -1
        if last and s != last:
            turns.append(k)          # seg[k] is the extreme itself
        last = s
    out = []
    for i in range(len(turns) - 2):
        p, q, r = (seg[turns[i]], seg[turns[i + 1]], seg[turns[i + 2]])
        out.append((abs(2 * q - p - r) / 2, (p + 2 * q + r) / 4))
    return out


def envelope_zero_frame(wf: list[int], adsr: list[int], start: int,
                        end: int, per_frame: int = 1) -> int:
    """The first frame in `[start, end)` on which the envelope is at zero,
    or `end` if it never gets there.

    **Why `depth` needs it.** A player can go on sweeping the frequency
    after the envelope has died: BMX_Kidz's rest record gates off and then
    writes AD = 0, SR = 0 a few frames into every note, and the vibrato keeps
    widening for another seventy frames on a voice the chip has silenced.
    Every cycle measured there is a cycle no listener hears, and a ratio
    pooled over them cannot pair however right the audible part is.

    Three rules, all read off the two registers siddump prints and all
    charging the frame a change lands on, as `_release_frames` does:

    * **Gate closed.** From the frame the gate drops, the voice sounds for
      `_release_frames` of the release nibble latched then, and is silent
      after. A later change to the pair while still released re-latches the
      nibble -- the envelope keeps falling, now at the new rate, from a level
      no higher than full -- so `f + _release_frames(new) - 1` is an upper
      bound on the last audible frame and replaces the old one. A pair of
      zero is release 0, i.e. one frame.
    * **Gate open, pair zero.** AD = 0, SR = 0 under an open gate decays to a
      sustain of 0 in 6 ms; the frame after the write is silent.
    * **Gate open, sustain nibble 0** (task depth-sustain-zero-decay). Any
      other pair whose sustain nibble is 0 climbs through its attack and then
      decays to $00 and freezes there (reSID envelope.h:137-141, 173-178),
      so from the frame the gate rises the voice is silent after
      `_decay_to_zero_frames(AD)` -- a full attack, a full decay and one
      delay-bug wrap, an upper bound. A later write to AD or to the sustain
      nibble restarts the bound from that frame at the new rates (whatever
      level the envelope had reached, what remains is no more than a full
      attack and a full decay); a write that RAISES the sustain nibble drops
      the bound, since a decay still above the new level stops there and
      sounds (one already below it goes on falling to $00 -- reSID
      decrements while the two differ -- but the level is not tracked, so
      the rule errs audible). A release-nibble write does not touch an open
      gate and leaves the bound alone. The pair-zero rule above keeps its
      own, shorter reading -- it charges no delay-bug wrap, as the
      gate-closed rule does not -- and fires first. Blind, like the
      segmenting itself, to a gate dropped and raised inside one frame
      (siddump keeps end-of-frame state, tools/siddump-rt/README.md): such
      a retrigger is no attack row, so the bound keeps running from the
      last rise siddump saw.

    Silence is absorbing until the next gate rising edge: a released
    envelope cannot climb, and an open one sitting at sustain 0 does not
    climb when SR is later raised (reSID decrements while the level differs
    from the sustain level, in either direction, until the freeze at $00).
    So the caller cuts the note here rather than filtering silent frames out
    of it, which would splice two halves of a sweep into one fictitious
    cycle.

    **`per_frame`** is how many timeline entries make one frame: 1 for a
    siddump timeline, and the side's play calls a frame for a `--vice` one
    (`_vice_pitch_voices` indexes by call). The release is charged in
    frames, so on a call axis it is `per_frame` times as many entries; at 1
    the arithmetic is the integer one it always was. The sustain-0 decay
    bound is charged in frames the same way.
    """
    until = None                       # last audible frame once released
    dies = None                        # last audible frame, open at sustain 0
    for f in range(start, end):
        if wf[f] & WF_GATE:
            until = None
            if adsr[f] == 0:
                return min(f + 1, end)
            if (adsr[f] >> 4) & 0x0F:
                dies = None
            elif dies is None or (adsr[f] & 0xFFF0) != (adsr[f - 1] & 0xFFF0):
                # First open frame since the gate rose (a closed frame clears
                # `dies`), or AD / the sustain nibble rewritten: restart.
                dies = f + max(1, _decay_to_zero_frames(adsr[f] >> 8)
                               * per_frame) - 1
            if dies is not None and f > dies:
                return f
            continue
        dies = None
        if until is None or (f > start and adsr[f] != adsr[f - 1]):
            until = f + max(1, _release_frames(adsr[f] & 0x0F)
                            * per_frame) - 1
        if f > until:
            return f
    return end


def oscillation_depths(voices: list[Voice], nframes: int,
                       keys: set[int] | None = None,
                       skip_radius: int | tuple[int, int] = 1,
                       audible_only: bool = True,
                       per_frame: int = 1) -> dict:
    """`{ADSR: median cycle swing, as a fraction of the pitch}`.

    **Segmented on note starts** -- `Voice.attack_frames`, the frames
    siddump prints a bare note on (siddump.c:376-380), plus `legato_starts`,
    where the instrument is switched with the gate held -- and never on note
    *names*. siddump names the frequency's nearest note, which flickers up and
    down while a vibrato runs, so segmenting on the printed name chops one
    note into fragments shorter than a half-cycle: the first attempt at this
    measurement found **one** measurable note in 3000 frames that way.

    Expressed as a fraction of the frequency the swing happens around, so an
    instrument's depth is comparable across the pitches it plays and across
    two tunings -- a raw unit count is a semitone at one octave and two at the
    next.

    The same attack-adjacent frame skip as `pitch_motion` and
    `reversals_by_instrument`: a note onset is a large jump and would read as
    a turning point. Sharing the skip is deliberate -- this reads the same
    segments the rate columns read, so a disagreement between `depth` and
    `vib` is about the two statistics and not about two different populations.

    `keys` restricts to the instruments that carry the mechanism (see
    `vibrato_records`); the mask is applied through `instrument_key` as well
    as exactly, because `--cut-release` rewrites the release nibble on our
    side and an exact-only filter would drop every instrument whose release
    the conversion changed.

    `skip_radius` as in `pitch_motion`: 1 frame-sample for siddump,
    `vice_skip_span(m)` calls for a VICE trace.

    `audible_only` (default on) ends each note's segment at
    `envelope_zero_frame`: cycles swept on a voice whose envelope is already
    at zero are not measured. It needs the waveform register to see the
    gate, so a voice with no `wf_events` is read whole, as before. Off
    reproduces the pre-gate reading, which is what the A/B that introduced it
    compared against. Measured at -t 180 with presets
    (C:/t/depth-silent-tail-cycles): see the depth Dimension entry.

    A `_vice_pitch_voices` voice carries both timelines since the
    depth-vice-envelope-gate change -- `wf_events` and `env_adsr_events` (its
    `adsr_events` are the instrument keys, not the register) -- so the
    `--vice` reading is gated too. Its axis is the play call, so `per_frame`
    is the side's calls a frame, which `envelope_zero_frame` needs to charge
    a release in frames; 1 for siddump, the original and `reduce="last"`.
    """
    before, after = _skip_span(skip_radius)
    masked = {instrument_key(k) for k in keys} if keys is not None else None
    pooled: dict = {}
    for v in voices:
        fq = register_timeline(v.freq_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        wf = (register_timeline(v.wf_events, nframes)
              if audible_only and v.wf_events else None)
        env = (register_timeline(v.env_adsr_events, nframes)
               if wf is not None and v.env_adsr_events else adsr)
        skip = set()
        for a in v.attack_frames:
            skip |= set(range(a - before, a + after + 1))
        # Gate rises AND instrument switches with the gate held: a legato
        # note is read under its own instrument (`legato_starts`).
        atk = note_starts(v, nframes)
        for j, a in enumerate(atk):
            key = adsr[a] if a < nframes else 0
            if keys is not None and key not in keys \
                    and instrument_key(key) not in masked:
                continue
            nxt = atk[j + 1] if j + 1 < len(atk) else nframes
            stop = min(nxt, nframes)
            if wf is not None and a < stop:
                stop = envelope_zero_frame(wf, env, a, stop, per_frame)
            seg = [fq[f] for f in range(a, stop) if f not in skip]
            for swing, centre in vibrato_swings(seg):
                if centre > 0:
                    pooled.setdefault(key, []).append(swing / centre)
    return {k: m for k, vals in pooled.items()
            if (m := _median(vals)) is not None}


def depth_per_call_compare(orig: list[Voice], ours_calls: list[Voice],
                           nframes: int, keys: set[int] | None,
                           calls_per_frame: int) -> dict:
    """`depth_compare` with OUR side read once per play call.

    `ours_calls` is a trace of the packed song at ONE call per row over
    `calls_per_frame` times the window (the `--equal-calls` shape), so row k
    is play call k and an m-call frame is m rows. `siddump -m{m}` prints
    only the register state at the END of each frame: a swing whose turning
    points fall between two of a multiplier-m conversion's m writes is
    understated by the frame-resolution `depth_compare`, and a bipolar
    triangle the most (Game_Killer record $19BA at -S9: 1.27x there against
    1.49x per call, historical, v0.5.538). The original is single-speed, so
    its side stays at frame resolution. Same refusals and same median over
    paired keys as `depth_compare`; the keys come back as `depth_call_*`
    so they sit beside the frame reading instead of replacing it.
    """
    m = max(1, calls_per_frame)
    r = _depth_compare_sided(orig, ours_calls, nframes, nframes * m, keys,
                             1, vice_skip_span(m), True, 1, m)
    names = {"depth_ratio": "depth_call_ratio",
             "orig_depth": "depth_call_orig",
             "our_depth": "depth_call_ours",
             "depth_instruments": "depth_call_instruments",
             "depth_refusal": "depth_call_refusal"}
    return {names[k]: v for k, v in r.items() if k in names}


def depth_per_call(orig: list[Voice], packed: Path, seconds: int,
                   subtune: int, exe: str, keys: set[int] | None,
                   calls_per_frame: int) -> dict:
    """Trace `packed` one call per row and hand it to
    `depth_per_call_compare`. One extra siddump run of `calls_per_frame`
    times the window, only for multiplier > 1 rows. Declines (empty dict)
    rather than guess when the trace fails."""
    try:
        t = run_siddump(packed, seconds * calls_per_frame, subtune, exe,
                        calls=1)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return {}
    return depth_per_call_compare(orig, t, seconds * 50, keys,
                                  calls_per_frame)


def depth_compare(orig: list[Voice], ours: list[Voice], nframes: int,
                  keys: set[int] | None = None,
                  skip_radius: int | tuple[int, int] = 1,
                  audible_only: bool = True) -> dict:
    """How deep our vibrato swings, over the original's.

    `vib` is a *count* of pitch reversals -- the rate -- and this project has
    a standing rule that a count cannot answer a question about a step
    **size** (`cut` exists beside `filt`, and `bend` beside `slides`, for
    exactly this). The vibrato was the last mechanism with no travel measure
    next to its count, and the gap was not academic: a listener reported ACE
    II's lead as under-vibratoed, `vib` read 1.09x for that file, and the
    swing measured 1.6% of pitch against the original's 5.6%.

    Per instrument first, then the median of the per-instrument ratios --
    **not** a ratio of pooled swings. Depth is a property of an instrument, so
    pooling would let whichever instrument plays the most notes speak for the
    file, and the corpus's vibrato instruments differ in depth by an order of
    magnitude within one tune.

    Read it in log space, as every `x`-suffixed column here is read: 0.42 and
    2.4 are the same size of wrong.

    **THIS FUNCTION HAS TWO REFUSALS AND THE REPORT CANNOT TELL THEM APART.**
    Both return `{}`, so both print `-`; they are completely different
    findings. Measured over `build/fidelity.json` at v0.5.467 -- **10 of 89
    measured rows are null**, and they split **7 / 3**:

    * **NO POPULATION (7): `vibrato_records` returns nothing**, so no record in
      the ORIGINAL carries a vibrato byte and there is nothing to measure. `-`
      is the correct and honest answer. All six interleaved-classic files are
      here -- Radio_ACE, Lion_Heart, Lakers_vs_Celtics, Pacific_Coast,
      Go_Go_Dash, Sun_Never_Shines -- plus Kings_of_the_Beach_ingame. For the
      ILV six this is a statement about the DIALECT: none of the three vibrato
      engines (`vibrato_offset`, `table_vibrato`, `triangle_vibrato`) matches
      it, so if the interleaved player oscillates at all, nothing here reads
      it.
    * **NO PAIRS (3): the population EXISTS and the comparison fails** --
      5_Title_Tunes (6 keys), Commodore_64_Music_Examples (9) and BMX_Kidz
      (2). Records carry the byte, but no instrument key survives
      `paired_keys` with a positive original depth. That is the same shape as
      Powerplay Hockey's `-` in `onset`/`nrun`/`hold`/`tail` (§ 7.iiiii): a
      dash meaning "no shared key", which was a real defect there.

    So only the second group is a candidate for work, and it is three files
    rather than ten. `tests/test_fidelity.py` pins the split so it cannot
    drift silently; a future ILV vibrato decode should move six rows out of
    the first group and will fail that test deliberately.

    **A THIRD REFUSAL, `gated`, SINCE v0.5.489 -- and it moves one of the
    three.** 5_Title_Tunes' six keys were six records whose byte the player
    never acts on: record 7's shift is `$10`, past
    `TRIANGLE_VIBRATO_MAX_SHIFT`, and no note the orderlists play on any of
    the six is as long as the file's gate of 8 (`vibrato_population`,
    `triangle_gate_records`). The original oscillates nothing, ours damps
    every note (goatwriter's log: `0 note(s) vibrated, 839 damped by
    length`), and an empty pair is the CORRECT result -- so it must not print
    `-!`, which is the mark of a comparison that should have happened and did
    not. `vibrato_records` returns an empty set (not None) for exactly this
    case, and it renders as the honest `-`; `depth_gated` beside it carries
    the counts.

    **A FOURTH DISTINCTION, SINCE v0.5.491: the remaining `no-shared-key` row
    had an empty oscillation side, not two populations that fail to overlap.**
    Re-censused at HEAD 59fbe1b against `build/fidelity.json`:
    Commodore_64_Music_Examples is the only row still refusing this way, and
    `oscillation_depths` on its 9 keys returns **0 instruments for the
    ORIGINAL and 1 for OURS** (`C:/t/depth-refusal-should-say-whi/probe_census.py`).
    That is the opposite of what the pre-v0.5.491 docstring here claimed --
    "the original vibrates and the conversion's `0 note(s) vibrated` is a
    defect" -- which was never re-checked against the actual per-side
    counts. The population passing the player's own gate/shift exclusions
    (`vibrato_population`) is a statement about which RECORDS the player
    acts on, not about whether `oscillation_depths` finds a measurable swing
    on either side once it does; those are different questions, and this row
    answers them differently. Reported now as `orig-silent`
    (`depth_orig_osc=0`, `depth_our_osc=1`): the original's own trace
    produces no paired half-cycle on any of the 9 records, so there is
    nothing on the original's side for this column to hold ours to, and it
    is not a candidate for work under `depth`'s "blind to whether an
    oscillation exists at all" caveat -- `_fmt_depth` prints the honest `-`
    for it, not `-!`. A genuine `no-shared-key` (both sides oscillate,
    on disjoint keys) would need `depth_orig_osc > 0` and
    `depth_our_osc > 0` together with an empty `paired_keys` result or an
    all-zero original pairing; none of the corpus's measured rows are that
    shape at this head.
    """
    return _depth_compare_sided(orig, ours, nframes, nframes, keys,
                                skip_radius, skip_radius, audible_only)


def _depth_compare_sided(orig, ours, n_orig, n_ours, keys,
                         skip_orig, skip_ours, audible_only=True,
                         per_frame_orig=1, per_frame_ours=1) -> dict:
    """`depth_compare` with each side on its own axis -- see
    `vice_pitch_compare`, where ours is indexed by its own play calls.

    The refusals live here rather than in `depth_compare` so the VICE path,
    which calls this directly, makes the same three distinctions: an empty
    key set under the old `if not keys` would have filtered every note and
    then reported `no-shared-key` with `depth_keys` 0 -- the wrong refusal,
    printed with the `!` that says there is work to do.
    """
    if keys is None:
        # No population, no measurement. See vibrato_records. NOTE this is
        # NOT the same as the `not pairs` refusal below -- see the docstring.
        # Both refusals leave `depth_ratio` absent and so both print `-`;
        # `depth_refusal` is what tells them apart, because the dash cannot.
        return {"depth_refusal": "no-population"}
    if not keys:
        # Records carry the byte and the player's own gate or shift
        # exclusions dropped every one: a population the player never opens.
        # The original oscillates nothing on them, so an empty pair is the
        # correct comparison and not a failed one. See vibrato_population.
        return {"depth_refusal": "gated"}
    a = oscillation_depths(orig, n_orig, keys, skip_orig, audible_only,
                           per_frame_orig)
    b = oscillation_depths(ours, n_ours, keys, skip_ours, audible_only,
                           per_frame_ours)
    pairs = [(o, u) for o, u in paired_keys(a, b) if a[o] > 0]
    if not pairs:
        # Every no-shared-key row measured at v0.5.491 has an EMPTY
        # oscillation side (Commodore_64_Music_Examples: `a` has 0 keys, `b`
        # has 1 -- the original itself never oscillates on the 9 records that
        # carry the byte). That is a different finding from two sides that
        # both oscillate on instruments the other side does not: only the
        # latter is "the population exists on both sides and the comparison
        # failed", which is what `no-shared-key` used to claim for all three
        # v0.5.467 files and is wrong for this shape -- there is nothing in
        # the ORIGINAL to reproduce, so it is not a candidate for work.
        # `_fmt_depth` is unchanged and only marks the literal string
        # `no-shared-key` with `-!`; the three sided refusals below all keep
        # the honest dash, which is the correct mark whenever `a` (the
        # original's own oscillation) is empty.
        # `depth_keys` is the population size; `depth_orig_osc` /
        # `depth_our_osc` are how many instruments in it actually oscillate
        # on each side, so a reader can tell 0-of-9 from 2-of-2.
        if not a and not b:
            refusal = "neither-oscillates"
        elif not a:
            refusal = "orig-silent"
        elif not b:
            refusal = "ours-silent"
        else:
            refusal = "no-shared-key"
        return {"depth_refusal": refusal, "depth_keys": len(keys),
                "depth_orig_osc": len(a), "depth_our_osc": len(b)}
    return {
        "depth_ratio": _median([b[u] / a[o] for o, u in pairs]),
        "orig_depth": _median([a[o] for o, _ in pairs]),
        "our_depth": _median([b[u] for _, u in pairs]),
        "depth_instruments": len(pairs),
    }


def depth_census(orig: list[Voice], ours: list[Voice], nframes: int,
                 keys: set[int] | None = None,
                 stamps: dict | None = None) -> list[dict]:
    """Per-instrument rows behind `depth`, on the same population and pairing.

    Same reduction the column scored, for `onset_census`' reason: a second
    pipeline could resolve a different subtune and then disagree with the
    report for a reason that has nothing to do with the conversion.

    **Split by cause, as `vib_census` splits `vib`.** `depth` and `bend` can
    fall together for ONE reason that no rate census sees: Knucklebusters read
    bend 0.5858 and depth 0.5266 while moving its pitch on the SAME frames
    (8883 against 8920) and travelling 41% less -- an AMPLITUDE shortfall,
    with `vib` at 1.0119 because more sign changes were counted, not fewer.
    So each row carries two measured factors on the same segments
    `oscillation_depths` reads:

    * `ratio` -- our median cycle swing over the original's (the AMPLITUDE);
    * `coverage` -- our frames whose frequency moves over the original's
      (`moving_frames`), i.e. how much of the note the movement covers.

    `cause` names whichever factor is further from 1 in log space --
    `amplitude` or `coverage` -- with no threshold fitted to the corpus; read
    the two numbers, not the word, before choosing a fix. `absent` is an
    instrument the original oscillates on and ours does not (no pairing),
    which `depth` itself cannot see because it is a median over PAIRED keys.
    """
    import math
    if not keys:
        return []
    a = oscillation_depths(orig, nframes, keys)
    b = oscillation_depths(ours, nframes, keys)
    ma = moving_frames(orig, nframes, keys)
    mb = moving_frames(ours, nframes, keys)
    out = []
    paired = paired_keys(a, b)
    for o, u in paired:
        ratio = (b[u] / a[o]) if a[o] else None
        cov = (mb.get(u, 0) / ma[o]) if ma.get(o) else None
        rec = {"adsr": o, "orig_depth": a[o], "our_depth": b[u],
               "ratio": ratio, "orig_moving": ma.get(o, 0),
               "our_moving": mb.get(u, 0), "coverage": cov}
        if ratio and cov:
            rec["cause"] = ("amplitude"
                            if abs(math.log(ratio)) >= abs(math.log(cov))
                            else "coverage")
        else:
            rec["cause"] = "unknown"
        rec.update(stamp_for(stamps, o))
        out.append(rec)
    seen = {o for o, _ in paired}
    for o in a:
        if o in seen or not a[o]:
            continue
        rec = {"adsr": o, "orig_depth": a[o], "our_depth": 0.0, "ratio": 0.0,
               "orig_moving": ma.get(o, 0), "our_moving": 0,
               "coverage": None, "cause": "absent"}
        rec.update(stamp_for(stamps, o))
        out.append(rec)
    return sorted(out, key=lambda r: r["adsr"])


def moving_frames(voices: list[Voice], nframes: int,
                  keys: set[int] | None = None,
                  skip_radius: int | tuple[int, int] = 1,
                  audible_only: bool = True,
                  per_frame: int = 1) -> dict:
    """`{ADSR: frames whose frequency differs from the frame before}`, on
    exactly the segments `oscillation_depths` reads -- same keys (masked as
    there), same attack-adjacent skip, same `envelope_zero_frame` stop -- so
    `depth_census`' coverage and its amplitude describe one population.
    Blind to HOW FAR each move goes; that is `oscillation_depths`' half.
    """
    before, after = _skip_span(skip_radius)
    masked = {instrument_key(k) for k in keys} if keys is not None else None
    out: dict = {}
    for v in voices:
        fq = register_timeline(v.freq_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        wf = (register_timeline(v.wf_events, nframes)
              if audible_only and v.wf_events else None)
        env = (register_timeline(v.env_adsr_events, nframes)
               if wf is not None and v.env_adsr_events else adsr)
        skip = set()
        for a in v.attack_frames:
            skip |= set(range(a - before, a + after + 1))
        # Gate rises AND instrument switches with the gate held: a legato
        # note is read under its own instrument (`legato_starts`).
        atk = note_starts(v, nframes)
        for j, a in enumerate(atk):
            key = adsr[a] if a < nframes else 0
            if keys is not None and key not in keys \
                    and instrument_key(key) not in masked:
                continue
            nxt = atk[j + 1] if j + 1 < len(atk) else nframes
            stop = min(nxt, nframes)
            if wf is not None and a < stop:
                stop = envelope_zero_frame(wf, env, a, stop, per_frame)
            seg = [fq[f] for f in range(a, stop) if f not in skip]
            n = sum(1 for k in range(1, len(seg)) if seg[k] != seg[k - 1])
            if n:
                out[key] = out.get(key, 0) + n
    return out


def depth_census_report(rows: list[dict]) -> str:
    """The depth census over a run: which instrument carries the shortfall,
    and whether it moves too little or too seldom."""
    from collections import Counter
    recs = [dict(r, file=row["file"])
            for row in rows for r in row.get("depth_census") or []]
    short = [r for r in recs if r["ratio"] is not None and r["ratio"] < 1]
    out = ["# Depth census", "",
           f"{len(recs)} instrument(s) across "
           f"{len({r['file'] for r in recs})} file(s) on `depth`'s own "
           "population (records carrying a vibrato byte the player opens). "
           "`depth` is a median over the PAIRED instruments; this is the same "
           "pairing split by instrument, plus the ones the original swings on "
           "and ours does not (`absent`), which the median cannot see.", "",
           "**Two factors, one cause each.** `amp` is our median cycle swing "
           "over the original's; `cover` is our frames whose pitch moves over "
           "the original's, on the same segments. `cause` is whichever is "
           "further from 1 in log space -- Knucklebusters' depth shortfall "
           "is the first kind (same frames, 41% less travel), which no "
           "reversal census sees.", "",
           "## Instruments swinging less than the original", "",
           "| file | ADSR | GT | effect | cause | amp | cover | "
           "moving orig/ours |",
           "|---|---|---:|---|---|---:|---:|---:|"]
    for r in sorted(short, key=lambda r: r["ratio"]):
        eff = r.get("effect")
        cov = r.get("coverage")
        out.append(
            f"| {r['file']} | `${r['adsr']:04X}` | {r.get('gt', '-')} | "
            f"{('$%02X' % eff) if eff is not None else '-'} | {r['cause']} | "
            f"{r['ratio']:.2f} | {'-' if cov is None else f'{cov:.2f}'} | "
            f"{r.get('orig_moving', 0)}/{r.get('our_moving', 0)} |")
    by = Counter(r["cause"] for r in short)
    out += ["", "## By cause", "", "| cause | instruments |", "|---|---:|"]
    out += [f"| {c} | {n} |" for c, n in by.most_common()]
    out += ["", "**Blind spots.** The population is `vibrato_records`' -- an "
            "arpeggio or a drum's sweep on a record with no vibrato byte is "
            "not here. `cover` counts frames that move, not how far; `amp` is "
            "a median over interior cycles, so a note too short for three "
            "turning points contributes to `cover` and not to `amp`. A cause "
            "is a direction to look, not a diagnosis.", ""]
    return "\n".join(out)


def noise_runs(voices: list[Voice], nframes: int) -> dict:
    """Maximal runs of noise, keyed by the ADSR latched while each one played.

    **Position-independent, which is the whole point.** Every other reading of
    the drum in this project anchors on siddump's gate-edge attack and asks what
    the waveform is at `a + k`. That anchor moves when the run's *length*
    changes -- shortening a drum's noise tick shifts five corpus instruments'
    runs from `a+1` to `a+0` -- so two settings get measured on different
    populations and their agreement rates are not comparable. Four separate
    boundary errors in one session came from this: GT 4's "one frame short" (the
    next note's `$09`), the drum's frames 1-2 against the routine's "first vbl"
    (the init path writing `$D404` after it), and the tick comparison twice.

    A run's length does not depend on where the run begins. So this finds
    maximal stretches where $D404 selects NOISE AND has GATE set (both bits, not either) and records how long each
    is, with no note boundary involved at all.

    Two rules that keep it honest:

    * a run touching frame 0 or the last frame is **dropped** -- it is cut by
      the window, and its length is a fact about the window;
    * attribution is the ADSR at the run's *midpoint*, not its start. The ADSR
      pair is a verbatim per-instrument copy (see `instrmap.py`), and the
      midpoint is inside the note however the run sits within it.

    **Reads $D404's NOISE bit AND its GATE bit together, not NOISE alone.** The waveform
    SELECT nibble is not re-latched at every note -- Confuzion's lead holds
    the noise-select bit for its entire trace while GATE toggles per note --
    so a gate-blind predicate sees one run spanning almost the whole window,
    which the frame-0/last-frame drop rule then discards entirely. Measured
    at v0.5.482 (HEAD 760f401) on Confuzion.sid, -t 180: gate-blind, the
    original reads one continuous run touching both window edges (dropped
    entirely) and `noise_run_agreement` declines the file (0 shared
    instruments). Gate-AND'd, see the measured split in this file's
    `noise_run_agreement` docstring -- both sides now produce comparable
    per-note runs instead of one edge-cut stretch.

    **Gate-AND'd, two consecutive noise notes are NOT concatenated into one
    run.** Hubbard's classic player releases the gate at the end of every
    untied note (see `release_tails`), so the predicate's AND term drops to
    zero between notes even when both are noise-selected -- a run's
    boundaries track one attack, not a stretch of noise-select regardless of
    how many notes it covers. Measured on Rasputin.sid (three ADSR pairs
    carrying noise: decimal 1539/2569/2570, hex $0603/$0A09/$0A0A), -t 180,
    -m1, subtune 0: 601 total runs across the three instruments, **0 with an
    attack inside them** -- HEAD 04fdcb5 (v0.5.488, uncommitted),
    `C:/t/nrun-dimension-states-whethe/rasputin_result.json`. This is a
    separate question from the tick-length clause below: that one is about a
    run's *length* being one frame short of a fetch; this one is about
    whether two runs ever *merge* into a longer one that a length comparison
    would then blame on the wrong note. They do not, on this file -- the
    finding is the absence.

    Returns `{adsr: Counter({run_length: count})}`. The runs the first rule
    drops are counted by `noise_edge_runs`, from the same walk -- see there
    for why a dropped run has to be recorded rather than merely dropped.
    """
    out: dict = {}
    for key, length, cut in _noise_run_walk(voices, nframes):
        if cut:
            continue                          # cut by the window
        out.setdefault(key, Counter())[length] += 1
    return out


def _noise_run_walk(voices: list[Voice], nframes: int):
    """Every maximal noise-AND-gate run, as `(adsr_at_midpoint, length, cut)`.

    One walk shared by `noise_runs` (which keeps the uncut runs) and
    `noise_edge_runs` (which counts the cut ones), so the two can never
    disagree about what a run is.
    """
    for v in voices:
        wf = register_timeline(v.wf_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        f = 0
        while f < nframes:
            if not (wf[f] & WF_NOISE and wf[f] & WF_GATE):
                f += 1
                continue
            start = f
            while f < nframes and (wf[f] & WF_NOISE and wf[f] & WF_GATE):
                f += 1
            yield adsr[(start + f - 1) // 2], f - start, (start == 0 or f >= nframes)


def noise_edge_runs(voices: list[Voice], nframes: int) -> dict:
    """How much noise `noise_runs` declined because the window cut it.

    Dropping a run that touches the window edge is right for a LENGTH -- but a
    side whose noise is ONE run the whole window long has nothing left after
    the drop, and `noise_run_agreement` then reads `noise_run_instruments` 0
    and `nrun` `-`, which is indistinguishable in the row from a file that
    plays no noise at all. That was Confuzion's row before `noise_runs` read
    the gate bit (v0.5.483): gate-blind, the original's voice 1 was one
    8998-frame run touching both edges, dropped whole, and the file's entire
    noise behaviour was visible only as the one-sided `noise` count. The
    gate-AND fixed THAT file; it did not make the mechanism impossible -- a
    voice holding noise with the gate open across the window edge is still
    dropped, and still silently. CLAUDE.md: a `-` is a finding, not a gap;
    this records the finding so the row can say WHY.

    Returns `{"runs": n, "frames": f}` -- the count of edge-cut runs and the
    frames they cover. Both are 0 for a side that sounds no noise at all, so
    a reader can tell "no noise" (0 instruments, 0 edge runs, 0 noise frames)
    from "noise the window could not measure" (0 instruments, >0 edge runs).
    """
    runs = frames = 0
    for _key, length, cut in _noise_run_walk(voices, nframes):
        if cut:
            runs += 1
            frames += length
    return {"runs": runs, "frames": frames}


def noise_gate_off_runs(voices: list[Voice], nframes: int) -> dict:
    """Audible noise `noise_runs` cannot see at all: selected under a CLOSED
    gate while the release is still sounding.

    The gate-AND (v0.5.483) is right for Confuzion's latched SELECT, but it
    makes a third cause of `nrun` `-` that the edge counters cannot name: an
    original whose drum writes its noise burst with the gate already
    dropped. Measured at v0.5.493 (HEAD 57c086e), `-t 180`, presets: on
    Kentilla, Proteus and Warhawk every original noise frame is gate-off
    (430 / 1647 / 1468 frames, `$80` and never `$81`), and every one of those
    runs but three on Kentilla begins exactly ONE frame after the gate opened
    -- `$41` attack, `$80` for 1-3 frames, `$40` -- i.e. the drum's burst on
    an envelope that has just attacked, sounding through its release, not a
    silent latched tail. Ours plays the same bursts gated (`$81`) and has no
    gate-off noise at all, so the gate-AND pairs no instrument and the
    column declines with 0 edge runs on both sides. Frames and probes:
    `C:/t/nrun-gate-off-noise/`.

    A run counts only while the voice is still audible: it must start within
    `_release_frames` of the release nibble latched on the frame the gate
    dropped, and only those frames are counted -- a SELECT left latched on a
    released voice (Confuzion's shape after its last note) is silence, not
    noise. A voice never seen gated contributes nothing, since nothing says
    it was ever sounding.

    Returns `{"runs": n, "frames": f}`, both 0 for a side with no such noise.
    Recorded per side; SCORED only through `noise_audible_runs`, the fallback
    `noise_run_agreement` consults where the gate-AND pairs nothing.
    """
    runs = frames = 0
    for v in voices:
        wf = register_timeline(v.wf_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        audible_until = -1                    # last frame the release sounds
        f = 0
        while f < nframes:
            w = wf[f]
            if f and not w & WF_GATE and wf[f - 1] & WF_GATE:
                audible_until = f + _release_frames(adsr[f] & 0x0F) - 1
            if not (w & WF_NOISE and not w & WF_GATE):
                f += 1
                continue
            start = f
            while f < nframes and wf[f] & WF_NOISE and not wf[f] & WF_GATE:
                f += 1
            if start <= audible_until:
                runs += 1
                frames += min(f, audible_until + 1) - start
    return {"runs": runs, "frames": frames}


def noise_audible_runs(voices: list[Voice], nframes: int) -> dict:
    """Maximal runs of AUDIBLE noise whatever the gate class, keyed as
    `noise_runs` keys them: the ADSR latched at the run's midpoint, a run
    touching frame 0 or the last frame dropped.

    A frame is audible noise when $D404 selects NOISE and the gate is open OR
    the frame still sits inside the release that the last gate drop latched
    (`noise_gate_off_runs`' `_release_frames` rule). Returns `{adsr:
    Counter({run_length: count})}`, `noise_runs`' shape.

    **A fallback, never the primary reading.** Folded into `noise_runs` it
    would redefine the column corpus-wide: each note's release tail joins both
    sides' runs, and the corpus A/B at 3b1c66d moved 35 files (24 up, 3 down,
    among them Kings_of_the_Beach_intro, Sanxion and Star_Paws falling) against
    the 3 whose evidence it was built for. `noise_run_agreement` therefore
    consults it ONLY where the gate-AND pairs no instrument -- the CLAUDE.md
    rescue rule (a rescue may save a file that reads nothing and must never
    disturb one that reads correctly).
    """
    out: dict = {}
    for v in voices:
        wf = register_timeline(v.wf_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        until = -1                            # last frame the release sounds
        aud = []
        for f in range(nframes):
            w = wf[f]
            if f and not w & WF_GATE and wf[f - 1] & WF_GATE:
                until = f + _release_frames(adsr[f] & 0x0F) - 1
            aud.append(bool(w & WF_NOISE and (w & WF_GATE or f <= until)))
        f = 0
        while f < nframes:
            if not aud[f]:
                f += 1
                continue
            start = f
            while f < nframes and aud[f]:
                f += 1
            if start == 0 or f >= nframes:
                continue                      # cut by the window
            out.setdefault(adsr[(start + f - 1) // 2],
                           Counter())[f - start] += 1
    return out


def release_tails(voices: list[Voice], nframes: int) -> dict:
    """The release nibble in force after each note ends, keyed by instrument.

    What this exists for: Hubbard's classic player ends an untied note by
    gating off **and writing AD = 0, SR = 0** (Commando $517C, on status bit 5
    being clear -- 91% of 53308 notes across the 72 classic-dialect files). The
    envelope is killed, so the note stops dead and the record's release nibble
    is never audible. This writer copies that nibble into the Goattracker
    instrument, where it *is* audible: 1298 of 1723 records carry a non-zero
    one, and with `$5F` on Commando's lead every note of a staccato figure
    rings through the gap that should separate it from the next.

    No existing dimension can see this. `adsr` compares the pair while a note
    plays, which agrees -- both sides write `295F` at the attack. `wave` and
    `nrun` read $D404, and both sides gate off on the same frame. What differs
    is only what the envelope does *after* the gate closes, and the report has
    never had a column for it (CLAUDE.md: it cannot see note length).

    **Read on the gate-off frame, and v0.5.200 got this wrong.** The first
    version took the *minimum* over the whole gap to the next note, reasoning
    that a minimum cannot depend on which frame the player writes on. It cannot,
    but it also cannot tell this note's cut from the *next note's* preparation:
    on Commando, records 3 and 4 hold their release for two frames and only then
    see a zero that belongs to the following note, and records 1, 7 and 12 never
    zero within the gap at all yet reached 0 somewhere later in it. The gap
    reduction scored all seven instruments as cut, the writer zeroed all seven
    releases, and the drums lost their tails -- a listener heard it immediately.

    The cut is a single write on the gate-off frame itself, so that is the frame
    to read. This is not the fixed-offset-from-an-attack mistake `noise_runs`
    warns about: nothing here is a duration, and the frame is the edge itself
    rather than an offset from it. **Widening a window is not automatically the
    safer reduction** -- it can admit a different event entirely.

    Attribution is the ADSR at the preceding run's midpoint, as in
    `noise_runs`: the pair is a verbatim per-instrument copy (`instrmap.py`)
    and the midpoint is inside the note however the run sits in it. It has to
    be read there rather than in the gap, because in the gap it is exactly the
    thing being measured -- **and the release nibble is masked out of the key
    for the same reason.** The first version keyed on the whole pair, so
    emitting a zero release moved every one of our keys from `295F` to `2950`,
    no instrument was shared with the original, and the column reported
    "nothing to compare" for the change it exists to measure. An attribution
    key must not contain the quantity being attributed.

    Returns `{adsr: Counter({release_nibble: count})}`.
    """
    out: dict = {}
    for v in voices:
        wf = register_timeline(v.wf_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        runs = []
        f = 0
        while f < nframes:
            if not wf[f] & WF_GATE:
                f += 1
                continue
            start = f
            while f < nframes and wf[f] & WF_GATE:
                f += 1
            runs.append((start, f))
        for i, (start, end) in enumerate(runs):
            if start == 0 or end >= nframes:
                continue                      # cut by the window
            nxt = runs[i + 1][0] if i + 1 < len(runs) else nframes
            if nxt >= nframes:
                continue                      # the tail runs past the window
            key = instrument_key(adsr[(start + end - 1) // 2])
            out.setdefault(key, Counter())[adsr[end] & 0x0F] += 1
    return out


def release_tail_agreement(orig: list[Voice], ours: list[Voice],
                           nframes: int) -> dict:
    """Instruments whose notes end with the same release as the original's.

    Per instrument and only where both sides have note ends to compare, on the
    same footing as `noise_run_agreement`: an instrument we drop entirely is
    absent rather than counted wrong, because that is a different defect and
    `melody` already reports it.
    """
    a, b = release_tails(orig, nframes), release_tails(ours, nframes)
    shared = paired_keys(a, b)
    matched = sum(1 for ka, kb in shared
                  if a[ka].most_common(1)[0][0] == b[kb].most_common(1)[0][0])
    longer = sum(1 for ka, kb in shared
                 if b[kb].most_common(1)[0][0] > a[ka].most_common(1)[0][0])
    return {
        "release_tail_instruments": len(shared),
        "release_tail_matched": matched,
        "release_tail_agreement": (matched / len(shared)) if shared else None,
        "release_tail_ours_longer": longer,
    }


# How many frames of a note's opening the `onset` dimension compares. Short on
# purpose: the defect it exists for is a one-frame shift at the attack, and a
# longer window starts charging for note *length*, which is a different thing
# and one this window is the wrong instrument for -- `hold` is the column that
# measures it.
ONSET_FRAMES = 4


def _wave_class(wf: int) -> int:
    """A frame's waveform class, `wave_compare`'s definition exactly.

    The select nibble alone (`wf & $F0`), gate and the other control bits
    ignored -- deliberately the *same* reduction the `wave` column uses, so
    `onset` and `wave` cannot disagree about what a frame's timbre is and then
    be read against each other. A second notion of "class" here is how two
    columns start telling different stories about one register.
    """
    return wf & 0xF0


def onset_shapes(voices: list[Voice], nframes: int,
                 relabel: dict | None = None) -> dict:
    """The waveform classes a note opens on, keyed by the instrument playing it.

    **The gap this fills.** `wave` averages per-frame waveform agreement over
    the whole window, so a wrong opening frame on an instrument with 43 notes
    is a rounding error against 3000 frames. `nrun` compares the *lengths* of
    noise runs and is deliberately position-independent, so a run that is right
    but starts a frame early scores perfect. Neither can see a mechanism
    emitted one frame out of phase -- and two emitters were, for as long as
    they had existed: the player writes the record's own waveform on a note's
    first frame and reaches the effect only on the second, where
    `_wave_program_entries` and `_two_stage_entries` both opened on the effect.
    On Trans-Atlantic that put GT 3 at `noise tri pulse noise` against the
    original's `tri noise tri pulse`, with `wave` at 63% either way.

    Keyed by the ADSR pair latched one frame *after* the attack, which is
    `instrmap.py`'s rule and for its reason: the attack frame can still hold a
    hard restart's envelope, which belongs to the player's transition rather
    than to the instrument. The key is $D405/$D406 and the measured value is
    $D404, so the two cannot contaminate each other -- the trap `release_tails`
    fell into by keying a release measurement on the pair containing it.

    A note whose window runs past `nframes` is dropped: what that would measure
    is the distance to the end of the trace.

    **No startup-lag correction, and none is wanted.** Every per-frame column
    here compares frame k to frame k and so has to be shifted by the packed
    player's 3-8 frame latency first. This reads each side at its *own* attack
    frames, so that latency cancels by construction -- the same property that
    makes `noise_runs` position-independent. Passing a lag in would move our
    reads off our own attacks and manufacture the phase error it is meant to
    detect.

    `relabel` is `KeySplit.ours`: where one of our keys stands for several of
    the original's (`key_split`), a note is read under the key of the original
    note it pairs with, or left out.

    Returns `{adsr: Counter({(class, ...): count})}`.
    """
    out: dict = {}
    for vi, v in enumerate(voices):
        wf = register_timeline(v.wf_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        for a in v.attack_frames:
            if a < 0 or a + ONSET_FRAMES > nframes:
                continue                      # cut by the window
            shape = tuple(_wave_class(wf[a + k]) for k in range(ONSET_FRAMES))
            key = adsr[min(a + 1, nframes - 1)]
            if relabel is not None and (vi, a) in relabel:
                key = relabel[(vi, a)]
                if key is None:
                    continue
            out.setdefault(key, Counter())[shape] += 1
    return out


def onset_shift(orig: tuple, ours: tuple) -> str | None:
    """`"early"`, `"late"` or None: whether one frame of shift explains a shape.

    A shape that is the original's sequence one frame out is a phase error
    rather than a wrong waveform, and the two have completely different fixes:
    section 7.www moved two emitters by a frame and left the waveforms alone.

    **The direction is easy to write backwards, so read it off an example.**
    `ours == orig[1:]` means we never played the original's first frame -- we
    are a frame ahead of it, i.e. EARLY. Trans-Atlantic's GT 3 is exactly this:
    the original opens `tri noise tri pulse` and we open `noise tri pulse
    noise`, because the player writes the record's own waveform on the note's
    first frame and our wavetable opened on the effect instead.

    **A shift only counts where the unshifted reading does not already fit.**
    On a shape the original holds constant, `ours[:-1] == orig[1:]` is true of
    any shape agreeing in its first three frames, so a note of ours that simply
    *ends* inside the window -- `noi noi noi --` against `noi noi noi noi` --
    read as a one-frame phase error, and three of the corpus's six did. That is
    a note-length difference, which is a different defect in a different place
    and the one `hold` measures; `classify_onset` calls it `short`. The
    inequality is what distinguishes evidence of a shift from a shift that
    explains nothing.
    """
    if orig == ours:
        return None
    head = ONSET_FRAMES - 1
    if ours[:head] == orig[1:] != orig[:head]:
        return "early"
    if ours[1:] == orig[:head] != orig[1:]:
        return "late"
    return None


def onset_agreement(orig: list[Voice], ours: list[Voice],
                    nframes: int, lag: int | None = None) -> dict:
    """Instruments whose notes open on the original's waveform sequence.

    Per instrument and only where both sides have onsets to compare, the same
    footing as `noise_run_agreement` and `release_tail_agreement`: an
    instrument we drop entirely is absent here rather than counted wrong,
    because `melody` already reports that and counting it twice would let one
    defect move two columns.

    `onset_first_matched` is reported beside the whole-shape figure because the
    two answer different questions -- "does the note start on the right
    waveform" and "does the whole opening line up" -- and a fix that corrects
    the first frame while leaving the rest shifted would move only the former.

    `lag` is read only to pair notes where one of our keys stands for several
    of the original's (`key_split`); the shapes are still each side's own.
    """
    split = key_split(orig, ours, nframes, lag)
    a = onset_shapes(orig, nframes)
    b = onset_shapes(ours, nframes, split.ours if split else None)
    shared = paired_keys(a, b)
    modal = {ka: (a[ka].most_common(1)[0][0], b[kb].most_common(1)[0][0])
             for ka, kb in shared}
    matched = sum(1 for k, _ in shared if modal[k][0] == modal[k][1])
    first = sum(1 for k, _ in shared if modal[k][0][0] == modal[k][1][0])
    early = sum(1 for k, _ in shared if onset_shift(*modal[k]) == "early")
    late = sum(1 for k, _ in shared if onset_shift(*modal[k]) == "late")
    # **Graded, and the ungraded form is not a substitute.** `onset_agreement`
    # demands the whole four-frame shape, which is the right thing for the
    # report -- it says "this instrument opens correctly" and nothing weaker.
    # It is the wrong thing for a *scorer*: Sigma Seven's $0FFD goes from no
    # attack transient at all to one a frame too long, a large real gain that
    # exact matching scores as zero, and `onset_first_matched` cannot see it
    # either because frame 0 already agreed both times. This counts frames.
    graded = sum(sum(1 for x, y in zip(*modal[k]) if x == y) / ONSET_FRAMES
                 for k, _ in shared)
    return {
        "onset_instruments": len(shared),
        "onset_matched": matched,
        "onset_agreement": (matched / len(shared)) if shared else None,
        "onset_frame_agreement": (graded / len(shared)) if shared else None,
        "onset_first_matched": first,
        "onset_ours_early": early,
        "onset_ours_late": late,
    }


# How far from `attack + lag` an attack of ours may land and still be "the same
# note": the pairing window of `onset_timing_compare`. Two frames either side is
# wider than any call-phase error the packed player produces (at most one
# frame, 1/multiplier of it per play call) and narrower than the shortest note
# gap, so a neighbouring note is not claimed.
ONSET_TIMING_WINDOW = 2


def pitch_anchor_shift(ours: list[Voice]) -> int:
    """Frames `startup_lag`'s pitched anchor sits after our gate-rise anchor:
    the earliest pitched first attack minus the earliest first attack, over the
    voices with attacks (0 or 1). The same two minima `startup_lag` takes, so
    `lag - pitch_anchor_shift(ours)` is the lag the gate rises themselves give."""
    vs = [v for v in ours if v.attack_frames]
    if not vs:
        return 0
    return (min(pitched_attack_frame(v) for v in vs)
            - min(min(v.attack_frames) for v in vs))


def onset_timing_compare(orig: list[Voice], ours: list[Voice],
                         nframes: int, lag: int = 0) -> dict:
    """Do our notes open on the frame the original's do, once `startup_lag`
    is taken out?

    **The gap `onset_agreement` leaves.** It reads each side at its OWN attack
    frames (`onset_shapes`), so the startup latency cancels -- and so does any
    OTHER constant offset. A conversion whose every sampled onset is a frame
    late (the call phase sits 1/multiplier past the original's, which a
    per-frame trace rounds up to a whole frame) reads 1.000 there, because
    each side's four-frame shape starts at its own attack and the shapes agree.
    This column is the one that can see it: it takes `lag` as `wave_compare`
    does, shifts the original's attack frames by it, and asks whether ours
    land on the same frame.

    **Paired, as the other onset columns are.** An original attack with no
    attack of ours within `ONSET_TIMING_WINDOW` frames is a missing note,
    which `melody` reports; counting it here would let one defect move two
    columns. Likewise an attack of ours with no original near it (`retrig`).

    **Estimated lag, not fitted.** `lag` is `startup_lag`'s. The first note of
    the tune is therefore at offset zero by construction when its attack is
    pitched where it rises (`pitched_attack_frame` is why that can differ by
    one); every later note is a measurement.

    Returns `onset_timing` (fraction at offset 0), `onset_timing_paired`,
    `onset_timing_late` and `onset_timing_early` (ours after / before the
    shifted original), and `onset_timing_offset`, the median signed offset.
    """
    # `lag` was read with our first note anchored on its PITCH frame; this
    # column reads our GATE rises, so take back the frame that anchor added
    # (`pitch_anchor_shift`) or every note whose gate leads its pitch reads one
    # early -- all 1455 of Pygmies_Revenge's paired notes at lag 6, none at 5.
    lag -= pitch_anchor_shift(ours)
    zero = late = early = 0
    offsets: list[int] = []
    for a, b in zip(orig, ours):
        theirs = sorted(f for f in b.attack_frames if 0 <= f < nframes)
        if not theirs:
            continue
        for f in a.attack_frames:
            want = f + lag
            if f < 0 or want < 0 or want >= nframes:
                continue
            near = min(theirs, key=lambda g: (abs(g - want), g))
            d = near - want
            if abs(d) > ONSET_TIMING_WINDOW:
                continue
            offsets.append(d)
            if d == 0:
                zero += 1
            elif d > 0:
                late += 1
            else:
                early += 1
    paired = zero + late + early
    offsets.sort()
    return {
        "onset_timing": (zero / paired) if paired else None,
        "onset_timing_paired": paired,
        "onset_timing_late": late,
        "onset_timing_early": early,
        "onset_timing_offset": (offsets[len(offsets) // 2] if offsets
                                else None),
    }

# The kinds an onset disagreement can be. Ordered as the report prints them:
# the match first, then the two that name a fix, then the three that are
# emitter quality.
ONSET_KINDS = ("match", "phase", "short", "flat", "invented",
               "partial", "wrong")

_CLASS_NAMES = ((0x80, "noi"), (0x40, "pul"), (0x20, "saw"), (0x10, "tri"))


def class_name(w: int) -> str:
    """A waveform class as a name. `_wave_class`'s output, not a raw byte."""
    names = [n for bit, n in _CLASS_NAMES if w & bit]
    return "+".join(names) if names else "--"


def shape_name(shape) -> str:
    return " ".join(class_name(w) for w in shape)


def classify_onset(orig: tuple, ours: tuple) -> str:
    """Which *kind* of disagreement two modal onset shapes are.

    `onset` reports a rate, and a rate says how much is wrong without saying
    what to do about it. These kinds separate fixes that have nothing to do
    with each other:

    * `flat` -- our note holds one waveform where the original's moves. A
      mechanism we do not render at all, and the group to go and read the 6502
      for. Grouped by the record's effect byte, this is a work list: the
      grouping is what turned "18% disagree" into "$01 x19, $04 x11, $80 x6,
      $0A x6" and emptied the last of those within a session (v0.5.231).
    * `phase` -- the original's sequence, one frame out. The emitter exists and
      is misplaced; section 7.www is what that fix looks like. `onset_shift` is
      the test, shared with the report's own `onset_ours_early`/`_late` so that
      the two readings of one corpus cannot drift apart.
    * `short` -- our note stops selecting a waveform inside the window while
      the original still does. A note-*length* difference, not the
      missing-mechanism defect the others are. It was the one thing no column
      measured when this kind was written (v0.5.234); `sound_runs` and the
      `hold` column are that observation as a measurement (v0.5.196), and
      `--hold-census` classifies the same population by cause.
    * `invented`, `partial`, `wrong` -- we move where the original holds, or we
      move differently. Emitter quality rather than a missing mechanism.

    **Order matters and `phase` is first**, because a genuine one-frame shift
    can also satisfy a later definition -- and the shift is the more specific
    claim. `short` is tested next for the same reason: a note that ends inside
    the window otherwise reads as `invented`, which would send the reader
    looking for a mechanism we render and the original does not, when what is
    wrong is how long the note lasts.
    """
    if orig == ours:
        return "match"
    if onset_shift(orig, ours):
        return "phase"
    if any(u == 0 and o for o, u in zip(orig, ours)):
        return "short"
    if len(set(ours)) == 1 and len(set(orig)) > 1:
        return "flat"
    if len(set(orig)) == 1 and len(set(ours)) > 1:
        return "invented"
    if any(x == y for x, y in zip(orig, ours)):
        return "partial"
    return "wrong"


def instrument_stamps(sng: bytes) -> dict:
    """`{ADSR: {"gt": n, "effect": b7}}`, read back out of the file we shipped.

    An instrument's *name* in a converted `.sng` is the converter's own
    provenance stamp, `NN:b5-b6-b7`, so the source record's effect byte is
    recoverable from the output without re-running detection. Parsed by
    `songview.parse_sng` -- a second reader of the format, checked against
    `build_sng` by `tests/test_songview.py` -- and imported here rather than at
    module scope because songview imports this module.

    The join key is the ADSR pair, for `onset_shapes`' reason: it is a verbatim
    per-instrument copy of the record. Two instruments can still share one, and
    where they do the entry says so rather than silently naming the first --
    the effect byte would then be a guess about which of them the trace heard.
    """
    from songview import parse_sng
    out: dict = {}
    for ins in parse_sng(sng).instruments:
        key = (ins.ad << 8) | ins.sr
        if key in out:
            out[key]["ambiguous"] = True
            continue
        out[key] = {"gt": ins.number, "effect": ins.effect_byte}
    return out


def onset_census(orig: list[Voice], ours: list[Voice], nframes: int,
                 stamps: dict | None = None,
                 lag: int | None = None) -> list[dict]:
    """Every instrument `onset` compared, with the kind of its disagreement.

    Same population and same modal reduction as `onset_agreement` -- the
    instruments both sides sound -- so the counts here add up to that column's
    denominator and its `match` count is that column's numerator. It is a
    classification of the same comparison, not a second measurement of it.
    """
    split = key_split(orig, ours, nframes, lag)
    a = onset_shapes(orig, nframes)
    b = onset_shapes(ours, nframes, split.ours if split else None)
    out = []
    for adsr, ours_key in paired_keys(a, b):
        o = a[adsr].most_common(1)[0][0]
        u = b[ours_key].most_common(1)[0][0]
        rec = {"adsr": adsr, "kind": classify_onset(o, u),
               "orig": list(o), "ours": list(u),
               "orig_notes": sum(a[adsr].values()),
               "our_notes": sum(b[ours_key].values())}
        rec.update((stamps or {}).get(adsr, {}))
        out.append(rec)
    return out


def reversals_by_instrument(voices: list[Voice], nframes: int) -> dict:
    """`{ADSR: reversals}`, the same count `pitch_motion` totals.

    Split by the instrument sounding the note, on the key every other census
    here uses. Deliberately the *same* reduction as `pitch_motion` -- the same
    attack-adjacent frames skipped, the same sign-change test -- so the
    per-instrument numbers add to the column's own totals rather than being a
    second measurement of the same thing.

    **A note an instrument switch starts with the gate held is attributed to
    its own instrument** (`legato_starts`). The segments and the sign-change
    count stay exactly `pitch_motion`'s -- one run per gate rise, so the sum
    is unchanged -- and each reversal is charged to the instrument sounding at
    the frame the reversing move ENDS on: the latest note start (gate rise or
    legato start) at or before it. A legato note's jump into its first pitch
    is therefore the new instrument's, as an attack's is.
    """
    from bisect import bisect_right
    out: dict = {}
    for v in voices:
        fq = register_timeline(v.freq_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        skip = set()
        for a in v.attack_frames:
            skip |= {a - 1, a, a + 1}
        atk = sorted(v.attack_frames)
        starts = note_starts(v, nframes)
        for j, a in enumerate(atk):
            nxt = atk[j + 1] if j + 1 < len(atk) else nframes
            frames = [f for f in range(a, min(nxt, nframes)) if f not in skip]
            if len(frames) < 2:
                continue
            # (frame the move ends on, direction) for every nonzero delta.
            moves = [(frames[k + 1], fq[frames[k + 1]] > fq[frames[k]])
                     for k in range(len(frames) - 1)
                     if fq[frames[k + 1]] != fq[frames[k]]]
            for k in range(1, len(moves)):
                if moves[k][1] != moves[k - 1][1]:
                    f = moves[k][0]
                    s0 = starts[bisect_right(starts, f) - 1]
                    key = adsr[s0] if s0 < nframes else 0
                    out[key] = out.get(key, 0) + 1
            # Every note's instrument is a key even at zero reversals, as it
            # was when the count was added unconditionally.
            for s0 in starts[bisect_right(starts, a) - 1:bisect_right(starts, nxt - 1)]:
                out.setdefault(adsr[s0] if s0 < nframes else 0, 0)
    return out


def pitch_effect_bits(sid_path, det=None) -> dict:
    """`{bit: name}` for the pitch-moving effect bits *this player reads*.

    **A bit's meaning is a fact about a player, not about the format.** This
    project's whole detection layer exists because `$04` is an arpeggio in
    some players and a two-stage attack in others, and `$01` is a drum in one
    dialect and a wave-program selector in another. A census that hardcodes
    the meanings will mis-attribute exactly the files whose dialect differs --
    Chimera's largest missing instrument carries `$0D`, and its `$01` is the
    drum its player sweeps the frequency with, which a fixed table filed as
    "the record's own vibrato".

    So the bits come from `Detection`, which read them out of the player, and
    a bit is named only where the player is known to act on it. Bits `$04`
    (two-stage waveform) and `$08` (pulse width) are deliberately absent: they
    move a waveform and a duty cycle, not a pitch.

    `det` may be passed by a caller that has already detected the file --
    `vibrato_records` has -- so the two do not disagree about the player and
    the file is not read twice.
    """
    from h2g.convert import _detect_tables
    from h2g.sidfile import load_sid
    if det is None:
        try:
            _, det = _detect_tables(load_sid(str(sid_path)),
                                    lambda *a, **k: None)
        except Exception:                                      # noqa: BLE001
            return {}
    out = {}
    # **Every bit below is read from `Detection`'s own field comment**, not
    # from memory. Getting this table from anywhere else has now been wrong
    # three times: `$02` was listed as a pitch mover when it was a waveform
    # alternation (§ 7.xxxxx), then removed entirely when `effect_rise` makes
    # it one, and `effect_arp` was mapped to `$10` when detect.py:98 says it
    # is `$04`.
    #
    #   effect_drum      $01  "pitch sweep down, then noise"
    #   effect_rise      $02  "+1 semitone every 4 frames"
    #   effect_arp       $04  "alternate with note - (byte >> 4)"
    #   effect_pulse_lo  $08  "accumulate +6 into pulse width LO"   <- not pitch
    #
    # `$02` is the instructive one: it moves a pitch under `effect_rise` and a
    # waveform under `wave_alternate`, and no player has both.
    if det.effect_drum:
        out[0x01] = "drum"
    if det.effect_rise:
        out[0x02] = "rise"
    if det.effect_arp:
        out[0x04] = "arp"
    # **THE SENTENCE THAT USED TO STAND HERE WAS WRONG ABOUT THE EMITTER, and
    # it was the whole reason this line was ungated.** It read: "Bit $10 has no
    # detection flag: `goatwriter.EFFECT_PITCH_SEQ_MASK` is applied to the
    # record unconditionally, so the project already treats its meaning as
    # stable across the family." The wording is kept so a grep for it lands on
    # its own correction. `goatwriter._pitch_seq_notes` opens with
    # `seq = det.pitch_seq; if seq is None: return None` and only THEN tests
    # `data[rec + 7] & EFFECT_PITCH_SEQ_MASK` per record -- so the emitter
    # makes BOTH checks and the mask is not applied unconditionally at all.
    # This census made neither, which is CLAUDE.md's "a detection flag about a
    # player is not a fact about a record" in the direction that invents a
    # cause rather than missing one.
    #
    # MEASURED at 5a2fa2d over the 95-file corpus: `_find_pitch_seq` detects
    # on 36 files, and 54 files contain no `AND #$10` (opcode pair 29 10)
    # anywhere in their bytes. International_Karate and Formula_1_Simulator
    # are both in that group -- 0 occurrences each, pitch_seq undetected --
    # and their $55 is bit $04's arpeggio DEPTH nibble, a different mechanism.
    # Gating here stops attributing `pitchseq` on every file where detection
    # found none, which is 59 of 95 and not the two the report happened to
    # name.
    if det.pitch_seq is not None:
        out[0x10] = "pitchseq"
    if det.effect_bit40:
        out[0x40] = "atkpitch"
    if det.effect_bit80:
        out[0x80] = "bit80"
    if det.wave_program >= 0 and det.wave_program_gate:
        out.setdefault(det.wave_program_gate, "program")
    return out


# Pitch-moving mechanisms in the order they dominate a record that carries
# several. An arpeggio restates the note every few frames, a drum sweeps it,
# a wave program slides it, and a fixed attack pitch moves it twice a note.
VIB_CAUSE_ORDER = (0x10, 0x04, 0x01, 0x02, 0x80, 0x40, 0x08)

# Fallback meanings, used only where detection could not be run. Kept so the
# census still classifies something on a file whose tables cannot be read, and
# ordered by how much of the corpus's movement each accounts for.
VIB_CAUSES = (
    (0x10, "arp", "bit $10, a pitch sequence on a **global** phase counter -- "
                  "a wavetable restarts at every note, so no rotation of it is "
                  "right more than 1/steps of the time (section 7.ttt)"),
    (0x02, "alt", "bit $02's alternating waveform, which moves the pitch as a "
                  "side effect"),
    # Both of these move the pitch and both were being filed as `plain` --
    # "the record's own vibrato" -- until the release-nibble join started
    # returning effect bytes at all. Las Vegas Video Poker's largest row, 2698
    # reversals, is `$44`.
    (0x80, "drum", "bit $80's drum, whose block sweeps the frequency down and "
                   "repeats -- the sweep is movement and the repeat reverses "
                   "it"),
    (0x40, "atkpitch", "bit $40's fixed attack pitch from the note table: the "
                       "voice is pulled to one pitch and returns, which is two "
                       "reversals a note"),
)


def stamp_for(stamps: dict | None, adsr: int) -> dict:
    """The provenance stamp for an ADSR pair, joined on the bits we keep.

    **The release nibble cannot be part of this key.** `instrument_stamps`
    reads our own `.sng`, and `--cut-release` -- in `presets.json`'s `always`
    block -- rewrites that nibble, so an exact join drops every instrument
    whose release the conversion changed. Las Vegas Video Poker matched 1 of
    the 6 envelope pairs its original sounds and Thrust 6 of 9; masking takes
    both to all of them, and the 67 unattributed rows of the corpus vibrato
    census were that and not an unread record.

    Same trap as `release_tails`, which keyed a release measurement on the
    pair containing it (§ 7.xxxx) -- except the rule is broader than that
    docstring states. A key must not contain a field the *conversion* alters,
    whether or not the column measures it.

    Masking can make two instruments collide that the full pair separated, so
    an exact hit is preferred and a masked one is taken only when it is
    unique.
    """
    if not stamps:
        return {}
    if adsr in stamps:
        return stamps[adsr]
    hits = [v for k, v in stamps.items()
            if instrument_key(k) == instrument_key(adsr)]
    return dict(hits[0], release_masked=True) if len(hits) == 1 else {}


def vib_census(orig: list[Voice], ours: list[Voice], nframes: int,
               stamps: dict | None = None, bits: dict | None = None
               ) -> list[dict]:
    """Every instrument both sides oscillate, and how much of it we reproduce.

    `vib` is a whole-file ratio, and a whole-file ratio cannot say *which*
    instrument is missing its movement -- which matters because the answer
    decides what to fix. The balloon song read 0.17x and was taken for a
    vibrato-rate defect; the one instrument that actually carries a vibrato
    byte was within 20% of the original, and the missing 1812 reversals
    belonged to an arpeggio never read at all (section 7.ttt). That is the
    mistake this exists to prevent: attribute the ratio before tuning the
    mechanism assumed to produce it.
    """
    a = reversals_by_instrument(orig, nframes)
    b = reversals_by_instrument(ours, nframes)
    # **Paired, not unioned.** `--cut-release` rewrites the release nibble, so
    # the original's `$0A0C` is our `$0A00`; a union counts them as two
    # instruments and reports the first as emitting nothing. Las Vegas Video
    # Poker's five arpeggio instruments each showed `ours 0` that way while
    # the conversion carried a correct alternation -- `note, note, note-4,
    # jump` -- in its wavetable. v0.5.292 routed the six column intersections
    # through `paired_keys` and left this census on the union it was written
    # with.
    pairs = dict(paired_keys(a, b))
    out = []
    for adsr in sorted(set(a) | (set(b) - set(pairs.values()))):
        o = a.get(adsr, 0)
        u = b.get(pairs.get(adsr, adsr), 0)
        if not o and not u:
            continue
        rec = {"adsr": adsr, "orig": o, "ours": u,
               "ratio": (u / o) if o else None}
        rec.update(stamp_for(stamps, adsr))
        eff = rec.get("effect")
        # `plain` asserts that no oscillating bit is set, which is a claim
        # about the record. Where the stamp could not be recovered -- two
        # instruments sharing an ADSR pair, the ambiguity of section 7.zzzz --
        # there is nothing to make that claim from, and calling it `plain`
        # would put 67 of the corpus's 148 into a bucket labelled "the
        # record's own vibrato" on no evidence.
        if eff is None:
            rec["cause"] = "unknown"
        elif bits:
            # Detection's own reading, in order of how much pitch each
            # mechanism moves -- **not** by bit value. A record carrying both
            # the drum and the arpeggio is named for whichever dominates, and
            # sorting numerically picked `$02` over `$01` on every `$2B`
            # record in the corpus.
            hit = [n for bit in VIB_CAUSE_ORDER
                   if (n := bits.get(bit)) and eff & bit]
            rec["cause"] = hit[0] if hit else "plain"
        else:
            rec["cause"] = next((n for bit, n, _ in VIB_CAUSES if eff & bit),
                                "plain")
        out.append(rec)
    return out


def vib_census_report(rows: list[dict]) -> str:
    """The vibrato census over a run: where the missing oscillation lives."""
    from collections import Counter
    recs = [dict(r, file=row["file"])
            for row in rows for r in row.get("vib_census") or []]
    short = [r for r in recs if r["orig"] and (r["ours"] / r["orig"]) < 0.5]
    out = ["# Vibrato census", "",
           f"{len(recs)} instrument(s) across "
           f"{len({r['file'] for r in recs})} file(s) whose pitch oscillates "
           "on either side. `vib` is a whole-file ratio; this is the same "
           "count split by the instrument sounding it, so the rows add to "
           "that column rather than re-measuring it.", "",
           "**Why this is asked before anything is tuned.** The balloon song "
           "read `vib` 0.17x and it was taken for a vibrato-rate defect. The "
           "one instrument carrying a vibrato byte was within 20% of the "
           "original; the missing 1812 reversals were an arpeggio on a global "
           "counter that no wavetable can hold (section 7.ttt). A rate that "
           "looks wrong may be a mechanism that is absent.", "",
           "## Instruments reproducing under half the original's oscillation",
           "", "| file | ADSR | GT | effect | cause | orig | ours |",
           "|---|---|---:|---|---|---:|---:|"]
    for r in sorted(short, key=lambda r: -(r["orig"] - r["ours"])):
        eff = r.get("effect")
        out.append(
            f"| {r['file']} | `${r['adsr']:04X}` | {r.get('gt', '-')} | "
            f"{('$%02X' % eff) if eff is not None else '-'} | {r['cause']} | "
            f"{r['orig']} | {r['ours']} |")
    # **Absent and slow are different defects and must not share a row.**
    # `plain` reads as "a vibrato-rate shortfall", and 135 of its 148
    # instruments emit *no* oscillation at all -- nothing to speed up. Tuning
    # a rate would move the 13 that are merely slow.
    out += ["", "## By cause", "",
            "`absent` is an instrument the original oscillates and we do not "
            "move at all; `slow` is one that moves too little. They have "
            "different fixes, so they are counted apart.", "",
            "| cause | absent | slow | instruments | reversals missing |",
            "|---|---:|---:|---:|---:|"]
    by = Counter()
    absent = Counter()
    lost = Counter()
    for r in short:
        by[r["cause"]] += 1
        absent[r["cause"]] += (r["ours"] == 0)
        lost[r["cause"]] += r["orig"] - r["ours"]
    for cause, n in by.most_common():
        out.append(f"| {cause} | {absent[cause]} | {n - absent[cause]} | "
                   f"{n} | {lost[cause]} |")
    # Derived from the rows rather than written down, so it cannot go stale
    # the way the first draft did -- it said "135 of 148" after `unknown` was
    # split out of `plain` and the numbers had become 68 of 81.
    n_absent = sum(absent.values())
    out += ["",
            f"**{n_absent} of these {len(short)} instruments emit no "
            f"oscillation at all**, against {len(short) - n_absent} that "
            "merely run slow. That is the reading to take from this table: "
            "the shortfall is overwhelmingly a movement that never reached "
            "the file, not a rate to tune.", "",
            "`plain` is an instrument whose effect byte is known and carries "
            "no oscillating bit, so its movement is the record's own vibrato "
            "byte. `unknown` is one whose byte could not be recovered -- "
            "`instrument_stamps` keys on the ADSR pair and two instruments "
            "can share one (section 7.zzzz) -- so no mechanism is claimed "
            "for it. `alt` and `arp` are mechanisms; `arp` runs on a global "
            "phase counter and a per-note wavetable cannot hold it at all "
            "(section 7.ttt).", ""]
    return "\n".join(out)


def census_report(rows: list[dict]) -> str:
    """The onset census over a whole run: what the misses are made of.

    Written as a separate document rather than a section of the report because
    it is a queue rather than a measurement -- the report says how the corpus
    scores, this says which files to open next and why.
    """
    recs = [dict(r, file=row["file"])
            for row in rows for r in row.get("onset_census") or []]
    out = ["# Onset census", "",
           f"{len(recs)} instrument(s) compared across "
           f"{sum(1 for r in rows if r.get('onset_census'))} file(s). Each is "
           "one instrument both sides sound, keyed by its ADSR pair and read "
           "at its own attack frames -- the population the `onset` column "
           "scores, classified by the *kind* of its disagreement.", ""]
    counts = Counter(r["kind"] for r in recs)
    out += ["| kind | n | share |", "|---|---:|---:|"]
    for k in ONSET_KINDS:
        n = counts.get(k, 0)
        out.append(f"| {k} | {n} | {100 * n / len(recs):.1f}% |"
                   if recs else f"| {k} | {n} | - |")
    out.append("")

    misses = [r for r in recs if r["kind"] != "match"]
    flat = [r for r in misses if r["kind"] == "flat"]
    if flat:
        by_eff = Counter(r.get("effect") for r in flat)
        out += ["## `flat` misses by the record's effect byte", "",
                "A mechanism the original runs and we hold flat, grouped by "
                "the source record's `+7`. This is the work list: a group "
                "whose bit is already implemented points at option selection, "
                "one whose bit is not points at the player.", "",
                "| effect | n | files |", "|---|---:|---:|---:|---|"]
        for eff, n in by_eff.most_common():
            files = sorted({r["file"] for r in flat if r.get("effect") == eff})
            name = "-" if eff is None else f"`${eff:02X}`"
            out.append(f"| {name} | {n} | {', '.join(files)} |")
        out.append("")

    if misses:
        out += ["## Every disagreement", "",
                "| file | GT | ADSR | effect | kind | original | ours | notes |",
                "|---|---:|---|---|---|---|---|---:|"]
        for r in sorted(misses, key=lambda r: (ONSET_KINDS.index(r["kind"]),
                                               r["file"], r["adsr"])):
            eff = r.get("effect")
            out.append(
                f"| {r['file']} | {r.get('gt', '-')} | `${r['adsr']:04X}` | "
                f"{'-' if eff is None else f'${eff:02X}'} | {r['kind']} | "
                f"`{shape_name(r['orig'])}` | `{shape_name(r['ours'])}` | "
                f"{r['orig_notes']}/{r['our_notes']} |")
        out.append("")
    return "\n".join(out)


def sound_note_runs(voices: list[Voice], nframes: int,
                    relabel: dict | None = None) -> dict:
    """`{adsr: [(held, slot), ...]}` -- per note, what `sound_runs` reduces.

    NAMING NOTE: `sound_note_runs` / `sound_runs` / `sound_run_agreement` /
    `sound_run_delta` / `sound_run_instruments` / `sound_run_matched` are this
    module's NOTE-LENGTH family -- a register reduction feeding the `hold`
    column. They are unrelated to `sound.py`'s RENDERED-AUDIO family
    (`sound_frames`, `sound_lag_ms`, `sound_cache`, `sound_failed`, `aud`,
    `loud`), which is a waveform comparison over sidplayfp renders. Both
    families share only the plain `sound_` prefix -- a grep for `sound_run`
    alone does NOT hit sound.py, only the trailing underscore in `sound_run_*`
    separates the two on a bare `sound_` grep. `sound_run_agreement` is a
    dict key written into `build/fidelity.json` (read by `presets.py`,
    `approvals.py`, `songview.py` and task verifies that quote it), so it is
    documented here rather than renamed to keep that key stable.

    Split out of `sound_runs` in v0.5.254 so the census below can read the
    note's **slot** as well as the frames it sounds for. The two are different
    questions and the histogram of § 7.uuuu conflated them: a note can be short
    because we stop sounding inside a slot the same length as the original's
    (a hold defect) or because the slot itself is shorter (a *timing*
    difference, which `hold` was never meant to measure and cannot fix).

    `held` is frames with a waveform selected from the attack, `slot` is frames
    to the next attack on that voice, and `total` is frames sounding *anywhere*
    in the slot. `sound_runs` is `held` alone, unchanged.

    `total` exists because `held` stops at the first deselected frame, and a
    player that drops the waveform for one frame and resumes has not ended its
    note -- I_Ball's `$0909` sounds `41 41 41 40 40 40 08 40 40 ...`, which
    reads as a twelve-frame note against our twenty-three and is a
    twenty-three-frame note with a hole in it. That is a fact about the
    reduction, not about the conversion, and `classify_hold` calls it `gap`.
    """
    out: dict = {}
    for _, _, key, note in _sound_notes(voices, nframes, relabel):
        out.setdefault(key, []).append(note)
    return out


def _selects_waveform(w: int) -> bool:
    """A control byte that sounds a waveform: a waveform nibble set, and not
    a TEST frame with the gate clear. TEST holds the oscillator at zero, so
    `$18` (triangle + TEST) is silent: Trans-Atlantic's original goes
    `11 .. 0 0` where ours goes `11 .. 18 18`, and `wf & 0xF0` read ours as
    eleven frames held against five.

    **Only the gate-clear TEST frame is excluded.** A gate-SET one (`$89`,
    `$FF`) stays counted as before: excluding it too moved Go_Go_Dash and
    Pacific_Coast (ours opens every note on `$89`, the original on `$81`; hold
    1.000 -> .929 and .909) and Wiz (original `$FF` frames; 1.000 -> .917)."""
    return bool(w & 0xF0) and not (w & 0x08 and not w & 0x01)


def _sound_notes(voices: list[Voice], nframes: int,
                 relabel: dict | None = None):
    """`(voice, attack, adsr key, (held, slot, total))` for every whole note.

    The enumeration `sound_note_runs` groups by key, split out so
    `hold_populations` can read the same notes by attack frame instead.

    `relabel` is `KeySplit.ours` (`key_split`): a note it names is read under
    the key it gives, or left out where that is None.
    """
    for vi, v in enumerate(voices):
        wf = register_timeline(v.wf_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        attacks = sorted(a for a in v.attack_frames if 0 <= a < nframes)
        for i, a in enumerate(attacks):
            stop = attacks[i + 1] if i + 1 < len(attacks) else nframes
            if stop >= nframes:
                continue                      # cut by the window
            held = 0
            while a + held < stop and _selects_waveform(wf[a + held]):
                held += 1
            total = sum(1 for k in range(stop - a)
                        if _selects_waveform(wf[a + k]))
            key = adsr[min(a + 1, nframes - 1)]
            if relabel is not None and (vi, a) in relabel:
                key = relabel[(vi, a)]
                if key is None:
                    continue
            yield (vi, a, key, (held, stop - a, total))


# How far apart, in frames, an original attack and ours may be and still be
# the same note. Twelve is `sound_pair`'s reach in the column pass that found
# the split key (Human_Race: every pair at lag 0 or -8, none beyond).
SPLIT_PAIR_REACH = 12


def hold_populations(orig: list[Voice], ours: list[Voice], nframes: int,
                     lag: int | None = None,
                     ) -> list[tuple[int, int, list, list]]:
    """`(their key, our key, their notes, our notes)` for every `hold` pair.

    **A key that `--cut-release` splits is read whole.** `paired_keys` joins
    by key, and `cut_release` rewrites the release nibble on our side only, so
    one original instrument can land on two of our keys: Human_Race `$0A09`
    has 509 notes, ours keeps `$0A09` on 92 and `$0A00` on 417, and the exact
    pair compared 509 notes with the 92 -- a mode over a fifth of the
    instrument. Thrust `$0FFF` (165 notes; ours 20 under `$0FFF`, 101 under
    `$0FF0`) is the same shape. Las Vegas `$0A0C` has no note of ours under
    its own key at all and the masked fallback hands it the whole `$0A0x`
    family.

    So for a pair that is split -- an exact pair on which ours keeps fewer
    than half the notes the original has (`2 * ours < theirs`) while the rest
    of them strike under a sibling of our key -- our population becomes **the
    notes of ours that strike where its original notes do**: same voice,
    nearest attack within `SPLIT_PAIR_REACH`, one of ours per original note,
    restricted to keys in the original key's masked family. Every other pair
    keeps `paired_keys`' population untouched, so a file with no split key
    reads exactly as before.

    **The short count is the trigger, and a sibling key alone is not.** A
    first draft re-read every pair that had any sibling, or that came from the
    masked fallback; on a corpus A/B that flipped `match` to `slot` on eight
    instruments of seven files (Commando `$0909`, Confuzion, Action Biker
    `$0739`, One Man and His Droid `$077F`/`$088F`, ...). Where the exact pair
    already holds the original's whole population, a nearest-attack join over
    dense notes can pair a note with its neighbour's sibling key, and the
    subset it keeps is no better a population than the one it replaced.
    A masked-fallback pair (Las Vegas `$0A0C`) is left as `paired_keys` has
    it: its verdict did not move under either reading.

    **The opposite split is `key_split`'s**: two original keys that our
    `--cut-release` makes one (Ninja `$3800`/`$380A`). Our notes are then read
    each under the key of the original note they pair with, `lag` placing the
    pairing, and the sibling re-read above does not run on those keys.
    """
    split = key_split(orig, ours, nframes, lag)
    a = sound_note_runs(orig, nframes)
    b = sound_note_runs(ours, nframes, split.ours if split else None)
    pairs = paired_keys(a, b)
    # A key `key_split` read note by note is already the population of the
    # original's notes, so the sibling re-read below must not run on it, and
    # the reports name the key our notes really carry.
    split_keys = set(split.raw) if split else set()
    out = [[ka, split.raw.get(ka, kb) if ka in split_keys else kb,
            a[ka], b[kb]] for ka, kb in pairs]
    if not out:
        return [tuple(r) for r in out]

    ours_by_voice: dict[int, list] = {}
    for vi, at, key, note in _sound_notes(ours, nframes):
        ours_by_voice.setdefault(vi, []).append((at, key, note))
    wanted = {ka for ka, _ in pairs}
    orig_by_key: dict[int, list] = {}
    for vi, at, key, _ in _sound_notes(orig, nframes):
        if key in wanted:
            orig_by_key.setdefault(key, []).append((vi, at))

    for rec in out:
        ka, kb = rec[0], rec[1]
        if ka in split_keys:
            continue
        fam = instrument_key(ka)
        used: set = set()
        got: list = []                  # (our key, note), in attack order
        for vi, at in orig_by_key.get(ka, []):
            cands = ours_by_voice.get(vi, [])
            lo = bisect.bisect_left(cands, (at - SPLIT_PAIR_REACH,))
            best = None
            for j in range(lo, len(cands)):
                if cands[j][0] > at + SPLIT_PAIR_REACH:
                    break
                if (vi, j) in used:
                    continue
                if best is None or abs(cands[j][0] - at) < abs(
                        cands[best][0] - at):
                    best = j
            if best is None:
                continue
            used.add((vi, best))
            if instrument_key(cands[best][1]) == fam:
                got.append((cands[best][1], cands[best][2]))
        siblings = sum(1 for k, _ in got if k != kb)
        if siblings and ka == kb and 2 * len(rec[3]) < len(rec[2]):
            rec[3] = [n for _, n in got]
    return [tuple(r) for r in out]


def sound_runs(voices: list[Voice], nframes: int) -> dict:
    """How many frames each note keeps a waveform selected, by instrument.

    **The one thing no column measured.** CLAUDE.md has said for a long time
    that nothing here sees note *length*, and the `onset` census's `short` kind
    (v0.5.234) named five instruments where our note stops selecting a waveform
    inside the four-frame opening window while the original still does. This is
    that observation as a measurement.

    What the two sides do, Commando voice 0, twelve-frame notes:

        ORIGINAL  15 80 80 14 14 14 14 14 14 14 14 14 | next attack
        OURS      15 81 81 15 15 15 15 15 15 14 14 09 | next attack

    The original leaves its waveform latched to the last frame; ours spends
    that frame on `$09` -- the test bit and the gate, no waveform selected at
    all. Goattracker fetches the next note `gatetimer & $3f` ticks early
    (gplay.c:905) and writes the instrument's `firstwave` then, so the note
    before it loses its final frame. Every instrument of every corpus file is
    one frame short for that reason.

    **The deficit is a number of play calls, not of frames, and that is what
    makes the column's zeros ambiguous.** Re-measured at **v0.5.429** with
    `--hold-census`, which classifies each instrument by *why* its modal note
    length differs rather than by a raw offset -- 526 instruments across 82
    files, `fetch` counted against that rate's whole population:

        -S1   fetch 109 of 138        (no --no-test-restart)
        -S1   fetch   0 of  59        (with --no-test-restart)
        -S2   fetch 144 of 154
        -S3   fetch  12 of  66
        -S4   fetch   0 of  28
        -S5   fetch   0 of  34
        -S6   fetch   2 of   2
        -S7   fetch   0 of  21
        -S9   fetch   0 of   9

    The figures this block carried until v0.5.429 were an earlier statistic
    over 415 instruments (`-S1` 106 at -1, `-S4` 17 of 17 at 0). They were
    right in shape and stale in both counts; `--hold-census` superseded the
    offset reduction and the numbers had not followed it here.

    The next-note fetch is `gatetimer & $3f` **calls** early, so at `-S4` it
    costs a quarter of a frame and siddump -- which samples once per frame --
    cannot see it at all. **A zero at `-S4` or above therefore means "not
    visible", not "correct"**, and the same is true of half the `-S3` files.
    The option removes it outright at every rate, which is why the preset
    search takes it only on files below `-S4`: all nine that carry it are
    `-S1` but for Delta at `-S2`, and that is a prediction this made before
    the list was looked at.

    **THE DEFICIT IS REFUSED RATHER THAN EMITTED, AND THIS IS THE REASON.**
    `fetch` is the largest kind in the census -- 267 of 526 instruments,
    50.8% -- so the temptation to close it is real. It cannot be closed by
    lengthening a note: the frame is lost to *Goattracker's own* next-note
    fetch (gplay.c:905), not to anything this converter emits, so there is no
    row length or gatetimer that returns it. The one thing that does remove it
    is `--no-test-restart`, which deletes the frame our conversion spends on
    `$09` -- and that is already a searchable per-song option, selected on nine
    files. Forced corpus-wide it costs **melody -26.3pp over 68 files** and
    takes Delta Mix-E-Load to 0%, because siddump needs a frame below `$10` to
    name an attack at all and four columns collapse when the instrument can no
    longer see our note starts. So the deficit is a known, measured, priced
    limitation of the target player, not an open defect: closing it globally
    costs more than it buys, and closing it per song is what the search
    already does.

    The far tail is a different thing again and not note length at all: the
    six instruments beyond +50 frames are one held note apiece, or a voice
    whose orderlist we misread so it never retriggers (Knucklebusters `$00F8`
    sounds 959 frames over 2 notes against the original's 9 over 94 -- the
    version-0 dialect of § 7.qqqq), or Rasputin, whose subtunes the init
    remaps so the two sides are different music.

    **Capped at the next attack, and the cap is what makes it bounded.** A
    gated-off voice keeps its waveform latched, so "until the waveform is
    deselected" would run through the rest of the tune on the original side and
    be dropped as window-cut. The quantity here is therefore *frames sounding
    within this note's own slot*, which is what a listener hears as the note's
    length, and both sides are cut the same way. A note whose slot reaches the
    end of the window is dropped: its length would be a fact about the window.

    Keyed by the ADSR pair one frame after the attack -- `onset_shapes`' rule
    and for its reason. The key is $D405/$D406 and the measured quantity is a
    duration, so neither can contaminate the other.

    Returns `{adsr: Counter({frames: count})}`, reduced from
    `sound_note_runs` so the column and the census below cannot drift apart.
    """
    return {k: Counter(h for h, *_ in v)
            for k, v in sound_note_runs(voices, nframes).items()}


def sound_run_agreement(orig: list[Voice], ours: list[Voice],
                        nframes: int, lag: int | None = None) -> dict:
    """Instruments whose notes sound for as long as the original's.

    Same footing as `noise_run_agreement`: instruments both sides play, modal
    length each, and an instrument only one side sounds is absent rather than
    counted wrong.

    `sound_run_delta` is the modal signed difference in frames and is the
    number to read while the agreement sits at zero -- it says *how* short
    rather than merely that nothing matches. As shipped it is `-1` on every
    file measured; forcing `--no-test-restart`, which writes the record's own
    waveform into `firstwave` instead of `$09`, takes Commando from 0 of 6
    instruments matching to 6 of 6 and the delta to 0.
    """
    shared = hold_populations(orig, ours, nframes, lag)
    pairs = [(Counter(h for h, *_ in on).most_common(1)[0][0],
              Counter(h for h, *_ in un).most_common(1)[0][0])
             for _, _, on, un in shared]
    matched = sum(1 for x, y in pairs if x == y)
    deltas = Counter(y - x for x, y in pairs)
    return {
        "sound_run_instruments": len(shared),
        "sound_run_matched": matched,
        "sound_run_agreement": (matched / len(shared)) if shared else None,
        "sound_run_delta": (deltas.most_common(1)[0][0] if deltas else None),
    }


HOLD_KINDS = ("match", "fetch", "slot", "thin", "sparse", "gap",
              "short", "long")


def classify_hold(delta: int, slot_delta: int,
                  orig_notes: int, our_notes: int,
                  orig: tuple[int, int] = (0, 0),
                  ours: tuple[int, int] = (0, 0)) -> str:
    """Which of the four things a `hold` disagreement is.

    § 7.uuuu separated the column's tail into a call-rate artefact, a handful
    of other defects wearing a length costume, and an unattributed remainder of
    46 instruments at -2..-7 and ~38 at +5..+23. This is that remainder asked
    the question the histogram could not: **is the note shorter, or is its
    slot?**

    * `fetch`  -- one frame short with the slot unchanged: Goattracker's
      next-note fetch, `gatetimer & $3f` play calls early (gplay.c:905). The
      bulk of the column, removed outright by `--no-test-restart`.
    * `slot`   -- the length difference is the *slot's* difference, within a
      frame. The note is as long as the room it is given; what differs is when
      the next note arrives, which is a timing question `hold` does not measure
      and no wavetable edit can fix. Read `--pace` and `retrig`, not this.
    * `sparse` -- one side plays at least twice as many notes under this ADSR,
      so the two modes are taken over different music.
    * `thin`   -- fewer than four notes on one side. A mode over one note is
      that note; § 7.uuuu's far tail is mostly this, single held notes whose
      "length" is a fact about the window.
    * `gap`    -- one side sounds for as many frames as the other *in total*
      but drops the waveform for a frame in the middle, and `held` stops at
      the first hole. A limitation of the reduction, not a difference in the
      music.
    * `short` / `long` -- an equal slot, an equal population, an uninterrupted
      run, and we stop sounding early or keep sounding late. This is the
      residue that is actually about the note's length.

    `slot` outranks `fetch` where both fit -- a note one frame short in a slot
    one frame short is over-determined, and above `-S3` the fetch costs a
    fraction of a frame, so the slot is the reading that can be true at every
    rate.

    `orig` and `ours` are each `(held, total)`; they default to zeros so the
    four-argument form still classifies everything but `gap`.
    """
    if delta == 0:
        return "match"
    if slot_delta and abs(delta - slot_delta) <= 1:
        return "slot"
    if delta == -1:
        return "fetch"
    if min(orig_notes, our_notes) < 4:
        return "thin"
    if orig_notes >= 2 * our_notes or our_notes >= 2 * orig_notes:
        return "sparse"
    if ((orig[1] > orig[0] and abs(ours[0] - orig[1]) <= 1)
            or (ours[1] > ours[0] and abs(orig[0] - ours[1]) <= 1)):
        return "gap"
    return "short" if delta < 0 else "long"


def hold_census(orig: list[Voice], ours: list[Voice], nframes: int,
                stamps: dict | None = None,
                lag: int | None = None) -> list[dict]:
    """Every instrument `hold` compared, with the kind of its disagreement.

    Same population and same modal reduction as `sound_run_agreement` -- the
    instruments both sides sound -- so the counts here add up to that column's
    denominator and `match` is its numerator, exactly as `onset_census` stands
    to `onset_agreement`. Computed from the traces the column just scored
    rather than from a second pipeline, for the reason given there.
    """
    def modal(notes):
        """The typical note's length, and *its own* slot.

        The held length is `sound_runs`' mode, unchanged, so `match` here stays
        the column's numerator. The slot is then the mode among the notes that
        length was taken from, rather than an independent mode over all of
        them -- two independent modes can report a note sounding for longer
        than its slot, which is not a thing a note can do.
        """
        h = Counter(x for x, _, _ in notes).most_common(1)[0][0]
        same = [(s, t) for x, s, t in notes if x == h]
        return (h, Counter(s for s, _ in same).most_common(1)[0][0],
                Counter(t for _, t in same).most_common(1)[0][0])

    counts = hold_note_counts(orig, ours, nframes, lag)
    out = []
    for adsr, ours_key, on, un in hold_populations(orig, ours, nframes, lag):
        oh, os_, ot = modal(on)
        uh, us, ut = modal(un)
        rec = {"adsr": adsr, "orig_held": oh, "our_held": uh,
               "delta": uh - oh, "orig_slot": os_, "our_slot": us,
               "slot_delta": us - os_,
               "orig_total": ot, "our_total": ut,
               "orig_notes": len(on),
               "our_notes": len(un)}
        w, t = counts.get(adsr, (0, 0))
        rec["holdn"] = (w / t) if t else None   # note by note; see holdn

        rec["kind"] = classify_hold(rec["delta"], rec["slot_delta"],
                                    rec["orig_notes"], rec["our_notes"],
                                    (oh, ot), (uh, ut))
        rec.update((stamps or {}).get(adsr, {}))
        out.append(rec)
    return out


def sound_run_agreement_nofetch(orig: list[Voice], ours: list[Voice],
                                nframes: int,
                                lag: int | None = None) -> dict:
    """`hold` with the next-note fetch frame forgiven -- the `holdnf` column.

    Same population and same modal reduction as `sound_run_agreement`, taken
    from `hold_census` so the two cannot drift apart: an instrument counts as
    agreeing when its census kind is `match` **or `fetch`** (one frame short in
    an unchanged slot, Goattracker's own next-note fetch, gplay.c:905).

    `hold` itself is left alone -- it is an acceptance term of
    `fidelity_better`, and every figure ever quoted for it stays comparable.
    This is the column to read when `hold` sits at 0%: whatever it still
    misses is `slot`, `short`, `long` and the rest, not the fetch frame. It
    is **blind to a one-frame fetch difference by construction**, so it cannot
    be used to judge `--no-test-restart`; `hold` is the column for that.

    **An instrument that is `match` or `fetch` once the `$09` frames are
    given back also agrees** (`_fetch_given_back`, `fetch_frames`' reading),
    and counts in `sound_run_fetch`. Where only some records gate off early
    one instrument's notes end both ways, the two lengths split its bin and a
    third can take the mode: Chimera `$080A`, 9- and 18-frame notes, every
    one exact or one `$09` frame short, read 8 against 18, `slot`.
    """
    recs = hold_census(orig, ours, nframes, lag=lag)
    if not recs:
        return {"sound_run_agreement_nofetch": None, "sound_run_fetch": 0}
    agree = {r["adsr"] for r in recs if r["kind"] in ("match", "fetch")}
    back = {r["adsr"] for r in hold_census(
        orig, _fetch_given_back(ours, nframes), nframes, lag=lag)
        if r["kind"] in ("match", "fetch")} - agree
    fetch = sum(1 for r in recs if r["kind"] == "fetch" or r["adsr"] in back)
    ok = sum(1 for r in recs if r["adsr"] in agree | back)
    return {"sound_run_agreement_nofetch": ok / len(recs),
            "sound_run_fetch": fetch}


HOLDN_REACH = 12      # frames: how far an attack may sit from its pair
# A paired note agrees when ours is held for `HOLDN_LOW..HOLDN_HIGH` frames
# more than the original's: one frame either side of 0, and one frame either
# side of -1, the next-note fetch frame every file loses (`classify_hold`'s
# `fetch`). A fetch frame plus a frame of slot jitter reads -2, and 99 of
# Pandora `$0079`'s 135 notes sit at -1, 17 at -2, 17 at 0.
HOLDN_LOW, HOLDN_HIGH = -2, 1


def hold_note_counts(orig: list[Voice], ours: list[Voice],
                     nframes: int, lag: int | None = None) -> dict:
    """`{original ADSR key: (notes within tolerance, notes)}` -- see
    `hold_note_agreement`, which is the column and carries the reasoning."""
    split = key_split(orig, ours, nframes, lag)
    a = sound_note_runs(orig, nframes)
    b = sound_note_runs(ours, nframes, split.ours if split else None)
    keys = {ka for ka, _ in paired_keys(a, b)}
    if not keys:
        return {}
    lag = lag or 0
    # `lag` is `startup_lag`'s, read with our first note anchored on its
    # PITCH frame; the pairing here is on gate rises (`onset_timing_compare`).
    lag -= pitch_anchor_shift(ours)
    all_o: dict = {}
    all_u: dict = {}
    for vi_, a_, k_, nt_ in _sound_notes(orig, nframes):
        all_o.setdefault(vi_, []).append((vi_, a_, k_, nt_[0]))
    for vi_, a_, k_, nt_ in _sound_notes(ours, nframes):
        all_u.setdefault(vi_, []).append((vi_, a_, k_, nt_[0]))
    on, pair = [], {}
    for vi, notes in all_o.items():
        theirs = all_u.get(vi, [])
        # Equal note counts on a voice: the k-th note is the k-th note. This
        # is exact where it applies and, unlike a nearest-attack search, does
        # not mispair a 12-frame note with its 36-frame neighbour when the
        # two clocks have drifted a few frames apart (Wiz `$0909`, offsets
        # -10..+5 against a startup lag of 6). Refused if any pair sits
        # further than HOLDN_REACH from where `lag` puts it.
        ordinal = (len(notes) == len(theirs) and all(
            abs(u[1] - (o[1] + lag)) <= HOLDN_REACH
            for o, u in zip(notes, theirs)))
        cands = []
        if not ordinal:
            for i, o in enumerate(notes):
                for j, u in enumerate(theirs):
                    if abs(u[1] - (o[1] + lag)) <= HOLDN_REACH:
                        cands.append((abs(u[1] - (o[1] + lag)), i, j))
            cands.sort()
        taken_o, taken_u, got = set(), set(), {}
        if ordinal:
            got = dict(enumerate(range(len(notes))))
        else:
            for _d, i, j in cands:
                if i in taken_o or j in taken_u:
                    continue
                taken_o.add(i)
                taken_u.add(j)
                got[i] = j
        for i, o in enumerate(notes):
            if o[2] in keys:
                if i in got:
                    pair[len(on)] = theirs[got[i]]
                on.append(o)
    per_key: dict = {}
    for i, n in enumerate(on):
        w, t = per_key.get(n[2], (0, 0))
        ok = i in pair and HOLDN_LOW <= pair[i][3] - n[3] <= HOLDN_HIGH
        per_key[n[2]] = (w + ok, t + 1)
    return per_key


def hold_note_agreement(orig: list[Voice], ours: list[Voice],
                        nframes: int, lag: int | None = None) -> dict:
    """The `holdn` column: `hold` read note by note instead of by mode.

    `hold` reduces each instrument to the MODE of its notes' held length and
    calls it matched only if the two modes are equal. On a key with two or
    three near-equal bins a frame of sub-frame jitter picks different winners
    -- Wiz `$0909` is {12: 65, 36: 52, 37: 20, 13: 7} in the original and
    {36: 72, 12: 54, 13: 18} in ours, mode 12 against 36 -- and the instrument
    is scored wrong although every note agrees. This asks the question the
    mode cannot: **of the notes the original plays under an instrument both
    sides sound, how many does ours hold for the same number of frames?**

    Each original note is paired to the nearest attack of ours on the same
    voice within `HOLDN_REACH` frames of where `lag` (`startup_lag`) puts it, one to one (the closest pair claims
    first), whatever ADSR key ours carries -- so a key split by
    `--cut-release` does not break the pairing. The pair agrees when the two
    `held` lengths differ by `HOLDN_LOW..HOLDN_HIGH` frames (one frame
    either side of 0 and of the fetch deficit -1, so like `holdnf` it forgives
    the next-note fetch and is not the column to judge `--no-test-restart`). A note of the
    original with no partner counts as a miss, so a voice we play too sparsely
    cannot read high. The population is `paired_keys`' instruments, the same
    ones `hold` scores, and the count is of NOTES, so a 500-note instrument
    outweighs a 5-note one.

    **Not a replacement.** `hold` stays exactly as it was -- it is an
    acceptance term of `fidelity_better` -- and `holdn` is a reading column
    beside it. It is blind to a SLOT difference only in that it never asks for
    one (a note as long as the room it is given agrees), and, like `hold`,
    `held` stops at the first hole in a note, so a `gap` instrument still
    reads low here.

    Returns `holdn` (None when no instrument is shared) and `holdn_notes`,
    the denominator.
    """
    per_key = hold_note_counts(orig, ours, nframes, lag)
    total = sum(t for _, t in per_key.values())
    if not total:
        return {"holdn": None, "holdn_notes": 0}
    return {"holdn": sum(w for w, _ in per_key.values()) / total,
            "holdn_notes": total}


def hold_census_report(rows: list[dict]) -> str:
    """The hold census over a whole run: what the length misses are made of.

    A queue rather than a measurement, like `census_report`: the report says
    how the corpus scores, this says which instruments are still unexplained
    once timing and population are taken out of the histogram.
    """
    recs = [dict(r, file=row["file"], multiplier=row.get("multiplier", 1),
                 no_test_restart=bool((row.get("options") or {})
                                      .get("no_test_restart")))
            for row in rows for r in row.get("hold_census") or []]
    files = sum(1 for r in rows if r.get("hold_census"))
    out = ["# Hold census", "",
           f"{len(recs)} instrument(s) compared across {files} file(s). Each "
           "is one instrument both sides sound, keyed by its ADSR pair -- the "
           "population the `hold` column scores, classified by *why* its modal "
           "note length differs. `slot` and `sparse` are not length "
           "disagreements at all; `short` and `long` are the remainder.", ""]
    if not recs:
        return "\n".join(out)
    counts = Counter(r["kind"] for r in recs)
    out += ["| kind | n | share |", "|---|---:|---:|"]
    for k in HOLD_KINDS:
        n = counts.get(k, 0)
        out.append(f"| {k} | {n} | {100 * n / len(recs):.1f}% |")
    out.append("")

    by_mult: dict = {}
    for r in recs:
        by_mult.setdefault((r["multiplier"], r["no_test_restart"]),
                           Counter())[r["kind"]] += 1
    out += ["## By packed rate", "",
            "`fetch` is invisible above `-S3` -- siddump samples once a frame "
            "and the deficit is a number of play calls -- so a low count up "
            "there is the trace's resolution, not the converter's.", "",
            "| -S | --no-test-restart | " + " | ".join(HOLD_KINDS) + " |",
            "|---:|---|" + "---:|" * len(HOLD_KINDS)]
    for (m, opt), c in sorted(by_mult.items()):
        out.append(f"| {m} | {'yes' if opt else 'no'} | "
                   + " | ".join(str(c.get(k, 0)) for k in HOLD_KINDS) + " |")
    out.append("")

    rest = [r for r in recs if r["kind"] in ("short", "long")]
    if rest:
        by_eff = Counter(r.get("effect") for r in rest)
        out += ["## The remainder by the record's effect byte", "",
                "| effect | n | files |", "|---|---:|---|"]
        for eff, n in by_eff.most_common():
            fs = sorted({r["file"] for r in rest if r.get("effect") == eff})
            name = "-" if eff is None else f"`${eff:02X}`"
            out.append(f"| {name} | {n} | {', '.join(fs)} |")
        out.append("")
        out += ["## Every unexplained instrument", "",
                "`held` is frames to the first deselected one, `total` every "
                "sounding frame in the slot; where they differ the note has a "
                "hole in it.", "",
                "| file | -S | GT | ADSR | effect | kind | held | total | "
                "slot | notes |", "|---|---:|---:|---|---|---|---|---|---|---:|"]
        for r in sorted(rest, key=lambda r: (r["kind"], -abs(r["delta"]),
                                             r["file"])):
            eff = r.get("effect")
            out.append(
                f"| {r['file']} | {r['multiplier']} | {r.get('gt', '-')} | "
                f"`${r['adsr']:04X}` | {'-' if eff is None else f'${eff:02X}'} "
                f"| {r['kind']} | {r['orig_held']}/{r['our_held']} | "
                f"{r.get('orig_total', '-')}/{r.get('our_total', '-')} | "
                f"{r['orig_slot']}/{r['our_slot']} | "
                f"{r['orig_notes']}/{r['our_notes']} |")
        out.append("")
    return "\n".join(out)


def noise_run_agreement(orig: list[Voice], ours: list[Voice],
                        nframes: int) -> dict:
    """How many instruments sound noise for the same length on both sides.

    Compared per ADSR and only where both sides sound noise at all, so a
    conversion that drops an instrument's noise entirely is *absent* here rather
    than counted as a disagreement -- that is what the one-sided `noise` count
    is for. This answers the narrower question the count cannot: given that we
    sound it, do we sound it for as long?

    **A `-` here has three causes and the row names which.** `noise_runs` drops
    a run touching the window edge, so a side whose ONLY noise is runs the
    window cut contributes no instrument and the column declines. The
    `noise_run_*_edge_runs` / `_edge_frames` keys record what was dropped per
    side; `noise_run_instruments` 0 beside `noise_run_orig_edge_runs` > 0 is
    "the window could not measure it", not "no noise" (see `noise_edge_runs`).
    The third is noise the gate-AND never reads: audible noise under a
    CLOSED gate, recorded per side as `noise_run_*_gate_off_runs` /
    `_gate_off_frames` (see `noise_gate_off_runs`). Kentilla, Proteus and
    Warhawk sound ALL their original noise that way -- a drum burst written
    `$80` one frame after the `$41` attack -- and ours sounds it gated, so
    `noise_run_orig_gate_off_runs` > 0 beside 0 instruments and 0 edge runs
    is "the primary reading cannot see this original's noise".

    **That third cause is now rescued, by a fallback and only there.** Where
    the gate-AND pairs NO key, the column is re-read from `noise_audible_runs`
    (noise AND (gate open OR inside the release the last gate drop latched),
    both sides, same midpoint key and edge rule) and kept if THAT pairs one;
    the row says so with `noise_run_audible_fallback` True, and
    `noise_run_instruments` / `_matched` / `_orig_only` / `_ours_only` then all
    describe the fallback's keys. Pairing the original's audible runs against
    ours' gated ones pairs and agrees on those three files (4/4, 12/12, 11/11
    keys, modal lengths equal). The fallback is NOT the primary reading
    because the same predicate applied to every file moved 35 of 89
    (24 up, 3 down: Kings_of_the_Beach_intro, Sanxion, Star_Paws) -- each
    note's release tail joins both sides' runs, a blast radius far beyond
    the three files that evidence it (A/B at 3b1c66d, refused as a primary
    change, `nrun-score-gate-off-noise`). A rescue may save a file that reads
    nothing and must never disturb one that reads correctly, so a file the
    gate-AND already pairs is read exactly as before.

    **Blind to a loss the MODAL comparison cannot move.** This asks only
    whether the single most common run length agrees, the same reduction
    `noise_runs` returns -- so an instrument that fires many separate SHORT
    runs can lose a large share of them, as long as enough of the survivors
    still land on the same length, and the column never moves. Measured
    live: Zoolook.sid, `-t 180`, three noise-run instruments, all
    orig_modal == our_modal == 1 (`nrun` reads **100%**) while the run
    COUNTS drop 740->704, 1658->1562 and 920->853 -- 199 noise frames lost
    in total, exactly what the one-sided `noise` column reads on the same
    run (3318 -> 3119). Read `nrun` beside `noise`, never alone: `noise` is
    blind to *where* the frames are (a loss spread over one huge run reads
    the same as one spread over a thousand short ones), and `nrun` is blind
    to *how many* runs there were, only to their typical length.

    **It no longer catches `hold`'s known -1 at all (re-taken 2026-10-03,
    at 3b1c66d, after `noise_runs`' gate-AND change).** Over all 89 preset
    songs at `-t 180`, the 31 files reading below 100% pair 68 instruments
    to a `hold` key, and 50 of them carry `hold`'s -1. **0** of them have an
    original modal noise run equal to the original modal held length. A
    gate-AND'd noise run ends where the gate drops, while `sound_runs`
    counts the release, so held minus noise is 2..479 frames on every one of
    them. That leaves the "fills the held note" class empty, and 0 of the
    other 50 read `nrun` -1. Corpus-wide only 4 instruments are equal
    (Bangkok_Knights $2309, I_Ball $2713, Nineteen $2822, Pandora $3481),
    all at length 1 and all reading nrun 1.0
    (`C:/t/re-run-the-hold-delta-split-/split_all.json`).

    **HISTORICAL (v0.5.480, before gate-AND), kept because it is what the
    column used to measure:** `sound_run_agreement` reads -1 on almost
    every file (the `$09` next-note-fetch frame, see its own docstring),
    and that -1 reached THIS column as an exact `nrun` delta of -1 if and
    only if the instrument's noise filled its whole held note --
    `noise_runs`' modal run length equal to `sound_runs`' modal held length
    on the ORIGINAL side. Measured at v0.5.480+ over the corpus files
    `noise_run_agreement` then read below 100% on (32 files, `-t 180`, 138
    instruments pairing an `nrun` key to a `hold` key, 104 of them carrying
    `hold`'s -1): the split was EXACT, not merely common -- (v0.5.480) 28 of 28
    instruments whose original noise run equalled its original
    held length also read `nrun` delta -1, and 0 of the other 76 did. Of
    those 76, 66 are the reason CLAUDE.md gives for a floor
    (63 of them at a one- or two-frame original modal run -- a run cannot
    lose a frame it does not have to spare); the remaining 10 mismatch `nrun`
    anyway, by deltas from -105 to +299, which is the SAME modal-blind-to-
    count mechanism above landing on an instrument that also happens to
    carry a coincidental `hold` -1, not the -1 propagating. `tests/
    test_fidelity.py` pins the file-level blindness and the Dimension text's
    re-taken split, so a future change to `noise_runs`' keying re-runs the
    check rather than silently drifting the figures above.

    **"A run cannot lose a frame it does not have to spare" is structural,
    not just common.** At a modal run length of 1, a run shortened by one
    frame is 0 frames long -- which `noise_runs` never records as a run at
    all (its window-edge rule aside, a zero-length stretch never opens a
    run in the first place), so it drops out of the Counter instead of
    appearing as a shorter modal candidate, and the mode cannot move down
    to register the loss. Re-measured at HEAD 50a6178 (v0.5.483, `-t 180`,
    after `noise_runs`' gate-AND change): 10 of 12 `nrun`-carrying
    instruments across 5 corpus files (Zoolook, Commando, Sanxion, Monty on
    the Run, One Man and his Droid) sit at a modal noise run of <=2 frames
    on BOTH sides -- see `C:/t/nrun-blind-to-tick-length-no/probe_nrun.py`
    and `per_instrument_nrun.json` for the per-instrument trace.

    **`noise_runs` reads $D404's NOISE bit AND GATE bit together, not NOISE alone -- see its
    own docstring.** Without the gate AND, a waveform SELECT that stays
    latched on noise across many notes (Confuzion's lead) reads as one run
    spanning nearly the whole window, dropped entirely by the window-edge
    rule: measured at v0.5.482 (HEAD 760f401) on Confuzion.sid, -t 180,
    gate-blind `noise_runs` returns EMPTY for the original (one continuous
    8998-frame run touching both edges) and this function pairs zero keys,
    declining the file (`noise_run_instruments` == 0). Gate-AND'd, the same
    trace resolves into 486 per-note runs (7542 frames total) against ours'
    485 (7533 frames), pairs 2 of 2 shared instruments and reads
    `noise_run_agreement` == 1.0 -- a 9-frame difference where the
    gate-blind reduction found nothing comparable at all.

    **A gated-player original's run length includes the frames its outer gate
    skips.** When the outer gate skips the player's next call, the skipped
    frame stays inside the run, so a gated-noise run under an outer gate
    cannot be shorter than the skipped frame allows. Dated evidence, measured
    at 3b1c66d and not re-measured here: on Rasputin, 158 of the original's 601
    gated-noise runs are 2 frames long only because the outer gate skips the
    next frame (siddump -z cycles == 43).
    """
    a, b = noise_runs(orig, nframes), noise_runs(ours, nframes)
    shared = paired_keys(a, b)
    # The fallback (`noise_audible_runs`): only where the gate-AND paired no
    # key at all, and kept only if it pairs one.
    audible = False
    if not shared:
        a2, b2 = noise_audible_runs(orig, nframes), noise_audible_runs(ours, nframes)
        shared2 = paired_keys(a2, b2)
        if shared2:
            a, b, shared, audible = a2, b2, shared2, True
    matched = sum(1 for ka, kb in shared
                  if a[ka].most_common(1)[0][0] == b[kb].most_common(1)[0][0])
    # What the window cut, per side, so a row reading `-` here can say WHY:
    # 0 instruments with edge runs on the original side is a file whose noise
    # the window could not measure, not a file without noise.
    ea, eb = noise_edge_runs(orig, nframes), noise_edge_runs(ours, nframes)
    # ...and what the gate-AND could not see at all: audible noise under a
    # closed gate (the third cause, see `noise_gate_off_runs`).
    ga, gb = noise_gate_off_runs(orig, nframes), noise_gate_off_runs(ours, nframes)
    return {
        "noise_run_instruments": len(shared),
        "noise_run_matched": matched,
        "noise_run_agreement": (matched / len(shared)) if shared else None,
        "noise_run_audible_fallback": audible,
        "noise_run_orig_only": len(set(a) - set(b)),
        "noise_run_ours_only": len(set(b) - set(a)),
        "noise_run_orig_edge_runs": ea["runs"],
        "noise_run_orig_edge_frames": ea["frames"],
        "noise_run_ours_edge_runs": eb["runs"],
        "noise_run_ours_edge_frames": eb["frames"],
        "noise_run_orig_gate_off_runs": ga["runs"],
        "noise_run_orig_gate_off_frames": ga["frames"],
        "noise_run_ours_gate_off_runs": gb["runs"],
        "noise_run_ours_gate_off_frames": gb["frames"],
    }


def _changes(timeline: list[int]) -> int:
    """How many times a register's value moved across a per-frame timeline.

    Counted from the expanded timeline rather than from the event list so it
    means the same thing on both sides: siddump prints a register on the frame
    it is *written*, and a player that rewrites the same value every frame
    would otherwise be scored as sweeping it.
    """
    return sum(1 for i in range(1, len(timeline)) if timeline[i] != timeline[i - 1])


def _span(timeline: list[int]) -> int:
    """The width of the band a nonzero register covers -- max less min.

    The companion a count needs whenever the change under test is to a step
    *size*. `_changes` reads the same sweep taken in twice as many half-sized
    steps as twice the movement, which is exactly what a Goattracker pulse
    program does to a player's staircase: a signed-byte speed cannot move
    224 in one call, so it moves 127 twice, and the count doubles while the
    sound is the same. The band does not move under that substitution.

    **Zero is excluded, and the column is unusable without that.** Goattracker
    writes `$D402/$D403` on every frame of every voice from the first call
    (`gplay.c:945`) where the player writes them at its first note, so our
    timeline opens on a run of `$000` and the original's opens on a real width.
    Left in, that leading zero is a spurious `$000`-to-first-width jump on all
    three voices of every file, and it read as us covering 3.96x the band on
    Commando while our sweep in fact covers slightly *less*. A width of `$000`
    is 0% duty -- silence, not a timbre -- so nothing audible is lost by
    dropping it, and the rule is the same on both sides.
    """
    live = [v for v in timeline if v]
    return (max(live) - min(live)) if live else 0


# A duty cycle quantised for the phase count below. `instrmap.PULSE_BUCKET`
# is the same 0x100 and for the same reason: the register is 12 bits and the
# ear does not hear the bottom eight of them as a separate timbre, so counting
# raw values would report two notes a handful of units apart as two phases.
PULSE_PHASE_BUCKET = 0x100


def _onset_phases(v: Voice, timeline: list, nframes: int) -> set:
    """The distinct duty cycles this voice's notes START on.

    `pspan` says how WIDE a band the sweep covers and cannot say WHERE in it a
    note opens, so two sweeps of identical width entered from different points
    score the same. That is exactly the deficit `_pulse_tri_program` documents:
    the player's accumulator free-runs and is never reseeded, so its notes open
    all over the band, while a Goattracker pulse program reloads with the
    instrument and opens every note on the record's own width. On
    5_Title_Tunes' instrument 5 the original opens on five buckets and ours on
    one, with the per-note TRAVEL already correct (0.83x, from instrmap's own
    table) -- a phase error rather than a rate or depth error, and no column
    could see it.

    Read one frame AFTER the attack, matching `instrmap`'s "at onset", because
    the note's own instrument load writes the width on the attack frame itself
    and the frame after it is the first the program actually governs.

    **No startup-lag correction, for `onset`'s reason**: each side is read at
    its OWN attack frames, so the packed player's 3-8 frame latency cancels
    rather than needing to be subtracted. Passing a lag in here would
    manufacture the error this is built to detect.
    """
    out = set()
    for f in v.attack_frames:
        g = f + 1
        if 0 <= g < nframes:
            out.add(timeline[g] // PULSE_PHASE_BUCKET)
    return out


def pulse_compare(orig: list[Voice], ours: list[Voice], nframes: int) -> dict:
    """How often each side moves the duty cycle, and how far it travels.

    Not an agreement percentage, and deliberately. Two players sweeping the
    same duty cycle at the same rate from different starting phases share
    almost no frame values, so a per-frame equality score would read as near
    zero for a conversion that sounds right; and the defect this exists to
    watch is not a wrong width but a **frozen** one. H2G wrote one pulse-table
    entry per instrument and stopped, which is right for the 328 corpus
    records whose sweep rate is zero and wrong for the 414 that sweep
    (v0.5.73). A one-sided movement count is what shows that, in the same
    ours/original form as `noise`.

    Calibration from v0.5.73's throwaway script, 37 files at 20 s with the
    filter off on both sides: the originals move the pulse width 60056 times,
    ours moved it 757 (1%) before that change and 35892 (60%) after. The
    report runs 10 s at the current `always` block, so the digits differ from
    those and the shape should not.
    """
    o_ch = u_ch = 0
    o_sp = u_sp = 0
    o_phases = u_phases = 0
    per_voice = []
    for a, b in zip(orig, ours):
        ta = register_timeline(a.pulse_events, nframes)
        tb = register_timeline(b.pulse_events, nframes)
        vo, vu = _changes(ta), _changes(tb)
        vo_sp, vu_sp = _span(ta), _span(tb)
        # Per voice as well as summed, so a row can name WHICH voice's sweep
        # is narrow. The file-level ratio alone said 0.47x on 5_Title_Tunes
        # and could not say that instrument 5 is the one at fault -- the same
        # gap `gate_census_by_voice` closed for the gate.
        o_ph, u_ph = (_onset_phases(a, ta, nframes),
                      _onset_phases(b, tb, nframes))
        per_voice.append({"orig_pulse_changes": vo, "our_pulse_changes": vu,
                          "orig_pulse_span": vo_sp, "our_pulse_span": vu_sp,
                          "pulse_span": (vu_sp / vo_sp) if vo_sp else None,
                          "orig_pulse_phases": len(o_ph),
                          "our_pulse_phases": len(u_ph)})
        o_ch += vo
        u_ch += vu
        o_sp += vo_sp
        u_sp += vu_sp
        # THE POPULATION IS THE VOICES WHOSE ORIGINAL ACTUALLY VARIES, which
        # is the rule "a discriminator is only meaningful on the population
        # the behaviour occurs in". A voice whose original opens every note on
        # one width has no phase to reproduce and ours reproduces it exactly,
        # so counting it would score a perfect 1/1 and dilute the files that
        # do sweep -- 4 of 5_Title_Tunes' 7 instruments are that case.
        if len(o_ph) > 1:
            o_phases += len(o_ph)
            u_phases += len(u_ph)
    return {
        "orig_pulse_changes": o_ch,
        "our_pulse_changes": u_ch,
        "orig_pulse_span": o_sp,
        "our_pulse_span": u_sp,
        "pulse_span": (u_sp / o_sp) if o_sp else None,
        "orig_pulse_phases": o_phases,
        "our_pulse_phases": u_phases,
        "pulse_phase": (u_phases / o_phases) if o_phases else None,
        "pulse_voices": per_voice,
        **pulse_offset_compare(orig, ours, nframes),
    }


# How many frames after a note's opening `pulse_offset` follows the duty cycle.
# Long enough for a Hubbard sweep (a handful of units a frame) to have gone
# somewhere an ear can tell from a standing width, short enough that most notes
# are still sounding: a note shorter than the window contributes the offsets it
# has, so a long window costs population only at its far end.
PULSE_OFFSET_FRAMES = 16


def _signed12(d: int) -> int:
    """A difference of two 12-bit duty cycles, wrapped to -0x800..0x7FF."""
    return ((d + 0x800) & 0xFFF) - 0x800


def pulse_offset_profiles(voices: list[Voice], nframes: int) -> tuple[dict, dict]:
    """How far the duty cycle has travelled from where a note opened it, per
    frame offset from the attack, keyed by the instrument playing the note.

    **What is aligned, and what is deliberately not scored.** `pulse_compare`
    declines a per-frame equality because two players sweeping the same band
    at the same rate from different phases share almost no frame values. This
    answers that objection twice. Each note is read from its OWN attack, so the
    packed player's startup latency cancels (`onset_shapes`' reason) and no lag
    is needed; and the width is taken as the DISPLACEMENT from the width the
    note opened on -- one frame after the attack, `_onset_phases`' reading --
    so a sweep entered at a different point of the band reads the same.
    *Where* a note opens is `pphase`'s question and is not asked here.

    **Unsigned, and on purpose.** An accumulator that free-runs and bounces
    between limits sends two notes of one instrument up and down from the same
    opening width depending on where the global sweep happens to be; a signed
    displacement would score that phase. The size of the move at offset k is
    the rate, and the rate is what a conversion can get right or wrong. The
    cost is that a sweep which runs the wrong DIRECTION at the right rate reads
    as correct, which `pspan` and `pphase` do not catch either.

    Keyed by the ADSR pair latched on the opening frame (`onset_shapes`). Read
    per note from `attack + 1` to the frame before the voice's next attack
    (named or not), at most `PULSE_OFFSET_FRAMES`.

    Returns `(profiles, declined)`. `profiles` is
    `{adsr: {offset: [displacement, ...]}}`. `declined` counts what was left out:
    `unset` (a note whose opening width is $000: nothing has written the
    register yet, `_span`'s rule), `short` (no offset fits before the next
    attack) and `cut` (opening frame past the window).
    """
    out: dict = {}
    declined = {"unset": 0, "short": 0, "cut": 0}
    for v in voices:
        tp = register_timeline(v.pulse_events, nframes)
        adsr = register_timeline(v.adsr_events, nframes)
        marks = sorted(set(v.attack_frames) | set(v.unnamed_attack_frames))
        for a in v.attack_frames:
            g = a + 1
            if a < 0 or g >= nframes:
                declined["cut"] += 1
                continue
            i = bisect.bisect_right(marks, a)
            nxt = marks[i] if i < len(marks) else nframes
            n = min(PULSE_OFFSET_FRAMES, nxt - g - 1, nframes - g - 1)
            if n < 1:
                declined["short"] += 1
                continue
            w0 = tp[g]
            if not w0:
                declined["unset"] += 1
                continue
            prof = out.setdefault(adsr[g], {})
            for k in range(1, n + 1):
                prof.setdefault(k, []).append(abs(_signed12(tp[g + k] - w0)))
    return out, declined


def _pulse_offset_credit(mo: int, mu: int) -> float:
    """One (instrument, offset) cell: `(min + B) / (max + B)`."""
    return ((min(mo, mu) + PULSE_PHASE_BUCKET)
            / (max(mo, mu) + PULSE_PHASE_BUCKET))


def pulse_offset_compare(orig: list[Voice], ours: list[Voice],
                         nframes: int) -> dict:
    """Pulse-width travel at each offset from the attack, instrument by
    instrument: do our notes sweep the duty cycle like the original's?

    Per paired instrument (`paired_keys`) and per offset both sides have notes
    at, the median displacement from the opening width on each side, scored
    `(min + B) / (max + B)` with `B = PULSE_PHASE_BUCKET` -- a ratio, so a
    sweep half as fast reads half whatever its rate, and with one audible
    bucket of slack so that two widths under a bucket apart (which the ear does
    not separate) agree. The column is the mean over every (instrument, offset)
    cell compared.

    **The population is the instruments with a sweep to reproduce.** An
    instrument both sides hold on one width through the window has nothing to
    score and would read a free 1.00 (`pulse_compare`'s `pphase` rule); one
    side moving and the other not IS the defect and stays in. What was left out
    is recorded per side, so a `-` or a high score says why:
    `pulse_offset_{orig,our}_static` (paired instruments that side holds
    still), `_unpaired` (instruments the other side lacks -- `melody` and
    `onset` report those), `_unset` and `_short` (notes, see
    `pulse_offset_profiles`). `pulse_offset_instruments` and
    `pulse_offset_cells` are the numerator's population.

    Ignores where the note opens, which direction the width moves, and the
    voice (a profile pools every voice that plays the instrument).
    """
    a, ad = pulse_offset_profiles(orig, nframes)
    b, bd = pulse_offset_profiles(ours, nframes)
    pairs = paired_keys(a, b)
    paired_a = {ka for ka, _ in pairs}
    paired_b = {kb for _, kb in pairs}
    credit = 0.0
    cells = used = o_static = u_static = 0
    for ka, kb in pairs:
        pa, pb = a[ka], b[kb]
        moves_o = any(x for xs in pa.values() for x in xs)
        moves_u = any(x for xs in pb.values() for x in xs)
        o_static += not moves_o
        u_static += not moves_u
        if not (moves_o or moves_u):
            continue
        shared = sorted(set(pa) & set(pb))
        if not shared:
            continue
        used += 1
        for k in shared:
            mo, mu = _median_or_zero(pa[k]), _median_or_zero(pb[k])
            credit += _pulse_offset_credit(mo, mu)
            cells += 1
    return {
        "pulse_offset": (credit / cells) if cells else None,
        "pulse_offset_instruments": used,
        "pulse_offset_cells": cells,
        "pulse_offset_orig_static": o_static,
        "pulse_offset_our_static": u_static,
        "pulse_offset_orig_unpaired": len(set(a) - paired_a),
        "pulse_offset_our_unpaired": len(set(b) - paired_b),
        "pulse_offset_orig_unset": ad["unset"],
        "pulse_offset_our_unset": bd["unset"],
        "pulse_offset_orig_short": ad["short"] + ad["cut"],
        "pulse_offset_our_short": bd["short"] + bd["cut"],
    }


# $D417's low nibble routes voices into the filter: bits 0-2 are voices 1-3
# and bit 3 is the external input, which no SID file has. The high nibble is
# resonance, which siddump prints in the same byte and never separates.
FILTER_ROUTE = 0x07


def _filter_side(f: FilterState, nframes: int) -> dict:
    cut = register_timeline(f.cutoff_events, nframes)
    ctrl = register_timeline(f.ctrl_events, nframes)
    band = register_timeline(f.passband_events, nframes)
    # "Filtering" needs both halves: a voice routed into the filter with no
    # passband selected is not filtered, it is inaudible ($D418 bits 4-6 pick
    # which of the three outputs reaches the mixer, and Off picks none).
    circuit = sum(1 for r, p in zip(ctrl, band) if (r & FILTER_ROUTE) and p)
    return {
        "filtered_frames": circuit,
        "cutoff_changes": _changes(cut),
        # Total distance the cutoff actually travels, and the width of the
        # band it covers. Both are needed: a sweep taken in twice as many
        # steps doubles the travel without going anywhere new, and one taken
        # in two steps over the whole register covers the range without
        # sounding like a sweep.
        "cutoff_travel": sum(abs(cut[i] - cut[i - 1]) for i in range(1, len(cut))),
        "cutoff_range": (max(cut) - min(cut)) if cut else 0,
    }


def _filter_band_timeline(f: FilterState, nframes: int) -> list[int]:
    """Per frame: the $D418 passband (bits 4-6, as 1..7) while a voice is
    routed into the filter, else 0 -- the frames `filtered_frames` counts,
    each tagged with WHICH output reaches the mixer."""
    ctrl = register_timeline(f.ctrl_events, nframes)
    band = register_timeline(f.passband_events, nframes)
    return [p if (r & FILTER_ROUTE) and p else 0 for r, p in zip(ctrl, band)]


def passband_agreement(orig: FilterState, ours: FilterState, nframes: int,
                       lag: int = 0) -> dict:
    """Frames both sides filter UNDER THE SAME PASSBAND, lag-aligned.

    `filtered_frames` counts a frame as filtered under any passband, so a
    conversion that filters on exactly the original's frames through the
    wrong output (bandpass where the original runs lowpass) scores 1.00x
    there. This is the share of the frames EITHER side filters on which both
    do and select the same passband: `agree / union`. It falls for a filter
    we miss, one we invent, and one we run through the wrong output alike.

    Aligned by the row's own `startup_lag`, exactly as `wave` is. Ignores:
    the cutoff, resonance and which voices are routed (only that some voice
    is), and the volume nibble; a combined passband (two of bits 4-6) is one
    value and equal only to itself. `None` when neither side ever filters.
    """
    ao, au = _aligned(_filter_band_timeline(orig, nframes),
                      _filter_band_timeline(ours, nframes), lag)
    agree = sum(1 for x, y in zip(ao, au) if x and x == y)
    union = sum(1 for x, y in zip(ao, au) if x or y)
    return {"passband_agree_frames": agree,
            "passband_union_frames": union,
            "passband_agree": (agree / union) if union else None}


# The per-frame cutoff comparison below, in siddump's cutoff units
# (`$D415 << 5 | $D416 << 8`: 0x0100 is one step of the high register, 0x2000
# an eighth of the 16-bit range). A difference up to SLACK is no error -- two
# steps of the high byte, 0.8% of the range, which the ear does not separate
# (ACE_II's whole sweep sits one step under the original's and sounds the same).
# Past it the credit falls linearly and is spent at SLACK + SPAN.
CUTOFF_FRAME_SLACK = 0x0200
CUTOFF_FRAME_SPAN = 0x2000
CUTOFF_FRAME_MODULUS = 0x10000


def _cutoff_credit(x: int, y: int) -> float:
    d = abs(x - y)
    d = min(d, CUTOFF_FRAME_MODULUS - d)        # circular, see the docstring
    return 1.0 - min(1.0, max(0, d - CUTOFF_FRAME_SLACK) / CUTOFF_FRAME_SPAN)


def cutoff_frame_compare(orig: FilterState, ours: FilterState, nframes: int,
                         lag: int = 0) -> dict:
    """The cutoff value itself, frame for frame on the original's filtered
    frames, lag-aligned.

    `cutoff_sweep` is a ratio of TRAVEL: a conversion that sweeps as far as the
    original but through a different band, or at a different moment, reads 1.00x
    there, and `passband_agree` only says that some output is selected. This is
    the value: for every frame on which both sides route a voice through the
    filter with a passband selected (`_filter_band_timeline`, the frames
    `filtered_frames` counts), a credit of 1 for a cutoff within
    `CUTOFF_FRAME_SLACK` of the original's, falling linearly to 0 at
    `CUTOFF_FRAME_SPAN` further, averaged. **Not a ratio**: the first version
    scored `(min + S) / (max + S)` and read ACE_II 0.965 for a sweep that is
    the original's exactly, one high-register step low, because a ratio charges
    the same step far more at the bottom of the register than at the top.

    Aligned by the row's `startup_lag`, as `passband_agree` is -- which makes
    it sensitive to a sweep entered at a different phase, and that is intended
    here: a filter sweep is one global cell, not a per-note event, so there is
    no attack to align it on. It reads `-` on a `--vice` row (no lag) and where
    no frame is filtered by both sides. A wrap through zero (the register is 16
    bits and a sweep passes `$FF00` to `$0000`) is read CIRCULARLY: a side that
    wraps one frame after the other would otherwise lose a full frame's credit
    at every wrap -- 31 of the 34 frames of credit ACE_II lost at `-t 60`,
    with the sweep otherwise exact. **The price is a blind spot**: a standing cutoff
    at the top of the register against one at the bottom reads as close.

    **Population: the frames the ORIGINAL filters.** On each the credit is the
    one above if ours filters too, and 0 if it does not -- a filter we dropped
    is the largest cutoff error there is, and the literal population (frames
    BOTH filter) declines it: a conversion built with `filters` off reads `-`
    there, not low, which measured as exactly the failure this column cannot be
    allowed to hide. Frames only OURS filters are declined (an invented filter
    is `filt`'s and `band`'s to report; scoring it here would let one defect
    move three columns) and counted. Per side:
    `cutoff_frame_orig_only` frames scored 0 because ours does not filter,
    `cutoff_frame_our_only` frames declined, `cutoff_frame_frames` the frames
    both filter -- the credit above is averaged over `frames + orig_only`.
    `None` where the original never filters.
    """
    ao, au = _aligned(_filter_band_timeline(orig, nframes),
                      _filter_band_timeline(ours, nframes), lag)
    co, cu = _aligned(register_timeline(orig.cutoff_events, nframes),
                      register_timeline(ours.cutoff_events, nframes), lag)
    credit = 0.0
    both = o_only = u_only = 0
    for fo, fu, x, y in zip(ao, au, co, cu):
        if fo and fu:
            both += 1
            credit += _cutoff_credit(x, y)
        elif fo:
            o_only += 1
        elif fu:
            u_only += 1
    denom = both + o_only
    return {"cutoff_frame": (credit / denom) if denom else None,
            "cutoff_frame_frames": both,
            "cutoff_frame_orig_only": o_only,
            "cutoff_frame_our_only": u_only}


# $D418 bits 4-6 as (value >> 4) & 7: 2 is band-pass alone.
PASSBAND_BP = _PASSBAND["Bnd"]


def _bp_note_offsets(trace, nframes: int) -> list[int]:
    """Frames since the last attack, for every pure band-pass filtered frame.

    The attack counted is the latest one (named or not) on a voice routed
    into the filter on that frame ($D417 bits 0-2). A BP frame with no such
    attack yet is skipped: it has no note to be relative to.
    """
    f = trace.filter
    ctrl = register_timeline(f.ctrl_events, nframes)
    band = register_timeline(f.passband_events, nframes)
    atk = [sorted(v.attack_frames + v.unnamed_attack_frames) for v in trace]
    out: list[int] = []
    for fr, (r, b) in enumerate(zip(ctrl, band)):
        if b != PASSBAND_BP:
            continue
        last = -1
        for vi, frames in enumerate(atk):
            if not (r >> vi) & 1:
                continue
            i = bisect.bisect_right(frames, fr)
            if i:
                last = max(last, frames[i - 1])
        if last >= 0:
            out.append(fr - last)
    return out


def passband_note_relative(orig, ours, nframes: int) -> dict:
    """Band-pass frames compared by their distance from the voice's last attack.

    `passband_agree` aligns on one global startup lag, so a drum blip that
    sits at the right place inside its note is charged for every note whose
    onset is off (Pandora: 8 of 364 hits at offset 0 against the original,
    while the BP-minus-attack histograms match bin for bin). Counting the BP
    frames from each side's OWN last attack needs no alignment at all.

    Score: `sum(min) / sum(max)` of the two offset histograms, i.e. the
    multiset Jaccard -- it falls for a missing blip, an invented one and one
    at the wrong distance from its note alike. Ignores: which note, cutoff,
    resonance, every passband other than band-pass alone (L+B is not a BP
    blip), and a BP frame before any attack. `None` when neither side has
    one. Read over frames 0..nframes-1 on both sides.
    """
    ho = Counter(_bp_note_offsets(orig, nframes))
    hu = Counter(_bp_note_offsets(ours, nframes))
    keys = set(ho) | set(hu)
    inter = sum(min(ho[k], hu[k]) for k in keys)
    union = sum(max(ho[k], hu[k]) for k in keys)
    return {"passband_note_orig_frames": sum(ho.values()),
            "passband_note_our_frames": sum(hu.values()),
            "passband_note_agree_frames": inter,
            "passband_note": (inter / union) if union else None}


def filter_compare(orig: FilterState, ours: FilterState, nframes: int,
                   lag: int | None = None) -> dict:
    """The global filter: whether we filter where the original does, and how far.

    Two questions, and a count answers only the first:

    * *Do we filter where the original filters?* One-sided, like `noise`:
      frames on which a voice is routed through the filter and a passband is
      selected, ours over the original's. A nonzero ours against a zero
      original is a filter the conversion invented -- the failure v0.5.72's
      first attempt shipped, where Powerplay Hockey gained 497 cutoff writes
      against an original that writes the cutoff once.
    * *Does the cutoff move like the original's?* Deep_Strike went 481 -> 1515
      and that is an overshoot, not an absence; no count tells the two apart
      from a side that simply does more. `sweep` is our cutoff travel over the
      original's -- the summed frame-to-frame movement -- so a sweep sampled
      more finely than the original's scores near 1.0 where its write count
      would read as three times too much, and a sweep that runs further than
      the player's own counter allows scores high whatever its write count.
      Goattracker's filter table steps for a fixed tick count where the
      player's sweep is bounded by its own counter, which is the shape of
      overshoot to expect.

    Volume ($D418's low nibble) is not compared here; `volume_compare` reads it.
    (Retracted: "it is a master level, one write per file in nearly every
    original, and nothing the converter emits can move it". 20 of 95 originals
    leave the nibble off $F, Mega_Apocalypse and Pygmies_Revenge at $8 for the
    whole window; and GoatTracker CAN set it -- CMD_SETMASTERVOL 13, `DXY`,
    gcommon.h:17 -- it is only that the converter emits none today.)
    """
    o = _filter_side(orig, nframes)
    u = _filter_side(ours, nframes)
    out = {f"orig_{k}": v for k, v in o.items()}
    out.update({f"our_{k}": v for k, v in u.items()})
    out["cutoff_sweep"] = (u["cutoff_travel"] / o["cutoff_travel"]
                           if o["cutoff_travel"] else None)
    if lag is not None:
        out.update(passband_agreement(orig, ours, nframes, lag))
        out.update(cutoff_frame_compare(orig, ours, nframes, lag))
    return out


CTRL_SYNC = 0x02
CTRL_RING = 0x04
CTRL_BITS = CTRL_SYNC | CTRL_RING | WF_TEST     # $D404 bits 1-3


def _ours_firstwave_frame(t: list[int], f: int) -> bool:
    """Our `$09` firstwave frame: no waveform selected, test and gate set.

    The frame the converter spends opening every note (FIRSTWAVE_TESTBIT) --
    by construction, so it is not a test bit the player chose. Timeline-only
    on purpose, so the siddump and --vice paths share it.
    """
    return (not t[f] & 0xF0) and bool(t[f] & WF_TEST) and bool(t[f] & GATE_BIT)


def _ours_silent_init_frame(t: list[int], attacks: set[int], f: int) -> bool:
    """The gate-CLEAR spelling of our `$09` frame (`testbit_firstwave`'s
    `$08`-`$0E`), forgiven only as our own init frame and only while silent:
    no waveform selected with the test bit set, our attack on the very next
    frame, and written on this frame -- the same byte on the frame before is
    a held silence (a rest's test bit), which is charged as before."""
    return (not t[f] & GATE_BIT and _is_firstwave_frame(t, attacks, f)
            and (f == 0 or t[f - 1] != t[f]))


def _ctrl_stats(pairs: list[tuple[list[int], list[int]]], lag: int,
                attacks: list[set[int]] | None = None) -> dict:
    """`ctrl_bits_compare`'s arithmetic on per-voice (orig, ours) $D404
    timelines, unaligned. Ours has its firstwave frames' test bit cleared
    first, so the `$09` that opens each note is charged to neither the test
    count nor `ctrl`.

    `attacks` is our voices' attack frames. With them the gate-CLEAR form of
    the same frame is uncharged too (`_ours_silent_init_frame`), except where
    the original sets the bit on the aligned frame itself. A test bit
    anywhere else with the gate clear -- a silenced rest, a drum's tail -- is
    charged as before. The `--vice` path passes none and forgives `$09`
    alone."""
    o = {"sync": 0, "ring": 0, "test": 0}
    u = {"sync": 0, "ring": 0, "test": 0}
    fw = agree = total = 0
    for vi, (ta, tb) in enumerate(pairs):
        tb = list(tb)
        att = attacks[vi] if attacks else set()
        for f in range(len(tb)):
            # The gate-clear spelling is ours only where the original does
            # not set the bit on that frame itself: where it does (a release
            # that sets test, a drum's own `$08`) the two agree.
            if (_ours_firstwave_frame(tb, f)
                    or (_ours_silent_init_frame(tb, att, f)
                        and not (0 <= f - lag < len(ta)
                                 and ta[f - lag] & WF_TEST))):
                tb[f] &= ~WF_TEST
                fw += 1
        for side, t in ((o, ta), (u, tb)):
            for x in t:
                side["sync"] += bool(x & CTRL_SYNC)
                side["ring"] += bool(x & CTRL_RING)
                side["test"] += bool(x & WF_TEST)
        for x, y in zip(*_aligned(ta, tb, lag)):
            if (x | y) & CTRL_BITS:
                total += 3
                agree += 3 - bin((x ^ y) & CTRL_BITS).count("1")
    out: dict = {f"{side}_{k}_frames": v[k]
                 for side, v in (("orig", o), ("our", u)) for k in v}
    out["our_test_firstwave_frames"] = fw
    for k in ("sync", "ring"):
        out[k] = (u[k] / o[k]) if o[k] else None
    out["ctrl"] = (agree / total) if total else None
    out["ctrl_frames"] = total // 3
    return out


def ctrl_bits_compare(orig: list[Voice], ours: list[Voice], nframes: int,
                      lag: int = 0) -> dict:
    """$D404's bits 1-3 -- sync, ring-mod, test -- which `wave` masks away
    (`& $F0`), so a lost ring modulation or sync read 100% there.

    `sync` and `ring` are one-sided frame counts, ours over the original's
    (summed over voices, unaligned like `noise`), `None` when the ORIGINAL has
    none: a ratio against nothing is not a score, and 1.0 there would read a
    file that never uses the bit as a file that keeps it. Below 1.0 is a bit
    we lost; above it, one we invented. `ctrl` is the bitwise agreement of
    bits 1-3 over the lag-aligned frames on which either side sets one,
    three bits a frame.

    The `$09` firstwave frame opening each of our notes
    (`_ours_firstwave_frame`), or its gate-clear spelling on the frame before
    our attack, carries the test bit by construction and is not charged;
    `our_test_firstwave_frames` counts them. A test bit the ORIGINAL
    sets is always charged. Caveat: under `no_test_restart` our firstwave is
    `$FF`-shaped (a waveform plus every control bit) and IS charged, ring and
    sync included -- that is the converter writing bits the player did not.
    """
    return _ctrl_stats(
        [(register_timeline(a.wf_events, nframes),
          register_timeline(b.wf_events, nframes))
         for a, b in zip(orig, ours)], lag,
        [set(b.attack_frames) for b in ours])


def _volume_stats(ta: list[int], tb: list[int]) -> dict:
    """`volume_compare`'s arithmetic on two already-aligned nibble timelines.

    Split out so the siddump path (sparse events, lag-aligned) and the --vice
    path (one representative value a frame) cannot disagree about it.
    """
    n = min(len(ta), len(tb))
    ta, tb = ta[:n], tb[:n]
    if not n:
        return {"vol": None, "vol_ratio": None, "orig_volume_values": [],
                "our_volume_values": [], "vol_informative": False}
    ov, uv = sorted(set(ta)), sorted(set(tb))
    mode_o = Counter(ta).most_common(1)[0][0]
    mode_u = Counter(tb).most_common(1)[0][0]
    agree = sum(1 for x, y in zip(ta, tb) if x == y)
    return {"vol": agree / n,
            "vol_ratio": (mode_u / mode_o) if mode_o else None,
            "orig_volume_values": ov,
            "our_volume_values": uv,
            "vol_informative": any(v != 0xF for v in ov + uv) or ov != uv}


def volume_compare(orig: FilterState, ours: FilterState, nframes: int,
                   lag: int = 0) -> dict:
    """The master-volume nibble ($D418 & $F), frame against frame, lag-aligned.

    `vol` is the share of aligned frames on which the two nibbles are equal --
    ALL aligned frames: a FilterState carries no voice state, so "frames
    either side sounds" is not available here, and a nibble is a level, not a
    note. A one-frame init blip (Chain_Reaction, Confuzion, Master_of_Magic,
    Thing_on_a_Spring, Zoolook open on a frame of `$0`) costs one frame.
    `vol_ratio` is the modal nibble ours over the original's, linear, so it is
    comparable to `loud_ratio` (a constant $8 against $F predicts 15/8).

    `vol_informative` is the population flag: True when either side is ever
    off $F or the two differ. Everything else reads 1.0 by construction and
    says nothing -- count the flag, not the mean.

    **End-of-frame blindness**: siddump keeps the register's state at the end
    of the play call. A digi engine that drives $D418 many times inside the
    frame (After_8, Rikky read `$0` for all 3000 frames) shows its last write,
    not a level; `vol` there measures the sample engine, not the master volume.
    """
    if not nframes:
        return _volume_stats([], [])
    ta, tb = _aligned(
        [v & 0xF for v in register_timeline(orig.volume_events, nframes)],
        [v & 0xF for v in register_timeline(ours.volume_events, nframes)], lag)
    return _volume_stats(ta, tb)


FILTER_RES_SHIFT = 4        # $D417's high nibble is the resonance


def _filter_ctrl_stats(ro: list[int], rb: list[int],
                       po: list[int], pb: list[int]) -> dict:
    """`filter_ctrl_compare`'s arithmetic on four already-aligned timelines:
    each side's whole $D417 byte and its $D418 passband (bits 4-6 as 0..7).

    Shared by the siddump path (sparse events, lag-aligned) and the --vice
    path (one representative value a frame), as `_volume_stats` is.
    """
    res_agree = route_agree = route_union = frames = 0
    for r, b, p, q in zip(ro, rb, po, pb):
        # The predicate `_filter_side` counts `filtered_frames` with: a voice
        # routed AND a passband selected, either side.
        if not (((r & FILTER_ROUTE) and p) or ((b & FILTER_ROUTE) and q)):
            continue
        frames += 1
        res_agree += (r >> FILTER_RES_SHIFT) == (b >> FILTER_RES_SHIFT)
        route_agree += bin(r & b & FILTER_ROUTE).count("1")
        route_union += bin((r | b) & FILTER_ROUTE).count("1")
    return {"res": (res_agree / frames) if frames else None,
            "route": (route_agree / route_union) if route_union else None,
            "filter_ctrl_frames": frames}


def filter_ctrl_compare(orig: FilterState, ours: FilterState, nframes: int,
                        lag: int = 0) -> dict:
    """Resonance ($D417 high nibble) and per-voice routing (bits 0-2), the two
    things `band` (`passband_agree`) ignores.

    Both are read over the lag-aligned frames on which EITHER side filters --
    the `filtered_frames` predicate (`_filter_side`): a voice routed into the
    filter AND a passband selected. A frame on which neither side filters
    holds a resonance nobody hears and is not counted, so a file that parks
    $D417 on a constant outside its filter reads on its filter only.

    `res` is the share of those frames on which the two resonance nibbles are
    equal. `route` is voice-routes both sides make over voice-routes either
    makes (summed over the frames, bits 0-2): a voice neither routes is not a
    point of agreement, so routing voice 1 where the original routes voice 2
    scores 0.0 on it while `passband_agree` reads 1.0. Bit 3 (external input) is not read; no SID
    file has it. Both are `None` when neither side ever filters.
    """
    if not nframes:
        return _filter_ctrl_stats([], [], [], [])
    ro, rb = _aligned(register_timeline(orig.ctrl_events, nframes),
                      register_timeline(ours.ctrl_events, nframes), lag)
    po, pb = _aligned(register_timeline(orig.passband_events, nframes),
                      register_timeline(ours.passband_events, nframes), lag)
    return _filter_ctrl_stats(ro, rb, po, pb)


def _shared_silence(a, b, silent=0) -> float:
    """The share of a frame on which BOTH sides hold the silent value.

    `wave_compare` drops a frame where both sides select no waveform, so that
    a voice silent in both cannot inflate the score. At 312 samples a frame
    the same rule has to be graded rather than all-or-nothing: what leaves the
    denominator is the *overlapping silent share*, not the whole frame.

    Getting this wrong was a real defect in v0.5.131. The first version
    dropped a frame only when both whole histograms were silent, so a frame in
    which one side flickered for five rasterlines and both sides were silent
    at the boundary was scored as a full agreement. That is precisely the
    inflation `wave_compare`'s rule exists to prevent, and it lifted
    Bangkok_Knights from 2.3% to 14.8% -- most of what v0.5.132 first
    attributed to the finer trace.
    """
    na, nb = sum(a.values()), sum(b.values())
    if not na or not nb:
        return 0.0
    return min(a.get(silent, 0) / na, b.get(silent, 0) / nb)


def _masked_hist(hist, keep: int):
    """`hist` with every value ANDed by `keep`, the shares of values that
    collide summed. `keep == -1` returns `hist` itself."""
    if keep == -1:
        return hist
    out = Counter()
    for value, lines in hist.items():
        out[value & keep] += lines
    return out


def _graded_agreement(ha, hb, la, lb, mode: str, silent=0, keep: int = -1):
    """(numerator, weight) for one frame, with shared silence removed.

    Returns a weight of 0 for a frame both sides spend entirely silent, which
    is the graded form of `continue`. For the non-graded rules the weight is
    0 or 1 so that `--vice-reduce last` reproduces siddump's own arithmetic
    exactly -- which is what makes the resolution and the rule separable.

    `keep` masks the values before they are compared and NOT before silence
    is judged -- `adsr_compare`'s order exactly: its `x == 0 and y == 0` skip
    reads the whole pair and only the agreement reads `x & keep`. So under
    `mask_release` an envelope of `$000F` is still an envelope, not silence.
    """
    if mode != "overlap":
        if la == silent and lb == silent:
            return 0.0, 0.0
        cell_a = vicetrace.FrameCell(hist=_masked_hist(ha, keep), last=la & keep)
        cell_b = vicetrace.FrameCell(hist=_masked_hist(hb, keep), last=lb & keep)
        return vicetrace.agreement(cell_a, cell_b, mode), 1.0
    quiet = _shared_silence(ha, hb, silent)
    if quiet >= 1.0:
        return 0.0, 0.0
    ha, hb = _masked_hist(ha, keep), _masked_hist(hb, keep)
    na, nb = sum(ha.values()), sum(hb.values())
    total = sum(min(ha[v] / na, hb.get(v, 0) / nb) for v in ha)
    return total - quiet, 1.0 - quiet


def vice_register_compare(orig_samples: list, our_samples: list,
                          mode: str = "overlap",
                          mask_release: bool = False) -> dict:
    """The register dimensions from two per-rasterline VICE traces.

    Same keys as wave_compare + adsr_compare + pulse_compare + filter_compare,
    so a row built here is a drop-in for one built from siddump and
    `--baseline` can A/B the two. What differs is the resolution underneath:
    siddump reports one sample a frame, so a value written and overwritten
    inside a frame is not in its trace at all, and on a multiplier-m file
    `m - 1` of every `m` play calls leave no mark.

    **The reduction to a frame is unavoidable, and it is measured rather than
    chosen.** The two sides write at different rasterlines within the frame --
    an original's player near the top of the screen, our packed conversion
    wherever gt2reloc's CIA stub lands -- so comparing rasterline against
    rasterline would report that offset. `vicetrace.agreement` implements four
    per-frame rules; shifting one side by an inaudible 0-48 rasterlines moves
    `last` by up to 2.64 points and `overlap` by 0.13, which is why `overlap`
    is the default and `last` -- what siddump gives -- is the one to distrust.
    See H2G-CONVERSION-METHOD.md section 7.nn.

    The counting dimensions cannot use a graded rule: a count needs a definite
    value per frame. They take `FrameCell.representative`, which is the
    duration-weighted majority -- stable under the same shift where `last`
    aliases.

    **`mask_release`** is `adsr_compare`'s, for the same reason and with the
    same cost: the row passes `opts["cut_release"]`, which writes $xx?0 where
    the original has $xx?F, and through v0.5.495 this path compared the whole
    pair regardless, so every `--vice` row of a preset file scored a correct
    AD and sustain as wrong for every frame the release differed. Each frame's
    histograms are folded to `value & ~RELEASE_NIBBLE` before the overlap is
    taken; shared silence is still judged on the whole pair. `adsr_exact` is
    the unmasked figure over the same weights.
    """
    wave_cells_o = vicetrace.frame_cells(orig_samples, lambda v: v.ctrl)
    wave_cells_u = vicetrace.frame_cells(our_samples, lambda v: v.ctrl)
    adsr_cells_o = vicetrace.frame_cells(orig_samples, lambda v: v.adsr)
    adsr_cells_u = vicetrace.frame_cells(our_samples, lambda v: v.adsr)
    puls_cells_o = vicetrace.frame_cells(orig_samples, lambda v: v.pulse)
    puls_cells_u = vicetrace.frame_cells(our_samples, lambda v: v.pulse)

    nframes = min(len(wave_cells_o), len(wave_cells_u))
    out: dict = {}

    # --- wave: class agreement, and noise frames per side -------------------
    agree, total = 0.0, 0.0
    o_noise = u_noise = o_fw = u_fw = 0
    wave_voices = []
    for vi in range(3):
        va, vt, vo_n, vu_n = 0.0, 0.0, 0, 0
        vo_fw = _noise_firstwave_frames(
            [wave_cells_o[f][vi].representative() for f in range(nframes)])
        vu_fw = _noise_firstwave_frames(
            [wave_cells_u[f][vi].representative() for f in range(nframes)])
        for f in range(nframes):
            a, b = wave_cells_o[f][vi], wave_cells_u[f][vi]
            # The class is the waveform-select nibble; the gate and the other
            # control bits are excluded here exactly as in wave_compare.
            ca = vicetrace.FrameCell(
                hist=_nibble_hist(a.hist), last=a.last & 0xF0)
            cb = vicetrace.FrameCell(
                hist=_nibble_hist(b.hist), last=b.last & 0xF0)
            if a.representative() & WF_NOISE:
                vo_n += 1
            if b.representative() & WF_NOISE:
                vu_n += 1
            num, w = _graded_agreement(ca.hist, cb.hist, ca.last, cb.last, mode)
            va += num
            vt += w
        wave_voices.append({
            "wave": (va / vt) if vt else None, "frames": round(vt),
            "orig_noise_frames": vo_n, "our_noise_frames": vu_n,
            "orig_noise_firstwave_frames": vo_fw,
            "our_noise_firstwave_frames": vu_fw,
        })
        agree += va
        total += vt
        o_noise += vo_n
        u_noise += vu_n
        o_fw += vo_fw
        u_fw += vu_fw
    out.update({
        "wave": (agree / total) if total else None,
        "wave_frames": total,
        "orig_noise_frames": o_noise,
        "our_noise_frames": u_noise,
        "orig_noise_firstwave_frames": o_fw,
        "our_noise_firstwave_frames": u_fw,
        "wave_voices": wave_voices,
    })

    # --- adsr: the envelope pair, compared whole ----------------------------
    agree, total, exact = 0.0, 0.0, 0.0
    keep = ~RELEASE_NIBBLE if mask_release else -1
    adsr_voices = []
    for vi in range(3):
        va, vt = 0.0, 0.0
        for f in range(nframes):
            a, b = adsr_cells_o[f][vi], adsr_cells_u[f][vi]
            num, w = _graded_agreement(a.hist, b.hist, a.last, b.last, mode,
                                       keep=keep)
            va += num
            vt += w
            # The weight is judged on the whole pair either way, so the
            # unmasked numerator shares `vt` as its denominator.
            exact += _graded_agreement(a.hist, b.hist, a.last, b.last,
                                       mode)[0]
        adsr_voices.append({"adsr": (va / vt) if vt else None,
                            "frames": round(vt)})
        agree += va
        total += vt
    out.update({
        "adsr": (agree / total) if total else None,
        "adsr_frames": round(total),
        "adsr_exact": (exact / total) if total else None,
        "adsr_release_masked": bool(mask_release),
        "adsr_voices": adsr_voices,
    })

    # --- pulse: how often the duty cycle moves, per side --------------------
    o_ch = u_ch = 0
    o_sp = u_sp = 0
    pulse_voices = []
    for vi in range(3):
        ta = [puls_cells_o[f][vi].representative() for f in range(nframes)]
        tb = [puls_cells_u[f][vi].representative() for f in range(nframes)]
        a_ch, b_ch = _changes(ta), _changes(tb)
        pulse_voices.append({"orig_pulse_changes": a_ch,
                             "our_pulse_changes": b_ch})
        o_ch += a_ch
        u_ch += b_ch
        o_sp += _span(ta)
        u_sp += _span(tb)
    out.update({"orig_pulse_changes": o_ch, "our_pulse_changes": u_ch,
                "orig_pulse_span": o_sp, "our_pulse_span": u_sp,
                "pulse_span": (u_sp / o_sp) if o_sp else None,
                "pulse_voices": pulse_voices})

    # --- filter: the one global cell ----------------------------------------
    def side_col(samples, pick, post=lambda v: v):
        cells = vicetrace.frame_cells_global(samples, pick)
        return [post(c.representative()) for c in cells][:nframes]

    def side(samples):
        def col(pick, post=lambda v: v):
            return side_col(samples, pick, post)
        cut = col(lambda s: s.cutoff)
        ctrl = col(lambda s: s.res)
        band = col(lambda s: s.modevol, lambda v: (v >> 4) & 0x07)
        return {
            "filtered_frames": sum(1 for r, b in zip(ctrl, band)
                                   if (r & FILTER_ROUTE) and b),
            "cutoff_changes": _changes(cut),
            "cutoff_travel": sum(abs(cut[i] - cut[i - 1])
                                 for i in range(1, len(cut))),
            "cutoff_range": (max(cut) - min(cut)) if cut else 0,
        }
    o, u = side(orig_samples), side(our_samples)
    out.update({f"orig_{k}": v for k, v in o.items()})
    out.update({f"our_{k}": v for k, v in u.items()})
    out["cutoff_sweep"] = (u["cutoff_travel"] / o["cutoff_travel"]
                           if o["cutoff_travel"] else None)
    # --- res/route: $D417 whole byte, passband from $D418, no lag -------------
    out.update(_filter_ctrl_stats(
        side_col(orig_samples, lambda s: s.res),
        side_col(our_samples, lambda s: s.res),
        side_col(orig_samples, lambda s: s.modevol, lambda v: (v >> 4) & 0x07),
        side_col(our_samples, lambda s: s.modevol, lambda v: (v >> 4) & 0x07)))
    # --- volume: $D418's low nibble, no lag (as the rest of this path) -------
    def vol_col(samples):
        cells = vicetrace.frame_cells_global(samples, lambda s: s.modevol)
        return [c.representative() & 0xF for c in cells][:nframes]
    out.update(_volume_stats(vol_col(orig_samples), vol_col(our_samples)))
    # --- sync/ring/test: the same bits wave masks, no lag (as the rest) -----
    out.update(_ctrl_stats(
        [([wave_cells_o[f][vi].representative(mode) for f in range(nframes)],
          [wave_cells_u[f][vi].representative(mode) for f in range(nframes)])
         for vi in range(3)], 0))
    out["vice_frames"] = nframes
    out["vice_reduce"] = mode
    return out


def octave_predicted_minority(calls_per_frame: int, write_line: float) -> float:
    """The fewest lines the rarer of a note and its octave can hold in a frame
    when a per-call two-entry loop at `calls_per_frame` calls a frame writes
    at `write_line` (rasterline, taken modulo the call length `L = 312/n`).

    n odd: `min(w + (n-1)/2*L, (n+1)/2*L - w)` with `w = write_line mod L`;
    n even: 156, whatever the phase (the frame splits in two equal halves).
    Compare with `vicetrace.OCTAVE_MINORITY_LINES`: below it, `osplit` cannot
    count the trill however faithfully it plays."""
    n = max(1, int(calls_per_frame))
    lines = vicetrace.PAL_LINES_PER_FRAME
    if n % 2 == 0:
        return lines / 2
    period = lines / n
    w = write_line % period
    return min(w + (n - 1) / 2 * period, (n + 1) / 2 * period - w)


def vice_octave_floor(samples: list, calls_per_frame: int,
                      voices: int = 3) -> tuple[float | None, float | None]:
    """`(median, minimum)` predicted minority (`octave_predicted_minority`)
    over the write lines a side's trace shows, or `(None, None)` where it
    shows none. A write is the first line of a run of one nonzero freq lasting
    at least half a call, so a call's own overwritten intermediate does not
    count; each voice's write phase is read off the trace, not assumed."""
    n = max(1, int(calls_per_frame))
    if n == 1:
        # one call a frame writes once: there is no per-call loop to trill,
        # so a geometry claim would flag every ordinary file.
        return None, None
    hold = max(1, int(vicetrace.PAL_LINES_PER_FRAME / n) // 2)
    preds: list[float] = []
    for v in range(voices):
        freq = [s.voices[v].freq if v < len(s.voices) else 0 for s in samples]
        total = len(freq)
        i = 0
        while i < total:
            j = i + 1
            while j < total and freq[j] == freq[i]:
                j += 1
            if freq[i] and i and freq[i - 1] and j - i >= hold:
                preds.append(octave_predicted_minority(n, i))
            i = j
    if not preds:
        return None, None
    preds.sort()
    return preds[len(preds) // 2], preds[0]


def vice_octave_split(orig_samples: list, our_samples: list,
                      our_calls_per_frame: int = 1,
                      orig_calls_per_frame: int = 1,
                      orig_keyed_by: list[Voice] | None = None,
                      our_keyed_by: list[Voice] | None = None,
                      our_percall_keyed_by: list[Voice] | None = None) -> dict:
    """`osplit`: frames where a voice holds a note and its octave inside one
    frame (`vicetrace.octave_split_frames`), each side, summed over voices.

    Also the frames that had the trill's shape but whose interval the dump
    could not read (`*_octave_split_blind_frames`), so the column says how
    much it could not see; and the first counted frame per side (None: never
    in this window) beside the frames the window covered, so a 0 can be told
    from "not reached".

    `orig_keyed_by` / `our_keyed_by` are siddump's `Voice`s of the same side:
    where given, a sign-extended freq siddump saw is rebuilt from it first
    (`vice_oracle_samples`), which is what lets a pair two octaves apart
    (`$106E` against Devils_Galop's `$FFB8` = `$41B8`) be read at all rather
    than counted blind; and a `$FFxx` whose `$FF` siddump confirms is read as
    the whole value it is (`vice_oracle_repair`'s `confirmed`)."""
    out = {}
    for side, samples, keyed in (("orig", orig_samples, orig_keyed_by),
                                 ("our", our_samples, our_keyed_by)):
        samples, whole = vice_oracle_repair(
            samples, keyed,
            our_percall_keyed_by if side == "our" else None,
            our_calls_per_frame)
        blind: list[int] = []
        first: list = []
        out[f"{side}_octave_split_frames"] = sum(
            vicetrace.octave_split_frames(samples, blind=blind, first=first,
                                          whole=whole))
        out[f"{side}_octave_split_blind_frames"] = sum(blind)
        out[f"{side}_octave_first_frame"] = min(
            (f for f in first if f is not None), default=None)
    for side, samples, calls in (("orig", orig_samples, orig_calls_per_frame),
                                 ("our", our_samples, our_calls_per_frame)):
        med, low = vice_octave_floor(samples, calls)
        out[f"{side}_octave_predicted_minority"] = med
        out[f"{side}_octave_predicted_minority_min"] = low
        out[f"{side}_octave_floor_blind"] = (
            med is not None and med < vicetrace.OCTAVE_MINORITY_LINES)
    out["octave_window_frames"] = (
        len(orig_samples) // vicetrace.PAL_LINES_PER_FRAME)
    return out


def vice_skip_span(calls_per_frame: int) -> tuple[int, int]:
    """`pitch_motion`'s attack hole -- frames f-1, f, f+1 -- in play calls.

    A call-indexed attack is anchored on its frame's FIRST call, so the hole
    is `m` calls before it and `2m - 1` after: `(1, 1)` at `-S1`, which is
    the siddump rule itself, and `(3, 5)` at `-S3`. Exact where `m` divides
    312; at `-S5`, `-S7`, `-S9` and `-S10` a frame holds a fraction of a call
    more or less than the next and the hole can be one call short or long at
    one end. See vice_pitch_voices.
    """
    m = max(1, calls_per_frame)
    return m, 2 * m - 1


def vice_call_phase(writes: list[int], period: float) -> float:
    """The rasterline phase, modulo `period`, at which a side's play call
    begins -- the end of the widest gap in `writes mod period`, so that no
    call's writes straddle a call boundary."""
    if not writes:
        return 0.0
    ph = sorted(w % period for w in writes)
    gaps = [(ph[i + 1] - ph[i], ph[i + 1]) for i in range(len(ph) - 1)]
    gaps.append((ph[0] + period - ph[-1], ph[0]))
    return max(gaps)[1]


def vice_frame_offset(samples: list, keyed_by: list[Voice]) -> int:
    """How many frames the VICE trace runs behind siddump's, 0..2.

    VICE's dump starts at reset and siddump's at the first play call, so the
    same frame sits at a different index in the two: one frame later on
    Zoolook's original, zero or one on its `-S3` conversion. Estimated on the
    LOW byte of every voice's frame-end frequency, which the dump never gets
    wrong, over every whole frame: the offset that agrees most often.
    """
    lines = vicetrace.PAL_LINES_PER_FRAME
    nframes = len(samples) // lines
    tls = [register_timeline(v.freq_events, nframes) for v in keyed_by[:3]]
    best, best_at = -1, 0
    for off in (0, 1, 2):
        hits = 0
        for f in range(off, nframes):
            smp = samples[f * lines + lines - 1]
            for vi, tl in enumerate(tls):
                if vi < len(smp.voices) and                         (smp.voices[vi].freq & 0xFF) == (tl[f - off] & 0xFF):
                    hits += 1
        if hits > best:
            best, best_at = hits, off
    return best_at


def _oracle_freq(raw: list[int], oracle: list[int],
                 offset: int = 0) -> tuple[list[int], list[int]]:
    """`(repaired copy of raw, indices repaired)`: ONLY the siddump-oracle step
    of `vice_freq_repair`, without its continuity guess. A corrupt sample takes
    the high byte siddump holds at a frame within one of its own whose low byte
    agrees, where exactly one such high byte exists."""
    lines = vicetrace.PAL_LINES_PER_FRAME
    out = list(raw)
    hit: list[int] = []
    for i, v in enumerate(raw):
        if not ((v >> 8) == 0xFF and v & 0x80):
            continue
        f = i // lines - offset
        lo = v & 0xFF
        his = {oracle[g] >> 8 for g in (f - 1, f, f + 1)
               if 0 <= g < len(oracle) and (oracle[g] & 0xFF) == lo}
        if len(his) == 1:
            out[i] = (his.pop() << 8) | lo
            hit.append(i)
    return out, hit


def _percall_fit(raw: list[int], timeline: list[int], calls: int
                 ) -> tuple[float, int] | None:
    """`(phase, offset)`: the rasterline at which a side's play call begins
    and how many calls the per-call trace `timeline` runs behind the VICE
    trace, fitted on the LOW byte (which the dump never gets wrong) of the
    value standing at the end of every call. None unless one offset wins
    outright (>= 80% of the calls, and strictly more than any other)."""
    lines = vicetrace.PAL_LINES_PER_FRAME
    total = len(raw)
    period = lines / calls
    hold = max(1, int(period) // 2)
    writes = []
    i = 0
    while i < total:
        j = i + 1
        while j < total and raw[j] == raw[i]:
            j += 1
        if (j - i >= hold or j == total) and i:
            writes.append(i)
        i = j
    if not writes:
        return None
    phase = vice_call_phase(writes, period)
    ncalls = int(total // period) - 2
    ends = [min(total - 1, max(0, math.ceil(phase + (k + 1) * period) - 1))
            for k in range(max(0, ncalls))]
    ends = [(k, e) for k, e in enumerate(ends) if raw[e]]
    if len(ends) < 8:
        return None
    scores = []
    for off in range(-3 * calls, 3 * calls + 1):
        hits = 0
        for k, e in ends:
            g = k + off
            if 0 <= g < len(timeline) and (timeline[g] & 0xFF) == (raw[e] & 0xFF):
                hits += 1
        scores.append((hits, off))
    scores.sort(reverse=True)
    if scores[0][0] < 0.8 * len(ends) or (
            len(scores) > 1 and scores[0][0] == scores[1][0]):
        return None
    return phase, scores[0][1]


def _oracle_freq_percall(raw: list[int], timeline: list[int], calls: int
                         ) -> tuple[list[int], list[int]]:
    """`_oracle_freq` against a per-CALL timeline (siddump traced at one call
    a row), for the corrupt samples the per-frame oracle could not name
    because siddump at `-m{calls}` prints one of the frame's `calls` calls.

    The line-to-call phase and the trace offset are fitted (`_percall_fit`),
    so a corrupt sample is looked up in the call it sits in and the one
    before it, never a +-1 window around a guess: `$FFEE` after `$0F6E` is
    `$0FEE`, and a blind window would as readily say `$0EEE`."""
    fit = _percall_fit(raw, timeline, calls) if calls > 1 else None
    if fit is None:
        return list(raw), []
    phase, off = fit
    period = vicetrace.PAL_LINES_PER_FRAME / calls
    out = list(raw)
    hit: list[int] = []
    for i, v in enumerate(raw):
        if not ((v >> 8) == 0xFF and v & 0x80):
            continue
        k = max(0, int((i - phase) // period)) + off
        lo = v & 0xFF
        his = {timeline[g] >> 8 for g in (k - 1, k)
               if 0 <= g < len(timeline) and (timeline[g] & 0xFF) == lo}
        if len(his) == 1:
            out[i] = (his.pop() << 8) | lo
            hit.append(i)
    return out, hit


def vice_oracle_repair(samples: list, keyed_by: list[Voice] | None,
                       percall: list[Voice] | None = None,
                       calls: int = 1) -> tuple[list, list[set[int]]]:
    """`(samples, confirmed)`: `samples` with every sign-extended freq that
    siddump's own trace of the same side can name repaired (`_oracle_freq`)
    -- and nothing else: no continuity guess, because `osplit` counts a frame
    on the strength of the values it reads, and a guessed high byte is the one
    an octave is made of (`vicetrace._octave_verdict`). A sample the oracle did
    not see stays sign-extended and the verdict stays None.

    `confirmed` is, per voice, the sample indices the oracle named. Most
    leave the `$FFxx` form; the ones that keep it are values whose high byte
    REALLY is `$FF` (a slide past `$FF80`), which only this set tells from
    damage -- `vicetrace.octave_split_frames(whole=...)`. Without `keyed_by`
    the samples come back as they are, with nothing confirmed."""
    if not keyed_by:
        return samples, [set(), set(), set()]
    lines = vicetrace.PAL_LINES_PER_FRAME
    nframes = len(samples) // lines
    total = nframes * lines
    offset = vice_frame_offset(samples[:total], keyed_by)
    out = list(samples)
    confirmed: list[set[int]] = [set(), set(), set()]
    for vi in range(min(3, len(keyed_by))):
        raw = [smp.voices[vi].freq if vi < len(smp.voices) else 0
               for smp in samples[:total]]
        fixed, hit = _oracle_freq(
            raw, register_timeline(keyed_by[vi].freq_events, nframes), offset)
        if percall and calls > 1 and vi < len(percall):
            fixed2, hit2 = _oracle_freq_percall(
                fixed, register_timeline(percall[vi].freq_events,
                                         nframes * calls), calls)
            hit = sorted(set(hit) | set(hit2))
            fixed = fixed2
        confirmed[vi].update(hit)
        for i in hit:
            if fixed[i] == raw[i]:
                continue
            voices = list(out[i].voices)
            voices[vi] = dataclasses.replace(voices[vi], freq=fixed[i])
            out[i] = dataclasses.replace(out[i], voices=voices)
    return out, confirmed


def vice_oracle_samples(samples: list, keyed_by: list[Voice] | None,
                        percall: list[Voice] | None = None,
                        calls: int = 1) -> list:
    """`vice_oracle_repair`'s samples alone."""
    return vice_oracle_repair(samples, keyed_by, percall, calls)[0]


def vice_freq_repair(raw: list[int], attacks: list[int],
                     oracle: list[int] | None = None,
                     offset: int = 0) -> tuple[list[int], dict]:
    """Undo the VICE dump's sign-extended low byte on a 16-bit register stream.

    **The `dump` sound device prints every 16-bit field as `(hi << 8) |
    (signed char) lo`.** Measured on Zoolook's original at v0.5.485, frame by
    frame against siddump: `$0D6D` prints `0d6d`, `$0E33` prints `0e33`, and
    `$0DD0` prints `ffd0`, `$1BA1` `ffa1`, `$52BC` `ffbc`; ADSR `$0BF0` prints
    `fff0` and `$9900` prints `9900`. The low byte is never wrong (0 of 1499
    frames on all three voices) and the high byte is `ff` exactly when the
    low byte has bit 7 set. Which is a sign extension, and it destroys the
    high byte rather than shifting it, so nothing in the dump itself says
    what it was.

    That defect sat under EVERY 16-bit column `--vice` reported through
    v0.5.495 -- `adsr`, `pul`, `pspan`. `vicetrace.parse` now repairs pulse
    and ADSR by continuity alone (`vicetrace.repair_sign_extension`; no
    oracle exists for them under `--vice`), so a pulse sweep crossing lo
    `$7F -> $80` no longer reads as a jump of `$FF00`. THIS function repairs
    only the frequency stream `vib` and `depth` read: `parse` leaves `.freq`
    raw because siddump is an oracle for it, and that is what this uses.

    **SIDDUMP IS THE ORACLE, WHERE IT SAW THE VALUE.** `oracle` is siddump's
    per-frame frequency timeline for the same voice and side, `offset` how
    many frames the VICE trace runs behind it (`vice_frame_offset`). A
    corrupt sample in VICE frame `F` whose low byte equals siddump's at frame
    `F - offset`, or one frame either side, takes that frame's high byte --
    which, for a side that writes once a frame, is every sample, and is what
    makes the original's reading under `--vice` siddump's own: the first
    version had only the continuity rule below and put Zoolook's voice 0,
    which alternates `$52BC` and `$DD08` frame by frame, at `$DDBC` on 208
    of its 1499 frames. A conversion writing three times a frame has two
    calls in three siddump never saw; those fall through to continuity.

    THE CONTINUITY RULE is exact for any motion whose step per sample is
    under `$80` -- every vibrato and slide, since at 312 samples a frame
    each play call's write is its own sample -- and a guess for anything
    faster, which the counts say. A corrupt run
    is a maximal stretch of samples with `hi == $FF` and `lo >= $80`. The
    high byte changes only when the low byte wraps `$FF -> $00`, and `$00` is
    read correctly, so a wrap always ENDS a run: the run's true high byte is
    the lower of its two neighbours' when they differ by one (rising run:
    before `h`, after `h + 1`; falling: before `h + 1`, after `h`), and their
    common value when they agree.

    Attacks are barriers: a neighbour on the other side of a gate rise is a
    different note and says nothing about this one. A run opening a note
    takes the high byte of the first correct sample after it, a run closing
    one takes the last correct sample before it, and a run that is a whole
    note -- a short note whose low byte never drops below `$80` -- falls back
    to the nearest correct sample on either side, barrier or not, and is
    counted as `unanchored`: its swing is still exact (the high byte is
    constant across it) but its centre may be another note's.

    A run between neighbours differing by MORE than one is a jump inside a
    note -- a tie, or a drum sweep stepping over the whole `$00-$7F` range --
    and the true high byte is unknowable. Each sample takes the high byte
    that keeps it nearest the straight line between its neighbours, so a
    monotone sweep stays monotone and no turning point is invented; counted
    as `ambiguous`.
    """
    n = len(raw)
    out = list(raw)
    stats = {"repaired": 0, "by_oracle": 0, "ambiguous": 0, "unanchored": 0}
    atk = sorted(set(attacks))
    lines = vicetrace.PAL_LINES_PER_FRAME

    def corrupt(v: int) -> bool:
        return (v >> 8) == 0xFF and bool(v & 0x80)

    if oracle:
        raw, hit = _oracle_freq(raw, oracle, offset)
        for i in hit:
            out[i] = raw[i]
        stats["by_oracle"] += len(hit)
        stats["repaired"] += len(hit)

    i = 0
    while i < n:
        if not corrupt(raw[i]):
            i += 1
            continue
        s = i
        while i < n and corrupt(raw[i]):
            i += 1
        e = i                                   # run is raw[s:e]
        # the note this run belongs to: [note_start, note_end)
        note_start = 0
        note_end = n
        for a in atk:
            if a <= s:
                note_start = a
            elif a > s:
                note_end = a
                break
        before = raw[s - 1] if s - 1 >= note_start else None
        after = raw[e] if e < note_end else None
        if before is not None and after is not None:
            hb, ha = before >> 8, after >> 8
            if hb == ha or abs(hb - ha) == 1:
                his = [min(hb, ha)] * (e - s)
            else:
                stats["ambiguous"] += e - s
                lo_h, hi_h = min(hb, ha), max(hb, ha)
                his = []
                for k in range(s, e):
                    t = (k - (s - 1)) / (e - (s - 1))
                    target = before + (after - before) * t
                    lo = raw[k] & 0xFF
                    his.append(min(range(lo_h, hi_h + 1),
                                   key=lambda h: abs(((h << 8) | lo) - target)))
        elif before is not None:
            his = [before >> 8] * (e - s)
        elif after is not None:
            his = [after >> 8] * (e - s)
        else:
            stats["unanchored"] += e - s
            # Nearest correct, sounding sample on either side; a silent
            # voice's 0 says nothing about the note's octave.
            j = s - 1
            while j >= 0 and (corrupt(raw[j]) or not raw[j]):
                j -= 1
            k = e
            while k < n and (corrupt(raw[k]) or not raw[k]):
                k += 1
            cands = [(s - j, j) for j in (j,) if j >= 0] +                     [(k - e + 1, k) for k in (k,) if k < n]
            his = [(raw[min(cands)[1]] >> 8) if cands else 0] * (e - s)
        for k, h in zip(range(s, e), his):
            out[k] = (h << 8) | (raw[k] & 0xFF)
        stats["repaired"] += e - s
    return out, stats


def vice_pitch_voices(samples: list, reduce: str | None = None,
                      keyed_by: list[Voice] | None = None,
                      calls_per_frame: int = 1) -> list[Voice]:
    """Three `Voice`s read off a VICE trace, for the pitch-motion columns.

    `_vice_pitch_voices` is the same reader returning the repair count too.

    `vib` and `depth` are computed from `Voice.freq_events`, `attack_frames`
    and `adsr_events`, all indexed by siddump's frame. Under `--vice` there
    is no siddump trace, and before this reader existed (v0.5.485 and
    earlier) the two columns were simply not computed -- the row printed `-`
    for both, on precisely the run whose resolution they need: a conversion
    packed at `-S3` writes its vibrato three times a frame, siddump samples
    once, and whether a 0.73-0.90 depth residual is an undersampled emission
    or a genuinely shallow one is a question only a sub-frame trace can
    answer.

    **The unit of `Voice` here is a play call, not a frame.** With
    `reduce=None` the index is the call: call `k` of a side making `m` calls
    a frame covers rasterlines `[phase + k * 312 / m, phase + (k + 1) * 312 /
    m)`, with `phase` read off the trace (`vice_call_phase`), and the call's
    value is the frequency it left standing. The oscillation statistics are
    resolution-blind by construction -- `pitch_motion` and `vibrato_swings`
    both drop zero deltas -- so a call-indexed `Voice` is a legal input to
    them, and at `m = 1` it is siddump's frame-indexed one, value for value.

    **The attack hole is siddump's, frame for frame.** `pitch_motion` skips
    the attack frame and one either side; here each attack is anchored on
    its frame's first call and the callers pass `vice_skip_span(m)`, so the
    hole is exactly frames `f-1, f, f+1`. It was first a symmetric frame of
    rasterlines either side of the gate line, and that hole is a frame
    shorter; then a frame and a half either side of a mid-frame anchor,
    which is the right three frames of LINES but lets the previous frame's
    value -- still standing on the first lines of frame `f+2`, before that
    frame's write -- lead every segment. On Zoolook's original, which
    writes once a frame and so cannot have sub-frame motion, the two read
    858 and 734 reversals on voice 0 against 659 at one sample a frame: one
    extra turning point per note from the segment being longer, and nothing
    to do with resolution. Indexing by call is what removes it: a segment
    is then the calls of frames `f+2 .. g-2`, which is siddump's segment.
    Two gate rises in one frame are one attack here, as they are to siddump.

    **BUT THE VALUE IS THE CALL'S, NOT THE RASTERLINE'S.** A play call writes
    a voice's frequency more than once -- measured on Zoolook at v0.5.485,
    the original's voice 0 holds 2650 of its 4686 distinct values for two or
    three rasterlines and our `-S3` conversion holds 9786 of 12485 for three
    or four, against a call period of 312 and 104 -- so read raw, the trace
    oscillates between a call's first write and its last and `vib` counts
    that as vibrato: the ORIGINAL, which writes once a frame, read 1936
    reversals at rasterline resolution against 1529 at one sample a frame.
    What the chip sounds is the value the call lets stand, so `freq_events`
    keeps only a value held for at least HALF A CALL PERIOD --
    `PAL_LINES_PER_FRAME // (2 * calls_per_frame)`, 156 lines for the
    original and 15 at the corpus's fastest `-S10` -- which is longer than
    any intra-call spacing seen (44 lines, Hubbard; 4, Goattracker) and
    shorter than any call. `calls_per_frame` is the side's own rate: 1 for
    the original, the packed multiplier for ours.

    **The frequency is repaired first** -- see `vice_freq_repair`: the dump
    sign-extends the low byte into the high one, and read raw, Zoolook's
    original swings 180% of its pitch where siddump reads 5.6%.

    **Instrument keys come from siddump, not from the dump's ADSR field**,
    which has the same sign extension (`$0BF0` prints `fff0`) and, being
    piecewise constant, no continuity to repair it by. `keyed_by` is the
    siddump `Voice` list of the SAME side: each VICE attack takes the ADSR
    siddump holds at its nearest attack on that voice within two frames --
    the two traces sit 0-1 frames apart on both sides of Zoolook -- and, for
    an attack siddump did not see (the sub-frame gate `--vice` exists to
    catch), the ADSR siddump holds at that frame. Without `keyed_by` the
    dump's own ADSR is used, sign extension and all, which is fit for a
    synthetic test and for nothing else: a key with sustain/release `>= $80`
    then never joins `vibrato_records`.

    **The envelope comes from the dump, unlike the key.** `wf_events` (the
    gate) and `env_adsr_events` (the ADSR pair) are the dump's `ctrl` and
    `adsr` at the line each index closes on, so `oscillation_depths` can cut a
    note where its envelope died (`envelope_zero_frame`). `adsr_events` stays
    the instrument keys; see `_vice_envelope_events`.

    `reduce="last"` keeps one sample a frame -- the frame's closing value,
    which IS siddump's sampling rule -- and indexes by frame, so the callers'
    default `skip_radius=1` applies. It exists so the finer trace can be run
    under the coarser rule first: the difference between `reduce="last"` and
    `reduce=None` on the same two traces is the resolution alone, which is
    the translation CLAUDE.md requires before a `--vice` number is believed.
    Whole frames only, as `frame_cells`.
    """
    return _vice_pitch_voices(samples, reduce, keyed_by, calls_per_frame)[0]


def _vice_envelope_events(v: Voice, samples: list, vi: int,
                          ends: list[int]) -> None:
    """Fill `v.wf_events` and `v.env_adsr_events` from a VICE trace, one
    value per entry of `ends` -- the rasterline each index of the voice's own
    axis (frame or play call) closes on -- written only where it changes, as
    siddump prints them, so `register_timeline` expands them.

    What `envelope_zero_frame` reads to cut a note where its envelope died.
    `adsr_events` is not that list on this reader (it holds the instrument
    keys), hence `env_adsr_events`. The dump's ADSR high byte is sign-extended
    (`vicetrace.parse` repairs it by continuity), but the gate rule needs only
    what the destruction spares: the release nibble is the LOW byte's, and a
    pair is zero only if the low byte is, in which case nothing was extended.
    """
    wf = adsr = None
    for k, i in enumerate(ends):
        line = samples[i].voices[vi] if vi < len(samples[i].voices) else None
        w, e = (line.ctrl, line.adsr) if line else (0, 0)
        if w != wf:
            v.wf_events.append((k, w))
            wf = w
        if e != adsr:
            v.env_adsr_events.append((k, e))
            adsr = e


def _vice_pitch_voices(samples: list, reduce: str | None = None,
                       keyed_by: list[Voice] | None = None,
                       calls_per_frame: int = 1) -> tuple[list[Voice], dict]:
    """`vice_pitch_voices` plus the summed `vice_freq_repair` counts."""
    lines = vicetrace.PAL_LINES_PER_FRAME
    nframes = len(samples) // lines
    total = nframes * lines
    hold = lines // (2 * max(1, calls_per_frame))
    voices = []
    repair = {"repaired": 0, "by_oracle": 0, "ambiguous": 0, "unanchored": 0}
    offset = vice_frame_offset(samples[:total], keyed_by) if keyed_by else 0
    for vi in range(3):
        v = Voice()
        raw = [smp.voices[vi].freq if vi < len(smp.voices) else 0
               for smp in samples[:total]]
        edges = vicetrace.gate_edges(samples[:total], vi)
        oracle = (register_timeline(keyed_by[vi].freq_events, nframes)
                  if keyed_by is not None and vi < len(keyed_by) else None)
        freq, stats = vice_freq_repair(raw, edges, oracle, offset)
        for k in repair:
            repair[k] += stats[k]
        # ADSR at each attack: siddump's, by nearest attack, or the dump's.
        sd_adsr = sd_attacks = None
        if keyed_by is not None and vi < len(keyed_by):
            sd_adsr = register_timeline(keyed_by[vi].adsr_events, nframes + 2)
            sd_attacks = sorted(keyed_by[vi].attack_frames)

        def key_at(i: int) -> int:
            if sd_adsr is None:
                return samples[i].voices[vi].adsr if vi < len(samples[i].voices) else 0
            f = i // lines
            near = [a for a in sd_attacks if abs(a - f) <= 2]
            if near:
                a = min(near, key=lambda a: (abs(a - f), a))
                return sd_adsr[a] if a < len(sd_adsr) else 0
            return sd_adsr[min(f, len(sd_adsr) - 1)]

        if reduce == "last":
            prev_f = None
            for f in range(nframes):
                fq = freq[f * lines + lines - 1]
                if fq != prev_f:
                    v.freq_events.append((f, fq))
                    prev_f = fq
            seen = set()
            for i in edges:
                f = vicetrace.frame_of(i)
                if f not in seen:
                    seen.add(f)
                    v.attack_frames.append(f)
                    v.adsr_events.append((f, key_at(i)))
            _vice_envelope_events(
                v, samples, vi, [f * lines + lines - 1 for f in range(nframes)])
        else:
            # Runs of one value; a run shorter than `hold` is a write the
            # same call overwrote, and never reaches the events.
            writes = []
            i = 0
            while i < total:
                j = i + 1
                while j < total and freq[j] == freq[i]:
                    j += 1
                if j - i >= hold or j == total:
                    writes.append((i, freq[i]))
                i = j
            period = lines / max(1, calls_per_frame)
            phase = vice_call_phase([w for w, _ in writes if w], period)

            def call_of(line: int) -> int:
                return max(0, int((line - phase) // period))

            def first_call_in(frame: int) -> int:
                # the first call STARTING in the frame, not the one still
                # running across its first `phase` lines
                return max(0, math.ceil((frame * lines - phase) / period))

            prev = None
            for w, value in writes:
                if value != prev:
                    v.freq_events.append((call_of(w), value))
                    prev = value
            seen = set()
            for i in edges:
                f = vicetrace.frame_of(i)
                if f not in seen:
                    seen.add(f)
                    anchor = first_call_in(f)
                    v.attack_frames.append(anchor)
                    v.adsr_events.append((anchor, key_at(i)))
            # The line each call closes on: its standing value, as the
            # frequency's `hold` filter keeps the call's and not its writes'.
            _vice_envelope_events(
                v, samples, vi,
                [min(total - 1, max(0, math.ceil(phase + (k + 1) * period) - 1))
                 for k in range(nframes * max(1, calls_per_frame))])
        voices.append(v)
    return voices, repair


def vice_pitch_compare(orig_samples: list, our_samples: list,
                       keys: set[int] | None, reduce: str | None = None,
                       orig_keyed_by: list[Voice] | None = None,
                       our_keyed_by: list[Voice] | None = None,
                       our_calls_per_frame: int = 1,
                       audible_only: bool = True) -> dict:
    """`vib` and `depth` from two VICE traces -- the same keys as
    `pitch_motion_compare` + `depth_compare`, so a `--vice` row is a drop-in
    for a siddump row in `--baseline`.

    Both sides are cut to the shorter trace's whole frames, as the register
    dimensions are. `reduce` is passed to `vice_pitch_voices`; the row records
    which resolution produced the number as `vice_pitch_resolution`, because a
    `vib` of 1.0x at one sample a frame and at 312 are two different claims,
    and `vice_freq_repair` -- how many samples the dump's sign extension
    cost, per side, and how many of those had to be guessed.

    `depth` stops each note where its envelope dies, as the siddump reading
    does (`envelope_zero_frame`), on the waveform and ADSR the dump carries;
    `audible_only=False` reads the whole note, the reading through v0.5.509,
    and is how the A/B of that change is taken.
    """
    lines = vicetrace.PAL_LINES_PER_FRAME
    nframes = min(len(orig_samples), len(our_samples)) // lines
    a, ra = _vice_pitch_voices(orig_samples[:nframes * lines], reduce,
                               orig_keyed_by, 1)
    b, rb = _vice_pitch_voices(our_samples[:nframes * lines], reduce,
                               our_keyed_by, our_calls_per_frame)
    if reduce == "last":
        out = pitch_motion_compare(a, b, nframes, skip_radius=1)
        out.update(depth_compare(a, b, nframes, keys, skip_radius=1,
                                 audible_only=audible_only))
    else:
        # Each side is indexed by ITS OWN calls, so the two are compared at
        # their own lengths -- the counts and medians the columns reduce to
        # do not need a shared axis, only the same window, which they have.
        m = max(1, our_calls_per_frame)
        pa = pitch_motion(a, nframes, vice_skip_span(1))
        pb = pitch_motion(b, nframes * m, vice_skip_span(m))
        out = {
            "orig_reversals": pa["reversals"],
            "our_reversals": pb["reversals"],
            "reversal_ratio": (pb["reversals"] / pa["reversals"]
                               if pa["reversals"] else None),
            "orig_oscillation": pa["oscillation"],
            "our_oscillation": pb["oscillation"],
        }
        out.update(_depth_compare_sided(a, b, nframes, nframes * m, keys,
                                        vice_skip_span(1), vice_skip_span(m),
                                        audible_only, 1, m))
    out["vice_pitch_resolution"] = "frame" if reduce == "last" else "call"
    out["vice_freq_repair"] = {"orig": ra, "ours": rb}
    out["vice_frame_offset"] = {
        "orig": vice_frame_offset(orig_samples[:nframes * lines], orig_keyed_by)
        if orig_keyed_by else None,
        "ours": vice_frame_offset(our_samples[:nframes * lines], our_keyed_by)
        if our_keyed_by else None}
    return out


def _nibble_hist(hist):
    """A $D404 histogram folded to waveform classes.

    Two control bytes differing only in the gate bit are the same timbre, so
    they must collapse to one bin before the shares are compared -- otherwise
    a voice whose gate falls mid-frame would read as two disagreeing classes.
    """
    out = Counter()
    for value, lines in hist.items():
        out[value & 0xF0] += lines
    return out


# --------------------------------------------------------------------------
# what this run can see, and what it structurally cannot
# --------------------------------------------------------------------------
# The repo's standing rule is: *a metric that cannot see a change is not
# evidence the change did nothing -- say so beside the fix.* It has been
# applied correctly at least seven times and every one of them depended on an
# author remembering it. v0.5.71-74 shipped three separate correct fixes --
# envelope, filter, pulse width -- and moved no column of FIDELITY.md to the
# decimal, because not one dimension below reads a register any of them
# writes. A flat table read as a null result is the most repeated failure mode
# in this project's history.
#
# So each dimension declares the SID registers it is computed from, and the
# harness derives from that which registers nothing here reads. A run can then
# print its own blindness as a *result* instead of leaving it to be
# remembered.
#
# Adding a column means adding an entry here. A column missing from this table
# is invisible to --baseline and absent from the report's own account of what
# it compared, which is the failure the table exists to prevent;
# test_fidelity.py asserts the report header and this registry name the same
# columns.
SID_REGISTERS = (
    ("$D400/$D401", "voice frequency"),
    ("$D402/$D403", "pulse width"),
    ("$D404", "control: waveform select, gate, sync, ring, test"),
    ("$D405/$D406", "envelope: attack/decay, sustain/release"),
    ("$D415/$D416", "filter cutoff"),
    ("$D417", "filter resonance and per-voice routing"),
    ("$D418", "filter mode and master volume"),
)

# Blindness that is not a register: naming a register nobody reads is only
# half the account, and these three have each already been mistaken for a
# result.
NOT_MEASURED = (
    "**note length above `-S3`** -- since v0.5.196, `hold` "
    "(`sound_run_agreement`) reads `$D404` as a *duration*, not only an edge, "
    "scoring whether a note keeps its waveform selected as long as the "
    "original's. But the deficit it exists to catch is a fixed number of "
    "play *calls*, so at `-S4` and above it is a fraction of a frame and "
    "siddump -- one sample a frame -- reports zero: a `hold` of 100% there "
    "means \"not visible\", not \"correct\". Below that rate `--hold-census` "
    "shows most of what remains still is not a length defect: of 432 census "
    "rows, 211 are the next-note fetch and 117 the note's own *slot* "
    "differing rather than the note; the true short/long residue is nine",
    "**a conversion packed above `-S4`** -- siddump samples the SID registers "
    "once per frame whatever the call rate, so a multiplier-5 file has four "
    "calls in five discarded and every gate edge inside them with it. Those "
    "rows read far below the truth: Kings_of_the_Beach_intro scores 61% here "
    "and **96%** under `--equal-calls`, which traces the same play calls at "
    "the original's sampling; Off_the_Cuff 76% against **100%**. Corpus-wide "
    "the gap is about eight points, and it widens as the converter uses the "
    "multiplier more. Read `--equal-calls` for the sequence dimensions of any "
    "row whose multiplier exceeds 4, and `--vice` for the register ones and "
    "for `vib` and `depth` -- it traces both sides at 312 samples a frame "
    "instead of one, so a value written and overwritten inside a frame is "
    "visible. Neither is the default: `--equal-calls` drops the "
    "frame-aligned dimensions, and `--vice` costs two emulator runs a row. "
    "**And the VICE dump sign-extends the low byte of every 16-bit field "
    "into the high one** (`vice_freq_repair`): `vib` and `depth` repair the "
    "frequency against siddump before reading it, while `vicetrace.parse` "
    "repairs pulse and ADSR by continuity (`repair_sign_extension`), so "
    "`adsr`, `pul` and `pspan` under `--vice` no longer read `$FF` for the "
    "high byte -- but continuity is a guess where a whole note's low byte "
    "is `$80` or more, and the freq stream is left raw for the siddump "
    "oracle",
    "**tempo and row rate** -- no column here scores how long a row "
    "*lasts*, and `--pace` is the mode that does: on this corpus it "
    "finds row-length errors of 10-33%. What the table now does see "
    "is the *accumulated* consequence -- `drift` is the phase error "
    "between the two sides in frames per 1000, which is a different "
    "question from the row length and catches the errors too small to "
    "show up in one gap. A row wrong by a fraction of a frame is "
    "invisible to `--pace` by construction, since a Goattracker row "
    "is whole play calls and the error is zero on most gaps and one "
    "whole frame on the occasional one. What "
    "did change in v0.5.99 is that a conversion is now *played* at the rate "
    "it was packed for: stock siddump calls the play routine `seconds x 50` "
    "times whatever the PSID speed field says (siddump.c:309/325), so a tune "
    "packed at `gt2reloc -S2` used to be traced at half speed. The "
    "tools/siddump-rt build takes `-m` and the harness passes the song's "
    "multiplier, so the two sides now share a real-time axis -- but a row "
    "that is the right length is still not something any column measures -- see --pace",
    "**anything outside the traced window or subtune** -- one subtune per "
    "file, its first few seconds",
    "**master volume beyond a level** -- `$D418`'s low nibble is compared "
    "frame for frame by `vol`, but siddump keeps only the END-of-frame value, "
    "so a digi engine driving the register inside the frame reads as a level "
    "it is not. (Retracted: \"nothing compares the volume nibble, and "
    "nothing the converter emits can move it\" -- `vol` compares it, and "
    "GoatTracker has CMD_SETMASTERVOL, `DXY`; the converter emits none today.)",
)


@dataclass(frozen=True)
class Dimension:
    """One number the report prints, and the registers it is derived from.

    `source` is the row key holding the value when it differs from `key` --
    the two count columns report our side only, because the original's count
    is a property of the original and cannot move between two runs.
    """
    key: str
    column: str
    reads: tuple[str, ...]
    kind: str            # fraction | ratio | count
    of: str              # what it compares, in prose
    source: str = ""

    def value(self, row: dict):
        return row.get(self.source or self.key)

    def fmt(self, v) -> str:
        """Exactly how the report prints it -- so `fmt(a) == fmt(b)` is the
        question "would the table have looked any different"."""
        if v is None:
            return "-"
        if self.kind == "fraction":
            return _fmt_pct(v)
        if self.kind == "ratio":
            return f"{v:.2f}"
        return str(int(v))

    def movement(self, a, b) -> float:
        """Magnitude used to rank files, comparable across kinds.

        Fractions and ratios move on their own scale; counts are relativised,
        because 5 pulse writes becoming 2823 and 0.94 becoming 0.95 are not
        the same size of finding.
        """
        if a is None or b is None:
            return 0.0 if a is None and b is None else 1.0
        if self.kind == "count":
            return abs(a - b) / max(abs(a), abs(b), 1)
        return abs(a - b)


_PITCH_REGS = ("$D400/$D401", "$D404")

# Not a SID register: the two columns below are computed from the WAV that
# `sidplayfp` renders, not from siddump. Declared as their `reads` so `What
# this run compared` can say "rendered audio" honestly, and kept OUT of
# SID_REGISTERS so `registers_unread` does not report a register that does
# not exist.
AUDIO = "rendered audio"

DIMENSIONS = (
    # **AND IT NAMES A THIRD OF ITS NOTES FROM A PITCH THAT IS STILL MOVING.**
    # siddump names a note from the frequency on the frame the gate RISES, so a
    # note glided into is named at a point on the ramp rather than at the note.
    # Censused over the corpus at v0.5.421, on the ORIGINAL side (the reference
    # every column scores against, so an attack ambiguous there is ambiguous for
    # both): an attack counts when the name at the attack frame differs from the
    # name four frames later, and **15130 of 47674 attacks -- 31.7% -- do**.
    # Median 24.3% a file, p90 60.3%, worst Nineteen at 74.5%; 64 of 83 files
    # are above 10% and only 9 are at zero.
    #
    # THAT IS A POPULATION AT RISK, NOT AN ERROR RATE, and the difference
    # matters: where both sides glide identically the names agree and nothing is
    # lost. It is the population in which a grid moved by one play call can
    # rename a note that did not change -- measured once, on One_on_One under
    # --regrid, at 29% of that file's melody loss (v0.5.420).
    #
    # NOT CORRECTED, DELIBERATELY. Re-timing the attack to a settled frame would
    # raise agreement, and a shift chosen to raise agreement can only raise
    # agreement -- the same trap `startup_lag` avoids by estimating from the
    # signal rather than fitting. Stated here instead, the way `hold` states the
    # rate at which it goes blind.
    #
    # **AND IT CAN SCORE A CONVERSION WORSE FOR A PITCH THAT MOVED CLOSER TO
    # THE ORIGINAL.** A note is named from the frequency at its attack frame,
    # so a pitch shifted by a fraction of a semitone can cross a note-naming
    # boundary and be renamed -- even when the shift is toward the original.
    # Measured live at v0.5.434, Powerplay_Hockey_USA_vs_USSR.sid voice 0, 60s,
    # subtune 0: --regrid costs melody 0.9930 -> 0.9643 (-2.88pp), and at every
    # attack it renames, the regrid arm's pitch sits CLOSER to the original
    # than the arm that shipped unrenamed --
    #     A#4->A-4  regrid +0.117st from original, no-regrid +0.380st (4 attacks)
    #     D-5->C#5  regrid +0.122st,                no-regrid +0.513st (2 attacks)
    #     G-5->F#5  regrid +0.125st,                no-regrid +0.774st (2 attacks)
    # three to six times closer, and scored 2.88pp worse. The tune's own
    # frequency table sits 0.696 semitones below the semitone grid (siddump
    # calibration -c10B8), which is why its notes sit near naming boundaries
    # at all.
    #
    # TWO QUALIFICATIONS. The improvement is LOCAL to the renamed attacks, not
    # a global pitch gain: over the whole voice the two arms agree on 6 of the
    # 8 notes they share, and the mean offset from the original is +0.467st
    # without --regrid against +0.484st with it -- --regrid does not make this
    # voice's pitch better overall. And the COUNT of renamed attacks is
    # method-dependent, not the property itself: strict positional difflib
    # pairing reads 3, an earlier v0.5.427 run read 7, grouping by note name
    # (the table above) reads 8 -- a handful, depending on how the two attack
    # sequences are aligned, not a fixed number.
    Dimension("melody", "melody", _PITCH_REGS, "fraction",
              "the attack-note sequence with consecutive repeats collapsed "
              "-- blind to a re-struck note, which reads as a longer "
              "sequence rather than a wrong one; and 31.7% of corpus attacks "
              "are named from a frame whose pitch is still gliding, so a grid "
              "moved by one play call can rename a note that did not change "
              "-- and by the same note-naming-boundary effect, a pitch that "
              "moved CLOSER to the original can be scored as a worse match; "
              "see the comment above"),
    Dimension("sequence", "seq", _PITCH_REGS, "fraction",
              "the same sequence uncollapsed"),
    Dimension("pitch_jaccard", "pitch", _PITCH_REGS, "fraction",
              "the set of distinct pitches struck"),
    Dimension("retrigger_ratio", "retrig", _PITCH_REGS, "ratio",
              "how many times as often we strike a note"),
    Dimension("slides", "slides", _PITCH_REGS, "count",
              "frames on which a voice's pitch moved without a retrigger -- "
              "siddump splits that movement between two printed forms (a "
              "bare delta and a parenthesised note) by whether the new "
              "frequency lands near a table entry, so a change in step SIZE "
              "moves frames between the two buckets without changing how "
              "much pitch moved. This count reads only one bucket and can "
              "therefore report a ratio with the WRONG SIGN: Food_Feud read "
              "`slides` at 6270/3413 (1.84x) at v0.5.485 while its total "
              "non-retriggered pitch-change count (slides plus ties) was "
              "0.874x, an actual deficit -- historical, re-measure before "
              "quoting a figure (at v0.5.487 the same file's ties read "
              "4882/6312 and the total 1.15x). `tie` reads the OTHER "
              "bucket, as a count ratio; see `bend_ratio`, which sums the "
              "movement itself and is not split this way",
              source="our_slides"),
    # The other half of the same question, and the half a count cannot answer
    # -- `cut` exists beside `filt` for exactly this reason.
    Dimension("bend_ratio", "bend", _PITCH_REGS, "ratio",
              "how far the pitch travels within notes, over the original's; "
              "BLIND to a pattern-stair step (a rise made of one note per "
              "row, which siddump prints as a tie or an attack, never as a "
              "bend): a conversion that renders an original's bend as such "
              "a stair reads 0.00x here however faithful it is. Read "
              "`travel` beside it, which counts those steps. Bend printed "
              "under a closed gate after the release has run out is NOT "
              "counted, on either side (the `wave` tail rule): it moves a "
              "register nobody hears. The excluded amounts are in the row as "
              "orig_bend_tail / our_bend_tail"),
    # The same travel read off the frequency register instead of siddump's
    # printed bends: a tie adds to it, a stepped sweep counts as fully as a
    # glided one. `bend` beside it is what siddump chose to print.
    Dimension("travel_ratio", "travel", _PITCH_REGS, "ratio",
              "how far the frequency register moves within notes (bends AND "
              "ties, read off the register), over the original's; it ignores "
              "onsets, note jumps and silent frames (within_note_travel), and "
              "unlike `bend` does not depend on siddump's bend/tie split"),
    # The third of siddump's three within-note forms. `slides` counts the
    # bare-delta frames and `bend` sums them; a TIE -- a parenthesised
    # note, a pitch change with no re-gate -- is neither, and the parser
    # `continue`s on it before the bend branch, so no column above can
    # see a conversion that re-attacks or drops its legato notes.
    Dimension("tie_ratio", "tie", _PITCH_REGS, "ratio",
              "how many times as often we change a voice's note without "
              "re-gating it -- ARTICULATION, not travel: a tie adds zero "
              "to `bend` by construction, so this complements `bend` "
              "rather than replacing it. It is siddump's note-table "
              "CLASSIFICATION, not a player fact: an ungated frequency "
              "move that lands near a note in siddump's table prints as "
              "a tie and one that does not prints as a bare delta, so a "
              "change in step size moves frames between this and "
              "`slides` (which is why it is a count RATIO and not a share "
              "of non-retriggered moves -- the share's denominator holds "
              "slides, which scale with the sampling rate). **BIASED LOW "
              "against our side, one-directionally, on every "
              "multiplier>1 row** (49 of 95 at v0.5.487): siddump samples "
              "once per frame at -m{n} and discards n-1 of every n calls, "
              "so a tie that lands and moves on inside one frame is never "
              "printed for us and always for the original -- measured at "
              "v0.5.487 as 9% of our ties on Saboteur_II (7386 at -m3, "
              "8081 at equal calls, 8046 in the original) and 7% on "
              "Food_Feud (4882 / 5231 / 6312), both -S3, and 16% on "
              "Food_Feud two versions earlier; a ratio below 1.00 by less "
              "than that on a multiplier>1 file is sampling, not a defect, "
              "and --equal-calls removes it. Historical, re-measure before "
              "quoting a figure. **Counts ties nobody hears**: siddump names "
              "a frequency write that lands on a note pitch a tie even with "
              "the gate off and the envelope at zero, so a gate-off intro "
              "is full of them; `orig_ties_silent` / `our_ties_silent` "
              "(`tie_audibility`) say how many of each side's ties fall on "
              "a frame where that side's own envelope is at zero, and "
              "`tie_ratio_audible` is this ratio over the rest -- reported "
              "beside this column, which does not change. `-` is an "
              "original with no ties"),
    # `tie_ratio`'s other half: WHERE the ties land, not how many.
    Dimension("tie_agreement", "tiefr", _PITCH_REGS, "fraction",
              "of the frames on which either side ties a voice, the share "
              "on which BOTH do, aligned by the startup lag -- the "
              "same-frame reading `tie` (a count ratio) cannot give: a tie "
              "placed a frame off the original's is credited by the count "
              "and not here, and a phase fix that removes spurious ties "
              "raises this while the ratio can read as a loss. It shares "
              "`tie`'s blindnesses (siddump's note-table CLASSIFICATION; "
              "orig-only ties biased high at multiplier>1), is blind to "
              "whether a tie is HEARD -- a step on a voice whose envelope "
              "is at zero counts the same; `tie_orig_only_silent` / "
              "`tie_ours_only_silent` say how many, and "
              "`tie_orig_only_firstwave` how many of the original's land "
              "on our `$09` note-init frame -- and is omitted "
              "under `--equal-calls` and `--vice`, which do not walk the "
              "traces frame against frame. `-` is a file neither side "
              "ties in"),
    Dimension("wave", "wave", ("$D404",), "fraction",
              "per-frame agreement of the waveform-select nibble; a waveform "
              "we hold latched under a closed gate after its release has run "
              "out, where the original selects none, is not charged "
              "(`wave_tail_frames`). That tail exclusion arrived in "
              "ccd06ad (v0.5.481; `_release_frames`, `SID_RELEASE_MS`), so "
              "`wave` figures either side of 0.5.481 are not comparable: "
              "the 0.5.475 -> 0.5.481 A/B moved it 1-9 pp on 14 "
              "byte-identical files (ACE_II, Arcade_Classics, "
              "Auf_Wiedersehen_Monty, BMX_Kidz, Bangkok_Knights, IK_plus, "
              "I_Ball, Las_Vegas_Video_Poker, Shockway_Rider, Thundercats, "
              "Skate_or_Die_intro, Mega_Apocalypse, Pandora, Star_Paws) "
              "with no converter change"),
    Dimension("noise", "noise", ("$D404",), "count",
              "frames whose waveform included noise (bit 7 alone); the silent "
              "firstwave test-bit frame (`$09`) opening each of our noise "
              "notes is not noise, so ours reads one frame per such note "
              "short -- `our_noise_firstwave_frames` counts them and the "
              "Summary prints each short file's deficit as firstwave + rest",
              source="our_noise_frames"),
    Dimension("adsr", "adsr", ("$D405/$D406",), "fraction",
              "per-frame agreement of the envelope pair; the release nibble is NOT compared on a file converted with `cut_release` (every preset file), which zeroes it on our side, so a wrong release is invisible to this column (unmasked figure in the row's `adsr_exact`; the `--vice` path masks it the same way) (under `--vice` the dump sign-extends a low byte >= $80 into an $FF high byte; `vicetrace.parse` repairs that by continuity, which is a guess where a whole note's ADSR low byte is >= $80, so read with that residual blindness)"),
    # `adsr` with the frames the SID cannot hear not charged; `adsr` is untouched.
    Dimension("adsr_nf", "adsrnf", ("$D405/$D406", "$D404"), "fraction",
              "`adsr`, but a frame is not charged when the gate is off on BOTH "
              "sides and no differing nibble governs the sound: both envelopes "
              "released to level zero (nothing sounds), or a release still "
              "running with only A/D/S differing (the release nibble is the "
              "one that governs, and it agrees or is masked). Both players "
              "reload the pair at the next gate-on, so those frames are "
              "inaudible (census 2026-11-01, classes a1/a2). The next-note "
              "fetch frame (`fetch_frames`, the one `gatenf` and `holdnf` "
              "forgive) is not charged either, where the pair ours writes on "
              "it is the pair the original has on the next frame. **Blind to** "
              "anything on a gated frame (never forgiven, bar that fetch "
              "frame), to a frame where "
              "the two gates differ (`gate` owns it), and to the level "
              "model's error at the edge of the release (a frame-stepped "
              "approximation, not reSID); forgiven frames leave the "
              "denominator rather than counting as agreement. Same release "
              "mask as `adsr`, and absent under `--vice` (`-`). Equals `adsr` "
              "where it forgives nothing"),
    # $D404's bit 0, which `wave` excludes by construction and nothing else
    # read. That exclusion is right for a timbre column and it made a whole
    # class of change unscoreable: --rest-keyoff moves 19 files' bytes and one
    # number on one file. Scored over the gate-*off* frames only -- both sides
    # hold it on most of the time -- so it is the overlap of the silences.
    #
    # **`gate` AND `hold` ARE THE SAME FRAME, TRADED -- MOVING ONE MOVES THE
    # OTHER THE OTHER WAY, AND NO SETTING SATISFIES BOTH.** Each entry below
    # already says the two report opposite signs and why. What neither said,
    # and what a reader deciding whether to "fix" one of them needs, is that
    # the sign is not a coincidence of two measurements: it is one quantity
    # counted twice. The gate-off calls in front of a note are simultaneously
    # what `fetch` charges as a note-length deficit and what `gate` scores as
    # a release we would otherwise never make.
    #
    # MEASURED at 4b5d7f0 over Action_Biker, Commando, Crazy_Comets and
    # Sigma_Seven in three arms, and every arm moves the pair in OPPOSITE
    # directions -- historical, re-measure before quoting a figure:
    #
    #   2 calls   buys `gate` 72%          and pays `fetch` 4 of 4
    #   1 call    pays `gate` 15 points    and buys nothing
    #   0 calls   buys `fetch` 0 of 4, relabels it `slot`, and pays `gate`,
    #             `melody`, `retrig`, `drift` and the length
    #
    # So a proposal to raise either column is a CHOICE about which frame to
    # spend, never an improvement, and it must be argued as one. CLAUDE.md's
    # v0.5.444 pair ("gate and hold each say why the other reads the opposite
    # sign") is this same observation from the other end.
    #
    # The two entries' advice is therefore narrower than it looks and is NOT
    # in conflict: do not read the SIGN as a scoreboard (`gate` says so), and
    # do read the PAIR as one frame (`hold` says so). `tests/test_fidelity.py`
    # pins this block, because it is the kind of statement that decays into
    # absence the moment either entry is reworded.
    Dimension("gate", "gate", ("$D404",), "fraction",
              "overlap of the frames each side has the voice released -- "
              "**rises when notes are removed**, so read it next to `retrig` "
              "and both sides' note counts. **Not a note-length measure**, so "
              "do not read its sign against `hold`'s: this is $D404's gate "
              "BIT at the note's close, `hold` is the same register's waveform "
              "nibble at its open, and on Action Biker they read +1.4 frames "
              "long and -1 frame short at the same time while both are "
              "correct"),
    # `gate` with the next-note fetch frame not charged; `gate` is untouched.
    Dimension("gate_nofetch", "gatenf", ("$D404",), "fraction",
              "`gate`, but Goattracker's next-note fetch frame is not "
              "charged when we have the gate set there and the original has "
              "it released: the last frame of a note one short of its slot, "
              "for a `fetch`-kind instrument (`hold_census`), or where that "
              "frame is our `$09` firstwave and the instrument agrees once "
              "the `$09` frames are given back. That frame is inaudible "
              "(user ruling 2026-10-31). **Blind to a one-frame fetch "
              "difference by construction**, and to any fetch on an "
              "instrument that still disagrees (`slot`, `short`, `gap` ... "
              "keep their charge) -- do not use it to judge "
              "`--no-test-restart`; `gate` is the column for "
              "that. Inherits `gate`'s blindness: **rises when notes are "
              "removed**, not a note-length measure. Equals `gate` where "
              "the census finds no `fetch` instrument"),
    # The only column that can see how *long* a drum sounds. Every other
    # reading of the drum anchors on a gate-edge attack, and that anchor moves
    # when the run's length changes -- which made two corpus comparisons come
    # back flat and blamed the pitch sweep for it. See `noise_runs`.
    # The only column that measures an oscillation *rate*. `slides` counts
    # frames on which the pitch moved and `bend` sums how far -- neither can
    # tell a vibrato from a portamento, and on Commando every "slide" is
    # vibrato (`--vibrato` off takes the count from 245 to zero). A corpus A/B
    # read off `slides` is therefore ranking vibrato rates while appearing to
    # rank slides, which is how the -R0 question got answered twice, differently.
    # **`vib` IS NOT PROPORTIONAL TO THE RATE ERROR, and on short notes it is
    # not even close.** `reversals_by_instrument` counts sign changes per NOTE,
    # so a note of `L` frames oscillating at half-period `p` yields
    # `floor(L / p) - 1` reversals -- a STEP function, not `L / p`. The step is
    # invisible while `L / p` is large and dominates when it is small, because
    # a rate change only registers when it carries the note across a whole
    # half-cycle boundary.
    #
    # Measured, by feeding a synthetic triangle of known reversal count through
    # this very function. A rate change of x1.333 (Goattracker `cmp` 2 -> 1,
    # half-period 4 -> 3 calls) reads as:
    #
    #       note length   600 frames  ->  x1.336     (linear, as expected)
    #                     64          ->  x1.333
    #                     16          ->  x1.333
    #                     12          ->  x1.500
    #                     10          ->  x1.951
    #                      6          ->  x40.0
    #
    # That is what put One_on_One_Jordan_vs_Bird at x2.057 for a x1.333 change
    # at ebc9d1a: all six of its classic-vibrato entries move by at most
    # x1.333, and no weighting of factors that size can reach 2.057 -- the
    # remainder is whole half-cycles newly fitting inside its notes. Verified
    # in isolation with the compensation toggled on one tree: 574 -> 1181 of
    # the original's 756.
    #
    # THE COUNTER ITSELF IS SOUND: amplitude-independent down to one frequency
    # unit, and exact against a known count at every rate once the notes are
    # long. The non-linearity is the note, not the measure -- and NOT the
    # `{a - 1, a, a + 1}` attack skip, which was the obvious suspect and is
    # refuted (the sweep above holds with the skip in place).
    #
    # So: read `vib` as "does it oscillate at roughly the right rate", never as
    # "it is 1.56x too fast". Two files with the same true rate error score
    # differently if their notes differ in length, and a file whose notes are
    # a few half-periods long can swing wildly on a change that is small in
    # calls. See `test_reversal_step_function`.
    #
    # AND IT IS SAMPLED ONCE A FRAME. siddump reads `$D400/$D401` at the frame
    # boundary, so on a conversion packed at `-Sm` it sees one write in `m`
    # and a turning point between two of the others is not in its trace. So
    # is `depth`, below. Through v0.5.485 `--vice` -- the mode that exists
    # for exactly this, 312 samples a frame -- did not compute either column
    # and printed `-` for both; it now reads them per PLAY CALL, every write
    # seen (`vice_pitch_compare`), and a row says which under
    # `vice_pitch_resolution`. Measured on Zoolook (`-S3`) at -t 30, v0.5.485
    # tree: `vib` 1.02x at one sample a frame (1497/1465 siddump, 1498/1462
    # VICE reduced to siddump's rule) and 1.14x per call (1668/1462); `depth`
    # 0.45 (0.0256 over 0.0565) at one sample a frame and 0.65 (0.0368) per
    # call -- the finer trace reproduces siddump's own numbers to the decimal
    # when reduced to siddump's rule first, so the difference is the
    # resolution alone. Read the siddump number as a floor on the motion,
    # never as the motion, for any row whose multiplier exceeds 1.
    Dimension("reversal_ratio", "vib", ("$D400/$D401",), "ratio",
              "how fast the pitch oscillates, over the original's rate -- a "
              "STEP function of the rate on short notes, not proportional, "
              "and at one sample a frame blind to every turning point "
              "between two of a multiplier-m conversion's m writes: "
              "`--vice` reads it per play call"),
    # The other half of `vib`, and the half a count is structurally incapable
    # of answering -- the same pairing as `cut` beside `filt` and `bend`
    # beside `slides`, and the last mechanism here that had only a count.
    #
    # WHAT IT READS. The frequency register between gate rising edges, reduced
    # to the median peak-to-peak swing over three consecutive turning points
    # (so a slide underneath cancels), as a fraction of the pitch it swings
    # around; then per instrument, then the median of the per-instrument
    # ratios. Restricted to the records carrying a non-zero vibrato byte and
    # no competing pitch bit (`vibrato_records`) -- unrestricted, the same
    # statistic reports 273% and 397% "depths" that are portamentos and drum
    # sweeps, and a corpus median of about 1.0.
    #
    # WHAT IT IS BLIND TO.
    # * **Whether an oscillation exists at all.** A half-cycle needs two
    #   turning points, so a side that emits no vibrato contributes no
    #   samples and the instrument simply leaves the pairing -- the column
    #   prints `-` where `vib` prints 0.00x. Read the two together.
    # * **Where the swing sits.** It is a peak-to-peak magnitude, so a
    #   vibrato centred a semitone off the note reads exactly the same as one
    #   centred on it. `melody` is what sees that.
    # * **The waveform of the oscillator.** A triangle and a square of equal
    #   excursion are one number here; the players' and Goattracker's LFOs are
    #   both triangles reached differently (_classic_vibrato_entry), and no
    #   column distinguishes them.
    # * **A slide under the vibrato.** A half-cycle carries whatever
    #   portamento runs beneath it. The median over half-cycles damps that
    #   rather than removing it, and a *pure* slide contributes nothing at all
    #   (no turning points).
    # * **Rate.** Deliberately: `vib` is the rate, and conflating them is what
    #   made this unmeasurable. Note that Goattracker *integrates* its speed,
    #   so an emitter that shortens `cmp` shortens the swing with it -- a
    #   change to the rate moves this column too, and the two must be read
    #   side by side before either is called a fix.
    Dimension("depth_ratio", "depth", ("$D400/$D401",), "ratio",
              "how far our vibrato swings, over the original's -- median over "
              "the instruments that carry a vibrato byte, **blind to whether "
              "an oscillation exists at all**, which is `vib`'s question. "
              "It has one no-population refusal, one gated refusal and four "
              "sided pairing refusals, printed as two marks: **`-` means no "
              "record in the original carries a vibrato byte** (nothing to "
              "compare, nothing to fix), **`-` also means every record that "
              "does is one the player's own gate never opens** (`gated`: "
              "the triangle engine's shift past TRIANGLE_VIBRATO_MAX_SHIFT, "
              "or no played note as long as its duration gate -- the "
              "original oscillates nothing, so an empty pair is correct and "
              "`depth_gated` in the JSON says which). Of the sided refusals, "
              "**`neither-oscillates`, `orig-silent` and `ours-silent` all "
              "print the honest `-`** whenever the ORIGINAL's own side has "
              "nothing to reproduce -- `depth_orig_osc` is 0 -- because a "
              "record the original never swings on is not a candidate for "
              "work no matter what our side does; `depth_our_osc` says "
              "whether ours swings on 0 or more of the same records. Only "
              "**`-!` means the population exists and no instrument key was shared** "
              "with the ORIGINAL itself oscillating on at least one "
              "of them (`no-shared-key`, `depth_orig_osc` > 0) -- the "
              "comparison did not happen, which is a candidate for work and "
              "not an honest gap; `depth_keys` records the population size "
              "behind either mark. "
              "**Counts only cycles swung while the envelope is above "
              "zero** (`envelope_zero_frame`, since the depth-silent-tail "
              "change): a note is cut where its released envelope runs out, "
              "its ADSR pair is written zero, or -- under an open gate at "
              "sustain 0 -- its attack and decay have run out (an upper "
              "bound: full attack, full decay, one ADSR-delay-bug wrap; "
              "since depth-sustain-zero-decay), because a player that keeps "
              "sweeping on a silenced voice -- BMX_Kidz's rest record, 85% "
              "of the original's cycles on its one vibrato key at -t 180 -- "
              "is swinging for no listener. `--vice` "
              "applies the same cut on the dump's own gate and ADSR, per "
              "play call (a release is charged `multiplier` times as many "
              "calls), since the depth-vice-envelope-gate change. "
              "Sampled once a frame like `vib`, so a swing that turns "
              "between two of a multiplier-m conversion's writes is "
              "understated -- a bipolar triangle most: **blind to the "
              "sub-frame swing of a multiplier>1 file** (Game_Killer record "
              "$19BA at -S9 reads 1.27x here, 1.49x per call; historical). "
              "A multiplier>1 row therefore also carries `depth_call_ratio` "
              "(+ `depth_call_orig`, `depth_call_ours`, "
              "`depth_call_instruments`, `depth_call_refusal`) in the JSON: "
              "the same median over the same keys with OUR side traced one "
              "call per row; read it instead of this column on such a row. "
              "`--vice` reads it per play call too. `--depth-census` splits the shortfall per instrument into AMPLITUDE (our swing over the original's) and COVERAGE (frames whose pitch moves, ours over theirs) and lists instruments the original swings on and ours does not (`absent`, which this median over paired keys cannot see); it reads only this column's vibrato-byte population, so an arpeggio or sweep on another record is outside it"),
    # See noise_run_agreement's own docstring for the measured population
    # behind the claims in `of` below (Zoolook's 100%-while-losing-199-
    # frames case, the historical (v0.5.480) 28-of-28 / 0-of-76 hold-minus-1 split and its empty 2026-10-03 re-take, and the
    # 10-of-12/5-file modal-<=2 floor sample -- probe and raw data in
    # C:/t/nrun-blind-to-tick-length-no/probe_nrun.py and
    # per_instrument_nrun.json, re-run at HEAD 50a6178).
    Dimension("noise_run_agreement", "nrun", ("$D404",), "fraction",
              "instruments whose noise runs as long as the original's -- "
              "**blind to a loss its own MODAL comparison cannot move**: "
              "Zoolook reads nrun 100% while the same three instruments lose "
              "199 noise frames the one-sided `noise` column does see, "
              "because enough short runs survive to keep the most-common "
              "length unchanged. It no longer catches `hold`'s -1 fetch-frame "
              "deficit: since noise_runs is gate-AND'd, a noise "
              "run ends at the gate drop while sound_runs counts the "
              "release, so 0 of the 50 corpus instruments carrying hold's -1 "
              "have a noise run filling the held note, and 0 of 50 read "
              "nrun -1 (re-taken 2026-10-03 at 3b1c66d). HISTORICAL "
              "(v0.5.480, before gate-AND): over 138 instruments carrying "
              "both, (v0.5.480) 28 of 28 whose noise filled the held note read nrun "
              "delta -1 and 0 of the other 76 did. "
              "**A modal run of 1-2 frames is STRUCTURALLY IMMUNE to a "
              "one-frame shortening, not merely at risk of the blindness "
              "above**: at a modal length of 1, a run shortened by one frame "
              "is 0 frames long, which is not a run at all -- it drops out "
              "of the Counter instead of appearing as a shorter modal "
              "candidate, so the mode cannot move down to register the loss. "
              "10 of 12 nrun-carrying instruments across 5 corpus files "
              "(Zoolook, Commando, Sanxion, Monty on the Run, One Man and "
              "his Droid, -t 180) sit at a modal noise run of <=2 frames on "
              "BOTH sides -- v0.5.483, HEAD 50a6178. Also blind to a "
              "latched waveform SELECT with no gate: it reads "
              "$D404's NOISE bit AND GATE bit together, not NOISE alone -- Confuzion's lead "
              "holds noise-select across many notes, and gate-blind that "
              "reads as one run touching both window edges (dropped, 0 "
              "shared instruments); gate-AND'd it reads 486 per-note runs "
              "(7542 frames) against ours' 485 (7533), 2 of 2 paired, "
              "nrun 1.0 -- v0.5.482, HEAD 760f401, -t 180. Declines (`-`) "
              "a file whose only noise is runs the window cut, and records "
              "the cut runs and frames per side so the `-` says why. "
              "**A RUN CUT ONLY AT THE RIGHT EDGE STAYS EXCLUDED BY DESIGN**, "
              "not counted as a lower-bound length: over the 89 originals at "
              "-t 180, 9 end the window inside a gated noise run and every "
              "one is a 1-2 frame drum tick cut mid-tick, with no instrument "
              "seen ONLY in such a run, so a lower bound would add truncated "
              "lengths to a modal comparison and recover nothing. Confuzion's "
              "voice 2 latch after ~305 s is gate-off (`$80`), which the edge "
              "rule never sees at any width -- v0.5.494, HEAD 1dde44a "
              "(`C:/t/confuzion-style-permanent-no/census180.txt`). "
              "**The gate-AND is blind to noise sounded under a CLOSED "
              "gate**: Kentilla, Proteus and Warhawk write each drum burst "
              "`$80` one frame after the `$41` attack (430 / 1647 / 1468 "
              "original noise frames, none gated) while ours plays it `$81`, "
              "so 0 instruments pair with 0 edge runs -- the row records the "
              "audible gate-off runs and frames per side "
              "(`noise_run_*_gate_off_runs` / `_frames`) -- v0.5.493, HEAD "
              "57c086e, -t 180. **Rescued by a fallback, only where the "
              "gate-AND pairs no key:** the column is then re-read from "
              "AUDIBLE noise runs (gate open or inside the release the last "
              "gate drop latched) and the row carries "
              "`noise_run_audible_fallback` True; a file the gate-AND already "
              "pairs is read exactly as before (the same predicate applied "
              "to every file moved 35 of 89 and was refused as the primary "
              "reading). "
              "**Separately: gate-AND'd, two consecutive noise notes do "
              "NOT concatenate into one run** -- the gate drops between "
              "untied notes even when both select noise, so a run's length "
              "is never inflated by a second attack landing inside it. "
              "Measured on Rasputin.sid (three noise ADSR pairs, decimal "
              "1539/2569/2570), -t 180, -m1: 601 total runs, 0 with an "
              "attack inside them -- HEAD 04fdcb5 (v0.5.488, uncommitted)"),
    # Note *length*, which CLAUDE.md has recorded as unmeasured for most of
    # this project's life. `nrun` compares noise runs and is silent about a
    # pitched note; `tail` reads the envelope after the gate closes, not how
    # long the waveform stayed. This reads the frames a note keeps a waveform
    # selected within its own slot -- see `sound_runs`, and read
    # `sound_run_delta` beside it while the agreement is zero.
    # `--hold-census` says what the disagreements are made of, and the answer
    # is mostly not note length. **RE-CENSUSED AT `-t 180` AT v0.5.460 -- the
    # 432-instrument figures this comment used to carry (211 fetch, 117 slot,
    # residue nine) were taken at `-t 60` and are HISTORY.** Over **818
    # instruments in 88 files**:
    #
    #     match 280 (34.2%)   fetch 399 (48.8%)   slot 131 (16.0%)
    #     thin 2   sparse 1   gap 0   short 1   long 4
    #
    # So the residue that is ACTUALLY about note length is **five of 818**, and
    # `fetch` -- a real defect, and one this repo has an open task for -- is
    # nearly half.
    #
    # **WHAT THE COLUMN'S NUMBER DOES NOT MEAN, because the census invites the
    # misreading it exists to prevent.** `hold` reads 34.2% here, and that is
    # NOT "65.8% of instruments have a note-length defect". The column asks a
    # factual question -- do the notes sound for as many frames? -- and counts
    # exact matches; the census answers WHY NOT, and says of `slot`, `sparse`,
    # `thin` and `gap` that they are not length differences at all. Those four
    # are 134 of the 818, so a reader who takes every miss for a defect
    # over-counts by 16 points: the same number, re-based on matches plus
    # documented non-defects, is **50.6%**.
    #
    # **THE COLUMN IS NOT CHANGED TO EXCLUDE THEM, and that is deliberate.**
    # `sound_run_agreement` is element 6 of the state tuple `presets.play()`
    # builds, so it is one of `fidelity_better`'s acceptance terms: re-basing
    # it re-opens every per-song decision the search has made, and would need
    # the eight-toggle walk re-run and diffed before anything could be trusted.
    # `tests/test_hold_census.py` pins the pair on purpose --
    # `test_the_population_is_the_columns_denominator` and
    # `test_the_match_count_is_the_columns_numerator` -- so the census and the
    # column cannot drift apart. Attribution belongs in the census; the column
    # measures agreement. See `classify_hold` and section 7.xxxx.
    Dimension("sound_run_agreement", "hold", ("$D404",), "fraction",
              "instruments whose notes sound for as many frames as the "
              "original's -- **blind to the deficit it measures above `-S3`**, "
              "because that deficit is a fixed number of play *calls* and a "
              "call is a quarter-frame at `-S4`. The -1 it reads on every file "
              "is the `$09` firstwave frame sitting below $10 and breaking the "
              "run, not a short note; `gate` counts that same frame's gate bit "
              "as a surplus, which is why the two report opposite signs. "
              "**`(ceiling)` marks a fetch-only song** -- every instrument it "
              "misses is `hold_census`'s `fetch` kind: one frame short in an "
              "unchanged slot because the last frame of each of our notes is "
              "the firstwave `$09` (TEST+gate, no waveform nibble), which "
              "`hold` does not count as held (`gatetimer & $3f` calls early, "
              "`player.s:1090-1098`, a call a frame at `-S1`). It is a "
              "ceiling only where nothing is spent on it: "
              "`gate_off_firstwave_instruments` moves it (Hunter_Patrol, "
              "Lightforce, Last_V8_C128_version and Las_Vegas_Video_Poker "
              "went 0% -> 100% at v0.5.663), and `holdnf` is the figure "
              "graded; the songs are listed under *Fetch-only songs* below "
              "the table. **`(modal)` marks a modal tie** -- every "
              "instrument it misses is `slot`/`short`/`long`/`gap`/`thin` "
              "and each has its own `holdn` of at least .98, so `hold`'s "
              "mode flipped on near-equal bins and `holdn` is the figure "
              "graded (needs `--hold-census`; listed under *Modal-tie "
              "songs*). An "
              "instrument `--cut-release` splits across two of our keys is "
              "read whole: ours is the notes that strike where its original "
              "notes do (`hold_populations`), not the half that kept the key"),
    # `hold` with the fetch frame forgiven. `hold` is left exactly as it was
    # (it is a `fidelity_better` acceptance term and every quoted figure
    # stays comparable); this one reads `hold_census`'s kinds, so it can
    # never drift from the census. See `sound_run_agreement_nofetch`.
    Dimension("sound_run_agreement_nofetch", "holdnf", ("$D404",), "fraction",
              "`hold`, but an instrument one frame short in an unchanged "
              "slot (`hold_census`'s `fetch` kind -- Goattracker's next-note "
              "fetch) counts as matching, so a 0% in `hold` that is all fetch "
              "reads high here and what is left is a real note-length or "
              "slot difference. **Blind to a one-frame fetch difference by "
              "construction** -- do not use it to judge `--no-test-restart`; "
              "`hold` is the column for that. Equals `hold` where the census "
              "finds no `fetch` instrument"),
    # `hold` read note by note rather than by mode. `hold` stays as it was (a
    # `fidelity_better` acceptance term); this is a reading column beside it.
    Dimension("holdn", "holdn", ("$D404",), "fraction",
              "share of the original's notes, under instruments both sides "
              "sound, that ours holds for the same number of frames (within "
              "one frame), each paired to the nearest attack of ours on the "
              "same voice within 12 frames, one to one. `hold` compares the "
              "MODE of each instrument's held lengths, so on a key with two "
              "or three near-equal bins a frame of jitter flips the winner "
              "and scores an instrument 0 although its notes agree (Wiz "
              "`$0909`: mode 12 against 36); this does not. A note the "
              "original plays that ours has no attack near counts as a miss. "
              "**Counts notes, not instruments**, so one long instrument "
              "dominates, and `held` still stops at the first hole in a note "
              "(a `gap` instrument reads low). Does not ask about the slot: "
              "a note as long as the room it is given agrees even when the "
              "room differs"),
    # The column that sees a mechanism emitted one frame out of phase. `wave`
    # averages 3000 frames, so a wrong opening on a 43-note instrument is a
    # rounding error in it; `nrun` compares run lengths and is position-
    # independent by design, so a run that is right but a frame early scores
    # perfect. Both read $D404 and neither could see that two emitters opened
    # on the effect where the player opens on the record's own waveform.
    Dimension("onset_agreement", "onset", ("$D404",), "fraction",
              "instruments whose notes open on the original's waveforms"),
    # The column for the offset `onset_agreement` cancels. That one reads each
    # side at its own attack, so a conversion whose every onset is a frame late
    # reads 1.000 there; this one shifts by `startup_lag` and asks whether ours
    # land on the same frame.
    Dimension("onset_timing", "otime", ("$D404",), "fraction",
              "notes whose attack lands on the original's frame, once the startup lag is taken out"),
    # What happens after the gate closes. `adsr` compares the pair while the
    # note plays and agrees; both sides also gate off on the same frame, so
    # $D404 says nothing either. See `release_tails`.
    Dimension("release_tail_agreement", "tail", ("$D405/$D406",), "fraction",
              "instruments whose notes end with the original's release"),
    Dimension("pulse", "pul", ("$D402/$D403",), "count",
              "frames on which the duty cycle moved (under `--vice` the dump sign-extends a low byte >= $80 into an $FF high byte; `vicetrace.parse` repairs it by continuity)",
              source="our_pulse_changes"),
    # `pspan` is to `pul` what `cut` is to `filt`, and for the identical
    # reason. A count says whether the duty cycle moves at all; it cannot say
    # whether it goes anywhere, and it reads a sweep taken in finer steps as
    # more movement. v0.5.174 is exactly that case -- a Goattracker pulse speed
    # is a signed byte, so a player step of 224 a frame comes out as 127 twice,
    # and `pul` went from 3/236 to 338/236 on 5_Title_Tunes for a sweep that
    # covers slightly *less* of the band than the original's.
    Dimension("pulse_span", "pspan", ("$D402/$D403",), "ratio",
              "how wide a band the duty cycle covers, over the original's (under `--vice` the dump sign-extends a low byte >= $80 into an $FF high byte; `vicetrace.parse` repairs it by continuity)"),
    # `pphase` is to `pspan` what `pspan` is to `pul`, one question further
    # out: a count says whether the duty cycle moves, a span says how far it
    # gets, and NEITHER says where in the band a note opens. The player's
    # accumulator free-runs and is never reseeded at a note, so its notes open
    # all over the sweep; Goattracker reloads the pulse pointer from the
    # instrument, so every one of ours opens on the record's own width. Both
    # sweeps can be the right SIZE and still sound unlike each other, and on
    # 5_Title_Tunes they are: instrument 5's per-note travel is 0.83x of the
    # original's (instrmap's own table) while it opens on 1 bucket against 5.
    # Restricted to the voices whose original opens on more than one bucket --
    # see pulse_compare -- because a voice with a fixed width has no phase to
    # reproduce and would score a free 1.00.
    Dimension("pulse_phase", "pphase", ("$D402/$D403",), "ratio",
              "distinct duty cycles a note opens on, over the original's"),
    # `poff` is the first pulse column that follows a note AFTER it opens.
    # `pspan` is a whole-song band, `pphase` counts opening points, and
    # neither can say whether a sweep that starts in the right place goes at
    # the right rate: a conversion sweeping a quarter as fast reads 1.00x on
    # both. This reads each instrument's displacement from its opening width at
    # each frame offset from the attack (up to 16), per note from its own
    # attack, so the sweep's global phase and the packed player's latency are
    # both out of it. See `pulse_offset_compare` for what it ignores (opening
    # point, direction) and what it declines (static instruments, unpaired
    # instruments), recorded per side in the JSON.
    Dimension("pulse_offset", "poff", ("$D402/$D403",), "fraction",
              "pulse-width travel at each frame offset from the attack, per "
              "instrument, ours against the original's"),
    # The filter is two dimensions because it is two questions, and one of
    # them is not a count: `filt` is whether we filter at all, `cut` is
    # whether the cutoff then moves as far as the original's. A count reads
    # the same for a sweep taken in finer steps and one that runs three times
    # too far, which is exactly the pair v0.5.72's first reader confused.
    Dimension("filtered", "filt", ("$D417", "$D418"), "count",
              "frames with a voice routed into the filter and a passband "
              "selected", source="our_filtered_frames"),
    Dimension("cutoff_sweep", "cut", ("$D415/$D416",), "ratio",
              "how far the cutoff travels, over the original's travel"),
    # `cfrm` is the cutoff VALUE where `cut` is its travel. A sweep that goes
    # as far as the original's through a different band, or at a different
    # moment, is 1.00x on `cut`; frame by frame it is not. Taken on the frames
    # the ORIGINAL routes a voice through the filter, lag-aligned like `band`:
    # a frame ours does not filter scores 0 (a dropped filter), a frame only
    # ours filters is declined and counted (`filt`'s and `band`'s), both per
    # side in the JSON. `-` on --vice rows (no lag) and where the original
    # never filters.
    Dimension("cutoff_frame", "cfrm", ("$D415/$D416", "$D417", "$D418"),
              "fraction",
              "the cutoff value frame for frame on the original's filtered frames, lag-aligned"),
    # `filt` counts a filtered frame under ANY passband, so filtering on the
    # right frames through the wrong output (bandpass for lowpass) reads 1.00x.
    # This is the share of the frames either side filters on which both do,
    # under the same $D418 bits 4-6, lag-aligned like `wave`. Ignores cutoff,
    # resonance, voice routing and volume. `-` on --vice rows (no lag).
    Dimension("passband_agree", "band", ("$D417", "$D418"), "fraction",
              "share of frames either side filters on which both select the "
              "same passband"),
    # `band` aligns on ONE global startup lag, so a drum blip right inside its
    # note is charged for every note whose onset sits off the lag (Pandora and
    # Trans-Atlantic match the original within the note and score 0.88/0.85
    # on `band`). This counts each side's pure band-pass frames from its OWN
    # last attack on a routed voice and compares the two offset histograms
    # (sum min / sum max): no alignment, so it reads the blip's place in the
    # note and nothing about where the note landed. Pure BP only ($D418 bits
    # 4-6 == 2); `-` when neither side has an anchored BP frame.
    Dimension("passband_note", "bnote", ("$D417", "$D418"), "fraction",
              "share of band-pass frames, counted from the last attack, "
              "that either side has at an offset both have"),
    # **The first column here that measures *when* rather than *what*.** Every
    # dimension above compares content at aligned frames; none of them can see
    # two copies of the right music parting company, and this report said so
    # in its own "What this does not say" for the whole of its life.
    #
    # `--pace` was the answer to the tempo half of that and is structurally
    # blind to the rest: it averages gap ratios, a Goattracker row is a whole
    # number of play calls, so a row wrong by a *fraction* of a frame is zero
    # on most gaps and one whole frame on the occasional one -- an expected
    # ratio of exactly 1.000. Powerplay reads `median 1.000, IQR 0.980-1.000
    # over 348 gaps` while its notes arrive 24 frames early. Integrating sees
    # it; averaging cannot.
    #
    # Reads the pitch registers because its input is difflib-matched note
    # *onsets*, which is what `melody` is built from -- but it uses their
    # frame positions, which `melody` discards. A file can therefore score
    # 100% melody and drift badly, and 17 of them do.
    # The listener's rule, and the only column here that is about the
    # tune's LENGTH rather than its content. Every other dimension is
    # satisfied by a conversion that plays the right music at the right
    # speed forever -- Action Biker reads drift +0.0 and retrig 1.00 at
    # three times the original's length. `-` means the original does not
    # stop inside the window, so there is no ending to match, OR ours is
    # still playing with too little window left to prove a surplus. See
    # length_compare: not-measured is reported as not-measured.
    Dimension("length_delta", "len", _PITCH_REGS, "ratio",
              "seconds ours runs past the original's ending"),
    # **Beside `len` because it is the same measurement read the other way**:
    # `len` asks whether we stop where the original stops, and this asks how
    # much of the original the window saw at all. A row at 25% is describing
    # the first quarter of a tune, and every column above it should be read as
    # a statement about that quarter. A `-` means the length probe could not
    # place the original's ending either way. Where the original outlasts the
    # probe entirely the figure is an UPPER bound -- `window_coverage_bounded`
    # marks those rows -- because all that is known is that the tune runs past
    # `--length-probe` times the window.
    Dimension("window_coverage", "cov", _PITCH_REGS, "fraction",
              "share of the original's own length this window contained"),
    Dimension("drift_per_1000", "drift", _PITCH_REGS, "ratio",
              "frames of lead (negative) or lag we accumulate per 1000, from "
              "a Theil-Sen fit over matched onsets -- **the startup lag is "
              "the fit's intercept**, so unlike every column above it needs "
              "no lag correction"),
    # THE FIRST TWO COLUMNS IN THIS REGISTRY THAT ARE NOT COMPUTED FROM A SID
    # REGISTER AT ALL. Everything above reads siddump; these read the WAV
    # `sidplayfp` renders from each side, which is why their `reads` is the
    # AUDIO sentinel rather than an address. That also means the calibration
    # in docs/SOUND-CALIBRATION.md governs how much they can be trusted --
    # and at v0.5.453 it reports `pass: false`, so read the blind spot in the
    # `aud` description below as a live warning rather than boilerplate.
    # Needs `--vice`: a once-per-frame trace cannot see a toggle inside a frame.
    Dimension("octave_split", "osplit", ("$D400/$D401",), "count",
              "frames where a voice holds exactly two frequencies an octave "
              "(or 2, 3 octaves: ratio 2^k, k <= 3) apart, the rarer on >= "
              "120 of the frame's 312 rasterlines -- "
              "the 100 Hz trill a per-call two-entry wavetable loop makes at "
              "`-S2` and siddump reads as one steady tone. Only under "
              "`--vice` (`-` otherwise); ours/original, `!` where the "
              "original never does it. Needs a value change in the frame "
              "beside the octave split, so the original's own once-a-frame "
              "toggle is not counted. **BLIND**: the dump sign-extends a "
              "low byte >= $80, so a damaged member is read only where "
              "siddump saw the same value on that side (within one frame, one "
              "high byte for that low byte, which may itself be $FF: a slide "
              "past $FF80 is read as the value it is); a pair with a damaged "
              "member neither siddump's per-frame trace nor, on our side at "
              "`-m>1`, its per-call trace (`vice_oracle_repair`) named is "
              "refused (read as blind) "
              "UNLESS its low byte refutes an octave -- no high byte makes "
              "it one -- when it is counted as no octave rather than blind "
              "(a low-byte match proves nothing and stays blind); and a trill "
              "across more than two values or a non-octave interval is not "
              "counted. **WINDOW**: Monty_on_the_Run's and Devils_Galop's "
              "octave arps first play at frame ~1818 and Warhawk's at ~2080, "
              "so a run shorter than `-t 45` (2250 frames) reads their 0 as "
              "\"not reached\" -- see `octave_window_frames` and "
              "`octave_first_frame`. The frames of that shape "
              "the dump could not read are counted, not lost: `(blind "
              "ours/orig)` beside the count. **BLIND BY GEOMETRY**: at an odd "
              "calls-per-frame n the rarer value holds `min(w+(n-1)/2*L, "
              "(n+1)/2*L-w)` lines (L=312/n, w the measured write phase; 156 "
              "at even n); a side whose median is under 120 is marked "
              "`(floor ours)` / `(floor orig)` -- its 0 is the column's "
              "limit, not the file's", source="our_octave_split_frames"),
    Dimension("aud", "aud", (AUDIO,), "fraction",
              "per-frame agreement of the rendered sound's log-mel spectrum, "
              "level removed -- timbre, filter, envelope shape. Absent unless "
              "the run was taken with --sound; both-silent frames carry no "
              "weight; it rises when events are removed, so read it beside "
              "the attack counts. **BLIND TO A CLOCK**: a per-frame "
              "timbre/level agreement does not see a wrong tempo -- the "
              "3b091c0 tempo fix moved `drift` by ~250/1000 on Human_Race "
              "and Rasputin and this column by -0.005 and +0.004, under its "
              "0.0077 floor (v0.5.493, 60 s prefix) -- so "
              "read `len` and `drift` for a clock, never this; "
              "sound_calibrate.py validates this "
              "column on STRUCTURAL fixes only (KNOWN_BAD) and its clock "
              "fixes on `len`/`drift` (CLOCK_KNOWN_BAD). **A CORRECT FIX CAN "
              "READ WORSE HERE**, because a per-frame agreement falls when a "
              "fix unmasks a defect the old behaviour hid (CLAUDE.md's "
              "Human_Race case, where the right clock cost melody 65 -> 56%). "
              "**A ONE-FRAME DRUM PITCH FIX IS BELOW ITS FLOOR**: aud credits a noise "
              "pitch only where the percussion event lands on the same frame on both "
              "sides, so a one-frame tick's pitch fix is capped near 0.001-0.003 over "
              "60 s against the 0.0077 floor (Monty 0.5.394 -> 0.5.395, evidence "
              "C:/t/monty-drum-aud/classes.txt); read `our_noise_pitch` for it, not this"),
    Dimension("loud", "loud", (AUDIO,), "fraction",
              "per-frame agreement of the rendered loudness envelope -- the "
              "first column that reads the master-volume nibble; `loud_ratio` "
              "in --json is our overall level over the original's. **BLIND "
              "TO A CLOCK**, as `aud` is: a level envelope at the wrong tempo "
              "is still the right level frame for frame; read `len` and "
              "`drift` for that"),
    # Not a register either: the call rate is in the PSID header and the CIA
    # stub, which siddump ignores on both sides (siddump.c:309/325) -- so
    # until this column a CIA-timed original packed on the VBI (Confuzion,
    # Human_Race, 1.1969x slow) read melody 100% and drift +0.0.
    # The register-side twin of `loud`/`loud_ratio`: a `vol` finding predicts
    # a `loud_ratio` (Mega_Apocalypse and Pygmies_Revenge hold $8, 15/8 =
    # 1.875 against loud_ratio 1.94/1.80). Read `vol_informative` for the
    # population: 75 of 95 originals sit at $F and read 100% by construction.
    Dimension("vol", "vol", ("$D418",), "fraction",
              "share of lag-aligned frames on which the $D418 low nibble "
              "(master volume) is equal. **END-OF-FRAME BLIND**: siddump "
              "keeps the register's state at the end of the play call, so a "
              "digi engine that drives $D418 inside the frame reads as the "
              "level of its last write (After_8, Rikky: `$0` throughout) and "
              "not as a volume. `vol_ratio` in --json is our modal nibble "
              "over the original's, comparable to `loud_ratio`; "
              "`vol_informative` marks the files where either side leaves $F"),
    # $D404's bits 1-3. `wave` masks them (`& $F0`), so a conversion that drops
    # a ring modulation or a sync read 100% there. Ring is on in 44 originals,
    # sync in 26, test in 14 (any voice, census 2026-10-24).
    Dimension("sync", "sync", ("$D404",), "ratio",
              "frames with the sync bit (bit 1) set, ours over the original's "
              "(`orig_sync_frames`/`our_sync_frames` in --json); `-` where the "
              "original never syncs, so a file that does not use it is not "
              "scored as one that keeps it. Below 1.00 is sync we lost"),
    Dimension("ring", "ring", ("$D404",), "ratio",
              "frames with the ring-mod bit (bit 2) set, ours over the "
              "original's; `-` where the original has none. Below 1.00 is a "
              "ring modulation we lost, which `wave` (`& $F0`) cannot see"),
    Dimension("pitch_cents_agreement", "cents", _PITCH_REGS, "fraction",
              "share of the frames BOTH sides sound (audible envelope, a "
              "waveform selected, not noise, test bit clear, non-zero "
              "frequency) on which the $D400/$D401 registers are within "
              f"{PITCH_CENTS_TOLERANCE:.0f} cents, at the row's startup lag. The only "
              "per-FRAME pitch comparison: `vib`/`depth`/`bend`/`travel` are "
              "whole-song totals and `melody` names one pitch an attack, so a "
              "note held flat reads 100% on all of them. Frames either side "
              "declines are not charged and are counted per side and reason "
              "in `pitch_cents_declined`. One sample a frame, so blind to a "
              "sub-frame difference, and not computed under --vice. A tune "
              "tuned off the semitone grid reads low on every frame, "
              "because the registers really differ. **BLIND TO ANY ERROR "
              "UNDER THE TOLERANCE, VIBRATO INCLUDED** (Commando reads the "
              "same with its vibrato off), and lag-sensitive: read a drop at "
              "the neighbouring lags"),
    Dimension("ctrl", "ctrl", ("$D404",), "fraction",
              "bitwise agreement of $D404 bits 1-3 (sync, ring, test) over the "
              "lag-aligned frames on which either side sets one. The `$09` "
              "firstwave frame opening each of our notes is not charged as a "
              "test bit; a test bit the original sets always is. Under "
              "`no_test_restart` our firstwave is a full `$FF`-shaped byte and "
              "is charged"),
    # $D417 split. `band` reads only that SOME voice is routed and which
    # passband is selected, so a resonance nobody reproduces and a filter
    # routed through the wrong voice both read 100% there.
    Dimension("res", "res", ("$D417",), "fraction",
              "share of the frames either side filters (a voice routed AND a "
              "passband selected) on which the $D417 high nibble -- the "
              "resonance -- is equal, lag-aligned. Frames on which neither "
              "side filters are not counted; `-` where neither side ever "
              "filters. Resonance is what `band` ignores"),
    Dimension("route", "route", ("$D417",), "fraction",
              "per-voice agreement of $D417 bits 0-2 (which voices are routed "
              "into the filter) over the same frames as `res`: voices both "
              "route over voices either routes, so routing the wrong voice "
              "scores 0.0 here while `band` reads 100%. `-` where neither side ever filters"),
    Dimension("call_rate", "rate", ("PSID speed field, CIA timer A",), "ratio",
              "how fast our subtune ticks against the original's on PAL, "
              "from the two headers and gt2reloc's CIA stub "
              "(`call_rate.py`): 1.00 is right, below it we play slow. `-` "
              "where the original's header does not hold its rate (RSID, "
              "NTSC-only, or a CIA tune whose timer write is unread)"),
)


def dimensions_present(row: dict) -> list[str]:
    """The dimensions this row actually compared.

    Not every measured row compares every dimension: a file whose voices never
    select a waveform has `wave` None, and a row that did not convert compares
    nothing at all. Recorded per row so a run can say what it covered rather
    than what it intended to cover.
    """
    return [d.key for d in DIMENSIONS if d.value(row) is not None]


def registers_read(keys) -> set[str]:
    got = set(keys)
    return {r for d in DIMENSIONS if d.key in got for r in d.reads}


def registers_unread(keys) -> list[tuple[str, str]]:
    """The SID registers no dimension in `keys` is computed from.

    This is the list a change has to land in to be invisible here, and it is
    where v0.5.71's envelope fix, v0.5.72's filter and v0.5.73's pulse-width
    sweep all landed.
    """
    seen = registers_read(keys)
    return [(reg, what) for reg, what in SID_REGISTERS if reg not in seen]


# --------------------------------------------------------------------------
# optional SIDM2 stages
# --------------------------------------------------------------------------
def sidm2_register(orig: Path, ours: Path, seconds: int,
                   root: str = SIDM2_ROOT) -> dict:
    """validate_sid_accuracy.py -- frame-exact register comparison.

    Run with SIDM2's root as the working directory: it resolves
    tools/siddump.exe relatively, and writes its HTML report into the cwd.
    """
    script = Path(root) / "scripts" / "validate_sid_accuracy.py"
    if not script.exists():
        return {"error": f"not found: {script}"}
    proc = subprocess.run(
        [sys.executable, "scripts/validate_sid_accuracy.py", str(orig), str(ours),
         "--duration", str(seconds)],
        cwd=root, capture_output=True, text=True, timeout=600,
        stdin=subprocess.DEVNULL)
    out = proc.stdout + proc.stderr
    got = {}
    for label, key in (("Overall Accuracy", "overall"),
                       ("Per-Frame Accuracy", "per_frame"),
                       ("Filter Accuracy", "filter")):
        m = re.search(rf"{label}:\s+([\d.]+)%", out)
        if m:
            got[key] = float(m.group(1))
    if not got:
        got["error"] = out.strip().splitlines()[-1] if out.strip() else "no output"
    return got


def sidm2_audio(orig: Path, ours: Path, seconds: int,
                root: str = SIDM2_ROOT) -> dict:
    """audio_tightness_tool.py -- onset-aligned audio comparison."""
    script = Path(root) / "pyscript" / "audio_tightness_tool.py"
    if not script.exists():
        return {"error": f"not found: {script}"}
    proc = subprocess.run(
        [sys.executable, "pyscript/audio_tightness_tool.py", str(orig), str(ours),
         "--seconds", str(seconds), "--no-html"],
        cwd=root, capture_output=True, text=True, timeout=900,
        stdin=subprocess.DEVNULL)
    out = proc.stdout + proc.stderr
    got = {}
    # Take the tool's *jitter* block, not its raw delta block: it says so
    # itself ("offset removed; THIS is the tightness measure"). A constant
    # offset is expected here -- our tempo is knowingly wrong -- so the raw
    # delta would report that and nothing else.
    for pat, key in ((r"Orig onsets:\s+(\d+)", "orig_onsets"),
                     (r"Driver onsets:\s+(\d+)", "our_onsets"),
                     (r"Matched:\s+(\d+)", "matched_onsets"),
                     (r"SYSTEMATIC OFFSET \(median delta\):\s*([+-]?[\d.]+)",
                      "systematic_offset_ms"),
                     (r"jitter \(ms\):\s*mean\s*([+-]?[\d.]+)", "jitter_mean_ms"),
                     (r"jitter \(ms\):\s*mean\s*[+-]?[\d.]+\s+median\s*([+-]?[\d.]+)",
                      "jitter_median_ms"),
                     (r"Loose \(\|jitter\|[^)]*\):\s*(\d+)", "loose_onsets")):
        m = re.search(pat, out)
        if m:
            got[key] = float(m.group(1))
    if not got:
        tail = out.strip().splitlines()
        got["error"] = tail[-1] if tail else "no output"
    return got


# --------------------------------------------------------------------------
# driver
# --------------------------------------------------------------------------
# Options convert() takes that are not booleans read from the `always` block:
# three per-song shaping values, the two named differently in the JSON, and the
# packing factor, which belongs to gt2reloc rather than to the conversion.
_PER_SONG_OPTS = ("max_rows", "pack", "prune", "dedup",
                  "real_firstwave_instruments", "hard_restart_frames",
                  "gate_off_firstwave_instruments")
_RENAMED_OPTS = {"fmt": "format"}
_NOT_CONVERT_OPTS = ("gt2reloc", "multiplier")


def _wants_int(annotation) -> bool:
    """True if a convert() parameter's own annotation names int, not bool.

    bool is a subclass of int, so an isinstance check on a *value* cannot
    separate `hard_restart_frames: int | None` from `slides: bool` -- both
    would accept an int. The signature's annotation can: every bool option
    convert() takes is spelled exactly `bool`, never a union that also
    contains it, so "int appears, bool does not" reads the same distinction
    the signature already draws, for both a bare `int` and a `int | None`.
    """
    if annotation is int:
        return True
    args = typing.get_args(annotation)
    return int in args and bool not in args


def _convert_options() -> tuple:
    """Every keyword convert() accepts, minus the inputs that are not options.

    Derived rather than listed. The hand-maintained version shipped two
    features dead -- `--slides` (AUDIT.md's first verified defect) and
    `--filter`, which v0.5.72 wired into convert() and README while every
    measurement still ran with it off. A list in a third place is a third place
    to forget. test_preset_passthrough.py fails if this stops covering
    convert().
    """
    params = inspect.signature(convert).parameters
    return tuple(n for n in params if n not in ("sid_path", "log"))


def stopped_at(voices, seconds: int) -> float | None:
    """The second this side's music STOPS, or None if it is still playing.

    `original_ended` asks the same question of the original and answers with a
    comparison WINDOW; this answers with the second itself, and asks it of
    either side, so the two can be compared. The silence test is the same one
    and deliberately so -- a rest is not an ending, so the trailing quiet has
    to exceed twice the tune's own largest gap between attacks and five
    seconds outright before it counts as over.
    """
    frames = [f for v in voices for f in v.attack_frames]
    if not frames:
        return None
    window = seconds * 50
    last = max(frames)
    ordered = sorted(frames)
    gaps = [b - a for a, b in zip(ordered, ordered[1:])]
    biggest = max(gaps) if gaps else 0
    if window - last <= max(2 * biggest, 5 * 50):
        return None                 # still playing when the window ran out
    return last / 50.0


def length_compare(orig, ours, seconds: int) -> dict:
    """Does our conversion END where the original ends, within +-5 seconds?

    A listener's rule and a CLAUDE.md invariant, and until this NO column
    enforced it. `drift`, `retrig` and `--pace` all measure the rate of a ROW
    and are every one of them satisfied by a conversion that plays the right
    music at the right speed **forever**: Action Biker reads `drift +0.0` and
    `retrig 1.00` while running three times too long. The cause is a property
    of the target format -- Hubbard's `$FE` means *tune ended*, a Goattracker
    orderlist cannot say it, and `--legal-restart` turns it into a restart at
    position 0 -- so the surplus is real music the original never plays.

    **THE COLUMN'S BLINDNESS IS THE POINT OF ITS DESIGN.** Our side loops, so
    where it does not stop inside the window all we know is a LOWER BOUND on
    how long it runs: `seconds - orig`. That bound is only worth reporting when
    it already exceeds the tolerance. Action Biker is the case that forces
    this -- its original's last attack is at 59.54 s and the report's window is
    60 s, so the window ends where the tune does and the surplus is entirely
    outside it. Scoring that as a pass would be a lie of exactly the kind this
    repo keeps catching, so it reports `-` instead: not measured, rather than
    measured and fine.

    Returns `length_delta` in seconds, ours minus the original's, positive
    where we run long; `length_bounded` when our side never stopped, so the
    delta is a floor and the true figure is worse.
    """
    o = stopped_at(orig, seconds)
    if o is None:
        # The original does not stop inside the window, so there is no ending
        # for ours to match and the rule does not apply to this row.
        return {}
    u = stopped_at(ours, seconds)
    if u is not None:
        return {"orig_ends_at": round(o, 2), "ours_ends_at": round(u, 2),
                "length_delta": round(u - o, 2), "length_bounded": False}
    floor = seconds - o
    if floor <= LENGTH_TOLERANCE:
        # Still playing, but the window leaves no room to prove a surplus.
        return {"orig_ends_at": round(o, 2), "ours_ends_at": None,
                "length_delta": None, "length_bounded": True}
    return {"orig_ends_at": round(o, 2), "ours_ends_at": None,
            "length_delta": round(floor, 2), "length_bounded": True}


# The listener's rule, in seconds. "The original and the H2G should have the
# same length +- 5 seconds."
LENGTH_TOLERANCE = 5.0
# How much longer than the run's window to look when the original is still
# sounding at the edge. It was 3 until v0.5.416, chosen against Action Biker
# alone: its original ends at 59.54s and ours loops with a period of 61.44s, so
# anything above 2x separates them. That reasoning was sound and the number was
# too small, which a census over the whole corpus settled -- 83 originals traced
# at four windows and reduced with `stopped_at`, the same function the column
# uses:
#
#       window     originals that STOP
#         60 s       2
#        180 s       6      <- what the report reached at factor 3
#        600 s      14
#       1800 s      14      <- saturated; a wider window finds nothing more
#
# So 10 rather than 3, and 10 rather than 30 because the set SATURATES at 600s:
# tripling the window again adds not one file. The eight it buys are Confuzion
# (305.08s), Flash_Gordon (374.96), Food_Feud (245.40), Knucklebusters (195.44),
# Rock_Tells_the_Tale (380.84), Saboteur_II (249.18), Sanxion (336.98) and
# Zoolook (259.22).
#
# COST WAS NEVER THE CONSTRAINT and that is worth stating, because "probe
# further" reads expensive: a 600s siddump of one original takes 0.25s, and the
# whole 83-file four-window census above ran in 119 seconds. The probe also
# traces OUR side only when the original turns out to end, so the long second
# trace falls on 14 files rather than 83.
#
# **AND 14 IS THE CEILING, NOT A STAGING POST.** The other 69 originals do not
# stop within half an hour -- they loop, so there is no ending for ours to
# match and the rule is INAPPLICABLE to them rather than unmeasured. A file
# whose original outlasts the probe still reads `-`, which remains the column
# declining to score what it cannot see rather than passing it.
LENGTH_PROBE_FACTOR = 10


def original_ended(orig, seconds: int) -> int | None:
    """Seconds to compare, when the original's subtune ends inside the window.

    Hubbard's `$FE` track byte means *tune ended*. A Goattracker orderlist has
    no way to say that -- `--legal-restart` turns it into a restart at position
    0, which is what makes the file packable at all -- so where the original
    stops inside the traced window our conversion plays the tune again, and
    every sequence column is charged for the surplus. That is a property of the
    target format, not of the conversion: Geoff Capes reads `retrig` 3.21 and
    `melody` 49% over 60 s, and `retrig` 1.02 and `melody` 100% over the 17 s
    this rule gives it (its original's last attack is frame 768). Both it and
    Kings of the Beach ingame -- 7.82 and 23% against 1.04 and 98% over 8 s --
    sat in
    the report's *plays something else* bucket on that arithmetic.

    **The test is against the tune's own pacing, not a fixed fraction of the
    window**, because a rest is not an ending: a file that pauses for four
    seconds mid-tune must not be truncated at the pause. The trailing silence
    has to exceed twice the largest gap *between* the original's own attacks,
    and five seconds outright, before the tune counts as over. Human_Race's
    tail of 144 frames against its own gaps stays a full-length row; Geoff
    Capes' 2232 does not.

    Returns the window to use, in whole seconds, or None to leave it alone.
    Truncation can only *remove* our surplus, so it flatters every column it
    touches -- which is why it is gated on the original stopping rather than on
    the two sides disagreeing, and why the row records `original_ends` and the
    report names the files it applied to.
    """
    frames = [f for v in orig for f in v.attack_frames]
    if not frames:
        return None
    window = seconds * 50
    last = max(frames)
    tail = window - last
    ordered = sorted(frames)
    gaps = [b - a for a, b in zip(ordered, ordered[1:])]
    biggest = max(gaps) if gaps else 0
    if tail <= max(2 * biggest, 5 * 50):
        return None
    # One second past the last attack, so the note's own release is inside the
    # window, and never longer than the caller asked for.
    ended = min(seconds, last // 50 + 2)
    return ended if ended >= 5 else None


def window_floor(orig_long, long_seconds: int, seconds: int) -> int | None:
    """`-t` as a FLOOR: the window to trace the register columns over once the
    length probe has placed the original's ending PAST it, or None to keep
    `seconds`.

    `orig_long` is the original traced over the probe's `long_seconds`. The
    ending is read off it through `original_ended` -- the same function and
    the same +1 s margin (`last // 50 + 2`) the shortening branch of
    `_measure` uses in the other direction, so a row's window is one rule
    applied both ways: down to the ending when it falls inside `-t`, up to it
    when the probe finds it beyond. The 8 corpus originals that end between
    180 s and 600 s (Confuzion, Flash_Gordon, Food_Feud, Knucklebusters,
    Rock_Tells_the_Tale, Saboteur_II, Sanxion, Zoolook -- see
    `LENGTH_PROBE_FACTOR`) were scored as prefixes of 47-92% at `-t 180`
    with only the `cov` column admitting it; under the floor each is scored
    whole and reads `cov` 100%.

    Returns None -- nothing changes -- for an original the probe could not
    place (`original_ended` None) and for one whose ending is inside `-t`
    already, which the shortening branch handled before the probe ran. So
    at `-t 180` a file whose `orig_ends_at` <= 180 s is untouched, and the
    artefact's window stays what it was for every row it was right for.
    Never *shortens*: the probe can only widen, the shortening branch can
    only shorten, and `_measure` records which one moved a row
    (`original_ends` / `window_widened_to`) beside the window it settled on
    (`window_seconds`).
    """
    widened = original_ended(orig_long, long_seconds)
    if widened is None or widened <= seconds:
        return None
    return widened


# The longest window a never-ending tune is widened to, in seconds (user,
# 2026-11-29: "a longer window, max 9 minutes"). A cap, not a target: the
# window is the tune's own loop extent (`loop_window`) and this only bounds it.
LOOP_WINDOW_CAP = 540
# A loop's image may land one frame either side of where the first pass put
# it (Bangkok_Knights' period is 19177.5 frames: 19177 and 19178 alternate),
# so a repeat is matched to +-1 frame. Nothing larger: a wider band would let
# a different note's neighbour stand in for the repeat.
_LOOP_JITTER = 1
# Shorter than this is a trill or a held-note retrigger, not a pass of the tune.
_LOOP_MIN_PERIOD = 50


def _voice_loop(pairs: list[tuple[int, str]], horizon: int) -> tuple[int, int] | None:
    """`(start, period)` in frames of one voice's attack list, or None.

    `pairs` is `(frame, note)` for each attack, read off the ORIGINAL's long
    probe trace. A voice loops when, from `start` on, every attack's note
    recurs `period` frames later (within `_LOOP_JITTER`). The candidate
    periods are the gaps from a few early attacks to a later attack of the
    same note; the smallest that holds is taken. Nothing is fitted: a period
    is accepted only if EVERY attack from `start` to the end of the trace
    (less the last 100 frames and the period itself) has its image, so one
    stray note refuses it, and the repeated stretch must span at least two
    periods and cover the second half of the trace. A tune whose period is
    over half the probe (so no repeat is visible) or that is not exactly
    periodic returns None -- an unread extent, never a guess.
    """
    n = len(pairs)
    if n < 8:
        return None
    ordered = sorted(pairs)
    seen = set(ordered)
    cands: set[int] = set()
    for ai in (0, n // 8, n // 4, n // 2):
        f0, n0 = ordered[ai]
        # A repeat lands within the jitter of its period, so the gap between
        # two same-note attacks is the period only to within it: try each.
        cands |= {f - f0 + d for f, nt in ordered if nt == n0
                  for d in range(-_LOOP_JITTER, _LOOP_JITTER + 1)
                  if f - f0 + d >= _LOOP_MIN_PERIOD}
    for period in sorted(cands):
        limit = horizon - period - 100
        start = 0
        for f, nt in reversed([e for e in ordered if e[0] <= limit]):
            if not any((f + period + d, nt) in seen
                       for d in range(-_LOOP_JITTER, _LOOP_JITTER + 1)):
                start = f + 1
                break
        if start > horizon // 2 or start + 2 * period > horizon - 100:
            continue
        return start, period
    return None


def loop_extent(orig_long, long_seconds: int) -> dict | None:
    """How long ONE PASS of a never-ending original is, read off its trace.

    `orig_long` is the original traced over the probe's `long_seconds`. Each
    sounding voice's loop is read by `_voice_loop`; the tune's pass is the
    longest `start + period` over the voices, i.e. the time every voice has
    taken to play its whole orderlist once (the voice that takes longest
    decides). None when ANY sounding voice's loop cannot be read, so a file
    is either measured by its own extent or left at `-t` -- never by a
    constant. Returns `{"frames", "voices"}`, `voices` the per-voice
    `(start, period)` pairs.
    """
    horizon = long_seconds * 50
    voices = []
    for vc in orig_long:
        pairs = list(zip(vc.attack_frames, vc.attacks))
        if not pairs:
            continue
        got = _voice_loop(pairs, horizon)
        if got is None:
            return None
        voices.append(got)
    if not voices:
        return None
    return {"frames": max(s + p for s, p in voices), "voices": voices}


def loop_window(orig_long, long_seconds: int, seconds: int,
                cap: int = LOOP_WINDOW_CAP) -> dict | None:
    """The window a never-ending original is traced over: its own pass, past
    `-t` and no further than `cap`.

    Same +2 s margin as `original_ended` (so the last note's release is
    inside), `-t` stays a floor, and `cap` bounds it. Returns None when the
    extent cannot be read; otherwise `{"extent": seconds of one pass,
    "window": the window to trace (never below `seconds`), "capped": the cap
    bound it}`.
    """
    got = loop_extent(orig_long, long_seconds)
    if got is None:
        return None
    extent = got["frames"] / 50
    want = got["frames"] // 50 + 2
    window = max(seconds, min(cap, want))
    return {"extent": round(extent, 1), "window": window,
            "capped": want > cap}


def traced_window(row: dict) -> int | None:
    """The window this row's register columns were traced over, in seconds.

    `window_seconds` where the row records it; reconstructed for a row saved
    before that key existed -- `original_ends` when the length rule shortened
    it, else the run's own `seconds`. A pre-key row could never have been
    WIDENED, so the reconstruction is exact rather than a guess, and it is
    what lets `settings_mismatch` refuse across a widening against an old
    baseline instead of silently comparing a prefix score to a whole-tune one.
    """
    w = row.get("window_seconds")
    if w is not None:
        return w
    if row.get("original_ends") is not None:
        return row["original_ends"]
    return row.get("seconds")


def shortening_fate(ended: list[dict]) -> str:
    """What became of the files whose comparison window the length rule cut.

    READ OFF THE DATA, NEVER ASSERTED. This clause used to say "the shipped
    `.sng` still plays forever" of every shortened row, which was true while
    the only repair was a restart at position 0 and went false the moment one
    was parked -- at v0.5.431 both shortened corpus rows carry
    `length_bounded` false, i.e. they END. `length_compare` sets that flag
    exactly when our side did not stop inside the long probe, so it is the
    thing to ask.

    A sentence a report asserts about every row is a sentence that can go
    false without anything failing, which is why this is a function with a
    test rather than a string.
    """
    forever = [r for r in ended if r.get("length_bounded")]
    stops = [r for r in ended if not r.get("length_bounded")]
    if forever and stops:
        return (f"**{len(forever)} of them still play forever** and "
                f"{len(stops)} now END, having been parked")
    if forever:
        return "**every one of them still plays forever**"
    return ("**every one of them now ENDS** -- each was parked on a silent "
            "pattern, so the shortening is a measurement necessity here and "
            "nothing more")


def length_rule_failures(rows: list[dict]) -> list[dict]:
    """Rows whose MEASURED length delta actually breaches LENGTH_TOLERANCE.

    `original_ends` marks every row whose comparison WINDOW was shortened by
    `original_ended` -- a different question from whether the rule was
    *broken*. That shortening fires whenever the original stops inside the
    window, whether or not our side also stops close to it: Geoff Capes and
    Kings of the Beach ingame are both in that set and both read `length_delta`
    of +0.16s and +0.92s (see `length_compare`, called before the window
    shrinks), nowhere near the +-5s tolerance. Counting the shortened set as
    failures reported two passing files as a defect queue.

    A row can appear here only if it is also in the shortened set: outside
    it `length_compare` is never called (see `_measure`) and `length_delta`
    is never populated at all -- which is the existing "the column is blind
    past the window edge" caveat, not something this function needs to
    re-derive.
    """
    return [r for r in rows
            if r.get("length_delta") is not None
            and abs(r["length_delta"]) > LENGTH_TOLERANCE]


# Every name `_preset_opts` was asked for that was not a key of a populated
# `songs` block, one entry per call (never reset by a call). The warning below
# is deduplicated per call site by the warnings module, so a loop over the
# corpus shows ONE warning however many files missed; a caller that must say
# how many reads this instead (see `preset_opts_miss_report`).
PRESET_OPTS_MISSES: list[str] = []


def reset_preset_opts_misses() -> None:
    PRESET_OPTS_MISSES.clear()


def preset_opts_miss_report() -> str:
    """One line: `preset-opts misses: TOTAL n` plus each offending name."""
    n = len(PRESET_OPTS_MISSES)
    if not n:
        return "preset-opts misses: TOTAL 0"
    return (f"preset-opts misses: TOTAL {n} -- "
            + ", ".join(PRESET_OPTS_MISSES)
            + " (each got the always-block options only)")


def _preset_opts(doc: dict, name: str) -> dict:
    songs = doc.get("songs") or {}
    if songs and name not in songs:
        PRESET_OPTS_MISSES.append(name)
        # MISS vs LEGITIMATELY-EMPTY: a song with a real per-song entry that
        # happens to be `{}` is normal. A name that is not a key at all while
        # `songs` is populated is not -- both used to fall through to the
        # same `.get(name, {})` and return the always-block silently. Since
        # presets.json keys songs WITH the .sid extension, the common way to
        # land here is a bare stem, and since every rescue option is per-song,
        # the effect is that the HARDEST files silently get the EASIEST
        # (always-block-only) options and the run still produces a number --
        # this already reached a run record as a wrong "86 of 95 converting"
        # figure. Warn rather than raise: listen.py's --diff path deliberately
        # calls this on a name it already knows is absent from `songs` (it
        # prints its own "not in presets.json" notice first) to fall back to
        # default options for a not-yet-measured corpus file, and that is a
        # legitimate use of this exact path.
        warnings.warn(
            f"_preset_opts({name!r}): not a key in presets.json's `songs` "
            f"block ({len(songs)} other entries present) -- returning only "
            "the always-block options, as if this song had no per-song "
            "overrides. presets.json keys songs WITH the .sid extension; "
            "check the name isn't a bare stem.",
            stacklevel=2)
    entry = songs.get(name, {})
    always = doc.get("always", {})
    opts: dict = {
        "max_rows": entry.get("max_rows", 94),
        "pack": bool(entry.get("pack")),
        "prune": bool(entry.get("prune")),
        "dedup": bool(entry.get("dedup")),
        "fmt": always.get("format", FORMAT_GTS5),
        "tempo": always.get("tempo", "auto"),
        # Per song, like the four above: which GT instrument numbers get the
        # real-waveform firstwave byte -- a decision only meaningful for a
        # specific instrument in a specific file (see convert()'s docstring),
        # never a bool the generic `always`/per-song loop below could carry.
        "real_firstwave_instruments": tuple(
            entry.get("real_firstwave_instruments") or ()),
        # The same shape and numbering: which GT instruments get the
        # record's waveform with the gate CLEARED as their firstwave.
        "gate_off_firstwave_instruments": tuple(
            entry.get("gate_off_firstwave_instruments") or ()),
        # Per song, and read with `entry.get(...) or None` rather than the
        # generic loop below: an explicit 0 here means "no override", the
        # same as unset, which is a per-option idiom the generic loop does
        # not know and should not guess at for every int option. It used to
        # also be the ONLY way to keep an int option out of the generic
        # loop's `bool()` coercion (a frame count of 4 arrived as True, then
        # 1) -- that reason is gone now that the loop below reads the
        # annotation, so a *future* int option does not need to be added
        # here just to survive it. Kept hand-listed anyway for the 0-vs-None
        # idiom above, which is genuinely per-option.
        "hard_restart_frames": entry.get("hard_restart_frames") or None,
    }
    hints = typing.get_type_hints(convert)
    params = inspect.signature(convert).parameters
    for opt in _convert_options():
        if opt in opts or opt in _PER_SONG_OPTS:
            continue
        key = _RENAMED_OPTS.get(opt, opt)
        # A song entry overrides `always`, so an option that is right for a few
        # files and wrong corpus-wide can be recorded per song. Without this a
        # per-song key would be read by nothing -- the shape in which `--slides`
        # and `--filter` each shipped dead (see _convert_options), and which
        # `presets.py --fidelity` would otherwise reproduce for
        # `no_test_restart`.
        raw = entry[key] if key in entry else always.get(key)
        if _wants_int(hints.get(opt)):
            # bool(4) is True, and convert() would then read the option as
            # 1 -- an int option must never go through bool(). An absent
            # value takes convert()'s own default rather than False, and a
            # bare True/False (bool is a subclass of int, so JSON `true`
            # would decode as one -- and this is also the shape a test
            # handing `_preset_opts` a stand-in value uses) passes through
            # unchanged rather than being renumbered by int().
            if raw is None:
                opts[opt] = params[opt].default
            elif isinstance(raw, bool):
                opts[opt] = raw
            else:
                opts[opt] = int(raw)
        else:
            opts[opt] = bool(raw)
    return opts


def _preset_multiplier(doc: dict, name: str) -> int:
    """The gt2reloc -S value this song's player needs, 1 if none.

    Not an option -- a property of the player's own speed gate, recorded by
    presets.py. Kept out of _preset_opts because convert() takes no such
    keyword: it belongs to the packing step, not the conversion.
    """
    entry = (doc.get("songs") or {}).get(name, {})
    try:
        return max(1, int(entry.get("multiplier", 1)))
    except (TypeError, ValueError):
        return 1


def git_label(root: Path | None = None) -> str | None:
    """`git rev-parse --short HEAD`, with `-dirty` when the tree is modified.

    The version alone does not identify a measurement: several commits share
    one version during a branch's life, and a dirty tree shares its version
    with the commit it is not. A run taken from a half-applied edit has cost
    this project two re-runs and the report had no way to say it happened.

    Scoped to the directory holding this project rather than the whole
    checkout: this repo carries unrelated siblings, and their edits say
    nothing about a conversion. Returns None wherever git does not answer --
    an unlabelled report is worse than this, but not by enough to fail a run.
    """
    root = root or Path(__file__).resolve().parent.parent
    try:
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        rev = head.stdout.strip()
        if head.returncode != 0 or not rev:
            return None
        st = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--", "."],
            capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        return rev + ("-dirty" if st.stdout.strip() else "")
    except (OSError, subprocess.SubprocessError):
        return None


def resolve_subtune(sid: Path, requested) -> int:
    """Which subtune of the original to trace.

    `requested` is an int to force one, or "auto" (the default) to take the
    PSID header's own `startSong` -- the subtune a player selects when the user
    selects none, and therefore the one that is *the tune*. Seven corpus files
    set it past 1 and tracing 0 measured them against the wrong music:
    Samantha Fox Strip Poker's subtune 0 is a one-note stub against which a
    correct conversion scored 5%, and at its real startSong it scores 89%.

    Falls back to 0 for anything unreadable -- a header this harness cannot
    parse is not a reason to skip the file.
    """
    if requested != "auto":
        return int(requested)
    try:
        return max(0, load_sid(str(sid)).start_song - 1)
    except Exception:  # noqa: BLE001 -- an unparseable header is not fatal here
        return 0


# **Per-file traced-subtune pins: (the original's subtune, OUR counterpart).**
# For a file whose subtunes do not correspond one to one, the harness used to
# score the original's default subtune against ours at the SAME index, i.e. two
# different pieces of music, and every column of the row read as a conversion
# defect. Each entry here is a pair `--diagnose` already prints, and each is
# established by evidence outside the matrix, not by the matrix alone:
#
#   Commodore_64_Music_Examples  s1 -> o0 (96% at -t 180). The converter's log
#       says "track table runs into another table after $1", so our .sng
#       carries ONE subtune, and it is the original's second; s0 against o0
#       scored melody 7% on a conversion of different music.
#   Dragons_Lair_Part_II         s0 -> o9 (95%). The .sid's init remaps PSID 0
#       to song 9 (SUBTUNE_REMAP below); `--search-subtunes 3` searched o0..o1
#       and never reached it, so the row was s0 against o0 (melody 9%).
#
# Kept here rather than in presets.json: a pin is a fact about the .sid's glue
# code and the pairing, not a `convert()` option, it must hold whether or not a
# run passes `--presets`, and presets.json is generated. Fidelity-only: the
# converter never reads it. `resolve_subtune` is left as it was, because its
# other callers (listen.py, presets.py, sound_calibrate.py, approvals.py)
# trace both sides at the one index it returns -- a pinned ORIGINAL index there
# would point OUR side at a subtune C64ME's .sng does not have.
SUBTUNE_COUNTERPART: dict[str, tuple[int, int]] = {
    "Commodore_64_Music_Examples.sid": (1, 0),
    "Dragons_Lair_Part_II.sid": (0, 9),
}


def resolve_pair(sid: Path, requested) -> tuple[int, int, bool]:
    """(original's subtune, ours, pinned) -- the two sides a row is scored at.

    Under "auto" a file in `SUBTUNE_COUNTERPART` is traced at its pinned pair.
    A forced `-a N` traces the original's N and pins our side only when N is
    the pin's own original index; any other N falls back to the diagonal,
    because no counterpart for it is known. Everything else is the diagonal
    `resolve_subtune` has always returned, unpinned.
    """
    pin = SUBTUNE_COUNTERPART.get(Path(sid).name)
    if pin is not None and requested == "auto":
        return pin[0], pin[1], True
    orig = resolve_subtune(sid, requested)
    if pin is not None and orig == pin[0]:
        return orig, pin[1], True
    return orig, orig, False


def _drift_gate_skip_declined(sid: Path, subtune: int) -> bool:
    """Whether this file/subtune carries the outer gate's skip counter *and*
    `effective_frames` declines to correct for it -- the exact condition
    `drift`'s docstring names as producing `-1/(skip+1)` per frame. Re-detects
    the player rather than threading `Detection`/`SongSpeeds` through
    `_measure`, the same way
    `test_drift.test_the_drift_is_the_outer_gates_skipped_call` establishes
    the relation: `Delta.sid`/`Tarzan.sid`/`Thrust.sid` correct (skip < 100)
    and `IK_plus.sid`/`Ricochet.sid`/`Sanxion.sid` decline (skip > 100).

    Returns False both where the file has no such gate at all (most of the
    corpus) and where detection fails -- a row that does not carry this
    mechanism is not evidence either way, and the caller only wants a count
    of the ones that do.
    """
    try:
        det_sid, det = _detect_tables(load_sid(str(sid)), lambda *a, **k: None)
        sp = find_song_speeds(det_sid, det if det.can_convert else None)
    except Exception:  # noqa: BLE001 -- a file this fails on is not the mechanism
        return False
    skip = sp.skip_for(subtune) if sp else None
    if not skip:
        return False
    raw = sp.frames_for(subtune)
    if raw is None:
        return False
    return effective_frames(sp, subtune, skip_gate=True) == raw


def measure(sid: Path, workdir: Path, opts: dict, args,
            multiplier: int = 1, pair: tuple[int, int] | None = None) -> dict:
    """One file, end to end, plus the record of which dimensions it compared.

    The dimension list is stamped here rather than inside `_measure` because
    every one of that function's exits is a different amount of measurement --
    none at all for a file that would not convert, all but `wave` for one
    whose voices never select a waveform -- and a row that claims a dimension
    it did not compute is exactly the misreading this is here to stop.
    """
    row = _measure(sid, workdir, opts, args, multiplier, pair)
    row["dimensions"] = dimensions_present(row)
    return row


def sound_prior_s(row: dict) -> float:
    """Seconds `sound.align` takes as the packed player's startup lag.

    `startup_lag` counts trace ROWS (one original play call each), so the
    seconds are `startup_lag / orig_call_hz`, the tune's own call rate. It was
    `0.02 * startup_lag`, which is right only for a VBI-timed original
    (50.125 Hz, 19.95 ms a call): a CIA-timed one (PSID speed bit set, 59.996
    Hz, 16.67 ms a call) lags 8 rows = 133 ms, not 160 -- Commodore_64_Music_
    Examples, Human_Race and Confuzion were aligned 26, 26 and 20 ms late and
    read aud .9189 / .9234 / .9539 against .9678 / .9484 / .9653 at the derived
    lag (v0.5.704 cache). Falls back to the old 0.02 s where `call_rate`
    could not read the original's rate (RSID, NTSC-only, unread CIA latch).
    """
    lag = row.get("startup_lag", 0)
    hz = row.get("orig_call_hz")
    return lag / hz if hz else 0.02 * lag


def _measure(sid: Path, workdir: Path, opts: dict, args,
             multiplier: int = 1, pair: tuple[int, int] | None = None) -> dict:
    """One file, end to end: convert -> pack -> trace both -> compare.

    `multiplier` is the song's gt2reloc -S value, a property of its player
    rather than a conversion option, so it rides beside `opts` instead of in
    it -- convert() takes no such keyword. It reaches the packing step only;
    siddump cannot honour it (see pack_sid).
    """
    # `sub` is the ORIGINAL's subtune, `our_sub` ours -- the same index except
    # where SUBTUNE_COUNTERPART pins the pair. Every trace of `packed` below
    # goes through `our_sub`; every trace of the original through `sub`.
    sub, our_sub, pinned = resolve_pair(sid, args.subtune)
    if pair is not None:
        # `--all-subtunes` names the pair itself (original's, ours), already
        # established from the matrix; a pair given is never searched around.
        sub, our_sub = pair
        pinned = True
    # Every row carries the settings it was taken at, so a saved run is
    # self-describing: --baseline refuses to compare two runs traced at
    # different seconds or subtunes, and it can only do that if the file says.
    row: dict = {"file": sid.name, "options": opts, "multiplier": multiplier,
                 "subtune": sub, "seconds": args.seconds,
                 "version": __version__, "label": getattr(args, "label", None)}
    if pinned:
        # Our side of the pin. `settings_mismatch` reads it: a baseline taken
        # before the pin differs in `subtune` on this file BECAUSE of the pin,
        # which is the change under test rather than a different `-a`.
        row["subtune_pinned"] = our_sub
    try:
        sng = convert(str(sid), log=lambda m: None, **opts)
    except Exception as exc:  # noqa: BLE001 -- a file that will not convert is a result
        row["status"] = "not converted"
        row["detail"] = f"{type(exc).__name__}: {exc}"
        return row

    # The converter's own output, hashed before the harness touches it. This
    # is what separates "the change is invisible to every dimension measured"
    # from "the change reached nothing" -- two readings of the same flat
    # table, and the second one has shipped here twice (--slides for four
    # versions, --filter for two). Without it an A/B cannot tell them apart.
    #
    # **SHA-1, TRUNCATED TO 12 HEX CHARS, over the bytes `convert()` returns.**
    # Spelled out because getting it wrong costs a session rather than a
    # minute: a scratch probe hashed the same bytes with sha256, found its
    # digest differed from this column on ALL 83 corpus files, and filed that
    # as an unexplained divergence between the harness's conversion path and
    # `convert(**_preset_opts(doc, name))`. There is no such divergence --
    # `tests/test_output_sha.py` pins 83 of 83 agreement -- and a systematic
    # disagreement on *every* file is the signature of a different reduction,
    # never of a different input. Compare a sha against this column only after
    # checking you computed it the same way.
    row["output_sha"] = hashlib.sha1(sng).hexdigest()[:12]
    # Per-subtune, so an A/B can name WHICH subtune's bytes moved rather than
    # only that the file's did -- see subtune_content_shas.
    row["subtune_shas"] = subtune_content_shas(sng)

    sng, patched = legalise_restarts(sng)
    row["restarts_patched"] = patched

    # Read what gt2reloc will keep *before* running it, so a row can say
    # whether its own number is trustworthy rather than leaving a stub to be
    # scored as a failed conversion.
    try:
        exp = greloc_export(song_lengths(sng))
    except IndexError:      # malformed .sng: let the pack attempt report it
        exp = None
    if exp and (exp["stub"] or exp["lost"]):
        row["export"] = exp
        if our_sub in exp["stub"]:      # `stub` indexes OUR subtunes
            row["traced_subtune_dropped"] = True

    packed = pack_sid(sng, workdir, args.gt2reloc, multiplier, original=sid)
    if packed is None:
        row["status"] = "not packed"
        row["detail"] = "gt2reloc wrote no .sid"
        return row
    # Read off the two headers, not the traces: siddump runs both sides at
    # one call a row, so no trace column can see a wrong call rate.
    row.update(call_rate_compare(sid, packed, sub, our_sub, multiplier))

    local_orig = workdir / "o.sid"
    shutil.copyfile(sid, local_orig)
    # The original is traced on its own tuning; ours is always Goattracker's.
    # Read from the player `opts` selects, not from the file: a file with two
    # engines has two tables and they need not be tuned alike (Powerplay
    # Hockey). See engine_freq_table.
    cal, ft = table_calibration(sid, opts)
    if cal:
        row["calibration"] = {"detune": round(ft.detune, 3), "c": cal}
    seconds = args.seconds
    a = run_siddump(local_orig, seconds, sub, args.siddump, cal)
    # Where the original's subtune ends inside the window, compare over the
    # music it plays rather than over our restart of it. See original_ended.
    ended = original_ended(a, seconds)
    if ended is not None and ended < seconds:
        # `seconds` in the row stays the run's own `-t`, because
        # `_FATAL_SETTINGS` compares it between a baseline and the current
        # tree: a window this file shortened for itself is a fact about the
        # file, not a setting that differed between two runs, and writing it
        # here would make every `--baseline` across this change refuse with
        # `seconds 60 -> 17`. The shortening is reported as `original_ends`.
        # THE LENGTH RULE IS MEASURED HERE, BEFORE THE WINDOW SHRINKS, and it
        # has to be: after the shortening both sides are cut to the same
        # `seconds` and the delta is 0 by construction, which is the shim this
        # column exists to expose rather than to join. It costs one extra
        # trace of OUR side over the full window, and only on the files that
        # shorten -- which are exactly the files that can fail the rule, so
        # the cost falls where the finding is.
        row.update(length_compare(
            a,
            run_siddump(packed, seconds, our_sub, args.siddump,
                        calls=getattr(args, "calls_per_frame", None) or multiplier),
            seconds))
        row["original_ends"] = seconds = ended
        a = run_siddump(local_orig, seconds, sub, args.siddump, cal)
    elif ended is None:
        # THE COLUMN'S BLIND SPOT, and it is the interesting half. `ended` is
        # None when the original is still sounding at the window edge -- which
        # covers BOTH a tune that genuinely plays on AND a tune that stops
        # half a second before the trace does, and nothing inside this window
        # can tell those apart. Action Biker is the second kind: its last
        # attack is at 59.54s against a 60s window, so it read `-` here while
        # running three times too long at its real length.
        #
        # So probe: trace the ORIGINAL over a longer window and ask the same
        # question again. Only if it ends there is our side traced too, which
        # is what keeps this affordable -- the second trace falls on the files
        # that can actually fail the rule, exactly as the shortening branch
        # above does. The probe is skipped when the original has no attacks at
        # all, and when a caller has pinned the window (`--length-probe 1`).
        factor = getattr(args, "length_probe", None) or LENGTH_PROBE_FACTOR
        if factor > 1 and any(v.attack_frames for v in a):
            long_seconds = seconds * factor
            a_long = run_siddump(local_orig, long_seconds, sub, args.siddump, cal)
            if original_ended(a_long, long_seconds) is None:
                # The original does not end even here, so the rule cannot apply
                # to this file at all. Recorded rather than left silent: the
                # report's honest ceiling is a count of these, and without a
                # marker "not measured" and "cannot be measured" look the same
                # in the rows -- the distinction `compare_runs` had to learn
                # for subtunes, one column over.
                row["length_never_ends"] = True
                # The probe's own window, so `cov` can state the UPPER bound
                # it implies. Deliberately NOT `length_probe_seconds`: that
                # key means "a length delta was measured over this window"
                # and `compare_runs` selects probed rows by its presence, so
                # setting it here would put rows with no delta into that set.
                row["length_never_ends_seconds"] = long_seconds
                # **`-t` IS A FLOOR HERE TOO.** A tune that loops still has a
                # first pass, and at `-t 180` a pass of 384 s (Bangkok_Knights:
                # 78 vibrating notes at 271-314 s) is scored on its first 47%
                # with everything late in it counting for nothing. The pass is
                # read off the trace the probe already took -- the time every
                # voice needs to play its orderlist once (`loop_extent`) --
                # and the window widens to it, capped at `LOOP_WINDOW_CAP`. A
                # loop that cannot be read leaves the window at `-t`
                # (`loop_unread`). OPT-IN (user, 2026-11-30): only under
                # `--loop-window`, so a default run keeps every row at `-t`
                # and FIDELITY.md stays comparable across this change.
                if getattr(args, "loop_window", False):
                    lw = loop_window(a_long, long_seconds, seconds)
                    if lw is None:
                        row["loop_unread"] = True
                    else:
                        row["loop_extent_seconds"] = lw["extent"]
                        if lw["capped"]:
                            row["loop_window_capped"] = True
                        if lw["window"] > seconds:
                            row["window_looped_to"] = lw["window"]
                            seconds = lw["window"]
                            a = run_siddump(local_orig, seconds, sub,
                                            args.siddump, cal)
            else:
                row.update(length_compare(
                    a_long,
                    run_siddump(packed, long_seconds, our_sub, args.siddump,
                                calls=getattr(args, "calls_per_frame", None)
                                or multiplier),
                    long_seconds))
                # Named so a reader can see the figure did not come from the
                # run's own `-t`: a delta measured over the probe's window is
                # not comparable to one measured over 60s, and the report says
                # which. Left in terms of the factor rather than a literal
                # 180s, which is what it said until the factor moved to 10.
                row["length_probe_seconds"] = long_seconds
                # **`-t` IS A FLOOR, NOT THE WINDOW, once the probe has placed
                # the ending.** The probe just established where this original
                # stops, and the whole register comparison below was about to
                # score the first `seconds` of it anyway -- at `-t 180` that
                # is 73% of Food_Feud and 47% of Rock_Tells_the_Tale, and the
                # `cov` column was the only thing in the table admitting it.
                # Widening to the tune's own ending is the same window rule
                # the shortening branch above applies in the other direction,
                # through the same function, so a row is either the whole tune
                # or an honest prefix (`length_never_ends`), never a prefix of
                # a tune whose length the run already measured. It changes
                # nothing for a file that ends inside `-t` (shortened above)
                # or never ends (the branch above), which is why it is a
                # default rather than a flag: the artefact's 180 s stays what
                # it is for every row it was ever right for. `--no-window-floor`
                # pins the register window to `-t` again, and so does
                # `--length-probe 1`, which never places the ending at all.
                # Cost: one more trace of each side over the tune's length --
                # about 7 s on Food_Feud (246 s, -m2), and only on the rows
                # that widen.
                widened = (None if getattr(args, "no_window_floor", False)
                           else window_floor(a_long, long_seconds, seconds))
                if widened is not None:
                    row["window_widened_to"] = widened
                    seconds = widened
                    a = run_siddump(local_orig, seconds, sub, args.siddump, cal)
    # The window the register columns are actually traced over, per row:
    # `-t` unless the length rule moved it -- down to the original's ending
    # (`original_ends`) or up to it (`window_widened_to`). `seconds` above is
    # the RUN's setting and stays so; this is the file's. `settings_mismatch`
    # reads it (through `traced_window`, which reconstructs it for a baseline
    # older than the key) so `--baseline` refuses across a widening exactly
    # as it refuses across a `-t` change: a prefix score and a whole-tune
    # score are two quantities.
    row["window_seconds"] = seconds
    # **What SHARE of the tune this window actually scored** -- so a reader can
    # tell a scored whole tune from a scored prefix without re-running the
    # census. Only 2 of 89 corpus files are fully contained at `-t 60`, and
    # every other row is a prefix whose columns describe the opening of a tune
    # rather than the tune; until this there was nothing in the table saying
    # which was which.
    #
    # Derived entirely from what the length rule already measured, so it costs
    # no extra trace:
    #
    #   the original ENDED inside the window        -> 1.0, the whole tune
    #   it does not end even at `factor` x window   -> `seconds / long`, and
    #                                                  that is an UPPER BOUND
    #   the probe found its ending and the window
    #   was WIDENED to it (the floor above)       -> 1.0, the whole tune
    #   otherwise the probe found its ending        -> seconds / orig_ends_at
    #                                                  (`--no-window-floor`)
    #
    # `row["seconds"]` rather than the local `seconds`, which the shortening
    # branch above reassigns: the numerator is the window the RUN asked for,
    # and a row the rule shortened has by definition covered its whole tune.
    asked = row.get("seconds") or seconds
    if row.get("original_ends") is not None or row.get("window_widened_to"):
        row["window_coverage"] = 1.0
    elif row.get("loop_extent_seconds"):
        # The pass was read off the trace, so the window's share of the tune
        # is exact (1.0 when it holds the whole pass) rather than the upper
        # bound below. Capped rows are < 1.0 and say so.
        row["window_coverage"] = min(1.0, seconds / row["loop_extent_seconds"])
    elif row.get("length_never_ends"):
        probe = row.get("length_never_ends_seconds")
        if probe:
            row["window_coverage"] = asked / probe
            row["window_coverage_bounded"] = True
    elif row.get("orig_ends_at"):
        row["window_coverage"] = min(1.0, asked / row["orig_ends_at"])
    # The original is a 50Hz VBI tune; ours ticks at `multiplier` x 50 because
    # that is the rate its tempo values were written for. Tracing each at its
    # own rate is what puts both on one time axis -- see run_siddump.
    # siddump samples the registers once per frame whatever the call rate, so
    # tracing a multiplier-m file at -m{m} throws away m-1 of every m calls.
    # A gate that rises and falls inside one frame leaves no edge, and the
    # attack count falls with m for reasons that have nothing to do with the
    # conversion: Kings_of_the_Beach_intro reads 52 attacks at -m5 and 87 at
    # -m1 over the identical 2500 calls (v0.5.124).
    #
    # --equal-calls trades the time axis for the resolution: one call per
    # frame over m times the window is the same music at the original's
    # sampling. Only the sequence dimensions survive it -- see below.
    equal = bool(getattr(args, "equal_calls", False)) and multiplier > 1
    if equal:
        b = run_siddump(packed, seconds * multiplier, our_sub, args.siddump,
                        calls=1)
        row["equal_calls"] = multiplier
    else:
        b = run_siddump(packed, seconds, our_sub, args.siddump,
                        calls=getattr(args, "calls_per_frame", None) or multiplier)
    if multiplier > 1:
        calls = getattr(args, "calls_per_frame", None) or multiplier
        row["traced_calls_per_frame"] = calls
        if calls != 1:
            # The same conversion scored at 50Hz, which is every rate this
            # harness could see before v0.5.99 and is still what a player
            # ignoring the speed field would produce. Carrying both is what
            # lets the summary say which rate a file actually plays right at
            # instead of asserting that the packed one must be it.
            row["melody_at_1x"] = compare(a, run_siddump(
                packed, seconds, our_sub, args.siddump, calls=1))["melody"]
    row["status"] = "measured"
    row.update(compare(a, b))
    if row.get("equal_calls"):
        # Our frames now cover `multiplier` times the real time the
        # original's do, so anything compared frame against frame is
        # meaningless here. Dropping them is what keeps the mode honest: the
        # row reports what it measured and `dimensions_present` reports the
        # rest as absent rather than as agreement.
        for k in ("bend_ratio", "slides_ratio", "our_slides", "orig_slides",
                  "orig_travel", "our_travel", "travel_ratio"):
            row.pop(k, None)
        for pv in row.get("voices", ()):
            pv.pop("orig_travel", None)
            pv.pop("our_travel", None)
    best_dump = b
    if pinned:
        # A pinned pair is not searched: the counterpart was established by
        # reading the file (SUBTUNE_COUNTERPART), and a window search around
        # it could only trade it for a neighbour that happens to score higher.
        # Recorded as `matched_subtune` so every reader of that key -- VICE,
        # --sound, the report's shifted-subtune line -- traces the same side.
        row["matched_subtune"] = our_sub
    elif args.search_subtunes > 1:
        # Our subtune numbering does not have to line up with the original's:
        # a subtune whose orderlist exceeds Goattracker's limit costs itself,
        # and every later one shifts down. Trying each of ours against the
        # original's finds the real counterpart instead of scoring a
        # comparison of two different pieces of music. The window is centred on
        # the traced subtune, not on 0, because a drop shifts the counterpart
        # by one or two either way and `sub` is now rarely 0.
        best, best_at = row["melody"], sub
        half = args.search_subtunes // 2
        for st in range(max(0, sub - half), sub + args.search_subtunes - half):
            if st == sub:
                continue
            cand_dump = run_siddump(packed, seconds, st, args.siddump,
                                    calls=getattr(args, "calls_per_frame", None) or multiplier)
            cand = compare(a, cand_dump)
            if cand["melody"] > best:
                best, best_at, row = cand["melody"], st, {**row, **cand}
                best_dump = cand_dump
        row["matched_subtune"] = best_at
    nframes = seconds * 50
    if not row.get("equal_calls"):
        # Every one of these walks the two traces frame against frame, so a
        # stretched time axis makes them compare our frame k to the original's
        # frame k when ours covers `multiplier` times the real time. They are
        # not approximated here, they are omitted -- dimensions_present then
        # reports them absent, which is the difference between "not measured"
        # and "measured as disagreeing".
        # Read once and shared by the column and its census, so the two
        # cannot restrict to different populations. Hoisted above the branch
        # because both the siddump path and the VICE path key `depth` on it.
        vib_keys = vibrato_records(sid)
        if getattr(args, "vice", False):
            # Both sides at 312 samples a frame. Tracing only ours would trade
            # one bias for another: the original reads more gate edges under
            # VICE than under siddump too, so a one-sided change would make
            # the two columns of every count incomparable.
            vo = vicetrace.run(local_orig, seconds, sub,
                               exe=args.vice_exe,
                               out=workdir / "vice_orig.txt")
            vu = vicetrace.run(packed, seconds,
                               row.get("matched_subtune", our_sub),
                               exe=args.vice_exe,
                               out=workdir / "vice_ours.txt")
            if vo and vu:
                row.update(vice_register_compare(
                    vo, vu, args.vice_reduce,
                    mask_release=bool(opts.get("cut_release"))))
                _pc = getattr(args, "calls_per_frame", None) or multiplier
                # siddump at -m{pc} prints one of a frame's pc calls; the
                # other call's value is named by a per-call trace
                # (osplit-percall-oracle).
                pc_dump = None
                if _pc > 1 and not row.get("equal_calls"):
                    pc_dump = run_siddump(
                        packed, seconds * _pc,
                        row.get("matched_subtune", our_sub), args.siddump,
                        calls=1)
                row.update(vice_octave_split(
                    vo, vu, our_calls_per_frame=_pc,
                    orig_keyed_by=a, our_keyed_by=best_dump,
                    our_percall_keyed_by=pc_dump))
                # `vib` and `depth` from the same two traces, at rasterline
                # resolution -- the reading this mode exists for. Through
                # v0.5.485 they were not computed here at all and the row
                # printed `-` for both, which on a multiplier-3 file is the
                # one instrument that could see a sub-frame vibrato reporting
                # nothing.
                # `a` and `best_dump` supply the instrument keys: the
                # dump's own ADSR field is sign-extended (vice_freq_repair).
                row.update(vice_pitch_compare(
                    vo, vu, vib_keys,
                    orig_keyed_by=a, our_keyed_by=best_dump,
                    our_calls_per_frame=(
                        getattr(args, "calls_per_frame", None) or multiplier)))
            else:
                # Never silently fall back to the coarser trace under a flag
                # that promises the finer one -- the row would claim a
                # resolution it does not have.
                row["vice_failed"] = True
        else:
            # The per-frame agreements are aligned on the packed player's
            # startup latency; the counts and travels below are shift-invariant
            # one-sided measures and are not.
            lag, raw = startup_lag(a, best_dump)
            row["startup_lag"] = lag
            if raw != lag:
                row["startup_lag_raw"] = raw
            row.update(wave_compare(a, best_dump, nframes=nframes, lag=lag))
            if getattr(args, "sound_voices", False):
                row["_voice_pairing"] = voice_pairing(a, best_dump, nframes,
                                                      lag=lag)
            row.update(adsr_compare(a, best_dump, nframes, lag=lag,
                                    mask_release=bool(opts.get("cut_release"))))
            row.update(adsr_audible_compare(
                a, best_dump, nframes, lag=lag,
                mask_release=bool(opts.get("cut_release")),
                forgive=fetch_frames(a, best_dump, nframes, lag)))
            row.update(gate_compare(a, best_dump, nframes, lag=lag))
            row.update(gate_nofetch_compare(a, best_dump, nframes, lag=lag))
            row.update(tie_compare(a, best_dump, nframes, lag=lag))
            row.update(tie_audibility(a, best_dump, nframes))
            row.update(pulse_compare(a, best_dump, nframes))
            row.update(noise_run_agreement(a, best_dump, nframes))
            row.update(sound_run_agreement(a, best_dump, nframes, lag))
            row.update(sound_run_agreement_nofetch(a, best_dump, nframes, lag))
            row.update(hold_note_agreement(a, best_dump, nframes, lag=lag))
            row.update(release_tail_agreement(a, best_dump, nframes))
            # No `lag`: each side is read at its *own* attack frames, so the
            # startup latency cancels rather than needing correcting. See
            # onset_shapes.
            row.update(onset_agreement(a, best_dump, nframes, lag))
            # Unlike the line above this one DOES take the lag: it is the column
            # for a constant offset, which the own-attack reading cancels.
            row.update(onset_timing_compare(a, best_dump, nframes, lag=lag))
            # No `lag` here either, and for a stronger reason than onset's:
            # the fit's *intercept* is the startup lag, so it falls out of the
            # slope rather than needing to be estimated and subtracted. It is
            # also the by-product that caught two wrong estimators (§ 7.mmmmm).
            dr = drift(a, best_dump)
            # The diagnostics go in whether or not the fit was accepted: a
            # refused row prints `-` in the table, and a `-` that cannot say
            # why is the gap this project keeps warning about. `drift_per_1000`
            # stays absent, so `dimensions_present` correctly reports the
            # dimension as not compared for that row.
            if dr.get("span"):
                row["drift_mad"] = dr["mad"]
                row["drift_span"] = dr["span"]
                row["drift_voices"] = dr["voices"]
                row["drift_lag"] = dr["intercept"]
            if dr.get("unfitted"):
                row["drift_unfitted"] = dr["unfitted"]
            elif dr.get("per_1000") is not None:
                row["drift_per_1000"] = dr["per_1000"]
                row["drift_total"] = dr["total"]
                # **The halves and the knee, copied from a NAMED tuple rather
                # than by hand, because copying by hand is what went wrong.**
                # v0.5.456 added `half_early_per_1000`, `half_late_per_1000`
                # and `knee_per_1000` to `drift()`'s return, shipped them with
                # six passing tests and described them in a commit message --
                # and they reached NO row and NO artefact, because this block
                # copies named keys and nobody added them here. The tests were
                # not wrong: they test `drift()`, which was correct. They
                # simply cannot see the wiring. That is the blind spot
                # `test_preset_passthrough` exists to close for `convert()`
                # options, one level over -- see DRIFT_ROW_KEYS.
                for k in DRIFT_ROW_KEYS:
                    if dr.get(k) is not None:
                        row["drift_" + k] = dr[k]
                # Whether *this* file's drift is the outer gate's declined
                # skip correction -- see _drift_gate_skip_declined. Computed
                # only where a drift figure was actually reported, since it
                # is only meaningful next to one.
                # Our side's song index: the skip counter is the converter's
                # reading of the player song it emitted, which a pin moves.
                row["drift_gate_skip"] = _drift_gate_skip_declined(sid, our_sub)
            if getattr(args, "census", None):
                # The same two traces and the same modal reduction the column
                # just scored -- a second pipeline would risk resolving a
                # different subtune and then disagreeing with the report for a
                # reason that has nothing to do with the conversion.
                row["onset_census"] = onset_census(
                    a, best_dump, nframes, instrument_stamps(sng), lag=lag)
            if getattr(args, "vib_census", None):
                # Same two traces and the same reduction the column used.
                row["vib_census"] = vib_census(a, best_dump, nframes,
                                               instrument_stamps(sng),
                                               pitch_effect_bits(sid))
            if (getattr(args, "vib_census", None)
                    or getattr(args, "depth_census", None)):
                row["depth_census"] = depth_census(a, best_dump, nframes,
                                                   vib_keys,
                                                   instrument_stamps(sng))
            if getattr(args, "gate_census", None):
                # Same two traces and the same alignment the column used.
                row["gate_census"] = gate_census(a, best_dump, nframes,
                                                 lag=lag)
            if getattr(args, "hold_census", None):
                # Same two traces, same modal reduction, same reason.
                row["hold_census"] = hold_census(
                    a, best_dump, nframes, instrument_stamps(sng), lag=lag)
            row.update(pitch_motion_compare(a, best_dump, nframes))
            # `depth` is `vib`'s other half and reads the same register, but
            # only on the records that carry a vibrato byte -- the population
            # restriction is the measurement, not a refinement of it (see
            # vibrato_records). A file whose player has no vibrato routine
            # contributes no row rather than a reading over its portamentos.
            row.update(depth_compare(a, best_dump, nframes, vib_keys))
            if (traced_calls := getattr(args, "calls_per_frame", None)
                    or multiplier) > 1:
                # The column above keeps 1 call in `traced_calls`; read the
                # same swings once per call too -- see depth_per_call.
                row.update(depth_per_call(
                    a, packed, seconds, row.get("matched_subtune", our_sub),
                    args.siddump, vib_keys, traced_calls))
            row.update(filter_compare(a.filter, best_dump.filter, nframes,
                                      lag=lag))
            row.update(volume_compare(a.filter, best_dump.filter, nframes,
                                      lag))
            row.update(ctrl_bits_compare(a, best_dump, nframes, lag))
            # Per-frame pitch, in cents, at the same startup lag as the other
            # per-frame columns. Not computed on the --vice branch above, which
            # has no lag and a different sample axis.
            row.update(pitch_cents_compare(a, best_dump, nframes, lag))
            row.update(filter_ctrl_compare(a.filter, best_dump.filter,
                                           nframes, lag))
            row.update(passband_note_relative(a, best_dump, nframes))
        if row.get("depth_refusal") == "gated":
            # Which of the player's two exclusions emptied the population,
            # and how big it was: `-` alone cannot say, and a reader of the
            # JSON should not have to re-run the census to learn it.
            pop = vibrato_population(sid)
            row["depth_gated"] = {"candidates": pop["candidates"],
                                  "shift": pop["shift_dropped"],
                                  "gate": pop["gate_dropped"]}
    if row["our_attacks"] == 0:
        # A conversion that plays nothing is a defect; a *window* in which
        # neither side plays anything is not, and calling both "silent" put
        # BMX_Kidz -- which opens with about thirteen seconds of rest and then
        # matches at 95% -- in the bucket labelled "plays something else" for
        # eighteen versions.
        row["status"] = "window empty" if row["orig_attacks"] == 0 else "silent"
    if getattr(args, "sound", False):
        # The rendered sound, both sides through one emulator. Prior for the
        # envelope alignment is the packed player's startup lag where the
        # trace measured one; the WAV alignment is still estimated from the
        # envelope inside a bounded window, never fitted to the score.
        #
        # THE IMPORT IS DELIBERATELY FUNCTION-LEVEL, AND NOT ONLY FOR NUMPY.
        # `sound` imports `listen`, and `listen` does `from fidelity import
        # _preset_opts, ...` -- so a module-scope `import sound` here would
        # close the cycle fidelity -> sound -> listen -> fidelity and raise on
        # a partially-initialised module. By the time _measure runs, fidelity
        # is fully loaded and the cycle cannot form. Measured at v0.5.453:
        # `import sound` pulls in fidelity plus nine h2g modules.
        import sound  # noqa: PLC0415 -- numpy, harness only; see above
        prior = sound_prior_s(row)
        # A multispeed file's real onsets sit at a call of its `-S`, which the
        # frame-grouped trace the prior comes from cannot see: `sound.align`
        # estimates that remainder from the loudness envelopes, inside one frame.
        subframe = (row.get("multiplier") or 1) >= 2
        # An RSID original's row 0 is not where ours is in the renders; see
        # `rsid_origin_shift_s`. Added to the prior only where `sound.align`
        # USES the prior unsearched (one call a frame): a multispeed file's
        # envelope search already re-estimates the origin inside +-1 frame,
        # and the shifts it would be given there (8-17 ms on the 8 corpus RSIDs
        # at -m2..-m6) sit inside that window -- applying them moved `aud` by
        # -.0022 .. +.0001 and the lag on 4 of 8, for no column that wanted it.
        shift = None
        if not subframe:
            shift = rsid_origin_shift_s(
                local_orig, packed, sub, row.get("matched_subtune", our_sub),
                a, best_dump, workdir, seconds,
                exe=getattr(args, "vice_exe", None))
        if shift is not None:
            prior += shift
            row["sound_origin_shift_ms"] = round(1000.0 * shift, 1)
        got = sound.compare_sids(
            local_orig, packed, seconds, sub,
            row.get("matched_subtune", our_sub), prior_s=prior,
            subframe=subframe)
        row.update(timeline_columns(got))
        if getattr(args, "sound_voices", False) and "sound_failed" not in got:
            # Voices paired by the register traces' wave agreement; a run
            # that traced no siddump registers (--vice) pairs by index and
            # says so rather than claiming a basis it did not have.
            vp = row.pop("_voice_pairing", None)
            pairing = vp["pairing"] if vp else [0, 1, 2]
            t0 = time.time()
            row.update(aud_voices_columns(
                local_orig, packed, seconds, sub,
                row.get("matched_subtune", our_sub), pairing, prior_s=prior,
                subframe=subframe))
            row["aud_voice_pairing_basis"] = vp["basis"] if vp else "index"
            if vp:
                row["aud_voice_matrix"] = vp["matrix"]
            row["aud_voices_seconds"] = round(time.time() - t0, 1)
    row.pop("_voice_pairing", None)
    if args.register:
        row["register"] = sidm2_register(local_orig, packed, seconds)
    if args.audio:
        row["audio"] = sidm2_audio(local_orig, packed, seconds)
    return row


def voice_pairing(orig: list[Voice], ours: list[Voice], nframes: int,
                  lag: int = 0) -> dict:
    """Which of OUR voices plays each of the original's, by `wave` agreement.

    `wave_voices` compares voice i against voice i, which is right only while
    the conversion kept the voice assignment. A song whose voices were moved
    (a drum on voice 2 in the original, on voice 3 in ours) reads as a
    deficit on both when each voice is compared by index. So the full 3x3
    matrix of `wave_compare` agreements is taken, original voice i against
    our voice j, and the permutation with the greatest summed agreement
    wins; an exact tie keeps the identity (a pairing that moves a voice has
    to be earned). A cell with nothing to compare (`None`: silent on both
    sides) counts 0.

    Returns `{"pairing": [j for each original i], "matrix": [[...]],
    "basis": "wave"}`; `matrix[i][j]` is None where wave has no frame.
    """
    import itertools  # noqa: PLC0415
    n = min(3, len(orig), len(ours))
    matrix = [[wave_compare([orig[i]], [ours[j]], nframes=nframes,
                            lag=lag).get("wave") for j in range(n)]
              for i in range(n)]

    def score(perm):
        return sum(matrix[i][j] or 0.0 for i, j in enumerate(perm))

    best = tuple(range(n))
    for perm in itertools.permutations(range(n)):
        if score(perm) > score(best) + 1e-12:
            best = perm
    return {"pairing": list(best),
            "matrix": [[None if v is None else round(v, 4) for v in row]
                       for row in matrix],
            "basis": "wave"}


def aud_voices_columns(orig_sid: Path, our_sid: Path, seconds: int,
                       sub_orig: int, sub_ours: int, pairing: list[int],
                       prior_s: float | None = None,
                       compare=None, subframe: bool = False) -> dict:
    """`aud_voices` (original voice order, 3 values, `None` where a solo
    render failed or the voice sounds on neither side) and the
    `aud_voice_pairing` it was scored under.

    Each value is `sound.compare_sids` of the ORIGINAL's solo voice i
    against OUR solo voice `pairing[i]`, muted in the emulator
    (`sound.solo_mute`). `compare` is injectable for tests.
    """
    import sound  # noqa: PLC0415 -- see the cycle note in _measure
    compare = compare or sound.compare_sids
    vals, failed = [], []
    for i in range(3):
        j = pairing[i] if i < len(pairing) else i
        extra = {"subframe": True} if subframe else {}
        got = compare(orig_sid, our_sid, seconds, sub_orig, sub_ours,
                      prior_s=prior_s, mute=sound.solo_mute(i + 1),
                      mute_ours=sound.solo_mute(j + 1), **extra)
        if "sound_failed" in got:
            failed.append(f"voice {i + 1}: {got['sound_failed']}")
            vals.append(None)
        else:
            v = got.get("aud")
            vals.append(None if v is None else round(v, 4))
    out = {"aud_voices": vals, "aud_voice_pairing": list(pairing)}
    if failed:
        out["aud_voices_failed"] = failed
    return out


def timeline_columns(got: dict) -> dict:
    """`got` (a `sound.compare_sids` result) without the bulky per-second
    series, plus `aud_timeline` (2 dp, `None` for a second nothing sounds in)
    `aud_first_dip_s` (first second of `sound.locate_stretch`'s weakest
    `STRETCH_SECONDS`-second run, `None` unless that run sits below the
    median by more than `STRETCH_K` x the series' own scatter) and
    `aud_stretch` (its kind: located / flat / short). `per_second_frames`
    is a weight for recombining, not a column. A failed render has no series
    and gains no column."""
    got = dict(got)
    per_second = got.pop("per_second", None)
    got.pop("per_second_frames", None)
    if per_second is not None:
        import sound  # noqa: PLC0415 -- see the cycle note in _measure
        got["aud_timeline"] = [None if v is None else round(v, 2)
                               for v in per_second]
        st = sound.locate_stretch(per_second)
        got["aud_first_dip_s"] = st["start"]
        got["aud_stretch"] = st["kind"]
    return got


def _fmt_pct(x) -> str:
    return "-" if x is None else f"{100 * x:.0f}%"


def fetch_only(row: dict) -> bool:
    """True when every instrument `hold` misses on this row is the next-note
    fetch frame -- the row's `hold` is then the target player's ceiling, not a
    note-length reading, and `holdnf` is the figure to grade.

    Read from `holdnf` and the fetch count, the two scalars every run records
    (a run without `--hold-census` carries no per-instrument census, and the
    mark must not depend on that flag): `holdnf` counts `match` plus `fetch`,
    so it reads exactly 1.0 only when no instrument is `slot`, `short`, `gap`
    or any other kind, and a fetch count above 0 says at least one was
    `fetch`. One other kind anywhere and the song is NOT fetch-only. Equal to
    the census reading on all 99 rows of the v0.5.659 artefact.
    """
    return (row.get("sound_run_agreement_nofetch") == 1.0
            and (row.get("sound_run_fetch") or 0) > 0)


MODAL_KINDS = ("slot", "short", "long", "gap", "thin")
MODAL_HOLDN = 0.98      # each missed instrument's own `holdn`, at least
MODAL_BELOW = 0.99      # only a `hold` cell reading under this is marked


def modal_only(row: dict) -> bool:
    """True when `hold` reads below 99% although every instrument it misses
    is graded fine note by note -- the modal reduction flipped on a tie.

    `hold` calls an instrument matched only when the two sides' MODAL held
    length is equal, so a key with two or three near-equal bins
    (Knucklebusters_3 `$00F8`: original `{17: 80, 9: 80, 8: 80}`, ours
    `{9: 80, 8: 80, 17: 76, ...}`) breaks the tie one way for each side and
    scores the instrument 0 although its notes agree. The marker is the row
    where EVERY instrument `hold` misses (census kind other than `match`) is
    `slot`/`short`/`long`/`gap`/`thin` AND carries its own `holdn` of at
    least `MODAL_HOLDN`, `holdn` being the figure graded. One `fetch`
    instrument, one `sparse` or `holdn`-less one, or one under .98 takes the
    song out: a real short instrument at `holdn` .6 is a defect, not a tie.

    Needs the per-instrument census (`--hold-census`); a run without it
    carries no census and marks nothing, unlike `fetch_only`, which reads
    two scalars. Exclusive with `fetch_only` by construction (a `fetch`
    instrument is neither a `MODAL_KINDS` kind nor `match`).
    """
    v = row.get("sound_run_agreement")
    if v is None or v >= MODAL_BELOW:
        return False
    missed = [r for r in (row.get("hold_census") or [])
              if r.get("kind") != "match"]
    return bool(missed) and all(
        r.get("kind") in MODAL_KINDS and r.get("holdn") is not None
        and r["holdn"] >= MODAL_HOLDN for r in missed)


def modal_only_files(rows: list[dict]) -> list[dict]:
    """The measured rows `_fmt_hold` marks `(modal)`, in file order."""
    return sorted((r for r in rows
                   if r.get("status") in ("measured", "silent")
                   and modal_only(r)),
                  key=lambda r: r["file"].lower())


def _fmt_hold(row: dict) -> str:
    """The `hold` cell: the percentage, plus `(ceiling)` on a fetch-only row
    and `(modal)` on a row whose misses are all a modal tie (`modal_only`).

    Only the printed cell changes. `sound_run_agreement` itself is an
    acceptance term of `fidelity_better` and is left exactly as measured.
    """
    cell = _fmt_pct(row.get("sound_run_agreement"))
    v = row.get("sound_run_agreement")
    if v is not None and v < 1.0 and fetch_only(row):
        cell += " (ceiling)"
    elif modal_only(row):
        cell += " (modal)"
    return cell


def fetch_only_files(rows: list[dict]) -> list[dict]:
    """The measured rows `_fmt_hold` marks, in file order."""
    return sorted((r for r in rows
                   if r.get("status") in ("measured", "silent")
                   and r.get("sound_run_agreement") is not None
                   and r["sound_run_agreement"] < 1.0 and fetch_only(r)),
                  key=lambda r: r["file"].lower())


def _fmt_ratio(x) -> str:
    return "-" if x is None else f"{x:.2f}"


# A tick-rate error this small is a latch rounding (greloc's `$4CC7 / -S`),
# not a different tempo; anything past it is flagged `!` and summarised.
RATE_TOLERANCE = 0.001


def rate_mismatch(r: dict) -> bool:
    v = r.get("call_rate")
    return v is not None and abs(v - 1) > RATE_TOLERANCE


def _fmt_rate(r: dict) -> str:
    v = r.get("call_rate")
    if v is None:
        return "-"
    return f"{v:.2f}" + ("!" if rate_mismatch(r) else "")


def blindness_section(rows: list[dict]) -> list[str]:
    """What this run compared, and therefore what it cannot have seen.

    Derived from the rows themselves, not from intent: a dimension appears
    with the number of files it was actually computed on, and the register
    list underneath is whatever no computed dimension reads. So a run that
    loses `wave` on every file says so, and a change landing in a register
    named below is reported as unseeable rather than as unmoved.
    """
    computed: dict[str, int] = {}
    for r in rows:
        for key in r.get("dimensions", dimensions_present(r)):
            computed[key] = computed.get(key, 0) + 1
    live = [d for d in DIMENSIONS if computed.get(d.key)]
    out = [
        "",
        "## What this run compared",
        "",
        "Every number above comes from one of these, and each is computed "
        "from the SID registers named beside it. This section is generated "
        "from the rows, so it describes the run that happened rather than the "
        "one intended.",
        "",
        "| dimension | files | compares | from |",
        "|---|---:|---|---|",
    ]
    for d in DIMENSIONS:
        n = computed.get(d.key, 0)
        out.append(f"| **{d.column}** | {n} of {len(rows)} | {d.of} | "
                   f"{', '.join(d.reads)} |")
    unread = registers_unread(computed)
    out += ["", "**Registers no dimension above reads.** A change confined to "
            "these cannot move a single number in this report, whatever it "
            "does to the sound:", ""]
    if unread:
        out += [f"- `{reg}` -- {what}" for reg, what in unread]
        out += ["", "`parse_dump` reads all of these (v0.5.76); what is "
                "missing is a *comparison*, not the data. A register being "
                "parsed is not a register being scored, and only the second "
                "one can move a number here."]
    else:
        out.append("- none: every SID register is read by some dimension above.")
    out += ["", "Not registers, and equally unseen here:", ""]
    out += [f"- {item}" for item in NOT_MEASURED]
    out += [
        "",
        "This is not a caveat, it is the report's own account of its reach. "
        "v0.5.71's envelope fix, v0.5.72's filter and v0.5.73's pulse-width "
        "sweep each landed in a register no dimension then read, and each "
        "moved no column of the report to the decimal; `adsr`, `pul`, `filt` "
        "and `cut` (v0.5.78) are those three registers becoming dimensions. "
        "The list above is what the *next* such change would land in. "
        "`fidelity.py --baseline old.json` states that case as a result -- "
        "\"no dimension this report measures can see this change\" -- rather "
        "than leaving a flat table to be misread as a null result.",
    ]
    if live and len(live) < len(DIMENSIONS):
        missing = ", ".join(f"`{d.column}`" for d in DIMENSIONS
                            if not computed.get(d.key))
        out += ["", f"No row in this run computed {missing}, so it is blind "
                "on that too."]
    return out



def _fmt_coverage(row: dict) -> str:
    """The `cov` cell: what share of the original this row's window contained.

    `<n%` where the figure is an UPPER bound -- the original outlasts the
    length probe entirely, so all that is known is that the window saw less
    than `1 / --length-probe` of it. Printing a bare percentage there would
    state a measurement the run does not have, which is the distinction
    `length_never_ends` exists to keep and the one `compare_runs` had to learn
    for subtunes.
    """
    v = row.get("window_coverage")
    if v is None:
        return "-"
    return ("<" if row.get("window_coverage_bounded") else "") + _fmt_pct(v)

def _fmt_length(r: dict) -> str:
    """The `len` cell: how far past the original's ending ours runs.

    `-` where the rule could not be tested at all -- either the original does
    not stop inside the window, or ours is still going with less than the
    tolerance left to prove it. A `>` prefix marks a FLOOR: our side had not
    stopped when the trace ran out, so the true surplus is at least this and
    probably larger. `!` marks a breach of the +-5 s rule, the same way
    `_one_sided` marks a filter we invent.
    """
    d = r.get("length_delta")
    if d is None:
        return "-"
    lead = ">" if r.get("length_bounded") else ""
    bad = " !" if abs(d) > LENGTH_TOLERANCE else ""
    return f"{lead}{d:+.1f}s{bad}"


def _fmt_osplit(row: dict) -> str:
    """`osplit`: `-` unless the run was taken with `--vice`, else `ours/orig`,
    then `(blind ours/orig)` where trill-shaped frames could not be read."""
    if "our_octave_split_frames" not in row:
        return "-"
    text = _one_sided(row, "octave_split_frames")
    o = row.get("orig_octave_split_blind_frames", 0)
    u = row.get("our_octave_split_blind_frames", 0)
    if o or u:
        text = f"{text} (blind {u}/{o})"
    floor = [name for name, key in (("ours", "our"), ("orig", "orig"))
             if row.get(f"{key}_octave_floor_blind")]
    return f"{text} (floor {'+'.join(floor)})" if floor else text


def _fmt_sweep(row: dict) -> str:
    """The cutoff-travel ratio, or `-` where the original never moves it.

    A ratio and not a count, because the filter's two questions are different
    shapes: `filt` is one-sided (did we invent a filter, did we drop one) and
    this is comparative (having filtered, did the cutoff go as far).
    """
    v = row.get("cutoff_sweep")
    return "-" if v is None else f"{v:.2f}x"


def _fmt_drift(row: dict) -> str:
    """`drift` as the table prints it: frames per 1000, signed.

    Negative is *early* -- we run ahead of the original -- which is the sign
    of every drifting file in this corpus, because the correction declined is
    always one the player makes and we do not. `0.00` and `-` mean different
    things and both occur: zero is a file measured and found exact (37 of
    them), `-` is one where too little matched to fit a line.
    """
    v = row.get("drift_per_1000")
    return "-" if v is None else f"{v:+.1f}"


def _fmt_depth(row: dict) -> str:
    """`depth` as the table prints it, with its two refusals kept apart.

    CLAUDE.md: "A `-` in the report is a finding, not a gap." That rule is
    only usable if the reader can tell WHICH finding, and `depth` refuses
    for two unrelated reasons that used to render as the same character:

      `-`   NO POPULATION. No record in the ORIGINAL carries a vibrato
            byte, so there is nothing to compare and nothing to fix. This
            is the honest dash.
      `-!`  NO SHARED KEY. Records DO carry the byte and the pairing
            failed anyway -- the population exists and the comparison did
            not happen. Measured at v0.5.467 this was 3 of the 10 nulls
            (5_Title_Tunes 6 keys, Commodore_64_Music_Examples 9, BMX_Kidz
            2), and it is the same shape as Powerplay Hockey's `-` in
            onset/nrun/hold/tail, which turned out to be a real defect.
      `-`   GATED (since v0.5.489). Records carry the byte and the
            player's own gate or shift exclusions drop every one of them
            (`vibrato_population`): the original oscillates nothing on
            them, so an empty pair is the correct comparison. It shares
            the honest dash deliberately -- there is nothing to fix -- and
            the row's `depth_gated` counts say which exclusion. At
            v0.5.488 this is 5_Title_Tunes alone, which used to print `-!`.

    Only the second is a candidate for work. Rows written before
    `depth_refusal` existed carry neither key and fall back to `-`, which
    is the safe direction: it under-claims rather than inventing a finding.
    """
    v = row.get("depth_ratio")
    if v is not None:
        return f"{v:.2f}x"
    return "-!" if row.get("depth_refusal") == "no-shared-key" else "-"


def _one_sided(row: dict, key: str) -> str:
    """`ours/original`, with `!` for something the original never does.

    The format the `noise` column established, and the reason it earned its
    keep: `138/0 !` says a conversion invented drum ticks, which no agreement
    percentage can say because there is nothing on the other side to disagree
    with. Every count in this report that answers a one-sided question --
    noise frames, pulse-width movement, filtered frames -- is written this way
    so that invention reads the same wherever it appears.
    """
    o, u = row.get(f"orig_{key}", 0), row.get(f"our_{key}", 0)
    return f"{u}/{o}" + (" !" if u and not o else "")


def _register_summary(measured: list[dict]) -> list[str]:
    """Corpus totals for the two counted register columns, `pul` and `filt`.

    Both are one-sided counts, so both have two failure directions worth
    naming separately: a dimension the original moves and we do not (a frozen
    duty cycle, an unfiltered tune), and one we move and it never does
    (invention). A mean would hide both -- the totals are dominated by a few
    heavily swept files, and the files that matter are the ones on either
    edge.
    """
    out: list[str] = []
    pulsed = [r for r in measured if "our_pulse_changes" in r]
    if pulsed:
        frozen = [r for r in pulsed
                  if r["orig_pulse_changes"] and not r["our_pulse_changes"]]
        invented = [r for r in pulsed
                    if r["our_pulse_changes"] and not r["orig_pulse_changes"]]
        out.append(
            "- pulse-width changes, ours/original: "
            f"**{sum(r['our_pulse_changes'] for r in pulsed)}/"
            f"{sum(r['orig_pulse_changes'] for r in pulsed)}**"
            + (f"; **{len(frozen)}** file(s) hold the duty cycle still where "
               "the original sweeps it" if frozen else "")
            + (f"; **{len(invented)}** move it where the original never does "
               "(marked `!` above)" if invented else ""))
    filtered = [r for r in measured if "our_filtered_frames" in r]
    if filtered:
        invented = [r for r in filtered
                    if r["our_filtered_frames"] and not r["orig_filtered_frames"]]
        missing = [r for r in filtered
                   if r["orig_filtered_frames"] and not r["our_filtered_frames"]]
        out.append(
            "- filtered frames, ours/original: "
            f"**{sum(r['our_filtered_frames'] for r in filtered)}/"
            f"{sum(r['orig_filtered_frames'] for r in filtered)}**"
            + (f"; **{len(invented)}** file(s) filter where the original "
               "never does (marked `!` above)" if invented else "")
            + (f"; **{len(missing)}** play unfiltered where the original "
               "filters" if missing else ""))
    # The alignment is a property of the run, so it is stated in the run rather
    # than left in a docstring. A reader comparing `wave` or `adsr` against a
    # figure taken before v0.5.175 needs to know both that a shift was applied
    # and which files could not take one.
    lagged = [r for r in measured if "startup_lag" in r]
    if lagged:
        lags = sorted(r["startup_lag"] for r in lagged)
        over = [r for r in lagged if "startup_lag_raw" in r]
        out.append(
            "- startup lag applied to `wave` and `adsr` (the two per-frame "
            f"agreements): median **{lags[len(lags) // 2]}** frame(s), range "
            f"{lags[0]} to {lags[-1]}. It is the difference between the two "
            "sides' first attack frames -- estimated from that one signal, "
            "never fitted to maximise a score"
            + (f"; **{len(over)}** file(s) measured a lag too large to be a "
               "startup latency and were clamped rather than corrected ("
               + ", ".join(f"{r['file']} {r['startup_lag_raw']}"
                           for r in over[:6]) + ")" if over else ""))
    return out


def _filter_section(rows: list[dict]) -> list[str]:
    """The second filter question: not whether we filter, but how far.

    Kept out of the main table on purpose. It concerns only the files where
    one side or the other actually filters -- a minority -- and it needs two
    numbers rather than one, so as a column it would be mostly `-` and still
    unreadable where it was not. `filt` in the table answers the one-sided
    question for every file; this answers the shape question for the files it
    applies to.
    """
    got = [r for r in rows
           if r.get("our_filtered_frames") or r.get("orig_filtered_frames")
           or r.get("our_cutoff_changes") or r.get("orig_cutoff_changes")]
    if not got:
        return []
    out = [
        "",
        "## Filter: does the cutoff move like the original's?",
        "",
        "Both sides of the two filter columns, for the files where either "
        "side filters at all. `filt` is the one-sided question -- do we "
        "filter where the original filters -- and `cut` is the other one, "
        "which no count answers: Deep_Strike went 481 cutoff writes to 1515 "
        "under an earlier filter reader, an overshoot rather than an "
        "absence, and a write count reads the same whether we sweep the same "
        "band in finer steps or sweep three times as far.",
        "",
        "* **frames** -- a voice routed into the filter with a passband "
        "selected, ours/original (the `filt` column).",
        "* **writes** -- frames on which the cutoff value changed.",
        "* **travel** -- summed frame-to-frame movement of the cutoff: how "
        "far it actually goes, independent of how many steps it takes.",
        "* **sweep** -- our travel over the original's (the `cut` column). "
        "Near 1.0 is the "
        "right answer even when the write counts differ, because the same "
        "sweep sampled twice as finely is the same sweep. Well over 1.0 is "
        "the overshoot to expect from Goattracker's filter table, which "
        "steps for a fixed tick count where the player's sweep is bounded by "
        "its own counter.",
        "",
        "| File | frames | writes | travel | sweep |",
        "|---|---:|---:|---:|---:|",
    ]
    for r in sorted(got, key=lambda r: r["file"].lower()):
        sweep = r.get("cutoff_sweep")
        out.append(
            f"| {r['file']} | {_one_sided(r, 'filtered_frames')} | "
            f"{_one_sided(r, 'cutoff_changes')} | "
            f"{r.get('our_cutoff_travel', 0):,}/"
            f"{r.get('orig_cutoff_travel', 0):,} | "
            f"{'-' if sweep is None else f'{sweep:.2f}x'} |")
    return out


def widened_rows(rows: list[dict]) -> list[dict]:
    """The rows `window_floor` traced over their own length rather than `-t`,
    by file name -- the set the report names, so a reader of the table can
    tell a whole-tune score from a prefix without opening the JSON."""
    return sorted((r for r in rows if r.get("window_widened_to")),
                  key=lambda r: r["file"].lower())


def looped_rows(rows: list[dict]) -> list[dict]:
    """The never-ending rows `loop_window` traced past `-t`, by file name."""
    return sorted((r for r in rows if r.get("window_looped_to")),
                  key=lambda r: r["file"].lower())


def _window_note(rows: list[dict], args) -> str:
    """The header's account of the per-file window, appended to the `-t`
    figure so the two cannot be read apart: `-t` is a floor, and this says
    how many rows sit above it and how far."""
    looped = looped_rows(rows)
    if looped:
        top = max(r["window_looped_to"] for r in looped)
        return (f" `-t` is a floor: {len(looped)} file(s) whose original "
                f"never ends are traced over one pass of their own loop "
                f"(`loop_extent`) instead, up to {top} s (cap "
                f"{LOOP_WINDOW_CAP} s; `window_looped_to` in `--json`)."
                + _window_note_ended(rows))
    return _window_note_ended(rows)


def _window_note_ended(rows: list[dict]) -> str:
    widened = widened_rows(rows)
    if not widened:
        return ""
    top = max(r["window_widened_to"] for r in widened)
    return (f" `-t` is a floor: {len(widened)} file(s) whose original the "
            f"length probe found ending past it are traced over their own "
            f"length instead, up to {top} s (named below).")


def report(rows: list[dict], args) -> str:
    # A row whose traced subtune came back as an empty stub is a measurement
    # of gt2reloc, not of the converter. It stays in the table, marked, but
    # averaging it in would put a known-meaningless number into the headline.
    # "window empty" is excluded for the same reason: nothing played on either
    # side, so the 0% it would contribute measures the window, not the file.
    measured = [r for r in rows if r["status"] in ("measured", "silent")
                and not r.get("traced_subtune_dropped")]
    excluded = [r for r in rows if r.get("traced_subtune_dropped")]
    out = [
        f"# Fidelity report",
        "",
        f"Generated by `python/fidelity.py` (h2g {__version__}"
        f"{', ' + args.label if args.label else ''}), "
        f"{args.seconds} s of "
        + ("each file's default subtune (PSID `startSong`)"
           if args.subtune == "auto" else f"subtune {args.subtune}")
        + f", {len(rows)} file(s)."
        + _window_note(rows, args),
        "",
        "Each row converts the .sid with its preset options, packs the result "
        "back to a .sid with `gt2reloc`, traces both with `siddump`, and "
        "compares the **note attacks** -- the notes siddump prints bare, which "
        "are the ones the player gate-retriggers.",
        "",
        "* **melody** -- similarity of the attack sequence with consecutive "
        "repeats collapsed: the right notes in the right order. Collapsed "
        "means it cannot see a re-struck note -- a re-articulation reads "
        "here only as the sequence getting longer, never as a wrong note.",
        "* **seq** -- the same without collapsing, so a note struck eight times "
        "where the original struck it once counts against it.",
        "* **retrig** -- our attacks over the original's. 1.0 is right; higher "
        "means we re-strike held notes.",
        "* **pitch** -- Jaccard overlap of the distinct pitches played.",
        "* **slides** -- frames on which a voice's frequency moved without "
        "being retriggered (vibrato, portamento, any bend), ours over the "
        "original's. Every other column is blind to these: they happen "
        "*within* a note, so a change that only adds or removes pitch "
        "movement leaves melody, seq and retrig identical.",
        "* **tie** -- how many times as often we change a voice's note "
        "WITHOUT re-gating it (siddump's parenthesised `(C-4 ...)` form), "
        "ours over the original's -- articulation, not travel. A tie adds "
        "zero to **bend** by construction and is not one of the frames "
        "**slides** counts, so a conversion that re-attacks or drops every "
        "legato note reads clean on both. It is siddump's note-table "
        "classification, not a player fact, and it is a count ratio "
        "rather than a share because the share's denominator holds "
        "slides, which scale with the sampling rate. **Biased low against "
        "our side on every multiplier>1 row** -- siddump sees one of "
        "every `-m` calls, so a tie that lands and moves on inside one "
        "frame is never printed for us: 9% (Saboteur_II) and 7% "
        "(Food_Feud) of our ties at v0.5.487, one-directional; "
        "`--equal-calls` removes it. `-` is an original with no ties.",
        "* **bend** -- our pitch *travel*: the summed magnitude of every "
        "frequency move siddump printed as a bend (`(+ xxxx)` / `(- xxxx)`, "
        "the frames **slides** counts) -- "
        "over the original's. The other half of **slides**, and the half a "
        "count cannot answer: a bend taken in steps ten times too large moves "
        "the same frames and goes ten times as far. It is also the half that "
        "does not care how siddump *printed* the movement, which matters "
        "because it prints a bare delta or a parenthesised note depending on "
        "where the new frequency lands, so a change in step size shifts "
        "frames between the two forms and **slides** counts only one of them. "
        "It is siddump's own number rather than a difference of the frequency "
        "column: differencing counted note changes as bends, both the tie form "
        "and the bare frequency write a note start makes on a frame of its own "
        "-- which put Zoolook at 121,107 units against about 3,400 of printed "
        "bending. `-` is an original whose pitch never moves within a note. "
        "**Blind to pattern-stair steps:** a rise rendered as one pattern "
        "note per row is printed by siddump as ties/attacks, which this "
        "column never sums, so it reads 0.00x for a conversion whose pitch "
        "travels as far (Las_Vegas_Video_Poker subtunes 9 and 10: our bend "
        "0 against the original's 2046 and 2270, our travel 11466 against "
        "589 and 453642 against 320698; measured at v0.5.542, -t 60). "
        "**travel** counts those steps.",
        "* **wave** -- per-frame agreement of the waveform *class* (the "
        "waveform-select nibble of $D404: triangle/saw/pulse/noise, with a "
        "combined waveform its own class and the gate/sync/ring/test bits "
        "ignored), carried forward between register writes. Frames where "
        "both sides select no waveform are not counted.",
        "* **noise** -- frames on which the voice's waveform included noise "
        "(bit 7), ours over the original's. A nonzero left of a zero right "
        "is a drum tick the conversion invented.",
        "* **gate** -- overlap of the frames on which each side has the voice *released*: `|both off| / |either off|`. Every other register column here ignores $D404's gate bit, and **wave** says why -- a gated-off voice keeps its waveform latched, so folding the gate into a timbre score would count every note-length disagreement twice. The cost of that exclusion was invisible until a change that only opens and closes the gate (`--rest-keyoff`, 19 files) moved one number on one file. Scored over the gate-off frames alone because both sides hold it on most of the time. It **rises when notes are removed** -- fewer attacks, more silence -- so read it beside **retrig** and the two attack counts, never on its own.",
        "* **adsr** -- per-frame agreement of the envelope registers "
        "($D405/$D406, the 16-bit pair), carried forward between "
        "writes exactly as **wave** is. Frames where neither side has ever "
        "set an envelope are not counted. **Blind to the release nibble on "
        "a file converted with `cut_release`** (every preset file): that "
        "option zeroes it on our side, so only AD and sustain are compared "
        "there; `adsr_exact` in the JSON is the whole pair.",
        "* **pul** -- how many times the duty cycle moved, ours over the "
        "original's. A count rather than an agreement: two players sweeping "
        "the same pulse from different phases share almost no frame values, "
        "and the defect this watches is a *frozen* width, not a wrong one.",
        "* **filt** -- frames on which a voice is routed into the filter "
        "*and* a passband is selected, ours over the original's. One-sided "
        "like **noise**: a nonzero left of a zero right is a filter the "
        "conversion invented.",
        "* **cut** -- our cutoff *travel* -- its summed frame-to-frame "
        "movement -- over the original's. The second filter question, and "
        "the one no count answers: the same sweep taken in finer steps "
        "doubles the write count and travels exactly as far, while a sweep "
        "that runs past the player's own counter travels further at the same "
        "count. `-` is an original that never moves it. Both sides' raw "
        "numbers are under *Filter*, below.",
        "* **band** -- of the frames on which EITHER side filters, the share "
        "on which both do and select the same $D418 passband (low/band/high "
        "pass), aligned on the startup lag as **wave** is. **filt** counts "
        "any passband, so filtering on the right frames through the wrong "
        "output reads 1.00x there and low here. Ignores cutoff, resonance, "
        "which voices are routed and the volume nibble. `-` on a run taken "
        "with `--vice` (no lag) or where neither side filters.",
        "* **bnote** -- the band-pass frames only, each counted from the "
        "last attack of a routed voice on its own side, then the two "
        "offset histograms compared (sum of mins over sum of maxes). Needs "
        "no startup lag, so it reads whether a drum blip sits in the right "
        "place in its note where **band** charges it for the note's onset. "
        "Pure band-pass only; `-` where neither side has one.",
        "* **poff** -- how far the duty cycle has travelled from the width a "
        "note opened on, at each frame offset (1-16) from its own attack, per "
        "instrument, ours against the original's. Read from each side's own "
        "attacks and as a displacement, so neither the startup lag nor the "
        "sweep's global phase is scored (**pphase** is where a note opens). "
        "Unsigned: a sweep running the wrong direction at the right rate "
        "reads correct. `-` on a `--vice` run, or where no instrument is "
        "swept by either side; the JSON counts, per side, the static, "
        "unpaired, unset and short material left out.",
        "* **cfrm** -- the cutoff value itself, frame for frame, on the "
        "frames the original filters, lag-aligned like **band**: full credit "
        "within two high-register steps, none at a further eighth of the "
        "range, circular so a sweep's wrap is not a full-scale error. "
        "**cut** is a travel ratio and reads 1.00x for the right distance "
        "through the wrong band or a frame late. A frame ours does not "
        "filter scores 0; a frame only ours filters is counted in the JSON "
        "and left to **filt** and **band**. `-` on a `--vice` run or where "
        "the original never filters.",
        "",
        "* **depth** -- how far our vibrato *swings*, over the original's: "
        "the median peak-to-peak excursion of the frequency within a note, as "
        "a fraction of the pitch it swings around, taken per instrument and "
        "then across instruments. **vib** is the rate and this is the size of "
        "the step, the same pairing as **slides**/**bend** and "
        "**filt**/**cut** -- a count of reversals reads identically whether "
        "the oscillator moves a comma or a whole tone. Notes are cut at gate "
        "rising edges, never at siddump's printed note *name*, which flickers "
        "while a vibrato runs; each reading spans three consecutive turning "
        "points rather than two, so any slide underneath the oscillation "
        "cancels instead of being counted as depth. Measured **only on the "
        "records that carry a non-zero vibrato byte and no competing "
        "pitch-moving effect bit** in the player's own instrument table: over "
        "every oscillating note instead, the statistic picks up portamento "
        "slides and drum sweeps and reports 273% and 397% \"depths\", and "
        "over the vibrato byte alone it reads Commando at 59% of pitch (eight "
        "semitones) from records that also carry a drum. `-` is a file whose "
        "player has no vibrato routine, or one where no such instrument "
        "oscillates on both sides -- a side emitting *no* oscillation drops "
        "out of this column entirely, so read it beside **vib**, which is "
        "where a missing oscillation shows up.",
        "* **osplit** -- `ours/original` frames where a voice holds exactly "
        "two frequencies an octave apart inside one frame, the rarer on at "
        "least 120 of its 312 rasterlines: the 100 Hz trill a per-call "
        "two-entry wavetable loop makes at `-S2`, which siddump reads as a "
        "steady tone. `-` without `--vice`; `!` where the original never "
        "does it. Counts a ratio of 2^k (k <= 3), not only 2. Blind to a "
        "trill over more than two values and to a pair with a sign-extended "
        "member siddump did not see, which is refused. Read it over a "
        "window of at least 2250 frames (`-t 45`): Monty's and Devils_Galop's "
        "octave arps start at frame ~1818, Warhawk's at ~2080.",
        "* **aud** -- per-frame agreement of the rendered sound's log-mel "
        "spectrum with the level removed: timbre, filter movement, envelope "
        "shape -- what no register column can see. Both sides are rendered "
        "by `sidplayfp` at identical settings and aligned on their loudness "
        "envelopes inside a bounded window. Frames both sides spend silent "
        "carry no weight, and so do mel bands both sides leave at the floor "
        "-- a sparse signal floors most of a 64-band spectrum, and counting "
        "those as agreement read two tones an octave apart at 0.90. It "
        "**rises when a change removes events**, exactly as **wave** does, so "
        "read it beside **retrig** and the two attack counts. `-` is a run "
        "taken without `--sound`, or a render that failed. **AND ITS OWN "
        "CALIBRATION CURRENTLY FAILS**: docs/SOUND-CALIBRATION.md reports "
        "`pass: false` -- a one-frame shift of either side moves this column "
        "by 0.034, while the three documented fixes it was tested against "
        "move it by 0.012, -0.019 and -0.005. Two of those are the WRONG "
        "SIGN, because a per-frame agreement falls when a fix unmasks a "
        "defect the old behaviour hid. It is also **blind to a clock** -- a "
        "wrong tempo or multiplier plays the same sounds at the wrong times "
        "-- so read **len** and **drift** for that, never this column; the "
        "calibration validates its clock pairs on those two. Treat it as a "
        "coarse guard against "
        "gross breakage until that is resolved, never as a verdict. A "
        "one-frame drum pitch fix is **below its floor**: it credits a noise "
        "pitch only where the event lands on the same frame on both sides, "
        "so such a fix is capped near 0.001-0.003 over 60 s against the "
        "0.0077 floor (Monty 0.5.394 -> 0.5.395, evidence "
        "C:/t/monty-drum-aud/classes.txt); read `our_noise_pitch` for it.",
        "* **loud** -- per-frame agreement of the rendered loudness envelope; "
        "reads the master-volume nibble through the render. `--json` also "
        "carries `loud_ratio`, our overall level over the original's.",
        "* **vol** -- the $D418 low nibble (master volume) frame for frame, "
        "lag-aligned; the register-side twin of **loud**. `--json` carries "
        "`vol_ratio` (modal nibble, ours over the original's, comparable to "
        "`loud_ratio`) and `vol_informative` (either side off $F). "
        "**End-of-frame blind**: siddump keeps the register's value at the "
        "end of the play call, so a digi engine driving $D418 within the "
        "frame reads as a level.",
        "* **rate** -- how fast our subtune ticks against the original's on "
        "PAL, read from the PSID speed field and gt2reloc's CIA stub on both "
        "sides (`call_rate.py`); `!` past 0.1%. **Every siddump column is "
        "blind to it**: siddump calls both sides once a row whatever either "
        "header says, so a CIA-timed original packed on the VBI read melody "
        "100% at 0.84x speed. `-` where the original's header does not hold "
        "its rate (RSID, NTSC-only, or an unread timer write).",
        "",
        "| File | orig | ours | retrig | melody | seq | pitch | slides | bend | travel | tie | tiefr | vib | depth | drift | wave | onset | otime | noise | nrun | hold | holdnf | holdn | gate | gatenf | tail | adsr | adsrnf | pul | pspan | pphase | poff | filt | cut | cfrm | band | bnote | len | cov | osplit | aud | loud | vol | sync | ring | ctrl | cents | res | route | rate | status |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    # Derived from the header rather than hardcoded. It WAS hardcoded, at 21
    # against a header that wanted 23, so every `not converted` row had been
    # two cells short for as long as the count had drifted -- and adding
    # `pphase` widened the gap rather than causing it. A number that has to be
    # kept in step with a string is a number that will not be.
    _header = next(l for l in reversed(out) if l.startswith("| File |"))
    _dashes = len(_header.strip().strip("|").split("|")) - 2
    for r in sorted(rows, key=lambda r: r["file"].lower()):
        if r["status"] not in ("measured", "silent", "window empty"):
            out.append(
                f"| {r['file']} |" + " - |" * _dashes + f" {r['status']} |")
            continue
        rr = r["retrigger_ratio"]
        status = r["status"]
        if r.get("traced_subtune_dropped"):
            status += " -- **not comparable**"
        noise = _one_sided(r, "noise_frames")
        out.append(
            f"| {r['file']} | {r['orig_attacks']} | {r['our_attacks']} | "
            f"{'-' if rr is None else f'{rr:.2f}'} | {_fmt_pct(r['melody'])} | "
            f"{_fmt_pct(r['sequence'])} | {_fmt_pct(r['pitch_jaccard'])} | "
            f"{r.get('our_slides', 0)}/{r.get('orig_slides', 0)} | "
            f"{'-' if r.get('bend_ratio') is None else f'{r["bend_ratio"]:.2f}x'} | "
            f"{'-' if r.get('travel_ratio') is None else f'{r["travel_ratio"]:.2f}x'} | "
            f"{'-' if r.get('tie_ratio') is None else f'{r["tie_ratio"]:.2f}x'} | "
            f"{_fmt_pct(r.get('tie_agreement'))} | "
            f"{'-' if r.get('reversal_ratio') is None else f'{r["reversal_ratio"]:.2f}x'} | "
            f"{_fmt_depth(r)} | "
            f"{_fmt_drift(r)} | "
            f"{_fmt_pct(r.get('wave'))} | {_fmt_pct(r.get('onset_agreement'))} | "
            f"{_fmt_pct(r.get('onset_timing'))} | "
            f"{noise} | "
            f"{_fmt_pct(r.get('noise_run_agreement'))} | "
            f"{_fmt_hold(r)} | "
            f"{_fmt_pct(r.get('sound_run_agreement_nofetch'))} | "
            f"{_fmt_pct(r.get('holdn'))} | "
            f"{_fmt_pct(r.get('gate'))} | "
            f"{_fmt_pct(r.get('gate_nofetch'))} | "
            f"{_fmt_pct(r.get('release_tail_agreement'))} | "
            f"{_fmt_pct(r.get('adsr'))} | {_fmt_pct(r.get('adsr_nf'))} | "
            f"{_one_sided(r, 'pulse_changes')} | "
            f"{'-' if r.get('pulse_span') is None else f'{r["pulse_span"]:.2f}x'} | "
            f"{'-' if r.get('pulse_phase') is None else f'{r["pulse_phase"]:.2f}x'} | "
            f"{_fmt_pct(r.get('pulse_offset'))} | "
            f"{_one_sided(r, 'filtered_frames')} | {_fmt_sweep(r)} | "
            f"{_fmt_pct(r.get('cutoff_frame'))} | "
            f"{_fmt_pct(r.get('passband_agree'))} | "
            f"{_fmt_pct(r.get('passband_note'))} | {_fmt_length(r)} | {_fmt_coverage(r)} | {_fmt_osplit(r)} | "
            f"{_fmt_pct(r.get('aud'))} | {_fmt_pct(r.get('loud'))} | "
            f"{_fmt_pct(r.get('vol'))} | "
            f"{_fmt_ratio(r.get('sync'))} | {_fmt_ratio(r.get('ring'))} | "
            f"{_fmt_pct(r.get('ctrl'))} | "
            f"{_fmt_pct(r.get('pitch_cents_agreement'))} | "
            f"{_fmt_pct(r.get('res'))} | {_fmt_pct(r.get('route'))} | "
            f"{_fmt_rate(r)} | {status} |")

    fo = fetch_only_files(rows)
    if fo:
        out += [
            "",
            "## Fetch-only songs: `hold` is a ceiling, graded on `holdnf`",
            "",
            f"**{len(fo)}** file(s) read `hold` below 100% and every "
            "instrument they miss is `hold_census`'s `fetch` kind -- one "
            "frame short in an unchanged slot, the next-note fetch frame. "
            "The frame is the firstwave `$09` (TEST+gate, no waveform "
            "nibble) our note-init call writes as the LAST frame of every "
            "slot (`gatetimer & $3f` calls early, `player.s:1090-1098`; at "
            "`-S1` a call is a frame; `_hard_restart_ticks` never returns "
            "0): `hold` counts frames with a waveform nibble, so ours stops "
            "one short. Measured at v0.5.668 (`lastagg`): the last frame of "
            "1163 of 1163 of Chimera's `fetch` notes, 1196 of 1196 of "
            "Zoids' and 2400 of 2400 of Commando's is `$09`; the "
            "original's is `$40`/`$80`/`$10`. It is therefore not an "
            "unavoidable ceiling: `gate_off_firstwave_instruments` removes "
            "it per instrument (Hunter_Patrol, Lightforce, "
            "Last_V8_C128_version and Las_Vegas_Video_Poker went hold 0% -> "
            "100% at v0.5.663), and `--no-test-restart` is the other lever. "
            "A song listed here stays at its figure where a printed column "
            "refuses the option (it switches `hold_travel` off song-wide, "
            "`goatwriter/build.py`) or a record says leave it -- see "
            "`todo.md`, 'Hold A', and `closed.jsonl`. Their `hold` cell "
            "reads `(ceiling)` and `holdnf` is the figure to grade; one "
            "`slot`, `short` or other kind on any instrument takes a song "
            "out of this list.",
            "",
            "| File | hold | holdnf | instruments `fetch` / `match` |",
            "|---|---:|---:|---|",
        ]
        for r in fo:
            n, f = r.get("sound_run_instruments") or 0, r["sound_run_fetch"]
            out.append(f"| {r['file']} | "
                       f"{_fmt_pct(r.get('sound_run_agreement'))} | "
                       f"{_fmt_pct(r.get('sound_run_agreement_nofetch'))} | "
                       f"{f} / {n - f} |")

    mo = modal_only_files(rows)
    if mo:
        out += [
            "",
            "## Modal-tie songs: `hold` reads a tie, graded on `holdn`",
            "",
            f"**{len(mo)}** file(s) read `hold` below 99% and every "
            "instrument they miss is `slot`, `short`, `long`, `gap` or "
            "`thin` with its own `holdn` of at least .98. `hold` compares "
            "the MODE of an instrument's held lengths, so a key with two or "
            "three near-equal bins breaks the tie one way for the original "
            "and the other for ours and scores the instrument 0 although "
            "its notes agree. Their `hold` cell reads `(modal)` and `holdn` "
            "is the figure to grade; one `fetch` instrument or one under "
            ".98 takes a song out of this list. Needs `--hold-census`.",
            "",
            "| File | hold | holdn | missed instruments (`holdn`) |",
            "|---|---:|---:|---|",
        ]
        for r in mo:
            miss = ", ".join(
                f"`${c['adsr']:04X}` {c['kind']} ({c['holdn']:.3f})"
                for c in r["hold_census"] if c["kind"] != "match")
            out.append(f"| {r['file']} | "
                       f"{_fmt_pct(r.get('sound_run_agreement'))} | "
                       f"{_fmt_pct(r.get('holdn'))} | {miss} |")

    if measured:
        n = len(measured)
        out += [
            "",
            "## Summary",
            "",
            f"- measured: **{n}** of {len(rows)}"
            + (f" ({len(excluded)} further file(s) packed, but the traced "
               "subtune came back as an empty stub -- see below -- so they are "
               "in the table and out of these averages)" if excluded else ""),
            f"- mean melody similarity: **{_fmt_pct(sum(r['melody'] for r in measured) / n)}**",
            f"- mean sequence similarity: **{_fmt_pct(sum(r['sequence'] for r in measured) / n)}**",
            f"- mean pitch overlap: **{_fmt_pct(sum(r['pitch_jaccard'] for r in measured) / n)}**",
        ]
        slow = [r for r in measured if rate_mismatch(r)]
        out.append(
            f"- call rate: **{len(slow)}** file(s) tick at a rate other than "
            "the original's"
            + (": " + "; ".join(
                f"{r['file']} {r['our_tick_hz']} Hz against "
                f"{r['orig_call_hz']} Hz" for r in slow) if slow else "")
            + f"; {sum(r.get('call_rate') is None for r in measured)} "
            "unread (`-`)")
        waved = [r for r in measured if r.get("wave") is not None]
        if waved:
            o_noise = sum(r.get("orig_noise_frames", 0) for r in waved)
            u_noise = sum(r.get("our_noise_frames", 0) for r in waved)
            invented = [r for r in waved
                        if r.get("our_noise_frames") and not r.get("orig_noise_frames")]
            u_fw = sum(r.get("our_noise_firstwave_frames", 0) for r in waved)
            out += [
                f"- mean wave agreement: **{_fmt_pct(sum(r['wave'] for r in waved) / len(waved))}**"
                f" ({len(waved)} file(s))",
                f"- noise frames, ours/original: **{u_noise}/{o_noise}**"
                + (f"; **{len(invented)}** file(s) play noise where the "
                   "original never does (marked `!` above)" if invented else ""),
            ]
            short = [r for r in waved
                     if r.get("our_noise_frames", 0) < r.get("orig_noise_frames", 0)
                     and r.get("our_noise_firstwave_frames")]
            if short:
                # The deficit is mostly the firstwave frame, which is not
                # noise: say so, per file, so `ours < original` is not read as
                # an emission defect. What is left is startup and placement.
                out.append(
                    f"  - **{u_fw}** of our frames are a silent firstwave "
                    "test-bit frame opening a noise note (the `$09` every "
                    "attack spends; not noise, so the count loses one frame "
                    "per note -- `no_test_restart` replaces it with `$FF`, "
                    f"which counts). Of the **{len(short)}** file(s) short of "
                    "the original, deficit = firstwave + rest (startup, "
                    "placement): "
                    + "; ".join(
                        f"{r['file']} {r['orig_noise_frames'] - r['our_noise_frames']}"
                        f" = {r['our_noise_firstwave_frames']} + "
                        f"{r['orig_noise_frames'] - r['our_noise_frames'] - r['our_noise_firstwave_frames']}"
                        for r in sorted(short, key=lambda r: r["file"].lower())))
            # `nrun` reads `-` for a file whose noise the window CUT as well
            # as for one without noise, and the table cannot tell them apart.
            # Name the first kind: an original whose every noise run touched
            # the window edge contributed no instrument to the comparison.
            # A file whose original also sounds gate-off noise belongs to the
            # third cause's sentence below, where its edge runs are printed
            # too -- "ONLY in runs the window cut" would be false for it.
            edge_declined = [
                r for r in waved
                if not r.get("noise_run_instruments")
                and r.get("noise_run_orig_edge_runs")
                and not r.get("noise_run_orig_only")
                and not r.get("noise_run_orig_gate_off_runs")]
            if edge_declined:
                out.append(
                    f"  - `nrun` declined **{len(edge_declined)}** file(s) "
                    "whose original sounds noise ONLY in runs the window "
                    "cut, so no length could be measured -- a `-` that is "
                    "a finding, not a gap: "
                    + "; ".join(
                        f"{r['file']} (original {r['noise_run_orig_edge_runs']} "
                        f"edge run(s), {r['noise_run_orig_edge_frames']} of "
                        f"{r.get('orig_noise_frames', 0)} noise frames; ours "
                        f"{r.get('noise_run_ours_only', 0)} uncut instrument(s), "
                        f"{r['noise_run_ours_edge_runs']} edge run(s), "
                        f"{r['noise_run_ours_edge_frames']} frame(s))"
                        for r in sorted(edge_declined,
                                        key=lambda r: r["file"].lower())))
            # The third cause: the gate-AND reads no run at all because the
            # original sounds its noise with the gate closed (see
            # `noise_gate_off_runs`) -- a blindness, not an absence.
            gate_off_declined = [
                r for r in waved
                if not r.get("noise_run_instruments")
                and r.get("noise_run_orig_gate_off_runs")
                and not r.get("noise_run_orig_only")]
            if gate_off_declined:
                out.append(
                    f"  - `nrun` declined **{len(gate_off_declined)}** file(s) "
                    "whose original sounds its noise under a CLOSED gate, "
                    "which the column does not read -- a blindness, not an "
                    "absence: "
                    + "; ".join(
                        f"{r['file']} (original "
                        f"{r['noise_run_orig_gate_off_runs']} gate-off run(s), "
                        f"{r['noise_run_orig_gate_off_frames']} of "
                        f"{r.get('orig_noise_frames', 0)} noise frames, "
                        f"{r.get('noise_run_orig_edge_runs', 0)} edge run(s); "
                        f"ours {r.get('noise_run_ours_only', 0)} gated "
                        f"instrument(s), "
                        f"{r.get('noise_run_ours_gate_off_runs', 0)} gate-off "
                        f"run(s))"
                        for r in sorted(gate_off_declined,
                                        key=lambda r: r["file"].lower())))
            # A file the fallback RESCUED: its figure is not the gate-AND
            # reading every other row carries, so say which rows they are.
            rescued = [r for r in waved if r.get("noise_run_audible_fallback")]
            if rescued:
                out.append(
                    f"  - `nrun` read **{len(rescued)}** file(s) from AUDIBLE "
                    "noise runs (gate open or inside the release the last "
                    "gate drop latched) because the gate-AND paired no "
                    "instrument -- the column's fallback, not its primary "
                    "reading: "
                    + "; ".join(
                        f"{r['file']} ({r['noise_run_matched']}/"
                        f"{r['noise_run_instruments']} instrument(s) agree)"
                        for r in sorted(rescued,
                                        key=lambda r: r["file"].lower())))
        gated = [r for r in measured if r.get("gate") is not None]
        if gated:
            ringing = sum(r.get("gate_ours_ringing", 0) for r in gated)
            silent = sum(r.get("gate_ours_silent", 0) for r in gated)
            out.append(
                f"- mean gate overlap: "
                f"**{_fmt_pct(sum(r['gate'] for r in gated) / len(gated))}**"
                f" ({len(gated)} file(s)); **{ringing}** frame(s) sustaining a "
                f"voice the original released, **{silent}** the other way "
                "round")
        drifted = [r for r in measured
                   if r.get("drift_per_1000") is not None]
        if drifted:
            # A **median** of the magnitudes, not a mean: the distribution is
            # 37 exact zeros and a tail out to -298, so a mean reports the
            # tail and a median reports the corpus. Counted separately because
            # "how many files drift at all" is the useful number and an
            # average over mostly-zeros hides it.
            moving = [r for r in drifted if abs(r["drift_per_1000"]) >= 0.005]
            mags = sorted(abs(r["drift_per_1000"]) for r in moving)
            worst = max(drifted, key=lambda r: abs(r["drift_per_1000"]))
            med = mags[len(mags) // 2] if mags else 0.0
            # Counted, not asserted: `drift_gate_skip` is set per row by
            # `_drift_gate_skip_declined`, which re-detects the player and
            # asks `effective_frames` itself whether it corrected for the
            # outer gate's skip counter. A stale literal here (v0.5.288's
            # "17") is exactly what went wrong -- Human_Race's tempo fix at
            # v0.5.330 took its drift to 0.00 and moved it out of `moving`
            # without anyone re-counting the sentence that names the cause.
            skip_declined = sum(1 for r in moving if r.get("drift_gate_skip"))
            out.append(
                f"- drift: **{len(drifted) - len(moving)}** of {len(drifted)} "
                f"file(s) hold the original's timing exactly; the other "
                f"**{len(moving)}** part company at a median "
                f"**{med:.1f}** frame(s) per 1000, worst "
                f"**{worst['drift_per_1000']:+.1f}** "
                f"({worst['file']}, {abs(worst.get('drift_total', 0)):.0f} "
                f"frame(s) across the window). Negative is early."
                + (f" On **{skip_declined}** file(s) this is exactly "
                   "`-1/(skip+1)`, the outer gate's skipped call, which "
                   "`effective_frames` declines to correct when the "
                   "corrected row cannot be packed" if skip_declined else ""))
        adsred = [r for r in measured if r.get("adsr") is not None]
        if adsred:
            out.append(
                f"- mean ADSR agreement: "
                f"**{_fmt_pct(sum(r['adsr'] for r in adsred) / len(adsred))}**"
                f" ({len(adsred)} file(s))")
            cut = [r for r in adsred if r.get("release_tail_agreement")]
            if cut:
                out.append(
                    "  - **`adsr` reads lower on the files whose player kills "
                    "the envelope at a note's end** (`--cut-release`). Those "
                    "players write the record verbatim at the attack and zero "
                    "both envelope registers when an untied note ends, so the "
                    "release nibble they carry never acts; we emit 0 for it, "
                    "which sounds the same and reads as a mismatch here. "
                    "Attack, decay and sustain are unchanged, and only the "
                    "instruments whose effect routine does not overwrite the "
                    "cut are affected (goatwriter.EFFECT_PER_FRAME). `tail` is "
                    "the column that reflects what the envelope does.")
        out += _register_summary(measured)
        ratios = [r["retrigger_ratio"] for r in measured if r["retrigger_ratio"]]
        if ratios:
            out.append(f"- median retrigger ratio: **{sorted(ratios)[len(ratios) // 2]:.2f}**")
        slowed = [r for r in measured if r.get("multiplier", 1) > 1]
        if slowed:
            mean_ok = sum(r["melody"] for r in measured if r.get("multiplier", 1) == 1)
            n_ok = n - len(slowed)
            traced = sorted({r.get("traced_calls_per_frame", 1) for r in slowed})
            # "advances a row every 2 frames" / "-S2" used to be hardcoded
            # here, so a multiplier-3 file's paragraph named -S2 in one
            # clause and -m3 (correctly, via `traced`) two clauses later --
            # e.g. Saboteur_II. Name the actual multiplier(s) `slowed`
            # carries instead of assuming the commonest one.
            mults = sorted({r.get("multiplier", 1) for r in slowed})
            if len(mults) == 1:
                m = mults[0]
                mech = (
                    f"Their player advances a row every {m} frames, which "
                    f"Goattracker reaches only by being called {m} times a "
                    f"frame, so they are packed with `gt2reloc -S{m}` -- a "
                    f"CIA stub at the init address that reprograms timer A "
                    f"to 50.125x{m} Hz (greloc.c:140, :1616).")
            else:
                mech = (
                    "Each one's player advances a row every `multiplier` "
                    "frames, which Goattracker reaches only by being called "
                    "`multiplier` times a frame, so it is packed with "
                    "`gt2reloc -S<multiplier>` -- a CIA stub at the init "
                    "address that reprograms timer A to "
                    "50.125x`multiplier` Hz (greloc.c:140, :1616). This "
                    "run's multipliers: " + ", ".join(f"-S{m}" for m in mults)
                    + ".")
            out.append(
                f"- **{len(slowed)} of these {n} files are played faster than "
                "50Hz and are traced that way.** " + mech + " Stock siddump "
                "cannot see that: it calls the play routine `seconds x 50` "
                "times whatever the PSID speed field says "
                "(siddump.c:309/325), which traced every one of these files "
                "at half speed until v0.5.99. The `tools/siddump-rt` build "
                "takes `-m` and this run passed "
                + (f"`-m{traced[0]}`" if len(traced) == 1
                   else "each song its own multiplier")
                + ", so both sides now sit on one real-time axis."
                + (f" Excluding them, mean melody similarity is "
                   f"**{_fmt_pct(mean_ok / n_ok)}** over {n_ok} file(s)."
                   if n_ok else ""))
            both = [r for r in slowed if r.get("melody_at_1x") is not None]
            if both:
                faster = [r for r in both if r["melody"] > r["melody_at_1x"] + 0.02]
                slower = [r for r in both if r["melody_at_1x"] > r["melody"] + 0.02]
                out.append(
                    f"- Scoring the same conversion at 1 call per frame as "
                    f"well, **{len(faster)}** score better at the packed rate "
                    f"and **{len(slower)}** at 50Hz. **Do not read that as "
                    f"the second group wanting `-S1`** -- v0.5.99 did, and "
                    "`--pace` refuted it: timed against the original over "
                    "difflib-matched notes, 32 of the 33 are closer to the "
                    "original's speed at the rate they are packed for. "
                    "`melody` is a sequence ratio inside a fixed window, and "
                    "the two errors are not symmetric there -- a conversion "
                    "playing too fast reaches past the window and is charged "
                    "for the surplus, one playing too slow returns a prefix. "
                    "What those files really carry is a *row length* error of "
                    "10-33%, which is a different defect in a different place "
                    "(see `--pace`).")
        off0 = sorted(r["file"] for r in rows if r.get("subtune")
                      and r.get("subtune_pinned") is None)
        if off0:
            out.append(
                f"- {len(off0)} file(s) are traced at a subtune other than 0, "
                "because their PSID header names another one as the default. "
                "Subtune 0 is not always the tune: Samantha Fox Strip Poker's "
                "is a one-note stub, and comparing a correct conversion "
                "against it scored 5% where its real startSong scores 89%. "
                f"({', '.join(off0)})")
        shifted = sorted(
            f"{r['file']} ({r['subtune']}->{r['matched_subtune']}"
            + (", pinned" if r.get("subtune_pinned") is not None else "") + ")"
            for r in rows
            if r.get("matched_subtune") is not None
            and r["matched_subtune"] != r.get("subtune"))
        if shifted:
            out.append(
                f"- **{len(shifted)} file(s) are scored against a subtune of "
                "*ours* other than the one traced in the original.** There are "
                "TWO causes and this line cannot tell them apart. The benign "
                "one is that our numbering shifts when `gt2reloc` drops a "
                "subtune whose orderlist exceeds Goattracker's limit. The "
                "other is a CONVERTER DEFECT: our `.sng` emitting its subtunes "
                "in the wrong order, which looks identical here because the "
                "search simply keeps whichever of ours matches best. That is "
                "not hypothetical -- until `f63caa1` Action Biker, Samantha Fox "
                "Strip Poker and Spellbound all read their track table six "
                "bytes early, at a scratch buffer, and shipped `.sng`s whose "
                "subtunes played in the wrong order for the life of the "
                "converter. Every column read fine throughout, because this "
                "search was finding the right counterpart and scoring it. **A "
                "non-empty list here is a lead to run `--diagnose` on, not a "
                "footnote.** An entry marked *pinned* is neither: its pair is "
                "fixed by `SUBTUNE_COUNTERPART`, read from the file, and was "
                "not searched. "
                f"({', '.join(shifted)})")
        patched = sum(1 for r in rows if r.get("restarts_patched"))
        if patched:
            out.append(
                f"- {patched} file(s) needed their song restart position "
                "legalised before gt2reloc would pack them (SNG2SID-FIDELITY.md §2)")

        cal = [r for r in rows if r.get("calibration")]
        if cal:
            names = ", ".join(sorted(r["file"] for r in cal))
            out.append(
                f"- {len(cal)} file(s) carry a frequency table tuned away from "
                "Goattracker's, so siddump was recalibrated to each one before "
                "naming the original's notes -- otherwise the same music comes "
                "out named in another key and scores 0%. The tuning itself is "
                "not corrected and cannot be: it is what the file plays. "
                f"({names})")

        ended = [r for r in rows if r.get("original_ends")]
        if ended:
            names = ", ".join(
                f"{r['file'].replace('.sid', '')} {r['original_ends']}s"
                for r in sorted(ended, key=lambda r: r["file"].lower()))
            # WHETHER THE SHIPPED FILE ACTUALLY PLAYS ON IS A MEASUREMENT,
            # NOT A PROPERTY OF BEING SHORTENED. This bullet asserted
            # "the shipped `.sng` still plays forever" for every shortened
            # row, which was true when the only repair was a restart at 0 and
            # is false once one is parked: `length_compare` sets
            # `length_bounded` exactly when our side did NOT stop inside the
            # long probe, so the claim is read off that rather than restated.
            # Same principle as counting through a predicate instead of
            # hardcoding what it would return.
            fate = shortening_fate(ended)
            out.append(
                f"- {len(ended)} file(s) have their comparison WINDOW "
                "shortened by the length rule: these are the files whose "
                "original STOPS inside the window while ours plays on, so "
                "the harness compares over the music the original actually "
                "plays rather than over our restart of it. This is a note "
                "on method, not a defect queue by itself -- see the next "
                "bullet for which of them actually breach the rule. Read "
                f"the shortening for what it is: the score is protected, and "
                f"{fate}. Where a shortened file DOES play on it is the same "
                "shape as the `--search-subtunes` compensation corrected in "
                "v0.5.375 -- a shim that hides a defect from the score does "
                "not hide it from the file. Hubbard's `$FE` means *tune "
                "ended*, a Goattracker orderlist cannot say it, and "
                "`--legal-restart` turns it into a restart at position 0; "
                "the repair is a choice of restart TARGET, looping a silent "
                "pattern instead (`--silent-park`, or `--force-park` for a "
                "tune whose data never says it ended). The `len` column "
                f"carries the measured delta per file. ({names})")

        widened = widened_rows(rows)
        if widened:
            names = ", ".join(
                f"{r['file'].replace('.sid', '')} {r['window_widened_to']}s"
                for r in widened)
            out.append(
                f"- {len(widened)} file(s) have their comparison WINDOW "
                f"widened past the run's {args.seconds} s to their own "
                "length: the length probe found the original ENDING beyond "
                "the window, so `-t` acts as a floor and the register "
                "columns score the whole tune rather than a prefix of it "
                "(`cov` reads 100% for these). The same rule as the "
                "shortening above, applied in the other direction through "
                "the same function (`window_floor`); `--no-window-floor` "
                "pins the window to `-t` again. Each row's `window_seconds` "
                "carries the window it was actually traced over, and "
                "`--baseline` refuses across a difference in it exactly as "
                f"it does across `-t`. ({names})")

        failed = length_rule_failures(rows)
        if failed:
            fnames = ", ".join(
                f"{r['file'].replace('.sid', '')} {r['length_delta']:+.1f}s"
                for r in sorted(failed, key=lambda r: r["file"].lower()))
            out.append(
                f"- **{len(failed)} file(s) FAIL the length rule**, and this "
                "list is a defect queue rather than a note on method. A "
                "conversion must end within +-5s of the original; these are "
                "the files whose MEASURED `len` -- taken over the window "
                "above, before it shrinks (see `length_compare`) -- exceeds "
                f"that. ({fnames})")
        elif ended:
            # Used to name "Geoff Capes and Kings of the Beach ingame" and
            # their deltas as bare English text -- an example baked into the
            # prose rather than read from `ended`, so a run whose corpus does
            # not carry those two files (or whose measured deltas for them
            # move) would keep citing numbers no row here backs. Derived from
            # `ended` instead, the same fix `skip_declined` got a few bullets
            # up for the identical reason: a stale literal in prose is
            # invisible to every test that only checks the row it came from.
            passing = sorted(ended, key=lambda r: r["file"].lower())
            examples = [r for r in passing if r.get("length_delta") is not None]
            if examples:
                enames = ", ".join(
                    f"{r['file'].replace('.sid', '')} {r['length_delta']:+.1f}s"
                    for r in examples[:2])
                out.append(
                    "- None of the window-shortened files above breach the "
                    f"+-{LENGTH_TOLERANCE:.0f}s length tolerance once "
                    f"measured against the original's own length -- e.g. "
                    f"{enames}, whose windows are shortened for the reason "
                    "above but whose `len` reads well inside it. The "
                    "shortening is a measurement necessity, not evidence of "
                    "a defect, for every file it currently applies to.")
            else:
                # Every `ended` row is still bounded (still playing with no
                # room left to prove a surplus): there is no measured delta
                # to cite, so say that rather than naming a file with one.
                out.append(
                    "- None of the window-shortened files above breach the "
                    f"+-{LENGTH_TOLERANCE:.0f}s length tolerance -- their "
                    "`len` is unmeasured rather than failing (still playing, "
                    "with less than the tolerance left inside the shortened "
                    "window to prove a surplus). The shortening is a "
                    "measurement necessity, not evidence of a defect, for "
                    "every file it currently applies to.")
        # Gated on whether the probe actually fired in THIS run
        # (`length_probe_seconds` present on some row), not on `ended` --
        # those are unrelated sets that only happened to co-occur on the
        # corpus this bullet was written against. Gating on `ended` let the
        # bullet assert "it is reached now" for a run where nothing was ever
        # probed (`--length-probe 1`, or a corpus with no still-at-the-edge
        # file), which is the exact failure this repo keeps finding: prose
        # describing what the mechanism does, not what this run's own rows
        # show it did. Action Biker stays as the illustrative history -- it
        # is not read from `rows`, so it cannot itself go stale -- but the
        # "reached now" claim is now backed by a count from this run.
        probed = [r for r in rows if r.get("length_probe_seconds") is not None]
        if probed:
            reached = sum(1 for r in probed if r.get("length_delta") is not None)
            out.append(
                "- **The length rule reaches past the window, but not "
                "forever.** Inside its own window a tune that stops half a "
                "second before the trace does looks exactly like one that "
                "plays on, so `len` used to print `-` for every such file --  "
                "Action Biker, whose original's last attack is at 59.54s of a "
                "60s trace, was the known case it could not reach. It is "
                "reached now: when the original is still sounding at the edge "
                "the harness re-asks over "
                f"{LENGTH_PROBE_FACTOR}x the window (`--length-probe`), and "
                "traces our side again only if the original turns out to end "
                f"there -- this run probed {len(probed)} file(s) this way and "
                f"measured {reached} of them, so the extra work falls on the "
                "files that can actually fail. A file whose original outlasts "
                "even that still reads `-`, which is the column declining to "
                "score what it cannot see rather than passing it, so the FAIL "
                "count remains a floor rather than a census -- just a much "
                "lower one. The probed rows carry `length_probe_seconds` in "
                "`--json`, because a delta measured over "
                f"{LENGTH_PROBE_FACTOR}x the window is not comparable to one "
                "measured inside it.")
        never = [r for r in rows if r.get("length_never_ends")]
        if never:
            out.append(
                "- **And the rule is INAPPLICABLE to most of the corpus, "
                "which is a fact about the tunes rather than a gap in the "
                f"harness.** {len(never)} of this run's {len(rows)} file(s) "
                f"have an original that never stops within {LENGTH_PROBE_FACTOR}x "
                "the window: it loops, so there is no ending for ours to match "
                "and `-` is the only honest reading. Widening the probe does "
                "not help them -- the corpus census that chose "
                f"{LENGTH_PROBE_FACTOR} found the measurable set SATURATED, "
                "with 14 files ending by 600s and tripling the window again "
                "adding none. So the number of rows this column can ever score "
                "is a property of the corpus, and the FAIL count should be "
                "read against that denominator rather than against the file "
                "count.")
        elif ended:
            out.append(
                "- **The length rule reaches past the window, but not "
                "forever -- and no file in this run needed the probe.** "
                "Inside its own window a tune that stops half a second "
                "before the trace does looks exactly like one that plays on, "
                "so `len` prints `-` for such a file unless a longer probe "
                "confirms where it ends (`--length-probe`, default "
                f"{LENGTH_PROBE_FACTOR}x the window) -- Action Biker is the "
                "known case that forced the mechanism to exist. None of "
                "this run's files were still sounding at the window edge in "
                "a way that needed it.")

        # The mean hides the shape, and the shape is the finding: this is not
        # a corpus that is uniformly 2/3 right, it is one where most files are
        # close and a minority play something else entirely.
        bands = [("plays the same music", 0.95, 1.01),
                 ("close", 0.80, 0.95),
                 ("recognisable", 0.50, 0.80),
                 ("plays something else", -0.01, 0.50)]
        out += ["", "## Distribution", "",
                "| melody similarity | files | |", "|---|---:|---|"]
        for label, lo, hi in bands:
            got = [r for r in measured if lo <= r["melody"] < hi]
            names = ", ".join(sorted(r["file"].replace(".sid", "") for r in got))
            out.append(f"| {label} ({100 * max(lo, 0):.0f}-{100 * min(hi, 1):.0f}%) "
                       f"| {len(got)} | {names if len(got) <= 25 else ''} |")

    dropped = [r for r in rows if r.get("export")]
    if dropped:
        out += [
            "",
            "## Subtunes `gt2reloc` does not export",
            "",
            "`greloc.c:200-255` counts only the subtunes whose three voices all "
            "have nonzero length, and the writing loop at `:653` then runs over "
            "the *original* indices `c < songs`. Nothing is renumbered. Two "
            "things happen instead:",
            "",
            "* **stub** -- a subtune with an empty voice keeps its index and is "
            "written with `songsize 0` (`:701-706`): it exists in the packed "
            "`.sid` and plays nothing. Comparing against one measures our "
            "converter against silence, so those rows are marked "
            "*not comparable* above rather than scored.",
            "* **lost** -- every subtune whose index is >= the exported count is "
            "never written, valid or not. This is silent data loss in the "
            "packed `.sid`; it does not affect the measurement of subtune 0, "
            "but it does affect anyone playing the file.",
            "",
            "| File | ours | exported | stub | lost |",
            "|---|---:|---:|---|---|",
        ]
        for r in sorted(dropped, key=lambda r: r["file"].lower()):
            e = r["export"]
            fmt = lambda xs: ", ".join(str(x) for x in xs) if xs else "-"  # noqa: E731
            out.append(f"| {r['file']} | {e['subtunes']} | {e['exported']} | "
                       f"{fmt(e['stub'])} | {fmt(e['lost'])} |")

    out += _filter_section(rows)

    if getattr(args, "pair", None):
        for r in rows:
            if not r.get("wave_voices"):
                continue
            out += ["", "## Per-voice detail", "",
                    "| voice | wave | frames counted | noise ours/orig "
                    "| firstwave ours | adsr | pulse moves ours/orig |",
                    "|---|---:|---:|---:|---:|---:|---:|"]
            adsr_v = r.get("adsr_voices") or [{}] * len(r["wave_voices"])
            pulse_v = r.get("pulse_voices") or [{}] * len(r["wave_voices"])
            for i, v in enumerate(r["wave_voices"]):
                p = pulse_v[i]
                out.append(f"| {i} | {_fmt_pct(v['wave'])} | {v['frames']} | "
                           f"{v['our_noise_frames']}/{v['orig_noise_frames']} | "
                           f"{v.get('our_noise_firstwave_frames', 0)} | "
                           f"{_fmt_pct(adsr_v[i].get('adsr'))} | "
                           f"{p.get('our_pulse_changes', 0)}/"
                           f"{p.get('orig_pulse_changes', 0)} |")

    out += blindness_section(rows)

    out += [
        "",
        "## What this does not say",
        "",
        "- Only **one subtune per file** -- the PSID header's own `startSong`, "
        "which is the subtune a player selects when the user selects none -- "
        f"and only its first {args.seconds} seconds -- or its whole length "
        "where the length rule moved the window, either way (see the notes "
        "above; each row's `window_seconds` says which). A tune whose subtunes "
        "shift when one is dropped can still be compared against the wrong "
        "piece of music; `--search-subtunes N` tries a window of ours around "
        "it and keeps the best match. **A short window is its own hazard**: "
        "`BMX_Kidz.sid` opens with about thirteen seconds of silence, so at "
        "10 s both sides are empty and it scores 0%; at 60 s it scores 95%.",
        "- *not converted* is the converter refusing the file, which "
        "`SURVEY.md` explains per file; *not packed* is `gt2reloc` refusing "
        "the `.sng`; *silent* is a conversion that packs and plays nothing; "
        "*window empty* is a file where **neither side** played a note in the "
        "traced seconds, which says nothing about the conversion and is left "
        "out of the averages rather than scored 0%.",
        "- The harness legalises song restart positions before packing "
        "(SNG2SID-FIDELITY.md §2), so a file counted here may still be "
        "unpackable as the converter writes it.",
        "- Timing is measured in one respect only. `drift` is how far "
        "the two sides have parted company, in frames per 1000, and it "
        "is silent about *why*: a row a fraction too short and a row "
        "the right length played from the wrong place read alike. Two "
        "files can still agree on every note and every drift figure "
        "and play at different speeds -- `drift` is a rate of "
        "divergence, not a tempo. `--pace` scores the row length, and "
        "`--audio` and `--register` are what settle the rest.",
        "- **wave** compares the waveform class only. It cannot see pitch, "
        "so a noise class agreeing on both sides says nothing about which "
        "notes are under it; and because it ignores the gate bit, a note held "
        "twice as long with the right waveform still scores 100% here. A "
        "gated-off voice keeps its last waveform latched, so silence between "
        "notes inherits the previous note's class on both sides.",
        "- **travel** is `bend` read off the frequency register: it sums "
        "every within-note frequency move, ties included, so it does not care "
        "whether siddump printed a bend or a note. Where `bend` and `travel` "
        "disagree, the difference is siddump's split, not the music.",
        "- **bend** cannot compare a *stepped* sweep against a *glided* one. "
        "A player that raises a note by re-reading its frequency table lands "
        "on exact semitones, and siddump names every such frame rather than "
        "printing a bend; a conversion that renders the same sweep as a "
        "portamento lands between notes and siddump prints a bend on most "
        "frames. The dimension counts only the second kind, so the two read as "
        "wildly different however faithful the conversion. `Thrust.sid` is the "
        "extreme case -- its tune *is* that sweep, the original shows 443 tie "
        "lines against 25 bends and ours 125 against 89, and the ratio comes "
        "out 43x while both sides travel comparable distances over the same "
        "notes. Goattracker cannot step a note from the wavetable without one "
        "entry per semitone, so the glide is the only encoding available and "
        "the mismatch is structural.",
        "- **bend** cannot tell a pitch bend from a voice being used as a "
        "*sample channel*. The nine digi-engine files play their samples "
        "through a SID voice by rewriting its frequency every frame, and that "
        "movement is counted wherever siddump prints it as a bend rather than "
        "as a note. The affected rows are the files SURVEY.md marks as the "
        "digi dialect; taking siddump's own classification bounds the damage "
        "but does not remove it.",
        "- **adsr**, **pul**, **filt** and **cut** are register comparisons, "
        "not sound comparisons. `adsr` scores the envelope pair frame by "
        "frame, so it sees a wrong sustain or an invented hard restart, and "
        "it cannot see an envelope that is right but reached a few frames "
        "late. **Roughly a third of its deficit is on frames where BOTH "
        "sides are gated off** (71945 of 243436 corpus-wide), and dropping "
        "them was proposed and REFUTED: gate-off starts the release phase, "
        "which is still sounding, and 67.6% of those frames differ in the "
        "release nibble. Only 9.6% of the deficit is genuinely unhearable. "
        "The row carries `adsr_gated_off` and `adsr_gated_off_audible` so "
        "the split is readable per file; the score itself drops nothing. "
        "`pul` counts duty-cycle movement and says nothing about the width "
        "or the direction of the sweep -- a pulse swept the wrong way at the "
        "right rate scores the same as one swept correctly, though `pspan` "
        "now reads the width and `pphase` where in the band a note opens; "
        "`filt` counts frames in circuit and `cut` how far the cutoff "
        "travels, neither of which says the sweep runs in the same direction "
        "or at the same moment. Resonance is inside the same $D417 byte as "
        "the routing and siddump never separates them, so resonance is not "
        "scored on its own. Master volume ($D418's low nibble) is compared "
        "by `vol` (it was \"parsed and never compared\" before it), but "
        "only as the end-of-frame value siddump keeps.",
    ]
    out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------
# A/B against a previous run
# --------------------------------------------------------------------------
# Every fork in this repo that changed conversion behaviour rebuilt this by
# hand -- convert twice, pack twice, trace twice, diff per file. At least five
# did; one did it against a contaminated shared workdir and one against a
# stale tree and had to re-run.
#
# Two settings hazards, and they are not the same hazard:
#
#  * A baseline traced at other **measurement** settings is not a baseline. A
#    10 s run against a 30 s one, or two different subtunes, are numbers about
#    different music. That refuses, loudly.
#  * A baseline converted with other **conversion** options is the opposite
#    case. FIDELITY-TOOL-IMPROVEMENTS.md §4 asks for a hard failure on any
#    settings difference, including these -- but an option A/B (`filters` off
#    against `filters` on) is the commonest thing anyone wants this mode for,
#    and refusing it would leave the apparatus being rebuilt by hand for
#    exactly the change it exists to measure. So an option difference is named
#    at the head of the output as the change under test rather than treated as
#    contamination. The hazard §4 is really guarding against -- presets
#    drifting between two runs without anyone noticing -- is answered by
#    printing it, which refusing would also have done and nothing else does.
_FATAL_SETTINGS = ("seconds", "subtune")


def settings_mismatch(base: dict, new: dict) -> list[str]:
    """Measurement settings that differ between two runs, per file, that
    refuse the WHOLE run (`_FATAL_SETTINGS`: `seconds`, `subtune`) -- two
    windows requested with different `-t` or against different subtunes are
    two quantities and a delta between them means nothing.

    A field absent on one side is not a mismatch: a baseline taken before the
    field was recorded is old, not wrong, and refusing it would make every
    saved run useless the first time a field is added.

    The window a file was ACTUALLY traced over (`traced_window`, which can
    differ from the requested `-t` once a row is floor-widened) is a
    per-file question, not a whole-run one -- see `window_mismatches`, which
    `compare_runs` uses to refuse only the affected rows.
    """
    bad = []
    for name in sorted(base):
        b, n = base[name], new.get(name)
        if n is None:
            continue
        for k in _FATAL_SETTINGS:
            bv, nv = b.get(k), n.get(k)
            if k == "subtune" and b.get("subtune_pinned") != n.get("subtune_pinned"):
                # The pin itself differs between the runs (one side predates
                # SUBTUNE_COUNTERPART, or the entry changed), so this file's
                # traced subtune moved BECAUSE of the pin -- the change under
                # test, named by `pin_drift`, not a different `-a`. Two rows
                # carrying the SAME pin still refuse on a subtune difference.
                continue
            if bv is not None and nv is not None and bv != nv:
                bad.append(f"{name}: {k} {bv!r} -> {nv!r}")
    return bad


def window_mismatches(base: dict, new: dict) -> list[tuple[str, int, int]]:
    """Per-file rows whose ACTUALLY TRACED window (`traced_window`) differs
    between two runs -- a 180 s prefix and the whole 247 s tune are two
    quantities even when both runs share the same requested `-t`, since
    `window_floor` widens a row independently of the other files in its run.

    Unlike `settings_mismatch`, this is never whole-run fatal: it names the
    individual files `compare_runs` must drop from the compared set, so one
    floor-widened row does not refuse the other 94.
    """
    bad = []
    for name in sorted(base):
        b, n = base[name], new.get(name)
        if n is None:
            continue
        bw, nw = traced_window(b), traced_window(n)
        if bw is not None and nw is not None and bw != nw:
            bad.append((name, bw, nw))
    return bad


def _scored_pair(row: dict) -> str:
    """`s<original>/o<ours>` as a row was scored -- `matched_subtune` where
    the search or a pin recorded one, else the diagonal."""
    sub = row.get("subtune")
    return f"s{sub}/o{row.get('matched_subtune', sub)}"


def pin_drift(base: dict, new: dict) -> list[str]:
    """Files whose SUBTUNE_COUNTERPART pin differs between two runs, with the
    pair each run scored. Printed under "The change under test" because
    `settings_mismatch` lets these rows through rather than refusing them."""
    out = []
    for name in sorted(base):
        n = new.get(name)
        if n is None:
            continue
        b = base[name]
        if b.get("subtune_pinned") != n.get("subtune_pinned"):
            out.append(f"`{name}` scored at {_scored_pair(b)} -> "
                       f"{_scored_pair(n)}")
    return out


def _normalize_opt_value(v):
    """JSON round-trips a tuple option value as a list; a list and the
    equal-contents tuple it came from must compare equal here, or every
    --baseline A/B leads with a false `real_firstwave_instruments [] -> ()`
    line even when nothing differed (`_preset_opts` builds it as a tuple,
    the --json writer serializes it as a list -- ()  != [] in Python)."""
    return tuple(v) if isinstance(v, list) else v


def option_drift(base: dict, new: dict) -> list[str]:
    """Conversion settings that differ, aggregated over the files they differ on."""
    diffs: dict[tuple, set] = {}
    for name in base:
        n = new.get(name)
        if n is None:
            continue
        bo = base[name].get("options") or {}
        no = n.get("options") or {}
        for k in set(bo) | set(no):
            bv, nv = _normalize_opt_value(bo.get(k)), _normalize_opt_value(no.get(k))
            if bv != nv:
                diffs.setdefault((k, repr(bv), repr(nv)), set()).add(name)
        if base[name].get("multiplier") != n.get("multiplier"):
            diffs.setdefault(("multiplier", repr(base[name].get("multiplier")),
                              repr(n.get("multiplier"))), set()).add(name)
    return [f"`{k}` {a} -> {c} on {len(f)} file(s)"
            for (k, a, c), f in sorted(diffs.items())]


# --------------------------------------------------------------------------
# Sweeping one option (or comparing any set of arms) without a hand-picked
# column list
# --------------------------------------------------------------------------
# Twice now a per-song or per-instrument comparison has reported a SUBSET of
# the scored columns and had its conclusion corrected by re-running it:
# v0.5.352/353 shipped and retracted an adoption after reading six of
# fourteen columns (`fidelity-json-omits-retrig-hold-tail`), and a firstwave
# sweep on 5_Title_Tunes recommended a combination while never printing
# `pitch`, which falls 1.0000 -> 0.9836 on the exact combination it
# recommended. Both were scratch probes that named their own column list by
# hand, which is the same shape of mistake as `report()`'s hand-typed header
# (line ~4328) -- except `report()`'s hardcoded header is caught by
# test_every_printed_column_has_a_dimension_declaring_its_registers, and a
# throwaway probe has no such test watching it.
#
# `sweep_report` cannot make that mistake: its header and every cell are
# built by iterating `DIMENSIONS`, the same registry `compare_runs`' "What
# moved" table already trusts (see its `"| File | bytes | " + " | ".join(d
# .column for d in DIMENSIONS)`). Add a Dimension there and it appears in the
# next sweep with no edit to this function -- see
# test_sweep_report_prints_a_dimension_added_after_this_function_was_written.


def sweep_report(rows: list[dict]) -> str:
    """Every scored dimension, for a set of rows representing the arms of one
    comparison -- values of a single `convert()` option swept against one
    file, a set of instruments, or whatever the caller grouped by
    `row["file"]`. Prints ALL of `DIMENSIONS`, not the subset a reader
    happens to think is relevant to the change under test: that selection is
    exactly what has misled twice (see the module note above this function).

    Each row is expected to be the output of `measure()` (or the `_row()`
    test fixture shape) -- a dict keyed by the `Dimension.key`/`.source`
    names, plus `file` and `status`. A row missing a key prints `-` for it,
    the same convention `Dimension.fmt` uses everywhere else.
    """
    out = [
        "| arm | " + " | ".join(d.column for d in DIMENSIONS) + " | status |",
        "|---|" + "---|" * len(DIMENSIONS) + "---|",
    ]
    for r in rows:
        cells = [d.fmt(d.value(r)) for d in DIMENSIONS]
        out.append(f"| {r.get('file', '?')} | " + " | ".join(cells)
                   + f" | {r.get('status', '?')} |")
    return "\n".join(out) + "\n"


def sweep_option(sid: Path, workdir: Path, args, option: str, values,
                  base_opts: dict | None = None, multiplier: int = 1) -> str:
    """Convert and measure one file once per value of a single `convert()`
    option, and report every dimension `DIMENSIONS` scores for each arm via
    `sweep_report` -- so a change recommended from this can never again be
    missing the one column that would have overturned it.

    `values` is any iterable of option values (bools, ints, strings...);
    `base_opts` holds the rest of the options held fixed across every arm
    (e.g. the file's preset). `multiplier` is the song's gt2reloc `-S` value,
    passed through to `measure` exactly as `_run` passes it.
    """
    base = dict(base_opts or {})
    rows = []
    for v in values:
        opts = dict(base)
        opts[option] = v
        row = measure(sid, workdir, opts, args, multiplier)
        row["file"] = f"{option}={v!r}"
        rows.append(row)
    return sweep_report(rows)


def _subtune_diff_note(fname: str, base_row: dict, new_row: dict) -> str:
    """One bullet naming which subtune of `fname` actually differs, if we can
    tell -- the fix for a verdict that named a register that cannot see the
    change while staying silent about a change that landed somewhere the
    report never traced (see subtune_content_shas). Never asserts silence it
    has not earned: an unparsed or pre-upgrade row falls back to naming the
    traced subtune rather than the specific one that moved.
    """
    traced = new_row.get("subtune")
    b_shas, n_shas = base_row.get("subtune_shas"), new_row.get("subtune_shas")
    if b_shas is None or n_shas is None:
        return (f"- `{fname}`: traced subtune {traced} -- per-subtune diff "
                "unavailable (one of these two runs predates it)")
    if len(b_shas) != len(n_shas):
        return (f"- `{fname}`: traced subtune {traced} -- subtune COUNT "
                f"differs ({len(b_shas)} -> {len(n_shas)}); a per-subtune "
                "diff is not meaningful here, treat every subtune as suspect")
    differing = [i for i, (x, y) in enumerate(zip(b_shas, n_shas)) if x != y]
    if not differing:
        return (f"- `{fname}`: traced subtune {traced} -- no subtune's own "
                "content changed; the differing bytes are in the header, "
                "instrument or table region every subtune shares")
    where = ", ".join(str(i) for i in differing)
    if traced in differing:
        return (f"- `{fname}`: subtune(s) {where} differ, INCLUDING the "
                f"traced one ({traced})")
    return (f"- `{fname}`: subtune(s) {where} differ -- **NOT** the traced "
            f"subtune ({traced}). This verdict says nothing about those "
            "subtunes; re-run with `-a <n>` on each to measure them")


def _subtune_diff_notes(files: list[str], base: dict, new: dict, cap: int = 20) -> list[str]:
    lines = [_subtune_diff_note(f, base[f], new[f]) for f in files[:cap]]
    if len(files) > cap:
        lines.append(f"- ... and {len(files) - cap} more")
    return lines


def _run_label(rows: list[dict], fallback: str) -> str:
    for r in rows:
        bits = [b for b in (r.get("label"), r.get("version")) if b]
        if bits:
            return " / ".join(bits)
    return fallback


def compare_runs(base_rows: list[dict], new_rows: list[dict]) -> tuple[str, int]:
    """A/B two runs. Returns (markdown, exit code); 2 means it refused.

    The verdict is the point of the mode, and it needs both halves to be
    honest. "No number moved" alone has two readings -- the change is
    invisible to everything measured, or the change reached nothing -- and
    this project has shipped the second one twice believing the first
    (`--slides` dead for four versions, `--filter` for two). The converted
    bytes tell them apart, so a run records their hash and the verdict names
    which of the two it is.
    """
    base = {r["file"]: r for r in base_rows if r.get("file")}
    new = {r["file"]: r for r in new_rows if r.get("file")}
    both = [f for f in new if f in base]

    head = [
        "# Fidelity A/B",
        "",
        f"`{_run_label(base_rows, 'baseline')}` -> "
        f"`{_run_label(new_rows, 'current')}`, "
        f"{len(both)} file(s) measured in both runs.",
        "",
    ]

    mismatch = settings_mismatch(base, new)
    if mismatch:
        shown = mismatch[:10]
        return "\n".join(head + [
            "## Refused",
            "",
            f"These two runs were traced at different measurement settings on "
            f"{len(mismatch)} file(s), so their numbers are about different "
            "music and a delta between them means nothing:",
            "",
        ] + [f"- {m}" for m in shown]
            + ([f"- ... and {len(mismatch) - len(shown)} more"]
               if len(mismatch) > len(shown) else [])
            + ["", "Re-take the baseline at the settings you are measuring at.",
               ""]), 2

    if not both:
        return "\n".join(head + ["No file appears in both runs.", ""]), 2

    # A per-file traced-window difference (window_floor widened one row but
    # not its counterpart) is not a whole-run hazard the way `-t` itself is:
    # it refuses only the rows it actually affects, and the rest of the A/B
    # -- including the byte-identical/moved sets below -- is computed over
    # what remains.
    win_mismatch = window_mismatches({f: base[f] for f in both},
                                      {f: new[f] for f in both})
    refused_files = {f for f, _, _ in win_mismatch}
    if refused_files:
        both = [f for f in both if f not in refused_files]
        shown = win_mismatch[:10]
        head += [
            "## Refused rows",
            "",
            f"{len(win_mismatch)} file(s) were traced over a different "
            "window in each run (`window_floor` widened one side but not "
            "the other) and are excluded from every comparison below:",
            "",
        ] + [f"- {f}: window {bw!r} -> {nw!r}" for f, bw, nw in shown] + (
            [f"- ... and {len(win_mismatch) - len(shown)} more"]
            if len(win_mismatch) > len(shown) else []) + [""]

    if not both:
        return "\n".join(head + ["No file remains after excluding refused rows.", ""]), 2

    # What differs before any number is compared: the options, and whether the
    # converter's output moved at all.
    drift = option_drift(base, new)
    sha_pairs = [(f, base[f].get("output_sha"), new[f].get("output_sha"))
                 for f in both]
    hashed = [(f, a, b) for f, a, b in sha_pairs if a and b]
    bytes_changed = sorted(f for f, a, b in hashed if a != b)

    out = head + ["## The change under test", ""]
    out += ([f"- conversion settings that differ: {d}" for d in drift]
            or ["- conversion settings: identical on every file in both runs"])
    out += [f"- traced subtune pin differs (SUBTUNE_COUNTERPART): {p}"
            for p in pin_drift({f: base[f] for f in both},
                               {f: new[f] for f in both})]
    if not hashed:
        out.append("- converted bytes: **unknown** -- one of these runs "
                   "predates the per-row output hash, so this comparison "
                   "cannot say whether the change reached the converter's "
                   "output at all")
    elif bytes_changed:
        out.append(f"- converted bytes differ on **{len(bytes_changed)}** of "
                   f"{len(hashed)} file(s)")
    else:
        out.append(f"- converted bytes are **identical on all {len(hashed)} "
                   "file(s)**")

    # Movement, per file per dimension. Exact inequality, because two runs of
    # the same code produce the same floats; anything looser would hide the
    # case this mode exists to name.
    moved: dict[str, dict[str, tuple]] = {}
    status_changed = []
    for f in both:
        b, n = base[f], new[f]
        deltas = {}
        for d in DIMENSIONS:
            x, y = d.value(b), d.value(n)
            if x != y:
                deltas[d.key] = (x, y)
        if b.get("status") != n.get("status"):
            status_changed.append((f, b.get("status"), n.get("status")))
        if deltas:
            moved[f] = deltas
    printed = {f: {k: v for k, v in ds.items()
                   if _dim(k).fmt(v[0]) != _dim(k).fmt(v[1])}
               for f, ds in moved.items()}
    printed = {f: ds for f, ds in printed.items() if ds}

    out += ["", "## Verdict", ""]
    # Derived from what this run actually computed, not from the registry:
    # a run that lost `wave` on every file is blind to $D404 as well, and
    # saying otherwise would overstate the reach of the comparison.
    present = {k for r in new_rows
               for k in r.get("dimensions", dimensions_present(r))}
    unread = registers_unread(present)
    if not moved and not status_changed:
        if bytes_changed:
            out += [
                "**No dimension this report measures can see this change.**",
                "",
                f"The converter's output changed on {len(bytes_changed)} of "
                f"{len(hashed)} file(s) and not one number moved -- not by a "
                "rounding, by nothing. That is a result, not a null result: "
                "the change reached the output and every dimension here is "
                "structurally incapable of registering it. It can only have "
                "landed in:",
                "",
            ] + [f"- `{reg}` -- {what}" for reg, what in unread] + [
                "",
                "or in note length, tempo, or a part of the file outside the "
                "traced window. Judge it by ear or by a dimension this "
                "harness does not have -- `listen.py` is the only check "
                "that spans the rest.",
                "",
                "**Which subtune actually differs, per file** (a change "
                "outside the traced subtune is exactly how this verdict has "
                "stated the opposite of the truth before -- Star_Paws, "
                "boundary-tie-loop-around-restart-position):",
                "",
            ] + _subtune_diff_notes(bytes_changed, base, new)
        elif hashed:
            out += [
                "**This change reaches nothing.**",
                "",
                f"All {len(hashed)} file(s) convert to byte-identical output "
                "and no number moved. Either the change genuinely is a no-op, "
                "or it is wired up somewhere that never runs -- the shape of "
                "`--slides`, dead for four versions, and of `--filter`, which "
                "v0.5.72 wired into `convert()` and README and into neither "
                "the presets nor this harness. Check the option reaches "
                "`presets.py`'s `FIXED` and `_preset_opts` before concluding "
                "the first.",
            ]
        else:
            out += [
                "**No number moved**, and this comparison cannot say whether "
                "the converter's output did: one of the two runs predates the "
                "output hash. Re-take the baseline with this version to tell "
                "an invisible change from an inert one.",
            ]
    elif not printed and not status_changed:
        out += [
            "**Every movement here is below the precision the report prints.**",
            "",
            f"{len(moved)} file(s) moved on some dimension, and "
            "`FIDELITY.md` would have looked identical either way. A reader "
            "comparing the two tables would have called this a no-op; the "
            "raw deltas are below.",
        ]
    else:
        out += [
            f"**{len(printed)} of {len(both)} file(s) move the printed "
            f"report**"
            + (f", {len(moved) - len(printed)} more move only below its "
               "precision" if len(moved) > len(printed) else "")
            + (f", and {len(status_changed)} change status" if status_changed
               else "") + ".",
        ]
        # The partial case, and the one that actually occurs: most of the
        # corpus changed and said nothing. A verdict that reports only the
        # files that moved reproduces the misreading at a smaller scale --
        # "three files moved, so the report saw it" -- when what happened is
        # that eighty files could not.
        touched = set(f for f, _, _ in status_changed) | set(moved)
        blind = [f for f in bytes_changed if f not in touched]
        if blind:
            out += [
                "",
                f"**{len(blind)} of the {len(bytes_changed)} file(s) whose "
                "converted output changed moved no number at all.** On those "
                "this report cannot tell the change from a no-op: it can only "
                "have landed in "
                + ", ".join(f"`{reg}`" for reg, _ in unread)
                + ", in note length, in tempo, or outside the traced window.",
                "",
            ] + _subtune_diff_notes(blind, base, new)

    # The integrity check that falls out of having both halves: identical
    # bytes that measure differently is the harness moving, not the converter.
    if hashed:
        same_bytes_moved = sorted(set(moved) - set(bytes_changed))
        same_bytes_moved = [f for f in same_bytes_moved
                            if base[f].get("output_sha") and new[f].get("output_sha")]
        if same_bytes_moved:
            out += [
                "",
                f"**{len(same_bytes_moved)} file(s) convert to identical bytes "
                "and still moved.** The movement is in the harness or its "
                "tools, not in the conversion: "
                + ", ".join(same_bytes_moved[:8])
                + (", ..." if len(same_bytes_moved) > 8 else "") + ".",
            ]

    if status_changed:
        out += ["", "## Status changes", "", "| File | was | is |", "|---|---|---|"]
        out += [f"| {f} | {a} | {b} |" for f, a, b in sorted(status_changed)]

    if moved:
        ranked = sorted(
            moved,
            key=lambda f: max(_dim(k).movement(*moved[f][k]) for k in moved[f]),
            reverse=True)
        cap = 40
        out += [
            "",
            "## What moved",
            "",
            "Sorted by the largest movement on any one dimension, because the "
            "useful reading is nearly always *which files did this touch* "
            "rather than the mean. A `.` is a dimension that did not move; "
            "`!` marks a movement the printed report would not have shown.",
            "",
            "| File | bytes | " + " | ".join(d.column for d in DIMENSIONS) + " |",
            "|---|:-:|" + "---|" * len(DIMENSIONS),
        ]
        for f in ranked[:cap]:
            cells = []
            for d in DIMENSIONS:
                if d.key not in moved[f]:
                    cells.append(".")
                    continue
                x, y = moved[f][d.key]
                mark = "" if d.fmt(x) != d.fmt(y) else " !"
                cells.append(f"{d.fmt(x)} -> {d.fmt(y)}{mark}")
            sha_a, sha_b = base[f].get("output_sha"), new[f].get("output_sha")
            byt = "?" if not (sha_a and sha_b) else ("!=" if sha_a != sha_b else "==")
            out.append(f"| {f} | {byt} | " + " | ".join(cells) + " |")
        if len(ranked) > cap:
            out.append(f"| ... {len(ranked) - cap} more | | "
                       + " | ".join("" for _ in DIMENSIONS) + " |")

        out += ["", "### Per dimension", "",
                "| dimension | files moved | mean delta | largest |",
                "|---|---:|---:|---|"]
        for d in DIMENSIONS:
            hits = [moved[f][d.key] for f in moved if d.key in moved[f]]
            if not hits:
                out.append(f"| **{d.column}** | 0 | - | - |")
                continue
            reals = [(x, y) for x, y in hits if x is not None and y is not None]
            mean = (sum(y - x for x, y in reals) / len(reals)) if reals else None
            worst = max(hits, key=lambda p: d.movement(*p))
            wf = max((f for f in moved if moved[f].get(d.key) == worst), default="")
            mean_s = "-" if mean is None else (
                f"{100 * mean:+.1f} pp" if d.kind == "fraction"
                else f"{mean:+.2f}" if d.kind == "ratio" else f"{mean:+.1f}")
            out.append(f"| **{d.column}** | {len(hits)} | {mean_s} | "
                       f"{d.fmt(worst[0])} -> {d.fmt(worst[1])} ({wf}) |")

    only_new = sorted(set(new) - set(base))
    only_base = sorted(set(base) - set(new))
    if only_new or only_base:
        out += ["", "## Not in both runs", ""]
        if only_new:
            out.append(f"- only in the current run ({len(only_new)}): "
                       + ", ".join(only_new[:12])
                       + (", ..." if len(only_new) > 12 else ""))
        if only_base:
            out.append(f"- only in the baseline ({len(only_base)}): "
                       + ", ".join(only_base[:12])
                       + (", ..." if len(only_base) > 12 else ""))
    out.append("")
    return "\n".join(out), 0


def _dim(key: str) -> Dimension:
    return next(d for d in DIMENSIONS if d.key == key)


# --------------------------------------------------------------------------
# --ticks: the player's own sequencer period, read out of its cycle count
# --------------------------------------------------------------------------
# siddump -z prints the cycles the play routine burned on each frame
# (siddump.c:470-478). A Hubbard player does markedly more work on the frame
# its sequencer steps -- it fetches the next pattern byte, reloads durations
# and rewrites the SID -- than on a frame where it only runs its envelopes.
# So the frames on which the cycle count jumps *are* the tick frames, and the
# gaps between them are the tune's row period in frames.
#
# This measures the ORIGINAL alone. It needs no conversion, no gt2reloc and no
# note matching, which is what makes it a check on `find_song_speeds` rather
# than on the conversion: --pace can only say our row disagrees with theirs,
# and this says what theirs is. It also reaches the files --pace cannot time
# at all, the ones where the two sides share too little material.
CYCLE_COLUMN = re.compile(r"\|\s+(\d+)\s+[0-9A-F]{2}\s+[0-9A-F]{2}\s*\|\s*$")

# The first frames are the player's init settling: frame 0 runs no playroutine
# work worth comparing and the first real frame sets up every voice at once,
# which is a spike belonging to no period. Four is enough on this corpus and
# small enough to leave a 10s window 496 frames to work with.
TICK_SKIP = 4

# Share of gaps that must be a whole multiple of the modal gap before a period
# is reported at all. See tick_period for how this was calibrated.
TICK_MIN_REGULAR = 0.90


def cycle_series(sid: Path, seconds: int, subtune: int, exe: str = SIDDUMP,
                 calls: int = 1) -> list[int]:
    """Play-routine cycles per frame, from siddump -z."""
    cmd = [exe, str(sid), f"-a{subtune}", f"-t{seconds}", "-z"]
    if PAL_FLAG is not None and supports_video_flag(exe):
        cmd.append(f"-v{PAL_FLAG}")
    if calls > 1:
        if not supports_calls_per_frame(exe):
            raise RuntimeError(f"{exe} does not support -m")
        cmd.append(f"-m{calls}")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                          stdin=subprocess.DEVNULL)
    out = []
    for line in proc.stdout.splitlines():
        m = CYCLE_COLUMN.search(line)
        if m:
            out.append(int(m.group(1)))
    return out


def otsu(values: list[int]) -> int:
    """Threshold splitting `values` into two classes, maximising the variance
    between them.

    Otsu's method, and it is here so that nothing in this file carries a
    hand-set cycle threshold: what counts as "more work" differs by an order
    of magnitude between a three-voice player and a digi engine, and a
    constant tuned on one file is exactly the sort of thing that reads
    plausibly on the rest.
    """
    lo, hi = min(values), max(values)
    if lo == hi:
        return lo
    best, best_var = lo, -1.0
    for t in range(lo, hi):
        under = [v for v in values if v <= t]
        over = [v for v in values if v > t]
        if not under or not over:
            continue
        w0, w1 = len(under) / len(values), len(over) / len(values)
        m0, m1 = sum(under) / len(under), sum(over) / len(over)
        var = w0 * w1 * (m0 - m1) ** 2
        if var > best_var:
            best, best_var = t, var
    return best


def local_ratio(cycles: list[int], half: int = 12) -> list[float]:
    """Each frame's cycles over the median of its neighbourhood.

    A global threshold cannot find the tick frames, because the baseline
    itself moves with the music: Deep_Strike spends its first seconds around
    700 cycles a frame and its later ones around 1300, and Otsu over the whole
    series splits those two *sections* and calls 328 consecutive frames busy.
    Dividing by a local median removes the section and leaves the spike.
    """
    out = []
    for i in range(len(cycles)):
        window = sorted(cycles[max(0, i - half):i + half + 1])
        med = window[len(window) // 2] or 1
        out.append(cycles[i] / med)
    return out


def tick_period(cycles: list[int], skip: int = TICK_SKIP) -> dict:
    """Frames between the play routine's busy frames.

    Returns `period` only when the busy frames are distinguishable and
    periodic. Both refusals matter: a player doing the same work every frame
    has no visible tick, and spikes that are a filter sweep rather than a
    sequencer step would give a number with no meaning.

    Missed detections are inferred rather than averaged over. A tick whose
    frame happens not to clear the threshold turns one gap of `b` into one of
    `2b`, and taking the mean of the gaps would then report a period half
    again too long -- Tarzan's gaps are 3 (x89) and 6 (x37), and its mean gap
    is 3.88 where its period is 3.0. Counting each gap as `round(gap / modal)`
    ticks recovers it, and it leaves a genuinely alternating player alone:
    Deep_Strike's 3, 3, 2 all round to one tick each, so its period comes out
    as the 2.67 it really is rather than being forced to an integer.
    """
    body = cycles[skip:]
    if len(body) < 32:
        return {"frames": len(body), "why": "too few frames"}
    ratio = local_ratio(body)
    scaled = [int(r * 1000) for r in ratio]
    t = otsu(scaled)
    busy = [i for i, v in enumerate(scaled) if v > t]
    quiet = [v for v in scaled if v <= t]
    if len(busy) < 8:
        return {"frames": len(body), "why": "fewer than 8 busy frames"}
    share = len(busy) / len(body)
    if share > 0.6:
        return {"frames": len(body), "share": share,
                "why": "no quiet class -- every frame does similar work"}
    hi = [scaled[i] for i in busy]
    lift = (sum(hi) / len(hi)) / (sum(quiet) / len(quiet)) if quiet else 0.0
    if lift < 1.05:
        return {"frames": len(body), "lift": lift,
                "why": "busy and quiet frames differ by under 5%"}
    gaps = [b - a for a, b in zip(busy, busy[1:])]
    modal = max(set(gaps), key=gaps.count)
    ticks = sum(max(1, round(g / modal)) for g in gaps)
    span = busy[-1] - busy[0]
    # An exact multiple, not a near one. A tolerance of +-1 frame sounds
    # harmless and is not: at a modal gap of 3 it accepts 2, 4, 5, 7 and 8 as
    # well, which is nearly every gap, and the field stops discriminating
    # exactly where it is needed.
    fit = sum(1 for g in gaps if g % modal == 0)
    regular = fit / len(gaps)
    common = {"frames": len(body), "busy": len(busy), "threshold": t / 1000,
              "lift": lift, "share": share, "modal": modal, "regular": regular}
    # Calibrated, not chosen: ungated this agrees with --pace on 53% of the
    # files both can measure, and gated on these two it agrees on 27 of 27.
    # `regular` is the field that carries the information -- when the gaps are
    # whole multiples of one base the busy frames really are the sequencer,
    # and when they are not, the spikes are something else with its own
    # rhythm (an envelope, a filter sweep, a digi channel) and the period
    # would be a confident wrong number. See tests/test_ticks.py.
    if modal < 2:
        return {**common, "why": "modal gap of 1 frame -- no period visible "
                                 "above the per-frame work"}
    if regular < TICK_MIN_REGULAR:
        return {**common,
                "why": f"only {regular:.0%} of gaps are a whole number of the "
                       f"modal {modal} -- the busy frames are not one period"}
    return {**common, "gaps": gaps,
            "period": span / ticks if ticks else None}


def ticks_report(sid: Path, args) -> str:
    """What `--ticks` prints for one file."""
    traced = resolve_subtune(sid, args.subtune)
    try:
        cyc = cycle_series(sid, args.seconds, traced, args.siddump)
    except (OSError, subprocess.SubprocessError) as exc:      # noqa: BLE001
        return f"{sid.name}: siddump failed -- {exc}\n"
    got = tick_period(cyc)
    try:
        hdr = load_sid(str(sid))
        speeds = find_song_speeds(hdr)
        read = speeds.frames_for(traced) if speeds is not None else None
    except Exception:                                          # noqa: BLE001
        read = None
    head = (f"{sid.name}: subtune {traced}, {args.seconds}s, "
            f"speed gate reads {read if read is not None else 'nothing'}")
    # A CIA-timed original is not called 50 times a second on hardware, and
    # siddump calls it 50 times a second regardless. The period below is then
    # per *call* and not per frame, so it cannot be compared with a row length
    # measured in real time -- Human_Race reads 4.00 here and 5.33 under
    # --pace for exactly this reason.
    try:
        cia = load_sid(str(sid)).is_cia_timed(traced)
    except Exception:                                          # noqa: BLE001
        cia = False
    if cia:
        head += ("\n  !! this subtune's PSID speed bit says CIA, so its real "
                 "call rate is not 50Hz and the period below is per call")
    if "period" not in got:
        return f"{head}\n  no tick period: {got['why']}\n"
    lines = [head,
             f"  {got['busy']} busy frames in {got['frames']}, "
             f"{got['lift']:.2f}x their neighbours; gaps modal "
             f"{got['modal']}, {got['regular']:.0%} of them a whole number "
             f"of those",
             f"  **player ticks every {got['period']:.2f} frames**"]
    if read:
        err = abs(got["period"] - read) / read
        lines.append(f"  the gate is {'right' if err <= 0.05 else 'wrong'}: "
                     f"read {read}, measured {got['period']:.2f} "
                     f"({err:.0%} out)")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# --pace: does the conversion play at the tune's speed?
# --------------------------------------------------------------------------
# Below this many matched gaps, or above this relative interquartile range,
# the ratio is not a measurement. Calibrated against the corpus: the files
# whose row length is independently confirmed carry 100-400 gaps at an IQR of
# 0-3%, while the two that produced §7c carried 7 and 19.
MIN_PACE_GAPS = 40
# **RE-DERIVED AT v0.5.417, and the bound sits in an EMPTY REGION.** It was 0.10,
# calibrated when the confirmed files carried "an IQR of 0-3%" -- true then, and
# false since the gate readings of v0.5.248/402/410 gave many files an exactly
# FRACTIONAL row, whose gaps legitimately alternate (8/3 frames is 3,3,2).
#
# Measured, not guessed, and NON-CIRCULARLY: take the 43 files whose pacing is
# confirmed by OTHER columns (melody >= 99%, drift 0.00, retrigger within 2% of
# 1.00) and look at the IQR they actually show. Median 0.000, p90 0.191, MAX
# **0.310** -- so 0.10 was refusing 8 of the 43 files it should have been
# vouching for. Every one of the 8 has a fractional row.
#
# The whole corpus's IQRs, sorted, around the decision region:
#
#     ... 0.133  0.152  0.191 x6  0.310  |  1.500  1.600  2.455  5.727
#
# There is NOTHING between 0.31 and 1.50, so any bound in [0.32, 1.49] gives
# identical behaviour and this is a threshold with a gap under it rather than a
# number fitted to the data. 0.35 is the conservative end of that range.
#
# The four that stay refused are the right four -- Dragons_Lair_Part_II (5.727,
# melody 14%), Commodore_64_Music_Examples (1.600, melody 14%), Chicken_Song
# (1.500) and Rikky (2.455). They are the separate "wildly spread ratio"
# population and must NOT be folded into this bound.
#
# THE COUNTERFACTUAL WAS CHECKED BEFORE THE CHANGE, because a loosened veto is
# only safe if what it admits is sound: the 10 newly-timed files return a median
# of exactly 1.000 in NINE cases (the tenth, Bump_Set_Spike, reads 1.077 and is
# a real measurement). Thundercats is the one worth naming -- melody 77% and a
# median of exactly 1.000, which is precisely the melody-is-not-a-clock
# distinction --pace exists to draw.
MAX_PACE_IQR = 0.35
# ...and the matched notes must cover enough of the original to be a sample of
# it rather than of whichever fragment happened to survive the conversion.
#
# LEFT ALONE AT v0.5.417, with the measurement written down rather than a change
# made: NONE of the 43 independently-confirmed files falls below 0.30 (their
# minimum coverage is 0.718), so there is no evidence to move it. The note that
# prompted the re-derivation -- "five of the six files refused for COVERAGE
# convert at 97-100% melody" -- is STALE: only TWO files are coverage-refused
# today, Commodore_64_Music_Examples (0.102) and Dragons_Lair_Part_II (0.081),
# and both convert at 14% melody, so both refusals are correct. The other four
# stopped being refused on their own as note matching improved.
MIN_PACE_COVERAGE = 0.30

# Two onsets close together say nothing about a drift of a frame per hundred:
# the difference of their offsets is quantised to whole frames, so a short
# baseline turns rounding into a slope of any size. Only pairs at least this
# far apart contribute to the Theil-Sen estimate.
MIN_DRIFT_BASELINE = 250

# A voice contributes only if difflib matched enough of it, and enough of what
# the original plays there, to be reading the same music. Both gates are the
# lesson of Powerplay's voice 1: 17 matched onsets is not few in absolute
# terms, but against 68 of the original's it is a quarter, and the offsets it
# reports are hundreds of frames.
MIN_DRIFT_ONSETS = 12
MIN_DRIFT_COVERAGE = 0.30

# How far the matched offsets may scatter about the fitted line, as a share of
# the traced window, before the line stops being a description of them.
DRIFT_MAX_SCATTER = 0.01


def matched_gaps(orig: Voice, ours: Voice,
                 floor: int = 4) -> list[tuple[int, int]]:
    """(their frames, our frames) for consecutive notes both sides play.

    Aligned with difflib rather than by index, because index alignment is
    only meaningful where the two note sequences agree -- which is never true
    of a file whose pace is in question. Gaps below `floor` frames are
    dropped: those are chord onsets and same-row retriggers, where the
    quantisation swamps the ratio being measured.
    """
    sm = difflib.SequenceMatcher(None, orig.attacks, ours.attacks,
                                 autojunk=False)
    pairs = []
    for i, j, n in sm.get_matching_blocks():
        for k in range(n):
            pairs.append((orig.attack_frames[i + k], ours.attack_frames[j + k]))
    out = []
    for (a0, b0), (a1, b1) in zip(pairs, pairs[1:]):
        if a1 - a0 >= floor:
            out.append((a1 - a0, b1 - b0))
    return out


def matched_onsets(orig: Voice, ours: Voice) -> list[tuple[int, int]]:
    """(their frame, our frame) for every note both sides play, absolute.

    `matched_gaps` differences these and throws the absolute positions away,
    which is right for a row-length ratio and wrong for anything cumulative.
    """
    sm = difflib.SequenceMatcher(None, orig.attacks, ours.attacks,
                                 autojunk=False)
    return [(orig.attack_frames[i + k], ours.attack_frames[j + k])
            for i, j, n in sm.get_matching_blocks() for k in range(n)]


# A knee this size is worth saying out loud. Not fitted to the corpus: it is
# two frames per second of divergence-rate difference between the halves, well
# clear of the 0.15-1.4 spread the 82 knee-free files show and well under
# Rasputin's 46. The corpus splits 4 above 5, 1 above 25, 0 above 50.
DRIFT_KNEE_PER_1000 = 5.0
# Below this many pairs a half is not a fit, it is a coincidence.
MIN_DRIFT_HALF = 4


def _theil_sen_per_1000(pairs) -> float | None:
    """The median pairwise slope of `pairs`, in frames per 1000.

    The same estimator `drift` uses on the whole window, factored out so a
    half cannot silently be fitted by a different rule than the whole -- which
    is the failure the `--vice` translation made (a new instrument scored
    under a new rule, and the difference read as a finding).
    """
    slopes = []
    for i in range(len(pairs)):
        ai, di = pairs[i][0], pairs[i][1] - pairs[i][0]
        for j in range(i + 1, len(pairs)):
            dx = pairs[j][0] - ai
            if dx >= MIN_DRIFT_BASELINE:
                slopes.append(((pairs[j][1] - pairs[j][0]) - di) / dx * 1000.0)
    if not slopes:
        return None
    slopes.sort()
    return slopes[len(slopes) // 2]


# Everything `drift()` reports that a ROW carries beyond the headline rate,
# named ONCE so `_measure` cannot fall behind `drift()` again. A key added to
# the estimator and not to this tuple reaches no artefact, which is exactly how
# the knee shipped inert at v0.5.456. `tests/test_drift_knee.py` asserts this
# tuple covers every extra key `drift()` can return, so the next field cannot
# repeat it silently.
DRIFT_ROW_KEYS = ("half_early_per_1000", "half_late_per_1000",
                  "knee_per_1000", "knee")


def drift(orig: Trace, ours: Trace) -> dict:
    """Accumulated phase error: frames gained or lost per 1000 frames.

    **`unfitted` IS A CORRECT ANSWER, NOT A GAP TO BE CLOSED, and One_on_One
    under `--regrid` is the case that establishes it** (measured v0.5.453).
    That file was carried for two sessions as "offsets wander so drift cannot
    be fitted", with a proposed fix of replacing `MIN_DRIFT_COVERAGE` -- "a
    COUNT gate where the problem is the SPREAD" -- with a spread gate. Three
    things are wrong with that framing and all three are measurable:

    * **The coverage gate is not what declines it.** At `-t 60` with regrid
      on, ALL THREE voices pass both gates (coverage 0.982 / 0.981 / 0.457).
      The refusal is the `unfitted` branch below, on `mad` 725 frames over a
      span of 2967 -- so **a spread gate already exists** and is exactly what
      fired. The proposal was to build something the code already had.
    * **Voice 2's scatter is the cause, proved by masking rather than
      inferred.** Mask voice 2 at `-t 60` and the remaining two fit at -38.0
      per 1000 with `mad` 21.9, against `mad` 725 and no rate with it in.
    * **The coverage gate is too PERMISSIVE at 60 s, not too strict**, which
      is the opposite of the diagnosis. At `-t 180` voice 2's coverage falls
      to 0.260, `MIN_DRIFT_COVERAGE` EXCLUDES it, and the file reports a rate
      of **-3.25** per 1000 off the remaining two. The gate is what rescues
      the longer window.

    **AND IT EXPLAINS WHY `test_one_wild_voice_does_not_poison_the_others`
    PASSES WHILE THIS FILE IS REFUSED, which is a fact about `mad` being a
    MEDIAN.** `mad` is the median absolute deviation of the pooled offsets
    about the fit, and the refusal is `mad > DRIFT_MAX_SCATTER * span`. A
    median is decided by whichever voice contributes most of the pairs:

    * That test's wild voice is a MINORITY (one of three, equal counts) with
      symmetric +/-700 scatter, so its residuals sit in the tails and never
      reach the median. The fit survives -- correctly.
    * One_on_One's voice 2 contributes **170 of 332 pooled pairs, a 51%
      majority**, and its own offsets are NON-LINEAR across the window
      (spanning 9 to 1596). Being the majority, its scatter IS the median, so
      `mad` reads 725 against a span of 2967 and the fit is refused --
      correctly again.

    So the two outcomes are the same rule applied to a minority and to a
    majority, not a robustness claim with a hole in it. What neither the test
    nor this docstring should say is that voice 2 "diverges monotonically": a
    straight divergence, however steep, is a DRIFT and gets fitted with a
    small `mad`. It is the wandering that is refused, which is exactly what
    the `unfitted` message says.

    **What `pace` cannot see, and why it is not a defect in `pace`.** That
    measure compares one gap to one gap, which is exactly right for a row of
    the wrong *length* -- such an error shows up in every gap and the median
    reports it. But a row that is a fraction of a frame wrong cannot appear in
    a gap at all: a Goattracker row is a whole number of play calls, so the
    error is zero on most gaps and one whole frame on the occasional one, and
    the median of those ratios is 1.000 exactly. Powerplay Hockey reads
    `median 1.000, IQR 0.980-1.000` over 348 gaps while its notes arrive four
    frames early by the tenth second, and both readings are correct.

    Integrating is what makes it visible. This regresses the *offset* between
    the two sides against elapsed time over difflib-matched onsets:

        ours[k] - orig[k]  =  intercept + slope * orig[k]

    `slope` is the drift and `intercept` is the startup lag, so the lag falls
    out rather than having to be estimated and subtracted -- which is worth
    saying plainly, because every per-frame column in this report *does* have
    to estimate it and one of them was charged for it until v0.5.175.

    Reported as `per_1000` (frames per 1000 frames, positive = we run late)
    and `total` (the offset accumulated across the traced window, which is
    what a listener would hear as the two copies parting company).

    **What it found, and it is not a new defect.** On this corpus the drift is
    the *outer gate's skipped call*, and the relation is exact:

        drift  =  -1 / (skip + 1)

        Sanxion   skip 108   true row 3.0278   emitted 3   -9.174 vs -9.17
        IK+       skip 112   true row 3.0268   emitted 3   -8.850 vs -8.85
        Ricochet  skip 127   true row 2.0157   emitted 2   -7.813 vs -7.81

    `effective_frames` corrects the row for that skip when the corrected value
    can be packed -- Delta's 5/2 at -S2, Thrust's 10/3 at -S3 -- and falls back
    to the raw gate when it cannot, because 3 x 113/112 wants 339 calls at
    -S112. Those files drift by exactly the correction that was declined:
    about 0.8-0.9%, some 25 frames -- half a second -- across a 60 s window.
    Files whose skip is small (Tarzan 2, Delta 4, Thrust 9) read 0.00.

    So this measures a *known* limitation rather than finding a new one; what
    it adds is that the limitation now has a number, per file. The honest fix
    is re-gridding the rows, not a tempo.

    Pools the qualifying voices' pairs for the offset statistics: they share
    one clock, and a voice resting through a section simply contributes no
    onsets rather than a long gap that would dominate a ratio.
    """
    # **Per voice, and only the voices difflib actually matched.** Pooling
    # all three was the first design and it is wrong twice over. Cross-voice
    # pairs are meaningless -- two voices' notes have no fixed relationship,
    # so the difference of their offsets is not a drift over any baseline --
    # and one badly matched voice destroys the estimate for the others.
    # Powerplay's voice 1 matches 17 of the original's 68 notes at offsets of
    # +845 and +1036 frames, which is difflib pairing unrelated notes; its
    # voice 2 matches 45 of 215 and reads a clean straight line from +4 to
    # -29. Pooled, the intercept came out +17.8 frames where the harness's own
    # `startup_lag` says 5 -- the disagreement being the signal that the
    # estimate was reporting the wrong voice.
    per_voice, pairs = [], []
    for v in range(3):
        got = matched_onsets(orig[v], ours[v])
        total = len(orig[v].attacks)
        if len(got) < MIN_DRIFT_ONSETS or not total:
            continue
        if len(got) / total < MIN_DRIFT_COVERAGE:
            continue
        got.sort()
        per_voice.append(got)
        pairs += got
    if not per_voice:
        return {"n": 0}
    n = len(pairs)
    pairs.sort()
    # **Theil-Sen, not least squares.** difflib matches notes over the whole
    # window, and once the two sides diverge -- a cue that ends where ours
    # loops, a section we drop -- the late pairs carry offsets of hundreds of
    # frames. A least-squares fit is not robust to those: on Powerplay it
    # returned -12.5 frames/1000 with a residual of 27 against a total of 37,
    # and an intercept of +38 frames where the harness's own `startup_lag`
    # estimator says 5. An estimator whose intercept contradicts a measured
    # quantity is reporting the outliers, not the drift.
    #
    # The median of pairwise slopes ignores them by construction, and the
    # spread of those slopes is the honest statement of how straight the
    # line is.
    slopes = []
    for got in per_voice:
        for i in range(len(got)):
            ai, di = got[i][0], got[i][1] - got[i][0]
            for j in range(i + 1, len(got)):
                dx = got[j][0] - ai
                if dx >= MIN_DRIFT_BASELINE:
                    slopes.append(((got[j][1] - got[j][0]) - di) / dx)
    if not slopes:
        return {"n": n}
    slopes.sort()
    slope = slopes[len(slopes) // 2]
    q1 = slopes[len(slopes) // 4]
    q3 = slopes[3 * len(slopes) // 4]
    span = pairs[-1][0] - pairs[0][0]
    # Offsets about the fitted line, median absolute deviation. Robust for the
    # same reason the slope is, and it is what says whether the offset is
    # accumulating (small) or wandering (large).
    offs = [(b - a) - slope * a for a, b in pairs]
    med = sorted(offs)[len(offs) // 2]
    mad = sorted(abs(o - med) for o in offs)[len(offs) // 2]
    out = {"n": n, "voices": len(per_voice),
           "per_1000": slope * 1000, "total": slope * span,
           "span": span, "mad": mad, "intercept": med,
           "q1_per_1000": q1 * 1000, "q3_per_1000": q3 * 1000}
    # **A rate of divergence is only a reading if the divergence is a line.**
    # `mad` was computed from the first version of this and then not used,
    # which let two rows into the report that describe nothing: Knucklebusters
    # printed the corpus-worst `+1151` from one voice at MAD 82 with melody
    # 50%, and Rock Tells the Tale printed `0.0` at MAD 93. Both are two
    # sides wandering, not parting company at a rate.
    #
    # The bound is the scatter as a share of the traced window, and 1% is a
    # musical claim rather than a constant fitted here: 30 frames in a
    # 3000-frame trace, about 0.6 s: past that the two copies are not in a
    # stable phase relationship at all. The corpus agrees without being asked
    # to -- 90% of files sit under 0.02%, the genuine large drifts (Rasputin
    # 0.33%, Spellbound 0.67%) well inside it, and the two artefacts at 3.1%
    # and 5.2%.
    #
    # Known weak spot, stated rather than gated on one file: Kings of the
    # Beach ingame matches onsets over only 320 frames of a 3000-frame window
    # and passes this, so its figure rests on a tenth of the trace.
    if mad > DRIFT_MAX_SCATTER * span:
        out["per_1000"] = None
        out["unfitted"] = (f"offsets scatter {mad:.0f} frame(s) about the fit "
                           f"over {span} -- the two sides wander rather than "
                           f"drift, so no rate describes them")
        return out
    # **A KNEE IS A THIRD SHAPE, AND `mad` CANNOT SEE IT.** The gate above
    # separates *drifting* from *wandering*. It does not separate a single
    # rate from TWO rates: an offset that runs at one slope for half the
    # window and another for the rest is still close to A line, so its `mad`
    # stays small and the fit is accepted -- while the single number it
    # reports describes neither half.
    #
    # Censused over the corpus at v0.5.455: **8 of the 89 measured files have
    # halves differing by 5 frames/1000 or more, 3 by 10, 2 by 25, none by
    # 50.** A rare shape rather than a class, which is why it is REPORTED
    # rather than refused -- declining the fit would cost 81 files a good
    # number in order to describe eight.
    #
    #   Rasputin        -8.16 ->  +41.16   (reported as a single -4.34)
    #   Lakers_vs_Celt -38.46 ->   +0.00
    #   Rikky           -1.93 ->  -24.39
    #   Bangkok_Knights -8.85 ->   +0.00
    #   Wiz             -0.76 ->   +7.30
    #   Powerplay      -16.39 ->   -8.43
    #   Monty           -9.69 ->   -3.18
    #   5_Title_Tunes   +0.00 ->   +6.21
    #
    # Rasputin is the sharpest: a SIGN REVERSAL at `mad` 5.8, comfortably
    # inside the scatter gate, so nothing here could see it before.
    #
    # **THE FIRST CENSUS OF THIS SAID 4, AND IT WAS WRONG FOR THE REASON THIS
    # FILE WARNS ABOUT.** The probe fitted the halves with its own copy of the
    # estimator that omitted `MIN_DRIFT_BASELINE`, so halves and whole were
    # scored under different rules and the difference read as a finding --
    # the `--vice` translation failure exactly. `_theil_sen_per_1000` exists
    # so that cannot recur: the halves and the whole now call one function.
    #
    # Split per voice and pooled the same way the fit itself pools, so a voice
    # resting through a section contributes to neither half rather than
    # straddling the midpoint of a window it is absent from.
    early, late = [], []
    for got in per_voice:
        mid = len(got) // 2
        if mid >= MIN_DRIFT_HALF and len(got) - mid >= MIN_DRIFT_HALF:
            early += got[:mid]
            late += got[mid:]
    if len(early) >= MIN_DRIFT_HALF and len(late) >= MIN_DRIFT_HALF:
        a1, a2 = _theil_sen_per_1000(early), _theil_sen_per_1000(late)
        if a1 is not None and a2 is not None:
            out["half_early_per_1000"] = a1
            out["half_late_per_1000"] = a2
            out["knee_per_1000"] = abs(a1 - a2)
            if abs(a1 - a2) >= DRIFT_KNEE_PER_1000:
                out["knee"] = (
                    f"the offset is not one rate: {a1:+.1f} per 1000 over the "
                    f"first half of the matched onsets and {a2:+.1f} over the "
                    f"second, so the reported {out['per_1000']:+.1f} describes "
                    f"neither half")
    return out


# The second drift measure (ab-9's restated gate). `drift` fits a Theil-Sen
# line through difflib-matched onsets, so it is only as independent of a
# second reading as its pairing and its estimator are. This one shares
# neither: it never looks at a note NAME, it pairs attacks by TIME alone, and
# it fits an ordinary least-squares line through per-window MEDIAN offsets.
# Method: `rasputin-noise-placement-disagrees-on-both-firstwave-arms`'s
# probe_onsets.py, which read the same per-window median offsets.
TP_WINDOW = 500        # original frames per window (10 s)
TP_INIT_RADIUS = 30   # first window may sit within +/- this of zero: a startup
                       # lag (2-6 frames wherever it was true), kept under a
                       # musical period so no alias of the real offset is in reach
TP_SEED_NEAR = 0.8   # first window: nearest-to-zero offset scoring this share
                       # of the best vote wins (I_Ball: true 105 vs alias 116)
TP_TRACK_RADIUS = 15  # later windows may move this far from the last one
TP_SNAP = 1            # an attack counts toward an offset within +/- this
TP_PAIR_TOL = 4        # a pair is the nearest attack within this of the lock
TP_MIN_PAIRS = 4       # a window with fewer paired attacks reads nothing
TP_MIN_SHARE = 0.5     # ... and neither does one where fewer of the original's
                       # attacks found a partner: chance, not music
TP_MIN_WINDOWS = 3     # a line needs three points and a baseline

# **I_BALL REGRID-ON (tp +5.33 against drift's +3.08, window offsets "wandering"
# 88,76,74,73,73,84,96,104,110,97,97,109,120,119,119) IS A DEFECT IN THIS
# FUNCTION'S PAIRING, NOT A KNEE AND NOT SCATTER A GATE COULD NAME.**
# Measured at the 6e467ff tree + the uncommitted cycle-4 merge, -t 180,
# presets, regrid on, the same two traces `_measure` scores (historical
# figures; re-take them before leaning on them):
#
#   * The lock is on an ALIAS. In the first window the vote over +/-100 is
#     d=89 -> 116 attacks, d=77 -> 113, d=95 -> 108, and the true d=4 -> 105
#     of 146. I_Ball's original is self-similar at every multiple of its
#     6-frame row (attack-time autocorrelation over frames 0..3000: lag 6 ->
#     517 hits, 121 -> 504, 12 -> 504, 109 -> 489, 24 -> 474), so a +/-100
#     search holds a dozen near-equal peaks and the largest is not the real
#     one. From there `TP_TRACK_RADIUS` (15) can only slide the lock a few
#     frames: it never revisits d~0 even where the true offset scores 155 of
#     155 attacks and the locked one 135 (frames 500-1000: d=3 -> 155, tp's
#     d=76 -> 135). tp's window offsets therefore read the true offset PLUS a
#     musical period, and every wobble in them is the tracker hopping between
#     aliases (-12, +12, +8, -13, +12 ...), not the music wandering.
#   * Difflib's own per-window median offsets for the same windows are
#     4,3,2,1,0,0,-1, 4,13,21,26,26,24,24,24,24,23,22: flat, then a STEP of
#     about +25 frames across frames 3000-5000, then flat. drift's +3.08 is
#     the whole-window fit to that step (27.6 frames over 8971).
#   * With the first window's search held to +/-30 (or +/-15) of zero --
#     NOT shipped, tried on the saved traces only -- tp reads +3.458 against
#     drift's +3.082 (|diff| 0.38, the size of the other files' gaps), with
#     offsets 4,3,2,1,0,0,-1,13,26,24,24,24,24,23,22 -- difflib's, window for
#     window.
#   * It is not confined to I_Ball. Of the 20 arms in
#     `ab-9-independent-drift-measure`'s table, three open on a first-window
#     offset above 30 where the other 17 open at 2-6: I_Ball ON (88), Wiz ON
#     (100, the edge of the search) and IK_plus OFF (87). Narrowing the first
#     window moves them -- Wiz ON -0.365 -> -0.246 (drift -0.239), IK_plus
#     OFF -8.906 -> -8.914 (drift -8.850) -- and only I_Ball's RATE was wrong:
#     there the locked alias did not stay a constant distance from the
#     truth (tp 88,76,74,73,73,84,96 against true 4,3,2,1,0,0,-1), whereas
#     in the other two it did, so a wrong LAG came with a nearly right rate.
#     (Why the alias moved is not established here.)
#
# WHY NO SCATTER GATE CATCHES IT. `mad > DRIFT_MAX_SCATTER * span` (0.01) on
# tp's own windows reads I_Ball ON at 7.0 frames / 8500 = 0.0008, twelve
# times under the line (the other 19 arms: 0.00002-0.00032, so a threshold
# that separates I_Ball would be set by this one file). `drift`'s own scatter
# gate passes it too (mad 4.6 of span 8971), and `drift`'s KNEE gate
# (`DRIFT_KNEE_PER_1000`) reads 0.09: both halves of the matched onsets fit
# at -0.73 and -0.82 per 1000, because the step sits BETWEEN them. A step is
# a fourth shape: neither a rate (mad), nor two rates (knee). The signal that
# DOES separate the three aliased arms from the 17 is the first window's
# offset, which is a startup lag and was 2-6 frames everywhere it was true.
#
# DONE: the first window is seeded near zero (`TP_INIT_RADIUS` 100 -> 30; the
# measurement above held it to +/-30 and read difflib's offsets window for
# window), pinned by tests/test_time_paired_drift_alias.py, whose periodic
# original locks 84 frames (seven rows) from the truth at the old radius. A
# first-window offset genuinely above 30 now reads the best peak inside +/-30
# or nothing, never an alias.
#
# DECISION ON THE STEP (I_Ball regrid-on, about +25 frames over 3000-5000): it
# gets NO shape or gate of its own here. With the lock fixed the window offsets
# reproduce the step faithfully (flat, +25, flat) and the whole-window rate
# agrees with `drift` (+3.46 against +3.08 on the saved traces, historical), so
# the two readings no longer disagree about it; a step detector would be a
# gate calibrated on one file. The window list already carries the evidence
# (largest adjacent-window jump) for a consumer that needs it.
# `time_paired_drift` is still not wired into `_measure`, `DRIFT_ROW_KEYS` or
# `fidelity_better`, so no converter output or score column moves.


def time_paired_drift(orig, ours, nframes: int | None = None,
                      window: int = TP_WINDOW) -> dict:
    """Frames gained or lost per 1000, from name-blind time-paired attacks.

    Independent of `drift`: no `Voice.attacks` name is read (only
    `attack_frames`), no difflib, no pairwise slopes. Per window of the
    original's timeline the three voices' attacks vote -- they share one clock
    -- for the offset `d` at which most of the original's attacks have one of
    ours within `TP_SNAP` frames of `a + d`; the search is centred on the last
    accepted window's offset, so the lock follows a drift of tens of frames
    that a fixed search could not. Each original attack is then paired with
    the nearest of ours within `TP_PAIR_TOL` of `a + d`, and the window's
    offset is the median of `b - a` over those pairs. The rate is the
    least-squares slope of the window offsets against the window centres.

    Same sign convention as `drift`: offset = ours - theirs, positive = we run
    late. Returns `{"per_1000": None, "windows": [...]}` when fewer than
    `TP_MIN_WINDOWS` windows read -- never a guess.
    """
    ends = [f for v in orig for f in v.attack_frames]
    horizon = nframes if nframes is not None else (max(ends) + 1 if ends else 0)
    out: dict = {"per_1000": None, "windows": [], "window": window}
    ours_sets = [set(v.attack_frames) for v in ours]
    ours_sorted = [sorted(v.attack_frames) for v in ours]
    last = 0
    first = True
    for w0 in range(0, horizon, window):
        theirs = [[f for f in v.attack_frames if w0 <= f < w0 + window]
                  for v in orig]
        total = sum(len(t) for t in theirs)
        if total < TP_MIN_PAIRS:
            continue
        radius = TP_INIT_RADIUS if first else TP_TRACK_RADIUS
        best_d, best_n = None, -1
        scored = []
        for d in sorted(range(last - radius, last + radius + 1),
                        key=lambda x: (abs(x - last), x)):
            n = sum(1 for vi, fs in enumerate(theirs) for a in fs
                    if any((a + d + s) in ours_sets[vi]
                           for s in range(-TP_SNAP, TP_SNAP + 1)))
            scored.append((d, n))
            if n > best_n:
                best_d, best_n = d, n
        if first:
            # A periodic original scores near-equal at every multiple of its
            # row, so the biggest vote is not the real offset: take the
            # offset nearest zero that is within TP_SEED_NEAR of the best.
            best_d, best_n = next((d, n) for d, n in scored
                                  if n >= TP_SEED_NEAR * best_n)
        if best_n < TP_MIN_PAIRS or best_n / total < TP_MIN_SHARE:
            continue
        offs = []
        for vi, fs in enumerate(theirs):
            cand = ours_sorted[vi]
            for a in fs:
                near = min(cand, key=lambda b: abs(b - (a + best_d)),
                           default=None)
                if near is not None and abs(near - (a + best_d)) <= TP_PAIR_TOL:
                    offs.append(near - a)
        if len(offs) < TP_MIN_PAIRS:
            continue
        offs.sort()
        med = offs[len(offs) // 2]
        out["windows"].append((w0 + window // 2, med, len(offs)))
        last, first = med, False
    ws = out["windows"]
    if len(ws) < TP_MIN_WINDOWS or ws[-1][0] - ws[0][0] < MIN_DRIFT_BASELINE:
        return out
    mx = sum(x for x, _, _ in ws) / len(ws)
    my = sum(y for _, y, _ in ws) / len(ws)
    sxx = sum((x - mx) ** 2 for x, _, _ in ws)
    slope = sum((x - mx) * (y - my) for x, y, _ in ws) / sxx
    out["per_1000"] = slope * 1000.0
    out["total"] = slope * (ws[-1][0] - ws[0][0])
    out["lag"] = ws[0][1]
    out["n_windows"] = len(ws)
    return out


def pace(orig: Trace, ours: Trace) -> dict:
    """How long our row is against the original's, and how uniformly.

    `median` is the ratio to read: a few very long gaps -- a voice resting
    through a section -- dominate a least-squares fit, and on ACE_II the fit
    comes out 0.727 where the median of the same ratios is 1.509, disagreeing
    about which side is faster. `slope` is kept beside it because the two
    parting company is itself a signal that the material diverges.

    **What this measures is note-to-note timing, which is `rows per note` x
    `row length` -- and it cannot separate the two.** A conversion that gives
    every note 4 rows where the player gives it 3 units reads exactly like one
    whose rows are 4/3 too long, and the IQR is tight in both cases. Spellbound
    is the file where they diverge: `--pace` says 2.97 frames where the
    player's own cycle profile says 2.2, and the missing factor is rows per
    note. Where the two disagree, the cycle profile wins -- it measures the
    original alone and owes nothing to what we emitted.

    `spread` is the interquartile range of those ratios. A row of the wrong
    length compresses every gap by the same factor and reads tight; a spread
    one means the pacing is *irregular*, which is a gate whose interval
    alternates (ACE II runs 5 frames then 6) or material dropped often enough
    to move a quartile. It is deliberately not sensitive to a single omission:
    one dropped section leaves eleven gaps at 1.0 and one at 4, the quartiles
    do not move, and the median still correctly says the row length is right.
    """
    g = [x for v in range(3) for x in matched_gaps(orig[v], ours[v])]
    # 6 was far too low. A file the conversion largely misses leaves difflib a
    # handful of matched notes, and a ratio over 7 gaps with an interquartile
    # range spanning a factor of three was reported in bold as "their row is
    # 3.75 frames" -- which is what §7c was built on, and it was noise. The
    # files where this measure is worth anything carry hundreds of gaps
    # (Ricochet 359 at an IQR of zero, Tarzan 418 the same).
    if len(g) < MIN_PACE_GAPS:
        return {"n": len(g)}
    num = sum(a * b for a, b in g)
    den = sum(a * a for a, _ in g)
    ratios = sorted(b / a for a, b in g)
    q1, q3 = ratios[len(ratios) // 4], ratios[3 * len(ratios) // 4]
    median = ratios[len(ratios) // 2]
    # How much of the original the matched notes cover. This guards a real
    # hazard -- a tight IQR over many gaps is still a biased sample if
    # difflib matched a sliver of the tune -- but be clear about what it does
    # NOT do: on this corpus it rejects nothing the count gate did not already
    # reject, and it does not catch the one figure known to be wrong.
    # Spellbound's -m1 ratio passes all three gates (100 gaps, 5.9% IQR, 59%
    # coverage) and is still wrong; a direct count of its pattern data settled
    # that (v0.5.118), and no threshold here would have. Lowering the bar to
    # catch it would reject Warhawk, whose coverage is 58% and whose ratio is
    # right. A confidence gate cannot substitute for a measurement of a
    # different kind.
    total = sum(len(v.attacks) for v in orig)
    out = {"n": len(g), "slope": num / den if den else None,
           "median": median, "q1": q1, "q3": q3, "spread": q3 - q1,
           "coverage": (len(g) + 1) / total if total else 0.0}
    # BOTH refusals below say "this instrument cannot measure this file", and
    # NEITHER says "the conversion is wrong". The distinction is not pedantry:
    # censused at v0.5.411, 14 of the 83 converting files are refused here, and
    # of the six refused for coverage, FIVE convert at 97-100% melody --
    # Saboteur_II, Chain_Reaction, Kings_of_the_Beach_intro and Zoolook all at
    # 100% with every voice at ratio 1.00 and pitches 100% the same, and
    # Bump_Set_Spike at 97%. So a refusal here is overwhelmingly --pace's own
    # note matching failing, not a tune it declines to vouch for, and the old
    # wording ("too little of the tune to time") read as the second.
    if out["coverage"] < MIN_PACE_COVERAGE:
        out["unreliable"] = (f"--pace matched only {out['coverage']:.0%} of "
                             f"the original's notes, below the {MIN_PACE_COVERAGE:.0%} "
                             f"it needs to time anything -- a limit of THIS "
                             f"measurement, not a verdict on the conversion; "
                             f"read melody/--diagnose for that")
    # A wide IQR means the matched notes do not agree with each other about
    # the ratio, so their median is not a row length whatever its value.
    #
    # The bound was calibrated when "the files whose row length is
    # independently confirmed carry 100-400 gaps at an IQR of 0-3%" (above),
    # and the corpus has moved under it: the gate readings of v0.5.248,
    # v0.5.402 and v0.5.410 gave many files an exactly FRACTIONAL row, whose
    # gaps legitimately alternate (8/3 frames is 3,3,2), which spreads the
    # ratio without anything being wrong. Fractional-row files are refused
    # here 11 times in 35 against 3 in 48 for integer rows -- a five-fold
    # risk, though NOT a sufficient cause, since 24 fractional-row files pass
    # this gate. Re-calibrating it is a threshold change and wants the noise
    # floor measured first, so it is named rather than tuned.
    if median and (q3 - q1) / median > MAX_PACE_IQR:
        out["unreliable"] = (f"IQR spans {(q3 - q1) / median:.0%} of the "
                             f"median, over the {MAX_PACE_IQR:.0%} bound -- "
                             f"the matched notes disagree about the ratio, so "
                             f"their median is not a row length; again a limit "
                             f"of this measurement rather than of the tune")
    return out


def _skip_gate_multiplier(sid: Path) -> int | None:
    """recommended_multiplier with the skip counter taken into account."""
    try:
        from h2g.convert import _detect_tables
        from h2g.goatwriter import (find_song_speeds, pack_subtune,
                                    recommended_multiplier)
        s = load_sid(str(sid))
        # Captured BEFORE _detect_tables reassigns `s`, and off the loaded
        # file rather than off `sid`, which is a Path here and not a SidFile.
        start_song = s.start_song
        s, det = _detect_tables(s, lambda m: None)
        sp = find_song_speeds(s, det if det.can_convert else None)
        return recommended_multiplier(sp, pack_subtune(sp, start_song), True)
    except Exception:                                          # noqa: BLE001
        return None


def pace_report(sid: Path, workdir: Path, opts: dict, args,
                multiplier: int = 1) -> str:
    """What `--pace` prints for one file.

    The question it exists for: `melody` is a sequence ratio, and reading one
    as evidence about speed is an inference that has been wrong here before.
    A conversion playing too fast overruns the traced window and scores worse
    than one playing too slow, so `melody` can prefer the wrong call rate --
    it did for 17 files in v0.5.99, which were written up as "a factor of two
    out" when the real error was between 10% and 50%.
    """
    out: list[str] = []
    # The original at `traced`, ours at its counterpart: a pinned file's
    # diagonal is two different pieces of music, and a pace read across them
    # times nothing (SUBTUNE_COUNTERPART).
    traced, our_traced, _pinned = resolve_pair(sid, args.subtune)
    try:
        sng = convert(str(sid), log=lambda m: None, **opts)
    except Exception as exc:                                  # noqa: BLE001
        return f"{sid.name}: will not convert -- {type(exc).__name__}: {exc}\n"
    sng, _ = legalise_restarts(sng)
    packed = pack_sid(sng, workdir, args.gt2reloc, multiplier, original=sid)
    if packed is None:
        return f"{sid.name}: converted, but gt2reloc wrote no .sid\n"
    local = workdir / "o.sid"
    shutil.copyfile(sid, local)
    cal, _ft = table_calibration(sid, opts)
    a = run_siddump(local, args.seconds, traced, args.siddump, cal)

    speeds = find_song_speeds(load_sid(str(sid)))
    # The row the conversion was actually written for, which is not the raw
    # gate when --skip-gate corrected it.
    read = effective_frames(speeds, traced, bool(opts.get("skip_gate")))
    tempo = None
    out.append(f"{sid.name}: subtune {traced}"
               + (f" against our o{our_traced} (pinned)" if _pinned else "")
               + f", {args.seconds}s, "
               f"packed -S{multiplier}; speed gate reads "
               f"{read if read is not None else 'nothing'} frame(s) per "
               f"duration unit")

    tempo = (read or 0) * multiplier          # calls per row, as emitted
    rates = sorted({1, multiplier})
    seen = []
    for m in rates:
        b = run_siddump(packed, args.seconds, our_traced, args.siddump,
                        calls=m)
        got = pace(a, b)
        if got.get("slope") is None:
            out.append(f"  -m{m}: only {got['n']} matched gap(s) -- the two "
                       "sides share too little material to time")
            continue
        # Our row is `tempo` calls, which is tempo/m frames when the play
        # routine runs m times a frame. Dividing that by the slope gives the
        # original's row in frames -- the same number whichever rate it is
        # taken at, which is what makes it worth reporting over a slope.
        ours = tempo / m if tempo else None
        if got.get("unreliable"):
            out.append(f"       ({got['unreliable']})")
            continue
        seen.append((m, got, (ours / got["median"]) if ours else None))
        out.append(
            f"  -m{m}: our row {'' if ours is None else f'{ours:.2f} frames, '}"
            f"ours/theirs {got['median']:.3f}  (IQR {got['q1']:.3f}-"
            f"{got['q3']:.3f} over {got['n']} gaps; least-squares fit "
            f"{got['slope']:.3f})")
        # The cumulative reading of the same two traces. A row that is a
        # fraction of a frame wrong is invisible above -- Goattracker rows are
        # whole play calls, so the error lands as zero on most gaps and one
        # frame on the occasional one, and the median comes out 1.000 exactly.
        dr = drift(a, b)
        if dr.get("unfitted"):
            out.append(f"       drift: {dr['unfitted']}")
        elif dr.get("per_1000") is not None:
            sign = "late" if dr["total"] > 0 else "early"
            out.append(
                f"       drift {dr['per_1000']:+.2f} frames/1000 "
                f"(IQR {dr['q1_per_1000']:+.2f}..{dr['q3_per_1000']:+.2f}) -- "
                f"{abs(dr['total']):.1f} frames {sign} across "
                f"{dr['span']} frames; MAD {dr['mad']:.1f}, "
                f"lag {dr['intercept']:+.1f}")
    if seen:
        trues = [t for _, _, t in seen if t]
        spread = min(g["spread"] for _, g, _ in seen)
        if trues:
            out.append(
                f"  **their row is {sum(trues) / len(trues):.2f} frames**, "
                f"where the gate was read as {read}. "
                + ("Tight ratios: this is the row length, not irregular "
                   "pacing."
                   if spread < 0.12 else
                   "Spread ratios: the pacing is irregular, so the row "
                   "length above is an average over gaps that differ -- an "
                   "alternating gate, or material dropped throughout."))
        at_packed = next((g for m, g, _ in seen if m == multiplier), None)
        if at_packed:
            out.append(f"  at the rate it is packed for, "
                       f"{abs(1 - at_packed['median']):.0%} out")
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------
# --diagnose: why one file scores low
# --------------------------------------------------------------------------
# A low melody score names no cause. Four different defects present as one
# number -- a whole voice missing, a constant transposition, under-production
# with the pitches exact, and genuinely different music -- and a fifth, which
# turns out to be the commonest of them, is that the two sides are not the same
# piece of music at all because the subtunes do not correspond.
#
# That last one is invisible to every other mode here. `--search-subtunes`
# varies *our* index while holding the original's at its startSong, so it finds
# a counterpart displaced by a dropped subtune and nothing else. It cannot find
# a file whose .sid carries an init wrapper that renumbers the subtune before
# the player sees it, because there the original's own index has moved. Two
# corpus files do exactly that (SUBTUNE_REMAP below) and both sat in the
# report's "plays something else" bucket for as long as it has existed.
#
# The order below is the order the questions have to be asked in: a per-voice
# analysis of two different pieces of music is noise.

# How many subtunes a side may contribute to the matrix. One trace per row and
# per column, one comparison per cell, so it is quadratic in the claim -- and
# the claim is not always honest (Rasputin's header says 18 and 15 of them play
# two notes in forty-five seconds). Never capped silently: the header says what
# was left out.
MATRIX_CAP = 24

_NOTE_STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def _semitone(name: str) -> int:
    """siddump's note name ('C-4', 'F#3') as an absolute semitone number."""
    return _NOTE_STEP[name[0]] + (1 if name[1] == "#" else 0) + 12 * int(name[2])


def shift_sweep(orig: Voice, ours: Voice, span: int = 24):
    """(best shift, its ratio, the ratio at zero) over +/- `span` semitones.

    The shift is signed the way a reader wants to hear it: *ours* relative to
    the original, so -7 means we play the tune a fifth low. The sweep
    therefore subtracts the candidate from our notes rather than adding it --
    the other convention returns the correction rather than the defect, and
    reports a voice played seven semitones flat as "+7".

    A position-aligned modal delta proves a transposition when its share is
    high but proves nothing when it is low, because the alignment slips
    whenever either side drops notes -- which is the regime every low-scoring
    file is in. Sweeping a constant shift and taking the sequence ratio at each
    does not depend on the alignment surviving: a transposed file peaks sharply
    away from zero, a scrambled one is flat.
    """
    a = [_semitone(n) for n in orig.collapsed]
    b = [_semitone(n) for n in ours.collapsed]
    if not a or not b:
        return 0, 0.0, 0.0
    at_zero = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    best_k, best = 0, at_zero
    for k in range(-span, span + 1):
        if k == 0:
            continue
        r = difflib.SequenceMatcher(None, a, [x - k for x in b],
                                    autojunk=False).ratio()
        if r > best:
            best_k, best = k, r
    return best_k, best, at_zero


def classify_voice(orig: Voice, ours: Voice) -> str:
    """Which defect this voice's share of the score is.

    Ordered most-specific first, because each test is only meaningful once the
    earlier ones have been excluded -- a transposition sweep over a voice we
    never played reports a spurious peak off two or three notes.
    """
    oa, ua = len(orig.attacks), len(ours.attacks)
    if not oa and not ua:
        return "silent in both"
    if not oa:
        return f"invented: we play {ua} attacks where the original plays none"
    if not ua:
        return f"absent: the original plays {oa} attacks, we play none"
    k, best, at_zero = shift_sweep(orig, ours)
    op, up = set(orig.attacks), set(ours.attacks)
    exact = len(op & up) / len(op | up) if (op | up) else 0.0
    # Asked before any defect, because this function is also run at the *right*
    # counterpart -- and a voice that agrees must not be described as one of
    # the four ways of disagreeing.
    if at_zero >= 0.5 and best - at_zero < 0.15:
        return (f"matches: ratio {at_zero:.2f}, "
                f"pitches {exact:.0%} the same")
    # A peak has to beat zero by a real margin *and* be worth something in
    # absolute terms; any two sequences peak somewhere.
    if k and best >= 0.5 and best - at_zero >= 0.15:
        return (f"transposed {k:+d} semitones "
                f"(ratio {at_zero:.2f} at 0, {best:.2f} at {k:+d})")
    if ua < oa * 0.6 and exact >= 0.5:
        return (f"under-produced: {ua} attacks against {oa}, "
                f"pitches {exact:.0%} the same")
    if ua > oa * 1.6 and exact >= 0.5:
        return (f"over-produced: {ua} attacks against {oa}, "
                f"pitches {exact:.0%} the same")
    return (f"different music: no shift beats {at_zero:.2f} "
            f"(best {best:.2f} at {k:+d}), pitches {exact:.0%} the same")


# Files whose .sid init is a wrapper renumbering the subtune before the player
# sees it. Established by reading the init routine, not inferred from the
# matrix -- the matrix is only what made it worth reading. Recorded so the
# diagnosis prints the reason beside the evidence; the converter never consults
# it, because the remap is in the .sid's own glue code and not in the music.
SUBTUNE_REMAP = {
    "Dragons_Lair_Part_II.sid":
        "init $AF00 maps PSID 0 to song 9, 1 to song 7 and 9 to song 8, and "
        "sends 2..8 through a table at $AF88 while copying a 512-byte pattern "
        "bank into $BE00 that a static rip cannot see",
    "Rasputin.sid":
        "init $CFB5 sends PSID 0 and 1 to a different entry ($C000, with "
        "$C54C set to $FF) and maps PSID n>=2 to song n-2",
}


def subtune_matrix(orig: Path, packed: Path, args, cal: int,
                   norig: int, nours: int, multiplier: int = 1):
    """melody[i][j] for the original's subtune i against ours j.

    The whole point is that the diagonal is not the answer. A file whose best
    match per row sits off the diagonal is a numbering question, and until that
    is settled every other number about the file compares two different pieces
    of music.

    `multiplier` belongs to OUR side only, exactly as in `_measure`: the
    original is a 50 Hz VBI tune and the -S factor is a property of what
    gt2reloc packed. Passing it was missed when the matrix was written, so
    every cell of a multispeed file compared the original at speed against our
    conversion at 1/multiplier of it -- Spellbound's diagonal read 57% where
    the report's own row for the same pair reads 93%, and a reader had no way
    to tell that from a genuine mismatch. Same defect as the probe of
    § 7.ggggg, in the tool rather than in a scratch script.
    """
    ni, nj = min(norig, MATRIX_CAP), min(nours, MATRIX_CAP)
    ours = [run_siddump(packed, args.seconds, j, args.siddump,
                        calls=multiplier) for j in range(nj)]
    grid = []
    for i in range(ni):
        a = run_siddump(orig, args.seconds, i, args.siddump, cal)
        grid.append([compare(a, b)["melody"] for b in ours])
    return grid, ni, nj


def diagnose(sid: Path, workdir: Path, opts: dict, args,
             multiplier: int = 1) -> str:
    """What `--diagnose` prints for one file: correspondence, then cause."""
    out: list[str] = []
    hdr = load_sid(str(sid))
    traced, our_traced, pinned = resolve_pair(sid, args.subtune)
    try:
        sng = convert(str(sid), log=lambda m: None, **opts)
    except Exception as exc:                       # noqa: BLE001
        return f"{sid.name}: will not convert -- {type(exc).__name__}: {exc}\n"
    lengths = song_lengths(sng)
    sng, patched = legalise_restarts(sng)
    packed = pack_sid(sng, workdir, args.gt2reloc, multiplier,
                      original=sid)
    if packed is None:
        return f"{sid.name}: converted, but gt2reloc wrote no .sid\n"
    local = workdir / "o.sid"
    shutil.copyfile(sid, local)
    cal, _ft = table_calibration(sid, opts)

    on = " ".join(k for k, v in sorted(opts.items()) if v is True)
    out.append(f"{sid.name}: header claims {hdr.subtunes} subtune(s), "
               f"startSong {hdr.start_song} (traced as {traced}); "
               f"our .sng carries {len(lengths)}")
    out.append(f"  {args.seconds}s per trace, gt2reloc -S{multiplier}, "
               f"{patched} restart(s) legalised, calibration {cal or 'none'}")
    out.append(f"  options: {on or '(none)'}")
    remap = SUBTUNE_REMAP.get(sid.name)
    if remap:
        out.append(f"  known subtune remap: {remap}")
    if pinned:
        out.append(f"  pinned pair (SUBTUNE_COUNTERPART): every other number "
                   f"for this file is taken at s{traced} against o{our_traced}")
    out.append("")

    grid, ni, nj = subtune_matrix(local, packed, args, cal,
                                  hdr.subtunes, len(lengths), multiplier)
    if ni < hdr.subtunes or nj < len(lengths):
        out.append(f"  matrix capped at {MATRIX_CAP} a side: showing {ni} of "
                   f"{hdr.subtunes} original and {nj} of {len(lengths)} ours")
    out.append("  melody %, rows = the original's subtune, columns = ours:")
    out.append("       " + "".join(f"  o{j:<3}" for j in range(nj)))
    for i, row in enumerate(grid):
        mark = "*" if i == traced else " "
        out.append(f"  {mark}s{i:<3}" + "".join(f" {100 * m:4.0f}" for m in row))
    out.append("  (* is the subtune every other number for this file is taken at)")
    out.append("")

    # The correspondence, stated rather than left to be read off the grid.
    best_j = [max(range(nj), key=lambda j: row[j]) for row in grid]
    strong = [(i, j, grid[i][j]) for i, j in enumerate(best_j)
              if grid[i][j] >= 0.5]
    if strong:
        out.append("  matches at 50% or better: "
                   + ", ".join(f"s{i}->o{j} {100 * m:.0f}%" for i, j, m in strong))
    else:
        out.append("  no original subtune matches any of ours at 50% or better")
    off = [(i, j) for i, j, _ in strong if i != j]
    if off:
        out.append("  ** the correspondence is not the identity: "
                   + ", ".join(f"s{i} is our o{j}" for i, j in off))
        # Which of ours the REST of this file's numbers were actually taken
        # against. `_measure` runs a `--search-subtunes` window over our side
        # (default 3, so one either side of the traced index) and records the
        # winner as `matched_subtune`; this line asserted the diagonal and so
        # cried wolf on exactly the files the window already rescues.
        # Action Biker was one: s0<->o1 and s1<->o0 was a real converter
        # defect, and the shipped row for it read melody 100% throughout,
        # because the window had scored s1 against o0. A false alarm about the
        # report is as damaging as a missed one -- the correspondence claim
        # above is about the CONVERTER and stands either way; this sentence is
        # about the MEASUREMENT and has to know what the measurement does.
        search = int(getattr(args, "search_subtunes", 1) or 1)
        half = search // 2
        window = (range(max(0, traced - half), traced + search - half)
                  if search > 1 else [traced])
        counterpart = best_j[traced] if traced < len(best_j) else traced
        if pinned:
            out.append(
                f"     Every other number for this .sid is taken at s{traced}"
                f" against o{our_traced}: the pair is pinned in"
                " SUBTUNE_COUNTERPART"
                + ("" if counterpart == our_traced else
                   f", BUT this matrix's best for s{traced} is o{counterpart}"
                   " -- the pin is stale or wrong, re-read the file")
                + ". The numbering is still wrong in the .sng.")
        elif counterpart != traced and counterpart in window:
            out.append(
                f"     Every other number for this .sid is taken at s{traced}"
                f" against o{counterpart}, not o{traced}:"
                f" --search-subtunes {search} finds the counterpart inside its"
                " window, so the row is already comparing the right music."
                " The numbering is still wrong in the .sng.")
        else:
            out.append(
                f"     Every other number for this .sid is taken at s{traced}"
                f" against o{traced}"
                + (f" (--search-subtunes {search} searched o{window[0]}.."
                   f"o{window[-1]} and o{counterpart} is outside it)"
                   if search > 1 and counterpart != traced else "")
                + ", so it compares two different pieces of music until this"
                  " is accounted for.")
    elif strong:
        out.append("  the correspondence is the identity where it is legible")
    out.append("")

    # Per-voice cause, at the traced subtune and again at its real counterpart.
    pairs = [("as measured", traced, our_traced)]
    if traced < len(best_j) and best_j[traced] != our_traced:
        pairs.append(("at the best counterpart", traced, best_j[traced]))
    for label, i, j in pairs:
        if i >= ni or j >= nj:
            continue
        # Our side at the rate it was packed for; the original at 50 Hz. Same
        # rule as the matrix above and as `_measure`.
        a = run_siddump(local, args.seconds, i, args.siddump, cal)
        b = run_siddump(packed, args.seconds, j, args.siddump, calls=multiplier)
        out.append(f"  s{i} against o{j} ({label}), melody "
                   f"{100 * compare(a, b)['melody']:.0f}%:")
        for v, (ov, nv) in enumerate(zip(a, b)):
            out.append(f"    voice {v}: {classify_voice(ov, nv)}")
            out.append(f"      {describe_voice_travel(ov, nv)}")
    return "\n".join(out) + "\n"


def _print_progress(sid: Path, row: dict) -> None:
    note = (f"melody {_fmt_pct(row['melody'])} retrig "
            f"{row['retrigger_ratio']:.2f} wave {_fmt_pct(row.get('wave'))}"
            if row["status"] in ("measured", "silent")
            and row["retrigger_ratio"] else row["status"])
    print(f"  {row.get('file', sid.name):44} {note}", file=sys.stderr)


# **--all-subtunes.** The default report scores ONE subtune per file (the
# header's startSong, or SUBTUNE_COUNTERPART's pin); 158 further subtunes of
# ours were never measured. This walks every subtune of OURS and pairs it to an
# original subtune through the same machinery `--diagnose` prints:
# `subtune_matrix` (melody for every original x ours cell) and
# `SUBTUNE_COUNTERPART`. The two things it must never do are score a stub and
# score a pairing the matrix does not support -- a number for two different
# pieces of music reads as a converter defect (FIDELITY-TOOL-IMPROVEMENTS,
# "what not to do" 3) -- so those rows are recorded `unpaired`, with the
# reason, and carry no score. A subtune the converter or gt2reloc dropped is
# recorded `dropped`, with the reason convert logged (the "Header claims ..."
# lines) where it logged one. Written to its own JSON and report; the default
# report and `build/fidelity.json` are never touched.
ALL_SUBTUNES_JSON = "build/fidelity_subtunes.json"
ALL_SUBTUNES_MD = "docs/SUBTUNE-FIDELITY.md"
# A non-pinned pairing needs the matrix's melody at 50% or better, the same
# bar `--diagnose` uses for "matches".
PAIR_MIN = 0.5
# The main report's own files, which the sweep refuses to overwrite.
_MAIN_REPORT_PATHS = ("build/fidelity.json", "docs/FIDELITY.md")


def all_subtunes_rows(sid: Path, workdir: Path, opts: dict, args,
                      multiplier: int = 1) -> list[dict]:
    """One row per subtune of OURS, plus one per original subtune we dropped.

    `status` is `measured` (scored at the pair in `orig_subtune`/`our_subtune`,
    all the usual columns present), `unpaired` (no score, `reason` says why),
    `dropped` (the subtune does not reach the packed .sid, `reason` says why),
    or `not converted` / `not packed` for the whole file.
    """
    base = {"file": sid.name}
    logs: list[str] = []
    try:
        sng = convert(str(sid), log=logs.append, **opts)
    except Exception as exc:                       # noqa: BLE001
        return [{**base, "status": "not converted",
                 "detail": f"{type(exc).__name__}: {exc}"}]
    lengths = song_lengths(sng)
    nours = len(lengths)
    hdr = load_sid(str(sid))
    exp = greloc_export(lengths)
    sng, _patched = legalise_restarts(sng)
    packed = pack_sid(sng, workdir, args.gt2reloc, multiplier, original=sid)
    if packed is None:
        return [{**base, "status": "not packed",
                 "detail": "gt2reloc wrote no .sid"}]

    rows: list[dict] = []

    local = workdir / "o.sid"
    shutil.copyfile(sid, local)
    cal, _ft = table_calibration(sid, opts)
    grid, ni, nj = subtune_matrix(local, packed, args, cal,
                                  hdr.subtunes, nours, multiplier)
    pin = SUBTUNE_COUNTERPART.get(sid.name)
    default = resolve_pair(sid, args.subtune)[:2]
    sargs = copy.copy(args)
    sargs.search_subtunes = 1          # the pair is named; do not search it
    for j in range(nours):
        row = {**base, "our_subtune": j, "orig_subtune": None}
        if j in exp["lost"]:
            rows.append({**row, "status": "dropped", "reason": (
                f"gt2reloc exports {exp['exported']} of {exp['subtunes']} "
                "subtunes (greloc.c:200-255) and never writes this one")})
            continue
        if j in exp["stub"]:
            rows.append({**row, "status": "unpaired", "reason": (
                "stub: a voice has zero orderlist length, gt2reloc writes an "
                "empty entry that plays nothing")})
            continue
        if j >= nj or not ni:
            rows.append({**row, "status": "unpaired", "reason": (
                f"beyond the matrix cap ({MATRIX_CAP} a side), no pairing "
                "evidence")})
            continue
        pinned = bool(pin and pin[1] == j and pin[0] < ni)
        cand = pin[0] if pinned else max(range(ni), key=lambda i: grid[i][j])
        m = grid[cand][j]
        diag = grid[j][j] if j < ni else None
        row.update({"orig_subtune": cand, "matrix_melody": round(m, 4),
                    "pinned": pinned, "is_default": (cand, j) == default})
        if (not pinned and m < PAIR_MIN) or (diag is not None and m < diag):
            why = (f"best original s{cand} matches at {100 * m:.0f}%, under "
                   f"the {100 * PAIR_MIN:.0f}% a pairing needs"
                   if not pinned and m < PAIR_MIN else
                   f"s{cand} matches at {100 * m:.0f}%, below the diagonal "
                   f"s{j}'s {100 * diag:.0f}%")
            rows.append({**row, "status": "unpaired",
                         "reason": f"matrix does not support a pairing: {why}"})
            continue
        try:
            r = measure(sid, workdir, opts, sargs, multiplier, pair=(cand, j))
        except Exception as exc:                   # noqa: BLE001
            rows.append({**row, "status": "error",
                         "reason": f"{type(exc).__name__}: {exc}"})
            continue
        rows.append({**r, **row, "status": r.get("status", "measured")})
    # Original subtunes the .sng does not carry. `convert` says why in its
    # own words when it trims; a trim it did not announce is recorded as that.
    # Decided last: an original index that some subtune of ours was paired to
    # (Commodore_64_Music_Examples' s1 is its o0) is carried, not dropped.
    paired = {r["orig_subtune"] for r in rows
              if r["status"] in ("measured", "error")}
    claimed = [m.strip() for m in logs if m.startswith("Header claims")]
    for i in range(nours, hdr.subtunes):
        if i in paired:
            continue
        rows.append({**base, "status": "dropped", "orig_subtune": i,
                     "our_subtune": None,
                     "reason": ("; ".join(claimed) if claimed else
                                f"convert logged no reason (header claims "
                                f"{hdr.subtunes}, the .sng carries {nours})")})
    rows.sort(key=lambda r: (r.get("our_subtune") is None,
                             r.get("our_subtune") or 0,
                             r.get("orig_subtune") or 0))
    return rows


def all_subtunes_report(rows: list[dict], args) -> str:
    """The Markdown for `docs/SUBTUNE-FIDELITY.md`: every row, no verdicts."""
    def pct(v):
        return "-" if v is None else f"{100 * v:.0f}"
    counts = Counter(r["status"] for r in rows)
    out = ["# Subtune fidelity (`--all-subtunes`)", "",
           f"Traced at `-t {args.seconds}`, version {__version__}"
           + (f", {args.label}" if getattr(args, "label", None) else "")
           + ". Separate from `docs/FIDELITY.md`, which scores one subtune "
           "per file; nothing here changes that report or "
           "`build/fidelity.json`.", "",
           "Every subtune of OURS is paired to an original subtune through "
           "`SUBTUNE_COUNTERPART` or the `--diagnose` melody matrix. A pair the "
           "matrix does not support, and a stub, is `unpaired` and carries no "
           "score; a subtune that does not reach the packed .sid is "
           "`dropped`, with convert's reason.", "",
           "Rows: " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())),
           ""]
    defaults = {r["file"]: r for r in rows
                if r.get("is_default") and r["status"] == "measured"}
    out += ["| file | orig | ours | status | melody | aud | vs default | note |",
            "|---|---:|---:|---|---:|---:|---:|---|"]
    low = []
    for r in rows:
        d = defaults.get(r["file"])
        delta = ""
        if r["status"] == "measured" and d is not None and r is not d:
            parts = []
            for col in ("melody", "aud"):
                if r.get(col) is not None and d.get(col) is not None:
                    gap = r[col] - d[col]
                    parts.append(f"{col} {100 * gap:+.0f}")
                    if gap <= -0.10:
                        low.append((r["file"], r["our_subtune"], col, gap))
            delta = ", ".join(parts)
        note = r.get("reason") or r.get("detail") or (
            "default pair" if r.get("is_default") else
            "pinned" if r.get("pinned") else "")
        o = "-" if r.get("orig_subtune") is None else f"s{r['orig_subtune']}"
        u = "-" if r.get("our_subtune") is None else f"o{r['our_subtune']}"
        out.append(f"| {r['file']} | {o} | {u} | {r['status']} | "
                   f"{pct(r.get('melody'))} | {pct(r.get('aud'))} | {delta} | "
                   f"{str(note).replace('|', '/')} |")
    out += ["", "## Measured subtunes 10 or more points below their file's default",
            ""]
    out += ([f"- {f} o{j}: {c} {100 * g:+.0f}" for f, j, c, g in low]
            or ["- none"])
    return "\n".join(out) + "\n"


def _run_all_subtunes(sids: list[Path], doc: dict, args, workdir: Path) -> int:
    root = Path(__file__).resolve().parent.parent
    json_path = Path(args.json) if args.json else root / ALL_SUBTUNES_JSON
    md_path = Path(args.output) if args.output else root / ALL_SUBTUNES_MD
    for given, main_rel in ((json_path, _MAIN_REPORT_PATHS[0]),
                            (md_path, _MAIN_REPORT_PATHS[1])):
        if given.resolve() == (root / main_rel).resolve():
            print(f"error: --all-subtunes never writes {main_rel}",
                  file=sys.stderr)
            return 2
    rows: list[dict] = []
    for sid in sids:
        opts = _preset_opts(doc, sid.name)
        for flag in ("slides", "effects", "fold_transpose", "regrid"):
            if getattr(args, flag, False):
                opts[flag] = True
        mult = _preset_multiplier(doc, sid.name)
        part = all_subtunes_rows(sid, workdir, opts, args, mult)
        for r in part:
            r.setdefault("seconds", args.seconds)
            r.setdefault("version", __version__)
            r.setdefault("label", getattr(args, "label", None))
        rows.extend(part)
        print(f"{sid.name}: " + ", ".join(
            f"{k} {n}" for k, n in sorted(Counter(r["status"] for r in part).items())),
            file=sys.stderr)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(all_subtunes_report(rows, args), encoding="utf-8")
    print(f"wrote {json_path} and {md_path}", file=sys.stderr)
    print(preset_opts_miss_report(), file=sys.stderr)
    return 0


def _timed_measure(sid: Path, workdir: Path, opts: dict, args,
                   mult: int, page: str | None = None) -> dict:
    # Wall clock for this one song: convert, pack, trace, render. Not a
    # Dimension, so compare_runs never reads it as a moved column; it is what
    # the listening pages print and what says which songs make a pass slow.
    t0 = time.perf_counter()
    if page is None:
        row = measure(sid, workdir, opts, args, mult)
    else:
        row = measure(sid, workdir, opts, args, mult, pair=_extra_pair(page))
        row["file"] = f"{page}.sid"
        row["source"] = sid.name
    row["measure_seconds"] = round(time.perf_counter() - t0, 1)
    return row


def _extra_pair(page: str) -> tuple[int, int]:
    e = EXTRA_PAGES[page]
    return e["subtune"], e.get("ours", e["subtune"])


def _extra_jobs(sids: list[Path]) -> list[tuple[Path, str]]:
    """(source .sid, page name) for every `extra_pages.EXTRA_PAGES` entry whose
    source is in this sweep. Each becomes a row of its own, named
    `<page>.sid` and carrying `source`, traced at the page's subtune with the
    source's presets -- the same conversion `listen.py` stages for that page,
    so its listening page reads a FIDELITY.md row like any other tune."""
    by_name = {s.name: s for s in sids}
    return [(by_name[e["source"]], page) for page, e in EXTRA_PAGES.items()
            if e["source"] in by_name]


def _worker_init(pal_flag) -> None:
    # A spawned worker re-imports this module, so anything main() changed in
    # the module's globals has to be put back here (--ntsc's PAL_FLAG).
    globals()["PAL_FLAG"] = pal_flag


def _measure_one(sid: Path, opts: dict, mult: int, page: str | None,
                 args) -> dict:
    # One private scratch directory per song: measure()'s intermediates have
    # fixed names, so two songs in one directory would trace each other.
    workdir, _owned = make_workdir(None)
    try:
        return _timed_measure(sid, workdir, opts, args, mult, page)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _prior_seconds(*paths) -> dict[str, float]:
    """`{file: measure_seconds}` from the first readable earlier `--json` run
    among `paths`, or `{}`. Only a scheduling hint, so anything unreadable is
    simply no hint."""
    for p in paths:
        if not p:
            continue
        try:
            doc = json.loads(Path(p).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            doc = doc.get("rows", [])
        got = {r["file"]: r["measure_seconds"] for r in doc
               if isinstance(r, dict) and r.get("file")
               and isinstance(r.get("measure_seconds"), (int, float))}
        if got:
            return got
    return {}


def _longest_first(names: list[str], prior: dict[str, float]) -> list[int]:
    """Indices of `names` in the order to START them: the slowest songs of the
    previous run first, so a 170 s song is not the last one picked up while
    every other worker sits idle. Songs with no previous time go first of all
    -- unknown is the riskier guess -- and ties keep the input order. Only the
    start order changes: rows are written back in input order."""
    return sorted(range(len(names)),
                  key=lambda i: (names[i] in prior, -prior.get(names[i], 0.0), i))


def _measure_parallel(jobs_in: list, args) -> list[dict]:
    """`measure` over `jobs_in` in `args.jobs` processes, rows in input order.

    Options and multipliers are resolved by the caller, in this process, so
    `PRESET_OPTS_MISSES` is filled here exactly as a serial run fills it.
    Songs start longest-first by the previous run's `measure_seconds`, read
    from the `--json` file about to be overwritten, else from `--baseline`.
    """
    from concurrent.futures import ProcessPoolExecutor, as_completed
    rows: list = [None] * len(jobs_in)
    prior = _prior_seconds(getattr(args, "json", None),
                           getattr(args, "baseline", None))
    order = _longest_first([f"{page}.sid" if page else sid.name
                            for sid, _o, _m, page in jobs_in], prior)
    with ProcessPoolExecutor(max_workers=args.jobs, initializer=_worker_init,
                             initargs=(PAL_FLAG,)) as ex:
        futs = {ex.submit(_measure_one, *jobs_in[i], args): i for i in order}
        for fut in as_completed(futs):
            i = futs[fut]
            rows[i] = fut.result()
            _print_progress(jobs_in[i][0], rows[i])
    return rows


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="fidelity", description=__doc__.splitlines()[0])
    p.add_argument("target", nargs="?", help=".sid file or directory of them")
    p.add_argument("--pair", nargs=2, metavar=("A.sid", "B.sid"),
                   help="compare two existing .sid files, skipping conversion")
    p.add_argument("-o", "--output", help="write a Markdown report here")
    p.add_argument("--json", help="write the raw measurements here")
    p.add_argument("--label", help="provenance note for the report header. "
                                   "Defaults to `git rev-parse --short HEAD` "
                                   "plus `-dirty` if this project's files are "
                                   "modified -- a measurement from a "
                                   "half-applied tree has cost this repo two "
                                   "re-runs and had no way to say so. Pass an "
                                   "empty string to suppress it")
    p.add_argument("--baseline", metavar="OLD.json",
                   help="a previous --json run to A/B this one against. Emits "
                        "a per-file delta table, and states which dimensions "
                        "moved -- or that none of them can see the change, "
                        "which is a result rather than a flat table. Refuses "
                        "if the two runs were traced at different seconds, "
                        "subtunes or per-file windows (-t is a floor, see "
                        "--no-window-floor); a difference in conversion options is "
                        "reported as the change under test, not refused")
    p.add_argument("--ab-output", metavar="PATH",
                   help="write the --baseline comparison here instead of "
                        "stdout (the report still goes to -o)")
    p.add_argument("--presets", default=None,
                   help="path to presets.json (default: the repo's own "
                        "presets.json; a named path that does not exist "
                        "is an error)")
    p.add_argument("--length-probe", type=int, default=None, metavar="N",
                   help="when the original is still sounding at the window "
                        "edge, re-ask whether it ends over N x the window "
                        f"(default {LENGTH_PROBE_FACTOR}). Inside its own "
                        "window a tune that stops half a second early looks "
                        "exactly like one that plays on -- Action Biker's "
                        "original ends at 59.54s of a 60s trace -- so the "
                        "`len` column prints `-` for it without this. Pass 1 "
                        "to switch the probe off and pin the window; a file "
                        "whose original outlasts N x the window still reads "
                        "`-`, which is the column declining rather than "
                        "passing it")
    p.add_argument("--no-window-floor", action="store_true",
                   help="trace the register columns over exactly -t even "
                        "where the length probe placed the original's ending "
                        "past it. By default -t is a FLOOR: a file the probe "
                        "finds ending at, say, 245 s is traced over its "
                        "whole 247 s rather than scored as a 180 s prefix, "
                        "and the row records `window_widened_to`. Nothing "
                        "changes for a file that ends inside -t or never "
                        "ends. --baseline refuses across the difference, as "
                        "it does across -t")
    p.add_argument("--loop-window", action="store_true",
                   help="make -t a floor for never-ending originals too "
                        "(off by default, so a default run traces them over "
                        "exactly -t or its window-floor): the probe's trace "
                        "is read for the time "
                        "every voice takes to play its orderlist once "
                        f"(`loop_extent`) and the window widens to it, up to "
                        f"{LOOP_WINDOW_CAP} s, recorded as `window_looped_to` "
                        "(`loop_extent_seconds` is the pass, "
                        "`loop_window_capped` marks the cap binding, "
                        "`loop_unread` a loop that could not be read). "
                        "--baseline drops the rows it moved, as for -t")
    p.add_argument("--census", metavar="PATH",
                   help="classify every onset disagreement by kind "
                        "and write the work list here")
    p.add_argument("--hold-census", metavar="PATH",
                   help="classify every note-length disagreement by kind "
                        "(fetch / slot / sparse / short / long) and write the "
                        "work list here")
    p.add_argument("--depth-census", metavar="PATH",
                   help="split the `depth` shortfall by the instrument "
                        "sounding it, classify each as amplitude or coverage "
                        "(or absent), and write the work list here")
    p.add_argument("--vib-census", metavar="PATH",
                   help="split the `vib` ratio by the instrument sounding it "
                        "and classify each shortfall by the effect bit that "
                        "causes the movement, then write the work list here")
    p.add_argument("--gate-census", metavar="PATH",
                   help="classify every release the original makes by what "
                        "we did there (retrigger / matched / short / held) "
                        "and write the work list here")
    p.add_argument("--naming-census", metavar="PATH",
                   help="split each file's melody delta between the shipped "
                        "preset and the same preset plus the forced option "
                        "flag(s) into its naming and non-naming halves, and "
                        "write the work list here. Needs at least one forcing "
                        "flag (--regrid, --slides, ...), since without one "
                        "both arms are the same conversion")
    p.add_argument("--attack-census", metavar="PATH",
                   help="read how many rasterlines pass between each gate rise "
                        "and the envelope's first increase (ENV3 via VICE, "
                        "each voice swapped onto voice 3), original against "
                        "ours, and write the per-file table here. No other "
                        "column sees this; see attack_lateness.py. Six VICE "
                        "traces a file: use -t 60")
    p.add_argument("--attack-opts", metavar="JSON", default="{}",
                   help="with --attack-census: options laid over the shipped "
                        "preset for OUR side, e.g. '{\"max_hard_restart\": "
                        "true}'. The original is never changed")
    p.add_argument("-t", "--seconds", type=int, default=DEFAULT_SECONDS)
    p.add_argument("-a", "--subtune", default="auto",
                   help="which subtune of the original to trace: a number, or "
                        "'auto' (the default) for the PSID header's own "
                        "startSong -- the subtune a player picks when the user "
                        "picks none, which is not 0 in seven corpus files")
    p.add_argument("--regrid", action="store_true",
                   help="convert with --regrid (one row in N gets an extra "
                        "play call, and the next gives it back) regardless of "
                        "what the presets say. `fidelity_better` cannot select "
                        "this option, so every adoption is hand-measured and "
                        "this is how it gets measured")
    p.add_argument("--slides", action="store_true",
                   help="convert with --slides (the two-byte pitch-slide "
                        "operand) regardless of what the presets say, so the "
                        "option can be measured before it is stored in one")
    p.add_argument("--effects", action="store_true",
                   help="convert with --effects (the instrument effect byte's "
                        "chromatic rise, and no fabricated octave arpeggio) "
                        "regardless of what the presets say")
    p.add_argument("--fold-transpose", action="store_true",
                   help="convert with --fold-transpose (orderlist transposes "
                        "over Goattracker's +14 folded into the notes) "
                        "regardless of what the presets say")
    p.add_argument("--ticks", action="store_true",
                   help="the ORIGINAL alone, timed: the frames on which its "
                        "play routine does markedly more work are its "
                        "sequencer steps, so siddump -z gives its row period "
                        "directly. Checks goatwriter.find_song_speeds against "
                        "the player rather than against our conversion, and "
                        "unlike --pace needs no conversion at all. Prints "
                        "text; writes no report")
    p.add_argument("--pace", action="store_true",
                   help="one file, timed instead of scored: our row length "
                        "against the original's at each candidate call rate, "
                        "fitted over difflib-matched notes. `melody` is a "
                        "sequence ratio and cannot answer this -- a "
                        "conversion playing too fast overruns the window and "
                        "scores worse than one playing too slow. Prints "
                        "text; writes no report")
    p.add_argument("--diagnose", action="store_true",
                   help="one file, explained instead of scored: the subtune "
                        "correspondence matrix (the original's subtunes "
                        "against ours -- the question --search-subtunes "
                        "cannot ask, because it varies our index and not the "
                        "original's), then a per-voice cause for the low "
                        "score. Prints text; writes no report")
    p.add_argument("--all-subtunes", action="store_true",
                   help="measure EVERY subtune of ours against its original "
                        "counterpart (paired through SUBTUNE_COUNTERPART or "
                        "the --diagnose melody matrix). A stub or a pair the "
                        "matrix does not support is recorded `unpaired`, a "
                        "subtune that does not reach the packed .sid "
                        "`dropped` with convert's reason; neither is scored. "
                        "Writes build/fidelity_subtunes.json and "
                        "docs/SUBTUNE-FIDELITY.md (or --json / -o), and "
                        "refuses to write build/fidelity.json or "
                        "docs/FIDELITY.md")
    p.add_argument("--search-subtunes", type=int, default=3, metavar="N",
                   help="try a window of N of our subtunes centred on the "
                        "traced one and keep the best match; our numbering "
                        "shifts when a subtune is dropped. Default 3, i.e. one "
                        "either side -- enough to find a counterpart displaced "
                        "by a dropped subtune. 1 disables it. KEPT at 3 "
                        "deliberately after f63caa1: a dropped subtune is a "
                        "real, non-defect reason our numbering differs, so "
                        "disabling this would charge those files for a "
                        "displacement they cannot avoid. But note what it "
                        "cannot do -- it finds the best counterpart without "
                        "asking WHY ours moved, so it scores a wrong-order "
                        "conversion exactly as well as a displaced one. The "
                        "guard against that is the report's `scored against a "
                        "subtune of ours` line, which names the files; read it "
                        "as a lead, and see that line's own text")
    p.add_argument("--jobs", "-j", type=int, default=1, metavar="N",
                   help="measure N songs at once, each in its own process and "
                        "its own private scratch directory. The report, --json "
                        "and the censuses are written once from the same rows "
                        "in the same order as a serial run, so N changes only "
                        "the wall clock. Songs start slowest-first by the "
                        "previous run's measure_seconds. Each song can take "
                        "about 130 MB since v0.5.501 (6 GB before), so N is "
                        "bounded by cores: 16 on this machine. Ignored for "
                        "--pair, --ticks, --pace, "
                        "--diagnose and --naming-census, and refused with "
                        "--workdir (a named directory is shared by "
                        "construction). Default 1")
    p.add_argument("--workdir", default=WORKDIR,
                   help="scratch path, kept short because gt2reloc's filename "
                        "buffer is 60 bytes. Default is a private directory "
                        "per run: the files in it have fixed names, so two "
                        "harnesses sharing one directory silently measure each "
                        "other's files. Name one only to keep the intermediates")
    p.add_argument("--equal-calls", action="store_true",
                   help="trace our conversion at one call per frame over "
                        "`multiplier x seconds` instead of at its own call "
                        "rate over `seconds`. Same music, same number of play "
                        "calls, but sampled as finely as the original -- "
                        "siddump reads the registers once per frame whatever "
                        "the rate, so a multiplier-5 file loses four calls in "
                        "five and its gate edges with them. Note sequences "
                        "are time-independent so melody, sequence and pitch "
                        "survive; every frame-aligned dimension (wave, adsr, "
                        "pul, filt, cut, bend) does not and is dropped")
    p.add_argument("--vice", action="store_true",
                   help="compute the register dimensions (wave, adsr, pul, "
                        "filt, cut) from VICE per-rasterline traces of BOTH "
                        "sides -- 312 samples a frame against siddump's one, "
                        "so a value written and overwritten inside a frame is "
                        "visible. The sequence dimensions still come from "
                        "siddump. Slower: vsid runs at about 1.3x real time "
                        "and each row needs two traces")
    p.add_argument("--sound", action="store_true",
                   help="also render both sides with sidplayfp and score the "
                        "SOUND: aud (timbre) and loud (level). Cached under "
                        "build/audio/ by content, so a re-run of an unchanged "
                        "conversion re-renders nothing. Not --audio, which is "
                        "SIDM2's onset-jitter measure. Read "
                        "docs/SOUND-CALIBRATION.md before trusting either "
                        "column: its calibration currently reports pass: "
                        "false.")
    p.add_argument("--sound-voices", action="store_true",
                   help="with --sound, also score each voice SOLO: render "
                        "the original's voice i and our paired voice (paired "
                        "by `wave` agreement, not by index) with the other "
                        "two muted in the emulator, and write `aud_voices` "
                        "(3 values, original voice order), "
                        "`aud_voice_pairing` and `aud_voices_seconds`. Up to "
                        "six extra renders a file; not in the routine "
                        "refresh")
    p.add_argument("--vice-reduce", default="overlap",
                   choices=list(vicetrace.AGREEMENT_MODES),
                   help="per-frame agreement rule for --vice. The two sides "
                        "write at different rasterlines within a frame, so "
                        "the reduction is unavoidable; these are measured "
                        "against an inaudible 0-48 rasterline shift, which "
                        "moves `last` by up to 2.64pp and `overlap` by 0.13. "
                        "`any` saturates. Default overlap")
    p.add_argument("--vice-exe", default=vicetrace.VSID,
                   help="path to vsid.exe (VICE), or set H2G_VSID")
    p.add_argument("--skip-gate", action="store_true",
                   help="convert with --skip-gate: take the counter above the "
                        "speed gate into account when deriving the row, "
                        "wherever the corrected row is a whole number "
                        "(whats-next.md 7b)")
    p.add_argument("--ntsc", action="store_true",
                   help="leave $02A6 at 0 when tracing, which is NTSC and is "
                        "what a bare emulated machine looks like. Three corpus "
                        "players branch on that cell and skip frames to "
                        "compensate for a 60Hz machine, so this measures "
                        "behaviour a PAL C64 never has -- it exists to "
                        "reproduce measurements taken before v0.5.110")
    p.add_argument("--calls-per-frame", type=int, metavar="N",
                   help="playroutine calls per frame when tracing our "
                        "conversion. Defaults to the song's gt2reloc -S "
                        "multiplier, which is the rate its tempo values "
                        "were written for; pass 1 to reproduce a "
                        "pre-v0.5.96 run.")
    p.add_argument("--siddump", default=SIDDUMP)
    p.add_argument("--gt2reloc", default=GT2RELOC)
    p.add_argument("--register", action="store_true",
                   help="also run SIDM2's frame-exact register comparison")
    p.add_argument("--audio", action="store_true",
                   help="also run SIDM2's onset-aligned audio comparison")
    args = p.parse_args(argv)
    if args.sound_voices and not args.sound:
        p.error("--sound-voices needs --sound")
    if getattr(args, "ntsc", False):
        globals()["PAL_FLAG"] = None

    if not Path(args.siddump).exists():
        print(f"error: siddump not found: {args.siddump}", file=sys.stderr)
        return 1

    if args.label is None:
        args.label = git_label()
    if args.jobs < 1:
        p.error("--jobs must be at least 1")
    if args.jobs > 1 and args.workdir:
        p.error("--jobs > 1 with --workdir: the files in a scratch directory "
                "have fixed names, so parallel songs sharing one would "
                "measure each other's files")

    workdir, owned = make_workdir(args.workdir)
    try:
        return _run(p, args, workdir)
    finally:
        if owned:
            shutil.rmtree(workdir, ignore_errors=True)


def attack_census_row(sid: Path, workdir: Path, opts: dict, args,
                      multiplier: int = 1) -> "attack_lateness.FileReading":
    """One file's attack-lateness reading, original against ours.

    Six VICE traces (three voices a side) at `args.seconds`. Ours is the
    shipped conversion, packed once per voice with that voice's orderlist
    exchanged with voice 3's; the original is the file with its `00 07 0E`
    voice table patched the same way, trying each table the file has until
    one verifies (`attack_lateness.swap_verified`).
    """
    rec = attack_lateness.FileReading(sid.name, options=dict(opts))
    try:
        sub, our_sub, _pinned = resolve_pair(sid, args.subtune)
        sng, _n = legalise_restarts(convert(str(sid), log=lambda m: None, **opts))
        raw = sid.read_bytes()
        hits = attack_lateness.voice_table_hits(raw)
        if not hits:
            rec.error = "the original has no 00 07 0E voice table to swap"
            return rec
        ours: dict[int, Path] = {}
        for v in (0, 1, 2):
            wd = workdir / f"ours_v{v}"
            wd.mkdir(parents=True, exist_ok=True)
            packed = pack_sid(attack_lateness.swap_sng_voice(sng, v), wd,
                              args.gt2reloc, multiplier, original=sid)
            if packed is None:
                rec.error = f"gt2reloc wrote no .sid for voice {v}"
                return rec
            ours[v] = packed
        orig: dict[int, Path] = {}
        alts: dict[int, list[Path]] = {}
        for v in (0, 1, 2):
            paths = []
            for h in range(len(hits)):
                wd = workdir / f"orig_v{v}_h{h}"
                wd.mkdir(parents=True, exist_ok=True)
                f = wd / "o.sid"
                f.write_bytes(attack_lateness.swap_sid_voice(raw, v, h))
                paths.append(f)
                if v == 2:
                    break
            orig[v] = paths[0]
            alts[v] = paths[1:]
        exe = getattr(args, "vice_exe", None) or vicetrace.VSID
        jobs = 3        # one vsid per voice of a side
        rec.orig = attack_lateness.read_side(
            orig, args.seconds, sub, workdir, exe, alts, jobs=jobs)
        rec.ours = attack_lateness.read_side(
            ours, args.seconds, our_sub, workdir, exe, jobs=jobs)
    except Exception as exc:                    # noqa: BLE001 -- a result
        rec.error = f"{type(exc).__name__}: {exc}"
    return rec


def _run(p, args, workdir: Path) -> int:
    if args.pair:
        a, b = (Path(x) for x in args.pair)
        sub = resolve_subtune(a, args.subtune)
        row = {"file": f"{a.name} vs {b.name}", "status": "measured",
               "subtune": sub, "seconds": args.seconds,
               "version": __version__, "label": args.label}
        da = run_siddump(a, args.seconds, sub, args.siddump)
        db = run_siddump(b, args.seconds, sub, args.siddump)
        row.update(compare(da, db))
        nframes = args.seconds * 50
        row.update(wave_compare(da, db, nframes=nframes))
        row.update(adsr_compare(da, db, nframes))
        row.update(pulse_compare(da, db, nframes))
        row.update(filter_compare(da.filter, db.filter, nframes))
        row.update(volume_compare(da.filter, db.filter, nframes))
        row.update(ctrl_bits_compare(da, db, nframes))
        row.update(filter_ctrl_compare(da.filter, db.filter, nframes))
        row.update(passband_note_relative(da, db, nframes))
        if args.register:
            row["register"] = sidm2_register(a, b, args.seconds)
        if args.audio:
            row["audio"] = sidm2_audio(a, b, args.seconds)
        # No conversion happened, so there is no converter output to hash: an
        # A/B of --pair runs can say what moved but not whether the change
        # reached the .sng.
        row["dimensions"] = dimensions_present(row)
        rows = [row]
    else:
        if not args.target:
            p.error("give a .sid, a directory, or --pair")
        if not Path(args.gt2reloc).exists():
            print(f"error: gt2reloc not found: {args.gt2reloc}", file=sys.stderr)
            return 1
        presets_named = args.presets is not None
        presets_path = Path(args.presets) if presets_named else (
            Path(__file__).resolve().parent.parent / "presets.json")
        try:
            doc = json.loads(presets_path.read_text(encoding="utf-8"))
        except OSError:
            if presets_named:
                print(f"error: --presets not found: {presets_path}",
                      file=sys.stderr)
                return 1
            doc = {}
        target = Path(args.target)
        sids = sorted(target.rglob("*.sid"), key=lambda q: q.name.lower()) \
            if target.is_dir() else [target]
        if args.ticks:
            # No conversion, no packing, no presets: this reads the original.
            for sid in sids:
                print(ticks_report(sid, args))
            return 0
        if args.pace:
            for sid in sids:
                opts = _preset_opts(doc, sid.name)
                # The same forcing the row and diagnose paths apply: without
                # it `--pace --regrid` times the unforced shipped preset.
                if args.slides:
                    opts["slides"] = True
                if args.effects:
                    opts["effects"] = True
                if args.fold_transpose:
                    opts["fold_transpose"] = True
                if args.regrid:
                    opts["regrid"] = True
                mult = _preset_multiplier(doc, sid.name)
                if getattr(args, "skip_gate", False):
                    opts["skip_gate"] = True
                    # The tempo and the -S factor have to agree: correcting the
                    # row can change the multiplier (Tarzan 2 -> 1), and
                    # presets.json was generated without the option.
                    mult = _skip_gate_multiplier(sid) or mult
                print(pace_report(sid, workdir, opts, args, mult))
            print(preset_opts_miss_report(), file=sys.stderr)
            return 0
        if args.diagnose:
            # Deliberately not a row: the output is an argument about one
            # file, and folding it into the report would put a paragraph in a
            # table cell. --baseline, -o and --json are all about the corpus
            # sweep and do not apply.
            for sid in sids:
                opts = _preset_opts(doc, sid.name)
                if args.slides:
                    opts["slides"] = True
                if args.effects:
                    opts["effects"] = True
                if args.fold_transpose:
                    opts["fold_transpose"] = True
                if args.regrid:
                    opts["regrid"] = True
                print(diagnose(sid, workdir, opts, args,
                               _preset_multiplier(doc, sid.name)))
            print(preset_opts_miss_report(), file=sys.stderr)
            return 0

        if args.all_subtunes:
            return _run_all_subtunes(sids, doc, args, workdir)
        if args.naming_census:
            # Two arms per file, so this cannot ride on the ordinary row
            # sweep the other censuses read: arm A is the shipped preset and
            # arm B is the same preset plus whatever forcing flags were given.
            forced = [k for k in ("regrid", "slides", "effects",
                                  "fold_transpose", "skip_gate")
                      if getattr(args, k, False)]
            if not forced:
                print("--naming-census needs a forcing flag (--regrid, "
                      "--slides, ...); without one both arms are the same "
                      "conversion and every delta is zero", file=sys.stderr)
                return 2
            recs = []
            for sid in sids:
                base = _preset_opts(doc, sid.name)
                forced_opts = dict(base)
                for k in forced:
                    forced_opts[k] = True
                rec = {"file": sid.name}
                try:
                    mult = _preset_multiplier(doc, sid.name)
                    sub, our_sub, _pinned = resolve_pair(sid, args.subtune)
                    cal, _ft = table_calibration(sid, base)
                    local = workdir / "o.sid"
                    shutil.copyfile(sid, local)
                    orig = run_siddump(local, args.seconds, sub,
                                       args.siddump, cal)
                    arms = []
                    for o in (base, forced_opts):
                        blob, _n = legalise_restarts(
                            convert(str(sid), log=lambda m: None, **o))
                        packed = pack_sid(blob, workdir, args.gt2reloc, mult,
                                          original=sid)
                        if packed is None:
                            raise RuntimeError("gt2reloc wrote no .sid")
                        arms.append(run_siddump(packed, args.seconds, our_sub,
                                                args.siddump, 0, calls=mult))
                    rec.update(naming_split(orig, arms[0], arms[1]))
                except Exception as exc:            # noqa: BLE001
                    rec["error"] = f"{type(exc).__name__}: {exc}"
                recs.append(rec)
            Path(args.naming_census).write_text(
                naming_census_report(recs), encoding="utf-8")
            print(f"wrote {args.naming_census} "
                  f"(forced: {', '.join(forced)})", file=sys.stderr)
            print(preset_opts_miss_report(), file=sys.stderr)
            return 0
        if args.attack_census:
            try:
                forced = json.loads(args.attack_opts)
            except ValueError as exc:
                print(f"--attack-opts is not JSON: {exc}", file=sys.stderr)
                return 2
            recs = []
            for sid in sids:
                opts = _preset_opts(doc, sid.name)
                opts.update(forced)
                scratch = workdir / ("attack_" + sid.stem)
                scratch.mkdir(parents=True, exist_ok=True)
                rec = attack_census_row(
                    sid, scratch, opts, args, _preset_multiplier(doc, sid.name))
                recs.append(rec)
                print(f"{sid.name}: "
                      + (rec.error or f"delta {rec.delta}"), file=sys.stderr)
            Path(args.attack_census).write_text(
                attack_lateness.report(recs, args.seconds, forced or None),
                encoding="utf-8")
            print(f"wrote {args.attack_census}", file=sys.stderr)
            print(preset_opts_miss_report(), file=sys.stderr)
            return 0
        rows = []
        jobs_in = []
        # A corpus sweep also measures each extra listening page, after the
        # files, as its own row; a single-file target measures just that file.
        work = [(sid, None) for sid in sids] + (
            _extra_jobs(sids) if target.is_dir() else [])
        for sid, page in work:
            opts = _preset_opts(doc, sid.name)
            if args.slides:
                opts["slides"] = True
            if args.effects:
                opts["effects"] = True
            if args.fold_transpose:
                opts["fold_transpose"] = True
            if args.regrid:
                opts["regrid"] = True
            if getattr(args, "skip_gate", False):
                opts["skip_gate"] = True
            # Applied to the packing step, not to the trace: gt2reloc's -S
            # changes the packed bytes so the tune plays at its real rate,
            # but siddump calls the play routine seconds x 50 times whatever
            # the PSID speed field says, so a file needing -S2 still traces
            # at half its real row rate here and its scores understate.
            mult = _preset_multiplier(doc, sid.name)
            if opts.get("skip_gate"):
                # The tempo was written for a different -S factor, and packing
                # at the preset's would play the file at the wrong speed --
                # which is exactly what made --skip-gate look like a
                # regression in v0.5.119.
                mult = _skip_gate_multiplier(sid) or mult
            if args.jobs > 1:
                jobs_in.append((sid, opts, mult, page))
                continue
            row = _timed_measure(sid, workdir, opts, args, mult, page)
            rows.append(row)
            _print_progress(sid, row)
        if jobs_in:
            rows = _measure_parallel(jobs_in, args)

    print(preset_opts_miss_report(), file=sys.stderr)
    text = report(rows, args)
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(text)
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    if args.census:
        Path(args.census).write_text(census_report(rows), encoding="utf-8")
        print(f"wrote {args.census}", file=sys.stderr)
    if getattr(args, "hold_census", None):
        Path(args.hold_census).write_text(hold_census_report(rows),
                                          encoding="utf-8")
        print(f"wrote {args.hold_census}", file=sys.stderr)
    if getattr(args, "gate_census", None):
        Path(args.gate_census).write_text(gate_census_report(rows),
                                          encoding="utf-8")
        print(f"wrote {args.gate_census}", file=sys.stderr)
    if getattr(args, "depth_census", None):
        Path(args.depth_census).write_text(depth_census_report(rows),
                                           encoding="utf-8")
        print(f"wrote {args.depth_census}", file=sys.stderr)
    if getattr(args, "vib_census", None):
        Path(args.vib_census).write_text(vib_census_report(rows),
                                         encoding="utf-8")
        print(f"wrote {args.vib_census}", file=sys.stderr)

    if args.baseline:
        try:
            base = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        except OSError as exc:
            print(f"error: cannot read baseline: {exc}", file=sys.stderr)
            return 2
        if isinstance(base, dict):        # tolerate a wrapped form
            base = base.get("rows", [])
        ab, code = compare_runs(base, rows)
        if args.ab_output:
            Path(args.ab_output).write_text(ab, encoding="utf-8")
            print(f"wrote {args.ab_output}", file=sys.stderr)
        else:
            print(ab)
        return code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

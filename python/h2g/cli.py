from __future__ import annotations

import argparse
import os
import sys

from . import __version__
from .convert import UnsupportedSidError, convert
from .goatwriter import DEFAULT_FORMAT, FORMATS, GT_MIN_TEMPO
from .patterns import GT_DEFAULT_ROWS, GT_MAX_ROWS, ConversionAbort
from .sidfile import SidFormatError


def _default_output(sid_path: str) -> str:
    base, _ = os.path.splitext(sid_path)
    return base + ".sng"


def _instrument_numbers(text: str) -> tuple:
    """`--gate-off-firstwave`'s value: comma-separated GT instrument numbers."""
    try:
        nums = tuple(int(t) for t in text.split(",") if t.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r}: expected instrument numbers such as 2,4")
    if not nums or any(not 1 <= n <= 0x3F for n in nums):
        raise argparse.ArgumentTypeError(
            f"{text!r}: instrument numbers are 1..63")
    return nums


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="h2g",
        description="Convert a Rob Hubbard .SID file to Goattracker (.sng) format.",
    )
    parser.add_argument("--version", action="version", version=f"h2g {__version__}")
    parser.add_argument("sid_file", help="input .sid file")
    parser.add_argument("-o", "--output", help="output .sng file (default: <input>.sng)")
    parser.add_argument("-q", "--quiet", action="store_true", help="suppress progress log")
    parser.add_argument(
        "--max-rows", type=int, default=GT_DEFAULT_ROWS, metavar="N",
        help=f"pattern-slicing length, 1..{GT_MAX_ROWS} (default: {GT_DEFAULT_ROWS}, "
             f"matching the original tool; {GT_MAX_ROWS} is Goattracker's real limit "
             "since v2.32 and fits some tunes that otherwise exceed its capacity)")
    parser.add_argument(
        "--terminate-patterns", action="store_true",
        help="append an explicit ENDPATT row to every pattern slice, as "
             "Goattracker's own saver does. Off by default because it changes "
             "the output bytes; without it, sliced patterns rely on the "
             "loader pre-filling rows with ENDPATT")
    parser.add_argument(
        "--format", choices=FORMATS, default=DEFAULT_FORMAT,
        help="output .sng format (default: %(default)s). gts2 is what the "
             "original tool wrote; gts5 is the modern 4-table format and avoids "
             "a buffer overrun in Goattracker's legacy gts2 importer, so prefer "
             "it for files you will actually open in Goattracker")
    parser.add_argument(
        "--tempo", metavar="N|auto", default=None,
        help="write a startup tempo (calls per pattern row, 2..127) as a "
             "CMD_SETTEMPO on each subtune's first pattern row. 'auto' "
             "derives it per subtune from the player's own speed gate -- "
             "the counter that makes a duration unit last reload+1 frames "
             "-- and falls back to 3 where no gate is found. Omitted by "
             "default, which leaves Goattracker's startup default of 6 "
             "calls/row -- too slow, since this converter emits one row per "
             "player tick. Tunes ticking every 1-2 frames also need the "
             "packed player's call rate raised: convert logs the gt2reloc "
             "-S value, and presets.json records it per song")
    parser.add_argument(
        "--dedup-patterns", action="store_true",
        help="share one pattern between byte-identical slices. Hubbard tunes repeat heavily, so this typically removes 10-20%% of patterns and brings some tunes under Goattracker's 208-pattern limit. Off by default because it changes the output bytes. Does not shorten orderlists")
    parser.add_argument(
        "--prune-patterns", action="store_true",
        help="drop patterns that no track's orderlist references. The pattern "
             "table is sized from the gap between the SID's LO/HI address "
             "tables, so it routinely holds entries the song never plays "
             "(Dragon's Lair II: 131 of 202). Unlike the other options this "
             "cannot change playback -- an unreferenced pattern is "
             "unreachable -- but it renumbers the rest, so it is off by "
             "default. Can bring a tune under the 208-pattern limit")
    parser.add_argument(
        "--pack-repeats", action="store_true",
        help="collapse runs of one repeated pattern into Goattracker REPEAT "
             "commands ($D0-$DF, 'play the next pattern n+1 times'). A run of "
             "L costs ceil(L/16)*2 bytes instead of L. This is the only option "
             "that shortens an orderlist rather than the pattern data, so it "
             "is the only one that can bring a tune under the 254-byte "
             "orderlist limit. Off by default: it changes the output bytes")
    parser.add_argument(
        "--legal-restart", action="store_true",
        help="rewrite the out-of-range restart position that stands in for "
             "Hubbard's 'tune ended' marker. Goattracker's player treats it as "
             "a stop, but its exporter (greloc.c:244) refuses the song, so "
             "gt2reloc silently writes no .sid -- and reports nothing when it "
             "does. With this the tune loops from the top instead of ending, "
             "which loses the composer's intent but is what makes a packed "
             ".sid possible at all. Off by default: it changes the output bytes")
    parser.add_argument(
        "--regrid", action="store_true",
        help="spend the fractional part of a row the tempo cannot express. "
             "Auf Wiedersehen Monty's row is 384/127 = 3.0236 frames and is "
             "emitted at 3, so it runs 0.78%% fast -- inaudible as a rate, but "
             "the error INTEGRATES: 15 frames by 38 seconds, which is where a "
             "listener heard voice 2 enter early after a 12-second rest. 3 is "
             "the best tempo available (it is the nearest ratio at every "
             "denominator up to 10; exact wants -S127), so the repair is to "
             "give one row in 42 an extra call and take it back on the next. "
             "Corpus: reaches 18 files, drift improves on 14 and five reach "
             "exactly 0.00 -- but melody collapses on two, so it is per song "
             "and never a default. Off by default: it changes the output bytes")
    parser.add_argument(
        "--regrid-full-debt", action="store_true",
        help="with --regrid, budget the whole debt: count every play of a "
             "pattern behind a packed orderlist repeat, and charge only the "
             "compensating rows that can actually be placed, so a row a full "
             "command column declines carries its debt forward. Star Paws "
             "(-S2) under-delivered 23 of 147 calls a pass without it. Per "
             "song: it moves ten -S1 files that ship --regrid. Off by default")
    parser.add_argument(
        "--regrid-per-play", action="store_true",
        help="with --regrid, debit each compensating row at the play that "
             "delivers it, over every play (implies --regrid-full-debt's "
             "walk), so the running ledger never goes late at a play "
             "boundary. Greedy: Star Paws is paid 135 of 147 calls a pass "
             "against 147 under --regrid-full-debt. Per song. Off by default")
    parser.add_argument(
        "--regrid-prepay", type=int, default=0, metavar="CALLS",
        help="with --regrid, let the per-play ledger run up to CALLS play "
             "calls ahead of the debt (implies --regrid-per-play's walk), so "
             "debt a run of plays with no free command pair cannot pay is "
             "partly paid in the patterns before it. The pass as a whole "
             "never over-delivers. 0 = never ahead. Per song")
    parser.add_argument(
        "--regrid-park-shift", type=int, default=0, metavar="ROWS",
        help="with --regrid-park, rotate the rows its pairs take by ROWS, "
             "which moves the phase the lengthened rows land at against the "
             "music. Measured per song. 0 = the evenly spread rows")
    parser.add_argument(
        "--regrid-park", action="store_true",
        help="with --regrid, pay the whole calls of the debt through a voice "
             "that loops one pattern forever (compensating pairs in a clone "
             "of that pattern), leaving voice 0 only the remainder. Star "
             "Paws' voice 1 does; a song with no such voice is unchanged. "
             "Per song. Off by default")
    parser.add_argument(
        "--first-rows", action="store_true",
        help="give the first rows the lengths the original's outer gate gives "
             "them before its first underflow (a JMP-form gate whose cell "
             "starts mid-cycle: Star_Paws' 3-frame third row, Knucklebusters "
             "subtune 0's 5-frame first row), in a clone of the first "
             "pattern. Per song. Off by default")
    parser.add_argument(
        "--regrid-phase", action="store_true",
        help="with --regrid, put the compensating rows on the rows the "
             "original's free-running gate lengthens (cloned patterns, one "
             "per distinct phase) instead of spreading them evenly. Only a "
             "player whose two gate counters and staged play entry can be "
             "read from the file (goatwriter.step_durations; verified "
             "against a trace on IK_plus and Star_Paws); anything else is "
             "unchanged. With --regrid-park, the rows go into the looping "
             "voice's orderlist and are exact on every pass. "
             "Per song. Off by default")
    parser.add_argument(
        "--regrid-phase-passes", action="store_true",
        help="with --regrid-phase, write voice 0's loop out once a pass of "
             "the original's free-running schedule, so a later pass takes its "
             "long rows where the original does. Per song. Off by default")
    parser.add_argument(
        "--regrid-passes-first", action="store_true",
        help="with --regrid-phase-passes, write the passes before "
             "--vibrato-phase, so each pass's notes start in the phase of "
             "the original's free-running vibrato counter and not the first "
             "pass's. Per song. Off by default")
    parser.add_argument(
        "--pass-fill", action="store_true",
        help="fill each looping orderlist with as much of its next pass as "
             "it holds, so that stretch takes its long rows and its pitch and "
             "vibrato phases where the original's free-running counters do. "
             "For a loop too long for --regrid-phase-passes. Per song. Off by "
             "default")
    parser.add_argument(
        "--regrid-floored", action="store_true",
        help="with --regrid, also pay an exact row (p/q frames) that the "
             "file's multiplier does not carry and the tempo floored to whole "
             "calls (Knucklebusters subtune 2: 17/8 frames = 6.375 calls at "
             "-S3, emitted as 6). Per song. Off by default")
    parser.add_argument(
        "--regrid-unshare-rest", action="store_true",
        help="with --regrid, give voice 0 its own copy of each rest-only "
             "pattern it shares with another voice, so the fractional "
             "row's debt can be paid during a long voice-0 rest. Per song. "
             "Off by default")
    parser.add_argument(
        "--master-volume", action="store_true",
        help="write one CMD_SETMASTERVOL (D0v) per subtune for an original "
             "whose player holds $D418's volume below $F, on row 0 of a "
             "voice >= 1 entry pattern. A song whose player sets $F or has "
             "no such shape is unchanged. Per song. Off by default")
    parser.add_argument(
        "--pre-note-wave", action="store_true",
        help="write CMD_SETWAVE with the control byte (gate clear) of the "
             "instrument each voice of subtune 0 starts on, on the first "
             "free row before its first note: the original's player writes "
             "the held instrument's waveform every frame, rests included. "
             "A voice whose first row is a note is unchanged. Per song. Off "
             "by default")
    parser.add_argument(
        "--rest-wave-restart", action="store_true",
        help="restart the tabled waveform alternation's toggle on a rest "
             "(CMD_SETWAVEPTR on the KEYOFF row of a record whose effect "
             "bit $02 selects it): the original zeroes the toggle's call "
             "counter in the fetch a rest shares with a note. A file "
             "without that alternation is unchanged. Per song. Off by "
             "default")
    parser.add_argument(
        "--rest-bounds-reseed", action="store_true",
        help="reseed the per-record-bounds player's pulse sweep on a rest "
             "(CMD_SETPULSEPTR on the KEYOFF row of a sweeping record): the "
             "original's rest falls into the same note tail whose "
             "LDA note / BMI gate reloads the record's width, AD/SR and "
             "direction. A file without that engine is unchanged. Per song. "
             "Off by default")
    parser.add_argument(
        "--release-row", action="store_true",
        help="give a gate lead longer than one row: a KEYOFF on the rest row "
             "before each note plus a short gatetimer (one row and that "
             "gatetimer), for a lead (--hard-restart-frames x multiplier "
             "calls) between one row and two, which no gatetimer reaches "
             "alone. Per song. Off by default")
    parser.add_argument(
        "--pre-note-hr", action="store_true",
        help="write the player's pre-note hard restart: its constant AD/SR "
             "pair, 2 frames before each note of seven frames or more "
             "(CMD_SETWAVEPTR on the rest row before the note, pointing at "
             "a wavetable program that waits and writes the pair). Reaches "
             "the six interleaved-classic files; a note whose wavetable "
             "program is still running on its last row is left alone. Per "
             "song. Off by default")
    parser.add_argument(
        "--drum-pre-onset", action="store_true",
        help="write each per-frame (effect bit $01) drum record of a player "
             "that cuts a note's envelope to $0000 at release 0 and restore "
             "the release with a `$F6` wavetable row on the program's "
             "repeated gate-on row, so the record's own release no longer "
             "arrives on the note-init call, a call before the attack. "
             "Needs --cut-release and --effects; a program with no repeated "
             "gate-on row is left alone. Per song. Off by default")
    parser.add_argument(
        "--slide-command", action="store_true",
        help="write a wave program's slide frame at -S1 as the player's "
             "own 16-bit step: the slide's wavetable entry leaves the "
             "frequency alone and the pattern row the frame falls in "
             "carries a portamento whose speed is the opcode's operand. "
             "Per note, on the free row most of its plays put the frame "
             "in from tick 1, where that is the smaller pitch error over "
             "all of them. Needs --wave-program. Per song. Off by default")
    parser.add_argument(
        "--master-fade", action="store_true",
        help="reproduce a $D418 volume the player derives from a voice's "
             "orderlist position (Sanxion's fade to silence): one pattern "
             "copy with its own D0v per fading position. A song without "
             "that shape is unchanged. Per song. Off by default")
    parser.add_argument(
        "--master-fade-fetch-row", action="store_true",
        help="put each of --master-fade's D0v on the row where the player "
             "writes it, the first row fetch on any voice after the position "
             "steps, instead of row 0 of the next pattern. A song whose "
             "volume is not written from its row fetch is unchanged. Needs "
             "--master-fade. Per song. Off by default")
    parser.add_argument(
        "--park-wave", action="store_true",
        help="write waveform $00 on the silent park of a song whose player "
             "zeroes $D404 on every voice when it stops (Kings of the "
             "Beach ingame's stop state), so the voices do not ring out "
             "their release against the original's silence. Needs "
             "--legal-restart and --silent-park. A song without that "
             "player is unchanged. Per song. Off by default")
    parser.add_argument(
        "--keep-hard-restart", action="store_true",
        help="keep Goattracker's hard restart on every instrument even "
             "under --no-hard-restart, so the envelope's rate period is "
             "lowered before each note as the original's $0000 write does. "
             "Per song. Off by default")
    parser.add_argument(
        "--drum-sustain-gate-off", action="store_true",
        help="give a drum-flagged record whose envelope sustains the drum "
             "shape anyway (gate-off after the tick, pitch fall), as the "
             "player's drum block does whatever the sustain. Per song. Off "
             "by default")
    parser.add_argument(
        "--drum-long", action="store_true",
        help="carry the bit-$01 drum's high-byte fall on the drum notes longer "
             "than their record's median, which the record's one wavetable "
             "program cannot (Monty_on_the_Run's G-5). -S2 and above. Per "
             "song. Off by default")
    parser.add_argument(
        "--drum-long-outlast", action="store_true",
        help="carry the bit-$01 drum's high-byte fall on every drum note that "
             "lasts past the record's own sweep, which is sized on the "
             "record's median note (Thing_on_a_Spring's six-row drums). Per "
             "song. Off by default")
    parser.add_argument(
        "--drum-fall-loop", action="store_true",
        help="carry the bit-$01 drum's high-byte fall on a note that falls "
             "for longer than the record's own program holds, as a two-entry "
             "loop stopped on the row the original's fall ends on "
             "(Formula_1_Simulator's E-6: 115 frames against 8). -S2 and "
             "above. Per song. Off by default")
    parser.add_argument(
        "--drum-held", action="store_true",
        help="give the bit-$01 drum notes whose first unit holds the outer "
             "gate's withheld call the extra noise frame the original holds "
             "there: a CMD_SETWAVEPTR on the note's row into a longer-noise "
             "copy of the record's program, the pattern copied per spelling "
             "(speed gates 2 and 3: Spellbound, Warhawk, Proteus, "
             "Bump_Set_Spike, International_Karate). Per song. Off by default")
    parser.add_argument(
        "--drum-split-tick", action="store_true",
        help="write the second and later noise frames of a ticked "
             "nibble-arpeggio record gate-off, as the player's drum block "
             "does, and keep the first frame gated so the SID's ADSR delay "
             "still lets the attack start (-S2 and above; no wavetable entry "
             "added; Bump_Set_Spike's $090A records). Per song. Off by "
             "default")
    parser.add_argument(
        "--wobble-copy-depth", action="store_true",
        help="size a $68 waveform-state copy's vibrato depth on its own pitch "
             "instead of the pattern-wide majority, and clone the note-free "
             "pattern after it per carried index (Monty_on_the_Run's B-5). "
             "Per song. Off by default")
    parser.add_argument(
        "--phase-split-over-passes", action="store_true",
        help="run bit $10's per-note phase clones on a file where the "
             "entry-instrument split or the free-note respell has work and "
             "would otherwise make the split stand down; the entry split "
             "then does not run, the free-note respell runs on the clones. "
             "Moves 7 corpus files (I_Ball, Shockway_Rider, ...). Per song. "
             "Off by default")
    parser.add_argument(
        "--drum-alt-fall", action="store_true",
        help="carry the bit-$01 drum's high-byte fall inside the bit-$02 "
             "alternation program of a record that sets both (Lightforce "
             "records 2 and 16): -$0100 a frame for (rows - 2) units from "
             "the first ungated frame, the waveform alternation going on "
             "beside it. -S2 and above, drum blocks spelled `DEC shadow,X` "
             "only, and only where the wavetable has room to spare "
             "(Lightforce, Deep_Strike). Per song. Off by default")
    parser.add_argument(
        "--ilv-start-cutoff", action="store_true",
        help="interleaved players: a filter record whose every note starts "
             "on a $87 nn mm takes that start cutoff per note as a "
             "CMD_SETFILTERCUTOFF on the note's row (Sun_Never_Shines' "
             "voice-0 record), and the file's other filtered records keep "
             "the full ping-pong sweep. Per song. Off by default")
    parser.add_argument(
        "--rest-park-twin", action="store_true",
        help="with --rest-wave-silence: a rest on one instrument whose "
             "wavetable program LOOPS points at a silent stepping copy of "
             "the loop instead of the stop program, so the pitch loop the "
             "original keeps stepping through a rest keeps stepping "
             "(I_Ball's instrument 3). Per song. Off by default")
    parser.add_argument(
        "--filter-strike-lag", action="store_true",
        help="classic filter: write a record's resonance/routing byte a "
             "frame after the strike, as the player does (its store sits in "
             "the effects section a fetch frame skips). Saboteur_II: all 400 "
             "routing edges. Per song. Off by default")
    parser.add_argument(
        "--row-schedule", action="store_true",
        help="write each row at the length the player's own counters give "
             "it (3, 3, 2 frames for 8/3), with the gate-off on a note's "
             "last row; needs --skip-gate and gts5")
    parser.add_argument(
        "--row-schedule-gap", action="store_true",
        help="keep the gate off for exactly a note's last row, 3 or 2 frames "
             "as the player does, by the gatetimer of the record that row "
             "names instead of a KEYOFF; needs --row-schedule. Per song. Off "
             "by default")
    parser.add_argument(
        "--gate-held-effects", action="store_true",
        help="hold a drum's fall and an octave arpeggio still on the frames "
             "the player's outer gate skips, and end the fall before each "
             "note's last row; -S2 and above, needs --format gts5. Per song. "
             "Off by default")
    parser.add_argument(
        "--pitch-seq-laps", action="store_true",
        help="write a looping orderlist out for as many laps as status bit "
             "4's three-step cell takes to come round, on a file with no "
             "legato tie to phase. Needs --format gts5. Per song. Off by "
             "default")
    parser.add_argument(
        "--set-step-exact", action="store_true",
        help="two absolute pitches in a row of a wave program under half a "
             "semitone apart stand on the player's own frequencies, a slide "
             "of a record played at one note on its own from its first call, "
             "and a note that starts on its frame's last call opens a call "
             "short, on -S2 and above; at -S1 the step between the two "
             "pitches alone is the player's. Needs --format gts5. Per song. "
             "Off by default")
    parser.add_argument(
        "--drum-note-fall", action="store_true",
        help="a drum record that alternates its waveform falls $0100 a frame "
             "from each note's second row to its last, on -S3 and above, "
             "where the player's drum block runs every frame. Needs --format "
             "gts5. Per song. Off by default")
    parser.add_argument(
        "--tie-vibrato-delay", action="store_true",
        help="a tied note on a vibrating record names a clone whose vibrato "
             "delay is what the player's own gate has left at the tie, "
             "instead of the record's whole delay counted from the row after "
             "it. Needs --format gts5. Per song. Off by default")
    parser.add_argument(
        "--filter-priority", action="store_true",
        help="classic filter: a higher voice's filtered note under a lower "
             "voice's live filtered record gets a filter-less clone of its "
             "instrument (the player's voice loop descends, so voice 0's "
             "cutoff write stays). Lightforce. Per song. Off by default")
    parser.add_argument(
        "--pulse-phase-passes", action="store_true",
        help="--pulse-phase for every pass of the loop, not the first alone: "
             "the orderlist is written out as many laps as the sweep's "
             "phases take to come round (5_Title_Tunes: 3). Triangle engine "
             "only. Per song. Off by default")
    parser.add_argument(
        "--pulse-phase-thin", action="store_true",
        help="--pulse-phase where the table cannot hold every planned phase: "
             "each record keeps the few phases that serve its notes best "
             "(weighted k-median) and every other note enters at the nearest "
             "kept one, where the full plan would drop a record to a static "
             "width. Needs --pulse-phase. Per song. Off by default")
    parser.add_argument(
        "--pulse-phase-spare-laps", action="store_true",
        help="--pulse-phase with the second pass of the loop written out on "
             "the finished song, in the pattern slots nothing else took: the "
             "first pass is the one without it. Triangle engine only. Needs "
             "--pulse-phase. Per song. Off by default")
    parser.add_argument(
        "--pulse-phase-lap-recut", action="store_true",
        help="--pulse-phase with every pass of the loop that fits written "
             "out in full and neighbouring patterns joined until the pattern "
             "table holds them; a voice that does not fit is left to "
             "--pulse-phase-spare-laps. Triangle engine only. Needs "
             "--pulse-phase. Per song. Off by default")
    parser.add_argument(
        "--pulse-carry", action="store_true",
        help="--pulse-phase laid as sweeps that run on across a record's "
             "notes: one loop of the pulse table a sweep, pulse pointer 0 on "
             "its records, and a command only on a note the running loop "
             "does not serve, where an entry a phase does not fit the table. "
             "Triangle engine only. Needs --pulse-phase. Per song. Off by "
             "default")
    parser.add_argument(
        "--pulse-carry-stair", action="store_true",
        help="--pulse-phase laid as the sweeps' own staircases, run on across "
             "notes and over the loop, the orderlist written out for the whole "
             "period (5_Title_Tunes: 11 laps). Triangle engine only, one call "
             "a tick. Needs --pulse-phase. Per song. Off by default")
    parser.add_argument(
        "--pulse-dwell", action="store_true",
        help="--pulse-phase laid as sweeps that stand still where the "
             "player does: a loop a direction that steps when the player "
             "steps (every tick, or every few), and a "
             "command where the sweep turns. Costs patterns, not table rows: "
             "three minutes are said step by step, the rest of ten as near as "
             "the patterns left over come; "
             "a song that does not fit is laid as without it. Triangle "
             "engine only. Needs --pulse-phase. Per song. Off by default")
    parser.add_argument(
        "--pulse-dwell-long", action="store_true",
        help="--pulse-dwell planned past one lap of the orderlist, as far "
             "towards ten minutes as the patterns go, for a width that runs "
             "free across the loop. Reaches only a player of several ticks a "
             "row or a step every few ticks. Needs --pulse-dwell. Per song. "
             "Off by default")
    parser.add_argument(
        "--pulse-dwell-cover", action="store_true",
        help="--pulse-dwell for a player of several ticks a row, or a step "
             "every few, whose sweeps do not fit the pulse table: planned "
             "from the fewest rows that say every width, with a command on "
             "as many pattern rows as that takes and a copy of the "
             "instrument for a note whose command column is taken. Laid as "
             "without it where that does not fit either. Needs "
             "--pulse-dwell. Per song. Off by default")
    parser.add_argument(
        "--drum-two-row", action="store_true",
        help="the bit-$01 drum notes of two rows whose end is not cut "
             "(status bit 5) hold their noise, gate shut, to the next "
             "fetch, as the drum block leaves them. Per song. Off by "
             "default (International_Karate)")
    parser.add_argument(
        "--pulse-dwell-tail", action="store_true",
        help="--pulse-dwell for a player of several ticks a row, or a step "
             "every few: from where the plan ends up to ten minutes, each "
             "stretch played by the stored pattern of the same rows whose "
             "pulse width stands nearest the original's, in place of the "
             "first pass over again. Costs orderlist entries alone. Needs "
             "--pulse-dwell. Per song. Off by default")
    parser.add_argument(
        "--pulse-dwell-tail-band", action="store_true",
        help="hold --pulse-dwell-tail to the pulse widths the original has "
             "in the ten minutes it plays, not in the longer walk it is "
             "planned from. Needs --pulse-dwell-tail. Per song. Off by "
             "default")
    parser.add_argument(
        "--prev-class-after-dwell", action="store_true",
        help="decide --prev-class-firstwave on the plays --pulse-dwell has "
             "written, where each has a pattern row of its own, not on the "
             "patterns before them. Needs both. Per song. Off by default")
    parser.add_argument(
        "--pulse-lo-phase", action="store_true",
        help="--pulse-phase for the plain accumulate pulse engine "
             "(`lo = (lo + rate) & $FF` kept in the instrument record, never "
             "reseeded): each note opens on the width the last one left plus "
             "the ticks since, for the records whose step the player reads "
             "exactly (vibrato byte zero). Needs --pulse-phase. Per song. "
             "Off by default")
    parser.add_argument(
        "--pulse-lo-run", action="store_true",
        help="the accumulate pulse engine's sweeps, folded or not, as loops "
             "that run on across the notes, with a command only behind "
             "another program's note or where the loop has drifted; for up "
             "to ten minutes of the orderlists. In --pulse-lo-phase's place "
             "where the player can be read. Per song. Off by default")
    parser.add_argument(
        "--tie-landing", action="store_true",
        help="a tie that lands on another record's envelope and was left a "
             "tie by --tie-restart, written as a note on a legato clone at "
             "the orderlist plays where it does. Per song. Off by default")
    parser.add_argument(
        "--drum-alt-sweep", action="store_true",
        help="--drum-alt-fall with no wavetable headroom held back, for a "
             "record whose short per-record budget declined it "
             "(W_A_R_Preview's $0A09). Declined where the plain wavetable "
             "leaves under 32 rows (W_A_R). -S2 and above. Per song. Off by "
             "default")
    parser.add_argument(
        "--arp-gate-lattice", action="store_true",
        help="count the nibble arpeggio's halves, the noise tick and a rise's "
             "first step in the player's own passing calls, behind an entered "
             "outer gate whose step is not a whole number of our calls. -S2 "
             "and above. Per song. Off by default")
    parser.add_argument(
        "--release-held-stored-wave", action="store_true",
        help="lift Commando's by-name hold on the $68 stored-waveform pitch, "
             "so those notes read the cells as the other players' do "
             "instead of the clamp's G#7. Per song; off by default so "
             "Commando.sng stays the byte-exact fixture")
    parser.add_argument(
        "--stored-wave-steps", action="store_true",
        help="a $68 stored-waveform note's relative wavetable steps (the "
             "nibble arpeggio's second pitch) read the table at the byte's "
             "own index, as the player does, not at the stand-in note the "
             "row carries: the row plays a copy of its wave program with "
             "those steps absolute. Per song; off by default")
    parser.add_argument(
        "--past-table-vibrato", action="store_true",
        help="the vibrato of a note past the frequency table takes its step "
             "from the bytes that follow the table (Crazy_Comets' $7F: "
             "$37FF, all above the note): play it from the wavetable. "
             "Per song; off by default")
    parser.add_argument(
        "--force-park", action="store_true",
        help="park every voice on the silent pattern even where the restart "
             "is ALREADY LEGAL. --silent-park only acts on a tune whose data "
             "SAYS it ended (Hubbard's $FE); a tune that ends and never says "
             "so keeps a legal restart 0 and plays forever. Confuzion is the "
             "case -- no $FE anywhere in its six-byte track region, and it "
             "runs ~295s past a 305s original, the corpus's only measured "
             "failure of the +-5s length rule. ONLY SAFE WHERE THE VOICES END "
             "TOGETHER, which nothing here checks: per song, never a default, "
             "adjudicated by the `len` column"),
    parser.add_argument(
        "--silent-park", action="store_true",
        help="with --legal-restart, park a tune that ENDED on a silent pattern "
             "instead of looping it from the top. Hubbard's $FE means 'tune "
             "ended' and a Goattracker orderlist cannot say that, so the "
             "restart-at-0 above makes every such tune play forever -- "
             "FIDELITY.md's `len` column reads Kings of the Beach 53s and "
             "Geoff Capes 44s past their originals' endings. An orderlist "
             "still cannot stop, but it can loop a pattern that makes no "
             "sound. Costs one pattern slot and one orderlist position per "
             "ended track. Off by default: it changes the output bytes")
    parser.add_argument(
        "--pulse-phase", action="store_true",
        help="open each note of a free-running pulse sweep on the duty cycle "
             "the player's accumulator holds at that moment, via a "
             "CMD_SETPULSEPTR on the note row. The triangle engine's sweep is "
             "never reseeded at a note, so its notes open all over the band "
             "while a Goattracker instrument reloads its pointer and opens "
             "every note on the record's width -- FIDELITY.md's pspan read "
             "5 Title Tunes at 0.47x and pphase at 0.25x for exactly this; "
             "with the option both read 1.0x with every other column "
             "unchanged. Costs pattern copies and pulse-table entries; a "
             "multispeed file's commands are budgeted per pattern, dropping "
             "CMD_SETPULSEPTR first-fit once a pattern would pack past "
             "greloc.c's 256-byte limit. Off by default: it changes "
             "the output bytes")
    parser.add_argument(
        "--pulse-tie-hold", action="store_true",
        help="re-align a free-running per-record-bounds pulse sweep after "
             "every tie. The original's width holds one frame at each row "
             "fetch (its fetch path never reaches the sweep block, "
             "detect.pulse_fetch_skips_sweep), a tie included, and a tie "
             "row's command column is its CMD_TONEPORTA, so the phase the "
             "sim holds is written as a CMD_SETPULSEPTR on the first free "
             "row behind an empty one instead. Only on a player with that "
             "shape; costs pattern copies and pulse-table entries and is "
             "dropped where the table cannot hold them. Off by default: it "
             "changes the output bytes")
    parser.add_argument(
        "--vibrato", action="store_true",
        help="give each instrument the vibrato its player runs. 56 of 95 "
             "corpus players carry it in one record byte (bits 3-6 an "
             "amplitude bound, bits 0-2 a depth shift applied to the semitone "
             "interval at the current note), and Goattracker expresses the "
             "same thing natively -- but this writer has always left the two "
             "record bytes that drive it at zero, so no file it produced has "
             "ever vibrated. Needs --format gts5. Off by default: it changes "
             "the output bytes")
    parser.add_argument(
        "--slides", action="store_true",
        help="read the second operand byte of a pitch-slide command in the "
             "players that have one. Those players hold the slide step as a "
             "16-bit value split across two pattern bytes; this converter read "
             "only the first, so the second was played as a note and every "
             "byte after it in that pattern was read one position out. Applies "
             "only where detection finds that fetch (42 of 95 corpus files), "
             "and is a no-op for the rest. Off by default: it changes the "
             "output bytes of the files it does reach")
    parser.add_argument(
        "--filter", dest="filters", action="store_true",
        help="emit the player's filter instead of an empty filter table. "
             "Hubbard keeps a resonance/routing byte and a signed per-frame "
             "cutoff step per instrument, in a two-byte array parallel to the "
             "instrument table; 32 of the 95 corpus files drive the filter and "
             "every one of them has always been written with the filter "
             "switched off. Applied only where the routine, its passband and "
             "the cutoff each note starts from can all be read (16 files), and "
             "only to instruments whose routing byte actually routes a voice. "
             "Off by default: it changes the output bytes of the files it "
             "does reach")
    parser.add_argument(
        "--effects", action="store_true",
        help="read the instrument effect byte (+7) as each player really "
             "reads it, instead of as Warhawk's bit-field for every file. Bit "
             "$02 raises the note a semitone every four frames while it is "
             "held (252 records across 59 corpus files); it was ignored "
             "entirely, and is written here as a note-relative portamento in "
             "the wavetable, which needs --format gts5. Bit $04's arpeggio is "
             "silent in the player when its interval nibble is zero, and bits "
             "$01 and $04 mean nothing at all in a player with no such "
             "routine -- 159 of 450 drum records and 544 of 683 arpeggio "
             "records corpus-wide, all of which the original synthesized. "
             "Where the drum routine is present the gesture is also written "
             "the way the player plays it: waveform with the gate released, a "
             "downward frequency sweep, then noise. Off by default: it "
             "changes the output bytes")
    parser.add_argument(
        "--hard-restart-frames", type=int, default=None, metavar="N",
        help="how many FRAMES to hold the gate off before a note, replacing "
             "the built-in 2. Per song, because it is a property of the "
             "player being ripped: 5 Title Tunes' releases for a uniform 4 "
             "frames where the default asks for 2, and its gate reads 50%%. "
             "It sets the WANT only -- the row bound still applies, so a "
             "value larger than the row buys nothing and gplay.c:334's limit "
             "(the gatetimer may not exceed the channel tick, or the player "
             "stops) is still respected. On a row of 4 calls the ceiling is "
             "3, which needs --max-hard-restart as well because the default "
             "bound is half the row. Unset leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--gate-off-firstwave", type=_instrument_numbers, default=None,
        metavar="N[,N...]",
        help="GT instrument numbers (1-based, as a pattern row names them "
             "before --drop-unnamed-instruments renumbers) whose firstwave is "
             "the record's own waveform with the gate CLEARED, instead of the "
             "testbit $09 whose gate bit opens every note one frame before "
             "the original. Only that byte changes. Per song, also read from "
             "a --presets entry's gate_off_firstwave_instruments; unset "
             "leaves every conversion byte-identical.")
    parser.add_argument(
        "--aligned-firstwave", action="store_true",
        help="put the note-init call's gate write on the pitch's frame: every "
             "instrument's firstwave is its own waveform with the gate CLEARED "
             "(the init call writes only $D404; the pitch arrives a call "
             "later), the wavetable's lead entry opens the gate with the "
             "pitch, and the gatetimer is one call shorter so the gate is "
             "off for the span it was. Overrides --no-test-restart, whose "
             "gate-ON firstwave opens every gate one frame before the pitch. "
             "Per song (a --presets entry's aligned_firstwave); off leaves "
             "every conversion byte-identical.")
    parser.add_argument(
        "--testbit-firstwave", action="store_true",
        help="--aligned-firstwave with a silent note-init frame: the test bit, "
             "the record's own sync and ring bits and the gate clear ($08-$0E) "
             "instead of its waveform. Implies --aligned-firstwave. Per song "
             "(a --presets entry's testbit_firstwave); off leaves every "
             "conversion byte-identical.")
    parser.add_argument(
        "--named-firstwave", action="store_true",
        help="spend every instrument's note-init call on the record's "
             "waveform with the test bit and the gate CLEAR ($x8) instead of "
             "$09, so siddump can name the pitch step that frame carries at "
             "-S2 and above (it names nothing below $10) -- the original's "
             "tie there stops being charged to us. At -S1 the init call "
             "writes no pitch, so only the gate rise moves. Implies a "
             "gate-off firstwave on every instrument; --aligned-firstwave "
             "overrides it. Per song (a --presets entry's named_firstwave); "
             "off leaves every conversion byte-identical.")
    parser.add_argument(
        "--pitch-tie-phase", action="store_true",
        help="point each legato tie on a bit-$10 record at the wavetable "
             "block of the phase cell's state on the tie's fetch call, as "
             "the original's global cell runs on through it, instead of the "
             "record's one block (patterns are copied, repeats written out). "
             "Needs the legato clones and a pitch-sequence clock read from "
             "the file. Per song (a --presets entry's pitch_tie_phase); off "
             "leaves every conversion byte-identical.")
    parser.add_argument(
        "--voice-arp", action="store_true",
        help="emit effect bit $04's per-voice arpeggio (Ninja), frame by "
             "frame with the outer gate's skipped calls held. Per song (a "
             "--presets entry's voice_arp); off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--tie-pulse-restart", action="store_true",
        help="respell a tie whose landing replays only a per-voice pulse "
             "sweep as a legato clone. Per song (a --presets entry's "
             "tie_pulse_restart); off leaves every conversion "
             "byte-identical except the files it was measured on.")
    parser.add_argument(
        "--tie-late-pitch", action="store_true",
        help="a plain wavetable program's third entry writes no pitch at a "
             "3-call row, so a tie on the next row lands a call later, on "
             "the original's frame. Per song (a --presets entry's "
             "tie_late_pitch); off leaves every conversion byte-identical.")
    parser.add_argument(
        "--triangle-swing", action="store_true",
        help="a global-triangle vibrato record's long notes play the "
             "player's own swing (0 1 2 3 3 2 1 0 units above the note, on "
             "its frame counter) as a wavetable loop, instead of "
             "Goattracker's vibrato, which is symmetric about the note and "
             "restarts at it. -S1 and -S2. Per song (a --presets entry's "
             "triangle_swing); off leaves every conversion byte-identical.")
    parser.add_argument(
        "--swing-record-depth", action="store_true",
        help="with --triangle-swing: a note keeps the record's vibrato where "
             "that swings nearer the player's depth than the loop, whose unit "
             "is read off Goattracker's note table rather than the player's. "
             "Per song (a --presets entry's swing_record_depth); off leaves "
             "every conversion byte-identical.")
    parser.add_argument(
        "--pitch-lead-tie", action="store_true",
        help="on the bare rest row before each note whose instrument opens "
             "on a gated real waveform, tie to that note (CMD_TONEPORTA $00) "
             "so its init call sounds its own pitch rather than the previous "
             "note's. Per song (a --presets entry's pitch_lead_tie); off "
             "leaves every conversion byte-identical.")
    parser.add_argument(
        "--drum-gate-off", action="store_true",
        help="keep the drum block's gate-off where the conversion held the "
             "gate: a drum+arpeggio record's noise tick (at -S1) and, where "
             "its envelope sustains, its tail; and effect bit $02's "
             "alternation on a drum record. The note rings on its release as "
             "the original's does. Per song (a --presets entry's "
             "drum_gate_off); off leaves every conversion byte-identical.")
    parser.add_argument(
        "--drum-fall", action="store_true",
        help="emit bit $01's 16-bit drum fall (Tarzan's player): from each "
             "drum note's second row the gate is cleared and the pitch falls "
             "the player's $0080 a frame. Needs --format gts5. Per song (a "
             "--presets entry's drum_fall); off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--vibrato-onset", action="store_true",
        help="start the instrument vibrato on frame 1 of each note where the "
             "player's own does (a duration-gated classic vibrato, the LFO "
             "table): free the plain program's re-pitching steps and put "
             "vibdelay on that call. Per song (a --presets entry's "
             "vibrato_onset); off leaves every conversion byte-identical.")
    parser.add_argument(
        "--vibrato-early-delay", action="store_true",
        help="start a classic vibrato's oscillator on the first call of "
             "frame 1: the vibdelay floor loses the one effect call tick 0 "
             "does not run. Per song (a --presets entry's "
             "vibrato_early_delay); off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--vibrato-round-up", action="store_true",
        help="round a classic vibrato's tick-0-compensated half-period up "
             "instead of to nearest: the swing a whole-shift speed cannot "
             "pay back is bought from the rate. Per song (a --presets "
             "entry's vibrato_round_up); off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--vibrato-exact-speed", action="store_true",
        help="play a classic vibrato's depth as absolute speeds, one per "
             "pitch, commanded on each note's hold rows, where the "
             "instrument's own note-relative speed can only halve and so "
             "misses a call rate that is not a power of two. Needs "
             "--vibrato-command. Per song (a --presets entry's "
             "vibrato_exact_speed); off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--lfo-wave", action="store_true",
        help="emit the command-table engine's LFO-table vibrato as a "
             "per-frame wave program (portamento steps by the table's own "
             "positions, laid out at the walk's phase) instead of "
             "Goattracker's vibrato. Needs --format gts5. Per song (a "
             "--presets entry's lfo_wave); off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--call-pitch", action="store_true",
        help="play the command-table engine's LFO-table vibrato and its "
             "stored-waveform fall as wavetable programs on the finished "
             "song, each note entering at the index the player's own walk "
             "has reached. Needs --format gts5 and one play call a frame. "
             "Per song (a --presets entry's call_pitch); off leaves every "
             "conversion byte-identical.")
    parser.add_argument(
        "--gate-swing", action="store_true",
        help="play the global triangle vibrato of a player that skips play "
             "calls behind an outer gate as wavetable programs, a step on "
             "each of its own ticks and each note at the phase the player's "
             "counter has reached. Needs --format gts5. Per song (a "
             "--presets entry's gate_swing); off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--gate-slide", action="store_true",
        help="step a slide of a player that skips play calls behind an outer "
             "gate on each of its own ticks, the note's first row included, "
             "as a wavetable program. Needs --format gts5. Per song (a "
             "--presets entry's gate_slide); off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--unison-vibrato-phase", action="store_true",
        help="where two voices play one note on one classic vibrato record "
             "with their free-running counters apart (International "
             "Karate's doubled melody), start the lagging voice's vibrato "
             "late by that offset with a vibdelay clone, so the chorus "
             "survives Goattracker's per-note restart. Needs --format gts5. "
             "In presets.json's always block; off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--prev-class-firstwave", action="store_true",
        help="show the previous note's last waveform (gate clear) on a "
             "note's init frame, as the original's chip does, instead of the "
             "record's own: clones a record whose firstwave is a gate-off "
             "real waveform per predecessor class. Off leaves every "
             "conversion byte-identical.")
    parser.add_argument(
        "--ilv-filter-resume", action="store_true",
        help="the interleaved player's `$84` notes do not restart their "
             "record's filter program, so a running sweep carries on through "
             "them: name a clone of the instrument with no filter pointer on "
             "those notes. Needs --filter. Off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--rest-late-keyoff", action="store_true",
        help="put the KEYOFF of a ringing rest (one entered with the gate "
             "open, after a status-bit-5 note) one row later, so the gate "
             "drops where the original's rest begins instead of the "
             "record's gatetimer early. Off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--vibrato-hold", action="store_true",
        help="at a multiplier above 1, play the classic vibrato as a "
             "frame-held wavetable program (one full-depth step every "
             "multiplier calls) where the original moves the voice once a "
             "frame, instead of the instrument vibrato's step on every "
             "call. Needs --format gts5. Off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--triangle-loop", action="store_true",
        help="play the global-triangle dialect's vibrato as a looping "
             "wavetable program that holds the pitch at both ends of its "
             "swing, as the player's folded counter does, instead of a "
             "vibrato that moves it on every frame (rows of two frames at a "
             "multiplier of 2). Needs --format gts5. Off leaves every "
             "conversion byte-identical.")
    parser.add_argument(
        "--slide-tie-row", action="store_true",
        help="start a tied slide event's slide on its own row where the "
             "tied note is the note the voice already sounds, instead of "
             "tying on row 0 and sliding from the next row (a multispeed "
             "row is several frames long). Off leaves every conversion "
             "byte-identical.")
    parser.add_argument(
        "--pulse-resync", action="store_true",
        help="re-align the per-record-bounds player's pulse sweep after "
             "each tie and rest with CMD_SETPULSEPTR on the finished song, "
             "in the pulse-table rows no play of it reaches. Needs --format "
             "gts5. Off leaves every conversion byte-identical.")
    parser.add_argument(
        "--vibrato-resync", action="store_true",
        help="hold the duration-gated classic vibrato through ties and rests "
             "in the original's period, depth and phase on the finished song: "
             "one looping wavetable program a vibrato byte, entered with "
             "CMD_SETWAVEPTR. Needs --format gts5 and three play calls a "
             "frame. Off leaves every conversion byte-identical.")
    parser.add_argument(
        "--vibrato-rows", action="store_true",
        help="play the duration-gated classic vibrato from the command "
             "column, a CMD_VIBRATO on every free row of a swing with the "
             "player's own step and turning points, where the wavetable "
             "holds no program for it. Needs --format gts5 and two play "
             "calls a frame. Off leaves every conversion byte-identical.")
    parser.add_argument(
        "--vibrato-phase", action="store_true",
        help="start each vibrating note of the first lap in the "
             "original's free-running triangle phase, as far as the "
             "wavetable has room: an instrument clone per base, a wavetable "
             "chain per (record, zero-speed steps, frame-4 move) class "
             "started by CMD_SETWAVEPTR on the note's second row, and a "
             "pattern copy per orderlist position. At -S1 a class is a jump "
             "into an explicit up/down cycle and a program ahead of a tie or "
             "slide is stopped on the row before it. Reads only the classic "
             "player "
             "whose row clock is two counted gates (ACE_II, Saboteur_II; at "
             "-S1 Trans-Atlantic_Balloon_Challenge, Bangkok_Knights, "
             "IK_plus, Nineteen, Pandora). Needs --format gts5. Off leaves "
             "every conversion byte-identical.")
    parser.add_argument(
        "--engine", type=int, default=0, metavar="N",
        help="rip player N, for a .sid that carries more than one. 0 (the "
             "default) is the player the PSID header's startSong selects, "
             "which is the tune every other option here is about. 1 declines "
             "the digi engine, so the classic chains run over the same file "
             "and find the other player's tables. It is not a better setting "
             "for a song -- it is a DIFFERENT song out of the same file, so "
             "it belongs on a command line and never in presets.json. "
             "Powerplay Hockey is the one corpus file it reaches: its header "
             "declares ten subtunes, one is the tune and the other nine are "
             "short game cues driven by a second player whose orderlist "
             "table is at $3C66")
    parser.add_argument(
        "--compact-instruments", action="store_true",
        help="drop the empty \"Clear Voice\" slot the VB6 original reserved at "
             "instrument 1 and put the player's record 0 there instead. "
             "Goattracker reserves nothing -- its format stores instruments "
             "from 1 and a pattern column of 0 already means \"no change\" -- so "
             "the placeholder costs an instrument slot, five wavetable entries, "
             "and offsets every instrument number by one against the player's "
             "own numbering. Off by default: it renumbers every instrument in "
             "every file, the byte-exact Commando fixture included")
    parser.add_argument(
        "--wave-alternate", action="store_true",
        help="emit the derived alternate-noise dialect's waveform as noise "
             "(`(wave & 7) | $80`) for players whose bit $02 derives it "
             "(Chicken Song, Hollywood or Bust). Off by default: it trades "
             "wave for noise on one and costs the other melody; see "
             "presets.EXCLUDED_FROM_ALWAYS")
    parser.add_argument(
        "--ilv-filter-routing", action="store_true",
        help="write the interleaved player's per-voice filter routing as "
             "CMD_SETFILTERCTRL commands where the routed voices change, "
             "instead of routing all three voices from every filter program. "
             "Needs --filter; reaches only interleaved files with a passband "
             "program. Off by default: it moves the bytes of those files")
    parser.add_argument(
        "--drop-unnamed-instruments", action="store_true",
        help="leave out every instrument record no pattern row names, and "
             "renumber the instrument columns to match (instrument 1 is always "
             "kept: both players start every voice on it). The packed .sid "
             "is unchanged -- gt2reloc already drops them -- and the tables "
             "are left as written. Off by default: the byte-exact Commando "
             "fixture carries one such record")
    parser.add_argument(
        "--rest-instrument", action="store_true",
        help="carry an instrument change that lands on a rest with the rest "
             "itself. Goattracker latches the instrument column whenever it is "
             "non-zero, before and independently of the note test "
             "(gplay.c:912-914), so a rest row can carry the change and sound "
             "nothing. The original tool emitted a C-0 on instrument 1 instead "
             "-- the Clear Voice, all-zero ADSR with the testbit set, i.e. a "
             "click and a retrigger of whatever was sounding: 1422 rows across "
             "64 corpus files. Off by default because it changes the output "
             "bytes, the byte-exact Commando fixture among them")
    parser.add_argument(
        "--status-bit6", action="store_true",
        help="honour the player's bit-6-first status test (BIT/BVS): a "
             "$C0-$FE status byte consumes only itself, instead of also an "
             "operand and a note the player never reads -- which kept the "
             "rest of the pattern in step. Applies only where detection "
             "finds that shape (61 of 95 corpus files) and is a no-op for "
             "the rest. Off by default: it changes the output bytes of the "
             "files it reaches")
    parser.add_argument(
        "--skip-gate", action="store_true",
        help="derive the row length from the counter ABOVE the speed gate as "
             "well as the gate itself. Most Hubbard players decrement the "
             "speed gate only on some frames -- a second counter jumps past "
             "it, or returns from the play call outright -- so a row lasts "
             "(reload + 1) x (O + 1) / O frames rather than reload + 1. "
             "Applied only where that comes out a whole number, which is all "
             "Goattracker can express. It fixes the timing (Tarzan 0.67 -> "
             "1.00 against the original, melody 73%% -> 96%%). It also moves "
             "the -S multiplier, so anything packing the result must pack it "
             "at the new one. On by default via presets.json")
    parser.add_argument(
        "--fold-transpose", action="store_true",
        help="recover the orderlist transposes that do not fit Goattracker's "
             "+14 ceiling. Hubbard's players carry transposes of 24, 36 and "
             "48 semitones; the ceiling exists because $FF is LOOPSONG, so "
             "those steps were clamped and played up to 34 semitones flat. "
             "This keeps the remainder in the orderlist and folds the whole "
             "octaves into a copy of each pattern the step plays, which costs "
             "one pattern-table entry per distinct (pattern, octaves) pair. A "
             "step whose notes have no room to rise is left clamped rather "
             "than partly folded. Off by default: it changes the output bytes "
             "of the 17 corpus files it reaches")
    parser.add_argument(
        "--initial-instrument", action="store_true",
        help="give each voice the instrument the player starts it on. Hubbard "
             "keeps a per-voice instrument index and writes it only when a "
             "pattern carries an instrument byte, so a voice whose first note "
             "arrives before any pattern names one sounds whatever index the "
             "player's init wrote there (the file image's value is used only "
             "when no init store is found). Goattracker instead starts every "
             "channel on instrument 1, which this writer emits as an empty "
             "record, so those voices came out silent -- Delta Mix-E-Load "
             "loses two of its three. Costs one pattern-table entry per "
             "distinct (pattern, instrument) pair. Off by default")
    parser.add_argument(
        "--sustain-exact", action="store_true",
        help="read the instrument's sustain nibble as the SID does. The VB6 "
             "original masked bit $10 out of any sustain/release byte >= $F0, "
             "on the belief that the field was three bits of sustain plus one "
             "spare (h2g.frm:578-579); SID register 6 is four bits of sustain "
             "and four of release, so the mask lowered a full sustain of F to "
             "E on every instrument that asked for one -- the level the note "
             "holds at for its whole length. Off by default: it changes the "
             "output bytes of the 64 corpus files it reaches, including the "
             "Commando fixture")
    parser.add_argument(
        "--no-hard-restart", action="store_true",
        help="stop Goattracker resetting the envelope before every note. "
             "Goattracker writes its hard-restart value (default $0F00) into "
             "$D405/$D406 for one frame ahead of each note unless the "
             "instrument sets gatetimer bit $80; Hubbard's players never do "
             "this, and $0F00 occurs in no corpus original while being the "
             "most common ADSR value in every conversion without the flag. "
             "Off by default: it changes the output bytes of every file, and "
             "costs Confuzion 4 points of melody similarity -- hard restart "
             "exists to make notes retrigger reliably")
    parser.add_argument(
        "--wide-hard-restart", action="store_true",
        help="raise the hard restart's ceiling from half the row to two "
             "thirds of it. The gate-off before a note is bounded by the row "
             "because gplay.c:334 stops the song outright above the channel's "
             "tick; half the row is the safe bound and two thirds is the "
             "better one almost everywhere -- a corpus sweep at v0.5.276 put "
             "it at +1.6pp of mean gate overlap, against Saboteur II's melody "
             "falling 98%% to 67%%. Searched per song behind --fidelity for "
             "exactly that reason, and off by default")
    parser.add_argument(
        "--max-hard-restart", action="store_true",
        help="take the hard restart all the way to the player's own limit, "
             "`row - 1` calls. Worth 3.3pp of mean gate overlap in v0.5.276's "
             "corpus sweep -- twice what --wide-hard-restart buys -- against "
             "Saboteur II's melody falling 98%% to 62%%. Outranks "
             "--wide-hard-restart where both are given. Searched per song "
             "behind --fidelity, and off by default"
    )
    parser.add_argument(
        "--row-hard-restart", action="store_true",
        help="hold the gate off for the WHOLE last row before a note, one "
             "call past --max-hard-restart's `row - 1`. Rob Hubbard's players "
             "release for exactly one beat, the converter's row, so on a "
             "`--no-test-restart` song `row - 1` is one frame short on every "
             "note. Effective only on a record `--aligned-firstwave` trims "
             "(its stored gatetimer is then `row - 1`, within gplay.c:334); "
             "every other record keeps the old bound. Per song, off by "
             "default"
    )
    parser.add_argument(
        "--rest-wave-silence", action="store_true",
        help="on a bit-6 rest, write the silent waveform the player parks "
             "(CMD_SETWAVE $08) as well as keying off. A Goattracker KEYOFF "
             "clears the gate and nothing else, so the waveform stays latched "
             "at whatever the wavetable last wrote; 17 corpus players park "
             "the test bit instead. Off by default and NOT yet shippable -- "
             "v0.5.284 measured melody -43pp over 8 files for this and the "
             "cause is still unknown; two explanations have been refuted "
             "since. Provided so the measurement can be re-run"
    )
    parser.add_argument(
        "--rest-program-stop", action="store_true",
        help="with --wave-program, a bit-6 rest stops the byte-code wave "
             "program the way the player does: the rest bypasses the "
             "interpreter (`29 40 D0` ahead of its gate test, 20 corpus "
             "files) and the stored waveform stays at the $08 the rest "
             "handler parked. IK+ $09F8 sounds 6 frames of its 12-opcode "
             "program and was playing all of it. Only instruments whose "
             "record selects the program are stopped; an arpeggio "
             "instrument keeps stepping across a rest in the original and "
             "is left alone, which --rest-wave-silence does not do. Off by "
             "default"
    )
    parser.add_argument(
        "--rest-envelope-silence", action="store_true",
        help="on a bit-6 rest, zero the sustain/release register the way "
             "the player does (CMD_SETSR $00) as well as keying off. All "
             "21 players that silence on a rest zero the envelope pair "
             "there -- a KEYOFF only clears the gate, so the record's "
             "release nibble rings through a gap the original silences. "
             "Distinct from --cut-release, which zeroes the nibble in the "
             "instrument and so applies at every note end; these players "
             "cut only at the rest"
    )
    parser.add_argument(
        "--pitch-seq", action="store_true",
        help="emit the effect byte's bit-$10 arpeggio: a three-step semitone "
             "sequence the player steps with a GLOBAL phase counter (34 corpus "
             "files). Off by default and not searched per song, because the "
             "phase is the problem: a wavetable restarts at every note and the "
             "player's counter does not, so which step a note begins on cannot "
             "be reproduced. Over 26 files it takes the median vib ratio 0.22x "
             "-> 0.58x and costs 5 points of mean melody, 7 files losing. Worth "
             "trying per song by ear -- Trans-Atlantic goes 0.17x -> 0.61x with "
             "melody unchanged"),
    parser.add_argument(
        "--arpeggio", action="store_true",
        help="emit the interleaved engine's $83 semitone arpeggio (five of "
             "the six ilv files, 662 occurrences). The player adds the "
             "operand's high nibble on the note's second frame and its low "
             "nibble on the third, then wraps -- a $x0 operand being a "
             "two-step trill. Unlike --pitch-seq's bit-$10 arpeggio the "
             "counter is cleared at every note start, so a Goattracker "
             "wavetable can say it exactly; it is emitted as CMD_SETWAVEPTR "
             "to a block per (record, operand) pair, because the operand is a "
             "property of the note and not of the instrument"),
    parser.add_argument(
        "--arpeggio-default", action="store_true",
        help="emit the interleaved engine's per-instrument default arpeggio: "
             "record byte +10, which the player copies into the $83 operand "
             "cell at every note start that has no $83 of its own "
             "($139F LDA #imm patched from +10). All six ilv files carry it "
             "(Go_Go_Dash's $0286 is +10 = $C0, an octave trill: 1382 "
             "reversals in the original). Independent of --arpeggio, which "
             "emits the $83 command and not this default; both use the same "
             "block per (record, operand) pair"),
    parser.add_argument(
        "--tie", action="store_true",
        help="honour the classic players' tie flag: status bit 5 tells the "
             "player not to close the gate at that note's end, so the note "
             "that follows arrives with the gate open and only changes "
             "frequency -- no attack. Emitted as CMD_TONEPORTA with parameter "
             "0 on the landing row, which gplay.c makes an instant pitch jump "
             "(:811) while skipping both the hard-restart gate-off (:930) and "
             "the firstwave testbit (:355). 64 classic files carry tied "
             "events; median retrigger ratio 1.008 -> 0.999 and mean melody "
             "82.3%% -> 84.1%%, with Delta_Mix-E-Load_loader going 6%% -> 100%%"),
    parser.add_argument(
        "--tie-restart", action="store_true",
        help="with --tie, spell a tie in the classic players that have no "
             "legato marker (Commando, Monty on the Run, International "
             "Karate ...) as a plain note on a legato clone of its instrument: "
             "those players re-run the whole instrument start -- waveform with "
             "the gate, pulse, AD, SR -- on every fetched note, tied or not, "
             "where CMD_TONEPORTA 00 skips all of it -- where that restart is "
             "heard; a silent one, or one that would put an arpeggio out of "
             "phase, keeps the old spelling. Off by default: the byte-exact "
             "Commando fixture is one of these players"),
    parser.add_argument(
        "--cut-release", action="store_true",
        help="drop the release nibble on players that kill the envelope when a "
             "note ends (33 corpus files). Those players gate off and write 0 "
             "to both $D405 and $D406 for any untied note, so the record's "
             "release never sounds -- but copying it into a Goattracker "
             "instrument makes it audible, and Goattracker gates off on the "
             "same frame, so the note rings through a gap that should be "
             "silence. Commando's lead carries $5F and turns a staccato figure "
             "legato. Measured over 30 files the `tail` column goes 27.6%% to "
             "99.2%%, better on 27 and worse on none, with melody unchanged")
    parser.add_argument(
        "--vibrato-command", action="store_true",
        help="express the global-triangle player's vibrato as a per-note "
             "pattern command instead of an instrument setting (25 corpus "
             "files, --format gts5, needs --vibrato). That player gates "
             "vibrato on the note's own duration -- `AND #$1F / CMP #$08`, no "
             "vibrato below 8 -- which a Goattracker instrument cannot say, "
             "because vibdelay is per instrument. gplay.c keeps the vibdelay "
             "countdown inside `case CMD_DONOTHING`, so a row carrying "
             "CMD_VIBRATO oscillates from the note's first call; zeroing the "
             "instrument's speed-table pointer then silences the notes that "
             "carry no command. Without it, vibdelay 8 stands in for the gate "
             "and starts every long note 10 frames late")
    parser.add_argument(
        "--wave-program", action="store_true",
        help="run the player's per-instrument byte-code wave program. 29 corpus "
             "files carry an interpreter with three opcodes -- $85 holds, a byte "
             ">= $80 sets a waveform and an absolute frequency, a byte < $80 "
             "sets a waveform and subtracts a 16-bit pitch step. It is what "
             "carries Trans-Atlantic's snare (`81 30`: noise at $30xx, 43 "
             "notes). Needs --format gts5. The player advances an opcode per "
             "frame where a wavetable advances an entry per call, so each "
             "opcode takes a hold entry and the program runs at the player's "
             "rate at every -S; until v0.5.235 this refused a multiplier above "
             "1 outright and so emitted nothing for seven of the nine files the "
             "onset census wanted it for. Off by default; presets.py "
             "--fidelity selects it per song")
    parser.add_argument(
        "--sfx-drum", action="store_true",
        help="write the fixed-pitch noise hit the effect byte's bit $80 fires. "
             "Seven corpus files carry it and it was left unconverted while it "
             "was believed to be the game's own sound effect; it is gated on "
             "the playing instrument's own +7 and fires on the beat "
             "(detect._find_sfx_drum). Needs --format gts5. Off by default "
             "until measured; presets.py --fidelity selects it per song")
    parser.add_argument(
        "--sfx-drum-bandpass", action="store_true",
        help="carry the one frame of bandpass the sfx drum sets (detect."
             "find_sfx_drum_bandpass) in the filter program of each drum "
             "record that also filters, as a loop on the drum's period. Needs "
             "--sfx-drum, --filter and --format gts5. Off by default")
    parser.add_argument(
        "--sfx-bandpass-share", action="store_true",
        help="with --sfx-drum-bandpass, split the filter-table rows the "
             "prefix blocks use evenly between the drum programs that need "
             "them, instead of the first taking all the later records leave "
             "(Nineteen). Per song. Off by default")
    parser.add_argument(
        "--sfx-drum-stage", action="store_true",
        help="with --sfx-drum, hold the attack waveform a bit-$04 record sets "
             "for its stage frames after the drum's hit (IK_plus' pulse+drum "
             "records: noise two frames, not one). Per song. Off by default")
    parser.add_argument(
        "--two-stage", action="store_true",
        help="write the attack waveform this player's effect bit $04 selects. "
             "In 44 corpus files bit $04 is not an arpeggio but a second "
             "waveform held for a per-instrument number of frames before the "
             "record's own +2 (detect._find_two_stage). Detection has read it "
             "since v0.5.66 and the writer ignored it, so those files played "
             "the second stage from frame one -- and a record whose +2 is $00 "
             "was silent altogether. Off by default: measured over the corpus "
             "it costs 0.6 points of mean wave agreement, and it is right only "
             "where the original sounds noise the conversion has none of. "
             "presets.py --fidelity selects it per song")
    parser.add_argument(
        "--voice-two-stage", action="store_true",
        help="write the attack waveform effect bit $02 selects where that "
             "player keeps its parameters per VOICE. One corpus file (Ninja) "
             "reads bit $02 as a two-stage attack whose waveform and duration "
             "come from two static three-byte tables indexed by the voice "
             "being serviced, not by the instrument "
             "(detect._find_voice_two_stage). A Goattracker wavetable is per "
             "instrument, so this is emitted only for an instrument the "
             "orderlists play on exactly one voice (tracks.instrument_voices); "
             "an instrument shared between voices is left alone. Needs "
             "--effects. Off by default; presets.py --fidelity selects it per "
             "song")
    parser.add_argument(
        "--rest-keyoff", action="store_true",
        help="end a note where the player's own rest ends it. A status byte "
             "with bit 6 set is a rest in the 61 files with the BIT/BVS "
             "shape, and in 21 of them the branch it takes *silences* the "
             "voice -- the testbit written into the stored waveform (IK+ "
             "$E138) or the envelope pair zeroed (Ricochet $914A). This "
             "writer emitted a hold row for it, which sustains the note the "
             "original cut: IK+'s $08D8 plays its wave program for 6 or 12 "
             "frames of an 18-frame slot and rests for the rest. Emits "
             "Goattracker's KEYOFF instead, gated on "
             "detect._find_rest_silences so the 40 players that really do "
             "hold are untouched")
    parser.add_argument(
        "--no-test-restart", action="store_true",
        help="stop silencing the oscillator on every note's first frame. Each "
             "instrument's first-frame waveform has always been $09 -- testbit "
             "plus gate -- and the testbit holds the phase accumulator and the "
             "noise LFSR at zero, so that frame produces no sound. Hubbard's "
             "players spend 4273 such frames across 12 of 83 corpus files; "
             "conversions spend 9179 across 79. This writes $FF instead, which "
             "gplay.c:355-363 reads as a gate value rather than a waveform: the "
             "note still attacks and the frame keeps the waveform already "
             "there. Off by default because it changes the output bytes of "
             "every file, including the Commando fixture")
    parser.add_argument(
        "--pulse", action="store_true",
        help="write the player's pulse-width sweep instead of a frozen duty "
             "cycle. Hubbard's players step a 12-bit pulse accumulator every "
             "frame and turn it around at two bounds held in one byte, which "
             "is the movement under a lead sound; H2G wrote the starting "
             "width and stopped, so 414 records across 43 corpus files played "
             "a static timbre under otherwise correct notes. No metric in the "
             "repo can see it -- `wave` compares the waveform class, and "
             "pulse is pulse whatever its width. Off by default: it changes "
             "the output bytes of the 43 corpus files it reaches")
    parser.add_argument(
        "--presets", metavar="FILE",
        help="JSON file of per-song options (see presets.py). The entry "
             "matching this .sid's filename, over the file's `always` block, "
             "supplies every option fidelity._preset_opts forwards to "
             "convert(): --max-rows, --pack-repeats, --prune-patterns, "
             "--dedup-patterns, --hard-restart-frames, the per-song "
             "real-firstwave instruments and every on/off option "
             "(--legal-restart, --slides, --vibrato, --pulse, --filter, ...); "
             "`always` also sets --format and --tempo. Options given "
             "explicitly on the command line still win. A song with no "
             "entry converts at the `always` defaults")
    args = parser.parse_args(argv)
    # Per song and not a flag: which GT instruments get the real-waveform
    # firstwave byte (convert()'s docstring). Read from the preset entry
    # below, exactly as fidelity._preset_opts reads it.
    real_firstwave_instruments: tuple = ()
    gate_off_firstwave_instruments: tuple = tuple(
        args.gate_off_firstwave or ())

    if args.presets:
        import json
        try:
            doc = json.loads(open(args.presets, encoding="utf-8").read())
        except OSError as exc:
            parser.error(f"--presets: {exc}")
        except ValueError as exc:
            parser.error(f"--presets is not valid JSON: {exc}")
        # `always` carries the settings that are right for every song rather
        # than searched per song -- gts5 because Goattracker's legacy GTS2
        # importer overruns on the commands this converter emits, and a tempo
        # because an untempo'd file plays at the wrong speed. Applying them is
        # what makes a preset reproduce the size it records.
        always = doc.get("always", {})
        # Argparse also accepts a flag and its value as one `--flag=value`
        # token, so plain set membership on argv would miss an explicit
        # `--format=gts5` and let the preset silently override it.
        tokens = argv if argv is not None else sys.argv[1:]

        def _given(flag: str) -> bool:
            return any(a == flag or a.startswith(flag + "=") for a in tokens)

        if not _given("--format") and always.get("format") in FORMATS:
            args.format = always["format"]
        if not _given("--tempo") and always.get("tempo") is not None:
            args.tempo = always["tempo"]
        entry = doc.get("songs", {}).get(os.path.basename(args.sid_file)) or {}
        real_firstwave_instruments = tuple(
            entry.get("real_firstwave_instruments") or ())
        # An explicit --gate-off-firstwave beats the stored list, as every
        # other option given on the command line does.
        if not _given("--gate-off-firstwave"):
            gate_off_firstwave_instruments = tuple(
                entry.get("gate_off_firstwave_instruments") or ())
        # legal_restart/silent_park/force_park ride the same loop: Confuzion
        # carries force_park per song, which an always-only read dropped.
        for flag, key in (("--legal-restart", "legal_restart"),
                          ("--silent-park", "silent_park"),
                          ("--force-park", "force_park"),
                          ("--terminate-patterns", "terminate_patterns"),
                          ("--slides", "slides"), ("--vibrato", "vibrato"),
                          ("--effects", "effects"),
                          ("--status-bit6", "status_bit6"),
                          ("--rest-instrument", "rest_instrument"),
                          ("--compact-instruments", "compact_instruments"),
                          ("--drop-unnamed-instruments",
                           "drop_unnamed_instruments"),
                          ("--ilv-filter-routing", "ilv_filter_routing"),
                          ("--wave-alternate", "wave_alternate"),
                          ("--skip-gate", "skip_gate"),
                          ("--regrid", "regrid"),
                          ("--regrid-full-debt", "regrid_full_debt"),
                          ("--regrid-per-play", "regrid_per_play"),
                          ("--regrid-park", "regrid_park"),
                          ("--regrid-unshare-rest", "regrid_unshare_rest"),
                          ("--regrid-phase", "regrid_phase"),
                          ("--regrid-phase-passes", "regrid_phase_passes"),
                          ("--regrid-passes-first", "regrid_passes_first"),
                          ("--pass-fill", "pass_fill"),
                          ("--regrid-floored", "regrid_floored"),
                          ("--first-rows", "first_rows"),
                          ("--master-volume", "master_volume"),
                          ("--pre-note-wave", "pre_note_wave"),
                          ("--rest-wave-restart", "rest_wave_restart"),
                          ("--rest-bounds-reseed", "rest_bounds_reseed"),
                          ("--release-row", "release_row"),
                          ("--pre-note-hr", "pre_note_hr"),
                          ("--drum-pre-onset", "drum_pre_onset"),
                          ("--slide-command", "slide_command"),
                          ("--master-fade", "master_fade"),
                          ("--master-fade-fetch-row", "master_fade_fetch_row"),
                          ("--park-wave", "park_wave"),
                          ("--keep-hard-restart", "keep_hard_restart"),
                          ("--drum-sustain-gate-off", "drum_sustain_gate_off"),
                          ("--release-held-stored-wave",
                           "release_held_stored_wave"),
                          ("--stored-wave-steps", "stored_wave_steps"),
                          ("--past-table-vibrato", "past_table_vibrato"),
                          ("--drum-long", "drum_long"),
                          ("--drum-long-outlast", "drum_long_outlast"),
                          ("--drum-fall-loop", "drum_fall_loop"),
                          ("--drum-held", "drum_held"),
                          ("--drum-split-tick", "drum_split_tick"),
                          ("--wobble-copy-depth", "wobble_copy_depth"),
                          ("--phase-split-over-passes",
                           "phase_split_over_passes"),
                          ("--drum-alt-fall", "drum_alt_fall"),
                          ("--ilv-start-cutoff", "ilv_start_cutoff"),
                          ("--drum-alt-sweep", "drum_alt_sweep"),
                          ("--arp-gate-lattice", "arp_gate_lattice"),
                          ("--pulse-phase-passes", "pulse_phase_passes"),
                          ("--pulse-phase-thin", "pulse_phase_thin"),
                          ("--pulse-phase-spare-laps",
                           "pulse_phase_spare_laps"),
                          ("--pulse-phase-lap-recut",
                           "pulse_phase_lap_recut"),
                          ("--pulse-carry", "pulse_carry"),
                          ("--pulse-carry-stair", "pulse_carry_stair"),
                          ("--pulse-dwell", "pulse_dwell"),
                          ("--pulse-dwell-long", "pulse_dwell_long"),
                          ("--pulse-dwell-cover", "pulse_dwell_cover"),
                          ("--pulse-dwell-tail", "pulse_dwell_tail"),
                          ("--pulse-dwell-tail-band", "pulse_dwell_tail_band"),
                          ("--prev-class-after-dwell",
                           "prev_class_after_dwell"),
                          ("--pulse-lo-phase", "pulse_lo_phase"),
                          ("--pulse-lo-run", "pulse_lo_run"),
                          ("--tie-landing", "tie_landing"),
                          ("--drum-two-row", "drum_two_row"),
                          ("--filter-strike-lag", "filter_strike_lag"),
                          ("--filter-priority", "filter_priority"),
                          ("--row-schedule", "row_schedule"),
                          ("--row-schedule-gap", "row_schedule_gap"),
                          ("--tie-vibrato-delay", "tie_vibrato_delay"),
                          ("--drum-note-fall", "drum_note_fall"),
                          ("--gate-held-effects", "gate_held_effects"),
                          ("--set-step-exact", "set_step_exact"),
                          ("--pitch-seq-laps", "pitch_seq_laps"),
                          ("--rest-park-twin", "rest_park_twin"),
                          ("--fold-transpose", "fold_transpose"),
                          ("--initial-instrument", "initial_instrument"),
                          ("--sustain-exact", "sustain_exact"),
                          ("--no-hard-restart", "no_hard_restart"),
                          ("--wide-hard-restart", "wide_hard_restart"),
                          ("--max-hard-restart", "max_hard_restart"),
                          ("--row-hard-restart", "row_hard_restart"),
                          ("--pulse-phase", "pulse_phase"),
                          ("--pulse-tie-hold", "pulse_tie_hold"),
                          ("--no-test-restart", "no_test_restart"),
                          ("--rest-keyoff", "rest_keyoff"),
                          ("--rest-wave-silence", "rest_wave_silence"),
                          ("--rest-program-stop", "rest_program_stop"),
                          ("--rest-envelope-silence", "rest_envelope_silence"),
                          ("--two-stage", "two_stage"),
                          ("--voice-two-stage", "voice_two_stage"),
                          ("--sfx-drum", "sfx_drum"),
                          ("--sfx-drum-bandpass", "sfx_drum_bandpass"),
                          ("--sfx-bandpass-share", "sfx_bandpass_share"),
                          ("--sfx-drum-stage", "sfx_drum_stage"),
                          ("--wave-program", "wave_program"),
                          ("--vibrato-command", "vibrato_command"),
                          ("--cut-release", "cut_release"),
                          ("--tie", "tie"),
                          ("--tie-restart", "tie_restart"),
                          ("--aligned-firstwave", "aligned_firstwave"),
                          ("--named-firstwave", "named_firstwave"),
                          ("--testbit-firstwave", "testbit_firstwave"),
                          ("--pitch-tie-phase", "pitch_tie_phase"),
                          ("--pitch-lead-tie", "pitch_lead_tie"),
                          ("--drum-gate-off", "drum_gate_off"),
                          ("--drum-fall", "drum_fall"),
                          ("--vibrato-onset", "vibrato_onset"),
                          ("--vibrato-early-delay", "vibrato_early_delay"),
                          ("--vibrato-round-up", "vibrato_round_up"),
                          ("--vibrato-exact-speed", "vibrato_exact_speed"),
                          ("--lfo-wave", "lfo_wave"),
                          ("--call-pitch", "call_pitch"),
                          ("--gate-swing", "gate_swing"),
                          ("--gate-slide", "gate_slide"),
                          ("--tie-pulse-restart", "tie_pulse_restart"),
                          ("--tie-late-pitch", "tie_late_pitch"),
                          ("--triangle-swing", "triangle_swing"),
                          ("--swing-record-depth", "swing_record_depth"),
                          ("--voice-arp", "voice_arp"),
                          ("--unison-vibrato-phase", "unison_vibrato_phase"),
                          ("--vibrato-hold", "vibrato_hold"),
                          ("--triangle-loop", "triangle_loop"),
                          ("--slide-tie-row", "slide_tie_row"),
                          ("--pulse-resync", "pulse_resync"),
                          ("--vibrato-resync", "vibrato_resync"),
                          ("--vibrato-rows", "vibrato_rows"),
                          ("--vibrato-phase", "vibrato_phase"),
                          ("--prev-class-firstwave", "prev_class_firstwave"),
                          ("--rest-late-keyoff", "rest_late_keyoff"),
                          ("--ilv-filter-resume", "ilv_filter_resume"),
                          ("--pitch-seq", "pitch_seq"),
                          ("--arpeggio", "arpeggio"),
                          ("--arpeggio-default", "arpeggio_default"),
                          ("--filter", "filters"),
                          ("--pulse", "pulse")):
            if _given(flag):
                continue
            # A song entry beats `always`, which is what lets an option that is
            # right for a few files and wrong corpus-wide be recorded per song
            # (presets.py --fidelity). Without this the key would be read by
            # nothing -- the shape in which --slides and --filter shipped dead.
            if key in entry:
                setattr(args, key, bool(entry[key]))
            elif always.get(key):
                setattr(args, key, True)
        # An INTEGER (play calls), so it cannot ride the bool loop above: the
        # song entry beats `always`, and an explicit flag beats both.
        if not _given("--regrid-prepay"):
            raw = (entry["regrid_prepay"] if "regrid_prepay" in entry
                   else always.get("regrid_prepay"))
            if raw is not None:
                args.regrid_prepay = int(raw)
        if not _given("--regrid-park-shift"):
            raw = (entry["regrid_park_shift"] if "regrid_park_shift" in entry
                   else always.get("regrid_park_shift"))
            if raw is not None:
                args.regrid_park_shift = int(raw)
        if entry:
            # Only fill in what the user did not ask for, so an explicit flag
            # always beats the stored preset.
            if not _given("--max-rows"):
                args.max_rows = entry.get("max_rows", args.max_rows)
            # Same shape as --max-rows: an int a song carries, where an
            # explicit flag still beats the stored value.
            if not _given("--hard-restart-frames"):
                # 0 means "no override", the same as unset -- the mapping
                # fidelity._preset_opts applies (`... or None`).
                args.hard_restart_frames = (
                    entry.get("hard_restart_frames", args.hard_restart_frames)
                    or None)
            for flag, key in (("--pack-repeats", "pack"),
                              ("--prune-patterns", "prune"),
                              ("--dedup-patterns", "dedup")):
                if not _given(flag):
                    setattr(args, flag[2:].replace("-", "_"), bool(entry.get(key)))
            if not args.quiet:
                print(f"presets: {args.presets} -> max-rows {args.max_rows}, "
                      f"pack={args.pack_repeats}, prune={args.prune_patterns}, "
                      f"dedup={args.dedup_patterns}", file=sys.stderr)

    tempo = args.tempo
    if tempo is not None and tempo != "auto":
        try:
            tempo = int(tempo)
        except ValueError:
            parser.error("--tempo must be an integer or 'auto'")
        if not GT_MIN_TEMPO <= tempo <= 0x7F:
            parser.error(f"--tempo must be {GT_MIN_TEMPO}..127 or 'auto' "
                         "(Goattracker reads 0 and 1 as funktempo, and masks "
                         "the value with $7F -- gplay.c:494 -- so higher "
                         "values cannot mean a faster tempo)")

    if not 1 <= args.max_rows <= GT_MAX_ROWS:
        parser.error(f"--max-rows must be between 1 and {GT_MAX_ROWS}")

    log = (lambda msg: None) if args.quiet else (lambda msg: print(msg, file=sys.stderr))

    try:
        sng = convert(args.sid_file, log=log, max_rows=args.max_rows,
                      terminate_patterns=args.terminate_patterns,
                      fmt=args.format, tempo=tempo,
                      dedup=args.dedup_patterns,
                      prune=args.prune_patterns,
                      pack=args.pack_repeats,
                      legal_restart=args.legal_restart,
                      silent_park=args.silent_park,
                      force_park=args.force_park,
                      regrid=args.regrid,
                      regrid_full_debt=args.regrid_full_debt,
                      regrid_per_play=args.regrid_per_play,
                      regrid_prepay=args.regrid_prepay,
                      regrid_park=args.regrid_park,
                      regrid_unshare_rest=args.regrid_unshare_rest,
                      regrid_phase=args.regrid_phase,
                      regrid_phase_passes=args.regrid_phase_passes,
                      regrid_passes_first=args.regrid_passes_first,
                      pass_fill=args.pass_fill,
                      regrid_floored=args.regrid_floored,
                      first_rows=args.first_rows,
                      regrid_park_shift=args.regrid_park_shift,
                      master_volume=args.master_volume,
                      pre_note_wave=args.pre_note_wave,
                      rest_wave_restart=args.rest_wave_restart,
                      rest_bounds_reseed=args.rest_bounds_reseed,
                      release_row=args.release_row,
                      pre_note_hr=args.pre_note_hr,
                      drum_pre_onset=args.drum_pre_onset,
                      slide_command=args.slide_command,
                      master_fade=args.master_fade,
                      master_fade_fetch_row=args.master_fade_fetch_row,
                      park_wave=args.park_wave,
                      keep_hard_restart=args.keep_hard_restart,
                      drum_sustain_gate_off=args.drum_sustain_gate_off,
                      release_held_stored_wave=args.release_held_stored_wave,
                      stored_wave_steps=args.stored_wave_steps,
                      past_table_vibrato=args.past_table_vibrato,
                      drum_long=args.drum_long,
                      drum_long_outlast=args.drum_long_outlast,
                      drum_fall_loop=args.drum_fall_loop,
                      drum_held=args.drum_held,
                      drum_split_tick=args.drum_split_tick,
                      wobble_copy_depth=args.wobble_copy_depth,
                      phase_split_over_passes=args.phase_split_over_passes,
                      drum_alt_fall=args.drum_alt_fall,
                      ilv_start_cutoff=args.ilv_start_cutoff,
                      drum_alt_sweep=args.drum_alt_sweep,
                      arp_gate_lattice=args.arp_gate_lattice,
                      pulse_phase_passes=args.pulse_phase_passes,
                      pulse_phase_thin=args.pulse_phase_thin,
                      pulse_phase_spare_laps=args.pulse_phase_spare_laps,
                      pulse_phase_lap_recut=args.pulse_phase_lap_recut,
                      pulse_carry=args.pulse_carry,
                      pulse_carry_stair=args.pulse_carry_stair,
                      pulse_dwell=args.pulse_dwell,
                      pulse_dwell_long=args.pulse_dwell_long,
                      pulse_dwell_cover=args.pulse_dwell_cover,
                      pulse_dwell_tail=args.pulse_dwell_tail,
                      pulse_dwell_tail_band=args.pulse_dwell_tail_band,
                      prev_class_after_dwell=args.prev_class_after_dwell,
                      pulse_lo_phase=args.pulse_lo_phase,
                      pulse_lo_run=args.pulse_lo_run,
                      tie_landing=args.tie_landing,
                      drum_two_row=args.drum_two_row,
                      filter_strike_lag=args.filter_strike_lag,
                      filter_priority=args.filter_priority,
                      row_schedule=args.row_schedule,
                      row_schedule_gap=args.row_schedule_gap,
                      tie_vibrato_delay=args.tie_vibrato_delay,
                      drum_note_fall=args.drum_note_fall,
                      gate_held_effects=args.gate_held_effects,
                      set_step_exact=args.set_step_exact,
                      pitch_seq_laps=args.pitch_seq_laps,
                      rest_park_twin=args.rest_park_twin,
                      skip_gate=args.skip_gate,
                      real_firstwave_instruments=real_firstwave_instruments,
                      gate_off_firstwave_instruments=(
                          gate_off_firstwave_instruments),
                      pulse_phase=args.pulse_phase,
                      pulse_tie_hold=args.pulse_tie_hold,
                      slides=args.slides, vibrato=args.vibrato,
                      effects=args.effects,
                      status_bit6=args.status_bit6,
                      rest_instrument=args.rest_instrument,
                      compact_instruments=args.compact_instruments,
                      drop_unnamed_instruments=args.drop_unnamed_instruments,
                      ilv_filter_routing=args.ilv_filter_routing,
                      wave_alternate=args.wave_alternate,
                      engine=args.engine,
                      fold_transpose=args.fold_transpose,
                      initial_instrument=args.initial_instrument,
                      sustain_exact=args.sustain_exact,
                      no_hard_restart=args.no_hard_restart,
                      wide_hard_restart=args.wide_hard_restart,
                      max_hard_restart=args.max_hard_restart,
                      row_hard_restart=args.row_hard_restart,
                      hard_restart_frames=args.hard_restart_frames,
                      no_test_restart=args.no_test_restart,
                      rest_keyoff=args.rest_keyoff,
                      rest_wave_silence=args.rest_wave_silence,
                      rest_program_stop=args.rest_program_stop,
                      rest_envelope_silence=args.rest_envelope_silence,
                      two_stage=args.two_stage,
                      voice_two_stage=args.voice_two_stage,
                      sfx_drum=args.sfx_drum,
                      sfx_drum_bandpass=args.sfx_drum_bandpass,
                      sfx_bandpass_share=args.sfx_bandpass_share,
                      sfx_drum_stage=args.sfx_drum_stage,
                      wave_program=args.wave_program,
                      vibrato_command=args.vibrato_command,
                      cut_release=args.cut_release,
                      tie=args.tie,
                      tie_restart=args.tie_restart,
                      aligned_firstwave=args.aligned_firstwave,
                      named_firstwave=args.named_firstwave,
                      testbit_firstwave=args.testbit_firstwave,
                      pitch_tie_phase=args.pitch_tie_phase,
                      pitch_lead_tie=args.pitch_lead_tie,
                      drum_gate_off=args.drum_gate_off,
                      drum_fall=args.drum_fall,
                      vibrato_onset=args.vibrato_onset,
                      vibrato_early_delay=args.vibrato_early_delay,
                      vibrato_round_up=args.vibrato_round_up,
                      vibrato_exact_speed=args.vibrato_exact_speed,
                      lfo_wave=args.lfo_wave,
                      call_pitch=args.call_pitch,
                      gate_swing=args.gate_swing,
                      gate_slide=args.gate_slide,
                      tie_pulse_restart=args.tie_pulse_restart,
                      tie_late_pitch=args.tie_late_pitch,
                      triangle_swing=args.triangle_swing,
                      swing_record_depth=args.swing_record_depth,
                      voice_arp=args.voice_arp,
                      unison_vibrato_phase=args.unison_vibrato_phase,
                      vibrato_hold=args.vibrato_hold,
                      triangle_loop=args.triangle_loop,
                      slide_tie_row=args.slide_tie_row,
                      pulse_resync=args.pulse_resync,
                      vibrato_resync=args.vibrato_resync,
                      vibrato_rows=args.vibrato_rows,
                      vibrato_phase=args.vibrato_phase,
                      prev_class_firstwave=args.prev_class_firstwave,
                      rest_late_keyoff=args.rest_late_keyoff,
                      ilv_filter_resume=args.ilv_filter_resume,
                      pitch_seq=args.pitch_seq,
                      arpeggio=args.arpeggio,
                      arpeggio_default=args.arpeggio_default,
                      filters=args.filters,
                      pulse=args.pulse)
    except (SidFormatError, UnsupportedSidError, ConversionAbort) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    out_path = args.output or _default_output(args.sid_file)
    with open(out_path, "wb") as f:
        f.write(sng)

    print(f"Wrote {out_path} ({len(sng)} bytes)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

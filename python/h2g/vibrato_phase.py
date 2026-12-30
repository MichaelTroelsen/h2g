"""The classic vibrato's free-running counter phase, one instrument clone a note.

The classic `$78/$07` player steps a per-voice triangle (counter and direction)
once a frame and nothing resets it at a note (`unison_vibrato`, `goatwriter.
vibrato`, "Phase"): the swing a note shows from its first active frame is
wherever the voice's history left the triangle, so a pattern replayed later
swings the other way round. Goattracker's `vibtime` restarts at every pitch
write (player.s `mt_wavenote`, gplay.c:723), so every note of a held-vibrato
program (`vibrato_hold`) swings in ONE phase, and the same file's notes hit
the original's phase on about one note in eight. Measured on ACE_II voice 0
(60 s, 92 vibrating notes; `vibrato_hold` forced; figures historical, C:/t/
ace-ii-free-running-vibrato-phase): `depth` .52 -> 1.06, but `tiefr` .749 ->
.673 and `cents` .9575 -> .922. Substituting the ORIGINAL's offsets for those
notes in ours (a stub PSID overriding voice 0's frequency; the oracle) gives
`tiefr` .934, `cents` .981: the loss is the phase, and the whole of it.

**What the original does.** ACE_II `$E218`: counter `$E000,X`, direction
`$E02F,X`, bound `$E003,X` (the record's byte & $78 >> 3), stepped once a frame
by the update `unison_vibrato.step` carries, on every frame whose record has
a vibrato byte EXCEPT a note-fetch frame. The offset is written only from a
note's age 4 (`$E289 LDA $E587,X / CMP #$04 / BCC`): the note sounds flat on
frames 0-3 and from frame 4 sits at `(counter - bound/2)` depths about the
note. The fetch frames are the play routine's row clock, which this module
runs: `DEC outer / BPL / LDA #skip / STA outer / JMP` then the speed gate, and
a fetch where `outer != 0` and the speed counter holds its reload
(`arpeggio._pitch_seq_outer_flat_clock` reads the same shape). The first play
call is the new-song call, which runs none of it; with the cells' own bytes
that reproduces `(8 * r + 1) // 3 + 2`, the frame of row `r`'s fetch, for all
300 rows tried and the 107 voice-0 attacks of the first 60 s; and the counter
walk then reproduces the measured offsets of 59 of the first 60 vibrating
notes (the 60th is a note cut short by the next, whose window the check
mistook).

**What can be emitted.** A note's program is its record's wavetable program
(`vibrato_hold._program`) with, from frame 4:

* `n` ZERO-SPEED `$F4`s on free calls before it, each stepping `vibtime` and
  moving nothing (`mt_effect_4` clears the speed's high byte, the right byte is
  the speed): `vibtime` then walks the direction sequence `U U D.. U..` from its
  `n`-th element, and the sequence is periodic after two elements, so `n` in
  0 .. 2 * bound - 1 reaches every rotation of the original's triangle;
* one `$F1`/`$F2` (a one-step portamento of the note-relative speed, twice the
  shift for two steps) on the call of frame 4: the offset the original is
  already at when it starts to show (`A`, -2 .. 2 depths);
* then the held program's `$F4` on every frame from frame 5, in the record's
  shared loop (`vibrato_hold._held_rows`).

`n` and `A` follow from the original's offsets by one search each, and a note's
class `(record, n, A)` is the whole of what its program differs in.

**Where the room goes.** The wavetable is 255 rows and ACE_II's is 126 of them
before this pass. A class's program cannot be one instrument per class (the
record's first rows, its events and `n` nulls, are 7 - 15 rows each, 38 classes
in the first minute alone: 361 rows measured, the budget 129). So the program is
SPLIT at the pattern's second row, the first call `CMD_SETWAVEPTR` can name:

* a BASE clone of the record, one per `(record, STEM_NULLS or 0)` and shared by
  every record whose events are the same rows, runs the record's events and the
  nulls that fit before that call;
* the note's SECOND pattern row carries `CMD_SETWAVEPTR chain`, which takes the
  pointer at its tick 0 (gplay.c:437, player.s `mt_tick0_8`) -- program time
  `row calls - 1`, the note's call 0 running no wavetable row -- to the class's
  CHAIN: the rest of the nulls, the move, a jump into the record's shared loop;
* chains of one loop share their longest common row suffix that runs from the
  same call (`share`), and the classes are taken by frames covered per row.

A note of a class that is left, or whose second row is a fetch or carries a
command, keeps its record's per-call instrument vibrato, byte for byte. The
note rows of a taken class name the base clone; a clone stays the instrument
across rests (`respell`) and the next note that names nothing names the base
it played under, in a copy of its pattern where the pattern before left a
clone live. Patterns are copied once per orderlist position that needs a
distinct set of rows, as the chorus pass copies them, and only the first lap of
an orderlist is walked -- the second lap of a looping tune meets the triangle
in other phases, which no fixed pattern copy can name. ACE_II's lap is 313 s,
and is written out twice for it (`settle_laps`).

Measured, ACE_II `-t 180 --presets --sound`, forced on (historical, C:/t/ace-ii-
free-running-vibrato-phase; the shipped values in brackets): `depth` 1.05
(.52), `travel` .93 (.62), `bend` .94 (.73), `tiefr` 89% (81%), `cents` 97%
(96%), `aud` .9468 (.9451); `vib` falls 1.00 -> 0.97. 412 of 602 vibrating
notes (216 of the 351 in the first 180 s) are in the original's phase; the rest
keep the per-call vibrato. The pass reads the classic update whose row clock is
two counted gates and whose swing waits for age 4: ACE_II and Saboteur_II
(Saboteur_II: `bend` .66 -> .81, `travel` .70 -> .78, nothing else beyond
+-0.001).

**Early classes: the duration-gated update** (Zoolook; `_duration_gate`,
`EARLY_VERIFIED`). Its swing is gated on the note's LENGTH (`$4263 LDA $44C7,X /
AND #$1F / CMP #$03 / BCC`), not its age, so the first update after the fetch
frame already shows it: `first` = 1, where the age gate's is 4 (`note_phases`
carries it per note, `classify` reads the offsets from it). Frame 1 is ahead of
the note's second pattern row (a row of 10-11 frames is call 30-32 at -S3), so the
chain a second row starts cannot carry the phase: a class is the note's own
INSTRUMENT, a copy of the record whose program is the record's events, the
swing's offset on frame 1 (a `$F1`/`$F2` of up to two depths, `A`) and a jump
into a shared EXPLICIT triangle -- `bound` ups and `bound` downs of one depth,
a frame each and a delay row between (`early_loop`), entered at the row of the
note's phase (`cycle_rotation`, no `vibtime`, so no free calls to find). A
record whose program has a row after frame 1 (Zoolook's byte `$1A` record, which re-gates
at call 15) has the loop's steps unrolled in the class up to that frame, its
rows there naming no note (`early_rows`); a note whose next fetch is a tie
(`EARLY_SKIP_TIED`) keeps the record's own vibrato. A frame of `m = 2` calls is the step and a null step (`_loop_wait`);
`m = 1` has no call to spare:
`h2g.vibrato_s1` lays Sanxion's (`EARLY_ONE_CALL_VERIFIED`).

**Delta: `-S2`, every subtune, `$6x/$7x` fetches** (`ALL_SUBTUNES_VERIFIED`,
`continue_stalls`, `record_reserve`). Delta is the duration-gated update at two
calls a frame (`EARLY_MIN_MULTIPLIER`), on 13 subtunes whose classes
`(record, rotation, move)` are the same everywhere, so one pass names them all.
Its note fetch tests `status & $60 == $60` before the rest test
(`detect.STATUS_CONTINUE_SHAPE`): a `$6x/$7x` status byte is a fetch frame, on
which the update steps no counter, that writes no note, and the converted
pattern holds it as a hold row like any other. `det.continue_stalls` says which
rows of each track are such events (`convert_patterns`' `event_rows`, read
before the prune renumbers them); the model leaves the counter where it is
on those frames, which is the difference between 1761 and 3595 of subtune 12's
steps agreeing with the original's. The 62 instrument records are spent on
classes first, and 16 of them filled the table so that the three clones
`prev_class_firstwave` makes afterwards were never built: voice 1's note
starts then wrote the wrong waveform (`wave` 100% -> 98%). `convert` counts
what that pass would make and leaves that many free (`det.record_reserve`).
Measured, `-t 180 --presets --sound`, `vibrato_phase` on Delta alone
(historical, v0.5.736, C:/t/aud-gap-delta-13-r2): the start subtune `aud`
.9558 -> .9563, subtune 12 (page Delta_13) .9585 -> .9604, `bend` .72 -> .97,
`travel` .76 -> .98; `depth` overshoots 0.85 -> 1.06, since the class's step
is the gap above the note and the player's the gap below (`ABSOLUTE_DEPTH`
needs one pitch, and Delta's lead plays many).

**A frame-1 row that writes keeps its call** (`early_rows`). The record's own
row on frame 1 (call `m`: Hubbard's second waveform) and the class's swing move
both want call `m`. A packed `-S3` note's first call is the first, second or
last of its sample group (a fetch on call `7 r + c` of a clock of three-call
groups: Knucklebusters' rows are seven calls), so the call after `m` is the NEXT
group for one note in three, and the class used to put the row there: five of
Knucklebusters' 18 notes of class `(19, 4, 1)` wrote WF `$43` (pulse + sync) a
frame late, the sync run 4 frames for the original's 5 (packed `-a1 -m3` voice 0
frames 4487, 4851; voice 1 frames 8690, 8850, 8869), `sync` .9750 -> .9716 and
`ctrl` .9867 -> .9860 under forced `vibrato_phase`. A row that writes a
different byte now keeps call `m` and the move takes the next free call, which
is the group after for the same one note in three: the swing shows a frame late
there instead of the row. A row that writes the byte already in force (`41, no
note` after `41`, Zoolook's, Chain_Reaction's and Thanatos' second row, the row
a one-call gap becomes) is invisible either way and still goes after the move.
Measured, `-t 180 --presets --sound` (historical, C:/t/knucklebusters-phased-
clone-sync-frame-late, v0.5.691): Knucklebusters forced `sync` .9750 -> .9750,
`ctrl` .9867 -> .9867 (the shipped values; the unpatched force read .9716 and
.9860), `bend` .609 -> .637 (.639 unpatched), `travel` .589 -> .610 unchanged;
Deep_Strike `wave` .9920 -> .9932, `aud` +.0004; Thanatos `aud` +.0001, `loud`
-.0000. Writing every row first instead moved Zoolook, Chain_Reaction and
Dragons_Lair_Part_II as well and cost them `bend` .822 -> .814, .776 -> .765 and
.635 -> .631, for no column in return. The swing move still cannot be right in
all three call phases: it and the row both belong to the call every group
shares, and only one of them can have it
(tests/test_vibrato_phase_early_event_call.py).

**A lap shorter than the window** (`unroll_laps`, `INIT_CALLS_PLAYER`,
`EARLY_TIED_VERIFIED`). Delta_Mix-E-Load_loader (`-S10`, duration gate 1) is a
64-row loop of 211 frames: two vibrating notes a lap, each held 32 rows and tied
for 32 more, and the counter state a lap starts on repeats only every 20 laps
(a full 6502 run of the original over 96 laps, `-S10` clock of outer 10, inner
3 frames a row), so the pass that walks the FIRST lap named two notes of 86 in
the window and, both being tied, none. Three changes, each read off the player:
the PSID init `JSR`s the player's entry (`$CCEE JSR $C012`), so one ordinary
update has stepped the row clock and the counters of the voices on a vibrato
record before the first play call (`_init_entry_call`, `_precall`,
`precall_state`: cells (9, 0, 3, 10) and counters (1, 2, 0) where the image
holds (10, 1) and (2, 3, 0)); the orderlists are laid out lap by lap until the
lap-start state (the clock's gates and each voice's counter and direction)
repeats, `pre + period` laps with the restart on lap `pre` (`unroll_laps`:
20 laps here, so the whole tune and not only the first 180 s is in phase),
and a note whose next fetch is a tie is phased where the file is in
`EARLY_TIED_VERIFIED` -- the first segment is exact (0 of 105 frames over 20
cents of the original on laps 0 and 5), the second keeps the loop but not the
original's phase: the original resumes at its counter's offset after one
stalled frame, ours at the base the tie's `CMD_TONEPORTA` reset it to, so the
swing's centre sits a few depths off and `tiefr` stops at 48%. The tie row
names the note's clone (`TIE_KEEPS_CLONE`: the record it named ran its own
per-call vibrato over the loop for the whole segment, `bend` .94 -> .92, `vib`
.98 -> 1.09 with the clone left out) and the swing step is the player's own
(`ABSOLUTE_DEPTH`, `depth_unit`: the gap below the note over the shift, 125
and 19 here, where Goattracker's note-relative step is the gap above, 132: the
`depth` 1.05 that `vibrato_hold` was thought to own). Measured, `-t 180
--presets --sound`, `vibrato_phase` on for that file (historical,
C:/t/delta-mix-lap-unroll-bend-trade, v0.5.728; `vibrato_hold` adds nothing
to it): `aud` .9348 -> .9385, `cents` 90 -> 98%, `tiefr` 19 -> 48%, `tie` 1.37
-> .99, `bend` .942 -> .987, `travel` 1.04 -> .99, `vib` .981 -> .985, `depth`
.993 -> 1.000, `loud` unchanged; the sound lag 107 -> 110 ms is the one figure
that moved the wrong way (tests/test_vibrato_phase_tie_depth.py). The counter model agrees with the
6502 on 4184 of 4184 steps of the 40 notes (8996 of 8996 over the 86 of 43
laps) -- tests/test_vibrato_phase_short_lap.py. The clone cost is 16 of the 62
instruments and 192 of 255 wavetable rows, and the file grows from 1145 to
5648 bytes (16 pattern copies of 64 rows).

**The tied segment as a class of its own** (`TIE_CHAINS`, `tie_chains`,
`EARLY_TIED_VERIFIED`). The segment after the tie kept the loop but not the
phase, and the cause is the tie row's `CMD_TONEPORTA` (data 0): it stays the
voice's command until a row with none runs its tick 0 (`CMD_SETWAVEPTR` does
not clear it, gplay.c:436-444, where `CMD_DONOTHING`'s `command = 0` is
line 407), and every call that runs no wavetable command
ends in the tick-N effect that sets the frequency to the note (gplay.c:805-813;
player.s `mt_effect_3` with speed 0). The clone's loop therefore shows nothing
until the row after the tie (frames 1-3), and then swings about the base from
whatever cycle row it had reached, where the original's counter resumes at
its offset one stalled frame after the fetch. `note_phases` reads the segment
(`tie2`: the same counter, its offsets from the tie's fetch to the next
fetch) where the two rows after the tie are free, and the second of them
carries a `CMD_SETWAVEPTR` to a chain of the class `(record, rotation, A)`: a
waveform row on note +0 (the base: the segment's own pitch is under the
reset until then), the move to the original's offset on the frame the move
shows on (`classify` with that frame as `first`, a `$F1`/`$F2` of up to two
depths), the delay to the same call of the next frame and a jump into the
record's shared loop at the cycle row of the original's next step. A frame
holds one step, so the chain is right whatever call of its frame it starts on;
only the frame the move shows on depends on the row's call, which the frame
fit gives (`ROW` calls a row from a first row on call `c0` of its frame, the
one `c0` of ten whose `(ROW * i + c0) // m` is the frame the original fetches
row `i` on for all 1300 rows read: 2, because the original's extra frames fall
elsewhere than a flat 3.3 a row; the fit anchors the row's gate rise, which the
wavetable's first row writes on the call after the row's tick 0, siddump of
the packed song at one call a frame: `$40` at call 61, `$41` at 62 on voice 1,
so the chain's re-base runs one call before the anchor and the move on it).
Eight chains a record (the eight cycle positions), 16 in all, 60 wavetable rows
(252 of 255), and 26 pattern copies (the file grows from 5648 to 7804 bytes).
Measured, `-t 180 --presets --sound` (historical, C:/t/delta-mix-tied-segment-
phase-class, v0.5.729): `aud` .9385 -> .9392, `cents` 98.4 -> 99.9%, `tiefr`
48 -> 96%, `travel` .988 -> .989, `vib` .985 -> 1.002 (`reversal_ratio`),
`loud` .9726 -> .9728; the second segment's frames over 20 cents of the
original 3118 -> 283 (voice 1) and 1669 -> 194 (voice 0) of 4558, the rest
being the frames before the chain lands and the lap the window cuts. `bend`
.9868 -> .9862, `tie` .9944 -> .9931 and `slides` 15443 -> 15425 (the
original's 15624) are the one thing that moved the wrong way: the landing frame
shows no change where the old loop's wrong value happens to be the new one
(21 of the 86 landings), and the frames before it stay flat or off exactly as
before. Tried and rejected: a small portamento speed on the tie row (the loop
then shows through, the chain can land on the row after the tie), `aud` .9393
but `bend` 1.031, `tie` .874 and `slides` 15948 (the pull is a change on every
call); the pointer on the row after the tie with the instant portamento (the
reset runs under the chain: nothing shows for the segment).
(tests/test_vibrato_phase_tie_chain.py).

**Lightforce (-S2) and W_A_R_Preview (-S4)** are the duration-gated update
too, and the model's counter and direction equal the traced cells on every
frame of each lap on all three voices (`$F0B0/$F0B6`, `$0CFD/$0D37`; 21728 and
8928 frames). Lightforce's writer leaves room for two classes (6 of 234 notes):
its duplicate programs written once (`SHARE_EARLY_VERIFIED`) leave room for 20,
150 notes, the other 84 being 20 whose next fetch is a tie and 64 with no class
laid (offsets of three depths, or no wavetable row). The Preview's counter read
was declined by its `LDX $0D21` clear loop (`CELL_INDEX_VERIFIED`); 23 of 48,
12 tied, 13 with no class. `-t 180 --presets --sound`, forced on (historical,
C:/t/vibrato-phase-lightforce-w-a-r-preview): Lightforce `aud` .9565 -> .9571,
`bend` .78 -> .97, `depth` .82 -> 1.03, `travel` .94 -> .99, `wave` .9998 ->
.9992 (20 classes leave `prev_class_firstwave` 4 of its 8 clones;
`RESERVE_VERIFIED` would return them and cost the classes four); at `-t 600`
`aud` .9475 -> .9485. The Preview is a trade: `travel` .87 -> .91, `bend` 1.14
-> 1.11, `tie` .97 -> .98, `aud` .9615 -> .9588, and its later laps swing in
the first lap's phases (the counter state never repeats a lap apart).

**The length gate** (`_min_wait`): the update writes its swing only while the
row's stored length (`wait`, rows - 1) is at least the gate's operand (`$C253
LDA $C4A3,X / AND #$1F / CMP #$03 / BCC` skips the multiply that fills the
frequency cell), so a row of fewer than gate + 1 rows keeps the base pitch its
fetch wrote and shows no swing, while the counter still steps. `note_phases`
leaves such a row out (`rows` per note says how many it spans); Deep_Strike
has four, Sanxion (-S1, `h2g.vibrato_s1`) 273 of two rows.

Three corrections the dialect needed, measured against siddump of Zoolook
(`fidelity.py -t 180`, v0.5.685; historical, C:/t/listen-r2-zoolook):

* **The new-song call is no update** (`note_phases` counted frame 0 of the
  voices' history). A file whose initial instrument carries a vibrato byte
  stepped the counter once too often: every note of Zoolook's first 4621
  frames sat one step ahead (5306 of 6118 direction signs agreed over 568
  notes), and with the call left out 6118 of 6118. The age-gated pass reads it
  too: Saboteur_II (`vibrato_phase` is in its preset) moves, `tiefr` 83.7 ->
  84.4%, `travel` .776 -> .790, `bend` .805 -> .821, `cents` +0.1 pp, `aud`
  +0.0001, `wave` -0.0001; ACE_II and Trans-Atlantic are unchanged byte for
  byte, and forced on IK_plus it reads `cents` 92.5 -> 94.0%, `travel` .977
  -> .997, `aud` +0.0002, `loud` -0.0003.
* **The voices start on the new-song call's instrument, not the array's
  image** (`_start_instrument`; Chain_Reaction, whose first fetch is call 2).
  The call stores one index into every voice's cell (`$0830 LDA #$1B / STA
  $0D0C,X`, `Detection.init_instrument`) where the file image holds whatever
  the ripper last played (records 19, 9, 22, two of them with a vibrato byte);
  the update on call 1, the call before the first fetch, steps the counter
  only for a record that has one. The image made every note of Chain_Reaction
  one step ahead (5306 of 6118 traced direction signs; 6118 of 6118 read off
  the store), and with the early gate open on it `vibrato_phase` forced reads
  `tiefr` 81.7 -> 87.9%, `cents` 92.8 -> 94.9%, `tie` 0.865 -> 0.934, `travel`
  .733 -> .847, `bend` .733 -> .776, `depth` .613 -> .662, `aud` -0.0004 (the
  image's reading: `tiefr` 84.4%, `cents` 92.1%, `aud` -0.0005), `wave` -0.0009
  (historical, `-t 180 --presets --sound`, v0.5.687, C:/t/chain-reaction-
  duration-gate-startup-call).
* **A class costs an instrument, and the 62 are shared** with the
  previous-class firstwave clones (`prev_class_firstwave`, second build), which
  are made most-used first up to the same limit: Zoolook's 62 are full without
  this pass (23 clones) and with three classes it makes 20 (seven: 16). The classes
  go in most-frames-per-row first until the instruments or the wavetable run
  out; `EARLY_MAX_CLONES` (its comment) is a cap, None by default.

Measured, Zoolook `-t 180 --presets --sound`, `vibrato_phase` forced, three
classes (v0.5.685; historical): `tiefr` 85.1 -> 90.7%, `cents` 93.7 -> 96.1%,
`tie` 0.864 -> 0.924, `depth` 0.61 -> 0.66, `travel` 0.63 -> 0.71, `bend`
0.667 -> 0.682, `aud` 0.9067 -> 0.9097, `loud` 0.9694 -> 0.9703; `wave` 99.43
-> 99.35% (the displaced firstwave clones). 223 of the 568 vibrating notes are
taken (the rest are tied, in a repeat whose plays name different classes, or
of the records left out).

**A record that re-gates after frame 1** (`early_rows`; Zoolook's byte `$1A`
record: wave `$11`, `$40` on call 3, `$11` again on call 15, 143 notes and 42%
of the original's pitch travel) was left out. Its class program now unrolls
the loop's steps, one `$F1`/`$F2` of one depth a frame in the class's phase,
up to the frame of its last row and enters the shared loop there
(`early_after`); the rows after frame 1 keep their call and name no note, the
step of their frame going one call after. Naming no note matters: siddump of
the original shows the pitch running on across its re-gate (frame 5), while a
note row re-bases `cptr->freq` on the note (gplay.c:717-726). A row moved one
call after its own read seven gate rises a frame late (`onset_timing`).
Measured, Zoolook `-t 180 --presets --sound` (v0.5.686; historical, C:/t/
zoolook-early-rows-regate-record-1a), 5 classes against the shipped 3: `tiefr`
90.7 -> 92.3%, `tie` 0.923 -> 0.940, `travel` 0.709 -> 0.775, `bend` 0.682
-> 0.822, `depth` 0.66 -> 1.05, `cents` 96.1 -> 96.9%, `aud` +0.0005, `loud`
+0.0001, `wave` 99.35 -> 99.27% (the displaced firstwave clones), `gate` and
`onset` unchanged. A sixth class fills the wavetable (253 of 255 rows) and
costs `gate` 98.6 -> 98.4%, `onset` 1.00 -> 0.89.

**At -S1** (`multiplier == 1`; Trans-Atlantic_Balloon_Challenge, whose clock
`_clock_cells` reads: outer 109, inner 2, three frames a row, the outer gate
skipping one call in 113) the packed player runs one call a frame, a wavetable
command row takes the whole call, and the zero-speed steps of the multispeed
design have no free calls to sit on (the row is three calls, the swing starts
on the fifth). The class is then `(record, j, A)`: `j` the row of an explicit
cycle (`bound` `$F1` ups, `bound` `$F2` downs, one depth each, no `vibtime`)
the chain jumps into (`cycle_rotation`), `A` the move on frame 4 as before.
Two things follow from the call being the program's:

* a program that loops past its note starves the pattern effect of whatever
  follows: Trans-Atlantic voice 0's tied notes slide on their rest rows, and
  an endless program held 11897 where the original slid 10000 -> 11380 (the
  held-vibrato probe, `vibrato_hold` forced at -S1: `cents` .973 -> .885,
  voices 0 and 1 `$0879`, 817 and 784 of 1249 frames over 50 cents). A next
  NOTE row that is no tie restarts the wavetable and ends the program by
  itself (stopping it on the row before cost a short note its last three
  frames: travel .64 against .79 without); where a pitch command sits on or
  between the note's rows and that next note, the program is stopped,
  `CMD_SETWAVEPTR 0`, on the row before it, which must be a free row two or
  more after the note's, and a note that needs the stop and cannot have it
  keeps the record's per-call vibrato;
* a note with a pitch command on any of its rows is left out (`note_phases(
  slides=True)`), and the record-level held program (`vibrato_hold`) stays
  multispeed-only for the same reason.

Not recovered: a tied note's slide and vibrato cannot both run on one call at
-S1, so the original's vibrato under a slide stays unsounded.

**Gate 3 and the slide record** (`GATE3_VERIFIED`: Nemesis_the_Warlock, -S1).
The update is the classic one with `LDA $E6D7,X / CMP #$03 / BCC` for its age
gate, so the swing first shows on frame 3 (siddump of the original, voice 2's
`$0C0A` notes: 1736 1400 then 1360 or 1408 or 1384 on frames 1-3, where our slide
alone reads 1384, and from frame 4 on `base`, `base + 24`, `base`, `base - 24`
rotated by the voice's history; the model's direction signs agree with the
trace on 7272 of 7282 frames (frames 5-23 of the notes the trace holds, v0.5.726,
historical). Three things kept the pass from reading it:

* the record's own program (`$0C0A`: `65 00`, three `$F2` slide rows, `65 00`
  on frame 4, stop; `$14A9`: two absolute-note rows and a `65 00`) has pitch
  commands and a re-base, which every record the pass took was without. The
  rows are events and keep their calls; a `+0` waveform row after a slide or an
  absolute-note row re-bases the note and keeps its `+0` (`_kept_events`,
  `slides`), where it is otherwise written "no note". The class is read from
  the call after the record's last row, `rec_first` (frame 5 of `$0C0A`), per
  record and not the gate's: the re-base takes frame 4's call, so that one
  frame sits at offset 0 where the original's is 0 or +-1 (a wavetable row
  cannot move and re-base in one call);
* the copies pass `MAX_PATTERNS` (116 copies on 127 patterns, 243 against 208
  with 114 of the sources left unplayed afterwards). The pass used to decline.
  An orderlist byte from `$D0` up is a command, so the copies take the slots of
  the patterns they leave unplayed (`REUSE_SLOTS`) and, where even that does
  not fit, only the notes before a cutoff frame are phased, the cutoff taken
  back a tenth of the lap at a time (`TRIM_TO_FIT`);
* the wavetable's room: 29 classes at four rows each do not fit with a stem
  per base clone. A base clone runs the record's own rows (`own_base`: with the
  instrument vibrato off in the clone and no null steps, the record's rows
  before the second row's pointer set are what the stem would lay, and the set
  always takes effect) and a one-depth move that is the cycle's own step before
  its entry row is no row (`folded`): the chain jumps to row `j - 1`. Both are
  `COMPACT`, and both are read for the files `GATE3_VERIFIED` names only.

Measured, Nemesis `-t 180 --presets --sound`, `vibrato_phase` on (v0.5.726 +
this change; historical; C:/t/nemesis-vibrato-phase-m1): `aud` .9615 -> .9655,
`cents` .9288 -> .9842, `tiefr` .7877 -> .9418, `bend` .79 -> .96, `travel`
.83 -> .99, `depth` 1.057 -> 1.060 (away from 1), 999 of 1273 vibrating notes
(357 of 447 in the first 9000 frames) in the original's phase, 385 of 480
traced vibrating notes in the exact triangle from frame 5 to two frames before
the next note (70 without).

**The second row of a scheduled song** (`own_rows`, `det.rows_scheduled`; above
-S1). `row_schedule_gap` lays each row at the player's own length, so a note's
second row falls 6 or 9 calls after the first and never the mean 8: a class is
then keyed by that call as well. The chain is laid from the shorter row's call
to the longer's and on, and the class of the longer row enters it there
(`derive`), so the two cost one row more than one did. ACE_II, 180 s: `aud`
.9545 with every chain on call 7, .9587 with each on its own (v0.5.760 tree).

**The second row's own call** (`OWN_ROW_CLOCK`, `our_row_starts`; Nemesis, -S1).
The first version put every chain on the song's `t_row` (a row's calls less
one) and left 2 of 40 `$0B09` notes at `-32 -368 -384 -400` on frames 1-4 where
the original reads frame 4 = 0 or +-25..39. The re-grid (`regrid_phase`)
gives some rows an extra call, so the second pattern row of a note whose FIRST
row is lengthened falls on call 4 and not 3: the base clone had already run the
record's third slide (`$F2 $07`, -16) on frame 3 and the chain, which begins
with a copy of that row for the usual call 3, ran it again on frame 4. Traced
on the packed song: the two notes are original frames 131 and 389, the ones
`our_row_starts` gives a 5-call first row (34 of Nemesis' 1273 notes; 5 of
the 7 notes in the first 400 frames are 4, and the original's own grid, which
the re-grid only approximates, names a third one, 260, that ours puts on 4).
`our_row_starts` is gplay.c's tick counter over the three orderlists: a row's
tick 0 runs its `CMD_SETTEMPO`, the next call reloads from the tempo of that
moment (a later voice of the call that set it sees it, an earlier one does
not) and the row ends `T + 1` calls on. Each note's chain is then laid from
its own call (`trow`, the fourth element of the class key); a class whose
chain an allocated one already runs from that call takes that chain's row
(`derive`), so a lengthened row costs no wavetable room where the chain it
joins is allocated (the wavetable is 254 of 255 rows), and `share` compares
the calls a chain begins on. Nemesis only (`OWN_CLOCK_VERIFIED`): extended to
every file at -S1, IK_plus (`travel` .9918 -> .9882) and Trans-Atlantic (`bend`
+.0005, `aud` -.00007) move and neither gains (v0.5.727, historical,
C:/t/nemesis-vibrato-phase-frame4-dip). Measured, Nemesis `-t 180 --presets
--sound` with `vibrato_phase` on: `aud` .9615 -> .9653, `cents` .9288 -> .9875,
`tiefr` .788 -> .950, `bend` .79 -> .96, `travel` .83 -> .99; 923 of 1273
vibrating notes (353 of 447 in the first 9000 frames) in the original's phase,
no `$0B09` note at -400 on frame 4.

**The digi dialect** (`DIGI_VERIFIED`: Pygmies_Revenge, -S1). The update at
`$1247` is the classic all-absolute one and its age gate `$12C4 LDA $1694,X /
CMP #4 / BCC` is `FIRST_ACTIVE`'s (the swing first shows on frame 4 after a
fetch in siddump of the original), but four things kept `note_phases` empty:

* `track_voices` is 4, the sample channel, though `$166F` is 2 and the update
  runs for three voices (`_counter_cells`);
* the clock's cells are read off an init that runs `SEI`, `LDA $DD0D` (the
  interrupt acknowledge) and `CLI`, which `arpeggio._init_cells` declines
  (`_init_run` runs it on a copy with those no-ops, only before an `LDA
  #imm`): outer 0, inner 0, three working calls a row, the outer gate's skip
  3 patched into the `LDA #skip` operand at `$107A`;
* a voice's first event may select instrument 0 (`$80 00`), which the blob
  cannot say: voice 1 of Pygmies_Revenge holds record 0 (no vibrato byte) from
  its first fetch, where the new-song call left it on record 15 (byte `$22`),
  so a model that kept record 15 stepped the counter 16 times the player did
  not and every later note of the voice was a phase out;
* `$83 b d` gives the event vibrato byte `b` after `d + 1` frames of the
  `$1684,X` countdown (`$1681,X` is zeroed at every fetch, read before the
  record's byte); the blob carries neither, and such a note is left to its
  record's own vibrato. Its steps are still walked.

`_digi_rows` reads the original's events (`$80` instrument, `$82`/`$83`
two-operand commands, `$C0`+ duration, `$81` end) along the orderlist's first
lap and `note_phases` takes each row's record and override from them, after
checking that the fetch rows agree with the blob's. With these the model's
counter and direction equal the traced cells on every frame of the lap (14848
frames on each of the three voices; v0.5.698, historical).

**A gate the play routine enters** (`_entry_clock`, `READ_ENTRY_GATE`). Eight
players return on every (O + 1)-th frame before the speed counter, the fetch
and the update alike (the routine is quoted at `READ_ENTRY_GATE`), so the
triangle steps once a PASSING call and the chip holds the pitch over the gated
frame. The model counts those ("ticks"), and with it the counter and direction
equal the traced cells on every frame of 180 s on all three voices of Formula_1_
Simulator, Kentilla, Bump_Set_Spike, International_Karate, Proteus and Warhawk
(v0.5.743, historical). The update is the duration-gated one, so a class is an
early class, laid on a `TickGrid`: a tick is `m * (O + 1) / O` of our calls,
8 for Warhawk and Proteus, 11 for Kentilla and International_Karate, 5 for
Las_Vegas_Video_Poker, and a pattern of 2 and 3 for Formula_1_Simulator and 3,
3 and 4 for Bump_Set_Spike. The room is the songs' own duplicate programs
(`share_programs`), and a repeated pattern is written out so that each play
names its classes (`unroll_repeats`).

Out of reach: Mozart's update dwells (`_counter_cells`).

Measured, `-t 180 --presets --sound`, `vibrato_phase` forced on the seven
(historical, v0.5.743, C:/t/vibrato-phase-behind-an-outer-gate): Warhawk `aud`
.9322 -> .9336, `cents` .913 -> .937, `depth` .78 -> .96; Proteus `aud` .9393 ->
.9406, `tiefr` .92 -> .99, `travel` .93 -> 1.00. Kentilla (+.0026) and
Las_Vegas_Video_Poker (+.0016) gain `aud` and lose printed columns (`tie` 1.00
-> 1.06; `bend` .97 -> 1.07), and Formula_1_Simulator (-.0016), International_
Karate (-.0006) and Bump_Set_Spike (-.0002) lose `aud`, though the vibrating
voice's mean pitch error falls 7.7 -> 1.7 cents and 11.9 -> 2.4 on the first
and the last. The step is the gap above the note where the player's is the gap
below (`$C1FF`), 1.06 times too deep, as Delta's is.

**The room, and the passes behind the first** (`_phase_entry_room`,
`ENTRY_ROOM_VERIFIED`). Bump_Set_Spike's table was full, its bounds are held by
no explicit cycle of its grid's three ticks, and voice 2's loop comes back two
steps of a cycle of six on, so the classes of the first pass were wrong in the
two after it. Its programs in the rows they need, `held_stair`'s loop for what
the explicit ones leave and three passes written out: frames of voice 2 within
10 cents, over ten minutes, .556 -> .910 (historical, v0.5.764 and the change).

**Thrust: two play flags behind the gate** (`READ_PLAY_FLAGS`,
`_ENTRY_PLAY_FLAGS`; `EntryClock.flags`). Its `$0820`/`$0821` test stands where
the others have the new-song `BIT`, and has no new-song path. With it read, the
model holds the traced counter and direction on 24294 of 24294 frames of 180 s
(v0.5.745, historical, C:/t/thrust-frame-stepped-classic-vibrato). Two things
kept the pass from Thrust besides the clock:

* the table was full, 251 of 255 rows without its duplicates. `fit_programs`
  says the same programs in 136 (`goatwriter.held_stair`, "The room"): the
  packed song's registers are equal on every one of 63007 calls;
* its ticks are 3, 3 and 4 calls, so an explicit loop holds only a cycle of a
  multiple of three ticks (bound 6), at 25 rows. The classes are laid on `$F4`
  instead (`held`, `held_stair`, "The stair"): 8 rows a loop, any bound, and
  the rests inside the opening's held chord stall the triangle as the player's
  fetch does.

A next note that carries `CMD_VIBRATO 00` (the duration gate's damping) is no
tie, and does not leave the note before it out. Measured, `-t 180 --presets
--sound`, `vibrato_phase` forced on (v0.5.745, historical): 108 of 157 notes in
phase, `aud` .9227 -> .9284, `cents` .730 -> .885, `tiefr` 64 -> 80%, `depth`
.71 -> 1.06, `travel` .81 -> 1.06, `bend` 2.25 -> 0.89, `slides` 5459 -> 3368
(the original's 3214); no printed column fell. The 62 instruments and the table
(253 rows) are both full; record `$33` (912 ticks of the window at three
eighths of a semitone) is what is left out.

**Rows of a scheduled song's classes** (`OWN_ROWS_EXPLICIT`). Under
`row_schedule_gap` a note's second row is 6 or 9 calls on, so every class was
due two chains, and the 255 wavetable rows ran out: that one cause refused every
note left out (no note was without a class, 17-24 of 62 instruments and 69-90
of 208 patterns in use). Three songs of the corpus lay classes on such rows,
and those of `OWN_ROWS_VERIFIED` are said in fewer:

* the song's duplicate programs go first (`share_programs`);
* the loop is the explicit triangle at one frame a step, entered on the frame
  the class is at, where no event of the record follows the swing's start. A
  chain is then the wait and one move, and holds every later call's chain;
* the pointer sits on the last row that starts before the swing in every note
  (Food_Feud: its fourth), so the wait is short;
* records of one bound and shift share loop and chains (`quiet_events`), and a
  clone runs its record's own rows up to the pointer;
* two swinging frames name a note's place on the triangle (`on_triangle`);
* which loops are worth their rows is settled by laying every set of them out.

A note that slides or runs into a tie keeps its record's vibrato, and so does a
tie whose first free row comes after the swing has begun: the loop steps on
under a tie until a row that says nothing ends its effect. A rest that puts the
note back on its pitch takes the swing up again on its next free row, and a
note whose rest has no chain is left out, since its clone would go flat there.

Notes in phase, 0.5.762 with the gap keyed -> this (historical): Saboteur_II 133
-> 172, Food_Feud 69 -> 226; `aud` at `-t 180` .9570 -> .9581 and .9567 ->
.9582.

**A loop that starts in another phase** (`settle_laps`, `tie_runs`; ACE_II).
Its lap is 5880 rows, 313 s, and 357 of the 660 notes and tied segments of voice
0 start in another phase in the second: the lap ends under a record that swings
and the song begins under one that does not, so the counter reaches the first
vibrating note elsewhere. From frame 7991 of the lap it is on the first one's
course again, and the third is the second. Four things make the room:

* the loop is written out until it starts where it started before, twice here,
  and the orderlist goes back to the second copy;
* `row_schedule` cuts the patterns anew where their copies pass 208
  (`_fold_plays`: 251 patterns asked for, most of them a quarter full);
* the song's own programs are said in 73 rows of 126 (`_fitted`; every register
  equal on 49500 play calls), and a program ends on another's last wait;
* a note tied to its own pitch, which the loop's steps run on under, says its
  chain on the tie's row, as do the rests behind it.

Measured with all of it (0.5.763 tree, historical, C:/t/ace-ii-second-lap-
phase-copies): 1074 of 1320 notes of the two laps in phase; `aud` .9570 -> .9593
at `-t 180`; at `-t 600` .9562 -> .9598, minutes 0-3 .9577 -> .9591 and 3-10
.9558 -> .9599. With the first lap's classes alone minutes 3-10 lost .0003.

**Tie chains need rows** (`FIT_PROGRAMS_VERIFIED`, `TIE_RUNS_VERIFIED`;
Saboteur_II). With the tie runs alone 14 of its 29 own-pitch ties said a
chain: 7 sat behind three tie classes the full wavetable (255 rows) had no
room for (a run says all its chains or none), and 8 are record `$10`'s: each
of its two runs ends on a tie in the next pattern, which `tie_runs` does not
follow, and none of its classes is laid. The song's own programs
said in the fewest rows (`_fitted`; 177 -> 108) make room for all 21 ties of
the 7. A tie reloads the instrument's vibrato delay and does not restart its
wavetable (gplay.c:352-354), so the delay `fit_programs` adds for the note
rows it leaves out is too long behind one: the pitch was two calls late from
call 4517. A tied program of a swinging record keeps its rows (`keep_tied`),
and every register then equals the unfitted song's on 40000 play calls (the
fits ACE_II and Thrust already had are equal without it, and keep their
bytes). The 8 stay: record `$10`'s ten held segments are eight classes over a
21-row loop of their own, and 10 rows are free. Measured (historical, v0.5.764 with round 76,
C:/t/saboteur-ii-own-pitch-tie-chains): notes in phase 161 -> 181 of 297;
`aud` .9581 -> .9590, `tie` .954 -> .985, `travel` .92 -> .98, `bend` .79 ->
.87, `depth` .59 -> .81, `cents` .944 -> .950, `vib` .999 -> .995; minutes 3
on .9577 -> .9603. The tie runs without the rows: `aud` .9587.

**Food_Feud's programs fitted** (`FIT_PROGRAMS_VERIFIED`). 372 of 435 notes in
phase while a program that ends by a jump into another's last rows read as a
loop, here and in `program_calls`: instrument 13 had neither a class nor an
exact speed (`bend` .86). Read through, 421 are in phase. Measured (historical,
v0.5.765 with round 77, C:/t/food-feud-fitted-programs-swing-wrong), against the
unfitted song: `aud` .9582 -> .9594, `bend` .90 -> 1.00, `travel` .947 ->
1.044, `tie` .985 -> .993, `cents` .991 -> .999; `depth` 1.01 -> 1.06, a phased
loop's step being the gap above the note where the player's is the gap below.
"""
import copy
import dataclasses
import re
from collections import Counter
from fractions import Fraction
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

from . import unison_vibrato as _uv
from .detect import (Detection, VIBRATO_BOUND_MASK, VIBRATO_BOUND_SHIFT,
                     VIBRATO_SHIFT_MASK, _find_vibrato_site)
from .goatwriter import HEADER_LEN
from .goatwriter import arpeggio as _arp
from .goatwriter import call_phase as _gw_call_phase
from .goatwriter import held_stair as _gw_held
from .goatwriter import tempo as _gw_tempo
from .goatwriter.gate_lattice import widen_programs
from .goatwriter.vibrato_speed import exact_speed_pass
from .goatwriter.constants import (CMD_SETTEMPO, CMD_SETWAVEPTR,
                                   CMD_TONEPORTA, CMD_VIBRATO,
                                   EFFECT_PER_FRAME,
                                   GT_FIRST_NOTE,
                                   GT_KEYOFF, GT_LAST_NOTE, GT_MAX_TABLELEN,
                                   GT_REST,
                                   GT_WAVE_FIRST_CMD, GT_WAVE_JUMP,
                                   GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE,
                                   OUTER_GATE, OUTER_GATE_PAL, SPEED_GATE,
                                   SPEED_NOTE_RELATIVE,
                                   VIBRATO_CMP_BIAS, WAVECMD_PORTADOWN,
                                   WAVECMD_PORTAUP)
from .instrument_drop import _RECORD_LEN, _layout
from .patterns import (GT_COMMAND_FLOOR, GT_END_PATTERN, GT_ORDER_RESTART,
                       GT_REPEAT, GT_TRANSPOSE_DOWN, MAX_PATTERNS,
                       pattern_references)
from .sidfile import HLEN, SidFile, _OPLEN, find_freq_table
from .tracks import _voice_addr
from .vibrato_hold import (_NAME_AT, _PLAIN_WAVE_LAST, _STBL_AT, _VIBDELAY_AT,
                           _WAVE_AT, _WAVECMD_VIBRATO, _Unsupported,
                           _held_rows, _program, _read_tables,
                           _record_delay_frames, effective_gate_skip)
from .vibrato_ties import (LEGATO_TIES, LEGATO_TIES_VERIFIED, TIE_PROGRAM,
                           legato_ties)

# The pass at -S1 (module docstring, "At -S1"). `ALLOW_S1` False restores the
# `multiplier > 1` gate; `STOP_AT_FETCH` False leaves a note's program running
# past its note (tests/test_vibrato_phase_s1.py pins both).
ALLOW_S1 = True
STOP_AT_FETCH = True
# The patterns' room caps a file's phased notes at the first part of its lap
# instead of declining the whole pass (`phase_classic_vibrato`).
TRIM_TO_FIT = True
# Before that, the copies that differ in nothing but which phase their notes start
# in are played by each other's plays, the least frames out of phase first, until
# the rest fit (`share_copies`). Under `pass_fill` only: Nemesis_the_Warlock's
# second pass is ten copies over the room with every other means spent, and the
# cutoff left 1275 of its 2506 notes on the record's own vibrato for them, which
# starts every note in one phase and stands still on each row's tick 0 (player.s
# `mt_tick0_0`); shared, 270 have no copy and 12 start in another's phase.
SHARE_COPIES = True
SHARE_COPIES_VERIFIED = frozenset({"Nemesis the Warlock"})
# Where the copies pass `MAX_PATTERNS`, they take the slots of the patterns they
# leave unplayed rather than being appended (`phase_classic_vibrato`).
REUSE_SLOTS = True
# Where even that leaves too few, patterns that are only ever played one after
# the other are written as one (`_phase_with_joins`). Auf_Wiedersehen_Monty,
# whose re-grid takes the last number (`patterns._regrid_reuse`), had no copy
# left and the pass declined; 14 joins and 499 notes are phased (326 before
# the re-grid was given its patterns).
JOIN_PATTERNS = True
# The song's duplicate and unreached wavetable programs are written once
# (`share_programs`, as for the gated play routines), for the files measured:
# Auf_Wiedersehen_Monty 120 -> 88 rows, 33 -> 42 classes, 328 of the 356
# vibrating notes of the first 9000 frames in phase (307 without).
SHARE_S1 = True
SHARE_S1_VERIFIED = frozenset({"Auf Wiedersehen Monty", "Wiz"})
# The same for a song whose orderlists hold part of a second pass (`h2g.
# pass_fill`, `det.passes_filled`), which asks for twice the classes.
# Nemesis_the_Warlock's 230 notes of record `$14A9` had none of theirs laid (97
# of 115 have without the fill) and fell back to the record's own vibrato, which
# stands still on every row's tick 0; the 24 rows its duplicates held lay them.
SHARE_FILLED_VERIFIED = frozenset({"Nemesis the Warlock"})
# The files `GATE3_VERIFIED` names spend fewer wavetable rows per class: a base
# clone runs the record's own rows and a one-depth move that is the cycle's own
# step is no row (`phase_classic_vibrato`, `own_base`, `folded`).
COMPACT = True
# Where the record's own rows cover the first frames of the swing, the chain
# holds the note at one of the offsets the player shows there (`held_offset`).
# Read for a song under `pass_fill` only, as `SHARE_FILLED_VERIFIED` is.
HOLD_OFFSET = True
HOLD_OFFSET_VERIFIED = frozenset({"Nemesis the Warlock"})
# The record's last row may put the note back beside its waveform, so the swing
# passes through the note on that frame (`held_offset`, `back`).
HOLD_BACK = True
# The age at which the classic update starts to write the swing: `$E289
# LDA $E587,X / CMP #$04 / BCC` in ACE_II. The update runs from frame 1.
FIRST_ACTIVE = 4
# A duration-gated update (Zoolook, `_duration_gate`) writes from frame 1: the
# fetch frame (0) runs none of the update, the next one steps and shows.
EARLY_FIRST_ACTIVE = 1
# The fewest calls a frame an early class is laid out for: two (`-S2`) is the
# step and a null step (`_loop_wait`), where a delay row needs three.
EARLY_MIN_MULTIPLIER = 2
# The duration-gated files the counter model has been read against a trace of
# the original on, by PSID title. 23 corpus files carry the dialect
# (`_duration_gate`) and the pass reads the clock and counter of three of them
# (Chain_Reaction, Thanatos, Zoolook); the model agrees with the traced
# direction sequence on every step of Zoolook's and of Chain_Reaction's 568
# vibrating notes (6118 of 6118 each, siddump `calls=1`, 261 s;
# C:/t/chain-reaction-duration-gate-startup-call, v0.5.687; historical) and
# of Thanatos' 253 (4714 of 4714, siddump `calls=1`, 60, 120 and 180 s alike:
# the first lap is 4714 steps; v0.5.688, historical, C:/t/thanatos-duration-
# gate-first-fetch-call-3). Thanatos' first fetch is call 3, so calls 1 and 2
# are updates; the new-song call stores record 4 into all three voices
# (`_start_instrument`), which has no vibrato byte, where the array's image
# names records 0, 2 and 3 (vibrato bytes $12, none, $2B) and stepped the
# counters of voices 0 and 2 twice too often: 1551 of 4714 signs agreed on the
# image, 4714 on the store.
# Chain_Reaction read 5306 of 6118 (record `$0B`: 2876 of 3661, every note one
# step ahead) until the voices' start instrument was read off the store the
# new-song call makes (`_start_instrument`): its first fetch is call 2, so call
# 1 is an update, and the array's image holds records with a vibrato byte
# where the call has put every voice on record 27, which has none. The pass is
# keyed to what has been read.
# Deep_Strike (m=3) is read since the length gate (`_min_wait`) was modelled:
# 6154 of 6154 steps of its 764 vibrating notes against siddump of the
# original (120 s; 6154 of 6163 without it, the nine steps of four notes of
# one or two rows, whose pitch the original holds; v0.5.687, historical,
# C:/t/deep-strike-early-gate-counter-model-9-steps).
# Dragons_Lair_Part_II (m=3, a blob of 10 subtunes) is read at the song its
# PSID start plays (`read_subtune`, `START_SONG`: PSID 0 is song 9): the
# original's counter cells WATCHED (siddump `-w`, `calls=1`, the first lap's
# 264 vibrating notes, 3895 of 3895 counter values over 180 s and again over
# 400 s, v0.5.689 + this change, historical; C:/t/multi-subtune-duration-gate-
# dragons-lair-knucklebusters). Knucklebusters (m=3, 3 of 11 subtunes, start 1)
# patches the clock mid-song: an orderlist `$FD a b` rewrites the outer gate's
# `LDA #skip` and both gates' counters (6 -> 4 at call 8364, 167 s into the
# first lap), and a model that carries one skip fetches every row after it a
# call early (5478 of 5793 counter values; 36 notes of voice 1 and 8 tie rows
# of voice 0, all one cause). `fd_clock_patches` reads the commands off the
# orderlists into `fetch_frames`, and the counter is then the original's on
# 5800 of 5800 values over 180 s and 6580 of 6580 over 400 s (v0.5.690 + this
# change, historical; C:/t/knucklebusters-mid-song-skip-patch).
# Delta (m=2, a blob of 13 subtunes) is read on all of them against a full 6502
# run of the original's player (init at each subtune, 9000 `play` calls, the
# counter cells read every call): 11745 of 11745 steps of 429 vibrating notes in
# the 11 subtunes that have one, 3363 of 3363 on the start subtune 11 and 3595
# of 3595 on subtune 12 (v0.5.736, historical; C:/t/aud-gap-delta-13-r2,
# verify_model.py). Without the `$6x/$7x` fetches modelled (`continue_stalls`)
# subtune 12 read 1761 of 3595: the first of them, frame 1142, is the one
# `gate-m8-delta-13-releases-gate-mid-note` found.
EARLY_VERIFIED = frozenset({"Zoolook", "Chain Reaction", "Deep Strike",
                            "Thanatos", "Dragon's Lair Part II",
                            "Knucklebusters", "Delta Mix-E-Load (loader)",
                            "Delta", "Sanxion", "Tarzan", "Lightforce",
                            "W.A.R. Preview", "Sigma Seven"})
# The files whose new-song clear loop loads its index from a cell (`LDX
# $0D21`), which the counter search read as a clear that may reach the
# counters (`unison_vibrato._loop_index`): the init run says how far it goes.
CELL_INDEX_VERIFIED = frozenset({"W.A.R. Preview"})
# The early-class files whose classes are laid in the rows the song's own
# duplicate programs leave (`share_programs`, which plays nothing
# differently): Lightforce's writer leaves room for two classes and 6 of its
# 234 vibrating notes.
SHARE_EARLY_VERIFIED = frozenset({"Lightforce"})
# Room for an early class, in two places, for the files named: two records whose
# class programs are the same rows start on the same row (Deep_Strike's records
# 0 and 1, eight classes each), and the song's duplicate programs go first
# (`share_programs`). Deep_Strike's drums (`drum_note_fall`) take rows the
# classes had: 417 of its 764 notes start in the original's phase beside
# them without this, 439 with it.
#
# Not lifted for it: `EARLY_SKIP_TIED` also leaves out a note before a STILL one
# (`CMD_VIBRATO 00`, the duration gate's), which is no tie; 169 notes of
# Deep_Strike. In the classes they are the original's on the first pass only,
# whose counter stands 1 to 4 frames of the 8 elsewhere on the second (the lap
# is 10752 frames, a pass of ours repeats and the counter does not), and
# aud reads .9563 -> .9569 over 180 s and .9538 -> .9533 over 600 s.
EARLY_ROOM = True
EARLY_ROOM_VERIFIED = frozenset({"Deep Strike"})
# The duration-gated files whose song packs at ONE call a frame, where an early
# class's delay rows have no call: `vibrato_s1.phase_one_call` lays them. Sanxion's
# counter and direction equal the watched cells (`$B000,X` / `$B006,X`, siddump
# `-w`) on every frame of the lap on all three voices, once a row that only
# names a record waits for the fetch (`RECORD_AT_FETCH`); without it voice 0 is
# off from frame 10792 to the end of the lap. Tarzan keeps the counter and the
# bound in zero page (`$49,X`, `$4C,X`; `unison_vibrato.counter_cells_zero_page`):
# cells and direction equal the watched ones on all 4416 frames of the lap the
# model holds, on all three voices (siddump `-w`, `calls=1`; 62 of 62 vibrating
# notes; v0.5.750 + this change, historical;
# C:/t/tarzan-duration-gated-vibrato-from-zero-page-counters). Sigma_Seven has
# no gate (`_ungated`): cells and direction equal the watched ones on all 3497
# frames read, on all three voices (tests/test_vibrato_s1_ungated.py).
EARLY_ONE_CALL_VERIFIED = frozenset({"Sanxion", "Tarzan", "Sigma Seven"})
# The player loads a record at a fetch and nowhere else. Our rows may name one
# ahead of it: a tie that changes the record is preceded by a row carrying the
# new record's sustain/release and its number (Sanxion's frame 10791, `0D` with
# `CMD_SETSR C9` before the tie of 10794), and the counter would turn at the new
# record's bound three frames early. Read for the files named above only.
RECORD_AT_FETCH = True
# The files whose PSID init runs the player's entry itself (`JSR $C012` in
# Delta_Mix-E-Load_loader's `$CCEE`), so one ordinary update has stepped the
# row clock and the vibrato counters before the first play call, which is
# the new-song call as everywhere else (`_init_entry_call`, `_precall`). The
# init is run with that `JSR` a no-op and the update applied by the model.
INIT_CALLS_PLAYER = frozenset({"Delta Mix-E-Load (loader)"})
# An early class is one instrument, and the 62 instruments are shared with every
# pass that clones a record after this one (`prev_class_firstwave` is built on
# the same limit): each class displaces the least-used of its variants. The
# classes are taken most frames per row first until the 62 instruments or the
# 255-row wavetable run out (`_MAX_RECORDS`, `GT_MAX_TABLELEN`), which is where
# the cap used to sit at 5, a sweep on Zoolook and not a derivation (Zoolook,
# `-t 180 --presets --sound`, `vibrato_phase` forced, C:/t/listen-r2-zoolook
# and C:/t/zoolook-early-rows-regate-record-1a, v0.5.685-686, historical: 3
# classes `aud` +0.0031, 5 `aud` +0.0005 more, a sixth `gate` 98.6 -> 98.4%,
# `onset` 1.00 -> .89 with the wavetable full at 253 of 255 rows).
# Lifted at v0.5.721 (C:/t/aud-gap-thanatos, `-t 180 --presets --sound`, the
# six early-class files against the shipped bytes; historical): the files the
# cap held back are four, each with classes left over -- Thanatos 5 of 19
# classes (107 of 253 vibrating notes phased, 181 without the cap, wavetable
# 96 -> 179 of 255 rows) `aud` .9573 -> .9605, `loud` .9902 -> .9905, `cents`
# 96 -> 97% (and 229 notes once a repeated pattern whose first note names its
# instrument is no longer given up, `aud` .9614, `cents` 98%); Deep_Strike 5 of 19 (129 -> 424 of 764 notes) `aud` .9495 -> .9518,
# `bend` .59 -> .74, `travel` .56 -> .68; Dragons_Lair_Part_II 5 of 12 (101 ->
# 164 of 264) `aud` .9559 -> .9562, `bend` .64 -> .76; Zoolook 5 of 6 (344 ->
# 395 of 568, wavetable 253 of 255) `aud` .9392 -> .9392, `bend` .82 -> .95,
# `wave` .9927 -> .9924, and `gate` and `onset` unmoved at the sixth class,
# which the old 1.00 -> .89 no longer reproduces. Chain_Reaction (4 classes)
# and Knucklebusters (1) never reached the cap. A number here is a cap; `None`
# is the room alone.
EARLY_MAX_CLONES: Optional[int] = None
# A note whose next fetch is a tie (a pitch command) goes on past that fetch,
# where the original's update stalls one frame and the shared loop does not:
# its first segment is exact and the rest is a frame off. Left to the record's
# own vibrato (Zoolook's `$28A8`: 3 notes of 85 frames each).
EARLY_SKIP_TIED = True
# Where the tied note is the whole point: Delta_Mix-E-Load_loader holds each
# vibrating note 32 rows and ties it to the same pitch for 32 more, so every
# note the pass could name is a tied one. The first segment is exact either
# way; the rest keeps the shared loop, a frame off the original's stalled one.
EARLY_TIED_VERIFIED = frozenset({"Delta Mix-E-Load (loader)"})
# The tie row of a phased note names the note's clone where it names the
# note's own record or none (`respell` would name the record there). A tie (`CMD_TONEPORTA`) does not restart the wavetable, so
# the clone's loop goes on through it; but the record named on the tie row is
# the current instrument from there on, and the packed player re-reads the
# current instrument's vibrato parameter on every row with no command
# (player.s `mt_tick0_0`): the record's own per-call vibrato (Delta_Mix's
# `$0B`, speed-table row 5, delay 11) starts on top of the clone's loop for the
# whole second segment, a swing of twice the depth at half the rate where the
# original's triangle runs on (`bend` .94 -> .92, `vib` .98 -> 1.09 with the
# first segment alone phased). False leaves the tie row as the pattern named it.
TIE_KEEPS_CLONE = True
# The tied segment as a class of its own (`tie_chains`). The tie row's
# `CMD_TONEPORTA` (data 0) is the voice's command until a row with none runs
# its tick 0, and every call that runs no wavetable command ends in the
# tick-N effect `cptr->freq = targetfreq` (gplay.c:805-813, player.s `mt_effect_3`
# with speed 0): the clone's loop shows nothing until the row after the tie
# and then swings about the base where the original's swing resumes at its
# counter's offset (a fetch frame steps none of it). That row clears the
# command, so the row after IT carries a `CMD_SETWAVEPTR` to a chain: a
# re-base, the move to the original's offset on the frame the move shows on
# (up to two depths) and a jump into the shared loop at the cycle row of the
# original's next step. False leaves the segment to the loop's own phase.
TIE_CHAINS = True
# The rows after the tie the chain's pointer is set on (the first clears the
# portamento, so a pointer set on it would run its chain under the reset).
TIE_CHAIN_ROW = 2
# A swing step of the player's own size where every phased note of a record is
# one pitch (`depth_unit`). The player moves a note by `(freq(n) - freq(n-1))
# >> shift` a frame, the gap BELOW the note (Warhawk `$1251`); Goattracker's
# note-relative speed is the gap ABOVE it (gplay.c:744-745, `lastnote + 1`), a
# factor of 2 ** (1 / 12) = 1.0595 more at every note of an equal-tempered
# table. The `$F1`/`$F2` steps of a class were `(SPEED_NOTE_RELATIVE, shift)`:
# Delta_Mix voice 1 swung 132 where the original swings 125 and `depth` read
# 1.054 (`bend` 1.03, `travel` 1.04). Only for the files named: the others
# have not been measured against it.
ABSOLUTE_DEPTH = True
ABSOLUTE_DEPTH_VERIFIED = EARLY_TIED_VERIFIED
# Lay a short lap's orderlists out lap by lap (`unroll_laps`).
UNROLL_LAPS = True
# The row clock starts from what the NEW-SONG CALL leaves in its gate counters
# (`_clock_cells`). Auf_Wiedersehen_Monty's set-up loop `$E419 LDA #$00 / ...
# / $E430 STA $EA46` clears the outer gate's counter, which the PSID init does
# not write and the image holds as `$19`: the first ordinary call underflows it
# (`DEC $EA46 / BPL / LDA #$7F / STA $EA46 / JMP`), so the one call in 128 the
# clock skips is call 1, 129, ... and not 26, 154, ... False restores the
# cell the init run leaves (tests/test_vibrato_phase_stage_clear.py).
STAGE_CLEARS = True
# A phased note's swing is carried on where the original's is (-S1, the
# explicit cycle; `note_phases(ties=True)`, `_rest_entries`): the update does
# not stop at a fetch, it stalls one frame and waits for age 4 again, so
#
# * the segment an INSTANT TIE starts (`CMD_TONEPORTA` 0: the pitch is set at
#   once) is a note of its own class, and the row after the tie carries the
#   `CMD_SETWAVEPTR` of that class's chain -- the very rows a note of the class
#   starts (two calls of delay, the move on frame 4, the jump into the cycle),
#   so a tied segment costs no wavetable row. The tie's own command is what
#   re-bases the pitch under the chain's delay (`mt_effect_3` with speed 0 on
#   the calls that run no wavetable command, gplay.c:805-813), and it stays
#   the voice's command only until the next empty row's tick 0, under a cycle
#   that runs a command on every call. A note that an instant tie to its OWN
#   pitch follows is no longer stopped on the row before it (`STOP_AT_FETCH`):
#   the cycle runs on to the chain, three frames where the original is flat;
# * a rest that parks the voice is followed by a row that re-enters the cycle
#   where the original's swing passes the offset ours was parked at
#   (`_rest_entries`): the register goes on moving under the rest as the
#   original's does, in its phase.
#
# False restores the note that ends at its first tie or rest
# (tests/test_vibrato_phase_carry.py).
CARRY_SEGMENTS = True
# ... and past a rest that is followed by another one: each parks the voice and
# each is re-entered. False stops at the first rest of a run.
CARRY_REST_RUNS = True
# Only for the files named: the four it was measured to improve inside the
# report's window (C:/t/arm-awm-fable, -t 180 --presets --sound, 2e13b5d,
# historical; Auf_Wiedersehen_Monty with its `vibrato_phase` key forced).
# IK+ and Bangkok Knights tie only from frames 13949 and 13565, past that
# window; measured at -t 400 the carried ties left `aud` where it was (.9255
# -> .9256, .9439 -> .9439) and read `bend` 1.04 -> 1.06 and 1.10 -> 1.12, so
# they stay as they were. Pandora's six instant ties are on a record that is
# not phased at all. The slide records `GATE3_VERIFIED` reads replay their
# own rows in a chain, which a tie does not restart: never tried.
CARRY_VERIFIED = frozenset({"Auf Wiedersehen Monty", "Nineteen",
                            "Pygmies Revenge",
                            "Trans-Atlantic Balloon Challenge"})
# A song laid by `row_schedule_gap` (`own_rows`): its classes are said in fewer
# wavetable rows (module docstring, "Rows of a scheduled song's classes").
# False restores one `$F4` loop a record and a stem a clone
# (tests/test_vibrato_phase_scheduled_rows.py).
OWN_ROWS_EXPLICIT = True
# ... for these.
OWN_ROWS_VERIFIED = frozenset({"ACE II", "Food Feud", "Saboteur II"})
# Write a loop out until the triangle starts it where it did before
# (`settle_laps`). False replays the first pass's phases in every later one.
SETTLE_LAPS = True
SETTLE_LAPS_VERIFIED = frozenset({"ACE II"})
# ... with at most this many loops to choose among: each set of them is tried.
LOOP_SETS = 6
# A note tied to its own pitch (`compact`): the tie row says the chain itself
# (`tie_runs`, `lay_tie_chains`). False leaves such notes their record's own.
TIE_RUNS = True
TIE_RUNS_VERIFIED = frozenset({"ACE II", "Saboteur II"})
# A scheduled song with no loop to settle has its own programs said in the
# fewest rows before the classes are laid (`_fitted`), for the rows its tie
# chains want. False leaves the programs as written
# (tests/test_vibrato_phase_tie_room.py).
FIT_PROGRAMS = True
FIT_PROGRAMS_VERIFIED = frozenset({"Saboteur II", "Food Feud"})
# The program time a chain a tie row says starts on: its row's own first call.
_TIE_CALL = -1
CMD_PORTAUP, CMD_PORTADOWN = 1, 2           # gcommon.h
_AGE_GATE = bytes([0xC9, FIRST_ACTIVE, 0x90])     # CMP #4 / BCC
# The three-frame age gate (`CMP #3 / BCC`), read for the files named here
# only: Nemesis_the_Warlock's update (`$E261 LDA $E6D7,X / CMP #$03 / BCC`) is
# the classic one with the gate at 3, and its record's own wavetable program
# (a three-row slide, then a re-base on the note) runs through frames 0-4
# (module docstring, "Gate 3 and the slide record").
GATE3_VERIFIED = frozenset({"Nemesis the Warlock"})

# A record that writes a waveform of its own on or behind the swing's first
# call at -S1 (`catch_up_rows`), by PSID title: Pygmies_Revenge's `$19C9`
# record writes `$11` on frame 4, its `$A9C9` record `$41` on frame 5, and
# their classes were declined for it. False restores that.
CATCH_UP = True
CATCH_UP_VERIFIED = frozenset({"Pygmies Revenge"})

# The digi dialect's `$83 b d` as a class of its own (`delayed_start`): the
# event stands flat for `d + 1` frames and then swings by `b`, not by its
# record's byte, by PSID title. False leaves such a note to its record's
# vibrato.
DELAYED = True
DELAYED_VERIFIED = frozenset({"Pygmies Revenge"})
_REAL = 64                      # a class's record is `key[0] % _REAL`

# The files whose records may leave the note in their own program and come back
# to it before the swing (`_phase_first_lap`, `slides_ok`): `GATE3_VERIFIED`'s
# slide, and Wiz's two-stage records with a drum on frames 1-3 (`$81 C6`, `$41
# C5` twice, `$41` on the note at frame 4). Without the re-base the class swung
# about the drum's pitch for the whole note, 230 notes of the lap.
REBASE_VERIFIED = GATE3_VERIFIED | {"Wiz"}
# A note that runs to its pattern's end and is followed by an INSTANT TIE TO ITS
# OWN PITCH (`CMD_TONEPORTA`, data 0, the same note and transposition) that no
# chain of its own carries (`CARRY_VERIFIED` off, or the tie's class not made)
# keeps its phase: the tie sets the pitch the note already has, and the cycle's
# `$F1`/`$F2` rows, being wavetable commands, jump to `PULSEEXEC` (gplay.c:714-
# 715) past the tick-N effects (:730) that would carry the tie out, so the tie
# is starved, not stopped; the next NOTE row that is no tie restarts the
# wavetable pointer (gplay.c:367) and ends the program by itself. The tied
# segment keeps the cycle but not the original's counter (a fetch frame and the
# age gate after it step none of it, which the cycle does not stall for), where
# the note used to be left on the record's own vibrato, a plateau at every row
# boundary that is the original's shape on no frame.
# Nemesis_the_Warlock `$14A9` opens its 129-frame notes this way. A pattern
# with no note in it runs the program on to the next (`_quiet_ahead`). Measured,
# `-t 180 --presets --sound` (historical, C:/t/aud-gap-nemesis-the-warlock-r2,
# v0.5.737): 7 more notes phased (923 -> 930 of 1273), `aud` .96532 -> .96605,
# `bend` .958 -> .976, `travel` .988 -> 1.006, `slides` 11361 -> 11604, the
# `vib` reversal ratio .9846 -> .9842 the one figure down. Keyed to the file
# the model was read against (`OWN_TIE_THROUGH_VERIFIED`): opened to the five
# other files it moves under their shipped presets, Auf_Wiedersehen_Monty
# `travel` .992 -> .908 and `vib` .992 -> .894, IK_plus `travel` .992 -> 1.110
# and `aud` .9366 -> .9363, Nineteen `aud` .9428 -> .9423, Bangkok_Knights `aud`
# .9474 -> .9480 at `loud` .9722 -> .9717, Pygmies_Revenge flat. False restores
# `lost["next row"]` for the note (tests/test_vibrato_phase_own_tie.py).
OWN_TIE_THROUGH = True
OWN_TIE_THROUGH_VERIFIED = GATE3_VERIFIED
# Only the walk (`_quiet_ahead`), without the ties: a note whose rest runs on
# into a pattern of nothing but rests is played to its end by what comes after
# that pattern. Nineteen's 72- and 73-frame notes of record `$08`, one a lap,
# end that way before the pattern the loop closes with; left on the record's
# own vibrato, which stands on every row's tick 0, each was over 15 cents off
# on 50 to 56 of its frames and moved 0.70x as far as the original.
WALK_QUIET_VERIFIED = OWN_TIE_THROUGH_VERIFIED | {"Nineteen"}
# The same tie where the two patterns have been written as one
# (`_phase_with_joins`), which a filled orderlist (`h2g.pass_fill`) needs: it is
# then a row of the note's own pattern, and the program was stopped on the row
# before it. Nemesis_the_Warlock lost the swing of the tied half of its 129-frame
# `$14A9` notes that way, in the first pass as in the second.
JOINED_TIE_THROUGH = True
_AGE_GATE3 = bytes([0xC9, 3, 0x90])                # CMP #3 / BCC
# Files whose age gate is read off the player's own operand
# (`Detection.vibrato_gate`, form "counter"), by PSID title. Food_Feud: `$9247
# LDA $9557,X / CMP #$09 / BCC`, the counter cleared by the note fetch
# (`$90CD`). The model agrees with siddump of the original on all 3223
# swinging frames of the 281 notes of the 403 it names that the first 9000
# frames hold.
COUNTER_GATE_VERIFIED = frozenset({"Food Feud"})
_MAX_RECORDS = 62                                  # GT_TEMPO_INSTRUMENT - 1
# Notes shorter than this (in frames, fetch to next fetch) show no swing the
# class could differ on: frame 4 is the first, frame 5 the first step.
MIN_LIFE = FIRST_ACTIVE + 2
_LONG = 1 << 20
# Which classes the wavetable's room goes to: a note's frames count in full
# while it plays in the first `WEIGHT_WINDOW` frames (180 s, the span every
# fidelity figure is taken over and the first minutes of a tune a listener
# hears) and at `LATE_WEIGHT` of that after it.
WEIGHT_WINDOW = 9000
LATE_WEIGHT = 0.25
# Zero-speed steps a base clone's own program carries before the second
# pattern row (the rest of a class's nulls run in its chain).
STEM_NULLS = 4
# The entries an orderlist holds with its `$FF` (gcommon.h MAX_SONGLEN).
GT_MAX_SONG_LEN = 254
# The songs behind an entered gate whose classes are laid by
# `_phase_entry_room`. Bump_Set_Spike: two bounds the grid's three ticks hold
# no explicit cycle of, a full wavetable, and a loop that comes back to voice
# 2 in another phase.
ENTRY_ROOM_VERIFIED = frozenset({"Bump Set Spike"})
# `CMD_SETTEMPO` from here on sets one voice (gplay.c:499), below 3 a funktempo.
_TEMPO_ONE_VOICE = 0x80
_SR_AT = 1                      # record byte: sustain/release
_PITCH_COMMANDS = (CMD_PORTAUP, CMD_PORTADOWN, CMD_TONEPORTA, CMD_VIBRATO)
_SLIDE_COMMANDS = (CMD_PORTAUP, CMD_PORTADOWN, CMD_TONEPORTA)
# Symbolic rows (`phase_classic_vibrato`): a first byte no wavetable row has.
_SYM_NULL, _SYM_STEP, _SYM_UP, _SYM_DOWN = (
    _gw_held.SYM_NULL, _gw_held.SYM_STEP, _gw_held.SYM_UP, _gw_held.SYM_DOWN)


# --- the original's row clock ----------------------------------------------

# The digi dialect's update runs for the three SID voices only (Pygmies_Revenge
# `$166F` = 2 voices-1: its loops are `LDX $166F ... DEX / BPL`, the vibrato
# cells `$1003/$1006/$1009 + X` are three bytes each, and the fourth, sampled,
# voice has its own code at `$14CC`), so `track_voices` 4 is no bar to reading
# the same all-absolute update `unison_vibrato.counter_cells` reads.
#
# `READ_DIGI` False restores the old reading (no digi file is read), and
# `DIGI_VERIFIED` names, by PSID title, the files the counter model has been
# read against a trace of the original on: Pygmies_Revenge's, frame for frame
# on all three voices over the first lap (14848 frames each, siddump `-t300`
# `-w` the counter and direction cells, `calls=1`, v0.5.698; historical,
# C:/t/pygmies-revenge-vibrato-clock-read-for-vibrato-phase). The same model
# also reads After_8, Off_the_Cuff and Mr_Meaner on every frame of 120 s but
# Rock_Tells_the_Tale's voices 0 and 2 from frame ~435 on, and those four are
# on hold (`hold.py`), so they stay unread rather than keyed on a hope.
READ_DIGI = True
DIGI_VERIFIED = frozenset({"Pygmies Revenge"})
_DIGI_DIALECT = "digi"
_DIGI_VOICES = 4
_DIGI_END, _DIGI_DURATION, _DIGI_SET_INSTRUMENT = 0x81, 0xC0, 0x80
_DIGI_SLIDE, _DIGI_VIBRATO = 0x82, 0x83
_NOP, _SEI, _CLI = 0xEA, 0x78, 0x58
_LDA_IMM = 0xA9


def _digi_read(sid: SidFile, det: Detection) -> bool:
    """Whether `sid` is a digi-dialect file whose update the pass reads."""
    return (READ_DIGI and det.pattern_dialect == _DIGI_DIALECT
            and det.track_voices == _DIGI_VOICES
            and sid.name in DIGI_VERIFIED)


def _counter_cells(sid: SidFile, det: Detection) -> Optional[Tuple[int, int]]:
    """`unison_vibrato.counter_cells`, also for the digi dialect's four-voice
    player, whose vibrato update is the three-voice one (`_digi_read`)."""
    if _digi_read(sid, det):
        det = dataclasses.replace(det, track_voices=3)
    cells = _uv.counter_cells(sid, det)
    if cells is None and sid.name in CELL_INDEX_VERIFIED:
        ran = _init_run(sid, max(0, sid.start_song - 1))
        if ran is not None:
            cells = _uv.counter_cells(sid, det, ran[1])
    if cells is None and sid.name in EARLY_ONE_CALL_VERIFIED:
        cells = _uv.counter_cells_zero_page(sid, det)
    return cells


def _init_run(sid: SidFile, subtune: int):
    """`arpeggio._init_cells`, and where that declines, the same run on a copy
    of the image whose interrupt-mask instructions (`SEI`, `CLI`: no cell, no
    register) are `NOP`s and whose CIA register read (`LDA $DCxx/$DDxx`, the
    interrupt acknowledge) sits right before an `LDA #imm`, which overwrites
    what it read. Nothing the init stores depends on either, and a run that
    needs anything else still returns None, so a cell is never read off a run
    that did not happen. Pygmies_Revenge's init `$2829`: `SEI ... LDA $DD0D /
    LDA #$40 / STA $1671 / CLI / RTS`."""
    ran = _arp._init_cells(sid, subtune)
    if ran is None and sid.name in INIT_CALLS_PLAYER:
        call = _init_entry_call(sid)
        if call is None:
            return None
        data = bytearray(sid.data)
        data[call:call + 3] = bytes([_NOP] * 3)
        return _arp._init_cells(dataclasses.replace(sid, data=bytes(data)),
                                subtune, stack_ops=True)
    # Tarzan's init masks the interrupts around its IRQ install (`$4017
    # SEI`), which the narrow run refuses: the run with `SEI`/`CLI`.
    if ran is None and sid.name in EARLY_ONE_CALL_VERIFIED:
        return _arp._init_cells(sid, subtune, extra_ops=True)
    if ran is not None or not (READ_DIGI and sid.name in DIGI_VERIFIED):
        return ran
    data = bytearray(sid.data)
    pc, seen = sid.init_addr, set()
    while pc not in seen:
        seen.add(pc)
        off = sid.to_offset(pc)
        if not 0 <= off < len(data) - 2:
            return None
        op = data[off]
        n = int(_OPLEN[op])
        if n == 0:
            return None
        if op in (_SEI, _CLI):
            data[off] = _NOP
        elif (op == 0xAD and data[off + 2] in (0xDC, 0xDD)
              and off + 3 < len(data) and data[off + 3] == _LDA_IMM):
            data[off:off + 3] = bytes([_LDA_IMM, 0, _NOP])
        if op == 0x60:
            break
        pc = (data[off + 1] | data[off + 2] << 8) if op == 0x4C else pc + n
    if bytes(data) == bytes(sid.data):
        return None
    return _arp._init_cells(dataclasses.replace(sid, data=bytes(data)), subtune)


def _digi_rows(sid: SidFile, det: Detection, voice: int
               ) -> Optional[List[dict]]:
    """One dict per row of the original's first lap on `voice` of subtune 0,
    for the digi dialect (`patterns._build_raw_pattern_digi`'s grammar):
    `first` (the row starts an event, the player's fetch), `inst` (the
    record `$80 nn` selects on that fetch, else None) and `vib` (`$83 b d`'s
    `(b, d)` on that fetch, else None). An event of wait `w` is `w + 1` rows.

    The lap ends at the orderlist's `$FF` (restart) or `$FE`; `$80`+ bytes in
    between are transpositions. None where a byte the player would spin on is
    met or a pointer leaves the file. Pygmies_Revenge `$1104`-`$1156`: the
    `$80` handler stores `$165A,X`, the `$83` handler `$1681,X` / `$1684,X`,
    and the fetch zeroes both at `$10F9` before reading them, so an override
    lasts one event."""
    data = sid.data
    if not _digi_read(sid, det) or det.table_stride != 2:
        return None
    off = _voice_addr(sid, det, 0, voice)
    if off is None:
        return None
    rows: List[dict] = []
    for _ in range(4096):
        if off >= len(data):
            return None
        b = data[off]
        off += 1
        if b in (0xFF, 0xFE):
            return rows
        if b >= 0x80:
            continue
        lo_i, hi_i = det.pattern_lo + 2 * b, det.pattern_hi + 2 * b
        if max(lo_i, hi_i) >= len(data):
            return None
        addr = sid.to_offset(data[hi_i] << 8 | data[lo_i])
        wait, inst, vib = 0, None, None
        while True:
            if addr <= 1 or addr + 2 >= len(data):
                return None
            c = data[addr]
            if c == _DIGI_END:
                break
            if c >= _DIGI_DURATION:
                wait = c & 0x1F
                addr += 1
            elif c == _DIGI_SET_INSTRUMENT:
                inst = data[addr + 1]
                addr += 2
            elif c in (_DIGI_SLIDE, _DIGI_VIBRATO):
                if c == _DIGI_VIBRATO:
                    vib = (data[addr + 1], data[addr + 2])
                addr += 3
            elif c >= 0x80:
                return None
            else:
                for j in range(wait + 1):
                    rows.append(dict(first=j == 0,
                                     inst=inst if j == 0 else None,
                                     vib=vib if j == 0 else None))
                inst, vib = None, None
                addr += 1
                if data[addr] == _DIGI_END:
                    break
    return None


def _clock_cells(sid: SidFile, subtune: int, run=None):
    """`(outer value, inner value, frames, skip)` at the first play call, or
    None. The two gates `DEC outer / BPL / LDA #skip / STA outer / JMP` and
    `DEC inner / BPL / LDA speed / STA inner`, the `LDA outer / BEQ` fetch
    guard and `LDA inner / CMP speed / BNE` behind them, and the cells' values
    after the init run (`_init_cells`). `run` stands in for `_init_run`
    (`pulse_resync`'s fallbacks)."""
    data = sid.data
    m = OUTER_GATE.search(data)
    if m is None or m.group(1) != m.group(3):
        return None
    g = SPEED_GATE.match(data, m.end())
    if g is None or g.group(1) != g.group(3):
        return None
    outer, inner, speed = m.group(1), g.group(1), g.group(2)
    target = sid.to_offset(m.group(4)[0] | m.group(4)[1] << 8)
    if target != g.end():
        return None
    guard = bytes([0xAD, outer[0], outer[1], 0xF0])
    at = data.find(guard, target, target + 16)
    if at < 0:
        return None
    fetch = bytes([0xAD, inner[0], inner[1], 0xCD, speed[0], speed[1], 0xD0])
    if data.find(fetch, at, at + 16) < 0:
        return None
    ran = (run or _init_run)(sid, subtune)
    if ran is None:
        return None
    _w, read = ran
    try:
        o0 = read(outer[0] | outer[1] << 8)
        i0 = read(inner[0] | inner[1] << 8)
        frames = read(speed[0] | speed[1] << 8) + 1
    except LookupError:
        return None
    # The reload is an immediate, `LDA #skip`, and an init may patch that
    # operand per subtune (Delta's `$BE3E`, Dragons_Lair_Part_II's and
    # Knucklebusters' too): the value the clock reloads from is the byte the
    # init run leaves there, not the file image's.
    skip = m.group(2)[0]
    try:
        skip = read(sid.to_address(m.start(2)))
    except LookupError:
        pass
    cells = (o0, i0, frames, skip)
    if _precall(sid):
        cells = _clock_step(cells)
    if cells is None or not STAGE_CLEARS:
        return cells
    # The new-song call is no update, but it is not nothing either: a gate
    # counter its set-up loop clears starts the clock at 0, whatever the init
    # run (or the image) left there (`tempo._stage_clears`, the reading
    # `tempo.step_durations` already makes for the re-grid's row schedule).
    o0, i0 = cells[:2]
    if _gw_tempo._stage_clears(sid, outer):
        o0 = 0
    if _gw_tempo._stage_clears(sid, inner):
        i0 = 0
    return o0, i0, frames, skip


# --- the clock of a gate the play routine ENTERS ------------------------------

# The eight players whose outer gate is the play routine's first instruction
# (`call_phase.entry_gate`: Bump_Set_Spike, Formula_1_Simulator, International_
# Karate, Kentilla, Las_Vegas_Video_Poker, Proteus, Thrust, Warhawk) run one
# routine. Formula_1_Simulator:
#
#     C006  DEC $C4EB / BPL $C011 / LDA #$04 / STA $C4EB / RTS    ; the gate
#     C014  BIT $C4ED / BMI stop / BVC $C051                      ; new song
#     C01B  ... clear the voices ... / JMP $C051
#     C051  LDX #$02 / DEC $C4E9 / BPL / LDA $C4EA / STA $C4E9    ; speed
#     C05E  LDA .,X / STA . / TAY / LDA $C4E9 / CMP $C4EA / BNE   ; fetch
#
# so the gated call returns before the speed counter, the note fetch AND the
# vibrato update at `$C1C7`: the triangle steps once a PASSING call, not once a
# frame, and the chip holds the last frequency over the gated frame. And the
# new-song call falls through to the speed counter: it is an ordinary update,
# where the `JMP` form's (`_clock_cells`) is none. `_note_phases` therefore
# counts passing calls ("ticks") where it counts frames for the other players.
# False restores the pass that returned these songs unchanged
# (tests/test_vibrato_phase_entry_gate.py).
READ_ENTRY_GATE = True
_ENTRY_NEW_SONG = re.compile(rb"\x2c(..)\x30(.)\x50(.)", re.DOTALL)
_ENTRY_TEST_REACH = 16           # bytes from the gate to the test's end
_ENTRY_SPEED = re.compile(
    rb"\xa2\x02\xce(..)\x10\x06\xad(..)\x8d(..)\xbd..\x8d..\xa8"
    rb"\xad(..)\xcd(..)\xd0", re.DOTALL)
# Ninja's `$C83B` holds the speed counter's reload as an immediate, on the
# store and on the fetch test, where the seven above keep it in a cell:
#
#     C83B  LDX #$02 / DEC $CC46 / BPL / LDA #$02 / STA $CC46      ; speed
#     C847  LDA .,X / STA . / TAY / LDA $CC46 / CMP #$02 / BNE     ; fetch
#
# Read only where the cell's spelling is not there
# (tests/test_gate_ticks.py).
_ENTRY_SPEED_IMM = re.compile(
    rb"\xa2\x02\xce(..)\x10\x05\xa9(.)\x8d(..)\xbd..\x8d..\xa8"
    rb"\xad(..)\xc9(.)\xd0", re.DOTALL)
# Thrust's test between the gate and the speed counter is two flag bytes, not
# the `BIT flag`, and it has no new-song path: the PSID init clears the voices
# itself, so the first passing call is an ordinary update as it is behind the
# `BIT` form's fall-through.
#
#     0822  DEC $0CD9 / BPL $082D / LDA #$09 / STA $0CD9 / RTS    ; the gate
#     082D  INC $0CEA
#     0830  LDA $0820 / BNE $0838 / JMP $1508                     ; 0: stop
#     0838  LDA $0821 / BEQ $0840 / JMP $1508                     ; not 0: stop
#     0840  LDA #$00 / STA $0CDB / ... / STA $D418 / LDX #$02     ; speed
#
# False restores the pass that returned Thrust unchanged
# (tests/test_vibrato_phase_play_flags.py).
READ_PLAY_FLAGS = True
_INC_ABS_LEN = 3
_ENTRY_PLAY_FLAGS = re.compile(
    rb"\xad(..)\xd0\x03\x4c(..)\xad(..)\xf0\x03\x4c(..)"
    rb"(?:\xa9.\x8d..)*", re.DOTALL)


@dataclasses.dataclass(frozen=True)
class EntryClock:
    """`outer` and `inner`: the gate's and the speed counter's bytes at the
    first play call; `frames`: passing calls a row; `skip`: the gate's reload;
    `flags`: behind the two play flags (`_ENTRY_PLAY_FLAGS`)."""
    outer: int
    inner: int
    frames: int
    skip: int
    flags: bool = False

    def fetch_ticks(self, count: int) -> List[int]:
        """The passing call each of the first `count` rows is fetched on."""
        return [self.inner + self.frames * j for j in range(count)]

    def frame(self, tick: int) -> int:
        """The frame passing call `tick` falls on (`call_phase.gate_frames`)."""
        return tick + (tick + self.skip - self.outer) // self.skip


def _entry_clock(sid: SidFile, subtune: int) -> Optional[EntryClock]:
    """The clock of a player that enters its outer gate, or None: the gate
    `effective_gate_skip` reads, then the new-song test whose two paths both
    land on the speed counter, then the fetch test on the same two cells."""
    if not READ_ENTRY_GATE or not effective_gate_skip(sid):
        return None
    data = sid.data
    m = _gw_tempo.outer_gate_match(sid)
    if m is None:
        m = OUTER_GATE_PAL.match(data, sid.to_offset(sid.play_addr))
        if m is None:
            return None
    # Past `INC counter`; Warhawk sets the volume first.
    test = _ENTRY_NEW_SONG.search(data, m.end(), m.end() + _ENTRY_TEST_REACH)
    flags = None
    if test is None:
        flags = (_ENTRY_PLAY_FLAGS.match(data, m.end() + _INC_ABS_LEN)
                 if READ_PLAY_FLAGS else None)
        if flags is None or flags.group(2) != flags.group(4):
            return None
        speed_at = flags.end()
    else:
        speed_at = test.end() + test.group(3)[0]
    g = (_ENTRY_SPEED.match(data, speed_at)
         or _ENTRY_SPEED_IMM.match(data, speed_at))
    if (g is None or g.group(1) != g.group(3) or g.group(1) != g.group(4)
            or g.group(2) != g.group(5)):
        return None
    if test is not None:
        stop_at = test.end() - 2 + test.group(2)[0]
        landing = sid.to_address(speed_at)
        if (data[stop_at - 3:stop_at]
                != bytes([0x4C, landing & 0xFF, landing >> 8])):
            return None
    ran = _init_run(sid, subtune)
    if ran is None:
        return None
    read = ran[1]
    try:
        if flags is not None and (
                not read(flags.group(1)[0] | flags.group(1)[1] << 8)
                or read(flags.group(3)[0] | flags.group(3)[1] << 8)):
            return None                 # the flags say stop, not play
        outer, inner, reload = (
            c[0] if len(c) == 1 else read(c[0] | c[1] << 8)
            for c in (m.group(1), g.group(1), g.group(2)))
    except LookupError:
        return None
    skip = _gw_tempo.outer_gate_skip(sid, subtune)
    if not skip or outer > skip or inner > reload:
        return None
    return EntryClock(outer, inner, reload + 1, skip, flags is not None)


@dataclasses.dataclass(frozen=True)
class TickGrid:
    """The program call tick `j` of a note starts on. Tick 0 is the fetch. A
    player that updates every frame ticks every `multiplier` calls
    (`TickGrid((0,), m)`); behind an entered gate of reload O a tick is `m * (O
    + 1) / O` calls (`entry_grid`), whole or a pattern over the row's ticks:
    `offsets` are one row's, `span` the row's calls."""
    offsets: Tuple[int, ...]
    span: int

    def at(self, tick: int) -> int:
        return (tick // len(self.offsets) * self.span
                + self.offsets[tick % len(self.offsets)])

    def tick_of(self, call: int) -> int:
        """The tick program call `call` falls in."""
        j = call // self.span * len(self.offsets)
        while self.at(j + 1) <= call:
            j += 1
        return j

    def turned(self, by: int) -> "TickGrid":
        """The same pattern of tick lengths begun `by` ticks into it."""
        return TickGrid(tuple(self.at(by + i) - self.at(by)
                              for i in range(len(self.offsets))), self.span)

    @property
    def period(self) -> int:
        """Ticks after which the pattern of tick lengths repeats."""
        return len(self.offsets)


def _grid(calls) -> TickGrid:
    """`calls` where it is a grid, else the plain one of `calls` a tick."""
    return calls if isinstance(calls, TickGrid) else TickGrid((0,), calls)


def entry_grid(clock: EntryClock, multiplier: int) -> Optional[TickGrid]:
    """Our calls of the ticks of one row behind an entered gate, or None where
    the row is no whole number of calls.

    A row is `frames` ticks and `frames * m * (O + 1) / O` calls (`skip_gate`).
    Where the tick is whole (`-S10` under O = 10: 11) every tick is that. Else
    (Formula_1_Simulator, `-S2` under O = 4: two ticks in five calls) each
    tick after the row's first takes the call, of the two its exact place lies
    between, that puts it on the original's frame on the most rows: the
    original's frames are `EntryClock.frame`, ours the packed song's under the
    startup row `call_phase.best_startup` gives it."""
    m, skip = multiplier, clock.skip
    span, rest = divmod(clock.frames * m * (skip + 1), skip)
    if rest:
        return None
    tick, rest = divmod(m * (skip + 1), skip)
    if not rest:
        return TickGrid((0,), tick)
    phase = _gw_call_phase.best_startup(span, m, clock.inner, clock.frames,
                                        clock.outer, skip)
    lead = (_gw_call_phase.default_startup_calls(m) if phase is None
            else phase.tempo)
    base = _gw_call_phase.STARTUP_RESET_CALLS + lead + _gw_call_phase.ONSET_CALL
    starts = clock.fetch_ticks(_gw_call_phase.startup_horizon(m, skip))
    offsets = [0]
    for i in range(1, clock.frames):
        low = i * m * (skip + 1) // skip
        offsets.append(min((low, low + 1), key=lambda c: sum(
            (base + span * j + c) // m - (base + span * j) // m
            != clock.frame(t + i) - clock.frame(t)
            for j, t in enumerate(starts))))
    return TickGrid(tuple(offsets), span)


_ENTRY_BIT = re.compile(rb"\x2c..\x30.\x50.", re.DOTALL)
_ENTRY_REACH = 8                 # bytes in front of the entry's `BIT flag`
_INIT_SCAN = 0x80                # bytes of the PSID init searched for the call


def _init_entry_call(sid: SidFile) -> Optional[int]:
    """The offset of the `JSR` with which the PSID init itself runs the
    player's entry, for a file `INIT_CALLS_PLAYER` names, else None.

    The entry is a straight run (no `JSR`, `JMP` or `RTS` byte) that reaches
    the play routine's `BIT flag / BMI / BVC` within `_ENTRY_REACH` bytes;
    Delta_Mix-E-Load_loader's `$C012` is five bytes of volume set-up ahead of
    its `BIT $C55E`, and its init `$CCDD` `JSR`s it at `$CCEE` before `JSR
    $C00C` (`$CCA1`) sets the flag to `$40`. That call is an ORDINARY update
    -- it steps the clock and the vibrato counters once -- and the first play
    call that follows is the new-song call (`_precall`)."""
    if sid.name not in INIT_CALLS_PLAYER:
        return None
    data = sid.data
    bit = _ENTRY_BIT.search(data)
    if bit is None:
        return None
    entry = set()
    for t in range(bit.start(), max(bit.start() - _ENTRY_REACH, 0) - 1, -1):
        if t < bit.start() and data[t] in (0x20, 0x4C, 0x60):
            break
        entry.add(sid.to_address(t))
    pc = sid.to_offset(sid.init_addr)
    for _ in range(_INIT_SCAN):
        if not 0 <= pc < len(data) - 2:
            return None
        op = data[pc]
        if op == 0x20 and (data[pc + 1] | data[pc + 2] << 8) in entry:
            return pc
        n = int(_OPLEN[op])
        if n == 0 or op in (0x4C, 0x60):
            return None
        pc += n
    return None


def _precall(sid: SidFile) -> bool:
    """Whether an ordinary update ran inside the PSID init
    (`_init_entry_call`): the clock's gates and each voice's vibrato counter
    have stepped once before the first play call."""
    return _init_entry_call(sid) is not None


def _clock_step(cells):
    """`cells` after one ordinary update call, or None if it fetches a row."""
    outer, inner, frames, skip = cells
    outer -= 1
    if outer < 0:
        outer = skip
    else:
        inner -= 1
        if inner < 0:
            inner = frames - 1
    if outer != 0 and inner == frames - 1:
        return None
    return outer, inner, frames, skip


def fetch_frames(cells, count: int, new_song_calls: int = 1,
                 patches: Optional[Dict[int, Tuple[int, int]]] = None
                 ) -> List[int]:
    """The call (= frame) of each of the first `count` row fetches. The first
    `new_song_calls` calls run none of the clock (ACE_II's `BIT $E574 / BVC`:
    the init leaves bit 6 set and the first call clears the voices).

    `patches` is `{fetch index: (a, b)}`: the orderlist's `$FD a b`, which
    the call that fetches that row runs (`fd_clock_patches`) after the gates'
    own step. It writes `a` into the speed gate's reload AND its counter and
    `b` into the outer gate's `LDA #skip` operand AND its counter
    (`_fd_handler`), so the next row is `a + 1` working calls on, and every
    skip after it is `b` -- a change of the clock's own constants, which the
    one-skip model of the opening lap does not carry."""
    outer, inner, frames, skip = cells
    out: List[int] = []
    call = new_song_calls
    while len(out) < count:
        outer -= 1
        if outer < 0:
            outer = skip
        else:
            inner -= 1
            if inner < 0:
                inner = frames - 1
        if outer != 0 and inner == frames - 1:
            if patches and len(out) in patches:
                a, b = patches[len(out)]
                inner, frames, outer, skip = a, a + 1, b, b
            out.append(call)
        call += 1
    return out


def row_frames(cells, rows: int,
               patches: Optional[Dict[int, Tuple[int, int]]] = None
               ) -> List[int]:
    """`F[r]`: the frame row `r` starts on, for r in 0 .. rows (the last is
    the frame after the lap), a row being one fetch."""
    return fetch_frames(cells, rows + 1, patches=patches)


def _fd_handler(sid: SidFile) -> bool:
    """Whether the orderlist's `$FD a b` rewrites the clock the model carries:

        STA speed_reload / STA inner / INY / LDA (zp),Y / STA skip_operand / STA outer

    (Knucklebusters `$04B7`: `8D 80 09 8D 67 09 C8 B1 F9 8D 68 04 8D 81 09`).
    The inner gate's counter and reload, the outer gate's counter and the
    `LDA #skip` operand it reloads from, all four in `_clock_cells`' own
    terms; a handler that stores anywhere else is not this."""
    data = sid.data
    m = OUTER_GATE.search(data)
    if m is None:
        return False
    g = SPEED_GATE.match(data, m.end())
    if g is None:
        return False
    skip_at = sid.to_address(m.start(2))
    shape = (b"\x8d" + re.escape(g.group(2)) + b"\x8d"
             + re.escape(g.group(1)) + b"\xc8\xb1.\x8d"
             + re.escape(bytes([skip_at & 0xFF, skip_at >> 8]))
             + b"\x8d" + re.escape(m.group(1)))
    return re.search(shape, data, re.DOTALL) is not None


def fd_clock_patches(sid: SidFile, det: Detection, tracks: List[List[int]],
                     track_index, patterns: List[List[int]],
                     reloads: List[dict], floor: int) -> Optional[dict]:
    """Where the orderlists' `$FD a b` rewrite the row clock, in rows from the
    start of the subtune: `{"groups": subtunes, "patches": {track: {row: (a,
    b)}}}`, or None where no track carries one the player's handler applies
    to the clock (`_fd_handler`).

    `tracks`, `track_index` and `patterns` are `reindex_tracks`' inputs and
    `reloads` is what `convert_tracks` read (`{position: (a, b)}` per track,
    the position being the entry the command precedes). A command is a change
    the fetch of the NEXT pattern's first row runs, so its row is the rows of
    every pattern before it -- the walk `wave_eor.gate_restart_rows` makes for
    Rasputin's `$FE nn`. Every voice of a subtune is on the same rows at the
    same time, so a track's patch is the subtune's."""
    if det.track_fd_tempo < 0 or not _fd_handler(sid):
        return None
    patches: Dict[int, Dict[int, Tuple[int, int]]] = {}
    for ti, track in enumerate(tracks):
        mine = reloads[ti] if ti < len(reloads) else {}
        if not any(isinstance(v, tuple) for v in mine.values()):
            continue
        row = 0
        for at, b in enumerate(track):
            if isinstance(mine.get(at), tuple):
                a, skip = mine[at]
                if 0 <= a < 0x80 and 0 < skip < 0x80:
                    patches.setdefault(ti, {})[row] = (a, skip)
            if b == 0xFF:
                break
            if b >= floor or b >= len(track_index):
                continue
            for p in track_index[b]:
                pat = patterns[p]
                row += next((k for k in range(len(pat) // 4)
                             if pat[4 * k] == 0xFF), len(pat) // 4)
    if not patches:
        return None
    return {"groups": len(tracks) // 3, "patches": patches}


def continue_stalls(tracks: List[List[int]], patterns: List[List[int]],
                    event_rows: Dict[int, frozenset]
                    ) -> Dict[int, Tuple[int, frozenset]]:
    """`{track: (rows of one lap, rows a fetch starts on that writes no note)}`
    for the finished orderlists, walked as `_note_phases` walks the blob's: the
    rows of every play of every entry in turn.

    A player's update steps no counter on a frame the note fetch runs, and an
    event the fetch reads is a fetch whatever it writes (`STATUS_CONTINUE_
    SHAPE`: a `$6x/$7x` status byte reloads the row counter and moves on, with
    no note, no rest and no operand), but the converted pattern holds it as a
    hold row like the rows between events. `event_rows[p]` is the rows of
    pattern `p` an event starts on (`convert_patterns`); a track with a pattern
    it does not know is left out."""
    out: Dict[int, Tuple[int, frozenset]] = {}
    for t, order in enumerate(tracks):
        lane = 0
        stalls = set()
        repeat, operand, known = 1, False, True
        for b in order:
            if operand:
                operand = False
                continue
            if b == GT_ORDER_RESTART:
                operand = True
                continue
            if GT_TRANSPOSE_DOWN <= b < GT_ORDER_RESTART:
                continue
            if GT_REPEAT <= b < GT_TRANSPOSE_DOWN:
                repeat = b - GT_REPEAT + 1
                continue
            if b >= len(patterns):
                repeat = 1
                continue
            if b not in event_rows:
                known = False
                break
            pat = patterns[b]
            rows = []
            for r in range(len(pat) // 4):
                if pat[4 * r] == GT_END_PATTERN:
                    break
                rows.append(pat[4 * r])
            for _play in range(repeat):
                for r, n in enumerate(rows):
                    if (r in event_rows[b] and not
                            (GT_FIRST_NOTE <= n <= GT_LAST_NOTE
                             or n == GT_KEYOFF)):
                        stalls.add(lane)
                    lane += 1
            repeat = 1
        if known:
            out[t] = (lane, frozenset(stalls))
    return out


# --- the original's triangle, note by note ----------------------------------

def gt_directions(cmp_value: int, count: int) -> List[int]:
    """The sign of each `$F4` step from `vibtime` 0 (gplay.c:795-801):
    +1 adds, -1 subtracts."""
    vt, out = 0, []
    for _ in range(count):
        if vt < 0x80 and vt > cmp_value:
            vt ^= 0xFF
        vt = (vt + 2) & 0xFF
        out.append(-1 if vt & 1 else 1)
    return out


def rotation(bound: int, dirs: List[int]) -> Optional[int]:
    """The least `n` in 0 .. 2 * bound - 1 whose Goattracker direction
    sequence, from its `n`-th step, starts with `dirs`, or None."""
    g = gt_directions(bound - VIBRATO_CMP_BIAS, 4 * bound + len(dirs) + 2)
    for n in range(2 * bound):
        if g[n:n + len(dirs)] == dirs:
            return n
    return None


def _record_byte(sid: SidFile, det: Detection, rec: Optional[int]
                 ) -> Optional[int]:
    if rec is None:
        return None
    off = det.instr_start + rec * det.instr_stride + det.vibrato_offset
    return sid.data[off] if 0 <= off < len(sid.data) else None


def _age_gate_at(sid: SidFile, det: Detection) -> Optional[int]:
    """The age the update's swing is written from: `FIRST_ACTIVE`, 3 in a
    file `GATE3_VERIFIED` names, or the player's own operand in a file
    `COUNTER_GATE_VERIFIED` names (`LDA abs,X / CMP #g / BCC`), else None."""
    site = _find_vibrato_site(sid, det)
    if site is None:
        return None
    window = bytes(sid.data[site[1]:site[1] + 0x140])
    gate = det.vibrato_gate
    if (sid.name in COUNTER_GATE_VERIFIED and gate is not None
            and gate.form == "counter" and gate.gate is not None
            and _age_load(window, bytes([0xC9, gate.gate, 0x90]))):
        return gate.gate
    if _age_load(window, _AGE_GATE):
        return FIRST_ACTIVE
    if sid.name in GATE3_VERIFIED and _age_load(window, _AGE_GATE3):
        return _AGE_GATE3[1]
    return None


def _age_gate(sid: SidFile, det: Detection) -> bool:
    """Whether the update's swing is written from an age the pass reads."""
    return _age_gate_at(sid, det) is not None


def _age_load(window: bytes, gate: bytes = _AGE_GATE) -> bool:
    at = window.find(gate)
    return at >= 3 and window[at - 3] == 0xBD      # LDA abs,X


def _duration_gate(sid: SidFile, det: Detection) -> bool:
    """Whether the update writes its swing from the FIRST update after a fetch
    and only gates it on the note's length (Zoolook `$4263`: `LDA $44C7,X /
    AND #$1F / CMP #$03 / BCC`): the dialect `VibratoGate.form == "duration"`
    names. There is no age to wait for, so the swing shows from frame 1."""
    gate = det.vibrato_gate
    if gate is None or gate.form != "duration" or gate.gate is None:
        return False
    site = _find_vibrato_site(sid, det)
    if site is None:
        return False
    window = bytes(sid.data[site[1]:site[1] + 0x140])
    shape = bytes([0x29, 0x1F, 0xC9, gate.gate, 0x90])    # AND #$1F / CMP / BCC
    at = window.find(shape)
    return at >= 3 and window[at - 3] == 0xBD      # LDA abs,X


# The split and the counter's update (`unison_vibrato.counter_cells`), in bytes.
_UPDATE_LEN = 15 + 35


def _ungated(sid: SidFile, det: Detection) -> bool:
    """Whether nothing but a slide keeps the update from writing its swing:
    behind the counter's step the player tests the slide flag alone and goes on
    to the note (Sigma_Seven `$81FE`: `LDA $848B,X / BEQ / JMP out / LDA note,X
    / ASL A / TAY / SEC`), with no compare of the note's age or its length. The
    swing then shows on every frame from a note's first to its last."""
    if (det.vibrato_gate is not None or _age_gate_at(sid, det) is not None
            or _uv.counter_cells(sid, det) is None):
        return False
    site = _find_vibrato_site(sid, det)
    b = sid.data[site[1] + _UPDATE_LEN:site[1] + _UPDATE_LEN + 14]
    return (len(b) == 14 and b[0] == 0xBD and b[3:6] == b"\xf0\x03\x4c"
            and b[8] == 0xBD and b[11:] == b"\x0a\xa8\x38")


def _min_wait(sid: SidFile, det: Detection) -> Optional[int]:
    """The least stored row length (`wait`, rows - 1) at which a
    duration-gated update writes its swing, or None for another dialect."""
    if _age_gate(sid, det) or not _duration_gate(sid, det):
        return None
    return det.vibrato_gate.gate


def first_active(sid: SidFile, det: Detection) -> Optional[int]:
    """The frame, counted from a note's fetch, on which the original's update
    first writes its swing: `FIRST_ACTIVE` behind an age gate,
    `EARLY_FIRST_ACTIVE` behind a duration gate, or behind no gate at all
    (`_ungated`), of a file `EARLY_VERIFIED` names, None where none is read."""
    gate = _age_gate_at(sid, det)
    if gate is not None:
        return gate
    if ((sid.name in EARLY_VERIFIED
         or _entry_clock(sid, max(0, sid.start_song - 1)) is not None)
            and (_duration_gate(sid, det) or _ungated(sid, det))):
        return EARLY_FIRST_ACTIVE
    return None


def _start_instrument(det: Detection, voice: int) -> Optional[int]:
    """The instrument record voice `voice` holds from the new-song call on:
    the index that call stores into the per-voice array (`init_instrument`,
    `detect._find_init_instrument`) where it stores one, else the array's
    image byte. Chain_Reaction `$0830 LDA #$1B / STA $0D0C,X` clears all
    three voices onto record 27 (no vibrato byte) before the first update, so
    the image's records 19 and 9, which carry one, never step the counter."""
    if det.init_instrument is not None and det.init_instrument >= 0:
        return det.init_instrument
    if voice < len(det.initial_instruments):
        return det.initial_instruments[voice]
    return None


# The song a PSID start subtune plays, where the init renumbers it: Dragons_
# Lair_Part_II's init `$AF00` maps PSID 0 to song 9 (`fidelity.SUBTUNE_REMAP`,
# `SUBTUNE_COUNTERPART`: s0 -> o9, 95% melody), so the blob's subtune that is
# the tune the start plays is 9, while the init (the clock's cells) and the
# trace are run at 0.
START_SONG = {"Dragon's Lair Part II": (0, 9)}


def read_subtune(blob: bytes, sid: SidFile) -> Optional[Tuple[int, int]]:
    """`(init subtune, blob subtune)` that `note_phases` reads, or None.

    A one-subtune blob is `(0, 0)`, as it always was. A blob of several is read
    at the subtune the PSID header starts (`start_song`, 1-based): the one
    `fidelity.py` measures and the one the pass phases. The init subtune is the
    PSID number (the init is run with it: `_clock_cells`); the blob's own
    number is the same only while the blob's subtunes are the header's first
    ones and the init does not renumber (`START_SONG`), so a blob with more
    subtunes than the header names, or none at the start, is not read.
    Dragons_Lair_Part_II holds 10 of 10 and starts PSID 0 = song 9;
    Knucklebusters holds 3 of the header's 11 and starts subtune 1."""
    n = blob[HEADER_LEN]
    if n == 1:
        return 0, 0
    start = max(0, sid.start_song - 1)
    song = start
    mapped = START_SONG.get(sid.name)
    if mapped is not None and mapped[0] == start:
        song = mapped[1]
    return (start, song) if song < n <= sid.subtunes else None


def start_state(sid: SidFile, cells_at: Tuple[int, int], init_sub: int
                ) -> List[Tuple[int, int]]:
    """Each voice's `(counter, direction)` as the player finds them on its
    first call: the init's own write where it runs (`_arp._init_cells`), else
    the image's byte, else 0 -- an address below the load address or past the
    image's end is RAM the file does not hold, which a player finds cleared
    (`to_offset` of such an address lands in the PSID header, or off the end,
    and its bytes are no cell). Trans-Atlantic_Balloon_Challenge loads at
    `$0809` and keeps its cells at `$0800..`: voices 1 and 2 read `(0, 9)` /
    `(20, 8)` off the header, the player starts all three at `(0, 0)`, and the
    model fell out of phase on 83 of its 164 notes."""
    d = sid.data
    ran = _init_run(sid, init_sub)
    writes = ran[0] if ran is not None else {}
    out = []
    for v in range(3):
        pair = []
        for base in cells_at:
            addr = base + v
            off = sid.to_offset(addr)
            if addr in writes:
                pair.append(writes[addr])
            elif HLEN - 1 <= off < len(d):
                pair.append(d[off])
            else:
                pair.append(0)
        out.append((pair[0], pair[1]))
    return out


# A note's chain starts on the call its OWN second pattern row falls on, read
# off our row clock (`our_row_starts`), for a file `GATE3_VERIFIED` names. False
# restores the one `t_row` for every note, which a lengthened first row (the
# re-grid's extra call) leaves a call early: the chain's first row, a copy of
# the record's own slide, ran a second time (tests/test_gate3_row_clock.py).
OWN_ROW_CLOCK = True
# The files that read it: the row clock is validated on their packed siddump
# only.
OWN_CLOCK_VERIFIED = GATE3_VERIFIED | {"Wiz"}


def our_row_starts(blob: bytes, orders: List[bytes], pats, base_calls: int
                   ) -> Optional[List[List[int]]]:
    """The call each row of each voice starts on in OUR song (the three
    orderlists of one subtune, one lap), `starts[v][r]` for r in 0 .. rows
    (the last is the call after the lap): gplay.c's tick counter. A row's
    tick 0 runs its `CMD_SETTEMPO` (under `$80` it sets all three channels'
    tempo `T`, `T = value - 1` from 3 up, gplay.c:494-505), the next call
    reloads the counter from the tempo of that moment (the later voices of the
    call that set it see it, the earlier ones do not) and the row ends
    `T + 1` calls after its start. `base_calls` is the tempo before any
    command. None where a funk tempo (`T` under 2) or an unreadable table is
    met."""
    rows: List[List[int]] = []
    for order in orders:
        lane: List[int] = []                    # CMD_SETTEMPO data, or -1
        for _i, p, repeat, _trans, rs in _uv._rows(order, pats, blob):
            start = pats[p][0]
            for _play in range(repeat):
                for r, (_n, _k, c) in enumerate(rs):
                    lane.append(blob[start + r * 4 + 3]
                                if c == CMD_SETTEMPO else -1)
        rows.append(lane)
    tempo = [max(base_calls - 1, 0)] * len(rows)
    nxt = [0] * len(rows)                       # the call the next row starts on
    idx = [0] * len(rows)
    starts: List[List[int]] = [[] for _ in rows]
    cur_start = [0] * len(rows)
    reload_at = [-1] * len(rows)
    done = [not lane for lane in rows]
    call = 0
    limit = 64 + 16 * sum(len(lane) for lane in rows) + base_calls
    while not all(done) and call < limit:
        for v, lane in enumerate(rows):
            if done[v]:
                continue
            if call == nxt[v]:
                starts[v].append(call)
                cur_start[v] = call
                reload_at[v] = call + 1
                if idx[v] < len(lane):
                    data = lane[idx[v]]
                    if data >= 0:
                        t = data & 0x7F
                        if t >= 3:
                            t -= 1
                        if data >= 0x80:
                            tempo[v] = t
                        else:
                            tempo = [t] * len(rows)
                idx[v] += 1
                if idx[v] > len(lane):
                    done[v] = True
                    continue
                nxt[v] = -1                     # fixed at the reload call
            if call == reload_at[v]:
                if tempo[v] < 2:
                    return None
                nxt[v] = cur_start[v] + tempo[v] + 1
        call += 1
    if not all(done):
        return None
    return starts


def precall_state(sid: SidFile, det: Detection,
                  start: List[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """`start` after the ordinary update the PSID init ran (`_precall`): each
    voice's counter stepped once by the vibrato byte of the record it starts
    on, as Delta_Mix-E-Load_loader's `$CCEE JSR $C012` does (the cells read
    1, 2, 0 for the image's 2, 3, 0 after `siddump`'s init). `start`
    unchanged where the init runs no update."""
    if not _precall(sid):
        return start
    out = list(start)
    for v in range(3):
        b = _record_byte(sid, det, _start_instrument(det, v))
        if b:
            out[v] = _uv.step(out[v][0], out[v][1],
                              (b & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT)
    return out


# The files whose counter model has been read against a run of the original's
# player on EVERY subtune the blob holds, by PSID title: `note_phases` reads
# them all, not only the one the header starts. A class is `(record, rotation,
# move)` and names nothing of a subtune, so the notes of a second subtune take
# the clones the first's already made. Delta (`-S2`): 13 subtunes, the 11
# that carry a vibrating note agree on 11745 of 11745 steps over 9000 frames
# (the other two have none), the start subtune among them (v0.5.736,
# historical; C:/t/aud-gap-delta-13-r2).
ALL_SUBTUNES_VERIFIED = frozenset({"Delta"})
# The files that leave `prev_class_firstwave` the records it would make, by
# PSID title (`phase_classic_vibrato`, `det.record_reserve`). The classes and
# the clones that pass makes after them share the 62 records; where the classes
# come first they take the table and the clones are never built. Delta: 16
# classes, no clones, `wave` 100% -> 98% on voice 1's note starts; 13 classes
# and the 3 clones, `wave` 100%. Not for the others: Zoolook and Chain_Reaction
# want 23 clones against 23 free records, which would leave the classes none
# (historical, v0.5.736; C:/t/aud-gap-delta-13-r2).
RESERVE_VERIFIED = frozenset({"Delta"})


def note_phases(blob: bytes, sid: SidFile, det: Detection,
                slides: bool = False, trace: Optional[dict] = None,
                ties: bool = False, delayed: bool = False) -> list:
    """`_note_phases` of the subtune the header starts, then, for a file in
    `ALL_SUBTUNES_VERIFIED`, of every other subtune the blob holds; `trace` is
    the first one's."""
    read = read_subtune(blob, sid)
    out = _note_phases(blob, sid, det, read, slides, trace, ties, delayed)
    if read is not None and sid.name in ALL_SUBTUNES_VERIFIED:
        for other in range(min(blob[HEADER_LEN], sid.subtunes)):
            if other != read[1]:
                out += _note_phases(blob, sid, det, (other, other), slides,
                                    None, ties)
    return out


def _note_phases(blob: bytes, sid: SidFile, det: Detection,
                 read: Optional[Tuple[int, int]],
                 slides: bool = False, trace: Optional[dict] = None,
                 ties: bool = False, delayed: bool = False) -> list:
    """Every vibrating note of the first lap, with the original's triangle:
    `{place, record, byte, bound, shift, life, frame, offsets}` where `place`
    is `(track, orderlist index, play, row)` and `offsets[j]` (j = 1 .. life
    - 1) the swing, in depths about the note, on frame `j` after the fetch.
    `track` is the blob's own orderlist number, `3 * subtune + voice`
    (`read_subtune`). Empty where the clock, the counter or the age gate is not
    read.

    `slides` leaves out a note any of whose rows, up to the next fetch, carries
    a pitch command: a wavetable command row takes the whole play call, so at
    -S1 a program that steps every call starves a pattern slide (Trans-Atlantic
    voice 0's `$0879` notes slide on their rest rows).

    `trace`, where given, receives `frames` (the frame each row starts on)
    and `after` (per voice, the counter state after every frame): what
    `unroll_laps` reads a lap's start state off.

    `ties` (`CARRY_SEGMENTS`) also returns the segment an INSTANT TIE starts
    (a note row with `CMD_TONEPORTA` 0) as a note of its own, `tie` True: the
    fetch stalls the counter one frame and resets the age, so the segment is
    flat on frames 0-3 and swings from frame 4 where the counter then is --
    read as any note's is. `delayed` returns the `$83 b d` events too, each
    `over` that pair, with the pair's bound and shift and the frame its swing
    begins on as `first`. And each entry carries `rest`: where its next
    fetch is a rest, the rows after it on which the shared cycle can be
    re-entered with no move (`_rest_entries`)."""
    cells_at = _counter_cells(sid, det)
    speeds = _gw_tempo.find_song_speeds(sid, det)
    init_sub, sub = read if read is not None else (0, None)
    entry = _entry_clock(sid, init_sub)
    clock = (_clock_cells(sid, init_sub) if entry is None else
             (entry.outer, entry.inner, entry.frames, entry.skip))
    swing_from = first_active(sid, det)
    # A duration-gated update (`_duration_gate`) recomputes the swing only
    # while the row's stored length (`wait`, `rows - 1`) is at least the gate:
    # a shorter row keeps the base pitch the fetch wrote and shows none.
    min_wait = _min_wait(sid, det)
    if (cells_at is None or speeds is None or clock is None
            or swing_from is None or sub is None
            or speeds.frames_for(sub) != clock[2]):
        return []
    try:
        instr_at, _tables_at, _patt_at, pats = _layout(blob)
    except ValueError:
        return []
    count = blob[instr_at]
    recs = instr_at + 1
    vbyte = {0: None}
    for k in range(1, count + 1):
        at = recs + (k - 1) * _RECORD_LEN
        vbyte[k] = _uv._vibrato_byte(bytes(blob[at + _NAME_AT:at + _RECORD_LEN]))
    d = sid.data
    try:
        start = precall_state(sid, det, start_state(sid, cells_at, init_sub))
    except Exception:                       # noqa: BLE001 -- unreadable cells
        return []
    # The orderlists' `$FD a b` (`fd_clock_patches`), read in the numbering
    # they were found in: only where the blob still holds that many subtunes.
    patched = None
    cp = getattr(det, "clock_patches", None)
    if cp and cp["groups"] == blob[HEADER_LEN]:
        patched = {}
        for v in range(3):
            patched.update(cp["patches"].get(3 * sub + v, {}))
    pos = HEADER_LEN + 1
    orders = []
    for q in range(3 * (sub + 1)):
        n = blob[pos]
        if q >= 3 * sub:
            orders.append(bytes(blob[pos + 1:pos + n + 2]))
        pos += n + 2
    ours = None
    if slides and OWN_ROW_CLOCK and sid.name in OWN_CLOCK_VERIFIED:
        ours = our_row_starts(blob, orders, pats, speeds.frames_for(sub))
    out: list = []
    for v in range(3):
        lane = []
        cur, cur_byte = 0, None
        first = _start_instrument(det, v)
        cur_byte = _record_byte(sid, det, first)
        waits = RECORD_AT_FETCH and sid.name in EARLY_ONE_CALL_VERIFIED
        for i, p, repeat, trans, rows in _uv._rows(orders[v], pats, blob):
            p_at = pats[p][0]
            for play in range(repeat):
                for r, (n, k, c) in enumerate(rows):
                    fetch = GT_FIRST_NOTE <= n <= GT_LAST_NOTE or n == GT_KEYOFF
                    if k:
                        cur = k
                        if not waits:
                            cur_byte = vbyte.get(k)
                    if waits and fetch and cur:
                        cur_byte = vbyte.get(cur)
                    lane.append((fetch, cur, cur_byte, c,
                                 (3 * sub + v, i, play, r), n, trans,
                                 blob[p_at + r * 4 + 3], k))
        if not lane:
            continue
        # The original's own events (`_digi_rows`) say what the converted rows
        # cannot: an explicit instrument 0 (no vibrato byte) and the `$83`
        # vibrato-with-delay, which has no row of its own in the blob.
        rowbyte = [e[2] for e in lane]
        rowovr: List[Optional[Tuple[int, int]]] = [None] * len(lane)
        rowstart = [True] * len(lane)
        if _digi_read(sid, det):
            ann = _digi_rows(sid, det, v)
            if ann and getattr(det, "pitch_seq_laps", False):
                # The orderlist holds the loop more than once
                # (`arpeggio.pitch_seq_lap_tracks`): the player's own rows
                # are the same every lap, its counter is not, so every lap is
                # read on from where the one before left it.
                ann = [ann[q % len(ann)] for q in range(
                    max(len(lane), len(ann)))]
            if (ann is None or len(lane) < len(ann)
                    or any(a["first"] != e[0] for a, e in zip(ann, lane))):
                return []               # the original's rows are not read
            lane = lane[:len(ann)]
            rec, ovr = first, None
            for idx, a in enumerate(ann):
                if a["first"]:
                    ovr = a["vib"]
                    if a["inst"] is not None:
                        rec = a["inst"]
                rowbyte[idx] = _record_byte(sid, det, rec)
                rowovr[idx] = ovr
                rowstart[idx] = a["first"]
            rowbyte = rowbyte[:len(ann)]
        frames = (row_frames(clock, len(lane), patched) if entry is None
                  else entry.fetch_ticks(len(lane) + 1))
        stalled = frozenset()
        if getattr(det, "status_continue", False):
            # Delta's `$6x/$7x` status byte is a fetch that writes no note
            # (`detect.STATUS_CONTINUE_SHAPE`), a row of the converted pattern
            # like any hold row: only the original's events say which.
            known = (getattr(det, "continue_stalls", None) or {}).get(
                3 * sub + v)
            if known is None:
                return []
            rows, stalled = known
            if stalled and len(lane) % rows == 0 and rows:
                # The build lays a lap out again (the pulse engine's second
                # pass): the same rows, so the same starts.
                stalled = frozenset(r + k * rows for r in stalled
                                    for k in range(len(lane) // rows))
            elif stalled:
                return []
        state = start[v]
        after: Dict[int, tuple] = {}
        f_first = frames[0]
        for f in range(1 if entry is None else 0, f_first):
            b = _record_byte(sid, det, first)
            if b:
                bound = (b & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT
                state = _uv.step(state[0], state[1], bound)
        notes = []
        ev_f0 = 0
        if trace is not None:
            trace.setdefault("after", {})[v] = after
            if len(frames) > len(trace.get("frames", ())):
                trace["frames"] = frames
            # What a row starts under, where it names no record of its own.
            trace.setdefault("held", {})[v] = [
                None if e[8] else byte for e, byte in zip(
                    lane, [_record_byte(sid, det, first)] + rowbyte)] + [
                        rowbyte[-1]]
        for idx, (fetch, cur_, _b, c, place, nbyte, _tr, cdata, _k
                  ) in enumerate(lane):
            f0, f1 = frames[idx], frames[idx + 1]
            byte, ovr = rowbyte[idx], rowovr[idx]
            if rowstart[idx]:
                ev_f0 = f0
            for f in range(f0, f1):
                fb = byte
                if ovr and ovr[0]:
                    # `$83 b d`: `b` is the vibrato byte from the update after
                    # `d + 1` frames of the `$1684,X` countdown, the record's
                    # own is not read (`_digi_rows`).
                    fb = ovr[0] if ovr[1] >= 0x80 or f - ev_f0 > ovr[1] + 1 else 0
                if (((fetch or idx in stalled) and f == f0) or not fb):
                    after[f] = state
                    continue
                bound = (fb & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT
                state = _uv.step(state[0], state[1], bound)
                after[f] = state
            if (fetch and byte and (delayed or not (ovr and ovr[0]))
                    and (c not in _PITCH_COMMANDS
                         or (ties and c == CMD_TONEPORTA and cdata == 0))
                    and cur_ and GT_FIRST_NOTE <= nbyte <= GT_LAST_NOTE):
                notes.append((idx, cur_, byte, place, f0))
        fetch_rows = [i for i, e in enumerate(lane) if e[0]]
        nxt = {a: b for a, b in zip(fetch_rows, fetch_rows[1:])}
        for idx, rec, byte, place, f0 in notes:
            pitch = (lane[idx][5] - GT_FIRST_NOTE
                     + (lane[idx][6] if isinstance(lane[idx][6], int) else 0))
            end_row = nxt.get(idx)
            if end_row is None:
                continue
            tied = lane[idx][3] in _PITCH_COMMANDS     # an instant tie's own
            if slides and any(lane[r][3] in _PITCH_COMMANDS
                              for r in range(idx + tied, end_row)):
                continue
            life = frames[end_row] - f0
            over = rowovr[idx] if rowovr[idx] and rowovr[idx][0] else None
            # The calls a tie's instrument has run its program for.
            spent = 0
            if over and tied:
                plain = next((q for q in reversed(range(idx)) if lane[q][0]
                              and lane[q][3] not in _PITCH_COMMANDS), None)
                spent = f0 - frames[plain] if plain is not None else 0
            if over and (over[1] >= 0x80 or life < over[1] + 4):
                continue
            tie_next = lane[end_row][3] in _PITCH_COMMANDS
            tie_place = lane[end_row][4] if tie_next else None
            if life < swing_from + 2:
                continue
            if min_wait is not None and end_row - idx - 1 < min_wait:
                continue                # the update's length gate is shut
            if over:
                byte = over[0]
            bound = (byte & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT
            offs = {j: after[f0 + j][0] - (bound >> 1) for j in range(1, life)}
            # Where OUR second pattern row falls, in calls after the fetch
            # (`our_row_starts`): the call the chain's pointer is set on.
            row0 = (ours[v][idx + 1] - ours[v][idx]
                    if ours is not None and idx + 1 < len(ours[v]) else None)
            starts = blank = rests = None
            tail: List[dict] = []
            if getattr(det, "rows_scheduled", False) and entry is None:
                # `row_schedule` lays each row at the player's own length.
                row0 = frames[idx + 1] - frames[idx]
                starts = [frames[q] - f0 for q in range(idx, end_row)]
                blank = _blank_rows(lane, idx, end_row)
                rests = _rest_segments(lane, frames, after, idx, end_row, nxt,
                                       bound)
                tail = _silent_rests(lane, frames, after, end_row, nxt, bound,
                                     swing_from) if ties else []
            # The tied segment, from the tie row's fetch to the next fetch: the
            # same counter (a fetch frame steps none of it, so the frame after
            # resumes where it was), read as a note of its own where the row
            # after the tie is free to carry a `CMD_SETWAVEPTR`.
            tie2 = None
            after_row = nxt.get(end_row, len(lane)) if tie_next else None
            if (tie_next and after_row is not None
                    and end_row + TIE_CHAIN_ROW < after_row
                    and rowbyte[end_row] == byte
                    and not any(lane[q][0] or lane[q][3]
                                for q in range(end_row + 1,
                                               end_row + TIE_CHAIN_ROW + 1))):
                life2 = frames[after_row] - frames[end_row]
                tie2 = dict(idx=end_row, rel=frames[end_row] - frames[0],
                            frames=frames,
                            frame=frames[end_row], life=life2,
                            offsets={j: after[frames[end_row] + j][0]
                                     - (bound >> 1) for j in range(1, life2)})
            rest = (_rest_entries(lane, frames, after, idx, end_row,
                                  nxt, bound, swing_from)
                    if ties and not over else None)
            out.append(dict(place=place, record=rec, byte=byte, bound=bound,
                            over=over, spent=spent,
                            # A tie proper, and a slide on the note's own rows:
                            # `CMD_VIBRATO 00` on the next note (the duration
                            # gate's damping) is neither.
                            tone_next=lane[end_row][3] == CMD_TONEPORTA,
                            slid=any(lane[r][3] in _SLIDE_COMMANDS
                                     for r in range(idx + 1, end_row)),
                            shift=byte & VIBRATO_SHIFT_MASK, life=life,
                            frame=f0 if entry is None else entry.frame(f0),
                            tick=f0, offsets=offs,
                            first=over[1] + 2 if over else swing_from,
                            tie_next=tie_next, rows=end_row - idx,
                            tie_place=tie_place, pitch=pitch, row0=row0,
                            starts=starts, blank=blank, rests=rests, tail=tail,
                            tie2=tie2, tie=tied, rest=rest))
    return out


def _blank_rows(lane: list, idx: int, end_row: int) -> List[int]:
    """The rows of the note at lane row `idx`, counted from it, that say
    nothing: a rest that names no record and commands nothing."""
    return [q - idx for q in range(idx + 1, end_row)
            if lane[q][5] == GT_REST and not lane[q][3] and not lane[q][7]
            and not lane[q][8]]


def _rest_segments(lane: list, frames: List[int], after: Dict[int, tuple],
                   idx: int, end_row: int, nxt: Dict[int, int], bound: int
                   ) -> List[dict]:
    """The rests that follow the note at lane row `idx` with no note between,
    each read as `note_phases` reads a note: the rest's fetch stalls the
    counter a frame and clears the age, and the swing is back, where the
    counter then is, when the age gate opens again. `ptr` is the wavetable row
    a `CMD_SETWAVEPTR` on the rest itself starts, or None."""
    out: List[dict] = []
    while lane[end_row][5] == GT_KEYOFF:
        until = nxt.get(end_row)
        if until is None or any(
                lane[q][3] in _PITCH_COMMANDS or lane[q][1] != lane[idx][1]
                for q in range(idx + 1, until)):
            break
        f0 = frames[end_row]
        out.append(dict(
            place=lane[end_row][4], frame=f0, life=frames[until] - f0,
            bound=bound,
            starts=[frames[q] - f0 for q in range(end_row, until)],
            blank=_blank_rows(lane, end_row, until),
            ptr=lane[end_row][7] if lane[end_row][3] == CMD_SETWAVEPTR else None,
            offsets={j: after[f0 + j][0] - (bound >> 1)
                     for j in range(1, frames[until] - f0)}))
        end_row = until
    return out


def _silent_rests(lane: list, frames: List[int], after: Dict[int, tuple],
                  row: int, nxt: Dict[int, int], bound: int, first: int
                  ) -> List[dict]:
    """The rests from lane row `row` on, to the next note, whose command cell
    says nothing or an instant tie, each read as `_rest_segments` reads one."""
    out: List[dict] = []
    while row in nxt and lane[row][5] == GT_KEYOFF and not lane[row][8] and (
            lane[row][3] in (0, CMD_TONEPORTA) and not lane[row][7]):
        f0, until = frames[row], nxt[row]
        out.append(dict(
            place=lane[row][4], frame=f0, life=frames[until] - f0, bound=bound,
            first=first, offsets={j: after[f0 + j][0] - (bound >> 1)
                                  for j in range(1, frames[until] - f0)}))
        row = until
    return out


def _rest_entries(lane: list, frames: List[int], after: Dict[int, tuple],
                  idx: int, end_row: int, nxt: Dict[int, int],
                  bound: int, first: int) -> List[dict]:
    """Where the swing of the segment at lane row `idx` can be taken up again
    after the REST its next fetch (`end_row`) is, and after each rest that
    follows it with no note between: `[{place, entries}]`, `place` the rest
    row's and `entries` a list of `(place, cycle row)`. `nxt` is each fetch
    row's next one.

    The original's update does not stop at a rest. The rest's fetch stalls the
    counter one frame and resets the age, the register holds what it showed
    for frames 0-3 and from frame 4 it is `base + (counter - bound / 2)` depths
    again, to the next note (Auf_Wiedersehen_Monty voice 1 from frame 1356:
    waveform `$08` and `2C74` five frames, then `2BD6 2B38 2BD6 2C74 ...` for
    578 frames under the test bit). Ours: a rest row that parks the voice
    (`CMD_SETWAVEPTR` on the key-off row) takes the pointer on its tick 0,
    one call before the original's fetch frame (a row's tick 0 is the call
    before the frame it fetches on: the note's call 0 runs no wavetable row),
    so the swing holds the offset of two frames before the fetch, `V`.

    A later row's `CMD_SETWAVEPTR` straight INTO the record's shared cycle
    puts the cycle's step on that row's tick 0. It is the original's own step
    of that frame, and every step after it, exactly where the original sat at
    `V` on the frame before: the row is named with the cycle row of the
    original's directions from there (`cycle_rotation`). No wavetable row is
    spent. A row is 3 calls and the cycle `2 * bound` frames, so the original
    passes `V` on a row's tick 0 within `2 * bound` rows where the two are
    coprime (bounds 2, 4 and 5); a rest too short for it has no entry and
    stays flat.

    A rest whose next fetch is another rest is no different: that one parks
    the cycle its forerunner re-entered, `V` two frames before its own fetch,
    or finds the voice still held at the `V` before (Auf_Wiedersehen_Monty
    voice 0, frame 7540: a note that rests at 7548 and again at 7645, 33 rows
    each, the counter stepping under both)."""
    half = bound >> 1
    out: List[dict] = []
    moving: Optional[int] = frames[idx] + first     # ours swings from here
    held = 0
    while lane[end_row][5] == GT_KEYOFF:
        after_row = nxt.get(end_row)
        if (after_row is None
                or not (GT_FIRST_NOTE <= lane[after_row][5] <= GT_LAST_NOTE
                        or CARRY_REST_RUNS
                        and lane[after_row][5] == GT_KEYOFF)
                or any(lane[q][3] in _PITCH_COMMANDS
                       for q in range(idx + 1, after_row + 1))):
            break
        f_rest = frames[end_row]
        if moving is not None:
            if f_rest - 2 < moving or f_rest - 2 not in after:
                break
            held = after[f_rest - 2][0] - half
        entries = _cycle_entries(lane, frames, after, end_row, after_row,
                                 bound, first, held)
        # The first free row is the one that is taken (`settle_rests`).
        moving = next((frames[row] for row, _place, _j in entries
                       if lane[row][5] == GT_REST and not lane[row][3]
                       and not lane[row][7]
                       and _place[:3] == lane[end_row][4][:3]), None)
        if entries:
            out.append(dict(place=lane[end_row][4],
                            entries=[(place, j) for _r, place, j in entries]))
        end_row = after_row
    return out


def _cycle_entries(lane: list, frames: List[int], after: Dict[int, tuple],
                   end_row: int, after_row: int, bound: int, first: int,
                   held: int) -> List[tuple]:
    """`(row, place, cycle row)` of each row of the rest at `end_row` that can
    take the cycle up where the register is held at `held` depths."""
    half = bound >> 1
    f_rest = frames[end_row]
    entries = []
    for row in range(end_row + 1, after_row):
        g = frames[row] - 1             # the frame this row's tick 0 shows on
        if g - 1 < f_rest + first or g + 2 > frames[after_row]:
            continue
        if after[g - 1][0] - half != held:
            continue
        dirs = [after[x][0] - after[x - 1][0]
                for x in range(g, min(g + 2 * bound, frames[after_row]))]
        if any(d not in (-1, 1) for d in dirs):
            continue
        j = cycle_rotation(bound, dirs)
        if j is not None:
            entries.append((row, lane[row][4], j))
    return entries


def cycle_rotation(bound: int, dirs: List[int]) -> Optional[int]:
    """The least `j` in 0 .. 2 * bound - 1 whose step of the explicit cycle
    (`bound` ups, then `bound` downs: the player's triangle) starts `dirs`
    when entered at row `j`, or None."""
    cyc = [1] * bound + [-1] * bound
    for j in range(2 * bound):
        if all(cyc[(j + i) % (2 * bound)] == d for i, d in enumerate(dirs)):
            return j
    return None


def classify(note: dict, explicit: bool = False) -> Optional[Tuple[int, int]]:
    """`(n, A)` for a note: the null count whose direction sequence matches
    the original's from frame 5 on, and the offset it is at on frame 4.

    `explicit` (-S1, `phase_classic_vibrato`): `n` is instead the row of the
    explicit up/down cycle the note's program jumps into (`cycle_rotation`),
    which takes no null steps to set the phase."""
    offs, bound, life = note["offsets"], note["bound"], note["life"]
    first = note.get("first", FIRST_ACTIVE)
    if first not in offs:
        return None
    dirs = [offs[j] - offs[j - 1] for j in range(first + 1, life)
            if j in offs and j - 1 in offs][:2 * bound]
    if any(x not in (-1, 1) for x in dirs):
        return None
    n = (cycle_rotation(bound, dirs) if explicit
         else rotation(bound, dirs))
    return None if n is None else (n, offs[first])


def own_rows_compact(sid: SidFile, det: Detection, multiplier: int) -> bool:
    """Whether the classes are said the short way of `OWN_ROWS_EXPLICIT`."""
    return (OWN_ROWS_EXPLICIT and sid.name in OWN_ROWS_VERIFIED
            and multiplier > 1 and getattr(det, "rows_scheduled", False)
            and first_active(sid, det) != EARLY_FIRST_ACTIVE)


def on_triangle(note: dict) -> dict:
    """`note` with the offsets of the whole cycle its first two swinging frames
    are on. A short note shows too few steps to name its rotation, and the
    least that fits them (`classify`) scatters notes of one phase over several
    classes: ACE_II's record 10 has 38 notes of two swinging frames. The
    offset and the way it moves name the place on the triangle. Unchanged
    where the note's own steps are not that triangle's (a counter another
    record's bound left outside this one's)."""
    offs, bound = note["offsets"], note["bound"]
    first = note.get("first", FIRST_ACTIVE)
    if first not in offs or first + 1 not in offs:
        return note
    low = -(bound >> 1)
    up = offs[first + 1] > offs[first]
    at = offs[first] - low if up else 2 * bound - (offs[first] - low)
    cycle = [low + min(i % (2 * bound), 2 * bound - i % (2 * bound))
             for i in range(at, at + 2 * bound + 1)]
    if any(offs[j] != cycle[(j - first) % (2 * bound)]
           for j in offs if j >= first):
        return note
    return dict(note, life=first + 2 * bound + 1,
                offsets={first + i: o for i, o in enumerate(cycle)})


def _back_on_note(wtbl: List[tuple], start: Optional[int]) -> Optional[int]:
    """The calls the program at row `start` runs before it stops with the
    voice back on its note's pitch, or None."""
    got = _gw_held.unwind(wtbl, start) if start else None
    if got is None or got[1] is not None:
        return None
    named = [row for row in got[0] if row[0] > GT_WAVE_LAST_DELAY
             and row[1] != GT_WAVE_NO_NOTE]
    if not named or named[-1][1] or any(row[0] > _PLAIN_WAVE_LAST
                                        for row in named):
        return None
    return sum(row[0] + 1 if row[0] <= GT_WAVE_LAST_DELAY else 1
               for row in got[0])


def quiet_events(mine: Dict[int, tuple], other: Dict[int, tuple], lo: int
                 ) -> bool:
    """Whether a record with the events `mine` can run another's rows from call
    `lo` on: the other has every event of its own there, and what it has more
    writes the waveform already in force and names no note."""
    if any(t >= lo and other.get(t) != row for t, row in mine.items()):
        return False
    return all(row == (_last_wave(mine, t), GT_WAVE_NO_NOTE)
               for t, row in other.items() if t >= lo and t not in mine)


# --- emitting a class ---------------------------------------------------------

def held_offset(kept: Dict[int, tuple], bound: int, shift: int, rot: int,
                a_move: int, first: int, rec_first: int, t_row: int
                ) -> Optional[Tuple[int, int, bool]]:
    """`(call, offset, back)` a chain at -S1 moves the note to before the
    record's own last rows, for a record whose rows cover frames `first` ..
    `rec_first - 1` of the swing, or None.

    The packed player's wavetable row is a waveform or a move, never both, so
    a waveform the record writes on a frame of the swing leaves that frame at
    whatever pitch stands. The class's move (`a_move`, frame `rec_first`) was
    the first one, and the note stood flat until then: Nemesis' `$0A99` record
    writes `$10` on frame 4, and an 8-frame note, whose frame 7 is the next
    note's init call (it writes no frequency), was left frames 5 and 6 of the
    five the original swings on.

    The first call from `first` on whose row writes the waveform already in
    force, or none, takes a move instead, and the note is held there until
    `rec_first`. The held offset is the one nearest the player's own over
    those frames; of two as near, the outer, which keeps the swing's width.
    `back` (`HOLD_BACK`): the record's last row names the note again beside its
    waveform (a relative 0, `kept[0]`'s own), so the note is off the note only
    until then. That is the player's own +1, 0, -1 or -1, 0, +1 on Nemesis'
    frames 3, 4 and 5, and is taken where it is nearer than any held offset.
    The player's offsets are the triangle run backwards from frame
    `rec_first`: `rot` is its next step (`cycle_rotation`)."""
    at = max(first, t_row)
    if at >= rec_first:
        return None
    if any(kept[t][1] != GT_WAVE_NO_NOTE for t in kept if at <= t < rec_first):
        return None                     # a row that re-bases the pitch
    if at in kept and kept[at][0] != _last_wave(kept, at):
        return None                     # a waveform of its own
    cycle = [1] * bound + [-1] * bound
    offsets, now = [], a_move
    for back in range(1, rec_first - at + 1):
        now -= cycle[(rot - back) % (2 * bound)]
        offsets.append(now)
    reach = 2 if shift else 1           # a move is one depth, or two
    near = [h for h in range(-reach, reach + 1) if abs(a_move - h) <= reach]
    last = rec_first - 1
    ways = [(sum(abs(o - h) for o in offsets), 0, -abs(h), -h)
            for h in near]
    if (HOLD_BACK and at < last and last in kept and kept.get(0, (0, 1))[1] == 0
            and all(kept[t][1] == GT_WAVE_NO_NOTE for t in kept if t)):
        ways += [(abs(offsets[0]) + sum(abs(o - h) for o in offsets[1:]), 1,
                  -abs(h), -h) for h in range(-reach, reach + 1)]
    if not ways:
        return None
    _off, back, _width, held = min(ways)
    return (at, -held, bool(back)) if held else None


def _wait(rows: List[tuple], wave: List[Optional[int]], gap: int) -> None:
    """`vibrato_hold._held_rows.wait`: `gap` calls of nothing, as delay rows
    (a delay row `d` holds `d + 1` calls), a one-call gap as the last waveform
    written again with no note."""
    while gap > 0:
        if gap == 1:
            if wave[0] is None:
                raise _Unsupported()
            rows.append((wave[0], GT_WAVE_NO_NOTE))
            return
        take = min(gap, GT_WAVE_LAST_DELAY + 1)
        if gap - take == 1:
            take -= 1
        rows.append((take - 1, GT_WAVE_NO_NOTE))
        gap -= take


def _lay_out(tl: Dict[int, tuple], start: int, end: int,
             wave0: Optional[int]) -> List[tuple]:
    """The rows that put the calls `tl` (call -> row) on the timeline from call
    `start`, delays between, to call `end`; `wave0` the waveform a one-call
    gap repeats."""
    rows: List[tuple] = []
    wave: List[Optional[int]] = [wave0]
    cur = start
    for t in sorted(tl):
        _wait(rows, wave, t - cur)
        row = tl[t]
        rows.append(row)
        if GT_WAVE_LAST_DELAY < row[0] <= _PLAIN_WAVE_LAST:
            wave[0] = row[0]
        cur = t + 1
    _wait(rows, wave, end - cur)
    return rows


def _last_wave(kept: Dict[int, tuple], before: int) -> Optional[int]:
    w = None
    for t in sorted(kept):
        if t < before and GT_WAVE_LAST_DELAY < kept[t][0] <= _PLAIN_WAVE_LAST:
            w = kept[t][0]
    return w


def free_calls(kept: Dict[int, tuple], lo: int, hi: int) -> List[int]:
    return [t for t in range(max(lo, 1), hi) if t not in kept]


def stem_rows(kept: Dict[int, tuple], nb: int, t_row: int,
              null_row: tuple, nulls_to: Optional[int] = None
              ) -> List[tuple]:
    """A base clone's own program up to the call the second pattern row
    reaches (`t_row`): the record's events before it and `nb` zero-speed steps
    on the latest free calls (`_Unsupported` where they do not fit), before
    `nulls_to` where the clone's chains start on different calls."""
    tl = {t: row for t, row in kept.items() if t < t_row}
    free = free_calls(tl, 1, t_row if nulls_to is None else nulls_to)
    if nb > len(free):
        raise _Unsupported()
    for t in (free[len(free) - nb:] if nb else []):
        tl[t] = null_row
    return _lay_out(tl, 0, t_row, None)


def chain_rows(kept: Dict[int, tuple], n: int, a_move: int, calls: int,
               t_row: int, null_row: tuple, move_rows: Dict[int, tuple],
               first: int = FIRST_ACTIVE, ends_at_move: bool = False
               ) -> List[tuple]:
    """The rows `CMD_SETWAVEPTR` on the second pattern row starts, running
    from call `t_row` to the first call of the shared loop (`calls *
    (FIRST_ACTIVE + 1)`), WITHOUT the closing jump: the record's events in
    the span, `n` zero-speed steps on the latest free calls before frame 4,
    and on frame 4's first call the move of `a_move` depths. An event that
    falls on the move goes one call after it. `_Unsupported` where the span
    does not hold it. `ends_at_move` stops the rows before that call, for a
    chain whose jump lands on a step of the cycle that IS the move."""
    t_a = first * calls
    t_l = t_a + calls
    tl = {t: row for t, row in kept.items() if t_row <= t < t_a}
    if a_move:
        tl[t_a] = move_rows[a_move]
    for t, row in sorted((t, r) for t, r in kept.items() if t_a <= t < t_l):
        u = t
        while u in tl:
            u += 1
        if u >= t_l:
            raise _Unsupported()
        tl[u] = row
    free = [t for t in range(t_row, t_a) if t not in tl]
    if n > len(free):
        raise _Unsupported()
    for t in (free[len(free) - n:] if n else []):
        tl[t] = null_row
    return _lay_out(tl, t_row, t_a if ends_at_move else t_l,
                    _last_wave(kept, t_row))


def catch_up_rows(kept: Dict[int, tuple], bound: int, shift: int, rot: int,
                  a_move: int, first: int, t_row: int
                  ) -> Tuple[List[tuple], int]:
    """`(rows, entry)` of a chain at -S1 whose record writes a waveform of its
    own on or behind the swing's first call: the rows from call `t_row`, and
    the row of the explicit cycle the jump behind them enters.

    A packed wavetable row is a waveform or a move, so the frames the record
    writes on stand still, and the frames between them take the move that
    brings the note back to where the player's triangle is: one, two or four
    depths (a shift less each). Of every way the nearest over the frames is
    taken, then the one that keeps the triangle's turns -- a turn on the
    waveform's own call is said a call early, the call the voice stands on
    before its swing being as near as the call it would stand through -- then
    the one that is back in the cycle soonest. The offsets are the
    triangle's own: `a_move` on call `first`, `rot` its next step."""
    cycle = [1] * bound + [-1] * bound
    last = max((t for t in kept if t >= t_row), default=t_row)
    off = {first - 1: a_move - cycle[(rot - 1) % (2 * bound)], first: a_move}
    end = max(last, first) + 2 * bound
    for t in range(first + 1, end):
        off[t] = off[t - 1] + cycle[(rot + t - first - 1) % (2 * bound)]
    reach = [0] + [sign << k for k in range(min(shift, 2) + 1)
                   for sign in (1, -1)]
    begin = min(t_row, first)
    lead = off[first - 1]       # the triangle's own, where the swing is gated
    off.update({t: 0 for t in range(begin - 2, first)})
    turned = {t: off[t] != off[t - 1] for t in range(begin - 1, end)}
    # (offset, whether each of the last two calls moved) -> (error, changes
    # of the triangle with no move of ours within a call and ours with none of
    # the triangle's, moves, the moves)
    ways = {(0, False, False): (0, 0, 0, ())}
    best = None
    for t in range(begin, end):
        after: Dict[tuple, tuple] = {}
        for (at, before, just), (err, lone, n, moves) in ways.items():
            if t > last and t >= first and at == (lead if t == first
                                                  else off[t - 1]):
                score = (err, lone, t, n)
                if best is None or score < best[0]:
                    best = score, moves
            for by in ((0,) if t in kept else reach):
                to, moved = at + by, bool(by)
                off_beat = (turned[t - 1] and not (before or just or moved)
                            ) + (moved and not any(turned.get(t + d, True)
                                                   for d in (-1, 0, 1)))
                way = (err + abs(to - off[t]), lone + off_beat, n + moved,
                       moves + ((t, by),) if by else moves)
                key = to, just, moved
                if key not in after or way < after[key]:
                    after[key] = way
        ways = after
    if best is None:
        raise _Unsupported()
    (_err, _lone, stop, _n), moves = best
    tl = {t: row for t, row in kept.items() if t_row <= t < stop}
    for t, by in moves:
        tl[t] = (_SYM_UP if by > 0 else _SYM_DOWN, abs(by).bit_length())
    for t in range(t_row, stop):
        # A one-call wait is the waveform again only where that is the one
        # the program ends on, else a step of nothing: a tie enters the chain
        # on the program's last waveform.
        if t not in tl and (t == t_row or t - 1 in tl) and (
                t + 1 == stop or t + 1 in tl):
            wave = _last_wave(kept, t)
            tl[t] = ((wave, GT_WAVE_NO_NOTE)
                     if wave and wave == _last_wave(kept, 1 << 30)
                     else (_SYM_NULL, 0))
    return (_lay_out(tl, t_row, stop, _last_wave(kept, t_row)),
            (rot + stop - first - 1) % (2 * bound))


def _swing_weight(note: dict) -> float:
    """What a class mends of a note: the frames it swings on, times the
    swing."""
    return ((note["life"] - note["first"]) * note["bound"]
            / (1 << note["shift"])
            * (1 if note["frame"] < WEIGHT_WINDOW else LATE_WEIGHT))


def _lattice_row(note: dict, rot: int, a_move: int) -> int:
    """The row of the cycle that starts from offset `a_move`, where
    `cycle_rotation` took another one: a note cut short of a turn shows the
    same steps from several rows, and a class each is a chain each."""
    bound, first = note["bound"], note["first"]
    offs = note["offsets"]
    cycle = [1] * bound + [-1] * bound
    steps = [offs[j] - offs[j - 1]
             for j in range(first + 1, note["life"])][:2 * bound]
    at = -(bound >> 1)
    for row, step in enumerate(cycle):
        if at == a_move and all(cycle[(row + i) % (2 * bound)] == want
                                for i, want in enumerate(steps)):
            return row
        at += step
    return rot


def delayed_start(note: dict) -> Optional[Tuple[int, int]]:
    """`(T, x)` of a `$83 b d` event: the first call `$F4` steps the swing on
    from `vibtime` 0 in the original's phase, and the offset the note must
    stand at for it, or None.

    A held `$F4` loop is two rows whatever the bound, where an explicit
    triangle is `2 b + 1`, and starts in one phase only: with the steps
    `gt_directions` gives. The player's swing passes that phase once a cycle,
    so the note stays flat up to `2 b - 1` frames longer than the player's."""
    offs, bound, first = note["offsets"], note["bound"], note["first"]
    steps = gt_directions(bound - VIBRATO_CMP_BIAS, 4 * bound)
    for t in range(first, min(first + 2 * bound, note["life"] - bound)):
        x = offs[t - 1]
        ahead = [offs[j] - offs[j - 1]
                 for j in range(t, min(t + 4 * bound, note["life"]))]
        if (ahead == steps[:len(ahead)] and abs(x) in (0, 1, 2, 4)
                and (not x or t > first)
                and abs(x).bit_length() <= note["shift"] + 1):
            return t, x
    return None


def delayed_rows(kept: Dict[int, tuple], start: int, x: int, t_row: int
                 ) -> List[tuple]:
    """The rows of a `$83` event's chain from call `t_row` to the call
    `start` its swing begins on (`delayed_start`): the record's events, the
    wait, shortest delay first so that chains of other waits share the rest,
    and the move to `x`."""
    tl = {t: row for t, row in kept.items() if t >= t_row}
    if any(t >= start - 1 for t in tl):
        raise _Unsupported()
    at = max(tl, default=t_row - 1) + 1
    wave = _last_wave(kept, 1 << 30)
    rows = _lay_out(tl, t_row, at, _last_wave(kept, t_row))
    gap = start - at - bool(x)
    span = GT_WAVE_LAST_DELAY + 1
    short = gap % span
    if short:
        rows.append((short - 1 or wave, GT_WAVE_NO_NOTE))
    rows += [(GT_WAVE_LAST_DELAY, GT_WAVE_NO_NOTE)] * (gap // span)
    if x:
        rows.append((_SYM_UP if x > 0 else _SYM_DOWN, abs(x).bit_length()))
    return rows


def _loop_wait(rows: List[tuple], gap: int) -> None:
    """The shared loop's `gap` calls of nothing: `_wait`'s delay rows, and for
    a one-call gap (a frame of two calls, `-S2`) a null step (`_SYM_NULL`, a
    `$F4` of speed 0 that moves nothing), since the loop is shared by records
    and holds no waveform of its own to write again with no note."""
    if gap == 1:
        rows.append((_SYM_NULL, 0))
    else:
        _wait(rows, [None], gap)


def early_frame_rows(calls) -> int:
    """Rows one frame of the explicit loop takes: the step and the delay that
    holds the other `calls - 1` calls (one row, whatever the tick of a
    `TickGrid` is: `_phase_first_lap` declines a tick of one call or of more
    than a delay row holds)."""
    gap: List[tuple] = []
    _loop_wait(gap, _grid(calls).at(1) - 1)
    return 1 + len(gap)


def early_loop(bound: int, calls, first_row: int, phase: int = 0
               ) -> List[tuple]:
    """The shared explicit triangle of an early class (`early_rows`): `bound`
    ups and `bound` downs of one depth, a frame each, no `vibtime`, closing in
    the jump to `first_row`. A class jumps into it at the row of its phase.
    `calls` is the calls of a tick, or a `TickGrid` whose tick `phase` the
    loop's first step is."""
    rows: List[tuple] = []
    grid = _grid(calls)
    for i in range(2 * bound):
        rows.append(((_SYM_UP if i < bound else _SYM_DOWN), 1))
        _loop_wait(rows, grid.at(phase + i + 1) - grid.at(phase + i) - 1)
    rows.append((GT_WAVE_JUMP, first_row))
    return rows


def _early_last_frame(kept: Dict[int, tuple], calls, first: int) -> int:
    """The frame the class program unrolls its own steps to: the frame of the
    record's last event, and never before `first`."""
    return max(first, _grid(calls).tick_of(max(kept))) if kept else first


def early_after(kept: Dict[int, tuple], end_t: int, bound: int, rot: int,
                calls, first: int) -> int:
    """The loop phase a class enters at: its rotation `rot` advanced past the
    frames the class program unrolls itself (none while the record's program
    has no row after frame `first`)."""
    return (rot + _early_last_frame(kept, calls, first) - first) % (2 * bound)


def early_rows(kept: Dict[int, tuple], end_t: int, bound: int, rot: int,
               calls, first: int, move: Optional[tuple]) -> List[tuple]:
    """An early class's program, WITHOUT the closing jump into the shared loop:
    the record's events with `move` (the swing's offset on frame `first`, a
    `$F1`/`$F2` of up to two depths) on frame `first`'s first call that the
    record's own rows of that frame leave free (a row there that writes
    something keeps its call; one that rewrites the byte already in force goes
    one call after the move), up to the first call of the frame after
    the record's last event (`first + 1` while it has none) where the loop's
    step on the original's phase takes over.

    A record with a row after frame `first` (Zoolook's byte `$1A` record, which
    re-gates at call 15) has the loop's steps unrolled in the class itself up
    to that frame, one `$F1`/`$F2` of one depth a frame in the class's phase
    (`rot` entered on frame `first + 1`), and its events in between. Such a
    row names no note (`GT_WAVE_NO_NOTE`): the original's swing runs on
    through its own re-gate (traced, C:/t/zoolook-early-rows-regate-record-1a)
    and a row that re-bases the pitch on the note would drop it. A later
    row keeps its call (its gate rise is a note onset: moved one call after,
    seven of Zoolook's onsets read a frame late) and the step of its frame
    goes one call after it; at `first` a row that writes keeps its call and
    the MOVE goes after it.
    `_Unsupported` where a row does not fit its frame. `calls` is the calls of
    a frame, or a `TickGrid` (a "frame" is then a tick)."""
    grid = _grid(calls)
    tl, last = _early_timeline(kept, bound, rot, grid, first,
                               [] if move is None else [move])
    return _lay_out(tl, 0, grid.at(last + 1), None)


def _early_timeline(kept: Dict[int, tuple], bound: int, rot: int,
                    grid: TickGrid, first: int, moves: List[tuple]
                    ) -> Tuple[Dict[int, tuple], int]:
    """`early_rows`' rows by program call, and the last tick they fill; `moves`
    are the rows of the offset on tick `first`, one after the other."""
    calls = grid
    t_a, t_b = grid.at(first), grid.at(first + 1)
    last = _early_last_frame(kept, calls, first)
    tl = {t: row for t, row in kept.items() if t < t_a}
    # Rows of frame `first`: one that writes something keeps its call; one
    # that writes the byte already there (`41, no note` after `41`: the very
    # row `_lay_out` puts on a one-call gap) has no time of its own and goes
    # after the move.
    frame = sorted((t, r) for t, r in kept.items() if t_a <= t < t_b)
    idle = [(t, r) for t, r in frame
            if r == (_last_wave(kept, t), GT_WAVE_NO_NOTE)]
    for t, row in frame:
        if (t, row) not in idle:
            tl[t] = row
    # A row of the record after frame `first` keeps its call (its gate rise is
    # a note onset); the step of its frame goes one call after it.
    for t, row in kept.items():
        if t >= t_b:
            tl[t] = ((row[0], GT_WAVE_NO_NOTE)
                     if GT_WAVE_LAST_DELAY < row[0] <= _PLAIN_WAVE_LAST
                     and row[1] == 0 else row)
    cyc = [_SYM_UP] * bound + [_SYM_DOWN] * bound
    for j in range(first + 1, last + 1):
        u = grid.at(j)
        while u in tl:
            u += 1
        if u >= grid.at(j + 1):
            raise _Unsupported()
        tl[u] = (cyc[(rot + j - first - 1) % (2 * bound)], 1)
    for move in moves:
        # The record's rows of frame `first` that write something keep their
        # call, and the move takes the first call of the frame they leave free:
        # a write moved one call after the move lands in the NEXT sample frame
        # for a note whose first call is the last of its (`-m`) group, which
        # wrote Knucklebusters' pulse+sync `$43` a frame late
        # (tests/test_vibrato_phase_early_event_call.py).
        u = t_a
        while u in tl:
            u += 1
        if u >= t_b:
            raise _Unsupported()
        tl[u] = move
    for t, row in idle:
        u = t
        while u in tl:
            u += 1
        if u >= t_b:
            raise _Unsupported()
        tl[u] = row
    return tl, last


def tick_rows(kept: Dict[int, tuple], bound: int, rot: int, grid: TickGrid,
              first: int, moves: List[tuple], loop: List[tuple]
              ) -> Tuple[List[tuple], int]:
    """`(rows, entry)`: `early_rows` for a player behind an entered gate, in as
    few rows as it can be said in, and the row of `loop` (`early_loop`, its
    closing jump left out) they jump to.

    A row of the record that writes the byte already in force and no note
    (`41 80` after `41`) says nothing and is left out: the delay rows hold the
    calls. The wait after the program's last step is the loop's own row, so
    the program jumps INTO the loop there, and at a move that is the loop's
    own step on that step; the first row, the attack's waveform, stays (a
    program cannot open on a jump)."""
    said = {t: row for t, row in kept.items()
            if row != (_last_wave(kept, t), GT_WAVE_NO_NOTE)}
    tl, last = _early_timeline(said, bound, rot, grid, first, moves)
    per = early_frame_rows(grid)
    entry = ((rot + last - first) % (2 * bound)) * per
    cut = grid.at(last) + 1
    if max(tl) < cut:
        rows = _lay_out(tl, 0, cut, None)
        entry -= per - 1
    else:
        rows = _lay_out(tl, 0, grid.at(last + 1), None)
    while len(rows) > 1 and rows[-1] == loop[(entry - 1) % len(loop)]:
        rows.pop()
        entry -= 1
    return rows, entry % len(loop)


def wave_rows(blob: bytes) -> int:
    """The wavetable rows `blob` holds."""
    return blob[_layout(blob)[1]]


def _per_frame(name: bytes) -> bool:
    """Whether the writer's `NN:b5-b6-b7` name carries effect bit $01."""
    parts = name.split(b"\x00")[0].decode("latin-1").strip().split("-")
    try:
        return len(parts) == 3 and bool(int(parts[2], 16) & EFFECT_PER_FRAME)
    except ValueError:
        return False


def share_programs(blob: bytes, drums_own: bool = False) -> bytes:
    """`blob` with every wavetable program that is the same rows as another, or
    as another's last rows, kept once, and the rows nothing points at dropped:
    the instruments', the `CMD_SETWAVEPTR` rows' and the jumps' pointers
    follow. Nothing plays differently -- a program is a pointer and the rows
    from there to its `$FF` -- and the room is what the phase classes are laid
    in.

    `drums_own` (`drum_pre_onset` runs after this): a per-frame (drum)
    record's program is kept once only among drum records of one release. That
    pass writes the record's own release into its program and declines one
    that records of another release, or of no drum, share
    (Formula_1_Simulator: 11 records written, 6 with the programs merged)."""
    instr_at, tables_at, patt_at, pats = _layout(blob)
    wtbl, ptbl, ftbl, stbl = _read_tables(blob, tables_at, patt_at)
    size = len(wtbl)
    at_rec = [instr_at + 1 + k * _RECORD_LEN + _WAVE_AT
              for k in range(blob[instr_at])]
    at_cmd = [start + r * 4 + 3 for start, nrows in pats for r in range(nrows)
              if blob[start + r * 4 + 2] == CMD_SETWAVEPTR]
    used = {blob[at] for at in at_rec + at_cmd if blob[at]}
    if any(p > size for p in used) or not wtbl or wtbl[-1][0] != GT_WAVE_JUMP:
        return blob
    reach: set = set()
    todo = sorted(used)
    while todo:
        a = todo.pop()
        while a not in reach:
            if not 1 <= a <= size:
                return blob                 # runs off the table: not read
            reach.add(a)
            left, right = wtbl[a - 1]
            if left == GT_WAVE_JUMP:
                if right:
                    todo.append(right)
                break
            a += 1
    runs: List[List[int]] = [[]]
    for a in range(1, size + 1):
        if a in reach:
            runs[-1].append(a)
        if wtbl[a - 1][0] == GT_WAVE_JUMP:
            runs.append([])
    runs = [run for run in runs if run]
    same = {a: a for a in reach}            # row -> the row kept for it
    entered: Dict[int, set] = {}            # row -> what enters it
    for at in at_rec:
        rec = blob[at - _WAVE_AT:at - _WAVE_AT + _RECORD_LEN]
        entered.setdefault(blob[at], set()).add(
            rec[_SR_AT] if drums_own and _per_frame(bytes(rec[_NAME_AT:]))
            else None)
    for at in at_cmd:
        entered.setdefault(blob[at], set()).add(None)

    def drum(run):
        """None for a run no drum record starts; the one release of the drum
        records that start it at its first row; else the run itself."""
        kinds = {k for a in run for k in entered.get(a, ())}
        if kinds <= {None}:
            return None
        if len(kinds) == 1 and all(a == run[0] or a not in entered
                                   for a in run):
            return (kinds.pop(), len(run))
        return tuple(run)

    def key(run):
        out = []
        for a in run:
            left, right = wtbl[a - 1]
            if left == GT_WAVE_JUMP and right:
                right = (("own", run[-1] - right) if run[0] <= right <= run[-1]
                         else ("row", same[right]))
            out.append((left, right))
        return out

    while True:
        kept: List[tuple] = []
        now = {}
        for run in sorted(runs, key=lambda x: (-len(x), x[0])):
            mine = key(run)
            kind = drum(run)
            twin = next((other for rows, other, theirs in kept
                         if theirs == kind and rows[-len(mine):] == mine), run)
            if twin is run:
                kept.append((mine, run, kind))
            for a, b in zip(reversed(run), reversed(twin)):
                now[a] = b
        if now == same:
            break
        same = now
    order = [a for run in sorted(k[1] for k in kept) for a in run]
    moved = {a: i + 1 for i, a in enumerate(order)}
    to = {a: moved[b] for a, b in same.items()}
    rows = [(left, to[right] if left == GT_WAVE_JUMP and right else right)
            for left, right in (wtbl[a - 1] for a in order)]
    out = bytearray(blob)
    for at in at_rec + at_cmd:
        if out[at]:
            out[at] = to[out[at]]
    res = out[:tables_at]
    for table in (rows, ptbl, ftbl, stbl):
        res += bytes([len(table)])
        res += bytes(left for left, _right in table)
        res += bytes(right for _left, right in table)
    return bytes(res + out[patt_at:])


def _fitted(blob: bytes, sid: SidFile, det: Detection, multiplier: int,
            keep_tied: bool = False) -> bytes:
    """`blob` with its wavetable programs in the fewest rows (`fit_programs`),
    for rows of the player's own lengths: any number of them ends less than a
    frame off as many mean ones."""
    speeds = _gw_tempo.find_song_speeds(sid, det)
    row = speeds.exact_row(0) if speeds is not None else None
    if row is None or (row * multiplier).denominator != 1:
        return blob
    drums_own = getattr(det, "drums_own", False)
    return share_programs(fit_programs(
        share_programs(blob, drums_own), int(row * multiplier), multiplier,
        keep_tied), drums_own)


def fit_programs(blob: bytes, row_calls: int, slack: int = 0,
                 keep_tied: bool = False, mixed: bool = False) -> bytes:
    """`blob` with each wavetable program said in the fewest rows that play the
    same (`held_stair.fit_program`): a song whose rows are all `row_calls`
    calls long, else unchanged. `slack`: the calls a stretch of them may be off.
    `mixed`: a song whose subtunes have rows of other lengths too.

    How long a program runs is the longest stretch from what starts it, a note
    that is no tie or a `CMD_SETWAVEPTR` row, to the next such note, over every
    orderlist and across its restart. A record with a vibrato of its own keeps
    its rows (a waveform row on the note clears `vibtime`).

    `keep_tied`: nor is a swinging record's program said again where a tie
    runs under it and it would leave note rows out."""
    instr_at, tables_at, patt_at, pats = _layout(blob)
    wtbl, ptbl, ftbl, stbl = _read_tables(blob, tables_at, patt_at)
    at_cmd = [start + r * 4 + 3 for start, nrows in pats for r in range(nrows)
              if blob[start + r * 4 + 2] == CMD_SETWAVEPTR
              and blob[start + r * 4 + 3]]
    tempos = {blob[start + r * 4 + 3] for start, nrows in pats
              for r in range(nrows) if blob[start + r * 4 + 2] == CMD_SETTEMPO}
    if tempos - {row_calls}:
        if not mixed or min(tempos) < 3 or max(tempos) >= _TEMPO_ONE_VOICE:
            return blob
        # What a program is long by is counted in the longest row, what it is
        # early by in the shortest.
        tempos.add(row_calls)
    least, most = min(tempos | {row_calls}), max(tempos | {row_calls})
    recs = [instr_at + 1 + k * _RECORD_LEN for k in range(blob[instr_at])]
    longest: Dict[int, int] = {}            # program -> calls, `_LONG` no end
    quiet: Dict[int, int] = {}              # ... -> the pitch is left alone
    still: Dict[int, int] = {}              # ... -> and so is `vibtime`
    tied: set = set()           # programs a tie runs under, or loads again
    for _span, order in zip(*_tracks_of(blob)):
        lane: List[tuple] = []
        entries = _uv._rows(bytes(order), pats, blob)
        begins = []
        for _i, p, repeat, _trans, rows in entries:
            begins.append(len(lane))
            at = pats[p][0]
            lane += [row + (blob[at + r * 4 + 3],)
                     for r, row in enumerate(rows)] * repeat
        again = _restart_entry(bytes(order), entries)
        lap = len(lane)
        if again is not None:
            lane += lane[begins[again]:]
        cur = 1                             # gplay.c starts on instrument 1
        live: Dict[int, int] = {}           # program -> the row it started on

        def ended(row):
            for ptr, began in live.items():
                longest[ptr] = max(longest.get(ptr, 0),
                                   _LONG if row is None
                                   else (row - began) * most + slack)

        for r, (n, k, c, data) in enumerate(lane):
            cur = k or cur
            if GT_FIRST_NOTE <= n <= GT_LAST_NOTE and c == CMD_TONEPORTA:
                tied.update(live)
                if cur <= len(recs):
                    tied.add(blob[recs[cur - 1] + _WAVE_AT])
            if GT_FIRST_NOTE <= n <= GT_LAST_NOTE and c != CMD_TONEPORTA:
                ended(r)
                live = {}
                if r >= lap:
                    break
                ptr = blob[recs[cur - 1] + _WAVE_AT] if cur <= len(recs) else 0
                if ptr:
                    live[ptr] = r
            if c == CMD_SETWAVEPTR and data and r < lap:
                live.setdefault(data, r)
            if c in _PITCH_COMMANDS:
                # `CMD_VIBRATO 00` moves `vibtime` alone (no delay before it).
                for ptr, began in live.items():
                    for calls in ((still,) if c == CMD_VIBRATO and not data
                                  else (still, quiet)):
                        calls[ptr] = min(calls.get(ptr, _LONG),
                                         (r - began) * least - slack)
        else:
            ended(None)
    entered = {blob[at] for at in at_cmd}
    named: Dict[int, List[int]] = {}
    for at in recs:
        if blob[at + _WAVE_AT]:
            named.setdefault(blob[at + _WAVE_AT], []).append(at)
    said: Dict[int, tuple] = {}
    delay_more: Dict[int, int] = {}         # program -> `vibdelay` made good
    split: Dict[int, tuple] = {}
    for start in entered - set(named):
        got = _gw_held.unwind(wtbl, start)
        cut = (_gw_held.split_run(got[0], row_calls)
               if got is not None and got[1] is None and least == most
               else None)
        if cut is not None and all(
                r + cut[1] < nrows and not any(
                    blob[at + (r + q) * 4 + 2] or blob[at + (r + q) * 4 + 3]
                    or GT_FIRST_NOTE <= blob[at + (r + q) * 4] <= GT_LAST_NOTE
                    for q in range(1, cut[1] + 1))
                for at, nrows in pats for r in range(nrows)
                if blob[at + r * 4 + 2] == CMD_SETWAVEPTR
                and blob[at + r * 4 + 3] == start):
            split[start] = cut
    reach: set = set()
    for start in sorted(set(named) | entered):
        got = _gw_held.unwind(wtbl, start)
        if got is None:
            return blob
        if start in split:
            front, _later, _left, row = split[start]
            said[start] = (front + [row], -1)
            continue
        swings = [blob[at + _VIBDELAY_AT] for at in named.get(start, ())
                  if blob[at + _STBL_AT]]
        calm = quiet.get(start, _LONG)
        if swings:
            # A row said again also clears `vibtime` and is a call the delay
            # does not count: before the swing starts only the second matters.
            calm = min(still.get(start, _LONG), 0 if got[1] is not None or not min(swings) else
                       _gw_held.swing_call(got[0], min(swings)))
        fitted = _gw_held.fit_program(
            *got, None if swings else longest.get(start), calm)
        # A tie reloads `vibdelay` and leaves the program running
        # (gplay.c:352-354, player.s `mt_newnoteinit`): the delay made good
        # for the note rows left out would be too long behind it.
        more = (_gw_held.notes_said(got[0]) - _gw_held.notes_said(fitted[0])
                if swings else 0)
        if (len(fitted[0]) < len(got[0])
                and not ((keep_tied or mixed) and more and start in tied)):
            said[start] = fitted
            if swings:
                delay_more[start] = more
            continue
        at = start                          # as it is, its jumps with it
        while at not in reach:
            reach.add(at)
            left, right = wtbl[at - 1]
            at = right if left == GT_WAVE_JUMP else at + 1
            if not at:
                break
    kept = sorted(reach)
    to = {at: j + 1 for j, at in enumerate(kept)}
    rows = [(left, to[right] if left == GT_WAVE_JUMP and right else right)
            for left, right in (wtbl[at - 1] for at in kept)]
    at_row = dict(to)
    for start, (prog, back) in said.items():
        at_row[start] = len(rows) + 1
        rows += prog + [(GT_WAVE_JUMP,
                         0 if back is None else at_row[start] + (
                             back if back >= 0 else len(prog) - 1))]
    tails: Dict[tuple, int] = {}
    for _front, _later, left_over, row in split.values():
        if left_over and (row, left_over) not in tails:
            tails[row, left_over] = len(rows) + 1
            rows += [row] * left_over + [(GT_WAVE_JUMP, 0)]
    if len(rows) > 255:
        return blob
    pointers = [r + _WAVE_AT for r in recs if blob[r + _WAVE_AT]] + at_cmd
    rows, moved = _gw_held.merge_tails(
        rows, sorted({at_row[blob[at]] for at in pointers}
                     | set(tails.values())))
    if len(rows) >= len(wtbl):
        return blob
    out = bytearray(blob)
    for at in pointers:
        out[at] = moved[at_row[out[at]]]
    for at in recs:
        more = delay_more.get(blob[at + _WAVE_AT], 0)
        if more and blob[at + _STBL_AT]:
            out[at + _VIBDELAY_AT] += more
    for at in at_cmd:
        if blob[at] in split:
            _front, later, left_over, row = split[blob[at]]
            out[at - 1 + later * 4] = CMD_SETWAVEPTR
            out[at + later * 4] = moved[tails[row, left_over]] if left_over else 0
    res = out[:tables_at]
    for table in (rows, ptbl, ftbl, stbl):
        res += bytes([len(table)])
        res += bytes(left for left, _right in table)
        res += bytes(right for _left, right in table)
    return bytes(res + out[patt_at:])


def unroll_repeats(blob: bytes, subtune: int) -> bytes:
    """`blob` with each `repeat` of `subtune`'s orderlists written out as so
    many entries, where the list has the room (`GT_MAX_SONG_LEN`): the plays of a
    repeated pattern meet the triangle in different phases, which one entry
    cannot name (`lost["repeat"]`). A repeat of a pattern with no note in it
    stays. The restart position follows."""
    pats = _layout(blob)[3]
    pos = HEADER_LEN + 1
    out = bytearray(blob[:pos])
    for t in range(3 * blob[HEADER_LEN]):
        n = blob[pos]
        order = blob[pos + 1:pos + n + 2]
        pos += n + 2
        if t // 3 != subtune:
            out += bytes([n]) + order
            continue
        lane: List[int] = []
        where: Dict[int, int] = {}
        i = 0
        while i < len(order) and order[i] != GT_ORDER_RESTART:
            where[i] = len(lane)
            b = order[i]
            if (GT_REPEAT < b < GT_TRANSPOSE_DOWN and i + 1 < len(order)
                    and order[i + 1] < len(pats)
                    and any(GT_FIRST_NOTE <= blob[pats[order[i + 1]][0] + 4 * r]
                            <= GT_LAST_NOTE
                            for r in range(pats[order[i + 1]][1]))):
                where[i + 1] = len(lane)
                lane += [order[i + 1]] * (b - GT_REPEAT + 1)
                i += 2
            else:
                lane.append(b)
                i += 1
        tail = order[i:]
        if (len(tail) != 2 or tail[1] not in where
                or len(lane) + 1 > GT_MAX_SONG_LEN):
            out += bytes([n]) + order
            continue
        out += bytes([len(lane) + 1]) + bytes(lane) + bytes(
            [GT_ORDER_RESTART, where[tail[1]]])
    return bytes(out + blob[pos:])


def simulate(rows: List[tuple], stbl: List[tuple], start: int, calls: int,
             shift: int, switch: Optional[Tuple[int, int]] = None
             ) -> List[int]:
    """The swing, in depths about the note, after each of `calls` play calls of
    the program at 1-based row `start` (a test's reading of what a class
    emits): gplay.c's wavetable loop -- a delay row `d` holds `d + 1` calls,
    `$FF` jumps for free -- and its `$F4` (`CMD_VIBRATO`, `vibtime` from 0) and
    `$F1`/`$F2` rows. A note-relative entry `(0x80 | cmp, r)` moves
    `1 << (shift - r)` depths, a plain `(cmp, 0)` entry none. `switch` is
    `(call, row)`: the pointer is set to `row` on that call before its row is
    read, as a `CMD_SETWAVEPTR` on a pattern row's tick 0 does."""
    ptr, wavetime, vt, pos, out = start, 0, 0, 0, []
    for call in range(calls):
        if switch is not None and call == switch[0]:
            ptr, wavetime = switch[1], 0       # `CMD_SETWAVEPTR`, tick 0
        left, right = rows[ptr - 1]
        if left <= GT_WAVE_LAST_DELAY:
            if left != wavetime:
                wavetime += 1
                out.append(pos)
                continue
        elif left >= GT_WAVE_FIRST_CMD and left != GT_WAVE_JUMP:
            cmd = left - GT_WAVE_FIRST_CMD
            lft, rgt = stbl[right - 1]
            move = (1 << max(0, shift - rgt)) if lft >= SPEED_NOTE_RELATIVE else 0
            if cmd == 4:
                cmp_value = lft & 0x7F
                if vt < 0x80 and vt > cmp_value:
                    vt ^= 0xFF
                vt = (vt + 2) & 0xFF
                pos += -move if vt & 1 else move
            elif cmd == 1:
                pos += move
            elif cmd == 2:
                pos -= move
        elif (GT_WAVE_LAST_DELAY < left <= _PLAIN_WAVE_LAST
                and right != GT_WAVE_NO_NOTE):
            pos = 0                     # a note row re-bases (gplay.c:717-726)
        wavetime = 0
        ptr += 1
        if rows[ptr - 1][0] == GT_WAVE_JUMP:
            ptr = rows[ptr - 1][1]
        out.append(pos)
    return out


def _kept_events(events: Dict[int, tuple], slides: bool = False
                 ) -> Dict[int, tuple]:
    """`vibrato_hold`'s reading of a program's own rows: a waveform row that
    is not the attack re-bases the pitch on no note.

    `slides` (a record `GATE3_VERIFIED` reads): after a slide row or a row on
    another note the pitch is off the note, and a waveform row on `+0` is what
    puts it back (Nemesis' `$0C0A` record: three `$F2` rows, then `65 00` on
    frame 4; its `$14A9`: two absolute-note rows, then `65 00`), so it keeps
    its note."""
    kept: Dict[int, tuple] = {}
    gate = None
    slid = False
    for t in sorted(events):
        left, right = events[t]
        if GT_WAVE_LAST_DELAY < left <= _PLAIN_WAVE_LAST:
            rising = bool(left & 1) and gate is not True
            gate = bool(left & 1)
            if t > 0 and right == 0 and not rising and not (slides and slid):
                right = GT_WAVE_NO_NOTE
            # A row on an absolute or offset note moves the pitch off the
            # note as a slide does.
            slid = right not in (0, GT_WAVE_NO_NOTE)
        elif left in (WAVECMD_PORTAUP, WAVECMD_PORTADOWN):
            slid = True
        kept[t] = (left, right)
    return kept


def respell(body: bytearray, nrows: int, mapping: Dict[int, tuple],
            name_first: Optional[int] = None,
            ties: Optional[Dict[int, tuple]] = None,
            hold: bool = False
            ) -> Tuple[bytearray, Optional[int]]:
    """`(body, live)`: `body` with every NOTE row that follows a mapped row
    and names no instrument naming the base it played under -- and nothing
    else (the caller writes the mapped rows). `unison_vibrato._respell` also
    names the base on the first row after a clone, a rest, which is wrong
    here: the packed player re-reads the current instrument's vibrato
    parameter at the tick 0 of every row with no command (player.s
    `mt_tick0_0`), and with a vibrato delay of 0 runs it at once, so the base
    record's per-call vibrato would start on top of the clone's program. A
    clone therefore stays the current instrument across rests.

    `ties` are rows the caller also names the clone on (`TIE_KEEPS_CLONE`):
    they leave the clone current as a mapped row does.

    `hold`: a row with no note that names an instrument while a clone is live
    (`unison_vibrato._respell`'s way back from its own clone) names nothing
    here, and the next note that names none gets that instrument: named on the
    held note it would start the record's own vibrato over the class's.

    `name_first` is the base instrument the pattern's first note plays under
    when the pattern before it left a clone live: the first note row that
    names nothing names it. `live` is the base a clone still in effect at the
    pattern's end wants restored on the next pattern's first note, or None."""
    out = bytearray(body)
    eff = name_first
    live = name_first is not None
    for r in range(nrows):
        n, k = out[r * 4], out[r * 4 + 1]
        if n == 0xFF:               # patterns.GT_END_PATTERN
            break
        if r in mapping or (ties and r in ties):
            eff = (mapping[r] if r in mapping else ties[r])[0]
            live = True
            continue
        if k and hold and live and not GT_FIRST_NOTE <= n <= GT_LAST_NOTE:
            out[r * 4 + 1], eff = 0, k
            continue
        if k:
            eff, live = k, False
            continue
        if live and GT_FIRST_NOTE <= n <= GT_LAST_NOTE:
            out[r * 4 + 1] = eff
            live = False
    return out, (eff if live else None)


def share_copies(copies: Dict[int, dict], over: int) -> Optional[Dict[int, int]]:
    """Which pattern copies to drop, and for which other each: `{dropped:
    kept}`, `over` of them, or None where there are not as many to be had.

    `copies` is, by number, `alike` (what two copies must agree in to stand in
    for each other: all of the pattern but the chains its notes start) and
    `notes`, `{row: {chain: frames}}`, the frames its plays hold each of its
    notes for by the chain the note was to start (as `weight` counts them, a
    late frame less than an early one). The next to go is the copy
    whose plays lose fewest frames of the original's phase in another's hands,
    the first of them on a tie; the copy that takes them counts them as its
    own from then on."""
    left = {j: (c["alike"], {r: dict(v) for r, v in c["notes"].items()},
                dict(c["chains"])) for j, c in copies.items()}
    gone: Dict[int, int] = {}

    def lost(j: int, k: int) -> int:
        """The frames in phase in `j` that would not be under `k`'s chains."""
        _alike, notes, own = left[j]
        return sum(v.get(own[r], 0) - v.get(left[k][2][r], 0)
                   for r, v in notes.items())

    while len(gone) < over:
        pairs = [(lost(j, k), j, k) for j in left for k in left
                 if j != k and left[j][0] == left[k][0]]
        if not pairs:
            return None
        _least, j, k = min(pairs)
        for r, v in left[j][1].items():
            for chain, frames in v.items():
                into = left[k][1][r]
                into[chain] = into.get(chain, 0) + frames
        del left[j]
        gone = {a: k if b == j else b for a, b in gone.items()}
        gone[j] = k
    return gone


def _restart_entry(order: bytes, entries: list) -> Optional[int]:
    """The index into `entries` (`_uv._rows` of `order`) the orderlist's
    restart (`$FF pos`) goes back to, or None."""
    for q in range(len(order) - 1):
        if order[q] == GT_ORDER_RESTART:
            pos = order[q + 1]
            return next((n for n, ent in enumerate(entries)
                         if ent[0] >= pos), None)
    return None


def _quiet_to_note(rows: Optional[list]) -> Optional[bool]:
    """Whether the rows reach their first NOTE with no pitch command on or
    before it (True), meet one (False), or hold no note (None)."""
    if rows is None:
        return None
    for n, _k, c in rows:
        if c in _PITCH_COMMANDS:
            return False
        if GT_FIRST_NOTE <= n <= GT_LAST_NOTE:
            return True
    return None


def _quiet_ahead(tail: Optional[list], entries: list, start: int
                 ) -> Optional[bool]:
    """`_quiet_to_note` of `tail`, and where it holds no note at all of the
    entries from `start` on, one after the other: the first of them that holds
    a note or a pitch command answers (a program that runs on to a pattern
    with no note in it runs on to the next)."""
    verdict = _quiet_to_note(tail)
    while verdict is None and start < len(entries):
        verdict = _quiet_to_note(entries[start][4])
        start += 1
    return verdict


def _tie_runs_through(entries: list, e: int, trans: int, pitch: int, pats,
                      instant_tie) -> bool:
    """Whether the entry after `e` opens, before any other note or pitch
    command, on an instant tie to `pitch` at the transposition `trans` that
    reaches a NOTE with no pitch command on the way (`OWN_TIE_THROUGH`): the
    cycle of the note before it may run through."""
    _i, p, repeat, tr, rows = entries[e + 1]
    if repeat != 1 or tr != trans:
        return False
    h = next((q for q, row in enumerate(rows)
              if row[2] in _PITCH_COMMANDS
              or GT_FIRST_NOTE <= row[0] <= GT_LAST_NOTE), None)
    if h is None or rows[h][0] != pitch or not instant_tie(
            rows[h], pats[p][0] + h * 4):
        return False
    return _quiet_ahead(rows[h + 1:], entries, e + 2) is True


def depth_unit(sid: SidFile, pitches, shift: int) -> Optional[int]:
    """The player's swing step, `(freq(n) - freq(n - 1)) >> shift`, for the
    single Goattracker note `n` all of `pitches` name, read out of the
    player's own frequency table (`find_freq_table`: the word at `2 * index`,
    `index = n - table.shift`). None where the notes are not one pitch, the
    table is not found or the step is not a positive value under `$8000`
    (the speed table reads the left byte's top bit as note-relative)."""
    if len(set(pitches)) != 1:
        return None
    table = find_freq_table(sid)
    if table is None:
        return None
    index = next(iter(pitches)) - table.shift
    if not 1 <= index < table.length:
        return None
    at = sid.to_offset(table.addr) + 2 * (index - 1)
    if at < 0 or at + 3 >= len(sid.data):
        return None
    d = sid.data
    here = d[at + 2] | (d[at + 3] << 8)
    below = d[at] | (d[at + 1] << 8)
    unit = (here - below) >> shift
    return unit if 0 < unit < 0x4000 else None


def _entry(stbl: List[tuple], entry: tuple) -> int:
    """The 1-based speed-table row of `entry`, added where absent."""
    if entry not in stbl:
        stbl.append(entry)
    return stbl.index(entry) + 1


def _tracks_of(blob: bytes):
    pos = HEADER_LEN
    subtunes = blob[pos]
    pos += 1
    spans = []
    for _ in range(subtunes * 3):
        spans.append((pos + 1, pos + blob[pos] + 2))
        pos += blob[pos] + 2
    return spans, [list(blob[a:b]) for a, b in spans]


def drop_unplayed_from(blob: bytes, before: Optional[bytes] = None
                       ) -> Tuple[bytes, int]:
    """`(blob, dropped)`: the finished `.sng` without the patterns no orderlist
    names, the rest renumbered in order. With `before` (the bytes the pass was
    handed) only the patterns the pass itself left unplayed go: one already
    unplayed there is the song's own, kept where `prune` is off. `convert`'s own drop
    (`patterns.drop_unplayed_patterns`) runs BEFORE this module's pass, which
    repoints every position it phases at a copy and so leaves the source
    unplayed (Thanatos [0,1,4], Zoolook 5, ...); this asks the question again
    of the bytes. Nothing is dropped if an orderlist names an index the table
    does not hold. Orderlist and pattern lengths are unchanged per entry, so
    only the pattern bytes and the count move."""
    instr_at, _tables_at, patt_at, pats = _layout(blob)
    spans, tracks = _tracks_of(blob)
    refs = set(pattern_references(tracks))
    n = len(pats)
    if not refs or max(refs) >= n:
        return blob, 0
    if before is not None:
        old_pats = _layout(before)[3]
        old_refs = set(pattern_references(_tracks_of(before)[1]))
        # The pass appends copies and never renumbers: indices below the old
        # count are the old patterns.
        refs |= {i for i in range(len(old_pats)) if i not in old_refs}
    if len(refs) == n:
        return blob, 0
    remap = {i: j for j, i in enumerate(sorted(refs))}
    out = bytearray(blob)
    for (a, _b), track in zip(spans, tracks):
        expect = False
        for k, v in enumerate(track):
            if expect:
                expect = False
            elif v == GT_ORDER_RESTART:
                expect = True
            elif v < GT_COMMAND_FLOOR:
                out[a + k] = remap[v]
    res = bytearray(out[:patt_at])
    res.append(len(refs))
    for i in sorted(refs):
        start, rows = pats[i]
        res += out[start - 1:start + rows * 4]
    return bytes(res), n - len(refs)


def unroll_laps(blob: bytes, sid: SidFile, det: Detection) -> Optional[bytes]:
    """`blob` with the read subtune's orderlists laid out once per lap for as
    many laps as `WEIGHT_WINDOW` frames take, or None.

    A tune whose lap is shorter than the window meets the free-running
    triangle in a different phase every lap (Delta_Mix-E-Load_loader: 64
    rows, 211 frames, the counter state at a lap's start repeats only every
    20 laps), which one pattern per orderlist position cannot name: the
    first lap's notes are the only ones the pass walks. Laying the laps out
    gives the pass a position per lap, so each lap's notes get their own
    pattern copy (`bodies` dedup the laps whose classes agree). Only the
    plain case: every orderlist is pattern numbers and no command, ends
    `$FF 00`, and the three voices' laps are of one row count, so they stay
    together. The same lap laid out for the files that carry a repeat or
    transposition byte and a lap under the window (Thanatos 2880 frames,
    Dragons_Lair_Part_II 3051, Pandora 7491; commands laid out as they are)
    read `aud` .9614 -> .9612, .9562 -> .9552 (`bend` .76 -> .53) and .9484
    -> .9486 at v0.5.727, `-t 180 --presets --sound`: not adopted
    (C:/t/delta-mix-vibrato-phase-duration-gate, historical)."""
    if effective_gate_skip(sid):
        return None
    read = read_subtune(blob, sid)
    clock = _clock_cells(sid, read[0]) if read is not None else None
    if read is None or clock is None or first_active(sid, det) is None:
        return None
    try:
        _i, _t, _p, pats = _layout(blob)
    except ValueError:
        return None
    spans, tracks = _tracks_of(blob)
    sub = read[1]
    mine = tracks[3 * sub:3 * sub + 3]
    if len(mine) != 3:
        return None
    lap_rows = None
    for order in mine:
        if (len(order) < 3 or order[-2] != GT_ORDER_RESTART or order[-1] != 0
                or any(b >= len(pats) for b in order[:-2])):
            return None
        walked = _uv._rows(bytes(order[:-2]), pats, blob)
        # Row 0 names the instrument, so no lap starts on the one the lap
        # before ended on and the first lap is no different from the rest.
        first_row = pats[walked[0][1]][0] if walked else None
        if first_row is None or not (GT_FIRST_NOTE <= blob[first_row]
                                     <= GT_LAST_NOTE and blob[first_row + 1]):
            return None
        rows = sum(rep * len(rr) for _i, _p, rep, _t, rr in walked)
        if lap_rows not in (None, rows):
            return None
        lap_rows = rows
    frames = row_frames(clock, lap_rows)
    lap = frames[-1] - frames[0]
    if lap <= 0 or lap >= WEIGHT_WINDOW:
        return None
    entries = max(len(o) - 2 for o in mine)
    laps = min(WEIGHT_WINDOW // lap + 1, 250 // entries)
    if laps < 2:
        return None

    def laid(count: int, restart_lap: int = 0) -> bytes:
        out = bytearray(blob[:spans[3 * sub][0] - 1])
        for t, (a, b) in enumerate(spans):
            if 3 * sub <= t < 3 * sub + 3:
                order = tracks[t]
                body = bytes(order[:-2]) * count
                out += (bytes([len(body) + 1]) + body
                        + bytes([GT_ORDER_RESTART,
                                 restart_lap * len(order[:-2])]))
            else:
                out += blob[a - 1:b]
        out += blob[spans[-1][1]:]
        return bytes(out)

    longer = laid(laps)
    # Where the lap-start state repeats the orderlist closes on itself: lap
    # `pre + period` is lap `pre` again, in the clock's gates and in each
    # voice's counter and direction, and the pattern rows are the same every
    # lap, so the laid-out laps are the whole tune and not only the first
    # `WEIGHT_WINDOW` frames of it.
    trace: dict = {}
    note_phases(longer, sid, det, trace=trace)
    if len(trace.get("after", ())) != 3:
        return longer
    marks = [trace["frames"][k * lap_rows] for k in range(laps)]
    ticks = _clock_ticks(clock, marks[-1] + 1)
    state = [(ticks[f], tuple(trace["after"][v][f] for v in range(3)))
             for f in marks]
    for period in range(1, laps // 2 + 1):
        for pre in range(0, laps - 2 * period + 1):
            if all(state[k] == state[k + period]
                   for k in range(pre, laps - period)):
                return laid(pre + period, pre)
    return longer


def _clock_ticks(cells, count: int) -> List[Tuple[int, int]]:
    """`(outer, inner)` the row clock holds at the start of each of the first
    `count` calls (`fetch_frames`' own step, with no row fetched)."""
    outer, inner, frames, skip = cells
    out = []
    for call in range(count):
        out.append((outer, inner))
        if call == 0:
            continue                    # the new-song call steps no gate
        outer -= 1
        if outer < 0:
            outer = skip
        else:
            inner -= 1
            if inner < 0:
                inner = frames - 1
    return out


def tie_chains(notes: list, classes: dict, made: dict, taken: dict,
               loops: dict, wtbl: list, m: int, sid: SidFile,
               det: Detection, loop_key: Callable, concrete: Callable
               ) -> Tuple[Dict[tuple, int], Dict[tuple, int]]:
    """`(chain_at, chain_of)`: the wavetable rows `TIE_CHAINS` appends to
    `wtbl`, keyed `(record, rotation, A)`, and the chain row each phased note's
    tied segment starts, keyed by the note's place.

    The row after the tie runs at call `R` after the tie row's own (`R` the
    row's calls, `row_len * m`), and `CMD_SETWAVEPTR` on its tick 0 puts the
    chain's first row on that very call (gplay.c:437, then `WAVEEXEC`): the
    frame it lands on is `(R * idx % m + R) // m` frames after the tie's, from
    the row's place on the song's grid (`R * idx` calls from the first row's,
    which the first segment's exactness says starts a frame). The chain is a
    move to the original's offset on that frame (`A`, up to two depths) and the
    delay to the same call of the next frame, then a jump into the record's
    shared loop at the cycle row of the original's step on that next frame
    (`cycle_rotation`): one step a frame, the move being the landing frame's.
    A note whose segment is not read (a grid that does not place the tie on
    the frame the original does, an offset that is no triangle) keeps the
    loop's own phase."""
    speeds = _gw_tempo.find_song_speeds(sid, det)
    row_len = speeds.exact_row(0) if speeds is not None else None
    if row_len is None or (row_len * m).denominator != 1:
        return {}, {}
    row_calls = int(row_len * m)
    # Where on its frame our grid starts the first row: the call phase `c0`
    # whose `(row_calls * i + c0) // m` is the frame the original fetches row
    # `i` on, for every row of the lap (Delta_Mix: 2, the one phase of ten that
    # holds for all 1300 rows read; the two clocks differ in where they put the
    # extra frame of a row, and the call a row starts on follows from it).
    frames = next((n["tie2"]["frames"] for n in notes if n.get("tie2")), None)
    if frames is None:
        return {}, {}
    fit = [c for c in range(m)
           if all((row_calls * i + c) // m == frames[i] - frames[0]
                  for i in range(len(frames)))]
    if len(fit) != 1:
        return {}, {}
    c0 = fit[0]
    in_made = {place: key[0] for key in made
               for place in classes[key]["notes"]}
    weight: Dict[tuple, float] = {}
    where: Dict[tuple, tuple] = {}
    for note in notes:
        k = in_made.get(note["place"])
        t2 = note.get("tie2")
        if k is None or t2 is None:
            continue
        info = taken[k]
        c_tie = row_calls * t2["idx"] + c0
        if c_tie // m != t2["rel"]:
            continue
        # The pointer's row is `TIE_CHAIN_ROW` on. The frame fit above anchors
        # a row's gate rise, which the wavetable's first row writes on the call
        # after the row's tick 0 (siddump of the packed song at one call a
        # frame, Delta_Mix voice 1: `$40` at call 61, `$41` and the first
        # waveform row at 62), so the tick 0 the pointer is set on, and the
        # re-base that runs on it, is one call before the row's anchor and the
        # move after it on the anchor itself.
        pos = c_tie % m + TIE_CHAIN_ROW * row_calls
        land = pos // m
        cls = classify(dict(offsets=t2["offsets"], bound=note["bound"],
                            life=t2["life"], first=land), explicit=True)
        if cls is None:
            continue
        rot, a = cls
        if abs(a) > 2 or (abs(a) == 2 and not info.get("unit")
                          and info["shift"] < 1):
            continue
        key = (k, rot, a)
        where[note["place"]] = key
        weight[key] = weight.get(key, 0) + (t2["life"] - land) * (
            1 if note["frame"] < WEIGHT_WINDOW else LATE_WEIGHT)

    def rows_for(key):
        k, rot, a = key
        wave = _last_wave(taken[k]["kept"], 1 << 30)
        if wave is None:
            raise _Unsupported()
        rows: List[tuple] = [(wave, 0)]         # the base the move is from
        if a:
            rows.append((_SYM_UP if a > 0 else _SYM_DOWN, abs(a)))
            _wait(rows, [wave], m - 1)
        else:
            _wait(rows, [wave], m)
        rows.append((GT_WAVE_JUMP,
                     loops[loop_key(taken[k])] + rot * early_frame_rows(m)))
        return rows

    chain_at: Dict[tuple, int] = {}
    ok = {}
    for key in weight:
        try:
            ok[key] = rows_for(key)
        except _Unsupported:
            pass
    for key in sorted(ok, key=lambda c: (-weight[c] / len(ok[c]), c)):
        rows = ok[key]
        if len(wtbl) + len(rows) > GT_MAX_TABLELEN:
            continue
        chain_at[key] = len(wtbl) + 1
        wtbl.extend(concrete(rows, taken[key[0]]))
    return chain_at, {place: chain_at[key] for place, key in where.items()
                      if key in chain_at}


class TieRun(NamedTuple):
    """What holds a note on: `(place, class)` of each tie to its own pitch, of
    the rests its class asks for a chain on, and of those it does not."""
    ties: List[Tuple[tuple, tuple]]
    rests: List[Tuple[tuple, tuple]]
    more: List[Tuple[tuple, tuple]]


def tie_runs(notes: list, taken: Dict[int, dict], quiet_from: int
             ) -> Tuple[Dict[tuple, TieRun], Dict[tuple, dict]]:
    """`({note: its TieRun}, {class: its entry of `classes`})` of the notes
    that run into a tie, or a rest that says one. A note is left out where one
    of its ties goes to another pitch, leaves the pattern or is no segment
    read, or its record writes another waveform than its last from call
    `quiet_from` on.

    The player's tie holds the note's pitch for four frames and swings on from
    where the counter stands. Goattracker's (`CMD_TONEPORTA` 0) puts the pitch
    back on every call until the next blank row, over the loop's own steps, and
    a chain can start only behind that row, up to two frames after the
    player's swing. A tie to the pitch already sounding does nothing else,
    so its row can say the chain in its place: back on the note, the four
    frames, and the loop from the original's step."""
    by_place = {n["place"]: n for n in notes}
    out: Dict[tuple, TieRun] = {}
    classes: Dict[tuple, dict] = {}
    for note in notes:
        info = taken.get(note["record"])
        if (note["tie"] or note["tie_place"] is None or info is None
                or any(t >= quiet_from and row != (
                    _last_wave(info["kept"], 1 << 30), GT_WAVE_NO_NOTE)
                       for t, row in info["kept"].items())):
            continue

        def read(segment):
            """The segment's place and class."""
            cls = classify(on_triangle(dict(segment, first=note["first"])),
                           explicit=info["explicit"])
            return (None if cls is None else
                    (segment["place"], (note["record"],) + cls + (_TIE_CALL,)))

        held, here = [note], note
        while here["tie_place"] is not None and not here["tail"]:
            tie = by_place.get(here["tie_place"])
            if (tie is None or not tie["tie"] or here["slid"]
                    or tie["place"][:3] != note["place"][:3]
                    or (tie["record"], tie["byte"], tie["pitch"])
                    != (note["record"], note["byte"], note["pitch"])):
                break
            held.append(tie)
            here = tie
        else:
            asked = here["tail"][:here["tie_place"] is not None]
            ties = [read(tie) for tie in held[1:]]
            rests = [read(rest) for rest in asked]
            more = [read(rest) for rest in here["tail"][len(asked):]]
            if here["slid"] or None in ties + rests:
                continue
            out[note["place"]] = TieRun(ties, rests,
                                        [got for got in more if got])
            chains = ties + rests
            spans = [note] + held[1:] + asked
            # The note's own frames hang on the first chain behind it.
            for at, (_place, key) in enumerate(chains):
                frames = sum(s["life"] * (1 if s["frame"] < WEIGHT_WINDOW
                                          else LATE_WEIGHT)
                             for s in spans[at + (at > 0):at + 2])
                entry = classes.setdefault(key, dict(
                    weight=0, notes=[], offsets=note["offsets"]))
                entry["weight"] += (frames * note["bound"]
                                    / (1 << note["shift"]))
    return out, classes


def lay_tie_chains(blob: bytes, marks: Dict[int, Dict[int, int]],
                   log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with the rows `marks` names (orderlist -> {row of its play:
    wavetable row}) saying their chain, `CMD_SETWAVEPTR`: a tie's row with no
    note any more, a rest's where nothing took its command cell. Written behind
    the passes that read a tie as a fetch: the pulse passes hold the width over
    one."""
    if not marks:
        return blob
    instr_at, _tables_at, patt_at, pats = _layout(blob)
    out = bytearray(blob)
    bodies = [bytes(blob[start:start + nrows * 4]) for start, nrows in pats]
    users: Dict[int, Dict[tuple, List[int]]] = {}
    left = 0
    spans, tracks = _tracks_of(blob)
    for ti, ((start, _end), order) in enumerate(zip(spans, tracks)):
        at = 0
        for i, p, rep, _trans, rows in _uv._rows(bytes(order), pats, blob):
            plays = []
            for _play in range(rep):
                plays.append(tuple(
                    (r, marks[ti][at + r]) for r in range(len(rows))
                    if at + r in marks.get(ti, ())
                    and (rows[r][2] == CMD_TONEPORTA
                         or rows[r][0] == GT_KEYOFF and not rows[r][2])
                    and bodies[p][r * 4 + 3] == 0))
                at += len(rows)
            if len(set(plays)) > 1:
                left += sum(map(len, plays))
                plays = [()]
            users.setdefault(p, {}).setdefault(plays[0], []).append(start + i)
    laid = 0
    for p, wants in sorted(users.items()):
        # The number stays with the plays that say no chain.
        for n, (want, places) in enumerate(sorted(wants.items())):
            if not want:
                continue
            body = bytearray(bodies[p])
            for r, ptr in want:
                if body[r * 4] != GT_KEYOFF:
                    body[r * 4] = GT_REST
                body[r * 4 + 2:r * 4 + 4] = bytes((CMD_SETWAVEPTR, ptr))
            to = p
            if n:
                if len(bodies) >= MAX_PATTERNS:
                    left += len(want) * len(places)
                    continue
                to = len(bodies)
                bodies.append(b"")
            bodies[to] = bytes(body)
            for place in places:
                out[place] = to
            laid += len(want) * len(places)
    if log:
        log(f"Phased vibrato..........: {laid} tie(s) and rest(s) say their "
            "chain" + (f", {left} do not" if left else ""))
    res = bytearray(out[:patt_at])
    res.append(len(bodies))
    for body in bodies:
        res.append(len(body) // 4)
        res += body
    return bytes(res)


def settle_laps(blob: bytes, sid: SidFile, det: Detection) -> Optional[bytes]:
    """`blob` with a voice's loop written out until the player's triangle
    starts it where it started the time before, the orderlist's end going to
    that last copy; or None where no voice wants or has the room for one.

    A phase class is laid on a play of a pattern, so what a loop replays it
    replays in the phases of its first pass. The counter runs on through the
    player's loop, and its bounds, which cut every record's swing to size,
    bring it back to one course: ACE_II's voice 0 starts its second pass in
    another phase, is on the first one's course from frame 7991 of it, and so
    starts its third where it started its second. Two passes are then the
    whole tune.

    Behind an entered gate the counter steps once a tick and a row is a whole
    number of them, so its state alone says where a pass starts
    (Bump_Set_Spike's voice 2: two steps of a cycle of six a pass, three
    passes)."""
    read = read_subtune(blob, sid)
    entry = _entry_clock(sid, read[0]) if read is not None else None
    clock = _clock_cells(sid, read[0]) if read is not None else None
    if read is None or clock is None and entry is None:
        return None
    sub = read[1]
    spans, tracks = _tracks_of(blob)
    vibrates = {n["place"][0] for n in note_phases(blob, sid, det)}

    def laid(orders: Dict[int, bytes]) -> bytes:
        out = bytearray(blob[:spans[0][0] - 1])
        for t, order in enumerate(tracks):
            order = bytes(orders.get(t, order))
            out += bytes([len(order) - 1]) + order
        return bytes(out + blob[spans[-1][1]:])

    settled: Dict[int, bytes] = {}
    for v in range(3):
        t = 3 * sub + v
        body, back = bytes(tracks[t][:-2]), tracks[t][-1]
        loop = body[back:]
        if t not in vibrates or not loop:
            continue
        order = body
        while len(order) <= GT_MAX_SONG_LEN:
            trial = laid({t: order + bytes((GT_ORDER_RESTART, 0))})
            pats = _layout(trial)[3]
            ends, per = (sum(rep * len(rows) for _i, _p, rep, _t, rows
                             in _uv._rows(part, pats, trial))
                         for part in (order, loop))
            trace: dict = {}
            note_phases(trial, sid, det, trace=trace)
            frames, after = trace["frames"], trace["after"][v]
            held = trace["held"][v]
            ticks = ([None] * (frames[ends] + 1) if entry is not None
                     else _clock_ticks(clock, frames[ends] + 1))
            passes = (len(order) - back) // len(loop)
            states = [(ticks[f], after.get(f - 1, after.get(f)))
                      for f in (frames[ends - per * j]
                                for j in range(passes + 1))]
            # The pass that started as the next one would, the last first.
            to = next((j for j in range(1, passes + 1)
                       if states[j] == states[0]
                       and held[ends - per * j] in (None, held[ends])), None)
            if to is not None:
                if order != body:
                    settled[t] = order + bytes((GT_ORDER_RESTART,
                                                len(order) - to * len(loop)))
                break
            order += loop
    return laid(settled) if settled else None


def record_count(blob: bytes) -> int:
    """The instrument records `blob` holds."""
    return blob[_layout(blob)[0]]


def phase_classic_vibrato(blob: bytes, sid: SidFile, det: Detection,
                          multiplier: int,
                          log: Optional[Callable[[str], None]] = None
                          ) -> bytes:
    """`blob` with each vibrating note the wavetable has room for started in
    the original's triangle phase (module docstring): the notes of the first
    lap, or of every lap inside `WEIGHT_WINDOW` where the lap is shorter
    (`unroll_laps`). Unchanged where the player's clock, counter or age gate
    is not read, a pattern commands a vibrato of its own, or nothing fits.

    `det.record_reserve` instrument records are left for the passes that
    clone a record after this one (`convert` counts what `prev_class_firstwave`
    wants, and sets it): the
    classes are spent on the 62 records first, and a class that takes the last
    of them starves the later clones of the room they need (Delta: 16 phase
    classes filled the table and the 3 previous-class clones that follow the
    record's own firstwave were never made, `wave` 100% -> 98%)."""
    if effective_gate_skip(sid):
        # A gate the play routine enters: the classes are laid in the rows the
        # song's own duplicate programs leave (`share_programs`), and each play
        # of a repeated pattern names its own.
        read = read_subtune(blob, sid) if bytes(blob[:4]) == b"GTS5" else None
        clock = _entry_clock(sid, read[0]) if read is not None else None
        if clock is None:
            return blob
        room = share_programs(blob, getattr(det, "drums_own", False))
        if clock.flags:
            # Behind the play flags the stair is Goattracker's own (`held`).
            calls = Fraction(clock.frames * multiplier * (clock.skip + 1),
                             clock.skip)
            if calls.denominator != 1:
                return blob
            room = unroll_repeats(widen_programs(share_programs(
                fit_programs(room, int(calls)),
                getattr(det, "drums_own", False)), det), read[1])
            built = _phase_first_lap(room, sid, det, multiplier, log,
                                     held=True)
            return blob if built == room else built
        if sid.name in ENTRY_ROOM_VERIFIED:
            return _phase_entry_room(blob, room, sid, det, multiplier, clock,
                                     read[1], log)
        room = unroll_repeats(room, read[1])
        out, most, said = room, 0.0, []
        for one_loop in (False, True):
            lines: List[str] = []
            weight = [0.0]
            built = _phase_first_lap(room, sid, det, multiplier, lines.append,
                                     one_loop, weight)
            if built != room and weight[0] > most:
                out, most, said = built, weight[0], lines
        for line in said if log else ():
            log(line)
        return blob if out == room else out
    if multiplier == 1 and sid.name in EARLY_ONE_CALL_VERIFIED:
        from .vibrato_s1 import phase_one_call
        return phase_one_call(blob, sid, det, log)
    longer = unroll_laps(blob, sid, det) if UNROLL_LAPS else None
    if longer is None:
        settled = (settle_laps(blob, sid, det) if SETTLE_LAPS
                   and sid.name in SETTLE_LAPS_VERIFIED
                   and own_rows_compact(sid, det, multiplier) else None)
        if settled is not None:
            settled = _fitted(settled, sid, det, multiplier)
            out = _phase_with_joins(settled, sid, det, multiplier, log)
            return blob if out == settled else out
        if (FIT_PROGRAMS and sid.name in FIT_PROGRAMS_VERIFIED
                and own_rows_compact(sid, det, multiplier)):
            fitted = _fitted(blob, sid, det, multiplier, keep_tied=True)
            out = _phase_with_joins(fitted, sid, det, multiplier, log)
            return blob if out == fitted else out
        written = _long_patterns(blob, sid, det, multiplier)
        out = _phase_with_joins(written, sid, det, multiplier, log)
        return (blob if out == written
                else _with_legato_ties(out, sid, multiplier, log))
    out = _phase_first_lap(longer, sid, det, multiplier, log)
    return blob if out == longer else out


def _with_legato_ties(blob: bytes, sid: SidFile, multiplier: int,
                      log: Optional[Callable[[str], None]]) -> bytes:
    """`vibrato_ties.legato_ties` of a phased file it is read for."""
    if (multiplier != 1 or not LEGATO_TIES
            or sid.name not in LEGATO_TIES_VERIFIED):
        return blob
    instr_at, tables_at, patt_at, pats = _layout(blob)
    return legato_ties(blob, _tracks_of(blob)[1], instr_at, tables_at, patt_at,
                       pats, log)


def _long_patterns(blob: bytes, sid: SidFile, det: Detection, multiplier: int
                   ) -> bytes:
    """`blob` with the voices of its vibrating notes in long patterns, the one
    with most of them first, for the songs `vibrato_long_patterns` names."""
    from .vibrato_long_patterns import LONG_PATTERNS_VERIFIED, long_patterns
    if multiplier != 1 or sid.name not in LONG_PATTERNS_VERIFIED:
        return blob
    frames: Counter = Counter()
    for note in note_phases(blob, sid, det, slides=True):
        frames[note["place"][0]] += note["life"]
    return long_patterns(blob, [t for t, _n in frames.most_common()])


def _phase_entry_room(blob: bytes, room: bytes, sid: SidFile, det: Detection,
                      multiplier: int, clock: EntryClock, subtune: int,
                      log: Optional[Callable[[str], None]] = None) -> bytes:
    """`blob` with the classes of a player that enters its gate laid in two
    goes, in the rows `fit_programs` leaves of `room` and over every pass of
    the orderlists that starts in a phase of its own (`settle_laps`).

    The explicit triangle first, one loop a record's bound and shift, for the
    records whose cycle is a whole number of the grid's patterns; then
    `held_stair`'s loop, which holds any bound, for what is left. Each go reads
    the song the one before it wrote: a class's record has no vibrato of its
    own any more, so no note is taken twice."""
    drums_own = getattr(det, "drums_own", False)
    calls = Fraction(clock.frames * multiplier * (clock.skip + 1), clock.skip)
    if calls.denominator != 1:
        return blob
    room = unroll_repeats(share_programs(
        fit_programs(room, int(calls), mixed=True), drums_own), subtune)
    room = settle_laps(room, sid, det) or room
    out = room
    for held in (False, True):
        built = _phase_first_lap(out, sid, det, multiplier, log,
                                 one_loop=not held, held=held)
        out = built if built == out else share_programs(built, drums_own)
    return blob if out == room else out


def _phase_with_joins(blob: bytes, sid: SidFile, det: Detection,
                      multiplier: int,
                      log: Optional[Callable[[str], None]] = None) -> bytes:
    """`_phase_first_lap`, and where its copies have no pattern number left,
    the same over a song that needs fewer: a pattern every play of another
    runs into, and nothing else leads to, is written onto that one's end
    (`goatwriter.vibrato_resync._vr_join`; nothing plays differently), as many
    as the copies are short of. The build whose notes cover most frames is
    kept, the unjoined one on a tie."""
    from .goatwriter.pulse_resync import _rs_read
    from .goatwriter.vibrato_resync import _vr_join
    given = blob
    if (multiplier == 1 and SHARE_S1 and (
            sid.name in SHARE_S1_VERIFIED
            or getattr(det, "passes_filled", False)
            and sid.name in SHARE_FILLED_VERIFIED)
            or sid.name in SHARE_EARLY_VERIFIED
            or EARLY_ROOM and sid.name in EARLY_ROOM_VERIFIED
            or own_rows_compact(sid, det, multiplier)):
        blob = share_programs(blob, getattr(det, "drums_own", False))
    out, most, said, joined = blob, 0.0, [], 0
    song = _rs_read(blob) if JOIN_PATTERNS else None
    room, first = blob, True
    while True:
        lines: List[str] = []
        weight, short = [0.0], [0]
        marks: Dict[int, Dict[int, int]] = {}
        built = _phase_first_lap(room, sid, det, multiplier, lines.append,
                                 weight=weight, short=short, marks=marks)
        if first or built != room and weight[0] > most:
            out, most, said = built, weight[0], lines
            det.tie_marks = marks
            if joined:
                said = said + [f"Phased vibrato..........: {joined} pattern(s)"
                               " joined onto the one they always follow, for "
                               "the copies' room"]
        first = False
        if short[0] <= 0 or song is None:
            break
        n = 0
        while n < short[0] and _vr_join(song):
            n += 1
        if not n:
            break
        joined += n
        room = song.blob()
    if out == blob:
        out = given                     # nothing phased: as it was handed in
    for line in said if log else ():
        log(line)
    return out


def _phase_first_lap(blob: bytes, sid: SidFile, det: Detection,
                     multiplier: int,
                     log: Optional[Callable[[str], None]] = None,
                     one_loop: bool = False,
                     weight: Optional[List[float]] = None,
                     held: bool = False,
                     short: Optional[List[int]] = None,
                     marks: Optional[Dict[int, Dict[int, int]]] = None
                     ) -> bytes:
    """`phase_classic_vibrato` over the orderlists as they are. `one_loop`: a
    `TickGrid` of uneven ticks has one loop a record's bound and shift, and a
    class that enters it on the other tick of the pattern plays its short and
    long ticks in the other order. `marks` receives the chains the tie rows are
    to say (`lay_tie_chains`), `weight` the frames covered,
    `short` how many patterns the copies of every note are over the budget by.

    `held`: the classes and their loops are `goatwriter.held_stair`'s, stepped
    by `$F4`; the classes go in by the pitch error they mend a row, the ticks
    of their notes times the swing; and a rest a class runs into stalls it."""
    m = multiplier
    limit = _MAX_RECORDS - getattr(det, "record_reserve", 0)
    row_reserve = (getattr(det, "row_reserve", 0) if effective_gate_skip(sid)
                   else len(TIE_PROGRAM) if m == 1 and LEGATO_TIES
                   and sid.name in LEGATO_TIES_VERIFIED else 0)
    if (m < (1 if ALLOW_S1 else 2) or det.vibrato_offset is None
            or det.triangle_vibrato is not None
            or det.table_vibrato is not None or det.vibrato_dwell
            or det.vibrato_shift_extra
            or (effective_gate_skip(sid) and not READ_ENTRY_GATE)):
        return blob
    try:
        instr_at, tables_at, patt_at, pats = _layout(blob)
    except ValueError:
        return blob
    if bytes(blob[:4]) != b"GTS5":
        return blob
    # Tied segments and rests are carried where a class is the bare chain a
    # second row starts (-S1), for the files it was measured on.
    carry = (CARRY_SEGMENTS and m == 1 and sid.name in CARRY_VERIFIED)
    # The tied segments of a scheduled song are classes too (`compact`).
    segments = own_rows_compact(sid, det, m)
    catches = m == 1 and CATCH_UP and sid.name in CATCH_UP_VERIFIED
    delays = m == 1 and DELAYED and sid.name in DELAYED_VERIFIED
    notes = note_phases(blob, sid, det, slides=(m == 1),
                        ties=carry or segments,
                        **({"delayed": True} if delays else {}))
    if not notes:
        return blob
    first = min(n["first"] for n in notes)
    # A `$83 b d` event is a record of its own beside its instrument's: same
    # program, another bound and shift (`delayed_start`).
    # A tie restarts no program: one that has run its rows out has none left
    # to say (`spent`).
    def over_key(note):
        return note["over"] + (note["record"], note["spent"])

    overs = sorted({over_key(n) for n in notes if n["over"]})
    for note in notes:
        if note["over"]:
            note["record"] += _REAL * (1 + overs.index(over_key(note)))
    # A duration-gated update (`_duration_gate`) shows its swing from frame 1,
    # before the note's second pattern row: the class is the instrument itself
    # (`early_rows`), not a chain a second row starts. Its rows need a gap of
    # `m - 1` calls between two steps, and one call is no delay row.
    early = first == EARLY_FIRST_ACTIVE
    if early and m < EARLY_MIN_MULTIPLIER:
        return blob
    roomy = early and EARLY_ROOM and sid.name in EARLY_ROOM_VERIFIED
    # The calls of a tick of the update: a frame's, or the grid of a player
    # that ticks behind the gate it enters (`_entry_clock`).
    read = read_subtune(blob, sid)
    entry = _entry_clock(sid, read[0]) if read is not None else None
    grid: Optional[TickGrid] = _grid(m)
    if entry is not None:
        grid = entry_grid(entry, m)
        if grid is None or not early or any(
                not 2 <= grid.at(j + 1) - grid.at(j) <= GT_WAVE_LAST_DELAY + 2
                for j in range(grid.period)):
            return blob
    if held and not _gw_held.loop_fits(grid.at, grid.period):
        return blob
    wtbl, ptbl, ftbl, stbl = _read_tables(blob, tables_at, patt_at)
    count = blob[instr_at]
    recs_at = instr_at + 1
    recs = [bytearray(blob[recs_at + i * _RECORD_LEN:
                           recs_at + (i + 1) * _RECORD_LEN])
            for i in range(count)]
    pointed = set()
    for start, nrows in pats:
        for r in range(nrows):
            if blob[start + r * 4 + 2] == CMD_SETWAVEPTR:
                pointed.add(blob[start + r * 4 + 3])
            if (blob[start + r * 4 + 2] == CMD_VIBRATO
                    and blob[start + r * 4 + 3]):
                return blob
    t_a = first * m
    # A record whose own program slides and re-bases (`REBASE_VERIFIED`) starts
    # its swing on the call after its last row, per record (`rec_first`).
    slides_ok = m == 1 and sid.name in REBASE_VERIFIED
    own_clock = m == 1 and OWN_ROW_CLOCK and sid.name in OWN_CLOCK_VERIFIED
    # The same where `row_schedule` lays the rows at the player's own lengths:
    # the second row is 6 or 9 calls on and never the mean 8.
    own_rows = m > 1 and not early and getattr(det, "rows_scheduled", False)
    compact = own_rows and segments
    # The row of the note that carries the chain's pointer: the last that
    # starts before the swing does, in every note (Food_Feud's swing starts on
    # frame 9 and its fourth row on frame 8).
    ptr_row = 1
    if compact:
        ptr_row = min((sum(1 for f in n["starts"][1:] if f <= first)
                       for n in notes), default=1) or 1

    # The second pattern row's first call: the program time `CMD_SETWAVEPTR`
    # on it takes effect at (`t_row`), the row clock in calls.
    t_row = None
    if not early:
        speeds = _gw_tempo.find_song_speeds(sid, det)
        row_len = speeds.exact_row(0) if speeds is not None else None
        if (m == 1 and speeds is not None and speeds.frames_for(0)
                and row_len is not None and row_len.denominator != 1):
            # At -S1 our row is the whole number of calls the tempo says; the
            # outer gate's rare skipped call is the original's, which the
            # re-grid (`regrid_phase`) takes up, so the corrected row's
            # fraction is no part of where OUR second pattern row falls.
            row_len = Fraction(speeds.frames_for(0))
        if row_len is None or (row_len * m).denominator != 1:
            return blob
        # The note's call 0 runs no wavetable row: program time is the call
        # - 1.
        t_row = int(row_len * m) - 1
        if not slides_ok and not 1 < t_row < t_a:
            return blob

    def trow(key) -> Optional[int]:
        """The program time the class's chain starts at: its note's own
        second row (`own_clock`, a fourth key element), else the song's."""
        return key[3] if len(key) > 3 else t_row

    def t_row_ok(rec_first: int) -> bool:
        """Whether a slide record's chain can start on the second row: its
        pointer is taken no later than the record's own swing begins."""
        return t_row is not None and 1 < t_row <= rec_first * m

    runs_said = (compact and marks is not None and TIE_RUNS
                 and sid.name in TIE_RUNS_VERIFIED)
    # The records whose program a class can start from.
    taken: Dict[int, dict] = {}
    late_records: Dict[int, dict] = {}
    for k in {n["record"] % _REAL for n in notes}:
        rec = recs[k - 1]
        wptr, vptr = rec[_WAVE_AT], rec[_STBL_AT]
        byte = _uv._vibrato_byte(bytes(rec[_NAME_AT:_RECORD_LEN]))
        if not wptr or not vptr or not byte or vptr > len(stbl):
            continue
        bound = (byte & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT
        shift = byte & VIBRATO_SHIFT_MASK
        if bound < 2 or stbl[vptr - 1][0] < SPEED_NOTE_RELATIVE:
            continue
        prog = _program(wtbl, wptr)
        if prog is None:
            # `fit_programs` may have sent its last rows to another program's.
            got = _gw_held.unwind(wtbl, wptr)
            if got is not None and got[1] is None:
                prog = _program(got[0] + [(GT_WAVE_JUMP, 0)], 1)
        if prog is None:
            continue
        events, end_t, last_row = prog
        if held:
            last_row = wptr
        cmds = [left for left, _right in events.values()
                if WAVECMD_PORTAUP <= left <= _WAVECMD_VIBRATO]
        if cmds and not (slides_ok and all(
                c in (WAVECMD_PORTAUP, WAVECMD_PORTADOWN) for c in cmds)):
            continue
        # A held class plays rows of its own, so a pointer of
        # `gate_lattice.first_rises` into the record's leaves both as they are.
        if any(wptr <= p <= last_row for p in pointed) and not (
                held and det.arp_gate_lattice):
            continue
        if _record_delay_frames(sid, det, rec) is not None:
            continue
        kept_ev = _kept_events(events, slides=slides_ok)
        rec_first = first
        if slides_ok and kept_ev:
            rec_first = max(first, max(kept_ev) + 1)
            if not t_row_ok(rec_first):
                continue
        rec_l = rec_first * m + m
        catch = catches and not slides_ok and not held
        late = m == 1 and max(kept_ev, default=0) >= rec_l
        if (catch or delays and late) and kept_ev:
            rec_l = max(rec_l, max(kept_ev) + 1)
            end_t = min(end_t, rec_l)
        if m == 1 and (end_t > rec_l or any(t >= rec_l for t in kept_ev)):
            # The explicit cycle is a bare loop: an event after frame 4
            # would have to be merged into it.
            continue
        unit = None
        if (early and ABSOLUTE_DEPTH and sid.name in ABSOLUTE_DEPTH_VERIFIED):
            unit = depth_unit(sid, [n["pitch"] for n in notes
                                    if n["record"] == k], shift)
        # A late event is said by a `$83` event's chain, whose wait stands
        # behind it, whether or not the record's own classes catch up.
        (taken if catch or not late else late_records)[k] = dict(
            kept=kept_ev, end_t=end_t, bound=bound,
            shift=shift, byte=byte, wptr=wptr, first=rec_first,
            t_l=rec_l, unit=unit, catch=catch)

    for at, (b, _d, k, spent) in enumerate(overs, 1):
        bound = (b & VIBRATO_BOUND_MASK) >> VIBRATO_BOUND_SHIFT
        base = taken.get(k) or late_records.get(k)
        if base and bound >= 2:
            kept = base["kept"]
            if spent and spent > max(kept, default=0):
                kept = {0: (_last_wave(kept, 1 << 30), GT_WAVE_NO_NOTE)}
            taken[k + _REAL * at] = dict(
                base, bound=bound, shift=b & VIBRATO_SHIFT_MASK, byte=b,
                kept=kept, over=True)

    if compact:
        # Two records of one bound and shift share a loop and its chains where
        # the events of the one say nothing on the other.
        lo = min((n["starts"][ptr_row] for n in notes
                  if len(n["starts"]) > ptr_row), default=0) * m - 1
        plays = Counter(n["record"] for n in notes)
        for k in sorted(taken, key=lambda k: (plays[k], k)):
            for k2 in sorted(taken, key=lambda k: (-plays[k], k)):
                mine, other = taken[k], taken[k2]
                if (k2 != k and plays[k2] >= plays[k]
                        and (mine["bound"], mine["shift"], mine["first"])
                        == (other["bound"], other["shift"], other["first"])
                        and quiet_events(mine["kept"], other["kept"], lo)):
                    mine["kept"] = {
                        **{t: r for t, r in mine["kept"].items() if t < lo},
                        **{t: r for t, r in other["kept"].items() if t >= lo}}
                    mine["end_t"] = other["end_t"]
                    break
        for info in taken.values():
            # The explicit triangle, where no event falls behind its start.
            info["explicit"] = not any(t >= info["t_l"] for t in info["kept"])

    def taken_up(k, segment, after=0):
        """`(class, row)` of a tied note or a rest: the chain a note's own
        pointer row starts holds the pitch for one frame more and then swings,
        wherever it is entered, so the segment's first blank row past `after`
        that starts no sooner than such a row is given the class the original
        shows on the frame behind it. None where there is no such row, or an
        event of the record in the chain would be heard."""
        info = taken.get(k)
        if info is None or not info["explicit"]:
            return None
        begins = (first - 1) * m - 1
        if any(t >= begins and row != (_last_wave(info["kept"], 1 << 30),
                                       GT_WAVE_NO_NOTE)
               for t, row in info["kept"].items()):
            return None
        row = next((q for q in segment["blank"] if q > after
                    and segment["starts"][q] >= first - 1), None)
        if row is None or segment["starts"][row] + 3 > segment["life"]:
            return None
        cls = classify(on_triangle(dict(
            segment, first=segment["starts"][row] + 1)), explicit=True)
        return None if cls is None else ((k,) + cls + (begins,), row)

    runs: Dict[tuple, TieRun] = {}         # note -> what holds it on
    run_ties: set = set()
    if runs_said:
        quiet = min((n["starts"][ptr_row] for n in notes
                     if len(n["starts"]) > ptr_row), default=first) * m - 1
        runs, tied_classes = tie_runs(notes, taken, quiet)
        run_ties = {tie for run in runs.values() for tie, _key in run.ties}

    ptr_at: Dict[tuple, int] = {}   # place -> its pointer's row, not `ptr_row`
    # Every class, its weight in frames and its notes.
    classes: Dict[tuple, dict] = dict(tied_classes) if runs else {}
    for note in notes:
        k = note["record"]
        if held:
            if note["tone_next"] or note["slid"]:
                continue
        elif (early and EARLY_SKIP_TIED
                and note.get("tie_next")
                and sid.name not in EARLY_TIED_VERIFIED):
            continue
        if note["place"] in run_ties:
            continue
        if compact and (note["slid"] or note["tie_place"] is not None
                        and note["place"] not in runs):
            # The loop's rows starve a slide, and step on under a tie until a
            # row that says nothing ends its effect (Saboteur_II, 20 pitch
            # changes the player does not make): these keep the record's own.
            continue
        if compact and note["tie"]:
            # The tie's effect holds the note on its pitch until its first
            # blank row, which stays so. Where the next comes after the
            # player's swing has begun, the record's own vibrato is sooner.
            got = taken_up(k, note, note["blank"][0]) if note["blank"] else None
            if got is None or note["starts"][got[1]] + 1 > first:
                continue
            c = classes.setdefault(got[0], dict(
                weight=0, notes=[], offsets=note["offsets"]))
            c["weight"] += note["life"] * (
                1 if note["frame"] < WEIGHT_WINDOW else LATE_WEIGHT) * (
                    note["bound"] / (1 << note["shift"]))
            c["notes"].append(note["place"])
            ptr_at[note["place"]] = got[1]
            continue
        if note["over"]:
            begins = delayed_start(note) if k in taken else None
            if begins is not None:
                c = classes.setdefault((k,) + begins, dict(
                    weight=0, notes=[], offsets=note["offsets"]))
                c["weight"] += _swing_weight(note)
                c["notes"].append(note["place"])
            continue
        read_as = dict(note, first=taken[k]["first"]) if k in taken else note
        if compact:
            read_as = on_triangle(read_as)
        cls = (classify(read_as, explicit=(m == 1 or early or taken[k].get(
            "explicit", False))) if k in taken else None)
        if cls is None or note["byte"] != taken[k]["byte"]:
            continue
        if note.get("tie") and any(
                t >= t_row and row != (_last_wave(taken[k]["kept"], 1 << 30),
                                       GT_WAVE_NO_NOTE)
                for t, row in taken[k]["kept"].items()):
            # The chain would replay a row of the record's own program, which
            # a tie does not restart. A row that writes the waveform the
            # program ends on, with no note, is the byte already in force.
            continue
        key = (k, cls[0], cls[1])
        if taken[k]["catch"]:
            key = (k, _lattice_row(read_as, *cls), cls[1])
        if own_clock or own_rows:
            # The chain starts on the call this note's own second row falls
            # on (`our_row_starts`); a note whose row is not read, or falls
            # outside the record's own program, keeps the record's vibrato.
            tr = note.get("row0")
            if compact:
                tr = (note["starts"][ptr_row]
                      if len(note["starts"]) > ptr_row else None)
            if tr is None or not 1 < tr * m - 1 <= taken[k]["first"] * m:
                continue
            key += (tr * m - 1,)
        c = classes.setdefault(key, dict(weight=0, notes=[]))
        c.setdefault("offsets", note["offsets"])
        c["weight"] += _swing_weight(note) if catches or delays else (
            note["life"] if note["frame"] < WEIGHT_WINDOW
            else note["life"] * LATE_WEIGHT) * (
                note["bound"] / (1 << note["shift"])
                if held or compact else 1)
        c["notes"].append(note["place"])

    # A rest whose wavetable program puts the note back on its pitch leaves
    # the voice where a chain starts: the swing's return is a class like any
    # other, for the notes whose clone is still in force there.
    resumes: Dict[tuple, List[tuple]] = {}  # note -> [(rest, its row, class)]
    for note in notes if compact else ():
        for rest in note["rests"]:
            ends = _back_on_note(wtbl, rest["ptr"])
            got = None if ends is None else taken_up(
                note["record"], rest,
                max((q for q, f in enumerate(rest["starts"]) if f * m <= ends),
                    default=0))
            if got is None:
                break
            resumes.setdefault(note["place"], []).append(
                (rest["place"], got[1], got[0]))
            classes.setdefault(got[0], dict(
                weight=0, notes=[], offsets=rest["offsets"]))["weight"] += (
                    rest["life"] * (1 if rest["frame"] < WEIGHT_WINDOW
                                    else LATE_WEIGHT)
                    * note["bound"] / (1 << note["shift"]))

    # A base clone serves classes that start on different calls: its stem runs
    # to the last of them, and takes its null steps before the first.
    starts_at = [trow(key) for key in classes
                 if trow(key) != _TIE_CALL] if own_rows else []
    stem_to = max(starts_at, default=t_row)
    nulls_to = min(starts_at, default=t_row)

    # Programs are built from symbolic rows (a first byte above $FF: the null
    # step, a move, the held step) so that two classes' rows can be compared
    # before any speed-table entry exists; `concrete` writes the entries.
    def split(key):
        """(nulls in the base clone, nulls in the chain) of a class: the base
        clone runs the record's events with `nb` nulls (0 or `STEM_NULLS`)
        and the chain the rest."""
        k, n, a = key[:3]
        info = taken[k]
        if early:
            return (n, a), 0
        if m == 1 or info.get("explicit"):
            return 0, 0
        # A class of a shorter first row takes its nulls where the longer
        # row's class does, so that the one chain holds both (`chain_spec`).
        cap = len(free_calls(info["kept"], stem_to if own_rows else t_row,
                             t_a))
        if n <= cap:
            return 0, n
        nb = min(STEM_NULLS, len(free_calls(
            {t: 0 for t in info["kept"] if t < nulls_to}, 1, nulls_to)))
        if nb and 0 <= n - nb <= cap:
            return nb, n - nb
        if own_rows and n - cap <= len(free_calls(
                {t: 0 for t in info["kept"] if t < nulls_to}, 1, nulls_to)):
            return n - cap, cap         # what the later start leaves no call
        raise _Unsupported()

    def own_base(nb, k=0):
        """Whether a base clone runs the record's own rows (`COMPACT`) rather
        than a stem of its own: with the instrument vibrato off in the clone
        and no null steps (`nb`), the record's rows before the second pattern
        row's pointer set are what the stem would lay, and the pointer set
        always takes effect (a note whose second row is no free row is not
        mapped), so nothing after them is ever read -- by the player:
        `prev_class_firstwave` reads the clone's program for the waveform a
        note ends on, which a stem cut short of the record's last does not
        say (`catch`, `over`)."""
        return ((COMPACT and slides_ok and not early or compact
                 or k in taken and bool(taken[k]["catch"]
                                        or taken[k].get("over")))
                and nb == 0)

    def hold(key):
        """`held_offset` of a class, for the files it is read for."""
        if not (HOLD_OFFSET and slides_ok and not early
                and getattr(det, "passes_filled", False)
                and sid.name in HOLD_OFFSET_VERIFIED):
            return None
        info = taken[key[0]]
        return held_offset(info["kept"], info["bound"], info["shift"], key[1],
                           key[2], first, info["first"], trow(key))

    def folded(key):
        """Whether the class's move is the cycle's own step before the row it
        enters (`COMPACT`): a one-depth move, then the cycle from row `j`, is
        the cycle from row `j - 1` when that row steps the move's way, and the
        chain keeps its events and loses the move's row. A chain must keep
        one row that is no jump, which `CMD_SETWAVEPTR` would run first."""
        k, j, a = key[:3]
        held_at = hold(key)
        if held_at is not None and not held_at[2]:
            a -= held_at[1]             # the move from where the note is held
        if not (COMPACT and slides_ok) or early or abs(a) != 1:
            return False
        info = taken[k]
        b = info["bound"]
        cyc = [1] * b + [-1] * b
        if cyc[(j - 1) % (2 * b)] != a:
            return False
        t_a = info["first"] * m
        return (held_at is not None
                or any(trow(key) <= t < t_a for t in info["kept"]))

    def tick_spec(key):
        """`tick_rows` of a class of a player behind an entered gate. An
        offset of three depths is two moves."""
        k, j, a = key[:3]
        info = taken[k]
        if abs(a) > 3 or (abs(a) > 1 and info["shift"] < 1):
            raise _Unsupported()
        sign = _SYM_UP if a > 0 else _SYM_DOWN
        return tick_rows(
            info["kept"], info["bound"], j,
            grid.turned(-loop_turn(info, j) % grid.period) if one_loop else grid,
            first,
            [(sign, by) for by in ((2, 1) if abs(a) == 3 else (abs(a),)) if a],
            loop_rows_for(loop_key(info, j), 1)[:-1])

    def held_spec(key):
        info = taken[key[0]]
        if key not in held_programs:
            held_programs[key] = _gw_held.held_program(
                {t: row for t, row in info["kept"].items()
                 if row != (_last_wave(info["kept"], t), GT_WAVE_NO_NOTE)},
                info["bound"], info["shift"], classes[key]["offsets"],
                grid.at, grid.period)
        if held_programs[key] is None:
            raise _Unsupported()
        return held_programs[key]

    held_programs: Dict[tuple, Optional[tuple]] = {}

    def explicit_spec(key):
        """`(rows, entry)` of a class that jumps into its loop's explicit
        triangle: the wait to the swing's first frame, the move to the
        original's offset there, and the loop's row to go on at. A move that is
        the cycle's own step is the loop's, and so is the wait behind a move
        no event follows."""
        k, j, a = key[:3]
        info = taken[k]
        kept, bnd = info["kept"], info["bound"]
        if abs(a) > 2 or (abs(a) == 2 and info["shift"] < 1):
            raise _Unsupported()
        t_a, t_l = info["first"] * m, info["t_l"]
        per = early_frame_rows(m)
        step = [1] * bnd + [-1] * bnd
        tl = {t: row for t, row in kept.items() if trow(key) <= t < t_l}
        busy = sorted(t for t in tl if t >= t_a)
        end, at = t_l, j * per
        before = (j - 1) % (2 * bnd)
        if busy == [t_a] and t_a - 1 > trow(key) and t_a - 1 not in tl:
            # A waveform of the record's own on the swing's first call stays
            # there, and the move takes the call before it.
            if a:
                tl[t_a - 1] = (_SYM_UP if a > 0 else _SYM_DOWN, abs(a))
                a = 0
            if per > 1:
                end, at = t_a + 1, before * per + 1
        if a and not busy:
            if a == step[before]:
                end, at = t_a, before * per
            elif per > 1:
                end, at = t_a + 1, before * per + 1
        if a and end > t_a:
            for t in sorted((t for t in tl if t >= t_a), reverse=True):
                if t + 1 >= t_l or t + 1 in tl:
                    raise _Unsupported()
                tl[t + 1] = tl.pop(t)
            tl[t_a] = (_SYM_UP if a > 0 else _SYM_DOWN, abs(a))
        front = {t: row for t, row in tl.items() if t < stem_to}
        rows = _lay_out(front, trow(key), stem_to, _last_wave(kept, trow(key)))
        rows += _lay_out({t: row for t, row in tl.items() if t >= stem_to},
                         stem_to, end, _last_wave(kept, stem_to))
        return rows, at

    def as_note(key):
        """The class a tie's chain ends as: its note's, from the earliest call
        one starts on."""
        return key[:3] + (nulls_to,) if trow(key) == _TIE_CALL else key

    def chain_spec(key):
        k, n, a = key[:3]
        info = taken[k]
        if trow(key) == _TIE_CALL:
            # Back on the note, on the call a note's own pitch is written on,
            # and what its clone runs up to the chain.
            nb = split(key)[0]
            rows = [(1, 0)] + [(_SYM_NULL, 0)] * nb
            _wait(rows, [_last_wave(info["kept"], 1 << 30)],
                  nulls_to - (_TIE_CALL + 2) - nb)
            return rows + chain_spec(as_note(key))
        if info.get("explicit"):
            return explicit_spec(key)[0]
        if held:
            return held_spec(key)[0]
        if info.get("over"):
            return delayed_rows(info["kept"], n, a, trow(key))
        if info["catch"]:
            return catch_up_rows(info["kept"], info["bound"], info["shift"],
                                 n, a, info["first"], trow(key))[0]
        _nb, n2 = split(key)
        kept, held_at = info["kept"], hold(key)
        if held_at is not None:
            at, h, back = held_at
            kept = dict(kept)
            kept[at] = (_SYM_UP if h > 0 else _SYM_DOWN, abs(h))
            if back:
                end = info["first"] - 1
                kept[end] = (kept[end][0], 0)
            else:
                a -= h
        if folded(key):
            return chain_rows(kept, n2, 0, m, trow(key),
                              (_SYM_NULL, 0), {}, info["first"],
                              ends_at_move=True)
        moves: Dict[int, tuple] = {}
        if entry is not None:
            return tick_spec(key)[0]
        if a:
            if abs(a) > 2 or (abs(a) == 2 and info["shift"] < 1):
                raise _Unsupported()
            moves[a] = ((_SYM_UP if a > 0 else _SYM_DOWN), abs(a))
        if early:
            return early_rows(info["kept"], info["end_t"], info["bound"],
                              n, m, first, moves.get(a))
        if own_rows:
            # The rows to the latest second row, then the chain that row
            # starts: a later class of the same offset enters at that one.
            return _lay_out({t: row for t, row in kept.items()
                             if trow(key) <= t < stem_to}, trow(key), stem_to,
                            _last_wave(kept, trow(key))) + chain_rows(
                kept, n2, a, m, stem_to, (_SYM_NULL, 0), moves,
                info["first"])
        return chain_rows(kept, n2, a, m, trow(key), (_SYM_NULL, 0),
                          moves, info["first"])

    def concrete(rows, info):
        out = []
        for left, right in rows:
            if left == _SYM_NULL:
                out.append((_WAVECMD_VIBRATO, _entry(
                    stbl, (info["bound"] - VIBRATO_CMP_BIAS, 0))))
            elif left == _gw_held.SYM_TURN:
                out.append((_WAVECMD_VIBRATO, _entry(stbl, (0, 0))))
            elif left == _SYM_STEP:
                out.append((_WAVECMD_VIBRATO, _entry(
                    stbl, (SPEED_NOTE_RELATIVE
                           | (info["bound"] - VIBRATO_CMP_BIAS),
                           info["shift"]))))
            elif left in (_SYM_UP, _SYM_DOWN):
                if info.get("unit"):
                    step = info["unit"] << (right - 1)
                    ent = _entry(stbl, (step >> 8, step & 0xFF))
                else:
                    ent = _entry(stbl, (SPEED_NOTE_RELATIVE,
                                        info["shift"] - (right - 1)))
                out.append(((WAVECMD_PORTAUP if left == _SYM_UP
                             else WAVECMD_PORTADOWN), ent))
            else:
                out.append((left, right))
        return out

    def entry_row(key):
        """The row of the shared loop a class's chain jumps to: its cycle
        rotation at -S1, the loop's first row otherwise."""
        if held:
            return held_spec(key)[1]
        if entry is not None:
            return tick_spec(key)[1]
        if early:
            return early_entry(key[0], key[1])
        if taken[key[0]].get("explicit"):
            return explicit_spec(as_note(key))[1]
        if taken[key[0]].get("over"):
            return 0
        if taken[key[0]]["catch"]:
            info = taken[key[0]]
            return catch_up_rows(info["kept"], info["bound"], info["shift"],
                                 key[1], key[2], info["first"], trow(key))[1]
        if folded(key):
            return (key[1] - 1) % (2 * taken[key[0]]["bound"])
        return key[1] if m == 1 else 0

    def clone_there(key) -> bool:
        """Whether the class needs no clone of its own any more. A tie's is
        the one its note plays under."""
        return (trow(key) == _TIE_CALL
                or (key[0] % _REAL, split(key)[0]) in bases)

    def loop_turn(info, rot):
        """The tick of the grid's pattern the shared loop's first step falls
        on for the class of rotation `rot`."""
        last = _early_last_frame(info["kept"], grid, first)
        after = early_after(info["kept"], info["end_t"], info["bound"], rot,
                            grid, first)
        return (last + 1 - after) % grid.period

    def loop_key(info, rot=0):
        if early:
            lkey = ((), 0, info["bound"], info["shift"], info.get("unit"))
            if grid.period == 1 or held:
                return lkey
            # Which tick of the grid's pattern the loop's first step is: the
            # class (rotation `rot`) enters it on the tick after its own last.
            return lkey + (0 if one_loop else loop_turn(info, rot),)
        if info.get("explicit"):
            return ("explicit", 0, info["bound"], info["shift"])
        if info.get("over"):
            return ("delayed", 0, info["bound"], info["shift"])
        i_l = info["t_l"]
        tail = tuple(sorted((t - i_l, row) for t, row in info["kept"].items()
                            if t >= i_l))
        return (tail, max(0, info["end_t"] - i_l), info["bound"], info["shift"])

    def loop_rows_for(lkey, first_row):
        tail, end, bnd, _s = lkey[:4]
        if held:
            return _gw_held.held_loop(grid.at, grid.period, first_row)
        if early:
            return early_loop(bnd, grid, first_row,
                              lkey[5] if len(lkey) > 5 else 0)
        if tail == "explicit":
            return early_loop(bnd, m, first_row)
        if tail == "delayed":
            return [(_SYM_STEP, 0), (GT_WAVE_JUMP, first_row)]
        if m == 1:
            return ([(_SYM_UP, 1)] * bnd + [(_SYM_DOWN, 1)] * bnd
                    + [(GT_WAVE_JUMP, first_row)])
        return _held_rows(dict(tail), end, (_SYM_STEP, 0), 0, m, first_row)

    def early_entry(k, j):
        """The row of the shared loop a class's program jumps to: the frame
        after its unrolled steps (`early_rows`), `early_frame_rows` rows a
        frame."""
        info = taken[k]
        return (early_after(info["kept"], info["end_t"], info["bound"], j, m,
                            first) * early_frame_rows(m))

    def calls_of(row):
        return row[0] + 1 if row[0] <= GT_WAVE_LAST_DELAY else 1

    def share(rows, lkey, start=0):
        """`rows` (symbolic, closing in the jump to the loop) with its longest
        suffix that an allocated chain of the same loop runs from the same
        call replaced by a jump into it. `start` is the call `rows` begins
        on, and a chain's own is `prog["tr"]`."""
        best = rows
        for prog in programs.get(lkey, ()):
            prows = prog["rows"]
            if (entry is not None or roomy or catches or delays) and (
                    prog["full"] == rows and prog["tr"] == start):
                return []                   # the very program: its row is it
            for i in range(1, len(rows) - 1):
                t_x = start + sum(calls_of(r) for r in rows[:i])
                for j in range(len(prows) - 1):
                    # Before the jump `share` cut it at, its rows are its own.
                    if (prows[j:] == rows[i:] or runs_said
                            and prog["full"][j:] == rows[i:]) and (
                            lkey[0] in ("explicit", "delayed")
                            or prog["tr"] + sum(calls_of(r) for r in prows[:j])
                            == t_x):
                        cand = rows[:i] + [(GT_WAVE_JUMP,
                                            ("A", prog["at"] + j))]
                        if len(cand) < len(best):
                            best = cand
                        break
        return best

    pending: Dict[tuple, List[tuple]] = {}
    for key in classes:
        try:
            split(key)
            if not held and 2 * taken[key[0]]["bound"] % grid.period:
                continue                # no loop of one cycle holds the grid
            pending[key] = chain_spec(key) + [(GT_WAVE_JUMP,
                                               ("L", None, entry_row(key)))]
        except _Unsupported:
            continue
    # Which classes a class's chain also holds: the same rows from their call.
    inside: Dict[tuple, List[tuple]] = {}
    if compact:
        whole = {key: [row for row in rows[:-1]]
                 + [(loop_key(taken[key[0]]), entry_row(key))]
                 for key, rows in pending.items()}
        for key, rows in whole.items():
            inside[key] = [
                other for other, theirs in whole.items()
                if other != key and rows[-len(theirs):] == theirs
                and (taken[key[0]]["explicit"] or trow(other) == trow(key)
                     + sum(calls_of(row) for row in rows[:-len(theirs)]))]
    loops: Dict[tuple, int] = {}
    programs: Dict[tuple, List[dict]] = {}
    bases: Dict[tuple, int] = {}                # (record, nulls) -> stem row
    stems: Dict[tuple, int] = {}                # stem rows -> first row
    made: Dict[tuple, int] = {}                 # class -> chain's 1-based row
    new_records: List[tuple] = []               # ((record, nulls), bytearray)
    def derive(key) -> Optional[int]:
        """The wavetable row a class's chain can be entered at when an
        allocated chain of the same loop already runs the class's rows from
        the call its note's second row falls on (`own_clock`): a note whose
        row 0 is a call longer than the song's takes the later row of the
        class's chain, the record's own slide it already ran left out, and
        needs no row of its own."""
        return laid_at(key) if clone_there(key) else None

    def laid_at(key) -> Optional[int]:
        """`derive`, whether or not the class's record has its clone yet."""
        info = taken[key[0]]
        lkey = loop_key(info)
        full = (chain_spec(key)
                + [(GT_WAVE_JUMP, ("L", lkey, entry_row(key)))])
        for prog in programs.get(lkey, ()):
            if own_rows:
                # Before the jump `share` cut it at, the rows are its own.
                for j in range(len(prog["rows"]) - 1):
                    if (prog["full"][j:] == full and (
                            lkey[0] == "explicit"
                            or prog["tr"] + sum(calls_of(r)
                                                for r in prog["full"][:j])
                            == trow(key))):
                        return prog["at"] + j
                continue
            for j in range(len(prog["rows"])):
                if (prog["tr"] + sum(calls_of(r) for r in prog["rows"][:j])
                        == trow(key) and prog["rows"][j:] == full):
                    return prog["at"] + j
        return None

    def lay(only=None):
        """Lay the classes, the most frames a row first: those of the loops
        `only` names, which are laid ahead of them, or all."""
        for lkey, info in (only or {}).items():
            loops[lkey] = len(wtbl) + 1
            wtbl.extend(concrete(loop_rows_for(lkey, len(wtbl) + 1), info))
        while (pending and count + len(bases) < limit
               and (not early or EARLY_MAX_CLONES is None
                    or len(bases) < EARLY_MAX_CLONES)):
            if own_clock or own_rows:
                for key in list(pending):
                    at_row = (derive(key) if own_rows or trow(key) != t_row
                              else None)
                    if at_row is not None:
                        made[key] = at_row
                        del pending[key]
                if not pending:
                    break
            best = None
            for key, rows in pending.items():
                info = taken[key[0]]
                nb, _n2 = split(key)
                lkey = loop_key(info, key[1])
                if only is not None and lkey not in only:
                    continue
                shared = share(rows[:-1] + [(GT_WAVE_JUMP,
                                             ("L", lkey, entry_row(key)))], lkey,
                               trow(key) or 0)
                extra = 0
                if lkey not in loops:
                    try:
                        extra = len(loop_rows_for(lkey, 1))
                    except _Unsupported:
                        continue
                if compact and laid_at(key) is not None:
                    shared = []             # another record's class: its clone alone
                if (not early and not clone_there(key)
                        and not own_base(nb, key[0])):
                    try:
                        stem = stem_rows(info["kept"], nb, stem_to, (_SYM_NULL, 0),
                                         nulls_to)
                    except _Unsupported:
                        continue
                    if (tuple(stem), info["bound"] if nb else None) not in stems:
                        extra += len(stem) + 1
                cost = max(1, len(shared) + extra)
                if len(wtbl) + cost > GT_MAX_TABLELEN - row_reserve:
                    continue
                gain = classes[key]["weight"]
                if compact:
                    gain += sum(classes[other]["weight"] for other in inside[key]
                                if other in pending)
                elif own_rows and trow(key) < stem_to:
                    later = key[:3] + (stem_to,)
                    gain += classes[later]["weight"] if later in pending else 0
                score = (gain / cost, -cost, key)
                if best is None or score > best[0]:
                    best = (score, key, shared, lkey, nb)
            if best is None:
                break
            _score, key, shared, lkey, nb = best
            info = taken[key[0]]
            del pending[key]
            if lkey not in loops:
                loops[lkey] = len(wtbl) + 1
                wtbl.extend(concrete(loop_rows_for(lkey, len(wtbl) + 1), info))
            if not early and not clone_there(key):
                if own_base(nb, key[0]):
                    bases[(key[0] % _REAL, nb)] = info["wptr"]
                else:
                    stem = stem_rows(info["kept"], nb, stem_to, (_SYM_NULL, 0),
                                     nulls_to)
                    skey = (tuple(stem), info["bound"] if nb else None)
                    if skey not in stems:
                        # The jump closing a stem is never reached (the second
                        # row's `CMD_SETWAVEPTR` takes the pointer first), so any
                        # loop will do and two records with the same events share
                        # the rows.
                        stems[skey] = len(wtbl) + 1
                        said = concrete(stem, info)
                        end = min(loops.values())
                        if (runs_said and said[-1] in wtbl
                                and said[-1][0] <= GT_WAVE_LAST_DELAY):
                            # Its last wait is another program's.
                            end = wtbl.index(said.pop()) + 1
                        wtbl.extend(said)
                        wtbl.append((GT_WAVE_JUMP, end))
                    bases[(key[0] % _REAL, nb)] = stems[skey]
                rec = bytearray(recs[key[0] % _REAL - 1])
                rec[_WAVE_AT] = bases[(key[0] % _REAL, nb)]
                rec[_STBL_AT] = 0
                rec[_VIBDELAY_AT] = 0
                new_records.append(((key[0] % _REAL, nb), rec))
            full = chain_spec(key) + [(GT_WAVE_JUMP,
                                       ("L", lkey, entry_row(key)))]
            at = len(wtbl) + 1 if shared else laid_at(key) if compact else next(
                prog["at"] for prog in programs[lkey]
                if prog["full"] == full)
            rows_c = []
            for left, right in shared:
                if left == GT_WAVE_JUMP and isinstance(right, tuple):
                    right = (loops[lkey] + right[2]
                             if right[0] == "L" else right[1])
                rows_c.append((left, right))
            wtbl.extend(concrete(rows_c, info))
            if shared:
                programs.setdefault(lkey, []).append(dict(
                    rows=shared, at=at, tr=trow(key) or 0, full=full))
            made[key] = at
            if early:
                # The class is its own instrument: the record, started at the
                # class's program.
                rec = bytearray(recs[key[0] - 1])
                rec[_WAVE_AT] = at
                rec[_STBL_AT] = 0
                rec[_VIBDELAY_AT] = 0
                bases[(key[0], nb)] = at
                new_records.append(((key[0], nb), rec))

    whole_loops = {loop_key(taken[key[0]]): taken[key[0]] for key in pending
                   } if compact else {}
    if 0 < len(whole_loops) <= LOOP_SETS:
        # Which loops are worth their rows cannot be told a class at a time:
        # every set of them is laid out, and the one that covers most kept.
        state = (wtbl, stbl, new_records, loops, programs, bases, stems, made,
                 pending)
        start = [copy.copy(part) for part in state]
        best_set, most = None, -1.0
        for some in range(1, 1 << len(whole_loops)):
            only = {lkey: info for n, (lkey, info)
                    in enumerate(whole_loops.items()) if some >> n & 1}
            size = sum(len(loop_rows_for(lkey, 1)) for lkey in only)
            if len(wtbl) + size > GT_MAX_TABLELEN - row_reserve:
                continue
            lay(only)
            covers = sum(classes[key]["weight"] for key in made)
            if covers > most:
                best_set, most = only, covers
            for part, was in zip(state, start):
                part.clear()
                (part.update if isinstance(part, dict) else part.extend)(was)
        if best_set is not None:
            lay(best_set)
    else:
        lay()
    if not made:
        return blob
    chain_at: Dict[tuple, int] = {}             # (record, rot, A) -> 1-based row
    chain_of: Dict[tuple, int] = {}             # note place -> chain row
    if early and TIE_CHAINS and sid.name in EARLY_TIED_VERIFIED:
        chain_at, chain_of = tie_chains(
            notes, classes, made, taken, loops, wtbl, m, sid, det,
            loop_key, concrete)

    # The notes the patterns have room for: every note of the first lap, and
    # where the copies would pass `MAX_PATTERNS` (or the clones the 62
    # instruments), only the notes before a cutoff frame, the cutoff taken
    # back a tenth of the lap at a time (`TRIM_TO_FIT`).
    frame_at = {n["place"]: n["frame"] for n in notes}
    worth = {n["place"]: n["life"] * (1 if n["frame"] < WEIGHT_WINDOW
                                      else LATE_WEIGHT) for n in notes}
    tie_place = ({n["place"]: n["tie_place"] for n in notes
                  if n.get("tie_place") is not None}
                 if TIE_KEEPS_CLONE and sid.name in EARLY_TIED_VERIFIED
                 else {})
    last_frame = max(frame_at.values())
    cutoffs: List[Optional[int]] = [None]
    if TRIM_TO_FIT:
        cutoffs += [last_frame * k // 10 for k in range(9, 0, -1)]
    tie_places = {n["place"] for n in notes if n.get("tie")}
    rest_of = {n["place"]: n["rest"] for n in notes if n.get("rest")}
    banned: set = set()             # notes that relied on a tie left unmapped
    redo = [False]

    def attempts():
        for ci, c in enumerate(cutoffs):
            while True:
                redo[0] = False
                yield ci, c
                if not redo[0]:
                    break

    joined_ties = (JOINED_TIE_THROUGH and m == 1 and OWN_TIE_THROUGH
                   and getattr(det, "passes_filled", False)
                   and sid.name in OWN_TIE_THROUGH_VERIFIED)

    def copies_of(plans, repoint, new_patterns):
        """The pattern copies as `share_copies` takes them."""
        out: Dict[int, dict] = {}
        for at, p, mapping, _body, _n, (ti, i, repeat), _ties in plans:
            raw = bytearray(new_patterns[repoint[at]])
            for r in mapping:
                raw[1 + (r + 1) * 4 + 3] = 0
            copy = out.setdefault(repoint[at], dict(
                alike=(p, bytes(raw)), notes={},
                chains={r: v[2] for r, v in mapping.items()}))
            for r, (_k, _nb, chain) in mapping.items():
                held_for = copy["notes"].setdefault(r, {})
                held_for[chain] = held_for.get(chain, 0) + sum(
                    worth[(ti, i, play, r)] for play in range(repeat))
        return out

    def instant_tie(prow: tuple, at: int) -> bool:
        return prow[2] == CMD_TONEPORTA and blob[at + 3] == 0

    for cutoff_i, cutoff in attempts():
        # Which row of which orderlist position names which base clone, and
        # which chain the row after it starts. A note whose next row is missing,
        # is a fetch or carries a command is left as it was.
        want: Dict[Tuple[int, int, int], Dict[int, tuple]] = {}
        want_tie: Dict[Tuple[int, int, int], Dict[int, int]] = {}
        for key in made:
            nb, _n2 = split(key)
            for place in classes[key]["notes"]:
                if cutoff is not None and frame_at[place] >= cutoff:
                    continue
                if any(back not in made
                       for _r, _at, back in resumes.get(place, ())):
                    continue            # its clone would leave the rest flat
                run = runs.get(place)
                if run and any(tie not in made
                               for _at, tie in run.ties + run.rests):
                    continue            # it would step on under the tie
                (ti, i, play, r) = place
                want.setdefault((ti, i, play), {})[r] = (
                    key[0] % _REAL, nb, made[key])
                tp = tie_place.get(place)
                if tp is not None and tp[:3] == place[:3]:
                    want_tie.setdefault((ti, i, play), {})[r] = tp[3]
        subtunes = blob[HEADER_LEN]
        pos = HEADER_LEN + 1
        tracks = []
        for _ in range(subtunes * 3):
            n = blob[pos]
            tracks.append((pos + 1, bytes(blob[pos + 1:pos + n + 2])))
            pos += n + 2
        first_named: Dict[int, bool] = {}
        for p, (start, nrows) in enumerate(pats):
            first_named[p] = False
            for r in range(nrows):
                n = blob[start + r * 4]
                if n == 0xFF:
                    break
                if GT_FIRST_NOTE <= n <= GT_LAST_NOTE:
                    first_named[p] = bool(blob[start + r * 4 + 1])
                    break
        plans = []
        stop_rows: Dict[Tuple[int, int], Dict[int, int]] = {}
        forced: Dict[Tuple[int, int], int] = {}
        lost = {"repeat": 0, "next row": 0, "live at the end": 0}
        relies: List[Tuple[tuple, tuple]] = []      # (note, the tie it runs to)
        pending_rest: Dict[Tuple[int, int], Dict[int, int]] = {}
        rest_rows: Dict[Tuple[int, int], Dict[int, int]] = {}
        carried = {"tie": 0, "rest": 0}

        def settle_rests(ti, i, repeat, mapping, stops, entries):
            """The rows that re-enter the cycle after a rest a planned
            segment of entry `(ti, i)` runs into (`_rest_entries`): the first
            of the rest's rows that is empty, where the rest row parks the
            voice with a `CMD_SETWAVEPTR` of its own. A rest in a later entry
            waits in `pending_rest` for that entry's plan."""
            for q, ptr in pending_rest.pop((ti, i), {}).items():
                rest_rows.setdefault((ti, i), {})[q] = ptr
                carried["rest"] += 1
            for r in mapping:
                rests = rest_of.get((ti, i, 0, r), ())
                if r in stops or repeat != 1:
                    continue
                for rest in rests:
                    _ti, i2, play2, row = rest["place"]
                    ent = next((en for en in entries if en[0] == i2), None)
                    if ent is None or play2 != 0 or ent[2] != 1 or i2 < i:
                        break
                    start, nrows = pats[ent[1]]
                    at = start + row * 4
                    if (row >= nrows or blob[at] != GT_KEYOFF
                            or blob[at + 2] != CMD_SETWAVEPTR):
                        break
                    for place, j in rest["entries"]:
                        q = place[3]
                        if (place[:3] != (ti, i2, 0) or q >= nrows
                                or bytes(blob[start + q * 4:start + q * 4 + 4])
                                != bytes([GT_REST, 0, 0, 0])):
                            continue
                        ptr = loops[loop_key(taken[mapping[r][0]])] + j
                        if i2 == i:
                            rest_rows.setdefault((ti, i), {})[q] = ptr
                            carried["rest"] += 1
                        else:
                            pending_rest.setdefault((ti, i2), {})[q] = ptr
                        break

        def resume_rests(ti, i, repeat, mapping, entries):
            """The chain each rest behind a mapped note takes the swing up
            with (`resumes`); one in a later entry waits in `pending_rest`."""
            for q, ptr in pending_rest.pop((ti, i), {}).items():
                rest_rows.setdefault((ti, i), {})[q] = ptr
                carried["rest"] += 1
            for r in mapping:
                for (_t, i2, play2, row), at, key in resumes.get((ti, i, 0, r),
                                                                 ()):
                    ent = next((en for en in entries if en[0] == i2), None)
                    if (key not in made or repeat != 1 or play2 or ent is None
                            or ent[2] != 1 or row + at >= pats[ent[1]][1]):
                        break
                    if i2 == i:
                        rest_rows.setdefault((ti, i), {})[row + at] = made[key]
                        carried["rest"] += 1
                    else:
                        pending_rest.setdefault((ti, i2), {})[row + at] = \
                            made[key]

        def stall_rests(ti, e, i, repeat, mapping, entries):
            """`CMD_SETWAVEPTR` to the loop's resume row on each rest a held
            class runs into before the next note, where the rest row is free
            (`held_stair`); a rest in a later entry waits in `pending_rest`."""
            for q, ptr in pending_rest.pop((ti, i), {}).items():
                rest_rows.setdefault((ti, i), {})[q] = ptr
                carried["rest"] += 1
            for r in mapping:
                ptr = loops[loop_key(taken[mapping[r][0]])]
                for e2 in range(e, len(entries)):
                    i2, p2, rep2, _t2, rows2 = entries[e2]
                    ended = False
                    for q in range(r + 1 if e2 == e else 0, len(rows2)):
                        n2, _k2, c2 = rows2[q]
                        if GT_FIRST_NOTE <= n2 <= GT_LAST_NOTE:
                            ended = True
                            break
                        if (n2 != GT_KEYOFF or c2 or rep2 != 1 or repeat != 1
                                or blob[pats[p2][0] + q * 4 + 3]):
                            continue
                        if e2 == e:
                            rest_rows.setdefault((ti, i), {})[q] = ptr
                            carried["rest"] += 1
                        else:
                            pending_rest.setdefault((ti, i2), {})[q] = ptr
                    if ended:
                        break

        for ti, (off, order) in enumerate(tracks):
            entries = _uv._rows(order, pats, blob)
            for e, (i, p, repeat, _trans, rows) in enumerate(entries):
                maps = [want.get((ti, i, play)) for play in range(repeat)]
                if maps[0] and any(mp != maps[0] or any(
                        ptr_at.get((ti, i, play, r)) != ptr_at.get((ti, i, 0, r))
                        for r in mp) for play, mp in enumerate(maps)):
                    lost["repeat"] += len(maps[0])
                    maps = [None] * repeat
                if (not maps[0] and (ti, e) not in forced
                        and (ti, i) not in pending_rest):
                    continue
                mapping = {}
                stops: Dict[int, int] = {}
                todo = list((maps[0] or {}).items())
                if any((ti, i, 0, r) in tie_places for r, _v in todo):
                    # A tie's own fate is settled before the note it follows
                    # asks whether it needs stopping.
                    todo.sort(reverse=True)
                p_at = pats[p][0]
                for r, val in todo:
                    at = r + ptr_at.get((ti, i, 0, r), ptr_row)
                    nxt = rows[at] if at < len(rows) else None
                    if early:
                        mapping[r] = val
                    elif (nxt is not None and nxt[2] == 0
                            and not GT_FIRST_NOTE <= nxt[0] <= GT_LAST_NOTE):
                        if m == 1 and STOP_AT_FETCH:
                            # At -S1 the program steps on every call and so
                            # starves the pattern effect of whatever follows (a
                            # tie's slide, a slide on a rest row). A next NOTE
                            # row that is no tie restarts the wavetable and ends
                            # the program by itself; where a pitch command is in
                            # the way the program is stopped, `CMD_SETWAVEPTR 0`,
                            # on the row before that note, which must be free.
                            note_at = next((q for q in range(r + 1, len(rows))
                                            if GT_FIRST_NOTE <= rows[q][0]
                                            <= GT_LAST_NOTE), None)
                            if note_at is None:
                                # The note runs to the pattern's end: what
                                # follows is the pattern again (a repeat) and
                                # the next entry; both must reach a note
                                # with no pitch command on the way.
                                walk = (OWN_TIE_THROUGH and m == 1
                                        and sid.name in WALK_QUIET_VERIFIED)
                                follow = [None if e + 1 >= len(entries) else (
                                    _quiet_ahead(entries[e + 1][4], entries,
                                                 e + 2) if walk
                                    else _quiet_to_note(entries[e + 1][4]))]
                                if repeat > 1:
                                    follow.append(_quiet_to_note(rows))
                                if any(v is not True for v in follow):
                                    # What follows may open on an instant tie
                                    # to this note's own pitch that is itself
                                    # a segment: the cycle runs on to its
                                    # chain. Held to after the walk (`relies`).
                                    head = None
                                    if (carry and repeat == 1
                                            and e + 1 < len(entries)
                                            and (ti, i, r) not in banned):
                                        i2, p2, rep2, tr2, rows2 = entries[e + 1]
                                        h = next((q for q, row2 in enumerate(rows2)
                                                  if row2[2] in _PITCH_COMMANDS
                                                  or GT_FIRST_NOTE <= row2[0]
                                                  <= GT_LAST_NOTE), None)
                                        if (h is not None and rep2 == 1
                                                and instant_tie(
                                                    rows2[h],
                                                    pats[p2][0] + h * 4)
                                                and rows2[h][0] == rows[r][0]
                                                and tr2 == _trans
                                                and (ti, i2, 0, h) in tie_places
                                                and h in want.get((ti, i2, 0),
                                                                  {})):
                                            head = (ti, i2, h)
                                    through = (
                                        head is None and OWN_TIE_THROUGH
                                        and sid.name in OWN_TIE_THROUGH_VERIFIED
                                        and repeat == 1
                                        and e + 1 < len(entries)
                                        and _tie_runs_through(
                                            entries, e, _trans,
                                            rows[r][0], pats, instant_tie))
                                    if head is None and not through:
                                        lost["next row"] += 1
                                        continue
                                    if head is not None:
                                        relies.append(((ti, i, r), head))
                            elif (carry and note_at in mapping
                                    and instant_tie(rows[note_at],
                                                    p_at + note_at * 4)
                                    and rows[note_at][0] == rows[r][0]
                                    and not any(rows[q][2] in _PITCH_COMMANDS
                                                for q in range(r + 1,
                                                               note_at))):
                                # An instant tie to the note's own pitch whose
                                # segment is mapped: nothing to starve, the
                                # cycle runs on to the tie's chain.
                                pass
                            elif (joined_ties and repeat == 1
                                    and instant_tie(rows[note_at],
                                                    p_at + note_at * 4)
                                    and rows[note_at][0] == rows[r][0]
                                    and not any(rows[q][2] in _PITCH_COMMANDS
                                                for q in range(r + 1,
                                                               note_at))
                                    and _quiet_ahead(rows[note_at + 1:],
                                                     entries, e + 1) is True):
                                # The tie `_tie_runs_through` reads at the head
                                # of the next entry, in this one's own rows.
                                pass
                            elif any(rows[q][2] in _PITCH_COMMANDS
                                     for q in range(r + 1, note_at + 1)):
                                stop = note_at - 1
                                if (stop < r + 2 or rows[stop][2]
                                        or stop in stops.values()
                                        or stop in {x + 1 for x in mapping}):
                                    lost["next row"] += 1
                                    continue
                                stops[r] = stop
                        mapping[r] = val
                    else:
                        lost["next row"] += 1
                if (not mapping and (ti, e) not in forced
                        and (ti, i) not in pending_rest):
                    continue
                start, nrows = pats[p]
                ties: Dict[int, tuple] = {}
                for play in range(repeat):
                    for r, tr_ in want_tie.get((ti, i, play), {}).items():
                        if (r in mapping and tr_ not in mapping
                                and tr_ < nrows
                                and blob[start + tr_ * 4 + 1] in (0, mapping[r][0])
                                and blob[start + tr_ * 4 + 2] in _PITCH_COMMANDS):
                            # The chain the row after the tie starts: where
                            # that row is free (no note, no command).
                            ch = chain_of.get((ti, i, play, r))
                            if ch is not None and not (
                                    tr_ + TIE_CHAIN_ROW < nrows and all(
                                        blob[start + q * 4 + 2] == 0
                                        and blob[start + q * 4 + 3] == 0
                                        and not (GT_FIRST_NOTE
                                                 <= blob[start + q * 4]
                                                 <= GT_LAST_NOTE)
                                        and blob[start + q * 4] != GT_KEYOFF
                                        for q in range(tr_ + 1,
                                                       tr_ + TIE_CHAIN_ROW
                                                       + 1))):
                                ch = None
                            if ties.get(tr_, (0, 0, ch))[2] != ch:
                                ch = None
                            ties[tr_] = mapping[r][:2] + (ch,)
                for r in mapping:
                    if (ti, i, 0, r) in runs:
                        for tie, _key in runs[ti, i, 0, r].ties:
                            ties[tie[3]] = mapping[r][:2] + (None,)
                body, live = respell(bytearray(blob[start:start + nrows * 4]),
                                     nrows, mapping, forced.get((ti, e)), ties,
                                     held)
                if live is not None:
                    # A clone is still the current instrument at the pattern's
                    # end: safe where the next entry's first note names its own,
                    # else that note is named after it, in a copy of its pattern.
                    # A pattern played `repeat` times meets its own first note
                    # on every play after the first: where that note names an
                    # instrument the clone left live is replaced there, as it is
                    # at the next entry (Thanatos voice 0's 16-note pattern, three
                    # plays, 48 notes, was given up whole for it).
                    nxt_e = e + 1
                    if nxt_e >= len(entries) and ties:
                        # The orderlist's last entry: a tie row left the
                        # clone current at its end, where the entry before the
                        # restart left the record. What follows is the
                        # restart's pattern, which must name its own first note.
                        nxt_e = _restart_entry(order, entries)
                        if nxt_e is not None and not first_named.get(
                                entries[nxt_e][1], False):
                            nxt_e = None
                        if nxt_e is not None:
                            stop_rows[(ti, i)] = stops
                            plans.append((off + i, p, mapping, body, nrows,
                                          (ti, i, repeat), ties))
                            if carry:
                                settle_rests(ti, i, repeat, mapping, stops, entries)
                            continue
                        nxt_e = len(entries)
                    if (nxt_e >= len(entries)
                            or (repeat > 1 and not first_named.get(p, False))):
                        lost["live at the end"] += len(mapping)
                        continue
                    if not first_named.get(entries[nxt_e][1], False):
                        forced[(ti, nxt_e)] = live
                stop_rows[(ti, i)] = stops
                plans.append((off + i, p, mapping, body, nrows, (ti, i, repeat),
                              ties))
                if carry:
                    settle_rests(ti, i, repeat, mapping, stops, entries)
                elif compact:
                    resume_rests(ti, i, repeat, mapping, entries)
                elif held:
                    stall_rests(ti, e, i, repeat, mapping, entries)
        if relies:
            # A note left running into a tie that was not mapped after all
            # would run through whatever follows it: it is walked again as a
            # note that needs its stop.
            planned = {t[:2]: mp for _o, _p, mp, _b, _n, t, _ties in plans}
            broken = {src for src, (ti2, i2, h) in relies
                      if h not in planned.get((ti2, i2), {})}
            if broken:
                banned |= broken
                redo[0] = True
                continue
            carried["tie"] = sum(1 for t, mp in planned.items() for r in mp
                                 if t + (0, r) in tie_places)
        elif carry:
            carried["tie"] = sum(1 for _o, _p, mp, _b, _n, t, _ties in plans
                                 for r in mp if t[:2] + (0, r) in tie_places)
        if not plans:
            return blob
        keys = sorted({(k, nb) for _o, _p, mp, _b, _n, _t, _ties in plans
                       for (k, nb, _a) in mp.values()})
        clone_of = {key: count + 1 + j for j, key in enumerate(keys)}
        rec_of = dict(new_records)
        bodies: Dict[bytes, int] = {}
        new_patterns: List[bytes] = []
        repoint: Dict[int, int] = {}
        for at, _p, mapping, body, nrows, _t, ties in plans:
            for r, (k, nb, chain) in mapping.items():
                body[r * 4 + 1] = clone_of[(k, nb)]
                if not early:
                    q = r + ptr_at.get((_t[0], _t[1], 0, r), ptr_row)
                    body[q * 4 + 2] = CMD_SETWAVEPTR
                    body[q * 4 + 3] = chain
            for r, (k, nb, chain2) in ties.items():
                body[r * 4 + 1] = clone_of[(k, nb)]
                if chain2 is not None:
                    body[(r + TIE_CHAIN_ROW) * 4 + 2] = CMD_SETWAVEPTR
                    body[(r + TIE_CHAIN_ROW) * 4 + 3] = chain2
            for stop in stop_rows.get(_t[:2], {}).values():
                body[stop * 4 + 2] = CMD_SETWAVEPTR
                body[stop * 4 + 3] = 0
            for row, ptr in rest_rows.get(_t[:2], {}).items():
                body[row * 4 + 2] = CMD_SETWAVEPTR
                body[row * 4 + 3] = ptr
            raw = bytes([nrows]) + bytes(body)
            if raw not in bodies:
                bodies[raw] = len(new_patterns)
                new_patterns.append(raw)
            repoint[at] = bodies[raw]
        # Where each copy goes: appended after the song's patterns, and where
        # that would pass `MAX_PATTERNS` (an orderlist byte from `$D0` up is a
        # command, so a number there cannot be named, and the sources the
        # copies leave unplayed are dropped only afterwards) into the slots
        # those sources free (`TRIM_TO_FIT`).
        slot_of = [len(pats) + j for j in range(len(new_patterns))]
        n_after = len(pats) + len(new_patterns)
        reuse = REUSE_SLOTS and n_after > MAX_PATTERNS
        if reuse:
            now = bytearray(blob)
            for at in repoint:
                now[at] = GT_COMMAND_FLOOR          # names no pattern
            free = sorted(set(pattern_references(_tracks_of(blob)[1]))
                          - set(pattern_references(_tracks_of(bytes(now))[1])))
            slot_of = [free[j] if j < len(free) else len(pats) + j - len(free)
                       for j in range(len(new_patterns))]
            n_after = len(pats) + max(0, len(new_patterns) - len(free))
        if short is not None and cutoff_i == 0:
            short[0] = n_after - MAX_PATTERNS
        shared = {}
        if (n_after > MAX_PATTERNS and SHARE_COPIES and m == 1
                and sid.name in SHARE_COPIES_VERIFIED
                and getattr(det, "passes_filled", False)
                and not (early or held or carry)):
            shared = share_copies(copies_of(plans, repoint, new_patterns),
                                  n_after - MAX_PATTERNS) or {}
        if shared:
            kept_js = [j for j in range(len(new_patterns)) if j not in shared]
            new_j = {j: n for n, j in enumerate(kept_js)}
            repoint = {at: new_j[shared.get(j, j)]
                       for at, j in repoint.items()}
            new_patterns = [new_patterns[j] for j in kept_js]
            n_after = MAX_PATTERNS
        if count + len(keys) > limit or n_after > MAX_PATTERNS:
            if cutoff_i + 1 < len(cutoffs):
                continue
            if log:
                log(f"Phased vibrato..........: declined, {len(keys)} clone(s) and "
                    f"{len(new_patterns)} pattern copies would need "
                    f"{count + len(keys)} instruments and "
                    f"{n_after} patterns")
            return blob
        break
    # The notes that got another copy's chain (`share_copies`).
    astray = {(ti, i, r) for at, _p, mp, _b, _n, (ti, i, _rep), _ties in plans
              for r, (_k, _nb, chain) in mp.items()
              if shared and new_patterns[repoint[at]][1 + (r + 1) * 4 + 3]
              != chain}
    out = bytearray(blob)
    for at, j in repoint.items():
        out[at] = slot_of[j]
    res = bytearray(out[:instr_at])
    res.append(count + len(keys))
    res += out[recs_at:recs_at + count * _RECORD_LEN]
    for key in keys:
        res += rec_of[key]
    for table in (wtbl, ptbl, ftbl, stbl):
        res += bytes([len(table)])
        res += bytes(left for left, _right in table)
        res += bytes(right for _left, right in table)
    if reuse:
        table = [bytes(out[start - 1:start + nrows * 4])
                 for start, nrows in pats]
        for j, raw in enumerate(new_patterns):
            if slot_of[j] < len(table):
                table[slot_of[j]] = raw
            else:
                table.append(raw)
        res.append(len(table))
        res += b"".join(table)
    else:
        res.append(len(pats) + len(new_patterns))
        res += out[patt_at + 1:]
        for raw in new_patterns:
            res += raw
    if log:
        frame_of = {n["place"]: n["frame"] for n in notes}
        covered = [(ti, i, play, r) for _o, _p, mp, _b, _n, (ti, i, rep), _ties
                   in plans for r in mp for play in range(rep)
                   if (ti, i, r) not in astray]
        early = sum(1 for pl in covered if frame_of.get(pl, 1 << 30)
                    < WEIGHT_WINDOW)
        total = sum(1 for n in notes if n["frame"] < WEIGHT_WINDOW)
        named = sum(len(classes[k]["notes"]) for k in made)
        log(f"Phased vibrato..........: {len(covered)} of {len(notes)} "
            f"vibrating note(s) ({early} of {total} in the first "
            f"{WEIGHT_WINDOW} frames) started in the original's phase by "
            f"{len(keys)} clone(s) and {len(made)} wavetable chain(s) "
            f"({named} notes in their classes {sorted(made)}, lost to "
            + ", ".join(f"{k} {v}" for k, v in lost.items()) + "), "
            f"{len(new_patterns)} pattern(s) copied, wavetable "
            f"{len(wtbl)}/{GT_MAX_TABLELEN} rows")
        if shared:
            log(f"Phased vibrato..........: {len(shared)} copy(ies) past the "
                f"patterns' room played by the nearest other, {len(astray)} "
                "note(s) out of phase for it")
        if held:
            log(f"Phased vibrato..........: stepped by $F4 on {len(loops)} "
                f"loop(s) of the outer gate's {grid.period} ticks, stalled "
                f"over {carried['rest']} rest(s)")
        if compact and carried["rest"]:
            log(f"Phased vibrato..........: taken up again behind "
                f"{carried['rest']} rest(s)")
        if carry and (carried["tie"] or carried["rest"]):
            log(f"Phased vibrato..........: carried across {carried['tie']} "
                f"instant tie(s) (counted as notes above) and into "
                f"{carried['rest']} rest(s)")
    if runs and marks is not None:
        rows_at: Dict[Tuple[int, int], int] = {}
        for ti, (_off, order) in enumerate(tracks):
            at = 0
            for i, _p, rep, _trans, rows in _uv._rows(order, pats, blob):
                rows_at[ti, i] = at, len(rows)
                at += rep * len(rows)
        said = Counter()
        for _o, _p, mapping, _b, _n, (ti, i, rep), _ties in plans:
            for head in ((ti, i, play, r) for play in range(rep)
                         for r in mapping):
                run = runs.get(head)
                for (_t, i2, play2, r2), key in (
                        run.ties + run.rests + run.more if run else ()):
                    if key in made:
                        at, size = rows_at[ti, i2]
                        marks.setdefault(ti, {})[
                            at + play2 * size + r2] = made[key]
                        said[(ti, i2, play2, r2) in run_ties] += 1
        if log and said:
            log(f"Phased vibrato..........: carried across {said[True]} "
                f"tie(s) to the note's own pitch and {said[False]} rest(s) "
                "behind them")
    if weight is not None:
        planned = {(ti, i, play, r) for _o, _p, mp, _b, _n, (ti, i, rep), _ties
                   in plans for r in mp for play in range(rep)
                   if (ti, i, r) not in astray}
        weight[0] = sum(n["life"] * (1 if n["frame"] < WEIGHT_WINDOW
                                     else LATE_WEIGHT)
                        for n in notes if n["place"] in planned)
    final, gone = drop_unplayed_from(bytes(res), blob)
    if gone and log:
        log(f"Phased vibrato..........: {gone} more pattern(s) its copies "
            "left unplayed dropped")
    return final


# --- the exact speeds, after the classes -----------------------------------

def exact_speeds_after(blob: bytes, sid: SidFile, det: Detection,
                       facts: dict, instruments: int,
                       log: Optional[Callable[[str], None]] = None) -> bytes:
    """`vibrato_speed.exact_speed_pass` over a finished `.sng`, for a
    conversion that also runs `phase_classic_vibrato`.

    Written by `build_sng`, the pass's `CMD_VIBRATO` rows are a vibrato the
    patterns command, and the phase pass declines the whole song on those:
    `vibrato_exact_speed` silently switched `vibrato_phase` off. Run after it,
    the speeds take the columns the classes left free. `facts` is what
    `build_sng` would have passed the pass; `instruments` is the record count
    before the phase pass, so a note on one of its clones names none here and
    keeps the class's own swing. Players appended after the first (their
    orderlists past `facts["tracks"]`) are left alone, as in `build_sng`.
    """
    if not facts or bytes(blob[:4]) != b"GTS5":
        return blob
    instr_at, tables_at, patt_at, pats = _layout(blob)
    _spans, tracks = _tracks_of(blob)
    patterns = [list(blob[at:at + 4 * n]) for at, n in pats]
    wtbl, _ptbl, _ftbl, stbl = _read_tables(blob, tables_at, patt_at)
    count = blob[instr_at]
    column = {name: {g: blob[instr_at + 1 + (g - 1) * _RECORD_LEN + at]
                     for g in range(1, upto + 1)}
              for name, at, upto in (("vib", 5, min(count, instruments)),
                                     ("wave", 2, count))}
    table = list(stbl)
    if not exact_speed_pass(
            sid, det, tracks[:facts["tracks"]], patterns, facts["vib_ptrs"],
            column["vib"], column["wave"], wtbl, table, facts["multiplier"],
            facts["row_calls"], facts["gate_skip"], log):
        return blob
    out = bytearray(blob)
    for (at, n), rows in zip(pats, patterns):
        out[at:at + 4 * n] = bytes(rows)
    start = patt_at - (1 + 2 * len(stbl))
    out[start:patt_at] = (bytes([len(table)]) + bytes(l for l, _r in table)
                          + bytes(r for _l, r in table))
    return bytes(out)

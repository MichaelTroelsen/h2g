# Converter options

Every output-shaping option of `python -m h2g`, what it changes and the
measurement that justified it. Moved out of `README.md` at v0.5.492 so the
README stays an entry point; the wording is unchanged. `python -m h2g --help`
remains the authoritative option list.

## `--max-rows` (pattern slicing)

Goattracker caps patterns at `MAX_PATTROWS`, raised to **128** in GoatTracker
v2.32 (verified in its `src/gcommon.h` and `readme.txt`). The 2005 tool predates
that change and slices at **94**.

94 remains the default because it is what the byte-exact `Commando.sng` fixture
encodes — that fixture is the project's only fidelity anchor, so **the default
must not change**.

Pass `--max-rows 128` for fewer, longer patterns and therefore shorter
orderlists, which brings some tunes back under Goattracker's capacity limits. It
changes pattern granularity only — no subtune is dropped and no file that
converts at 94 fails at 128.

For the current measured effect, generate both reports and compare their
headline counts (see [Corpus survey](MEASURING.md#corpus-survey) below):

```sh
cd python
python survey.py <sid_dir> -o ../docs/SURVEY.md                       # default, 94 rows
python survey.py <sid_dir> -o survey-128.md --max-rows 128       # scratch, not committed
```

## `--terminate-patterns` (explicit pattern end markers)

Goattracker does not trust a pattern's stored length. On load it rescans the
note column for `ENDPATT` and recomputes the length (`countpatternlengths()` in
`gsong.c`), and its own saver always writes `pattlen+1` rows — the data plus one
`ENDPATT` row.

H2G omits that terminator on every pattern slice but the last, so a sliced
pattern's length is whatever the loader's pre-fill left behind. `clearpattern()`
fills rows from `defaultpatternlength` (64 out of the box) onward with `ENDPATT`,
so slicing at 94 happens to work — 94 > 64. Run Goattracker with a default
pattern length above the slice length and every sliced pattern silently gains
trailing empty rows.

`--terminate-patterns` appends an explicit `ENDPATT` row to any slice lacking
one, making the output self-describing and matching what Goattracker itself
writes. It is opt-in because it changes the output bytes, and the byte-exact
`Commando.sng` fixture encodes the original tool's unterminated output. It costs
one row per slice and does not affect how many tunes convert.

## `--format` (gts2 / gts5)

GoatTracker 2.77 loads both, but its **legacy GTS2 import path contains a
buffer overrun** that the modern path does not. In `src/gsong.c:306`:

```c
length = fread8(handle) * 4;        // length is now BYTES (rows * 4)
for (d = 0; d < length; d++)        // but d indexes ROWS
    switch (pattern[c][d*4+2]) { case CMD_PORTAUP: ... }
```

For a 94-row pattern it walks to `pattern[c][1503]` in a row of
`MAX_PATTROWS*4+4` = 516 bytes, writing into following patterns wherever it
finds command `$1`/`$2`/`$3`/`$4`/`$0E` — exactly the portamento commands this
converter emits. The GTS3/4/5 loader has no such conversion loop.

`gts2` stays the default because it is what the byte-exact `Commando.sng`
fixture encodes. **Use `--format gts5` for anything you intend to open in
GoatTracker.** The two outputs differ only by the magic bytes and one extra
byte: an empty fourth (speed) table, which GTS2 has no slot for.

## `--tempo` (playback speed)

This converter emits **one pattern row per Hubbard player tick** — and a tick
is not a frame. The classic players gate their sequencer behind a countdown
(Commando `$5054`: `DEC $5513 / BPL / LDA $5517 / STA $5513`, with the
per-voice duration DEC running only on the reload frame), so one tick lasts
`reload+1` frames: 3 for Commando's main tune, 2 for Thing on a Spring, 4 for
Nemesis the Warlock. The reload value is **per subtune** where init loads it
from a table (Commando `$5F0F`: `TAX / LDA $5514,X / STA $5517` — speeds
2,3,2), and a static data byte where init never writes it (Zoids `$146F`).
The digi engine carries the same gate.

`--tempo auto` reads that value out of the player and writes it as each
subtune's `CMD_SETTEMPO` — a row of `frames` calls is exactly one tick of
`frames` frames. The value goes in pattern data because it survives
`gt2reloc`; the old instrument-63 Attack/Decay route did not (the ~1.2 KB of
padding it needed was stripped by the packer, leaving the tune at
Goattracker's 6-calls-per-row default).

```sh
python -m h2g song.sid --tempo auto     # derive per subtune from the player
python -m h2g song.sid --tempo 6        # explicit calls-per-row, all subtunes
```

Two limits, both from the Goattracker player:

`--slides` reads the second operand byte in the 41 players that fetch one —
and since v0.5.83 it reads it under the right dialect. Two players disagree
about which byte is which half of the 16-bit step behind the *same* fetch
shape: Warhawk takes the operand as the low half with bit 0 as the direction,
and 22 corpus files take it as the high half with `CMP #$BF` as the direction.
Detection picks per file. Read the wrong way round the step came out ~256×
too large and then saturated the 8-bit pattern column, which is what 39% of
the corpus's portamento parameters were doing. In a `gts5` file the column now
carries a speed-table index and the step keeps its full width; a `gts2` file
keeps the packed byte, because its loader reads that column as the value.

The flag now covers all three pattern grammars. The **digi** engine's slide is
effect `$82`, a signed 16-bit per-frame step with the first operand as the high
half (v0.5.86) — present in all nine digi players, used by five of them, 128
columns in total. The **command-table** engine's is command 1, low half first
with the high half masked and the direction in bit 7 (v0.5.87) — present in
both players and used by **neither**, so it changes no corpus byte. Both are
complete readings; only the classic one moves numbers.

- The fastest steady row is **three calls** (`gplay.c:325` reads tempo 0/1 as
  funktempo, and `gplay.c:334` stops the song outright if an instrument's
  gatetimer — always 2 here — exceeds the tick). A tune ticking every 1-2
  frames therefore cannot play at speed in a 1× Goattracker: `--tempo auto`
  writes `frames × multiplier` calls and the log names the `gt2reloc -S`
  value to pack with. See [presets](#per-song-presets--presetsjson) — the
  recommended multiplier is recorded per song. 30 of the 80 converting corpus
  files tick every 2 frames and need `-S2`; none tick every frame.
- **A row of exactly two calls has a second door** in a GTS5 file:
  `CMD_FUNKTEMPO` on a speed-table entry `02 02` (Goattracker readme.txt
  1078-1081; `goatwriter.write_funktempo`). It is used for a subtune whose
  row is 2 calls at the file's `-S` factor -- a non-starting subtune the
  start-subtune rule (`pack_subtune`) used to clamp to 3 calls, 1.5x slow:
  5_Title_Tunes subtunes 1 and 4, Auf_Wiedersehen_Monty 12, Gerry_the_Germ 2,
  Human_Race 4. Every instrument such a subtune runs under -- including
  instrument 1, which a voice opening on rests runs under unnamed -- is bounded
  to gatetimer 1, because a 2-call row's counter never reaches 2
  (`player.s:1090-1098`) and the voice would never fetch its next row. GTS2
  keeps the 3-call floor (no speed table). That bound is kept to the records
  the funk subtune plays: `funk_gatetimers.split_funk_gatetimers` runs last on
  the finished bytes, raises a record only longer subtunes play to its own
  rows' gatetimer, and splits one played in both into the original (raised)
  and a clone with gatetimer 1 that the funk subtune's patterns name
  (instrument 1, opened on without a pattern, is never split). Gerry_the_Germ,
  Human_Race and Auf_Wiedersehen_Monty are the files it moves.
- **The start subtune's speed is the song the init actually starts**
  (v0.5.637). An init may remap the PSID song number before the player runs:
  Dragons_Lair_Part_II's init sends PSID song 0 to song 9 (a row of 8/3
  frames), but `pack_subtune` read speed-table entry 0 (5/2) and packed 6.25%
  fast at `-S2`. `tempo.init_song_remap` runs the init for a primed outer-gate
  player and names the song when exactly one table entry matches the clock it
  leaves and the subtune's own entry does not; `SongSpeeds.song_of` carries
  it and `pack_subtune` packs that song (Dragons: `-S3`, aud 86 -> 93%,
  melody 95 -> 100%, drift -62.5 -> 0 frames/1000). It moves only that file
  in the corpus (`tests/test_pack_subtune_init_remap.py`). Its vibrato and
  slide ratios (bend, travel, depth) fall at the higher call rate -- an open
  follow-up.
- Where no speed gate is found (the command-table dialect derives its row
  from the duration table instead; Mozart/Ninja/Mega Apocalypse use a
  *prescaler* — run the player v of every v+1 calls — whose jittery rate no
  steady tempo can express), auto falls back to the old constant of 3.

`--tempo` is **off by default** to keep the byte-exact `Commando.sng` fixture
intact — an untempo'd file plays at 6 calls per row. `play.ps1` passes
`-Tempo auto`, since that path exists to actually play the file.

**On the PSID speed field:** it is a per-subtune bitmap saying only *whether*
a subtune is CIA-timed rather than VBI-driven — never at what rate. It cannot
yield the tick length; the player's own speed gate is what does.

## `--prune-patterns` and `--dedup-patterns` (size)

The pattern table's size is inferred from the gap between the SID's pattern
LO and HI address tables, so it counts every entry the table has room for —
not every entry the song plays. `--prune-patterns` drops the ones no track's
orderlist references. Across the 95-file corpus it removes **11%** of total
output, and individual tunes far more:

| File | plain | pruned | |
|---|---:|---:|---:|
| `BMX_Kidz` | 30998 | 4059 | −86% |
| `Kings_of_the_Beach_ingame` | 35733 | 9434 | −73% |
| `Ricochet` | 46266 | 12668 | −72% |
| `Skate_or_Die_intro` | 14015 | 4850 | −65% |

It is also a **diagnostic**. `ACE_II.sid` drops from 15596 bytes to 626: its
three orderlists are 2 bytes each and reference *no* valid pattern, so the 38
patterns it emitted were all unreachable. That conversion was already empty —
pruning only stops it looking like 15 KB of music.

Alone among the output-shaping options it **cannot change playback** — a
pattern no orderlist names is unreachable — but it renumbers the survivors, so
it stays off by default like the rest. Because the skipped patterns are never
decoded, it also counts against Goattracker's 208-pattern limit: it converts
`Dragons_Lair_Part_II`, which otherwise aborts.

`--dedup-patterns` is the complementary saving: byte-identical slices share one
Goattracker pattern. It shrinks 43 of 62 convertible files by up to 37%. It
cannot shorten orderlists (sharing renumbers entries, it never removes them),
so unlike pruning it rescues capacity failures only via the pattern limit.

Both compose with each other and with `--max-rows` / `--format`.

## `--pack-repeats` (coverage)

Goattracker's orderlist can say "play the next pattern n+1 times" in two bytes
(`$D0`–`$DF`, `gplay.c:983`), so a run of L identical consecutive patterns
costs `ceil(L/16)*2` instead of L. Hubbard orderlists are full of such runs —
a drum bar held under a melody — and pattern slicing multiplies them, since
every slice of a repeated pattern repeats too.

This is the **only** option that shortens an *orderlist* rather than the
pattern data, and therefore the only one that can rescue a tune from
Goattracker's 254-byte orderlist limit. Measured over the 95-file corpus:

| Options | Converted |
|---|---:|
| defaults | 60 |
| `--pack-repeats` | **63** |
| `--max-rows 128 --prune-patterns --dedup-patterns` | 62 |
| `--max-rows 128 --pack-repeats` | **67** |

It saves little space on its own (0.5% overall — an orderlist is a small part
of a `.sng`); its value is coverage.

The one hazard is that a repeat command is *positional*: Goattracker parses an
orderlist step as `[transpose][repeat][pattern]`, so a repeat emitted directly
after another repeat would be read as that step's pattern number. Version
0/1/3 orderlists can carry Hubbard pattern numbers in `$D0`–`$FD` that pass
through as commands, so this case is real and is handled — see
`test_pack_repeats.py`, which reconstructs what every orderlist plays and
asserts packing does not change it.

## Fitting Goattracker's orderlist limit

An orderlist may be 254 bytes. Three corpus subtunes exceed it — Gremlins 23,
Knucklebusters 0, Monty on the Run 11 — and each used to abort its whole file,
discarding every other subtune with it.

Two mechanisms now keep them:

- an over-long subtune is **dropped on its own**, so the rest of the tune
  converts (it is dropped rather than truncated: cutting one voice short while
  its neighbours play on makes it loop early and drift, which sounds wrong
  rather than absent);
- before that, the orderlist is **compacted by merging** consecutive patterns
  whose rows fit one pattern, which trades a pattern-table slot for an
  orderlist byte.

With `--max-rows 128 --pack-repeats`, merging rescues all three: **no subtune
is dropped anywhere in the corpus.** Knucklebusters' first voice comes down
from 263 bytes to 211.

Merging is attempted **only** for a track that would otherwise cost its
subtune, so nothing that already fits is rewritten and `Commando.sng` cannot
move. It is costed against the packed result rather than applied before it:
identical neighbours are never merged, because a run of one repeated pattern
is `--pack-repeats`' job and it does that in two bytes however long the run
is. Knucklebusters' middle voice is exactly that case — 261 bytes packing to
56 — and merging its pairs first would have made them distinct and cost ~224.

## `--legal-restart` (packing back to `.sid`)

**Except in one player.** Rasputin reads `$FE nn` as a two-byte command that
*continues* the list — its operand reloads the counter above the speed gate,
so it scales the row rate from that step on — and `$FD` as the end of a
voice's list. That is read from each player's own orderlist reader rather than
from the file's version number: applying it to the whole of version 0 rewrote
23 files and broke the byte-exact fixture. Three corpus files test `$FD`
(Knucklebusters, Rasputin, Tarzan) and only Rasputin has the two-byte `$FE`.

The tempo change is emitted as a `CMD_SETTEMPO` in the pattern played at that
step — Goattracker's orderlist has no tempo command — into a *copy* of that
pattern, since the same pattern is played at other tempos elsewhere. Rasputin
gains `melody` 71% → 75%, `retrig` 1.81 → 1.66 and `wave` 43% → 46%, with no
dimension worse and no other file's bytes moved. See
H2G-CONVERSION-METHOD.md § 7.ddddd, which also records why the operand is
*not* the row length: read that way its `$FE 78` would be 121 frames a row
against its neighbours' 3.

The change itself is a whole number of calls, so the part of a row it rounds
away is spent inside each segment's patterns as short runs at one call more
or less (`patterns._compensate_fractional_rows`): Rasputin's `drift` goes
-11.9 -> +0.3 per 1000 and its knee 37 -> 0.2 over 180 s. Same section.
The clock it aims at is the player's own count, not the average row. Rasputin's
handler restarts the gate it reloads, which makes each segment up to a frame
shorter than the average. Read that way, the remaining +0.3 goes to 0.0 and
the matched-attack offset holds at the startup lag of 7 frames, where it had
crept 8 -> 11 (v0.5.516 + rasputin-clock-drift).

Hubbard's `$FE` track byte means *this tune has ended*. Every dialect
implements it the same way — it calls the player's jump-table entry +3, which
is `LDA #$C0` / `STA flag` / `RTS`, and the `BIT flag` / `BMI` at the top of
the play routine then stops fetching notes (Warhawk `$109F`, Last V8 `$809B`,
Saboteur II `$F0A2`).

Goattracker's orderlist has no "stop". The original VB6 tool worked around
that by writing `$FF $FD` — a song-loop whose restart position is out of
range, which makes `gplay.c:969` call `stopsong()`. That is exactly right in
the editor and fatal outside it: `greloc.c:244` **refuses to export** a song
whose restart position is `>= songlen`, and `gt2reloc` reports the refusal to
a console that does not exist headless, so you get exit 0, no message and no
file.

`--legal-restart` rewrites that position to 0. Measured over the corpus with
each song's presets:

| | `.sid` written by `gt2reloc` |
|---|---:|
| without | 50 of 78 |
| with `--legal-restart` | **78 of 78** |

The cost is real: the tune loops from the top instead of ending, so a one-shot
jingle becomes a round. That is why it is opt-in — but without it those 28
tunes cannot be packed at all, which is what blocks the `.sng` → `.sid`
fidelity comparison for them.

Restart position 0 is the only value that can be chosen without knowing the
finished orderlist, since slicing, packing, merging and splitting all change
its length after the track data is built. The rewrite therefore runs last, on
the completed orderlists.

It also repairs a second, quieter case: a voice whose orderlist is nothing but
a marker (`[$FF, $00]`, `songlen` 0) has no legal restart position either.
`greloc.c:201` does not reject those — it **skips the whole subtune**, and
`greloc.c:653` writes the accepted ones consecutively, so the subtune numbers
in the packed `.sid` no longer match the `.sng` it came from. A `siddump`
comparison then quietly measures the wrong tune. Such voices get the same
placeholder orderlist every other unrepresentable subtune gets.

## `--slides` (pitch bends)

Hubbard's pitch-bend command carries a **16-bit** step split across two pattern
bytes. This converter only ever read the first. The second was then decoded as
the note, and every byte after it in that pattern was read one position out —
so a bend did not merely come out at the wrong depth, it desynchronised the
rest of the pattern.

The players do not all agree, so this is gated on detection rather than on the
dialect number: 41 of the 95 corpus files have the second fetch
(`detect.SLIDE_OPERAND_SHAPE`, matched against the player's own
`INY / LDA (patt),Y / STA slidehi,X`), none has a one-byte variant of the same
shape, and for the other 54 the flag does nothing at all. `Commando` is one of
the 54, which is why the original tool never needed it and why the byte-exact
fixture does not move.

Measured over the corpus with each song's presets, 10 s per file:

| | mean melody |
|---|---:|
| without | 67.0% |
| with `--slides` | **67.6%** |

Three files improve — `Flash_Gordon` 8% → **52%**, `Arcade_Classics` 92% →
100%, `International_Karate` 86% → 87% — and one, `ACE_II`, drops 3 points.
Off by default because it changes the output bytes of the 41 files it reaches.

**The related fix is not optional and has no flag.** A portamento's data byte
is a packed value in a GTS2 file but a *1-based index into the speed table* in
GTS3+ (`gplay.c:740`), and this writer emitted an empty speed table — so every
bend it wrote was silently inert in the `gts5` output the presets use. Writing
the table took the corpus from **7** slide frames to **1214** against the
originals' 22876. It changes no melody score, because an attack-based
comparison cannot see pitch movement at all; `FIDELITY.md` now carries a
**slides** column so that class of change is measurable.

The remaining gap is not in the pattern data. Most of what the originals bend
comes from per-instrument effects — the `+7` effect byte, and a pulse-width
sweep in `+6` that is *not* vibrato (see `H2G-CONVERSION-METHOD.md` §7).

## `--effects` (the instrument effect byte)

Instrument byte `+7` has always been read as an "arp style" bit-field — bit
`$01` a drum, bit `$04` an arpeggio whose interval is the high nibble — and a
five-entry wavetable fabricated from it for **every** converted file.

**That reading is one player's.** Warhawk tests the byte with `AND #$08` /
`#$01` / `#$02` / `#$04` and `LSR`×4. Mega Apocalypse tests the whole byte with
`LDA` / `BEQ`. W.A.R. Preview does `LDA` / `BEQ` then `CLC` / `ADC`. One Man and
his Droid does `AND #$E0`. Chicken Song does have an `AND #$02` on it, but its
block `ORA #$80`s into the waveform register — a noise swap, not a pitch
change. Five players, five meanings.

So `--effects` reads each bit **only where the routine that reads it is
present**, found by resolving the address the instrument-load routine stores
`+7` to and requiring the test block to name that address. 44 of the 88 files
that reach a wavetable have the drum routine, 13 the arpeggio one, 4 the
chromatic rise, 21 the pulse-width variant.

- **Bit `$02`, the chromatic rise** — the note climbs a semitone every four
  frames while it is held. Written as a looping note-relative portamento in the
  wavetable, which needs `--format gts5`; a GTS2 file stores no speed table.
  Continuous glide rather than four-frame steps: the rate is exact, the
  stepping is not. A record that **also arpeggiates** (Spellbound `$11`,
  Warhawk `$17`, Thrust `$0A/$0D/$17/$1B`, Bump_Set_Spike `$03`) keeps the
  arpeggio's program and climbs on the pattern side instead: a note per
  semitone, on the counter's own schedule, on `CMD_TONEPORTA` naming a
  speed-table row of `$0000` — the note moves and nothing else does
  (`goatwriter/rise_stair.py`; GTS5 only).
- **Bit `$02`, the fall** — Las_Vegas_Video_Poker `$537B` is the rise block with
  three `DEC` where Warhawk has one `INC`: the note drops three semitones every
  fourth counter step (step size and mask are read off the player,
  `detect.EffectFall`). Only subtunes 8, 9, 10, 14 and 15 play it. Emitted by the
  same pattern-side stair, downward; a record with no arpeggio (`$11`) takes a
  tie (`CMD_TONEPORTA 00`) instead of the zero-speed row. The stair stops at the
  lowest note; the original goes on into table garbage there.
- **Bit `$04` with a zero interval nibble is silent** in the player, because
  the nibble is written into the operand of an `SBC`. The original substitutes
  a `+12` relative note, inventing an octave-up arpeggio — for **315 of the
  corpus's 660** arpeggio instrument records, including all six of Commando's.
- **Bits `$01` and `$04` mean nothing at all in a player that has no such
  routine**, and the original synthesizes both for every file regardless:
  **159 of 450** records setting the drum bit and **544 of 683** setting the
  arpeggio bit are in such a file. Nothing is written for them now.
- **Where the drum routine is present the gesture is written the way the
  player plays it** (Warhawk `$1366`): the record's own waveform on the note's
  first frame, then noise while the block's duration counter is still large,
  then the voice's waveform with the gate released and the frequency falling
  one high byte per frame. The noise is the block's own `BCC` branch, not the
  fabricated tick the original wrote; its length is the player's speed gate
  less one, read at the subtune the file starts on. A record that *also*
  arpeggiates gets it too — the drum block falls through into the arpeggio's
  bit test rather than branching around it, so both run — but loses the sweep,
  which the arpeggio needs the slots for. The drum's *noise ending* is
  measured and deliberately left out; see below.
- **Bit `$02` is the rise in one dialect and an alternating waveform in
  twenty-one others** (W_A_R `$E759`): the voice's waveform swaps every frame
  between the record's `+2` and a second per-instrument table, chosen by the
  low bit of a per-voice frame counter. In 20 of the 21 files the alternate is
  `$81`, noise with the gate on, so it sounds a noise frame every other frame
  under the note. Emitted since v0.5.231, gated on the *routine* being found
  rather than on the bit — no file has both blocks. The note's first frame
  belongs to the init path, so the shape is the frame-0 lead and then the pair
  looping, each half held for `multiplier` calls. Corpus `onset` 82.8% →
  86.7%, and the noise-frame counts land on the originals' (Flash Gordon
  1142/1144, W.A.R. 818/820, Tarzan 1254/1255) with melody, seq, pitch,
  retrig, adsr and the rest unmoved on every file. See
  H2G-CONVERSION-METHOD.md § 7.hhhh.
- **The sweep is as deep as the note is long, and no deeper.** The routine has
  two exits — `LDA freqhi,X / BEQ out`, the frequency reaching zero, and
  `LDA remaining,X / BEQ out`, the note ending — and for a long time only the
  first was expressed, as the distance a `CMD_PORTADOWN` chain can fall before
  wrapping. On a short note the second fires long before it: Commando's
  instrument 13 had room for thirteen steps, was capped at eight, and its
  original takes **five**, because the note is four rows long. A note of `n`
  rows sweeps `(n - 2) * frames_per_row - 1` steps, and the number written is
  the **median** over the notes the instrument is actually played at — one
  wavetable entry chain has to stand for all of them, and the median is what
  minimises the total error against a spread. Traced end to end on two files:
  the dominant sweep now matches the original frame for frame. See
  H2G-CONVERSION-METHOD.md § 7.ccc.

An earlier version applied Warhawk's reading corpus-wide and was caught by
measurement: it put 287 frames of pitch movement into `W.A.R. Preview` and 256
into `Mega Apocalypse`, whose originals have **none**. Gated, the flag changes
no melody score and no corpus slide total in a 10 s window — only `Thrust`
exercises it at all within 60 s (0 → 76 slide frames against the original's
536). It is shipped narrow and verified rather than broad and plausible.

Corpus effect of the drum/arpeggio work, measured over the 82 scored files:
mean **wave** agreement 60.5% → **60.6%**, mean melody unchanged, no file's
convert-or-pack status changed; 22 files up, 16 down. The arpeggio half of it
is invisible to both metrics by construction — an arpeggio moves pitch, and
`melody` compares note attacks while `wave` compares waveform class — so 544
records of invention were removed for a change of 0.0 points. That it does not
show is not evidence it did nothing.

Two shapes were tried and rejected on the corpus rather than on argument:

- **Ending the drum on noise**, as `$139D` does, costs **2.4 points** of wave
  agreement (60.5% → 58.1%) and takes corpus noise frames from 5680 to 10666
  against the originals' 11641. Goattracker latches the last waveform of a
  gated-off voice until the next note, so a trailing noise entry stands for the
  rest of the note; the player stops writing `$D404` when its counter runs out.
- **Keeping the fabricated noise tick** where no drum routine was found is
  worth +0.3 points, and that is about what chance pays: in the files that lose
  the most (`Bangkok_Knights`, `Nineteen`, `Ricochet`) the originals are 46%
  noise by frame, so a tick lands on noise roughly half the time whatever it
  means. Removing it takes corpus noise frames further from the original's
  total (5680 → 4548) while raising agreement — the under-production is real
  and is a separate defect from the invention.

Off by default: it changes the output bytes of the files it reaches, the
fixture among them.

## `--compact-instruments` (the wasted instrument slot)

The VB6 original reserved instrument 1 for a hardcoded **Clear Voice**
placeholder — `AD $00 / SR $00` with a wavetable of `$09`, gate plus testbit —
and started the player's own records at instrument 2. Goattracker reserves
nothing: its format stores instruments from 1, and a pattern column of 0
already means "no change". The placeholder therefore costs an instrument slot,
five wavetable entries, and one of offset between every Goattracker instrument
number and the player's own record number.

With this flag the player's record 0 goes into slot 1 (`goatwriter`'s
`instr_base`) and the numbering matches the player's. Off by default: it
renumbers every instrument in every file, the byte-exact `Commando.sng` fixture
included. `presets.json`'s `always` block sets it, so every conversion made
through `--presets` is compacted. Added in v0.5.161, after the listening
session that established what the placeholder sounds like
(`H2G-CONVERSION-METHOD.md` § 7.bbb).

## `--drop-unnamed-instruments` (records no pattern plays)

Leaves out every instrument record that no pattern row names, and renumbers
the pattern instrument column to match. Instrument 1 is always kept, because
both players start every voice on it (gplay.c:62, player.s mt_chninstr). It
runs on the finished `.sng`, after every clone pass, so the clone instruments
are renumbered rather than dropped. The packed `.sid` is unchanged, since
gt2reloc already maps unreferenced instruments away. The pulse and filter
table rows only a dropped record reaches go with it (pointers, jumps and
`CMD_SETPULSEPTR` / `CMD_SETFILTERPTR` operands renumbered; a block a pattern
command or a wavetable `$F9`/`$FA` row also names stays). The wavetable blocks
of those records go earlier, inside the build (`goatwriter.dead_blocks`,
behind the same option), so the skydive, note-rise and counter-fall passes and
the past-table pointer copies see the rows they free: a block stays if any
kept pointer, pattern `CMD_SETWAVEPTR` operand, jump or `$F8` row reaches it,
and the pointers, operands and jumps are renumbered. If a later pass names a
record whose block went, the build is redone without the drop and says so. At
v0.5.578 under presets, over the 89 files that convert, the wavetable's
unreachable rows went from 2,821 to 641, 71 files move (65 play the same
wavetable programs relocated; 6 spend the freed rows: 5_Title_Tunes,
Battle_of_Britain, Gremlins, Hunter_Patrol, Mega_Apocalypse, W_A_R_Preview; a
historical figure, re-run `tests/test_dead_blocks.py`'s corpus tests to
refresh it). At the tree of 2026-10-17 that is 1,963 of 9,144 pulse rows in
69 files and 71 of 600 filter rows in 6, with the packed `.sid` byte-identical
on all 69 movers (a historical figure: re-run `instrument_drop` over the corpus
to refresh it). Off by default because
the byte-exact Commando fixture carries one unnamed record (instrument 13).
It is set in `presets.json`'s always block, where it moves the 71 corpus files
that carry such a record (measured at v0.5.494). Knucklebusters' empty record
27 was the case that opened it.

## `--ilv-filter-routing` (the interleaved player's per-voice routing)

The interleaved (ILV) player routes each voice into the filter on its own, from
the record a note starts. Without this option every filter program's params row
routes all three voices (`goatwriter.ILV_FILTER_ROUTING`). With it, the union
of the voices' routed bits is written as `CMD_SETFILTERCTRL` (B) commands at
every row where that union changes (`goatwriter.ilv_filter_routing_plan`).
An empty union is `B $00`, which also stops the filter program, because the
original's cutoff never moves while nothing is routed (`ILV_ROUTE_NOTHING`;
Radio_ACE `cut` 1.4305 -> 1.1560 at -t 180 under presets, 2026-10-07).
It needs `--filter` and reaches only files with `det.ilv_filter` and a program
with a passband. Off by default because it moves those files' bytes; it is set
in `presets.json`'s always block. Measured forced at v0.5.496 plus the third
drain, it moved exactly the five ILV files, filtered frames ours -> original:
- Radio_ACE: 4602 -> 2736 (original 2688)
- Go_Go_Dash: 6526 -> 1168 (original 1172)
- Pacific_Coast: 1366 -> 6 (original 0)

## `--arpeggio-default` (the interleaved record's own arpeggio)

An interleaved (ILV) instrument record carries a default arpeggio at byte
+10. At note start the player patches it into the same cell the pattern's
`$83` command writes (`LDA record+10 / STA` over the `LDA #imm` operand;
`h2g/ilv_arp_default.py` matches the byte shape), unless a `$83` was read on
that event, so a note with no `$83` still oscillates. Without the option those
notes play the bare attack pitch. With it, each such note gets the record's
arpeggio as a `CMD_SETWAVEPTR` block (the same `drums._arp_block` the `$83`
path uses); `$83 00` cancels it. Off by default; `presets.json` sets it per
song. Adopted at v0.5.581 on Go_Go_Dash, Lakers_vs_Celtics and Sun_Never_Shines,
together with the ILV tie bit and Go_Go_Dash's `wave_program` (A/B -t 180
--sound against v0.5.580: Go_Go_Dash reversal .255 -> .934, depth .31 -> .93,
aud .899 -> .918; Lakers reversal .370 -> .570; Sun reversal .506 -> .922).
Radio_ACE and Pacific_Coast are left off: there it costs melody unless
`aligned_firstwave` comes with it, which waits on a listening verdict.

## `--wave-alternate` (the derived alternate-noise dialect)

For players whose bit `$02` derives an alternate noise waveform
(`det.wave_alternate_noise`: Chicken Song, Hollywood or Bust), this emits that
waveform as `(wave & 7) | $80`. Measured at -t 180 (v0.5.494):
- Chicken_Song: wave 88.3 -> 83.5% for +1224 noise frames (original 4188),
  with melody unchanged.
- Hollywood_or_Bust: melody 60.5 -> 49.0%.

The preset search refuses it on both files: on Chicken_Song the onset veto
fires, and on Hollywood `keeps_notes` does. So it is listed in
`presets.EXCLUDED_FROM_ALWAYS` rather than in the always block or the search
toggles. Adopting it is a listening decision.

**Chicken_Song adopts it** (user decision 2026-11-01). The onset-veto refusal
above no longer reproduces: forced A/B at c090118 (-t 180 --presets --sound),
aud .9255 -> .9404, loud .9825 -> .9851, wave 92 -> 96%, onset 77 -> 92%,
and no printed column falls. What it fixes is voice 2's record-3 drum, which
the original flips between `$41` and `$81` every frame for 11 frames; the
drum's `$0100`-a-frame pitch fall was not emitted at that point (see below).
The corpus byte-hash moves only Chicken_Song.

**The fall rides the same option** (`goatwriter.stored_fall`,
`detect.STORED_WAVE_FALL_SHAPE`). Record 3's bit `$01` is not a drum -- the
block writes the record's stored waveform to `$D404`, never `#$80`, which is
why `effect_drum` refuses it -- but from call 3 of the note it lowers the
frequency high byte `$0100` a call. A wavetable row is one call and an `F2`
row writes no waveform, so the fall is carried on the alternation's own rows
as relative notes (the nearest of Goattracker's 96 to the frequency the player
writes, -1 -2 -4 -5 -7 -8 -10 -13 semitones from A#3, which is the note
column of the original's own siddump). Byte-inert on every file but
Chicken_Song (guard census: 45 corpus files match the block's guards, 44 carry
`LDA #$80`, one does not). Adopted by ear at v0.5.647: forced A/B at 3a59332
(-t 180 --presets --sound) aud .9404 -> .9424, tie .76 -> .86, tiefr 59 ->
68%, travel 2.92 -> 1.11; loud .9851 -> .9845 prints 99 -> 98%, accepted.

**Retaken at v0.5.588 + the arpeggio fix (v0.5.589): the melody cost is
gone.** Hollywood's record 9 (`$D6`) also sets bit `$04`, whose nibble block
reads the same counter (`detect.WAVE_ALT_ARP_SHAPE`): at mask `$01` the note
lowered by the nibble sounds on the record's own waveform's frames
(`0C4E/11 1A13/81` in the original). The emission dropped that arpeggio; it now
carries it on the pair's own half. At -t 180 under presets, option off -> on:
Hollywood melody .774 -> .774, wave .833 -> .945, noise 0 -> 2998 (original
4500), aud .914 -> .926; Chicken_Song melody unmoved, wave .919 -> .965, aud
.883 -> .897. Against it is `onset_frame_agreement` (Hollywood .889 -> .833,
Chicken .827 -> .788), which anchors each side on its own gate edge -- ours is
the init call, a frame before the pitch.

**Adopted on Hollywood_or_Bust with `--aligned-firstwave`, once the pair took
its phase from the counter** (run record hollywood-or-bust-melody-77-root-cause,
ef431be + the change). The player runs the alternation and the nibble block on
the note's own frame from the global counter `$09A2`, which the new-song call
zeroes, so frame 1 of an even attack is the noise (`tri noi tri noi`); this
branch never passed `alt_first` and played `11 11 81` from each onset.
`goatwriter.derived_arp_parities` walks the counter's parity per instrument,
and where the wavetable owns the attack frame (not under a written firstwave)
the pair and the mask-$01 nibble loop start on it. **An octave record needs
the counter's residue, not its parity** (v0.5.640): record 4 (`$0D`, mask
$04) lowers where bit 2 is clear, and notes 6 calls apart attack on residues
0, 6, 4, 2 of 8, so `derived_arp_residues` walks the residue mod the block's
cycle and `derived_arp_phase_split_plan` clones the record per minority
residue (3 clones). 100 of 224 attacks had opened an octave high: melody .944
-> .997, seq .948 -> .997, aud .935 -> .943, no printed column fell; the
corpus byte-hash moves Hollywood_or_Bust alone (Chicken_Song identical).
`tests/test_derived_arp_phase.py`. -t 180 --sound under
presets, Hollywood shipped -> both options: melody .774 -> .944, seq .774 ->
.948, pitch .900 -> .947, onset .778 -> 1.000, wave .833 -> .945, noise 0 ->
2998 (orig 4500), gate .329 -> .975, tie 1.32 -> 0.94, bend .44 -> .69, travel
.83 -> 1.19, aud .914 -> .935, loud .974 -> .986; the `--diagnose` diagonal s0
55 -> 78%, s1 57 -> 100%, s2 77 -> 94%. `vib` reads 1.16 -> 1.22, and that is
the harness's anchor, not the sound: the shipped trace with its attack anchors
moved one frame onto the pitch reads 1.2248, the adopted one 1.2248, and the
frequency registers are identical on voices 0 and 2 frame for frame. Chicken_Song
(aligned_firstwave shipped) forced on, against the pre-change pair: wave .874
-> .965, onset .769 -> .923, aud .936 -> .940, noise 3780 -> 3716 (orig
4188); still off there.

## `--rest-instrument` (the instrument change that clicked)

An instrument change landing on a rest used to be emitted as a fake `C-0` on
instrument 1 — the Clear Voice above — on the assumption that Goattracker
cannot latch an instrument without a note. It can: `gplay.c:912-914` latches
the instrument column whenever it is non-zero, *before and independently of*
the note test, so a rest row carries the change and sounds nothing. The
placeholder is an all-zero envelope with the testbit set, i.e. a click **and a
retrigger of whatever was sounding** — and 12 rows of Commando played it, 1422
rows across 64 corpus files.

With this flag the change rides the rest itself. Off by default because it
moves the output bytes, the fixture among them — which is the anchor doing its
job, since the VB6 original is what emitted the placeholder. In
`presets.json`'s `always` block. It was found by ear rather than by a column:
no dimension of `FIDELITY.md` reports it (§ 7.bbb).

## `--status-bit6` (the skipped operand and note)

In 61 of the 95 corpus players the status-byte fetch tests **bit 6 first,
and alone**: Commando `$50CF` is `BIT status / BVS`, and the branch lands
past *both* the operand read and the note read, whatever bit 7 says. A
status byte of `$C0-$FE` therefore consumes nothing but itself — where this
decoder read an operand and a note the player never fetched, putting every
byte after them one or two positions out. Gated on the `BIT`/`BVS` shape
(`detect.STATUS_BIT6_SHAPE`); the digi and cmdtable engines fetch
differently and are untouched.

Commando has the shape but its played patterns contain no `$C0-$FE` byte, so
the byte-exact fixture does not move even with the flag on (pinned by a
test). Corpus-wide the bytes it reaches are almost all in *phantom* table
entries and unplayed remainders — at each song's presets only `Last_V8` and
`W_A_R` change at all — which is why this flag shipped **blocked** for two
versions: decoding Last V8's phantom entry `$1C` differently poisoned the
packed file's speed table and took its measured melody from 71% to 3%. Use
it together with the presets' `always` block. `--reject-phantoms`, which once
removed that hazard by replacing provably non-pattern table entries with a
one-rest placeholder, was REMOVED at v0.5.511: a pairwise census over every
always flag (1dde44a) found it moved no bytes on any of the 89 files, because
nothing in a preset conversion decodes those entries any more.

## `--skip-gate` (the row length the gate alone under-reads)

The speed gate is a counter reloaded once per row, so a row looks like
`reload + 1` frames. Most Hubbard players decrement it on only *some* frames —
a second counter jumps past the gate, or returns from the play call outright —
so a row really lasts `(reload + 1) × (O + 1) / O` frames. Reading the gate
alone under-reads the row, and the corpus said so before the mechanism was
found: measured against the original, tunes whose gate says 2 played 2.5–3.0
and tunes whose gate says 3 played 3.5–4.5.

This flag reads the outer counter too (`goatwriter.OUTER_GATE`, and since
v0.5.248 the `RTS` spelling `OUTER_GATE_RTS` that nine files use), and applies
it only where the corrected row is expressible — a whole number, or a fraction
Goattracker can carry through the `-S` multiplier (`effective_frames`,
`MAX_ROW_DENOMINATOR`). Tarzan goes from 0.67 of the original's pace to 1.00
and its melody from 73% to 96%; Delta's row is 5/2 at `-S2`, Deep Strike's 8/3
at `-S3`.

**It moves the recommended `-S` value**, so whatever packs the result has to
pack it at the new one — the converter logs it and `presets.json` records it
per song. On by default via `presets.json`'s `always` block: v0.5.119 shipped
it opt-in and v0.5.120 turned it on, once the regression that had held it back
turned out to be a harness bug. See §§ 7.rrrr and 7.tttt, and `--pace` below
for how the row length is measured against the original.

**It also sets the packed song's call phase** where the gate is the play
routine's first instruction and returns (`goatwriter.call_phase`). The
corrected row is an even grid and the original's is not, so the two agree
frame for frame at one phase only; the converter reads it off both players and
writes it as instrument 63's attack/decay, which gt2reloc takes as the startup
row (greloc.c:1140-1141) -- empty records pad 1..62, and the packed `.sid`
carries none of them. Twenty corpus files get one: the six entry-gate files
(Game_Killer, International Karate, Kentilla, Proteus, Thrust, Warhawk), twelve
JMP-form players, Go_Go_Dash (the JMP form with a prescaler block) and
Spellbound (a zero-page entry gate); on all of them every onset that was a
frame off lands on the original's frame. A constant shift under one frame: no
listener hears it, every per-frame column sees it. The phase also makes the
note-init call visible in the frame before the original's onset, so a song
that gets the record gets every instrument's gate-off firstwave with it
(`call_phase.GATE_OFF_FIRSTWAVE`; see the METHOD section on the call phase).

Since v0.5.699 a JMP-form gate whose cell the init PRIMES is read too
(`call_phase.primed_gate_byte`). Where the gate's reload `STA` is not the cell's
only store, the image byte is not the one the subtune starts from, so
`nibble_gate_byte` declines and the song used to keep gt2reloc's default call
phase. The init run (`arpeggio._init_cells`) now supplies the byte. Dragons_Lair_Part_II
(`$CC25`, primed by `LDA table,X / STA gate-immediate / STA cell`) read one
attack in three a frame late on every voice before; with the byte read, `wave`
95% -> 100%, `otime` 67% -> 100%, `gate` 52% -> 67%, and the corpus byte-hash
moves that file alone. (The count of twenty files above predates this.)

## `--fold-transpose` (transposes past Goattracker's ceiling)

Goattracker's orderlist transpose runs `$E0`–`$FE`, i.e. −16..+14: `$FF` is
`LOOPSONG`, and `gorder.c:70` rewrites a typed `$FF` back to `$FE` for exactly
that reason. Hubbard's players have no such limit and use **24, 36 and 48**
semitones — two to four octaves — in 17 corpus files. Those steps were
clamped to +14, so every note under one played 10 to 34 semitones flat.

A transpose is a pitch offset and nothing else on either side of the
frequency lookup (`CLC` / `ADC transpose,X` in the player, `newnote + trans`
at `gplay.c:927`), so `T` and `(T mod 12) + 12k` are the same interval. This
flag keeps the remainder — always 0..11 — in the orderlist and folds the
whole octaves into the note column of a copy of each pattern the step plays.
Pitches span `$60`–`$BC`, so there is usually room; where there is not, the
step keeps its clamp rather than being *partly* folded, which would only be a
different wrong pitch (and for a transpose of 24, a worse one). The
unfoldable remainder is almost entirely phantom subtunes carrying transposes
of 96 and more.

The cost is one pattern-table entry per distinct (pattern, octaves) pair
against Goattracker's 208; no corpus file stops converting at its presets.
Measured by position-aligned modal semitone delta against the original's
trace: `Deep_Strike` voice 0 `-10@100%` → `+0@100%` (and its melody
similarity 78% → 100%), `Kings_of_the_Beach_intro` and `Rock_Tells_the_Tale`
`-21@100%` → `+1@100%`, `One_on_One_Jordan_vs_Bird` `-9@100%` → `+1@100%`.
The remaining `+1` is a separate unexplained residual those files already
showed on their untransposed voices — not introduced here. Controls
(`Commando`, `Zoids`, `Crazy_Comets`, `Kings_of_the_Beach_ingame`) do not
move. Off by default: it changes the output bytes of the files it reaches.

Note that the file-wide **melody similarity** in `FIDELITY.md` can be blind to
this: it traces one subtune per file, and three of the four fixed files carry
the defect in voices whose attacks the metric already scores at 0%. The modal
delta above is the measurement that sees it.

## `--initial-instrument` (the instrument a voice starts on)

Hubbard's player keeps a per-voice instrument *index* in a three-byte array
and writes it only when a pattern carries an instrument byte. A voice whose
first note is reached before any pattern names one therefore sounds whatever
that array held. **Which value that is comes from the player's init, not the file
image**: since v0.5.524 `tracks._initial_for` returns `det.init_instrument`
(the `LDA #imm / STA array,X / DEX / BPL` store `detect._find_init_instrument`
reads) before it consults the array's image, which is a snapshot the init
overwrites -- all 36 reset-site files whose image differs agree with the init
literal (`reset-idiom-image-vs-literal`, 8618f82, pinned in
`tests/test_reset_idiom_literal_first.py`). Goattracker has the same carry-forward rule --
`gplay.c:914` assigns `cptr->instr` only when the row's instrument column is
non-zero -- but a different starting point: `gplay.c:223` sets every channel
to instrument **1**, which this writer emits as the empty "Clear Voice"
record (attack/decay 0, sustain/release 0). Those voices came out silent.

`Delta_Mix-E-Load_loader` is the file the flag was derived from. Its
orderlists are one pattern per voice, patterns `$18` and `$17` carry no
instrument byte at all, and the array at `$C535` reads `03 09 00` -- exactly
the three records whose ADSR siddump shows the original playing (`3A98`,
`BC5D`, `0CF8`). All of that is still true.

**The gain it was built for is not, and the flag is now measurably wrong on
this file.** The historical figure here read "with the flag voice 1's waveform
agreement goes 33% → 97%". Re-measured at **v0.5.429**, that voice reads
**99.9% without the flag**: whatever made those voices silent was fixed
elsewhere, and the baseline moved out from under the option. Forced on today,
Delta *loses* -- file `wave` 99.7% → 66.4%, `adsr` 66.7% → 33.3%, `pulse_span`
1.007 → 0.387, and voice 2 collapses from **99.9% → 0.5%** while gaining
**1488 noise frames against an original that sounds none**. `melody`,
`sequence` and `pitch_jaccard` are 1.0 either way, so no sequence column can
see any of it.

`Bangkok_Knights`, the only other file the subtune hazard below permits, also
loses: `wave` 42.8% → 40.5%, `gate` 64.1% → 60.2%, and its noise frames move
*away* from the original (1537 → 1508 against 1640). **Those figures are
historical as of v0.5.435**: the flag is now inert on that file, because
`--initial-instrument` and the pre-instrument silence rule below are mutually
exclusive and `Bangkok_Knights` carries the latter. Converted both ways today
its `.sng` is byte-identical.

**IT HAS A MEASURED BENEFICIARY AS OF f0fd20c, AND THE FIGURES ABOVE ARE
HISTORY.** Everything above this paragraph was measured under the off-by-one
numbering, i.e. it measures the bug; do not quote it as current. Re-taken at
-t 60 with the numbering `3262907` corrected, each file against its shipped
preset, the option reaches **3 of 89** songs -- the same three -- and one of
them GAINS:

| file | with the option |
|---|---|
| `Delta_Mix-E-Load_loader` | `adsr` **66.7% → 100.0%** (`adsr_gated_off` 44 → 0), `reversal_ratio` 0.484 → **0.978**, `bend_ratio` 0.792 → 0.940, `wave` 99.73% → 99.83%, comparable instruments 2 → 3 and all matched. `depth_ratio` 1.1045 → 0.9930 and `pulse_span` 1.0066 → 0.9949 are both *closer to 1* in log space. **Adopted.** |
| `Dragons_Lair_Part_II` | bytes move, **every numeric column identical** |
| `Gremlins` | bytes move, **every numeric column identical** |

So the flag is now **on for `Delta_Mix-E-Load_loader`** in `presets.json` and
off everywhere else. The other two are refused on two independent grounds: no
dimension this report carries can see the change at all, and they emit 10 and 7
subtunes against Delta's 1, so the mutable-index hazard below argues against
them regardless of score. It stays off by default because the hazard is real
and the population is three files.

**AND THE REASON IT HAS NO BENEFICIARY IS AN OFF-BY-ONE, NOT THE MECHANISM.**
`tracks._initial_for` returns `initial_instruments[voice] + 2`
unconditionally, and its docstring says that matches "the `+ 2` in
`patterns.decode_entry`". It no longer does: `convert()` passes
`instr_base = 1 if compact_instruments else 2`, so under compact numbering
every real slot is one **lower** than `_initial_for` assumes, and
`compact_instruments` sits in `presets.json`'s `always` block — on for all 83
songs. Delta's array `(3, 9, 0)` yields `[5, 11, 2]`; voice 2 should get
Goattracker instrument 1 and gets **2**, a drum/wave-program record whose
wavetable carries `$81` (noise + gate). That is what sounds the 1488 frames.
Measured at v0.5.435, noise frames per voice over 60 s: with
`compact_instruments` **on** the flag gives `[15, 0, 1488]`, and with it
**off** it gives `[0, 0, 0]` — the same flag, the same file, zero invented
noise once the numbering agrees. So the option has never been measured in a
state where it could help, and "no measured beneficiary" is a statement about
the bug rather than about the mechanism.

**THE FIX IS APPLIED AS OF v0.5.443.** `_initial_for` takes the base the
conversion is actually numbering against, and `apply_initial_instruments`
derives BOTH ends of its guard from it -- goatwriter's `lead = 0 if
compact_instruments else 1` means `lead == instr_base - 1`, so a Hubbard
record occupies `instr_base .. instr_used + instr_base - 1`, which at base 2
is the `2 .. instr_used + 1` the code used to hardcode. The inherited layout
is therefore reproduced by construction, and that identity is pinned by
`tests/test_initial_instrument.py` rather than trusted. Delta's `(3, 9, 0)`
now selects `[4, 10, 1]` where it selected `[5, 11, 2]`.

Corpus byte-hash at v0.5.443, both arms: with the flag **off** -- every
preset's setting -- **0 of 83 files move**, so the fix is inert on everything
that ships; with it **forced on**, **3 of 83 move**, and those three
(`Delta_Mix-E-Load_loader`, `Dragons_Lair_Part_II`, `Gremlins`) are exactly
the files the option reaches at all. **Whether the option now has a
beneficiary is still unmeasured**: the numbering is right, but nobody has
re-run the fidelity comparison on those three with it on, and the paragraphs
above -- Delta losing `wave` 99.7% -> 66.4% and so on -- were all taken
BEFORE the fix and describe the old numbering. Do not quote them as evidence
about the option today.

The flag copies the pattern and repoints that one orderlist step at the copy,
rather than patching in place: the same pattern is played again later in half
these files, where the voice already has an instrument, and a column written
into the shared copy would re-select it every time round. Costs one
pattern-table entry per distinct (pattern, instrument) pair. **It changes the
output of 3 corpus files** -- `Delta_Mix-E-Load_loader`, `Dragons_Lair_Part_II`
and `Gremlins`, measured by byte-hash at v0.5.443. This line previously read
"11", ungraded; that figure counted something else (orderlist steps repointed,
or a wider population) and has not been reproduced, so it is replaced with the
one measurement that was actually taken rather than reconciled with it.

**Not in `presets.json`'s `always` block, and this is the reason.** The array
is mutable player state, so its file-image value is the starting instrument
only for a rip of a single tune. `Commodore_64_Music_Examples` has fifteen
subtunes, and its array (`00 07 05`) names records whose ADSR is `4764`,
`2524` and `2740` while the original plays `5C3A`, `1858` and `0868` -- the
snapshot caught the array mid-tune, and no static read can recover what each
subtune starts from. Turning the flag on there raises melody 15% → 19% and
drops waveform agreement 29% → 0%.

**The criterion is the EMITTED subtune count, not the header's**, and the two
differ constantly. `Delta_Mix-E-Load_loader`'s PSID header declares **16**
subtunes while the converter emits **1** -- so by the header it looks like the
fifteen-subtune hazard above and by what is actually written it is a
single-tune rip. Read the emitted count.

## A note before its voice's first instrument (no flag; per player)

The exact converse of `--initial-instrument`, and the reason the two are
mutually exclusive. Twenty player builds park `$08` — the test bit, every
waveform bit clear — in a voice's stored waveform until an instrument is
named, so the `LDA stored,X / AND gatemask,X / STA $D404,Y` that ends every
play call writes **silence** there. A note reaching the SID before the voice's
first instrument sounds nothing at all. Goattracker has no equivalent state:
its channel starts on instrument 1 and a note row sounds it, so those notes
came out audible. `Bangkok_Knights`' voice 0 sounded 20 of them across frames
1928-2102 while the original is silent until 2145 — the whole of that voice's
deficit (ratio 0.87, pitch 50%; **1.00 and 100%** with the rule applied).

The faithful write is a `KEYOFF` in the note column, which clears the gate and
nothing else — what the player's mask does. It is applied by copying the
pattern and repointing that orderlist step, never by patching in place, for
the same reason `--initial-instrument` does: Bangkok's own leading entry is
pattern 9, material voice 2 plays normally later.

**It is a measured table, not a derivation, and that is deliberate.**
`detect.PRE_INSTRUMENT_SILENCE` is keyed on `(cell address, clearing-store
address)` — two numbers read out of the file's own bytes, so the key names the
player *build* rather than the file; the five corpus files sharing
`$1A43/$104B` and the two sharing `$1654/$103B` each share one key and one
verdict, and no key in the population of 50 spans both verdicts. Five routes
to deriving the flag were each scored against the same ablation ground truth
and each refuted: four cheap static rules, an init interpreter (which turned
out to be a constant classifier — init reaches the store on 0 of the 20, so
the clearing is on the *play* path), a play interpreter (blocked because at
least six of these files install their own IRQ and carry no `playAddress`),
and the value the store writes (set far upstream; 49 of 50 have no `LDA #imm`
within twelve bytes). The instrument that has been right every time is
ablation — NOP the store, re-trace, compare — and
`tests/test_pre_instrument.py` re-runs it for both endpoints on every suite
run, so the table is checkable rather than asserted.

Not an option: it is a property of the player, so there is nothing to switch.
It reaches one corpus file today (`Bangkok_Knights`, 20 notes), because on the
other nineteen every voice happens to name an instrument before its first
note — but the rule applies to all twenty and an orderlist change could expose
it anywhere.

## `--engine N` (a file that carries two players)

A `.sid` can hold more than one player. Powerplay Hockey holds two: the tune
its PSID header starts on, and a second engine driving nine short game cues —
a goal siren, an organ sting, a whistle. The header declares **ten** subtunes
for exactly that reason, and until v0.5.279 this converter emitted one.

`--engine 0` (the default) rips the player `startSong` selects, which is the
tune every other option here is about and the only thing `SURVEY.md`,
`presets.json` and `FIDELITY.md` are generated from. `--engine 1` declines the
digi engine, so the classic detection chains run over the same file and find
the other player's tables:

```sh
python -m h2g Powerplay_Hockey_USA_vs_USSR.sid --engine 1 -o cues.sng
```

Nothing new had to be fingerprinted for this. The cue engine's orderlist table
at `$3C66` is matched by the Rasputin *track selector* signature, its patterns
at `$3C9C`/`$3CBB` by the Delta Mix-E-Load shape, and its instruments at
`$3BA0` by the store shape `_nearest_table` already ranks — all three were
being skipped because `detect()` guards every classic chain on the digi probe
having failed. The option is that one guard.

**It is not a setting, it is a different song.** A preset records the best way
to convert *the* tune, and the cues are not a better conversion of it, so
`engine` is in `presets.EXCLUDED_FROM_ALWAYS` and never appears in a generated
artefact. Put it on a command line.

**Where there is only one player, `--engine 1` refuses.** Eight corpus files
carry a digi player and nothing else; for them declining it leaves the classic
chains nothing to find, and the converter raises rather than assembling a
plausible wrong song out of whatever matched. That refusal is the useful half
of the option's behaviour on the other 94 files.

**What the cues sound like.** All nine convert, pack with `gt2reloc`, and play
the right music: measured against the original's subtunes 1–9 over 12 seconds,
mean melody 75%, with cue 4 exact (41 notes against 41) and cues 2 and 5 at
92% and 95%.

The residue is one mechanism this converter does not model. Each cue carries a
length byte at `$3B37,X` which the init patches into the immediate at `$365C`;
the counter it feeds both skips a speed-gate tick *and*, on the call it reads
zero, declines to advance the orderlist at all. `find_song_speeds` reads the
first half correctly — the table lands as the outer-gate `skip`, and the
per-cue tempos at `$3B2E,X` come through exactly as 2, 2, 3, 2, 2, 3, 3, 2, 3
frames a row — but the second half is an extra stall per cycle that no
Goattracker tempo expresses. So cue *lengths* are approximate, and a cue that
ends in the original loops in the conversion. Remember `--tempo auto` (or
`--presets`): without it Goattracker's startup default of 6 calls a row makes
every cue crawl.

## `--filter` (the filter, which was never emitted at all)

Hubbard drives the SID filter in **32 of the 95 corpus files**, and every one
of them has always been converted with the filter switched off: `goatwriter.py`
wrote a hard-coded empty filter table for every file it has ever produced.
The notes were right and the sound was not.

The data is per instrument, in a two-byte array parallel to the instrument
table and indexed by the same `i * instr_stride`. One routine reads it, and it
is the same routine in every player that has it -- Deep Strike `$C376`, and 23
more files identical apart from the operands:

```
C376  BD E9 C4  LDA cutoff,X      ; per-VOICE running cutoff
C379  18        CLC
C37A  79 56 C5  ADC step,Y        ; += this instrument's sweep step
C37D  9D E9 C4  STA cutoff,X      ; accumulate back
C380  8D 16 D4  STA $D416         ; cutoff HIGH byte only
C383  B9 55 C5  LDA resctl,Y      ; this instrument's resonance/routing
C386  8D 17 D4  STA $D417
```

`resctl` is always exactly `step - 1` -- one array, byte +0 resonance and
routing, byte +1 the signed per-frame step. That held in **24 of 24** files the
shape matched, which is what proves the layout rather than assuming it. Only
`$D416` is written; the low three bits of cutoff at `$D415` are untouched in 26
of the 32 filter-using files, and Goattracker's filter-table cutoff is likewise
a single byte, so the value transfers without scaling.

Goattracker expresses that as three steps -- set passband and resonance, set
cutoff, modulate -- which is what this flag emits, one block per filtered
instrument.

**The gate is the player's own.** The routine runs only for an instrument whose
status byte has bit `$20` set (`LDA status / AND #$20 / BEQ past`). Reading the
array without that test invents a filter: Powerplay Hockey and Wiz both carry
the routine *and* plausible-looking array data while their originals never turn
the filter on, and an earlier version of this flag gave Powerplay five filtered
instruments and 497 cutoff writes against an original that writes it once.
With the gate, both come out untouched.

Applied only where the routine, its passband and the cutoff each note starts
from can all be read. That is 15 files; 10 of them gain an audible filter and
the other 5 have no instrument with the bit set. Measured against the original
over 60 s, in cutoff writes:

| file | original | before | after |
|---|---:|---:|---:|
| I_Ball | 2752 | 1 | 2993 |
| IK_plus | 2916 | 1 | 2993 |
| Pandora | 2831 | 1 | 2993 |
| Trans-Atlantic_Balloon_Challenge | 2759 | 1 | 2961 |
| Nemesis_the_Warlock | 2105 | 1 | 1969 |
| ACE_II | 2860 | 1 | 1915 |
| Nineteen | 2224 | 1 | 1841 |
| Star_Paws | 2777 | 1 | 1674 |
| Thundercats | 2489 | 1 | 1371 |
| Deep_Strike | 481 | 1 | 1515 |
| **Powerplay_Hockey** (never filters) | **1** | **1** | **1** |

Deep Strike is the one that overshoots: a Goattracker modulation step runs for
a fixed number of ticks and the player's sweep is bounded by its own counter,
so a file whose sweep is short gets a longer one here. The others land in the
right order of magnitude.

**What this cannot express.** The player accumulates the cutoff *per voice*;
Goattracker has one filter and one cutoff for the whole tune. That is the SID
chip's limit rather than the format's -- the original has the same single
filter and the same last-writer-wins race between voices -- but it does mean
two instruments sweeping at once come out as whichever was struck last. The
passband is also fixed per file here, so the files that alternate lowpass and
bandpass per note (I_Ball, IK+, Pandora, Star_Paws, Thundercats,
Trans-Atlantic, Nineteen) keep whichever the mode register was set to.

**What `FIDELITY.md` can see of this.** Nothing, until v0.5.78: `wave`
compares the waveform *class* and ignores the filter, and melody, sequence and
pitch compare note attacks, so the evidence this flag worked was the
cutoff-write table above and the disassembly rather than the report. The
report now carries a `filt` column — frames on which a voice is routed into
the filter *and* a passband is selected, ours over the original's, in the
one-sided form that catches an invented filter — and a *Filter* section
comparing how far the cutoff travels on each side, which is the question a
write count cannot answer. What it still cannot see is the two limits named
above: the per-voice cutoff collapsed into one, and the fixed passband.

Off by default: it changes the output bytes of the 15 files it reaches, and
`Commando.sng` -- which has no filter routine -- is byte-identical either way.

## `--vibrato` (the pitch movement that never happened)

Goattracker runs a per-instrument vibrato with no pattern command at all: on
every new note `gplay.c:352-354` loads the instrument's `vibdelay` and its
speed-table pointer, and a channel with no command of its own falls through
into `CMD_VIBRATO`. Those are instrument-record bytes 5 and 6 — and this writer
emitted `0x00, 0x00` there from the day the port began, so **no `.sng` this
project has ever produced vibrated**. 33 of 95 corpus files moved the pitch not
at all where the original does, and 20 of those originals are vibrato-shaped:
their movement returns rather than travels.

**56 of 95 players carry it in one instrument-record byte** (`+5`): bits 3-6 an
amplitude bound, bits 0-2 a right-shift applied to the semitone interval at the
current note. Goattracker's note-relative speed form is the same arithmetic
(`gplay.c:786-792`), so the mapping is close to literal — the period gives
`cmp = bound × multiplier − 2` and the excursion then gives
`rshift = shift + 1 + log2(multiplier)`. Detection is gated on finding both the
parameter split and the depth derivation, which the corpus never separates (all
56, no exceptions), so the flag is a no-op in the other 39 files.

| | before | after |
|---|---:|---:|
| corpus median `bend` | 0.06x | **0.33x** |
| files bending nothing where the original bends | 33 | **11** |
| moved toward the original / away | — | **29 / 6** |

No other column moved. All six that moved away were already overshooting for an
unrelated reason (Thrust 3.74x, Bump_Set_Spike 11.45x) — a correct vibrato
added to a file that already bends ten times too far is still correct.

**Needs `--format gts5`.** A GTS2 file stores no speed table; its loader packs
the vibrato into a single instrument byte and reads bytes 5 and 6 the other way
round (`gsong.c:284-285`). Off by default because it changes the output bytes;
`presets.json`'s `always` block sets it. `Commando.sng` is byte-identical
either way — its player has no such routine.


### The other form: an LFO table (2 files)

The command-table engine — Hollywood or Bust and Chicken Song — carries no byte
in that format at all, which is why both stayed at `bend` 0.00x after the flag
landed. Its parameter byte (the same record `+5`) is a pair of nibbles: the
high one picks **one of four LFO tables**, the low one says how many units of
`interval >> 4` a single table step is worth. The player walks the table one
entry per frame, `$FF` wrapping to the start, and applies

```
table[i] * count * (interval >> 4)
```

as an absolute offset from the note's own frequency. Both files carry the same
four tables and all four are triangles — `0 1 0 -1`, `0 1 2 1 0 -1`,
`0 1 2 1 0 -1 -2 -1`, `0 1 2 3 2 1 0 -1 -2 -1` — which is the only reason a
fixed triangle can stand in for them. The table's **length** is the period and
its **peak** the excursion, so

```
cmp    = length × multiplier / 2 − 2
rshift = log2((cmp + 2) × 2**4 / (2 × peak × count))     rounded in log space
```

Five of Hollywood or Bust's seven vibrato records ask for a ratio that is
already a power of two; two round, the worse of them by a third. The interval
here is `freq(note+1) − freq(note)`, the one *above* the note — exactly what
Goattracker computes — so this mapping does not carry the classic form's 6%
error.

| at `-t 10` | before | after |
|---|---:|---:|
| Hollywood_or_Bust `bend` | 0.00x | **0.41x** |
| Chicken_Song | — | unchanged (nothing it emits falls in the window) |

At `-t 40`, where both files' vibrato instruments are reached, Hollywood or
Bust reads 0.00x → **0.58x** and Chicken_Song 0.79x → **2.07x**. Chicken's
overshoot is not explained by the rounding above (its four reachable records
ask for 1.33x, 1.6x, 1.14x and 0.5x) and is not investigated here; its `bend`
mixes the vibrato with a pre-existing drum-sweep contribution, which is what
already put it at 0.79x with no vibrato emitted at all.

Detection is gated on the parameter split, the table walk and the shift count
all three, and it is consulted **only where the classic form found nothing** —
so it can rescue a file that vibrates not at all and can never disturb one that
already reads. No other corpus file matches the shape (`tests/
test_table_vibrato.py` checks all 95).

### The half-period both forms are matched against (corrected in v0.5.129)

Simulating `gplay.c:795-801` rather than reading its constants gives a
peak-to-peak of `(cmpvalue + 2) × speed` over a period of `2 × (cmpvalue + 2)`
calls — so the **half-period is `cmp + 2` calls, not `cmp / 2`**. Until
v0.5.129 the classic mapping used the `cmp / 2` reading and emitted
`cmp = 2 × bound × multiplier`, which oscillated at roughly **half** the
player's rate in all 49 files it reaches.

`rshift` did **not** change with the correction, and that is not a coincidence.
The old derivation equated the player's `(bound >> 1) × depth` — which the
player's apply loop only ever *subtracts*, so it is a peak-to-peak — with a
Goattracker *amplitude*. A period twice too long and an excursion convention
off by two cancelled in the shift exactly. Only `cmp` was ever wrong.
*Retracted 2026-10-05 (lvvp-vibrato-phase):* the claim that the apply loop
"only ever *subtracts*". It subtracts `bound >> 1` depths and then adds `ctr`
depths, so the peak-to-peak is `bound × depth`. The `rshift` that matches it
is `shift + log2(multiplier)`, which v0.5.369 ships. Evidence is in
`goatwriter/vibrato.py` `_classic_vibrato_entry`.

**`FIDELITY.md` cannot adjudicate the correction, and it is worth being precise
about why.** No dimension it prints measures an oscillation *rate*:
`melody`/`seq`/`pitch`/`retrig` read which notes are struck, and
`wave`/`adsr`/`pul`/`filt`/`cut` read registers vibrato never touches. It moved
`slides` and `bend` on 30 files — 15 toward the original and 15 away, with
corpus mean `melody` unchanged — and even that movement is second-order rather
than a verdict: the old oscillation drifted more than a semitone before
reversing, so **siddump re-read it as a note change rather than a bend** and
dropped those frames from both counts. One_on_One frame 102 is the site (old
`245C (C#5 BD)`, new `2354 (- 0084)`). What makes the correction right is the
derivation and the gplay simulation, not the table. The LFO-table form was
derived from the simulated semantics from the start and is unchanged.

## `--tie` (the note that should not be struck)

**On by default via `presets.json`.** 64 classic-dialect files carry tied
events.

A listener pointed at pattern `$12` of Commando: *"note E-5 on pos 16 should not
be played as a note, the glide from F#5 should stop at E-5 — the attack is too
strong."* Exactly right, and the trace shows it:

```
          ORIGINAL                  OURS (before)
row 15    2E7A 2E2C 2DDE 41         2F43 2EDE 40 → 09    we close the gate
row 16    2BD6 41   no attack       2BDD 41  * ATTACK
```

**Status bit 5 is a tie flag.** It is the same bit as the envelope cut
(`--cut-release`): `LDA duration,X / AND #$20 / BNE skip` at Commando `$517F`
means *don't close the gate at this note's end*. So the original reaches row 16
with the gate still open, and a note event with an open gate only changes the
frequency — no new attack. The glide lands on E-5 and the vibrato takes over on
the same sounding note. We closed the gate and hard-restarted, manufacturing the
attack.

GoatTracker expresses it in one command. `CMD_TONEPORTA` with parameter **0**:

- `gplay.c:811` — `if (!cptr->cmddata) { cptr->freq = targetfreq; ... }`, an
  instant pitch jump rather than a slide;
- `gplay.c:930` — the hard-restart gate-off is skipped *because* the row's
  command is `CMD_TONEPORTA`;
- `gplay.c:355` — the `firstwave` testbit is skipped for the same reason;
- and it zeroes `vibtime`, so the vibrato restarts on the landing, which is what
  the original does.

It goes on the note **following** the tied event, not on the tied event itself —
the original does attack on the slide row; it is the landing that must not.

On Commando, voice 1's attacks go **511 → 501** against the original's 502, and
the waveform through the landing becomes a continuous `41 41 41 41` matching the
original frame for frame. Across the 64 files:

| | median `retrig` | mean `melody` |
|---|---|---|
| off | 1.008 | 82.3% |
| `--tie` | **0.999** | **84.1%** |

Nineteen files improve on `melody`, five lose. The largest single gain is
**Delta_Mix-E-Load_loader, 6% → 100%** (retrigger 2.133 → 1.067) — it was being
re-struck on almost every note. Chimera 86% → 98%, Confuzion 93% → 99%, Action
Biker's retrigger 1.333 → 0.990. The worst regression is Kentilla, `melody`
95% → 85%, whose retrigger nonetheless improves 1.127 → 1.035; `melody` is a
difflib ratio over a fixed window, so removing attacks can shift its alignment
(see *A score is not a clock* in CLAUDE.md).

## `--tie-restart` (the tie whose landing restarts the instrument)

**On by default via `presets.json`** (`presets.FIXED`), off on the bare
command line: Commando is one of the players it reads, and the fixture
encodes the old spelling. Needs `--tie`. It was held out of the `always`
block at v0.5.515 when its first adoption failed 8 pinned tests, and
re-adopted once each was traced: none was a regression in what the original
plays (tie-restart-adoption-review, `.claude/tasks/runs.jsonl`).

`CMD_TONEPORTA 00` skips Goattracker's whole note init. That is right only
where the original skips its instrument start on the landing too, and the
classic players without the legato marker never do: Commando's fetch reloads
its gate mask and runs `$5133-$5151` -- waveform with the gate, pulse, AD,
SR -- on every event that is not a rest, and reads the tie bit only at the
note's end (`$517F`). `goatwriter.classic_tie_restart_family` reads that block
off the code (35 corpus files). A tie whose restart is HEARD -- into another
record, onto a block the restart replays (a drum, a two-stage attack), or
onto a sweep the "voice" dialect reseeds -- becomes a plain note on a legato
clone (gatetimer `$40`), as `legato_tie_clones` spells the note_flag players'
unflagged ties; a tie whose restart writes what the voice already holds keeps
`CMD_TONEPORTA 00`, and so does one a restarted arpeggio block would put out
of the global counter's phase -- unless it lands on one residue only, in which
case it restarts the block laid for that residue (a phase clone's, the
record's own, or one the layout adds for it). Method: H2G-CONVERSION-METHOD.md, *A tie in
the classic players without the legato marker re-runs the instrument start*.

Measured at 6e467ff + the change, -t 180, under presets (historical): 23
files move. Kentilla voice-3 attacks 355 -> 379 (original 379), melody 95% ->
98%; Thrust voice-3 346 -> 386 (original 411), melody 98% -> 100%;
`pulse_span` Samantha_Fox .850 -> .958, Warhawk .450 -> .690. Commando moves
no byte: its 41 ties all restart silently.

## `--tie-late-pitch` (the tie one tick after its attack)

Off by default and per song (a `--presets` entry's `tie_late_pitch`, listed in
`presets.EXCLUDED_FROM_ALWAYS`); byte-inert where it is off.

A note's own init call runs no wavetable (gplay.c:403-405 `goto NEXTCHN`), so
the plain program (`wave wave wave stop`, three note-writing entries) plays on
calls 1, 2 and 3 after it, and at three calls a row call 3 is the NEXT row's
init call. A tie row (`CMD_TONEPORTA 00`) does not skip the wavetable on that
call and `cptr->note` is already its new note, so entry 2's `+0` steps the pitch
there: a call before the original's tie, which lands on its attack's offset.
With the option, entry 2 of a plain record at a 3-call row carries `$80` ("keep
the note"): the same waveform byte is written, and the tie row's own command
lands the pitch on the following call, as it does wherever the program has
already stopped.

Gremlins (Hubbard `00:n40 02:n42`, a one-tick note tied into the next): the
original holds `$2BD6` for f+0..f+2 and steps to `$3138` at f+3; ours stepped
at f+2. Voice 0 had 69 of 69 ties at +3 frames from the attack read -1 and
none after the option (`{-1: 69, 0: 321}` -> `{0: 390}`). Measured at 2036237
+ the change, `--presets` with `"tie_late_pitch": true` on Gremlins, -t 180
(historical): `heard.py` instr 0.934 -> 1.000 (68 pitch mismatches -> 0);
`fidelity.py --sound` travel 0.89 -> 1.05, tiefr 85% -> 90%, no printed column
falls.

Reach: forced corpus-wide it moves 28 of 89 converting files (every file with a
plain 3-call record), of which 14 carry the mechanism (a tie row right after a
one-row note) -- see the task record `gremlins-first-pitch-step-early`.

## `--cut-release` (the release nibble that never sounds)

**On by default via `presets.json`.** A no-op in the 62 corpus files whose
player has no cut routine.

A listener said pattern 12 of Commando "plays too many notes". The notes were
right — voice 1 matches the original at ratio 1.00 over 60 s, and every byte of
the Hubbard pattern decodes to exactly what GoatTracker shows. What was wrong
was the note *endings*. Found at Commando `$517C`:

```
517F  BD F5 54  LDA duration,X
5182  29 20     AND #$20      ; bit 5 -- the tie flag
5184  D0 15     BNE skip      ; set -> hold, no cut
5186  BD F2 54  LDA counter,X
5189  D0 10     BNE skip      ; not the note's last row yet
518B  BD F8 54  LDA wave,X / AND #$FE / STA $D404,Y   ; gate off
5193  A9 00     LDA #$00
5195  99 05 D4  STA $D405,Y   ; attack/decay = 0
5198  99 06 D4  STA $D406,Y   ; sustain/release = 0
```

**Status-byte bit 5 is a tie flag**, and when it is clear the player destroys
the envelope on the note's final row. So the note stops dead, and the record's
release nibble is never audible. This writer copied that nibble into the
GoatTracker instrument, where it *is* — 1298 of 1723 records carry a non-zero
one. Commando's lead has `SR = $5F`, release `F`: every note of a staccato
figure rang through the gap that should separate it from the next, ~5 frames of
sound where the original has 3 and then silence. The gate-off frame itself was
already correct.

Reach: **Commando is 708 cut notes to 21 tied; across the 72 classic-dialect
files 91% of 53308 notes are cut.**

Gated on the routine being *found*, not assumed — `detect.ENVELOPE_CUT_SHAPES`
requires the gate-clear as part of the shape, because a bare
`LDA #$00 / STA $D405 / STA $D406` also matches an init routine clearing the
chip at startup. 33 files match; 9 more have only the loose shape and are
deliberately not claimed.

**Per instrument, not per file.** The cut is a single write on the note's last
row, so an instrument whose effect routine runs every frame overwrites it and
its release *is* audible. On Commando only records 0, 2, 6 and 8 are cut; the
ones carrying the drum bit hold their envelope across the whole gap. Over the
143 unambiguous instruments of the 33 files with the routine, `effect & $01 == 0`
predicts the cut with **98.6%** accuracy, no false negatives and 2 false
positives (`& $07` scores 86.0%, `== 0` 78.3%).

Measured with the `tail` column over the 30 measurable files:

| | mean `tail` | melody |
|---|---|---|
| off | 64.6% | 78.2% |
| every record (v0.5.200) | 62.1% | 78.2% |
| **gated per instrument** | **97.4%** | 78.2% |

Commando goes 71% → 100%. `melody` is unchanged, so no notes are lost — the
change is entirely in what happens after the gate closes. The sustain nibble is
left alone: it governs the note while it plays, which is not what the cut
destroys.

The middle row is what v0.5.200 shipped, and it was a net regression: applying
the cut to every record destroyed the drums, which a listener heard at once
(Commando 71% → 29%, Zoids 83% → 17%, Rasputin 80% → 20%). It scored 27.6% →
99.2% at the time because the `tail` measure then took the release as a *minimum
over the gap* to the next note, which cannot tell this note's cut from the next
note's setup and so counted every instrument as cut. See § 7.nnn.

**It costs `adsr`, and that cost is the metric's.** The `adsr` column compares
the register pair literally, and those players write the record verbatim at the
attack — `295F` where we write `2950` — so an affected instrument reads as a
mismatch. The nibble it disagrees about is one the SID consults only when the
gate falls, by which point the player has already zeroed it; attack, decay and
sustain are identical on both sides. So the sound is the same and the byte is
not. The generated report states this next to the number, and `tail` is the
column that tracks what the envelope does.

Tied notes (9%) keep no release, since GoatTracker's release is per instrument
where the flag is per note. In the player a tied note never gates off at all,
and our decoder already maps bit 5 to `CMD_TONEPORTA`, which skips
GoatTracker's own retrigger — so the two behave alike.

## `--vibrato-command` (the length gate, expressed exactly)

**On by default via `presets.json`.** A no-op outside the global-triangle
dialect (25 files) and outside `--format gts5`.

That player gates the vibrato on the note's own stored duration and nothing
else:

```
BD F5 54  LDA duration,X
29 1F     AND #$1F
C9 06     CMP #$06         ; Commando: shorter than 6 -> no vibrato
90 1C     BCC out
```

A Goattracker *instrument* cannot say "only notes this long", because
`vibdelay` is per instrument, so v0.5.198 measured the two ways of
approximating it with one number and shipped the less-bad one — `vibdelay 8`,
which suppresses short notes correctly and starts every long one ten frames
late. This is the exact form, and it works because of where `gplay.c` puts the
countdown:

```c
case CMD_DONOTHING:
  if ((!cptr->cmddata) || (!cptr->vibdelay)) break;
  if (cptr->vibdelay > 1) { cptr->vibdelay--; break; }
case CMD_VIBRATO:          // <-- fallthrough target, entered directly
```

The countdown lives *inside* `case CMD_DONOTHING`. A row carrying `$04`
oscillates from the note's first call whatever `vibdelay` holds, and `$04 00`
gives `cmddata = 0`, which still enters the case but adds nothing — a per-note
*damping*. So a long note gets `$04 <speed index>`, a short note gets `$04 00`,
and the gate is reproduced note by note. Hold rows already repeat the note
row's command, which is what keeps the oscillation running to the end of the
note.

The gate needs no unit conversion: `patterns._build_raw_pattern` computes
`wait = b1 & 0x1F` from the same status byte with the same mask the player's
`AND #$1F` uses, so a note occupies `wait + 1` rows and `wait >= gate` is a row
count. It is the one rate-like quantity in the writer that is *not* divided by
the multiplier.

**The threshold is read per file, and it is not always 8.** The constant came
from one player and is right for 20 of the 25; the others compare against 6
(Commando), 5, 4, 4 and 2. Assuming 8 on Commando damped 695 of its 705 notes
and vibrated 10. Its own 6 vibrates 50 — and that number is checkable rather
than fitted: Commando's durations are in units of three frames, so `wait >= 6`
means "24 frames or longer", and voice 1 has 27 notes of 24 frames plus 4 of
30, exactly the 31 the original's trace moves the pitch on.

Measured over 2487 notes of the 25 files, on instruments whose only pitch
movement is the vibrato:

| | note agreement | we miss | we invent | onset (median) |
|---|---|---|---|---|
| `vibdelay 8` (v0.5.198) | 85.5% | 153 | 207 | +10 frames |
| the file's gate as a `vibdelay` | 78.9% | 109 | 417 | +10 frames |
| `--vibrato-command` | **92.1%** | 129 | **68** | **+0** |

Better on both axes at once, which no single `vibdelay` could manage: Commando
97.8% → 100.0%, and Battle of Britain, Crazy Comets, Hunter Patrol, Ninja and
One Man and his Droid all reach 100.0%. The middle row is the warning — the
file's own threshold is an improvement as a *command* and a regression as a
*delay*, because a delay is also doing the suppressing and a lower threshold
gives that up. The instrument keeps its speed-table pointer, so a note this
pass cannot reach (its command column already carrying a portamento, or its
instrument not yet named in the pattern) falls back to the v0.5.198
approximation rather than losing its vibrato: zeroing the pointer scores
higher on the agreement column alone but silences 60 notes that qualify.

No dimension of `FIDELITY.md` measures an oscillation *onset*, so the report
cannot adjudicate this one either — see `--vibrato` above for the same problem
with v0.5.129's period fix.

## `--pulse` (the duty cycle that never moved)

Hubbard has **three** pulse engines: 34 corpus files sweep the width between
two per-record bounds, 21 accumulate into its low byte, and 24 run a triangle
between two bounds fixed in the routine. The flag reads all three. The
per-record sweep is described first; the accumulate engine follows under *The
other engine*, and the triangle under *The third engine*.

Hubbard sweeps the pulse width every frame in **43 of the 95 corpus files**,
and until this flag every one of them came out with the duty cycle frozen at
its starting value. `goatwriter.py` wrote one "set pulse width" per instrument
and stopped -- correct for the 328 records whose sweep rate is zero, wrong for
the 414 that sweep. A static duty cycle under otherwise correct notes is a
flat, lifeless lead; it is the second half of the same defect `--filter`
covers, and it was reported by ear before any metric showed it.

The routine is one block, self-modifying, and identical in all 43 files apart
from operands -- Flash Gordon `$128F`:

```
128F  AC 35 15  LDY $1535         ; instrument index * 8, saved at note start
1292  B9 F4 15  LDA bounds,Y      ; ONE byte holding both turning points
1295  29 0F     AND #$0F          ; low nibble  -> lower bound
1297  8D D4 12  STA $12D4         ; self-modifies the CMP below
129A  B9 F4 15  LDA bounds,Y
129D  4A 4A 4A 4A  LSR x4         ; high nibble -> upper bound
12A1  8D BA 12  STA $12BA         ; self-modifies the other CMP
12A4  BD 07 15  LDA dir,X         ; per-voice direction flag
12A7  D0 1A     BNE $12C3         ; set -> descend
12A9  AD 03 15  LDA rate          ; instrument byte +6, copied here at note start
12AC  18        CLC
12AD  7D 47 15  ADC pulse_lo,X    ; 12-bit per-voice accumulator
...
12B9  C9 04     CMP #$04          ; <- upper bound, patched at $12A1
12BB  D0 1D     BNE $12DA
12BD  FE 07 15  INC dir,X         ; hit the top: turn around
```

That the routine **writes its own bounds into its own operands** is what makes
the reading unambiguous: both nibbles of one byte are provably the turning
points and nothing else. The accumulator is written to `$D402`/`$D403` every
frame -- a triangle wave on the duty cycle.

Goattracker's pulse table says exactly this (`readme.txt:887-891`): a "set
pulse width", an ascending step, a descending step, and a jump back. Two
things are approximations, and both are stated in `_pulse_program`:

* the player turns around when the high nibble *equals* a bound, so a rate
  that does not divide the span overshoots by up to one step; the tick count
  here turns around a fraction of a step early instead.
* Goattracker steps the pulse table once per play **call** (`gplay.c:872`)
  where the player steps once per **frame**, so at `-S2` the speed is halved
  and the tick count doubled. An odd rate at `-S2` cannot be halved exactly;
  the ticks are recomputed from the speed actually emitted, so the sweep still
  covers the right band.

Where the rate is zero, or the bounds leave no band to travel, the static
width is kept -- an under-read never invents movement.

**No metric in this repo could see this flag** when it shipped, for the same
reason as `--filter`: `wave` compares the waveform *class*, and pulse is pulse
whatever its width. Measured on the 37 files it reaches, mean melody and mean
wave agreement are **identical to the decimal** before and after. The evidence
that it worked was siddump's `Pul` column, read by a script written for the
occasion: **757 changes to 35892** against the originals' 60056 — **1% of the
original's pulse movement to 60%**. That reading is now the report's `pul`
column, ours over the original's, and it is a movement count rather than an
agreement percentage on purpose: two players sweeping the same duty cycle from
different phases share almost no frame values, and the defect this flag fixes
is a *frozen* width rather than a wrong one.

Off by default: it changes the output bytes of the 37 files it reaches.
`Commando.sng` -- whose player has no sweep block -- is byte-identical either
way.

### The other engine (effect bit `$08`)

The sweep block is absent from 21 files that nonetheless move the duty cycle.
They select a second engine with bit `$08` of the instrument's effect byte, and
it is simpler: add record `+6` to the width's **low byte** every frame and write
`$D402` alone, never `$D403`. The duty cycle races around one 256-wide band
while the high nibble stays where the note put it. Commando `$52AC`:

```
52AC  AD 23 55  LDA $5523        ; the effect byte
52AF  29 08     AND #$08
52B1  F0 15     BEQ skip
52B3  AC 18 55  LDY $5518        ; instrument index * stride
52B6  B9 91 55  LDA rec+0,Y      ; the accumulator: the record's own low byte
52B9  6D 07 55  ADC $5507        ; the rate, self-modified at note fetch
52BC  99 91 55  STA rec+0,Y      ; written back, so a static read sees the seed
52BF  AC EB 54  LDY $54EB        ; voice
52C2  99 02 D4  STA $D402,Y      ; LOW byte only
```

Three facts establish the field layout rather than assuming it. The rate is not
in that block -- `$5507` is absolute and self-modified at note fetch from
record `+6`, which holds in **21 of 21** files and agrees with the independent
SF2 reading in `SIDM2-HUBBARD-KNOWLEDGE.md`. The width is seeded per note by
`PLA / STA rec+1,Y / STA $D403,X / PLA / STA rec+0,Y / STA $D402,X`, giving
`+0` low and `+1` high -- the same two bytes the static path has always written
as a fixed width. And the block indexes the instrument table itself, which the
finder requires: a match naming any other array is rejected.

**The sweep opens at the record's own width, not at a bound** (v0.5.188). The
player reseeds its accumulator from record `+0`/`+1` at each note and sweeps from
there, so the width the record names is the duty cycle every attack is heard on —
and it may legitimately sit *outside* the bounds, in which case the player sweeps
into the band rather than clamping. Trans-Atlantic's lead opens on `$880` with
bounds `$D00`/`$F00`, giving the original a band of `$880`–`$F40`; starting at the
low bound gave 508 of that 1728, and clamping the width into the band gave the
same 508. Keeping it gives **1651**. The fixed-bound triangle engine was given
this treatment in v0.5.174 and this path was not; both now share
`_pulse_triangle`.

In a Goattracker pulse table the accumulate engine is a set to the seeded width,
one ascending leg long enough to cross the low byte, and a jump back to **the set** rather
than to the leg. Jumping to the set is what pins the high nibble: Goattracker's
modulation carries into it (`gplay.c:888-900`) and the player never does. The
approximation is the phase -- the player's accumulator wraps mod 256 and carries
its position into the next cycle, where restarting at the seed does not. The
band and the period are right.

**Bit `$08` is per instrument, not per file**, and it is sparse: 5 of the 21
files carry the routine with no instrument using it at all (Bump Set Spike,
Formula 1 Simulator, Las Vegas Video Poker, Mozart, Thrust), so their flat duty
cycle has some other cause. Measured against the previous release, five files
move the `pul` column and nothing else moves anywhere:

| file | before | after | original |
|---|---:|---:|---:|
| One Man and his Droid | 18 | **724** | 991 |
| Geoff Capes Strongman Challenge | 27 | **771** | -- |
| Zoids | 23 | **343** | -- |
| Commando | 29 | **397** | 376 |
| Gerry the Germ | 25 | **196** | -- |

Sixteen files change bytes; eleven of them move no number, because the records
the engine reaches do not play inside the traced ten seconds.

### The third engine (the triangle with fixed bounds)

**24 corpus files** run a third engine, and in 19 of them it is the `else` of
the bit-`$08` test above — so finding the accumulate engine was never a reason
to stop looking. It is a triangle across the whole 12-bit width, like the
per-record sweep, but its turnaround nibbles are constants in the routine and
its rate byte packs **two** fields. Commando `$524B`:

```
524B  AD 07 55  LDA rate          ; self-modified from record +6 at note fetch
524E  F0 62     BEQ done
5253  29 1F     AND #$1F          ; low five bits: frames between steps
5255  DE 0D 55  DEC counter,X     ; per voice
5258  10 58     BPL done
525A  9D 0D 55  STA counter,X     ; so the period is (rate & $1F) + 1
5260  29 E0     AND #$E0          ; high three bits: the step
526E  79 91 55  ADC record,Y      ; the width lives in the INSTRUMENT RECORD
5277  29 0F     AND #$0F
527A  C9 0E     CMP #$0E          ; the upper turnaround, an operand
527E  FE 10 55  INC dir,X
      ...       descend: the same with SBC, ending CMP #$08
```

A rate of `$44` is therefore 64 every five frames, and a rate of `$1F` is
nothing, thirty-two times — reading it as a plain rate, which is what both
other engines do with the same `+6`, would make a slow sweep frantic and a
static record swept. The bounds are `$08`/`$0E` in all 24 files, which is
exactly why they are read from the two `CMP` operands: a constant that holds
everywhere is indistinguishable from one nobody checked. **Five of the 24 have
no bit-`$08` test at all** and sweep every record, so the gate is honoured only
where it was found; 23 files change bytes, and the 24th (Hunter Patrol) has bit
`$08` set on every record with a nonzero step, so all of them correctly go to
the accumulate engine instead.

Two things carry over and one cannot. The width lives in the instrument record,
shared by every voice sounding it, and nothing reseeds it at note start — the
sweep **free-runs across notes**, where Goattracker reloads a pulse pointer
whenever its instrument is triggered (`gplay.c:375-379`). So the program is
written to start at the record's own width rather than at a bound: that is the
one duty cycle the player is known to open on, and it is what every attack will
be heard on. And a Goattracker pulse speed is a **signed byte**
(`readme.txt:887-889`), so at `-S1` the width cannot move more than 127 a call
where the player moves up to 224. The band still comes out right — the tick
counts are recomputed from the speed actually emitted — but the sweep runs up
to 1.76x slow, and no option can fix that at multiplier 1.

Commando's lead, GT 1, is the example: `$A00` frozen before, `$845`–`$DBA`
after, against the original's `$820`–`$E40`. Note that **`instrmap.py`'s pulse
column could not see this fix** as it stood — it sampled one frame per onset,
and a sweep that restarts with the note is at the same place on every onset
however far it travels. It now reports the band each note covers on both sides,
judged on median travel *within* one note; see § *The instrument map*.

## `--wave-program` (the player's byte-code wave program)

29 corpus files give an instrument a **byte-code program** rather than a plain
waveform, run by an interpreter with three opcodes: `$85` holds (the program's
end), a byte `>= $80` sets a waveform and an absolute frequency, and a byte
`< $80` sets a waveform and subtracts a 16-bit pitch step. It is what carries
Trans-Atlantic's snare — `81 30`, noise at `$30xx`, 43 notes.

Each opcode becomes wavetable entries: one for the absolute form (the pitch
quantised to the nearest semitone, since a wavetable names notes where the
player writes `$D401` directly), one for a `< $80` opcode with a zero operand,
and — **at `-S2` and above** — two where its operand is nonzero: the waveform,
then a `CMD_PORTADOWN` carrying the step, taken as `CMD_PORTAUP` with the
two's complement where the player's subtraction is a rise. The pair still
costs one frame, because a frame is `multiplier` play calls and the waveform
entry does not need them all; at `-S1` there is no spare call, a second entry
would halve the program's rate, and the travel is dropped instead. The
waveform entry writes the pattern's own note only where it has to — the first
slide of a program, and any slide after a `>= $80` opcode, since that one
leaves an absolute pitch in the register — and otherwise leaves the frequency
alone so the portamento steps on from where the last one left it. Writing the
note on *every* slide and correcting it with a portamento of the running sum
is equally right per call and reads as a completely flat pitch on a trace that
samples once a frame. Needs `--format gts5`.

`$85` **holds and does not loop**: the interpreter jumps straight to its
per-frame register writer without advancing the program index, and the index
is zeroed only by the note-fetch path (ACE II `$E36C`–`$E370` against `$E0F7
STA $EBC7,X`). A repeating figure under one of these instruments is the
pattern re-striking the note, not the program running twice.

**The hold's pitch is the accumulator** -- the note less the slides' summed
operands -- and the restore after the program carries that sum as one
portamento. Above `-S1` it always did. At `-S1` it does too, one frame after the
restore (it follows the program, so it costs none of its frames), except on a
record the player vibrates (its vibrato re-centres on the note) and in a song
where any instrument opens on a real or gate-off firstwave (the next note's
init call would open at the tail's pitch). See H2G-CONVERSION-METHOD.md §7.fff.

**At `-S1` the slide frames are a note, not a portamento.** A `slide` opcode is
one wavetable entry there, with no spare call for a travel beside it, so its
frame writes the whole-semitone count that best stands for `note - sum` as a
note relative to the pattern's, chosen against the pitches the instrument is
played at and declined where one count does not stand for 75% of them. Where
the closing hold applies the restore takes the last slide's count and no
travel follows, so the tail is within a quarter-tone of the accumulator and not
on it. Under a real firstwave (`no_test_restart`, `real_firstwave_instruments`)
the first slide frame of a run that some played note of the instrument ENDS on
stays on the note, because the next note's init call would open at the shifted
pitch (Auf_Wiedersehen_Monty melody 0.9830 -> 0.9876; since v0.5.644 Monty
ships `aligned_firstwave` instead, melody .9876 -> .9996, and
`tests/monty_fixture.py` keeps the real-firstwave spelling for the tests). Above `-S1` nothing else changes. A record the player vibrates takes no
closing travel at any `-S` (since v0.5.532). Mega_Apocalypse `$09F9`/`$07E7` and the
`$0797` drums of I_Ball, Bangkok_Knights and Nineteen are the records it moves;
see H2G-CONVERSION-METHOD.md §7.fff for the figures and the two losses.

**One opcode is one frame, and one frame is `multiplier` play calls**, so every
opcode takes a hold entry after it and the program runs at the player's rate at
every `-S`. Until v0.5.235 the emitter refused a multiplier above 1 outright,
which left the option selectable, measured and **inert** for seven of the nine
files that most needed it — they pack at `-S2`, `-S3` or `-S5`. Emitting it
took `onset` to 100% on five files and brought Shockway Rider (404/404) and
Saboteur II (748/753) within 3% of the original's noise-frame count.

An opcode's waveform is copied into the wavetable's left column, where
`$F0`–`$FF` are Goattracker *commands*: Wiz's `$FF` opcode became a jump to row
222 of a 112-row table, which `gt2reloc` refused silently until v0.5.237 routed
the command range through the same `$E0`–`$EF` encoding waveforms below `$10`
already use.

**`$85` does not freeze the last waveform**, which is what this emitter assumed
until v0.5.260. The two opcode kinds write different cells — `>= $80` writes the
one the player copies to `$D404` each frame, `< $80` writes the voice's *stored*
waveform — and the hold reverts to the stored one, i.e. to the last `< $80`
opcode. IK+'s `$08D8` is the proof: its program is `81 11 40 80 80 80 80 80` and
the original plays `11 81 11 40 80 80 80 80 80 40 40 40`, three frames of the
`$40` that opcode 2 stored, where the conversion restored the record's own `$11`
released. Restoring the stored cell instead moves `wave` on 16 files for a mean
**+1.2 pp** (ACE II 83 → 87%, Saboteur II 84 → 88%, Bangkok Knights 40 → 43%).

Where that stored waveform selects nothing — Skate or Die intro and Arcade
Classics both end on `slide $00` — the original goes **silent** for the rest of
the note, and saying so needs `$18` rather than `$E0`: see § 7.bbbbb for why the
packed player never writes the `$E0`–`$EF` range as a waveform.

Off by default; `presets.py --fidelity` selects it per song, and
21 songs carry it in `presets.json`. See §§ 7.fff, 7.kkkk and 7.bbbbb.

## `--sfx-drum` (the drum that was filed as a game sound effect)

Seven corpus files fire a **fixed-pitch noise hit** from the effect byte's bit
`$80`, and it was left unconverted for years on the grounds that it was the
*game's* sound effect — dead code in a rip. It is not. The gate is
`LDA effect / BPL` on the playing instrument's own `+7`, the counter it tests is
that voice's own frame counter (`INC base,X`, written by the player in six of
the seven), and in Trans-Atlantic it fires **226 times in 60 seconds, on the
beat**. See § 7 of the method write-up for the full correction.

```
41 05CE   the note, pulse
81 38CE   noise — frequency HIGH replaced by $38, the note's low byte kept
81 15EB   noise — a second fixed pitch
41 05CE   the note again
```

**The pitch is the point.** `#$38` is an immediate, identical under C-3, E-2,
G-2 and A-2, and `$48` in five of the other six files. The SID's noise is an
LFSR clocked by the frequency register, so noise at the note's own `$05CE`
writes the register and makes *no sound* — which is exactly what shipped in
v0.5.179 before this landed.

A wavetable names notes, not registers, so the pitch becomes the nearest
absolute note: `$3800` → index 68 (`$375C`), inside a quarter-tone, which for
noise nobody can hear. The block is five entries and loops, as the player does:

```
41 00   the instrument's own waveform, at the played note
81 C4   noise at the drum's pitch — the note's SECOND frame
41 00   the note again
03 80   hold for the rest of the period
FF nn   back to the noise
```

**The note comes first, and that is not cosmetic.** Opening on the noise puts
the drum's pitch on the note's own first frame, where siddump names the note,
and the played note never sounds at all — measured, that took Trans-Atlantic's
melody from 94.7% to **50.4%**. Opening on the note keeps both: melody 94.7%,
`wave` 61.1% → 62.4%, and the median noise pitch moves from an inaudible
`$0685` to `$3744` against the original's `$302B`.

**The hit is on the second frame, not at the end of the period** (v0.5.222).
The reason first written down for the measurement above — that the player's
counter is per-voice and free-running, so no wavetable can place the hit — is
wrong: it is zeroed at note start (`LDA #$00 / STA $8934,X`) and the player
fires at `CMP #$01`. The phase is reproducible and note-locked, so the collapse
was an argument against frame 0 and not against frame 1; the drum fired three
frames late for as long as the misreading stood. See § 7 of the method write-up.

Off by default and selected per song by `presets.py --fidelity`. Two files take
it — **Pandora and Thundercats** — and Pandora is the one that has been
auditioned: distinct hits, on the beat, which is what validates the encoding.

**An instrument whose record waveform selects nothing is the drum on its own**
(v0.5.253). `(wave & 0xFE) | 0x01` is `$01` for a `+2` of `$00` or `$01`, and
`$01`–`$0F` are *delays* in a wavetable, not waveforms — `readme.txt` warns
against a delay in an instrument's first step for exactly this reason. Written
literally the instrument set no waveform at all: it inherited noise from
whatever played before and its delay entry applied a *relative* note, so Bangkok
Knights sounded 40 of its 79 noise frames at `freqtbl[0]` = `$0117` where the
drum belongs at `$49E5`.

The conclusion drawn from that was to **decline** such a record, which silenced
the drum instead of mis-pitching it — for the project's life. Nineteen's record
4 is 58 pattern rows and 151 of its original's 267 voice-3 attacks in 60
seconds, and it shipped as `01/00 01/00 01/00 FF/00`: three one-call delays and
a stop. The held byte now goes through the same `$E0`–`$EF` encoding every other
sub-`$10` waveform uses (`gplay.c:527`), so `$E1` writes the `$01` the player
holds between hits:

```
E1 00   gate alone, at the played note      <- the record's own $01
81 C9   noise at the drum's pitch (C#6 = $482D)   <- loop target
E1 00
03 80   ...for the rest of the six-frame period
FF 1D   back to the noise
```

Five corpus files carry such a record and the change reaches exactly those five.
Three of them play one, and none of them moved a dimension down:

| file | melody | seq | retrig | onset | noise |
|---|---|---|---|---|---|
| Nineteen | 77% → **96%** | 78% → 97% | 0.76 → **1.00** | 80% → **100%** | 1502 → 1657 / 1865 |
| Bangkok Knights | 96% | 88% → **97%** | 0.86 → **1.01** | 100% | 1447 → 1543 / 1640 |
| Pandora | 96% → **98%** | 96% → 99% | 0.97 → 1.03 | 86% | 812 → **839** / 877 |

The remaining two carry `+2 $00` in a record **no pattern row names**, so what a
`$00` record's gate should do between hits is still unmeasured — the held frames
gate on, as they do for every other record, rather than on a guess.

**Trans-Atlantic was selected and then vetoed by a listening test**, which is
what `presets.FIDELITY_VETOED` is for. `wave` rose for it and the pitch matched,
and it was still heard as a beep rather than a drum. The snare that file is
actually missing is GT 3's **byte-code wave program** — effect bit `$08`,
pointers at `$116B`, and its first two bytes are `81 30`, "noise at `$30xx`" —
which nothing reads yet. Adding a wrong drum while the right one is absent makes
the tune worse, and no column in the report can see the difference. Vetoes live
in `presets.py` rather than hand-edited into the generated `presets.json`, so the
reason survives the next regeneration; `tests/test_preset_passthrough.py` fails
if a shipped preset still carries one.

### The snare, and the overshoot that hid inside it (v0.5.203)

`--wave-program` reads that program in the 29 corpus files that carry the
interpreter. It emits nothing for a file whose *gate* — the effect-byte bit
selecting the program — could not be read, because a guessed bit would invent a
program for every record carrying it; until v0.5.227 that silently covered Mega
Apocalypse, whose gate the walk missed by two bytes because it stores the saved
index to zero page where the other 28 store absolute. There are now none.

Reading the program was for a long time not
enough: with it on, the snare *existed* but sounded 670 noise frames against the
original's 387. Comparing **run lengths** rather than totals named both causes at
once (`fidelity.noise_runs`):

```
instrument 0729 (43 notes)   original: 43 runs of 1, 43 runs of 8
                             ours:     43 of 1, 36 of 6, 3 of 30, 2 of 54, 1 of 78
```

The program is `81 30` (noise, 1 frame), two slides under released waveforms
(2 frames), then eight `80` opcodes (8 frames of noise), then hold.

1. **A slide opcode cost two wavetable entries** — the waveform, then a
   portamento command — so the program ran 13 frames where the player's runs 11.
   Everything after was late and the closing burst was truncated to 6 frames. It
   is one entry now, and the two frames of pitch movement are dropped: the frame
   count is what a percussion transient is made of, the movement under a released
   waveform is not.
2. **The program ended holding noise.** The comment claimed GoatTracker "keeps
   the last waveform, as the player does" — the player does not. Its note-end
   routine writes the *stored* waveform with the gate cleared (`LDA $54F8,X /
   AND #$FE`, the same routine as `--cut-release`), so a program ending on noise
   stops sounding noise. Holding it let the burst run into the gap before the
   next note: the 30-, 54- and 78-frame runs. The record's own waveform is now
   emitted before the stop.

With both, the snare's runs came out **identical to the original's** —
`{1: 43, 8: 43}` on each side, 387 noise frames against 387, where without the
program voice 2 sounds none at all.

**Both of those numbers move again in v0.5.217**, and the trade is worth stating
rather than hiding. The program was being emitted from wavetable entry 0, where
the player reaches it only on a note's *second* frame — see
[the first frame](#the-notes-first-frame-belongs-to-the-record) below. Corrected,
frames 0..10 of every note match the original exactly, but our note here is one
frame shorter than the original's, so the burst's last frame no longer fits:
`{1: 43, 7: 36, 8: 7}`, 351 noise frames against 387. A run in the right place
and one frame short, in place of a run of the right length one frame early.

The same correction settles the melody objection below. `melody` used to fall
95% → 85% with the program on, because the program's noise landed on the note's
own attack frame and siddump named 43 notes by the snare's pitch instead of the
played note's; with the record's waveform back on frame 0 the gate edge carries
the played note again and `melody` returns to **95%** (`seq` 86% → 94%) at
unchanged note counts.

The search still scores it as worse, and structurally rather than by a margin:
`fidelity_better`'s `finds_noise` test requires the *reference* to have no
audible noise, and this file has plenty from another instrument — a per-file test
for a per-instrument defect, so a missing snare is masked by a present hi-hat.
So it is recorded in
`presets.FIDELITY_CONFIRMED`, the mirror of the veto above: a listening verdict
that the search disagrees with, kept in `presets.py` with its reason rather than
hand-edited into the generated file. Scoring `finds_noise` per instrument off
`noise_runs` is the real fix and would re-decide every file's toggles, so it
wants its own commit and its own corpus run.

### It ran at one speed only, and that hid nineteen instruments (v0.5.235)

Until v0.5.235 this emitted nothing at all for a song packed above `-S1`:

```python
if fmt != FORMAT_GTS5 or max(1, multiplier) != 1:
    return None
```

The reasoning was sound — one opcode is one of the player's frames, a wavetable
steps once per *call*, so at `-S2` the program would run twice as fast — and the
consequence was not. Eight of the nine files whose `$01` records the onset
census flags as opening on a noise transient we hold flat carry a wave program,
and seven of them pack at `-S2`, `-S3` or `-S5`. The option was offered to
`presets.py --fidelity`, measured across two corpus searches, and could never be
chosen, because it changed no bytes.

Each opcode now gets a hold entry after it (`_wave_hold_byte`, the same
encoding `_first_frame_lead` uses), so the program lasts the same number of
*frames* at every `-S`, at the cost of a table roughly twice as long — which
nothing starves for, since the caller's budget already reserves five entries for
every later record and the loop already stops on it.

With the option forced on, the noise-frame counts land on the original's:
Shockway Rider 404 against 404, Saboteur II 748 against 753, Kings of the Beach
1975 against 2143, and `onset` reaches 100% on four of them.

**Star Paws is the one that needed the search rather than a forced A/B.**
Forced on over that song's existing preset it collapses — voice 1 keeps every
attack and renames every one, the signature of an absolute pitch landing on the
attack frame. The cause is `--no-test-restart`, which that preset carried: it
owns frame 0, so the emitters leave it alone, the program's first opcode
becomes wavetable entry 0, and at `-S2` that is still inside frame 0. The
search varies all five toggles together and simply drops `no_test_restart`;
Star Paws ships `wave_program` alone at melody 97% (unmoved), `onset` 56% →
78%, noise 944 → 1614. Forcing one option on top of a preset measures the pair.

`Wiz` is the one file of the nine at `-S1`, so it was already emitting the
program; `gt2reloc` writes no `.sid` for the result, with exit code 0 and no
message. Pre-existing, and not about the multiplier.

**One combination that will not convert no longer costs a song its search.**
Four of W_A_R's 31 overflow Goattracker's 255-entry wavetable at `-S4`, the
exception escaped, and the song fell back to the structural defaults — losing
the `two_stage` an earlier search had measured. A candidate that will not
convert is now skipped and named on stderr, like a `.sng` `gt2reloc` refuses;
a song whose search fails outright keeps what the previous run recorded. The
overflow itself is open: above `-S1` a drum record takes six entries and only
its sweep is checked against the budget.

## `--sfx-drum-bandpass` (the drum's one frame of bandpass)

The drum's fire block writes more than noise. Nineteen `$948A`: `$48 → $D40F`,
`$81 → $D412`, `$60 → $D416`, `$2F → $D418`, and the next frame's
`LDY #$1F / STY $D418` takes the passband back. On the sfx-drum files that
filter, **1109-1487 routed frames a file are that bandpass** (`-t 180`, v0.5.516,
historical) and `--sfx-drum` emitted none of them. Needs `--sfx-drum`, `--filter`
and `--format gts5`. **Off by default; per song, adopted by `presets.py --fidelity`
where `bnote` rises (it loses on `band`, the lag-aligned column)** — see below. `detect.find_sfx_drum_bandpass` reads the pair
only where it sits directly behind the drum's `SFX_DRUM_SHAPE` match.

**The blip lives in the drum record's own filter program.** Goattracker has one
filter pointer for the whole tune, so a wavetable `CMD_SETFILTERPTR` from the
drum would abandon whatever sweep was running — another voice's included — and
could not come back to it: nothing records where the accumulator stood. A
record that is both a drum and a filter carries a loop instead:

```
90 F4   set params: lowpass, voice 3 (the record's own)
00 40   set cutoff
A0 F4   ← the blip: bandpass for one FRAME (multiplier calls)
90 F4   the record's own passband back
04 FA   the sweep, 4 calls     ┐ period * step spread over the
FF 03   jump to the blip       ┘ period*multiplier - 2 calls that modulate
```

The two params calls do not modulate (gplay.c:265-275), so the period's whole
travel is spread over the other calls and every period ends where the player's
does. The jump takes no call (gplay.c:256-260), which is also why the sweep no
longer stops after the table's longest step. Where the noise lands is read off
the **laid-out wavetable** (`sfx_drum_hit_lattice`), not derived: the plain loop
opens a whole frame in (`-S3`: call 3), the second-note prologue one call in.
A block that does not fit `GT_MAX_FILT` keeps the old sweep. A record routing no
voice (Nineteen's 14, a clear) gets none: the bandpass would be inaudible.

**Five files move** (forced on over the presets; 89 compared, 6 not in
presets): I_Ball (filter table 15 → 22 of 64 rows), Nineteen (15 → 20), Pandora
(16 → 25), Thundercats (28 → 33), Trans-Atlantic (8 → 10). Bangkok_Knights and
Mega_Apocalypse do not: their fire block has no `$D418` store to read. Star_Paws
does not: its drum record is not a filtered one (0 of its original's 1116 BP
frames are reachable, `-t 180`). Thundercats reaches 114 of the original's
1171 BP frames: its drum is mostly record 0, unfiltered, and a blip there would
have to live in whichever OTHER record's program is running.

**THE `$60` CUTOFF IS NOT CARRIED, AND IT CANNOT BE WITHIN THE TABLE.** After
the spike the sweep is where it would have been, which is a different number at
every hit; restoring it takes an absolute `FILT_SET_CUTOFF` per hit — a params
row and a cutoff row for the blip, the same two for the restore, one modulation
row: five rows a hit. A note sustains up to ~20 hits (chains of 19-20 at exactly
`period` frames on Nineteen, `-t 180`), so one record needs ~100 rows against 64
for the whole table. A looped restore can only be a constant. Measured at
`-t 180` (`cutoff_sweep`, ours over original travel; historical): restoring to
the record's start cutoff after a `$60` spike takes Nineteen 0.451 → 0.639 and
Pandora 0.503 → 0.734 (I_Ball 1.071 → 1.064) and costs the sweep's range
(65024 → 24576: it no longer wraps); not restoring takes them to 0.334 / 0.372.
Neither is shipped.

**Measured: `band` falls on all five, and the emission is not why.** `passband_agree`
(`-t 180` under presets, off → on): I_Ball 0.818 → 0.734, Nineteen 0.830 → 0.712,
Pandora 0.877 → 0.754, Thundercats 0.867 → 0.858, Trans-Atlantic 0.848 → 0.806.
Our BP frames are our noise frames one for one (the offset histograms of BP and
noise onset against the original's are identical on every file), and within its
note the blip sits where the original's does: BP minus the voice's last attack is
`{1: 226, 7: 226}` on both sides on Trans-Atlantic and bin for bin equal on
Pandora. What the lag-aligned union charges is the drum's note onsets, which sit
on the original's frame in only 16-27% of hits on Nineteen, I_Ball and
Trans-Atlantic and 2% on Pandora (3-4 frames early on voice 3; `-t 60`, after
the global startup lag). A column that
reads the blip relative to its note would score it; this one cannot.
**`bnote` is that column** (`fidelity.passband_note_relative`, no lag): off → on,
I_Ball 0.000 → 0.950, Nineteen 0.000 → 0.965, Pandora 0.000 → 0.972,
Trans-Atlantic 0.000 → 0.999, Thundercats 0.000 → 0.024 (`-t 180` under presets;
historical). `presets.fidelity_better` reads it as an acceptance-only term, and
`tune_by_fidelity` asks about the flag once, of the walk's winner, where
`sfx_drum` won and the flag moves bytes (`tests/test_bnote_criterion.py`). A
one-song search selected it on all five and on none of Monty_on_the_Run, the
control with no band-pass frames; melody and sequence move by under 0.005 on
any of the five, and `aud` moves by under 0.01 (up, on I_Ball and
Nineteen; `-t 180 --sound`).
**A known residual:** the loop runs until the next filtered note loads its
pointer, while a rest silences the drum's wavetable first, so a few BP frames
land on rests (Nineteen `-t 40`: 2 of 235).

`tests/test_sfx_drum_bandpass.py`.

**The shadow-form drum (IK_plus; `tests/test_sfx_drum_bandpass_shadow.py`).**
IK+'s fire block aims its two noise stores at a RAM image of the SID but writes
`$60 -> $D416` / `$2F -> $D418` to the chip ten bytes behind the pair, as every
direct-form file does; `find_sfx_drum_bandpass` read only the direct form, so the
option was inert there (its docstring said the tail was not behind the pair; it
is). It now falls back to `SFX_DRUM_SHADOW_SHAPE`. Its notes hold one hit each
(1077 of 1231 hits are the only hit of their note, `-t 180`) and the player
restarts the note's filter accumulator, so the first hit is written out with the
drum's own `$60` spike and the absolute restore (`$28`), which the direct-form
files' long notes cannot have (`find_sfx_drum_shadow_spike`). Measured on IK_plus
at `-t 180 --sound`, presets + `--sfx-drum-bandpass` (historical, v0.5.674):
`band` .835 -> 1.000, `bnote` 0.000 -> .999, `cfrm` .768 -> .890, `cut` .581 ->
.902, `aud` .9073 -> .9260, `loud_ratio` .814 -> .956, no printed column
falling. Without the spike row the same option read `cfrm` .446. Not adopted:
the presets entry is a separate step; forced on, IK_plus is the only corpus file
this change moves.

**The hit on a rest (v0.5.624, `goatwriter/sfx_rest_click.py`).** The sfx
block writes its hit unmasked, so one frame into a rest of the drum record the
original raises the gate under ADSR `$0000`: a ~8 ms noise click siddump names
C#6. Ours spells that rest as a KEYOFF, whose gate mask swallows the hit. Under
`sfx_drum` with `--format gts5`, a player whose rest silence is the test-bit
kind, and `rest_envelope_silence`, the rest is spelt instead as the previous
note on a clicking clone of the drum record. Only Thundercats qualifies:
melody 82% -> 100%, no agreement column falls, 1 of 89 files moved (`-t 180`
under presets, v0.5.623 baseline; historical). Turning on
`rest_envelope_silence` to reach Bangkok_Knights, I_Ball and Nineteen was
refused: adsr, gate and `aud` fall. `tests/test_sfx_rest_click.py`.

Since v0.5.641 two guards are relaxed. A rest at pattern row 0 with no
earlier note in its pattern is spelt as the note the voice last sounded
before entering it (`entry_notes`, transposes honoured), when every entry
agrees on one note; other rows still refuse. And a drum record may carry up
to `STRAY_ROWS_MAX` (2) rows, at most 1/`STRAY_SHARE` (1/20) of its plays,
on another voice (`_sfx_voice_record`); the rewrite then touches only
patterns every orderlist plays on the sfx voice (`sfx_only_patterns`). No
shipped conversion moves. **The refusal above does not hold for Nineteen at
bf244a1**: with `rest_envelope_silence` forced on, adsr rises .838 -> .938,
gate and `aud` are flat at print, and melody reaches .9996 (was .9914 under
the old guards); the printed costs are bend .80 -> .75, travel .75 -> .73,
hold 23% -> 21%, holdnf 85% -> 79%. I_Ball and Bangkok_Knights do not move
with the relaxation: their row-0 rests sit in patterns shared with another
voice or entered from two different notes. **Adopted on Nineteen** (user
decision 2026-11-01): melody .988 -> .9996, adsr .838 -> .938, with the bend,
travel, hold and holdnf costs above and `loud` .9379 -> .9374 unprinted;
the corpus byte-hash moves only Nineteen.

## `--two-stage` (the attack waveform, and the drums that were missing)

In **44 corpus files** the instrument effect byte's bit `$04` is not an arpeggio
but a *second waveform*: an attack waveform held for a per-instrument number of
frames, then the record's own `+2` (IK+ `$E38B`). `detect._find_two_stage` has
read it since v0.5.66 and the writer ignored it, so all 34 played the second
stage from frame one — and a record whose `+2` is `$00` was **silent
altogether**, the attack being the only waveform it ever has.

**Nine of those 44 arrived in v0.5.236, from one line.**
`detect._effect_byte_address` probed `instr_stride == 8`, which switched off
every routine that reads `+7` for the nine corpus files whose records are 16
bytes — the two-stage attack among them. The probe computes record 0's `+7` and
searches for the player's own `LDA base,Y`, so it never needed the stride: the
guard excluded a dialect rather than an error. Rikky's block is
`TWO_STAGE_SHAPE` byte for byte; what differs is that its two bytes live at
record `+9` and `+11` instead of in a table after the records. Forced on, ours
against the original's noise frames: After 8 **218**/210, Mr Meaner **307**/309,
Rikky **270**/264, One on One **765**/744, Off the Cuff **1331**/1358 — five
files within 3% from a standing start of zero, with `onset` reaching 100% on
seven of the nine and `melody` unmoved.

A listener found it: Trans-Atlantic's drums are gone, and the trace agrees —
**0 frames of noise against the original's 1089**. Its GT 2 is `$81` noise for
four frames before its pulse, 226 notes of drum played as a pulse; its GT 4 is
one of the silent ones, 70 notes of nothing.

```sh
python -m h2g song.sid --two-stage --format gts5
```

**Off by default, and that is a measurement not a hedge.** Encoding it was tried
before and cost 82 points of `wave` agreement across 18 files. The obvious
suspect was the startup misalignment fixed in v0.5.175 — a 1–4 frame transient
is exactly what a 3–8 frame offset destroys — so it was re-measured under the
aligned harness and came back the same: −0.6pp mean, Tarzan −14.

What that measurement does not capture is what the cost buys. `wave` is an
agreement percentage, and restoring the transient moves it the wrong way *even
when the transient is right*: Trans-Atlantic gains its 250 missing noise onsets
at exactly the original's per-instrument counts and `wave` falls 71% → 65%.
"We sound no noise at all where the original sounds 1089 frames" is not
something an agreement percentage can say, because there is nothing on our side
to disagree with.

So `presets.py --fidelity` selects it per song on that one-sided criterion —
the original sounds noise and we sound none — and four files take it: **ACE II,
Pandora, Thundercats and Trans-Atlantic**. The search still refuses
any candidate that loses notes.

### With `--pitch-seq`: a record setting both bits gets both

Bit `$04` and bit `$10` (the arpeggio, `--pitch-seq`) are **sequential,
independent tests on the same effect byte** — `$04` at `$0B9C` writes the
voice's waveform cell and falls straight through to `$10` at `$0BB8`, which
writes its frequency. So a record setting `$14` plays its attack waveform *and*
has its pitch stepped through the arpeggio on the same frames, and with both
options on the converter emits one block carrying both: the attack's frames,
then the sustain stage, then a jump back to the sustain stage looping the cycle
for as long as the note is held.

Since v0.5.492 the emitter also honours a **frames-per-step divider** where
the player has one: Food Feud steps its phase once every four frames through
a `DEC/BPL/LDA/STA` cell in front of the phase reload, and the detector reads
that reload constant into `frames_per_step` (1 on every other corpus file) so
each step holds that many frames longer. With `--pitch-seq` forced on Food
Feud its voice-2 tie count moved 7837 -> 3907 against the original's 5139
(v0.5.492), and since v0.5.495 the divided phase is also read from the
player's clock and carried per instrument (`pitch_seq_phases`), which takes it
3907 -> 5239 against the same 5139; nothing else in the corpus carries a
divider. Food Feud's preset does not carry `--pitch-seq`, so neither figure
reaches its shipped bytes.

Only Trans-Atlantic ships both options, and only its record 3 (`0AF8`) is
reached: **0 pitch reversals in a 60 s trace before, 392 after, against the
original's 411**, on unchanged note counts, moving `vib` 0.72x → 0.87x with
every other column of its row identical. Both bits are checked **per record**,
never per file. Requires `--format gts5`; a record whose block will not fit its
wavetable budget falls back to the plain two-stage shape.

**A first stage longer than one delay entry is chained since v0.5.668.** A
wavetable delay entry lasts at most 16 calls, and `_two_stage_entries` wrote
one, so above `-S1` a long attack stage was cut short: Go_Go_Dash's record 13
held `$41` for 17 calls (4 frames) at `-S4` where the player's counter runs 15
frames. `attack._stage_delay_chain` now lays as many delay entries as the
stage needs (switch `attack.TWO_STAGE_CHAIN`, at most `TWO_STAGE_CHAIN_MAX`
entries), and `wavetable.chain_is_safe` lays the table out both ways and keeps
the chain only where no record's program comes out shorter (W_A_R and
W_A_R_Preview, at 250 of 255 rows, keep the single delay). Measured at
v0.5.667, `-t 180 --presets --sound`: `sync` Go_Go_Dash 1.372 -> .993,
Knucklebusters_3 .673 -> .982, Food_Feud 1.329 -> 1.021, Sanxion 1.211 ->
1.014, ACE_II .896 -> 1.000; `depth` fell on Go_Go_Dash .935 -> .904,
Flash_Gordon .762 -> .753 and Rock_Tells_the_Tale .606 -> .595 (accepted by
the user, 2026-11-13). The original's single-frame `$43` flashes inside the
stage are tie ticks with the counter frozen and cannot be spelled in a
wavetable program. `tests/test_two_stage_chain.py` pins it.

See H2G-CONVERSION-METHOD.md § 7.vvv — including why the block must open on a
zero step, which cost Thundercats 11.6 points of `melody` before it did.

### The note's first frame belongs to the record

**The player writes the record's own `+2` waveform on a note's first frame and
reaches the effect block only from the second.** `--sfx-drum`'s emitter learned
that in v0.5.172; `--two-stage` and `--wave-program` did not, and both put their
mechanism's first entry at wavetable entry 0, so everything they emitted ran one
frame early and the opening frame was lost.

Measured as the modal waveform class over frames 0..7 from each note onset, per
instrument, at **identical note counts on both sides**:

```
Trans-Atlantic GT 5 (+7 $24, the two-stage attack), 24 onsets a side
  ORIGINAL  pulse noise pulse pulse pulse pulse pulse pulse
  OURS      noise pulse pulse pulse pulse pulse pulse pulse
Thundercats GT 4/5/6/10 (+7 $34), 148 onsets each — the same shape
```

Prepending that byte with the gate on makes all of them frame-exact. A record
whose `+2` is `$00` is the exception and takes no such entry: it has no waveform
and no gate on its first frame, so the trace's onset *is* its second frame and
the block is already aligned (`$00`–`$0F` are delays in a wavetable, so there is
nothing faithful to put there in any case). One frame is `multiplier` calls, so
a multispeed file's lead covers that many.

Over the 8 corpus files shipping either option — the only files whose bytes
move — onset-frame agreement goes **66.3% → 71.7%**, none regressing;
Trans-Atlantic's `melody` 85% → 95% and `seq` 86% → 94%; `wave` moves on 7 files
for a mean **+2.1 pp** (Tarzan 64% → 77%, Thanatos 94% → 100%, ACE_II −2 and
Saboteur_II −3). The one number that moves away from the original is
Trans-Atlantic's noise-frame count, for the reason given under `--wave-program`
above. See H2G-CONVERSION-METHOD.md § 7.www.

## `--voice-two-stage` (the same attack, with per-voice parameters)

**One corpus file**, and the first mechanism here whose parameters are indexed
by *voice* rather than by instrument. Ninja's bit `$02` is a two-stage attack
like `--two-stage`'s bit `$04`, but its waveform and duration come from two
static three-byte tables the player indexes by whichever voice it is servicing
(`$CC63` = `11 81 15`, `$CC66` = `04 06 04`, neither ever written).

```sh
python -m h2g song.sid --effects --voice-two-stage
```

A Goattracker wavetable belongs to an instrument, so emitting this needs a map
from instrument to voice, which `tracks.instrument_voices` builds from the
finished orderlists and patterns. An instrument two voices share takes its
busier one — refusing those outright was tried first and is 20 points of `onset`
worse, and the wrong half of the guess here is wrong about a ring-mod bit and
right about the waveform.

Two corrections turn the player's threshold into a number of our play calls,
and neither is the threshold itself: `- 1`, because the note's first call jumps
straight past the effect block, and `× (O + 1) / O`, because the player's outer
gate does nothing at all on one call in four while ours has no such gate. Both
were settled by tracing patched copies of the file rather than by reading the
6502 twice — see H2G-CONVERSION-METHOD.md § 7.aaaaa.

Measured at `-t 60`: `onset` **40% → 80%**, `slides` 986 → 1026 of the original's
1338, `bend` 0.71x → 0.75x, `vib` 0.58x → 0.79x, `wave` 59% → 58%, and `melody`,
`seq`, `pitch`, `retrig`, `noise`, `adsr`, `nrun`, `hold`, `tail`, `pul`, `filt`
and `cut` unmoved. **On by default** (`presets.FIXED`), unlike `--two-stage`:
with it off no corpus file's bytes move and with it forced on every file exactly
`Ninja.sid` does, so a search would spend 82 songs proving it changes nothing.
(This used to say a sixth `--fidelity` toggle "would double a four-hour search".
That cost was never timed and is **8 minutes**, measured twice at v0.5.300, so
it never was the reason — the one-file scope is.)

### The same player's bit `$01`: `wave_alternate` with a per-voice table

25 bytes above that block, Ninja reads bit `$01` the way twenty-one other files
read bit `$02` — the voice's waveform alternates every call between the record's
own `+2` and a second table — except that the table is indexed by **voice**
(`$CC60` = `81 81 81`, noise with the gate on) rather than by instrument. Three
of its records set the bit and the conversion emitted no noise for any of them:
`FIDELITY.md` read `noise 0/219` for the file.

It rides `--effects` rather than taking a flag of its own, exactly as the
per-instrument spelling does, and it is gated on the drum block being absent —
bit `$01` is the percussive drum in Warhawk's dialect, which is the established
reading of that bit and wins.

**The branch runs the opposite way round from W_A_R's**, so the note's second
call sounds the alternate here where it sounds the record's own there; that is
`_wave_alternate_entries(alt_first=True)`, read off the branch and confirmed on
the trace (onset frame `41`, next frame `81`). Measured at `-t 60`: `noise` 0 →
387 of the original's 219 and `nrun` "nothing to compare" → **100%**, with
`melody`, `seq`, `retrig`, `onset`, `adsr`, `hold`, `tail` and the rest unmoved
and `wave` 58% → 57%. The overshoot was the file's own tempo defect — an
unread speed gate that played it 1.33× too fast — plus 30 frames on a voice the
original does not reach inside the window. Reading the gate (§ 7.eeeee) took
the same emission to **205 frames against 219**, without touching the emitter.
See H2G-CONVERSION-METHOD.md §§ 7.ccccc and 7.eeeee.

## `--rest-keyoff` (the rest that silences)

A status byte with bit 6 set is a **rest**, in all 61 corpus files whose
player tests that bit with `BIT`/`BVS`, and this writer emitted a *hold* row
for every one of them — sustaining a note the original had let go.

21 of the 61 silence the voice in the branch itself: the testbit written into
the stored waveform (IK+ `$E138`) or the envelope pair zeroed (Ricochet
`$914A`). The other 40 reach the same released state by the ordinary
end-of-note path a frame earlier. v0.5.269 gated the fix on the first group
and v0.5.273 dropped that gate, because the difference is where the player
writes and not whether the voice is released: measured on `gate` across the
40, keying off for them too is **26 up, 0 down, 14 unchanged** with `melody`
and `retrig` unmoved on every one.

```sh
python -m h2g song.sid --effects --rest-keyoff
```

What that cost is visible in IK+'s `$08D8`: it sounds its wave program for 6
or 12 frames of an 18- or 24-frame slot and rests for the remainder, and the
conversion played straight through. The rest is an event of its own — the
program length plus the silence after it adds up exactly to the next onset,
and the split varies between notes of the same instrument, which is why it
could never have been a property of the instrument.

It reaches every file with the shape, and no other. It was off by default
for one release, for an unusual reason: **no column of the report could see
it.** A Goattracker KEYOFF clears the gate bit and nothing else; `wave`
ignores that bit by construction, `hold` counts frames with a waveform
*selected*, and `adsr` reads registers this does not write. The answer was to
build the missing column — `gate`, v0.5.270 — and on it the option moves
**12 files, all 12 upward**: BMX Kidz 4% → 85%, Auf Wiedersehen Monty
18% → 45%, Shockway Rider 52% → 75%, IK+ 42% → 48%. Nothing moves down. On by
default now. See H2G-CONVERSION-METHOD.md § 7.fffff.

## `--no-test-restart` (the silent frame on every note)

Every instrument this tool has ever written carries `$09` in record byte +8, the
waveform Goattracker writes on a note's first frame — testbit plus gate. The
testbit holds the oscillator's phase accumulator and the noise LFSR at zero, so
**that frame makes no sound**, and there is one on every note. Hubbard's players
spend 4273 such frames across 12 of the 83 corpus files; conversions spend
**9179 across 79**, so most of ours are invented.

The flag writes the record's own waveform with the gate on instead, which is
what the player's first frame actually holds — Commando's noise record traces
`81 80 80 80 80`. Anything below `$FE` is assigned to the waveform and forces
the gate on (`gplay.c:355-363`), so one byte buys both a real attack and no
silent frame.

**And it then owns the note's first frame, so the effect emitters must not.**
The packed player does not execute the wavetable on a note's first call — it
jumps straight to the register writes after the init (`player.s:908-911`),
unlike the editor, which falls through to `WAVEEXEC` on the same call. So
`firstwave` is what reaches `$D404` on frame 0 and wavetable entry 0 lands on
frame 1. With the default `$09` that is invisible and the frame-0 lead every
effect block emits is correct; with this flag the lead repeats what `firstwave`
already wrote and pushes the whole effect a frame late. Since v0.5.229
`_first_frame_entry` is gated on it. See H2G-CONVERSION-METHOD.md § 7.ffff.

**It is off by default, and not in `presets.json`'s `always` block, because the
measurement went the other way.** Over the 82 files both settings convert:

| | off | on |
|---|---:|---:|
| mean `melody` | 79.6% | **63.9%** |
| mean `wave` | 69.8% | 73.9% |
| testbit frames | 9179 | 55 |

The frame is what makes a re-struck note retrigger — the same thing
`--no-hard-restart`'s note says about hard restart. Zoids loses 89 points of
melody and Thrust 87. Three files gain 16–17 (`Last_V8` in both rips and
`Trans-Atlantic_Balloon_Challenge`), which is why this is an option rather than
a comment.

One reading was tried and rejected on the way, and it is worth recording because
the number was seductive: a firstwave of `$FF` sets the gate and leaves the
waveform alone, and scored `wave` **99.5%** on Commando — while losing 79 notes.
A per-frame agreement *rewards* losing notes, because fewer attacks mean fewer
transitions to disagree about. `tests/test_first_wave.py` pins that so the
number cannot be rediscovered as a success.

## `--aligned-firstwave` (the init call's gate on the pitch's frame)

Goattracker's note-init call writes only `$D404` (`player.s` `mt_newnoteinit`);
the note's frequency arrives on the NEXT call. `--no-test-restart` spends that
call on the record's waveform with the gate ON, so every gate rises a call
before its pitch -- and every fall too, because the gatetimer counts from that
call. Once `fidelity.startup_lag` stopped counting the stale-pitch frame as the
attack (6e467ff) this showed as a whole envelope one frame ahead of the pitch:
Chicken_Song and Hollywood_or_Bust at 30 s, lag 8, every rise and fall at -1
on all three voices (`edges.py`: Chicken `{-1: 34/98/161}` rises).

The option writes, on every instrument, the record's own waveform with the gate
CLEAR (`gate_off_firstwave`), keeps the wavetable's lead entry so gate and pitch
land together on call 1, and takes one call off each such record's gatetimer, so
the gate stays off for the span it was off for (the init call is now one of its
calls). **Both halves are needed**: the firstwave alone (`--gate-off-firstwave`
on every instrument, `--no-test-restart` off) puts every rise on the pitch and
leaves every fall at -1 (Chicken_Song gate .331 -> .662); with the shorter
gatetimer it is exact (rise `{0}` and fall `{0}` on all voices of both files,
gate .331 -> .991 and .329 -> .975). It overrides `--no-test-restart`.

Off by default and **per song** (`presets.EXCLUDED_FROM_ALWAYS`, not in the
search): it moves the columns both ways. HISTORICAL, 0421071, `-t 180`, under
presets with the option added to each `no_test_restart` song's entry:

| file | gate | wave | melody |
|---|---|---|---|
| Chicken_Song | .331 -> .991 | .873 -> .873 | .652 -> .688 |
| Hollywood_or_Bust | .329 -> .975 | .833 -> .833 | .657 -> **.552** |
| Tarzan | .585 -> .585 | .691 -> .976 | .993 -> .9995 |
| Sigma_Seven | .300 -> .542 | .886 -> .916 | .989 -> 1.0 |
| Radio_ACE | .581 -> .610 | .767 -> .890 | .942 -> .958 |
| Pacific_Coast | .436 -> .436 | .532 -> .670 | .937 -> .941 |
| Ninja | .748 -> .748 | .879 -> .944 | .998 -> .9996 |
| Powerplay | .463 -> **.421** | .953 -> .952 | .979 -> .9995 |
| Pygmies_Revenge | .567 -> **.403** | .733 -> .733 | .974 -> .974 |
| Wiz | .226 -> **.180** | .786 -> .784 | .948 -> .972 |

The three that lose `gate` did not have a uniform one-frame-early envelope at
the pitch-aligned lag (30 s, presets: Pygmies at lag 21 rises `{0: 109}`, falls
`{1: 69}`; Powerplay at lag 6 rises `{-1: 15, 0: 11, 1: 6}` on voice 0; Wiz at
lag 6 rises `{-2: 35, -1: 32, -3: 30}`), so a uniform shift moves them off the
original; Hollywood loses melody (3254 attacks both ways). Adopt per file from a
trace (`edges.py`-style rise and fall census at the file's lag), not from this
table.

**Re-measured at 65c516a (v0.5.622) and adopted at v0.5.623** on Pacific_Coast,
Powerplay_Hockey_USA_vs_USSR, Pygmies_Revenge, Radio_ACE, Sigma_Seven and Wiz,
beside Chicken_Song and Ninja. The measurement was `-t 180`, presets, `--sound`.
- melody rose on all seven `no_test_restart` songs, and so did `aud` and `loud`.
- The heard-instrument census (`heard.py`) rose on all seven.
- `gate` still fell on Wiz (23 -> 18%) and Powerplay (46 -> 42%).
- Hollywood's melody loss above no longer reproduces: it reads 77 -> 83%.
  Hollywood is left out because its pending fix carries this option with
  `wave_alternate`.

Evidence is in `presets.py` beside the option.

**Hollywood_or_Bust's melody loss is gone and it is adopted there** (with
`--wave-alternate`; figures in that section). Retaken at ef431be, -t 180
under presets, the option alone moves melody .774 -> .828 and gate .329 ->
.975: under `--no-test-restart` the init call sounds the previous note's last
frequency on the frame its gate rises, and siddump names the attack by it, so
every note that ends off its own name -- voice 2's `$82` chord, voice 0's
vibrato -- named the next attack wrong (voice 2 .338 -> 1.000; the frequency
registers are identical frame for frame on voices 0 and 2 between the arms).
What it cost was voice 1 (.999 -> .750): record 9's mask-$01 arpeggio started
on the note where the player starts on the lowered note, hidden until the
attack was read on its own pitch -- fixed by `derived_arp_parities`. The
option makes `--lfo-wave` inert (its programs are laid out under
`--no-test-restart` only).

## `--named-firstwave` (the init call that names its pitch step)

Every instrument's note-init call is spent on the record's waveform with the
test bit set and the gate CLEAR (`goatwriter.instruments.named_testbit_firstwave`:
`(w & $FE) | $08`, or `$09` where the record has no waveform select bit), instead
of `$09`. siddump names nothing below waveform `$10`, so with `$09` the frame the
init call occupies carries no nameable pitch, and an original whose arpeggio or
vibrato step lands on that frame reads as a tie we lack. At `-S2` and above the
init call's frame does carry a pitch step and this makes it nameable; **at `-S1`
it cannot help**: `player.s` `mt_loadregswaveonly` writes no frequency on the
init call, so only the gate rise moves.

It implies a gate-off firstwave on every instrument (with no gatetimer trim);
`--aligned-firstwave` overrides it. Off by default and per song (a `--presets`
entry's `named_firstwave`, listed in `presets.EXCLUDED_FROM_ALWAYS`); with it
off every conversion is byte-identical. HISTORICAL at 4c9dab5, forced at `-t 60`
over the corpus (C:/t/firstwave-frame-carries-arp-step): +2074 same-frame ties
across the 49 multispeed rows with melody and sequence flat; most of the gate
and wave gains come from the implied gate-off firstwave alone, and gate fell on
4 of 89 rows (Samantha_Fox -0.053). No song adopts it yet.

## `--pitch-tie-phase` (the legato tie that lands on the phase it is fetched in)

A legato tie on a bit-$10 record (the 3-step pitch sequence on a global phase
cell) is respelled as a note on a legato clone, and the clone restarts its
record's wavetable, whose one block carries ONE phase. The original's tie
restarts no phase cell, so the octave step falls on the row its global cell
says (one row in three on Star_Paws' 2-frame rows) and the clone put it on every
row. With the option `goatwriter.pitch_seq_tie_plan` reads each tie row's state
from the file's own clock, copies patterns and writes repeated orderlist entries
out so every row is fetched in one state, and points each tagged clone at the
block laid out for that state. Needs the legato clones (the `note_flag` family),
`pitch_seq`, GTS5 and a clock `_pitch_seq_any_clock` reads; inert elsewhere.

Off by default and per song (a `--presets` entry's `pitch_tie_phase`, listed in
`presets.EXCLUDED_FROM_ALWAYS`); with it off every conversion is byte-identical.
HISTORICAL at 4833cff + the change, forced at `-t 180` over the corpus: 2 of 89
files move. Star_Paws GT 15 reversals 952 -> 408 (original 414), the file's
`vib` 1.101 -> 1.002, `tie_agreement` 0.521 -> 0.513, `aud` 0.8974 -> 0.8977,
`travel` 0.969 -> 1.447 (the voice-1 half of the old figure is a measurement
artefact; see docs/H2G-CONVERSION-METHOD.md). Nineteen: `vib` 0.981 -> 0.984,
`travel` 0.756 -> 0.744, `tie_agreement` 0.361 -> 0.355. Alone it is adopted by
no song: the `travel` and `tie_agreement` moves are a listening decision.

**With `--phase-split-over-passes` as well, the two are planned in one build**
(v0.5.754). Either alone leaves the other's fault: the split switches the tie plan
off, the tie plan leaves notes on their record's majority phase. Together every
state gets its clone, each tie points at the block of the state it is fetched in,
and a looping orderlist whose laps fetch on different phases is written out for as
many laps as 254 entries and 208 patterns hold (`arpeggio.pitch_seq_lap_tracks`).
**Star_Paws ships the pair** (`-t 180`, `aud` .9461 -> .9505, `travel` .42 -> .90,
`tiefr` 91 -> 95%, `vib` 1.11 -> 1.01, `cents` 87 -> 97%; its third lap, 371 s on,
does not fit) (`tests/test_pitch_ties_beside_split.py`). Chain_Reaction, Lightforce
and Pandora ship it since v0.5.755 (600 s `cents` 85 -> 94%, 96 -> 99%, 86 -> 88%).
Trans-Atlantic_Balloon_Challenge does not: `aud` does not move.

**`--pitch-seq-laps` (`pitch_seq_laps`) writes the laps out where there is no tie
to phase** (v0.5.768; the pair above moves no byte there). Pygmies_Revenge's loop is
14848 frames, 1 over a multiple of the three-step cell, so its second and third laps
fetched every bit-$10 note one and two steps on while ours replayed the first: at
600 s `cents` 90 -> 95%, `tiefr` 66 -> 69%, `aud` .9507 -> .9545, all of it after the
first five minutes (3-10 min .9506 -> .9558). The vibrato's classes are read lap by lap with it
(`vibrato_phase._note_phases`; `tests/test_pitch_seq_laps.py`).

Beside `regrid_phase_passes` voice 0's loop is written out before the long rows
are placed (v0.5.769): that pass used to copy the finished first lap,
pitch phases and all. A long row the clock wants inside a run of slide cells then
stays in the run, a stray sfx row is counted once a lap, and a sync record's init
frame shows sync only where the note before left it. Nineteen (11333 frames, 2 over
a multiple of three) with `pitch_tie_phase`, at 600 s: `aud` .9406 -> .9431 (0-3
min .9425 -> .9437, 3-10 .9386 -> .9422), `cents` 90 -> 98%, `tiefr` 68 -> 78%,
`bend` .85 -> .88, `hold` 93 -> 100%. Trans-Atlantic_Balloon_Challenge does not ship
it: `aud` .9522 -> .9556 and `cents` 90 -> 96%, but `vib` .99 -> .93, `tie` .98 ->
.95, `gate` 97 -> 96% (`tests/test_pitch_seq_laps_regrid.py`).

## `--rest-wave-silence` (the rest that parks a waveform)

Status bit 6 is a rest. A Goattracker `KEYOFF` clears the *gate* and nothing
else (`sidreg[0x4] = wave & gate`, `gplay.c:951`), so our rests leave the
waveform latched at whatever the wavetable last wrote. **17 corpus players
park the test bit instead** — IK+'s handler at `$E135` loads `#$08` and stores
it into the voice's stored waveform, and `$E44C` then restores
`stored AND mask` = `$08`. `CMD_SETWAVE` is the only row-level way to write a
waveform with no note (`gplay.c:433`).

**Off by default, and this is the fourth attempt at the mechanism.** The three
before it failed for three different reasons, all now known:

| version | attempt | why it failed |
|---|---|---|
| v0.5.282 | append silence to the wave program | mean `wave` −3.0 pp, Nemesis −45; and `$18` is not `$08` |
| v0.5.284 | `CMD_SETWAVE $08` on the rest row | melody **−43 pp** over 8 files |
| v0.5.285 | blamed `CMD_TONEPORTA` after the rest | suppressing it changes **zero bytes**; the mechanism occurs nowhere in the population |

The −43 pp had nothing to do with waveforms. **`apply_tempo` writes
`CMD_SETTEMPO` into the row each subtune enters on, and the command column is
one byte per row** — a rest holding row 0 took the slot, so eight files got no
tempo at all and ran at Goattracker's default. `drift` (added v0.5.288, after
the attempt) reads it plainly: 0.00 → 1400.00 on Shockway Rider. The tempo now
outranks any command a rest puts on row 0 — its waveform, and since v0.5.365
the `CMD_SETSR` of `--rest-envelope-silence` below, which reproduced the whole
failure (ACE II `drift` 0.00 → 1250, mean melody **−47 pp** over 12 of 19
files) the first time it was measured without the entry. The overwritable set
is one named constant now, `patterns.TEMPO_OVERWRITABLE`, so a new row-0
command has one place to declare itself.

Measured with the tempo preserved, at `-t 60` against the shipped presets:

* `melody`, `seq`, `retrig`, `adsr`, `gate`, `drift`, `hold`, `onset`, `tail`
  and `nrun` move on **no file**
* `wave` moves on 12, mean **+0.3 pp** — Auf Wiedersehen Monty 71 → 79%,
  ACE II 87 → 90%, Shockway Rider 82 → 85%, against six files losing a point
  or two
* **IK+, the file the mechanism was decoded from, loses 5 points of `wave`**

So it is safe and it is not an improvement, which is why it ships off. The
option exists because the measurement had never once been valid before it.

**Under a running wavetable the park is a pointer, not a waveform** (measured
at 9a0a452, `-t 180`, presets plus the option; figures historical).
`CMD_SETWAVE $08` survives only where the instrument's table has *stopped*: a
loop, or a program longer than the note, runs WAVEEXEC on the next call and
its waveform entry overwrites the park (`gplay.c:525`), so the voice reads
`$40` across the rest and siddump prints every arpeggio step as a tie where the
original, parked at `$08`, prints none. The rest now points the table at a
two-row program of its own, `E8 80 / FF 00` (`goatwriter/rest_park.py`):
`CMD_SETWAVEPTR` runs it on the same call, it writes `$08` and zeroes the
pointer. It is **shared by every instrument — two wavetable rows, four bytes,
per file**, measured on all 15 corpus files the option moves. Only a rest whose
live instrument has a wavetable program (or is not known) is rewritten. The next
note reloads `ptr[WTBL]` from the instrument (`gplay.c:367`); of 328 rests whose
next event is in the same pattern, none is followed by a `CMD_TONEPORTA` note,
the one row that would keep the parked pointer. A pattern that *opens* on a rest
loses row 0 to the tempo, so its park moves to hold row 1
(`patterns._move_rest_wave_off_row0`), as the `CMD_SETSR` half already did.
Nineteen `our_ties_silent` 1457 → 6 (the original: 148); Shockway Rider
216 → 189, of which 128 are frames the original also ties; `melody`, `seq`,
`retrig` and the attack counts do not move. `tie_ratio_audible` on Nineteen
falls 0.970 → 0.911 because the silent surplus had been masking audible ties
the file is short of on voices 1 and 2 (voice 0 alone: 1.175 → 0.926), and
`wave` on Nineteen voice 2 loses 0.7 pp.

**Since v0.5.561 the park follows the record standing on the voice at each
orderlist position**, not the pattern (`tracks.rest_entry_records`,
`detect.rest_wave_exempt`): in the 16 players carrying IK+'s `$E388` block a
rest under an arpeggio record (whose `$E388` code re-writes the stored
waveform across the rest) is exempt, and a pattern reached under both classes
gets a copy per class. IK_plus at `-t 600`: `wave` 0.4730 -> 0.5471 for this
option alone (0.5488 with neither option), 0.5590 with
`--rest-envelope-silence` too; but `bend_ratio` 0.96 -> 0.84, `aud` -0.5 pp
and `tie_ratio` 0.370 -> 0.285 in every arm, so it is still not adopted
(`tests/test_rest_standing_state.py`; run record
`ik-plus-bit6-rest-standing-state`).

Thundercats ships it since v0.5.702, on the user's decision (2026-12-06): forced at 945e2d3, `ctrl` .868 -> .983, `hold` .909 -> 1.000, `holdn` .955 -> 1.000, `adsr` .979 -> .988, `aud` flat, at the price of `tie_ratio` .986 -> .975, which is why the auto-adopt bar refused it (`tests/test_rest_wave_silence_thundercats.py`).

## `--rest-program-stop` (the rest that stops the wave program)

With `--wave-program`: a bit-6 **rest stops the byte-code wave program**, the
way it does in the player. IK+'s `$09F8` (record 2: `set $81 / slide $11 /
slide $41 / set $80 x8 / hold`) sounds its first six frames and the original's
trace reads `30A8 15A8` and then nothing; ours played every opcode through
the rest (`$09F8` 775 reversals against the original's 310, `$08D8` 800
against 536 -- historical, v0.5.553, `-t 180`).

The stop condition, from the disassembly (IK+):

```
E329  BD 49 E5  LDA $E549,X    ; THIS event's status byte ($81 note, $43 rest)
E32C  29 40     AND #$40       ; bit 6 = a rest
E32E  D0 58     BNE $E388      ; skips the wave-program interpreter
E330  AD 58 E7  LDA effect     ; ...only a note reaches the gate test
E333  29 08     AND #$08       ; the program's gate
```

A rest never reaches the program, and the rest handler (`$E135`) has already
written `$08` into the stored waveform and dropped the gate mask, so nothing
rewrites it before the next note. The gate-off three frames earlier (`$E1C4`,
the note's own length) does not stop it: the trace has the mask at `$FE` and
the program index still advancing for three more frames. `$E388` is the
arpeggio / vibrato / pulse code, which *does* run across a rest -- IK+ voice 0,
an arpeggio instrument, keeps stepping and re-writes its stored waveform every
frame -- and that is why `--rest-wave-silence` (which parks every instrument
that has a wavetable) loses `wave` on IK+ (voice 0 0.80 -> 0.58) where this
option gains it (voice 1 0.40 -> 0.44, voice 0 unmoved; file 0.587 -> 0.609).

The same `29 40 D0` branch precedes the gate test in **20 of the 29**
wave-program players (`detect.wave_program_rest_bypass`; historical, v0.5.553);
the nine without it (After 8, Kings of the Beach, Mr Meaner, Off the Cuff, One
on One, Powerplay, Pygmies, Rikky, Rock Tells the Tale) test the gate first and
are not touched. The option is inert in them, without `--wave-program`, and
where `--rest-wave-silence` is also given (which subsumes it).

It is the `--rest-wave-silence` pass (`goatwriter/rest_park.py`) restricted to
instruments whose record selects the program: `CMD_SETWAVEPTR` to the shared
`E8 80 / FF 00` park program on the rest, which writes `$08` and zeroes the
pointer (gplay.c:436-445, :525-527, :709-712). A rest whose live instrument is
not wholly a program instrument gets no command, and `--rest-envelope-silence`
beside it keeps the SETSR / SETAD rows it would have without this option.

**Off by default, and the corpus A/B is mixed** (shipped presets with the
option forced on in `always`, `-t 180`, v0.5.553; 12 of 89 files move, 77 do
not). `wave` up on IK+ +2.2 pp, Pandora +1.3, Trans-Atlantic +1.1, Nemesis
+0.3; down 0.04-0.14 pp on Monty, Bangkok Knights and I, Ball. Per-instrument
reversals (sum of |ours - original|): IK+ 4428 -> 3869, but Bangkok 2296 ->
2442, I, Ball 328 -> 372, Trans-Atlantic 271 -> 299. Where a program ends on
the very frame the rest lands (Bangkok `$0AA9`: 12 frames, rest on the 13th)
our rest executes one frame early and the last opcode is clipped. So it is a
per-song question for the preset search, not an `always` entry; IK+ is the file
it was decoded from.

```sh
python -m h2g song.sid --wave-program --rest-keyoff --rest-program-stop
```

## `--rest-envelope-silence` (the rest that zeroes the envelope)

The *other* thing that bit-6 branch does, and the half the `testbit` /
`envelope` names above do not describe: **all 21 of those players zero the
voice's envelope pair there**, not four of them. ACE II `$E157`, the whole
routine —

```
E157  DE 53 E9  DEC $E953,X      ; the gate mask, $FF -> $FE
E15A  AC 4F E5  LDY $E54F        ; the voice's $D400 offset
E15D  A9 00     LDA #$00
E15F  99 06 D4  STA $D406,Y      ; SR := 0 -- sustain and RELEASE
E162  99 05 D4  STA $D405,Y      ; AD := 0
E165  A9 08     LDA #$08
E167  4C BD E1  JMP $E1BD        ; -> STA storedwave,X
```

Ricochet `$914A` is byte-for-byte the same through the second store and jumps
with the `$00` still in A; IK+ `$E135` is the same again written to its
*shadow* SID (`$E5E3` is its `$D400`, so the pair is `$E5E9`/`$E5E8`). So the
signature is the shape — `LDA #$00` and two indexed stores at consecutive
**descending** addresses, SR before AD — which matches 21 of the 61 bit-6 files
and exactly the 21 that silence, with no miss and no false positive.

A `KEYOFF` only clears the gate, so without this the record's release nibble
plays out across a gap the original silences. On ACE II the two lead
instruments carry release **9** (~750 ms) and ring through **575 of voice 1's
2996 frames**, where the original's ADSR reads `$0000` — 31 % of the trace, and
the whole of that voice's shortfall while its notes measure `melody` 99.4 %
with every attack inside one frame.

**This is not `--cut-release`.** That zeroes the release nibble in the
*instrument*, which is right only for the 33 players that cut at **every** note
end (`detect.ENVELOPE_CUT_SHAPES`). These 21 cut at the rest alone — ACE II's
ordinary note end merely clears the gate (`$E1E6 LDA #$FE` into the mask
`AND`ed at `$E464`) and its release does sound. The two populations are
**disjoint**: `envelope_cut` is false on all 21.

The `CMD_SETSR $00` goes on the rest row and the `CMD_SETAD $00` on its first
hold row, because a row has one command column. The delay is inaudible —
`$D405` shapes only a rising envelope, the gate is off for the whole rest, and
the next note reloads both from the instrument (`gplay.c:397`,
`player.s:882-892`) — but it is what lets a trace see the change at all, since
`adsr` compares the whole 16-bit pair. A one-frame rest (`wait` 0) has no hold
row and keeps the audible half only.

**Off by default, because the corpus A/B splits.** Over the 19 files it reaches
(the other two are `digi`-dialect and have no classic bit-6 branch), at `-t 60`
against the shipped presets:

* `melody`, `seq`, `retrig`, `wave`, `gate`, `noise`, `hold`, `onset`, `tail`,
  `nrun`, `drift` move on **no file**
* `adsr` moves on 16: **9 up, 7 down**, mean **+2.5 pp**
* counted on the frames rather than the column, **9229 moved to the original's
  value and 3428 away**

It is unambiguous where our rest rows line up with the original's — ACE II 208
frames toward and **0** away (`adsr` 93 → 96 %), Thundercats 218/0, Shockway
Rider 986/15, BMX Kidz 3819/279 (`adsr` 24 → 51 %) — and loses where they do
not. Arcade Classics and Trans-Atlantic flip sign between the trace's two
halves, which is drift; Bangkok Knights, Skate or Die, I Ball and Ricochet lose
in both halves for a reason not yet identified.

**And `presets.py --fidelity` cannot select it.** `fidelity_better` scores
melody, sequence, attacks, noise, oscillation, noise pitch, onset and hold;
this change moves none of them, and `adsr` is not a term. So it is a
command-line option waiting on a criterion that can see it, not a per-song
search candidate — stated here rather than left as a per-song hope.

## `--rest-park-twin` (the rest that keeps a pitch loop stepping)

`--rest-wave-silence` points a rest on a running wavetable at a two-row stop
program, which writes `$08` and zeroes the table pointer. The original does not
stop a record's pitch LOOP at a rest: I_Ball's instrument 3 (note column base,
base, +24 semitones, period 3) keeps stepping with the voice at wave `$08`, ADSR
`$0000`, so its frequency register keeps reversing across the rest. The stop
program freezes the register where the park lands, and `vib` (`reversal_ratio`)
reads 1.0056 -> .9438 under the two rest options.

With `--rest-park-twin` a rest on ONE instrument whose program loops points at a
silent copy of the loop body (waveform `$E8`, delays and notes kept, closed by
its own `FF`), after one `CMD_SETSR $00` row under `--rest-envelope-silence`
(`goatwriter.rest_park.twin_loops`). A loop with a command row or one that
opens on a delay keeps the stop program (Shockway_Rider's delay-opened twin
stepped a note pitch onto its hard-restart frame: runs.jsonl
`rest-park-silent-stepping-twin-i-ball`, `shockway-rest-twin-delay-opened`).
Needs `--rest-wave-silence`; inert without it. Per song, off by default.

Measured on I_Ball at v0.5.685 (`-t 180 --presets --sound`; historical), the
presets plus `rest_wave_silence` + `rest_envelope_silence`, stop program against
twin: vib .9438 -> .9943 (the base is 1.0056), `loud_ratio` .9184 -> .9195;
every other column equal. Against the shipped I_Ball (no rest options) the twin
arm reads ctrl 70 -> 92%, hold 67 -> 83%, holdnf 75 -> 92%, wave 95 -> 96%,
adsr 93 -> 98%, tiefr 89 -> 91%, travel 1.08x -> 1.05x; `tie` falls .96x -> .93x
(the count ratio: 393 ours-only ties on rest frames the original does not tie
are gone, 35 same-frame ties are lost, `tie_agreement` rises .888 -> .911) and
`loud_ratio` .930 -> .920 (unprinted). `tests/test_rest_park_twin.py`.

## One subtune's tempo reaching another's clock (fixed v0.5.330)

`CMD_SETTEMPO` under `$80` sets **all three channels** (`gplay.c:494`), patterns
are global, and orderlists are per subtune. So a tempo written for subtune *j*
is executed by any subtune that plays the same pattern — on any voice, and
whether at its entry row or partway through. `apply_tempo`'s docstring said a
shared pattern "simply re-applies the same tempo, which is harmless"; that holds
only while every subtune wants the same value.

`Human_Race` is the file that found it. Subtune 2 enters voice 0 on pattern 0
and is written **3**; subtune 0 enters voice 0 on pattern 1 and is written
**4** — but subtune 0 also enters *voice 2* on pattern 0, so both writes land on
row 0 of the same call and the higher voice index wins. Subtune 0 played its
whole tune 25% fast, which is visible without any scoring: its note gaps were
**24 frames against the original's 32**, on an otherwise identical note
sequence.

`patterns.apply_tempos` takes every subtune's value at once and writes each one
only where no other subtune with a different value can reach it, cloning the
entry pattern and repointing that subtune's **entry reference alone** where it
must (the rest of its orderlist keeps playing the shared original, which is the
genuinely harmless re-application). At `MAX_PATTERNS` the write is dropped
rather than made wrong. Where every subtune agrees, nothing is cloned — which
is what leaves the byte-exact fixture and 71 of the 83 corpus files untouched.

Seven files carried the conflict across eleven subtunes; twelve conversions
change bytes. Measured at `-t 60` with `--baseline`, **4 files move a printed
number**:

| file | melody | retrig | drift | also |
|---|---|---|---|---|
| Rasputin | 75% → **100%** | 1.66 → **0.99** | −355.8 → **−4.3** | pitch 78 → 100%, gate 39 → 59% |
| Knucklebusters | 50% → **81%** | 0.39 → 0.69 | — | pitch 45 → **91%**, seq 51 → 80% |
| Spellbound | 79% → **93%** | 1.50 → 1.13 | −298 → −91 | |
| Human_Race | 65% → 56% | 2.28 → 5.59 | −250 → **0.00** | wave 63 → **92%**, noise 250 → **0** |

Human_Race is the one row that falls, and it falls for a reason worth stating:
with the clock corrected its **voice 0 is exact** — 40 attacks against 40, the
same gap histogram `[(32, 32), (256, 7)]`, every note the same pitch — while
voice 1 turns out to re-strike on nearly every row (452 attacks against 48, 404
gaps of one row). That runaway is a second defect the wrong tempo was masking,
not something this change introduced: the subtune's pattern data is
byte-identical either side of it. `melody` is a difflib ratio and cannot prefer
a right clock with a broken voice over a wrong clock with the same broken voice.

Corpus effect: mean `seq` 92 → **93%**, `pitch` 94 → **95%**, `wave` 82 →
**83%**, `gate` 52 → **53%**, *plays the same music* 58 → **59** files, and the
corpus's worst drift (Rasputin, −355.8) is gone.

**This also answers an open question about the widened-tempo refusal.**
Knucklebusters' 50 → 81 pp melody gain was measured twice as a lever of
"widening `apply_tempo` to any free row" and was refused at v0.5.320 and again
at v0.5.323 for having *no identified mechanism*. It has one, and it is not the
widened write: the file's subtune 0 reads `[6, 3, 3]` across its three entry
patterns and executed **3**. Re-running that A/B on top of this fix is owed.

## `--wide-hard-restart` (two thirds of the row, not half)

Goattracker holds the gate off for `gatetimer & $3f` calls before a note, and
this writer bounds that at **half the shortest row the file writes**. The bound
exists because `gplay.c:334` stops the song outright when the gatetimer exceeds
the channel's tick, and the failure is total rather than graceful: swept past
it, Commando reports 3 attacks against 716. Half the row is a claim about the
music on top of that — a note spending more of its slot released than sounding
is not the note.

v0.5.276 swept the bound over the corpus:

| bound | mean melody | mean gate | |
|---|---:|---:|---|
| `row // 3` | 0.901 | 0.448 | costs 1.7pp of gate for nothing |
| `row // 2` | 0.901 | 0.465 | the default |
| `2 * row // 3` | 0.897 | 0.481 | Saboteur II melody 98% → 67% |
| `row - 1` | 0.896 | 0.498 | Saboteur II melody 98% → 62% |

`gate` rises monotonically with the bound and melody falls off a cliff at one
file, so **`row // 2` is not a corpus optimum — it is the last value before
Saboteur II breaks.** A ceiling set by a single file is the definition of a
per-song question, and this option is that question: it raises the bound to
`2 * row // 3`.

It was **not offered for 26 versions**, on the stated ground that a sixth
`--fidelity` toggle "would double a four-hour search". That cost had never been
timed and is **8 minutes** (v0.5.301, timed twice), so the refusal rested on
nothing; the option costs 15 minutes of search rather than eight.

**Searched per song, off by default.** Forced off it changes no corpus byte;
forced on it reaches 19 files. The `--fidelity` search takes it for **9** of
them, and **Saboteur II is not one** — `keeps_notes` refuses a candidate that
strikes fewer notes, which is exactly the shape of that file's collapse. That
was the prediction the option was built on and it held on the first run.

What moved, at `-t 60` against the shipped presets, with **no column falling on
any file in the corpus**:

| file | `gate` |
|---|---|
| `W_A_R_Preview.sid` | 63% → **99%** |
| `W_A_R.sid` | 61% → **80%** |
| `Zoolook.sid` | 22% → 28% |
| `Chain_Reaction.sid` | 55% → 59% |
| `Kings_of_the_Beach_intro.sid` | 74% → 77% |

The other four that take it (ACE II, Deep Strike, Lightforce, Thundercats)
change bytes without moving a printed figure — the criterion reads movement the
report rounds away. Corpus: mean gate overlap 47% → **48%**, and 3012 fewer
frames sustaining a voice the original had released.

**v0.5.304 then offered the bound above this one**, `--max-hard-restart`, and
8 of these 9 files moved up to it — ACE II is the one that stayed, having tried
the wider value and rejected it. Read the two sections together: this one is
the middle setting of three, not the alternative to the default.

## `--max-hard-restart` (the player's own limit)

The same bound as `--wide-hard-restart`, taken all the way to `row - 1` — the
last value before `gplay.c:334` stops the song. In v0.5.276's sweep it is worth
**3.3pp of mean gate**, twice what two thirds of the row buys, against Saboteur
II's melody falling 98% → 62% rather than 67%.

It is offered because the gentler option's guard was *seen* to work rather than
merely expected to: at v0.5.302 the search took `--wide-hard-restart` for 9 of
the 19 files it reaches and refused it on Saboteur II, which is the file the
sweep said breaks. A guard with a demonstrated catch is evidence for trying the
next value along; a guard on paper is not.

**It outranks `--wide-hard-restart` where both are given.** The search tries
every combination of its toggles, so the pair arrives on one candidate in four
and the wider has to win rather than whichever is tested last — otherwise the
pair is a third setting while `fidelity_better` sees two. Verified on the
corpus, not just in a unit test: forcing both produces byte-identical output to
forcing `--max-hard-restart` alone on all 83 files.

**What the search did with it.** Forced on it reaches 31 files, against
`wide`'s 19. Given a free choice between the three bounds, the corpus splits
three ways:

| | files |
|---|---|
| `row - 1` (`--max-hard-restart`) | 11 |
| `2 * row // 3` (`--wide-hard-restart`) | 1 — ACE II, which tried `max` and rejected it |
| `row // 2` (default) | 71, Saboteur II among them |

No file carries both flags. That ACE II keeps the middle value is the result
worth reading: the three bounds are a real per-song knob rather than a
more-is-better ordering, which is what a sweep of a single constant could never
have shown.

Measured at `-t 60` against the shipped presets, with **no column falling on
any file**:

| file | `gate` |
|---|---|
| `Delta.sid` | 42% → **84%** |
| `Flash_Gordon.sid` | 59% → **85%** |
| `Formula_1_Simulator.sid` | 70% → 76% |
| `Chain_Reaction.sid` | 59% → 63% |
| `Zoolook.sid` | 28% → 33% |

Corpus: mean gate overlap 48% → **50%**. Taken together with
`--wide-hard-restart`, the two bounds move it 47% → 50% and remove **5524**
frames sustaining a voice the original had released.

## `--sustain-exact` (the sustain nibble as the SID reads it)

The VB6 original masked bit `$10` out of any sustain/release byte `>= $F0`
(`h2g.frm:578-579`), with the comment *"&SSSXRRRR (S=Sustain, R=Release,
X=Cut this bit out)"*. There is no X bit. SID register 6 is `SSSS RRRR` --
four bits of sustain, four of release -- so clearing `$10` does not remove a
spare flag, it lowers a sustain of F to E. That is the level the note holds
at for its entire length, on every instrument that asked for full sustain.

The port inherited the mask and this flag removes it. It reaches **64 of the
83 convertible files**, which is why it is opt-in rather than simply fixed:
it changes the bytes of the `Commando.sng` fixture too.

## `--no-hard-restart` (stop resetting the envelope before every note)

Goattracker writes its hard-restart value into `$D405`/`$D406` for one frame
ahead of each note unless the instrument sets `gatetimer` bit `$80`
(`gplay.c:930-937`, flag at `gsong.c:381`). The value is the editor's `HR`
parameter, default `$0F00` (`goattrk2.c:49`), baked into the packed player as
`ADPARAM`/`SRPARAM` (`greloc.c:1138`).

Hubbard's players never write `$0F00`: it appears in **none** of the corpus
originals and is the **most common ADSR value in every conversion** without
this flag. **They do reset the envelope, though, with `$0000`**: 36 of the 89
converting originals write it before essentially every note (census at
f016698, C:/t/gate-rest-encoding/hrcensus.json), which is what keeps the SID's
ADSR delay off their attacks. "Hubbard's players never do this", as this
section said until v0.5.615, was true of the value and not of the reset; see
`--keep-hard-restart` for the song where removing it cost audible beats. The flag sets bit `$80` on every instrument read from the
file. It does not set bit `$40`, which would suppress the gate-off as well
and stop notes releasing at all.

**Together the two options take per-frame ADSR agreement from 54.2% to
66.2%** across the 83 convertible files (`--sustain-exact` +6.3,
`--no-hard-restart` +5.0, measured separately). Both are in `presets.json`'s
`always` block.

**The cost is one file.** Hard restart exists because the SID's envelope
generator does not always retrigger cleanly without it, and Confuzion goes
from 82% to 78% melody similarity with `--no-hard-restart` on. Nothing else
in the corpus moves on melody, sequence, pitch or waveform.

**No column in `FIDELITY.md` could see either change when they shipped.**
`wave` compares the waveform class and ignores ADSR entirely; melody, sequence
and pitch are attack comparisons. The 54.2% → 66.2% figure above comes from a
separate per-frame comparison of siddump's `ADSR` column written for the
occasion, not from the report. Since v0.5.78 that comparison **is** a column —
`adsr`, per frame and per voice, built the same way `wave` is — so the two
options are measurable in place; the historical figures here are kept as
measured and are not restated from the report. Both options were prompted by a
listening pass -- "the notes sound correct, but the sounds are not correct" --
which is still the only check in the project that could have raised them.

**It reaches every file, and on the three measured in detail no column reads
it.** Byte-hashed at **v0.5.429** with the option flipped against each song's
shipped settings: `--no-hard-restart` changes the conversion on **83 of 83**
convertible files -- it is universally live, not a minority option. On the
three examined column by column (Action_Biker `3554a89bc1c0` →
`3069dc70d9a9`, Battle_of_Britain `c84b09a41da5` → `fc9861a42842`,
5_Title_Tunes `762b0457ae84` → `de760820adf8`) `gate`, `adsr`, `melody` and
`sequence` are identical to four decimals. That is the first of the two
readings this project distinguishes -- *no dimension this report measures can
see this change* -- and not the second. It is why the option sits in the
`always` block on a listening verdict rather than on a search result:
`fidelity_better` cannot select what no column scores.

**Do not assume the neighbouring hard-restart options are dead because this
one is on.** A record at v0.5.426 generalised from 5_Title_Tunes that with
`--no-hard-restart` set, `--hard-restart-frames` and `--wide-hard-restart`
are byte-level no-ops, and proposed pruning them from the search. **That is
false** and is retracted here: measured over the corpus, `hard_restart_frames`
= 8 moves the bytes on **15 of 83** files and `--wide-hard-restart` on **14 of
83**, which is exactly why the search selects `max_hard_restart` on 26 songs
and `hard_restart_frames` on 17. 5_Title_Tunes was the special case, not the
rule.

**One real pruning does hold**, and it is measured rather than argued:
`--wide-hard-restart` is inert on **0 of the 26** files that carry
`--max-hard-restart`, and moves bytes on 14 of the 57 that do not. So the
width only matters when the maximum is not being taken. A search walking both
booleans together spends a quarter of its combinations on a distinction that
cannot exist; that pruning is not implemented, because changing the walk needs
its own two-arm corpus A/B before adoption.

## `--vibrato-onset` (the instrument vibrato starts on frame 1)

A classic player whose vibrato gate is a *duration* threshold (a note that
qualifies runs the counter update from the frame after its fetch), and the
LFO-table player, which gates nothing, move a vibrato note's pitch on frame 1.
Ours started on frame 3: the plain program `41/00 41/00 41/00 FF/00`
re-pitches calls 1-3 (each `/00` step skips the effects and zeroes `vibtime`)
and the frame-1 floor sits behind them. The option respells the later steps
`/80` and puts `vibdelay` on the frame-1 call, as `_free_gate_calls` /
`_classic_gate_refine` already do for a counter gate; a record whose program
writes the frequency again later (a waveform-changing program, Deep_Strike)
keeps its bytes, because an earlier start there only blips.

**A trade, per song, off by default.** Forced on (v0.5.583, 25 files move;
census over 60 s of subtune 0, C:/t/f1-vibrato): onset frame exact on 1012 of
1655 matched vibrato notes against 462 (Hollywood_or_Bust 19 -> 120,
Las_Vegas 4 -> 121, Bump_Set_Spike 43 -> 139, Thanatos 59 -> 126), but at
-t 180 Hollywood_or_Bust subtune 2 loses melody 0.657 -> 0.630 (its `$14`
swing, 1.33x deep by integer `rshift`, is heard from frame 1), Formula_1's
reversals go 1.002 -> 0.860, and Mozart's original moves on frame 2 or later
on every note measured, so it goes early (onset exact 14 -> 0). `aud` moves
on no file beyond its noise.

## `--vibrato-early-delay` (the classic oscillator starts on the first call of frame 1)

A classic `$78/$07` vibrato's `vibdelay` is `max(1, multiplier + 1)` where the
player has no gate of its own (`goatwriter.vibrato._vibrato_delay`): the
oscillator waits out frame 0 so the attack keeps the note's own pitch.
`vibdelay` counts EFFECT calls, and the packed player runs none on tick 0
(`REALTIMEOPTIMIZATION`, `player.s:982-987`), so effect call `k` of a row is
play call `k` and `multiplier` of them already end frame 0. The floor is one
effect call late: a frame and a half at Sigma_Seven's three-call rows. The
option takes it to `multiplier` where rows are two calls or longer.

Sigma_Seven (v0.5.676, `-t 180`, historical): the original's vibrato moves on
frame 1 of 109 of 140 sampled notes and frame 2 of the other 31; ours first
moved on frame 6 of 111 and on frames 2-5 of the rest. Notes there are 12 to
25 frames long, so a quarter of a note was without vibrato. Forced on, the
first move is frame 4 on 122 of 140 (the 4-row waveform program re-pitches the
note on calls 1-3 and each re-pitch zeroes `vibtime`, gplay.c:722-723, so
frame 4 is the earliest an unrewritten program allows).

**A trade, per song, off by default.** It moves bytes on 25 of the 89
converting corpus files (the ones whose delay is the floor) and the A/B at
`-t 180` is mixed, so no song entry sets it yet. Forced on, deterministic
deltas beyond 0.005 (ratio columns scored `min(v, 1/v)`; `aud` within its
0.0095 floor on every file):

* all up, none down: Sigma_Seven (tiefr .584 -> .595, bend .607 -> .648,
  travel .643 -> .677, reversals .877 -> .920, cents .969 -> .972), Sanxion
  (tiefr .783 -> .791, bend, travel .700 -> .755, reversals), Tarzan (bend
  .314 -> .373, travel .829 -> .872), Deep_Strike (bend .492 -> .512),
  Formula_1_Simulator (depth .874 -> .994), Knucklebusters_3 (depth).
* a column down: depth on Chain_Reaction, Delta (also reversals .991 ->
  .920), Lightforce, Mozart, Samantha_Fox_Strip_Poker, Zoolook; bend and
  travel on Delta_13; bend on W_A_R (.956 -> .883).

Frames 1-3 are not reachable by this option: respelling the program's `/00`
steps `/80` (the `vibrato_onset` route) put the first move on frame 1 and cost
Sigma_Seven melody 1.000 -> .975 and cents .969 -> .943, the swing renaming
attacks (forced as a scratch experiment, not shipped).

## `--vibrato-round-up` (a classic vibrato's swing, bought from its rate)

The classic `$78/$07` vibrato entry is `($80 | cmp, rshift)` with `cmp + 2`
Goattracker calls of half-period. Under `REALTIMEOPTIMIZATION` the packed
player skips the effects on tick 0, so the entry scales the player's half
period (`bound * multiplier`) by `(row_calls - 1) / row_calls` to keep the
RATE, and `round` takes the result to a whole call. The swing is `(cmp + 2) *
speed` with `speed` a whole shift of the note interval, so the fraction `round`
drops comes off the swing and no shift pays it back. Delta's `$23` (bound 4,
shift 3) at -S2 over 5-call rows asks 6.4 calls and gets 6: traced a call at a
time, 6 steps of `$2C` up, the tick-0 hold, 6 down, against the original's 4
steps of `$53` a frame (peak-to-peak 264 against 332, 0.80x). The option
rounds UP instead (7 calls, 0.93x the swing, 0.91x the rate).

**A trade, per song, off by default** (task listen-sub99-delta, v0.5.674,
-t 180 under presets, Delta subtune 11, historical): depth .761 -> .932,
travel .739 -> .805, bend .649 -> .706, reversals 1.009 -> .927, `aud` .9511 ->
.9480 (the floor is 0.0095), `cents` .9979 -> .9964; melody, gate, wave,
adsr, tie unchanged. It moves bytes on the 46 of 89 converting corpus files
that carry a classic entry with a fractional half-period. Shipped on Delta
only (user decision, task adopt-delta-vibrato-round-up, v0.5.681: `presets.json`
`Delta.sid` sets `vibrato_round_up`); forced corpus-wide it drops bend on
several files, so it is not a default.

## `--lfo-wave` (the LFO-table vibrato as a per-frame program)

The command-table player's vibrato (Hollywood or Bust, Chicken Song;
H2G-CONVERSION-METHOD.md § 7.kk) writes a table POSITION every frame from a
per-voice index no note resets. This emits it as a wave program -- the note,
then a portamento step a frame by the table's change in position, looping over
its period -- laid out at the index the record's notes open on (replayed from
the image's index bytes through the orderlists), with a pointer to a phase
block on rows whose own index differs. The record gets no Goattracker vibrato.
Only records with no effect bit of their own and a power-of-two count, at -S1.

**A trade, per song, off by default.** Forced on at -t 180 under presets
(v0.5.588 + the change): Hollywood_or_Bust travel 0.83 -> 0.94, bend 0.44 ->
0.64, pitch_jaccard .900 -> .915, depth 1.00 -> 1.06 (the semitone above is
Goattracker's interval, the one below the player's); Chicken_Song travel
2.85 -> 0.81, pitch_jaccard .824 -> .857. Hollywood's melody falls .774 ->
.744 and `vib` 1.16 -> 1.19: the attack frame is our note-init call, which
sounds the previous note's last frequency, and that frequency now carries an
LFO offset -- read on the pitch frame (attack + 1), voice 1's melody is .825
with and without it. A slide under such a record moves only on its held
frames (the wavetable command takes the call).

## `--call-pitch` (the command-table engine's pitch, call by call)

Writes that player's two per-call pitch blocks as wavetable programs on the finished song: the
LFO table, each note entering its cycle at the index the player's own walk has reached there (in
later passes of the loop too), and the stored-waveform fall, on the voice's own opening waveform
and one `$0100` a call. A note names its program with a `CMD_SETWAVEPTR` on its row. gts5 and
-S1 only. Per song: Chicken_Song ships it (`h2g/goatwriter/call_pitch.py`,
`tests/test_call_pitch.py`).

## `--unison-vibrato-phase` (a doubled note keeps its chorus)

The classic `$78/$07` vibrato keeps its counter and direction per voice and
never resets them at a note, so two voices doubling a melody on one record
carry a fixed offset between their oscillators: a chorus. Goattracker restarts
`vibtime` at every note (gplay.c:723), so both voices of a doubled note start
in phase and stay equal. International_Karate's voices 1 and 3 (record 6,
vibrato byte `$2B`, frames 425-1270, the user's "0:08 ... slightly off each
other, giving a roaming sound") sit two updates apart: the image holds
counters `02 01 04` / directions `FF 00 FF` at `$B2DD`/`$B2FF`, only the update
at `$AFF7` writes them, and nothing before frame 425 runs a vibrato record on
either voice.

The option simulates each voice's counter over the finished rows from the
image (`h2g/unison_vibrato.py`) and gives the lagging voice's doubled note a
clone of its record whose `vibdelay` is longer by the offset's share of the
entry's own period (IK: 2/10 of 106 calls = 21), copying the patterns that
voice plays. Read only for the all-absolute clamp-then-step-back update, three
voices, no init-time clear of the cells, and a pair whose voices stepped alike
since the image (Thrust's start records `$00`/`$30`/`$11` decline it). Forced
on over the shipped presets (e0b17bd + the change, 2026-10-18) it moves only
International_Karate: voice 1/3 frames within 0.5 st but unequal 2 -> 237
against the original's 599 at -t 180; `aud` .8965 -> .8962, reversal .8692 ->
.8687. Notes the original carries out of phase through a slide and tie are not
reached: the tie's `CMD_TONEPORTA` zeroes `vibtime` and `vibdelay` is not
reloaded (361 frames left).

## `--prev-class-firstwave` (the init frame shows the previous note's waveform)

A gate-off firstwave (`gate_off_firstwave_instruments`, `--aligned-firstwave`) spends
the note-init call on the record's own waveform with the gate clear. The
original's chip shows nothing new on that frame: it holds the previous note's
last waveform, gate clear, and the new waveform, gate and pitch arrive
together on the next frame (Phantoms_of_the_Asteroid voice 2, frames
369-376: O `80 80 80 41*`, ours `80 80 40 41*`). That is one `wave` frame per
class transition, and 52-100% of 16 songs' disagreeing frames.

No single firstwave byte can be right, since it belongs to the record and the
previous waveform belongs to the previous record: `$FF` (waveform latched, gate
on) opens the gate on the stale pitch and names a ghost attack (melody
Last_V8 1.000 -> .759, One_Man 1.000 -> .202), `$FE` never opens the gate.
What the original shows IS a function of the two records, though: the
wavetable program of the predecessor, run for as many play calls as the note
lasted, leaves the chip on a waveform, and that equals the original's frame
before the next attack on every attack of Phantoms (2589), One_Man (2632) and
Lakers_vs_Celtics (1293). `h2g/prev_class_firstwave.py` therefore runs on the
finished `.sng`: it walks every voice in play order, keeps the chip's waveform
through each note's program (`subtune_row_calls` calls a row, `D` calls at
`-S1` and `D - 1` above it), and gives a note whose record has a gate-off real
firstwave a clone of that record whose firstwave is the chip's select nibble
with the gate clear (the record's own ring, sync and test bits;
`CONTROL_BITS_FROM_CHIP` trades them, see the module). A shared pattern row
takes the majority of its visits and a row whose visits disagree on the
instrument is left alone; a row that inherited its instrument and would now
inherit a clone names it. Off leaves every conversion byte-identical; a song
entry `"prev_class_firstwave": true`.

Where the 63 instruments run out, a record whose every row has gone to a clone
becomes one of its own clones, so its number is not lost (v0.5.755): Zoolook goes
from 17 to 43 classes, Chain_Reaction with the pitch pair from 18 to 42
(`tests/test_prev_class_reuse_emptied.py`).

Forced on the 16 songs of the finding (`-t 180 --presets --sound`, 64c8265 +
the change, 2026-11-10): `wave` rises on all 16, Phantoms .9246 -> .9714,
Last_V8 .9338 -> .9796, Hollywood_or_Bust .9445 -> .9861, One_Man .9789 ->
.9998, Lakers .9746 -> .9994, Delta .9832 -> .9999; melody, seq, gate, adsr
and every other printed column are unchanged, `noise` moves toward the
original's count on 13, `aud` moves at most .0020.

## `--rest-late-keyoff` (a ringing rest's gate drops on the rest's first tick)

A bit-6 rest drops the gate on its FIRST tick (Las_Vegas_Video_Poker `$511F
DEC $54D2`), and a note carrying status bit 5 has no cut of its own, so the
note sounds its whole length. A KEYOFF row cannot say that: Goattracker fetches
the next row `gatetimer` calls before the current one ends (gplay.c:854, :905)
and a KEYOFF drops the gate AT THE FETCH (gplay.c:928), so on a row of `R`
calls and a record of gatetimer `g` the gate falls `g` calls before the KEYOFF's
row, `R - g` calls after it when the KEYOFF sits one row later. Las_Vegas
voice 1 (`-S4`, 15-call rows, `max_hard_restart` so `g` 14): 36 notes sound 11
frames where the original sounds 15 (gate .9724, 144 miss frames, all record
`AD$0A SR$0C`, offsets 11-14).

`h2g/rest_late_keyoff.py` runs on the finished `.sng` (after
`prev_class_firstwave`, with the subtune's row length) and moves the KEYOFF
note one row down where (1) the row before it carries `CMD_SETSR <nonzero>`
-- `rest_ring`'s ring, which exists only for a rest entered with the gate open
-- (2) the next row is a bare rest, and (3) `R - g + multiplier <= g`, i.e.
the move puts the gate-off at least a frame nearer the rest's tick 0. The
rest's command column (pulse reseed, `CMD_TONEPORTA 00`, ring, cut) stays on
its row. A rest that opens a pattern is edited in place where every position
that plays it rings, otherwise copied for the ringing positions. The 5
Las_Vegas notes whose own end-cut had already shut the gate before a rest are
left alone: the KEYOFF's early fetch stands in for that cut. Off leaves every
conversion byte-identical (89 of 89 compared files, 2026-11-13); a song entry
`"rest_late_keyoff": true`.

Forced on over the shipped presets (eaf2bbd + the change, `-t 180 --presets
--sound`): 8 of 89 compared files move. Las_Vegas gate .9724 -> 1.0000 (144 ->
0 miss frames, aud .9141 -> .9144); Confuzion .9950 -> .9964, Game_Killer
.8879 -> .8889, Spellbound .9238 -> .9255, Thrust .8666 -> .8686 (all gate);
International_Karate, Samantha_Fox_Strip_Poker and Warhawk move bytes and no
printed column. Every melody, seq, pitch, wave and adsr value is unchanged.
Two depth ratios move: Spellbound 1.012 -> 1.043 (a 3-instrument median set by
a record with 138 of the original's 1945 oscillating frames) and Thrust .714
-> .707. Not adopted in any preset.

## `--ilv-filter-resume` (a `$84` note leaves the filter sweep running)

The interleaved player restarts a record's filter program on every filtered
note except the ones a `$84` precedes: `$11E7 LDA #$01 / STA $1A86` sets a
flag the note-start loader tests (`$1321 LDA $1A86 / BNE $1389`) and skips its
whole program load -- program index, start cutoff, step, both limits,
direction, resonance. The fetch pass zeroes the flag again (`$1152`), so it is
the one following event's. Goattracker restarts a filter table on every note
that names an instrument with a filter pointer (gplay.c:386-391), so every
`$84` note jumped the cutoff back to the record's start. Lion_Heart's record 4
(`4E 03 03 A7 72 1D 03 30`) sweeps a triangle `$1D00`-`$7200` at 928 a frame
and is restarted to `$4E00` by 148 of its 184 pattern notes; the other 36 follow a
`$84`.

Goattracker's filter pointer is the instrument's, not the note's, so each such
note names a CLONE of its instrument with the filter pointer cleared
(`h2g/goatwriter/ilv_filter_resume.py`): pointer 0 leaves the running table
alone (gplay.c:386), and every other column of the record -- wave, pulse,
vibrato, envelope -- is the finished record's own, which is what the original
still loads. The rows come from the decoder (`patterns._build_raw_pattern_ilv`'s
`skip_rows`, narrowed to records whose filter-enable bit is set and carried to
the finished patterns as `patterns.SkipList`, attributed to a pass's copies by
note column as `note_bit7_rows` does), and `ilv_filter_routing_plan` is told
the same rows so its walk does not credit a `$84` note with a params row that
no longer runs. Needs `--filter`; reaches only the interleaved files with a
filtered record behind a `$84`. Off leaves every conversion byte-identical
(89 of 89 compared files, 2026-11-22); a song entry
`"ilv_filter_resume": true`.

**The mechanism is measured, not read off the code alone.** In a copy of
Lion_Heart whose `$11EA STA $1A86` stores to `$0200` instead (so the player
restarts on every note), `cfrm` against our conversion reads .884 and `cut`
1.015; the real original reads .7985 and 1.068. The gap is these notes.

Forced on over the shipped presets (1c9d17c + the change, `-t 180 --presets
--sound`), 2 of 89 compared files move, Lion_Heart (39 rows, 36 notes) and
Radio_ACE (164 rows). **Lion_Heart** `cfrm` .7985 -> .8480, `cut` 1.068 ->
1.021, `aud` .92852 -> .92846, `loud` .96956 -> .96943; every other printed
column identical. **Radio_ACE** `cfrm` .1766 -> .4182, `aud` .94992 -> .95018,
`loud` .97825 -> .97856, but `cut` 1.133 -> 1.285 (travel 3.48M -> 3.95M
against the original's 3.07M): the original's cutoff changes on 2252 of its
2688 filtered frames, ours on 2640, so it HOLDS the sweep on frames where ours
steps, and a sweep that no longer restarts every note has nothing to cancel
that. Not adopted in any preset; Sun_Never_Shines' 79 `$84` notes sit in
patterns no orderlist reaches and Pacific_Coast and Go_Go_Dash carry theirs
before unfiltered records, so neither moves.

**The hold and the `$87` starts (Radio_ACE, listen-sub99-radio-ace).** The
note start ends in `$13CA JMP $17B7`, past the block that steps the sweep
(`$15F9-$1661`), so on each frame a note starts the cutoff stays put:
Radio_ACE steps `$0295` on five frames of six and holds on the sixth (frames
2318, 2324, 2330 of its trace repeat the value; the note period is
`(wait + 1) * 3` frames, wait 1 on 298 of its 300 filtered notes). Where a
file's sweep is the first-leg-only one (a `$87` names start cutoffs in it) and
`filters.ilv_hold_period` finds that period, the record's sweep is emitted as
periods of `period - 1` stepping calls and one hold, each period's step
rounded so the cumulative high byte follows the player's own within a step or
two (`filters._ilv_hold_sweep`); the sweep stops at its first limit. `$87 nn
mm` writes the cutoff cell at the command and sets `$1A63`, so the note loads
its record's program but starts it at `nn` (`$1335 LDA $1A63 / BNE $1346`);
each such note names a clone whose filter pointer is a three-row block of its
own (the record's params row, `set cutoff nn`, a jump into the sweep at the
period whose cutoff is nearest `nn`), at most as many as the 64-row table has
room for. Radio_ACE has 7 distinct values; the clones are not made in a file
the hold cannot read.
Radio_ACE, forced on over the shipped presets (`-t 180 --presets --sound`):
`cfrm` .1766 -> .9670, `cut` 1.133 -> 1.010 (the `$84` clones alone: .418 and
1.285), `aud` .94992 -> .94988, `loud` .97825 -> .97840; every other printed
column identical. What is left of `cfrm` (88 of 2688 frames) is the sweep's
resumption after an unfiltered note: the original keeps its cutoff cell through
the gap and carries on from it, ours stops the table there (the clear block)
and holds a stale value for the first notes of 4 of its 64 runs (20 frames).

## `--vibrato-hold` (the classic vibrato moves once a frame)

At `-S2` and above Goattracker's instrument vibrato steps on every play call,
a finer ramp of a fraction of the depth, where the classic `$78/$07` player
moves the voice once a frame and holds the value (Thanatos voice 0, original:
`3A8C 3B5E 3A8C 39BA 3A8C 3B5E`, +-`$D2`; ours at `-S4`: `$37` a call, four
calls to the frame). Sampled once a frame ours reads 0.75 direction changes a
frame against the original's 0.38, and the rendered sound sees it:
substituting the original's pitch registers into our player lifts Thanatos'
`aud` by 0.0102.

The option replaces that per-call entry with a wavetable program
(`h2g/vibrato_hold.py`): `$F4 nn` runs one `CMD_VIBRATO` step of a full depth
and a delay row waits the rest of the frame, with the speed entry `($80 |
(bound - 2), shift)` whose walk from the note is `+ - - + + - -`, the counter's
path. The program's own waveform rows are kept and the steps merged in on the
same call lattice; a waveform row that opens the gate keeps its "+0" (an
attack), the others say "no note" so they do not restart the swing. Left on the
per-call entry: records with a bound of 1, a looping or pointed-into wave
program, one with a pitch command of its own, songs whose update is stretched
(outer gate, dwell, extra depth shift) and songs whose patterns command a
vibrato (`CMD_VIBRATO nn`). Per song, off by default
(`presets.EXCLUDED_FROM_ALWAYS`); forced on it moves 23 files and trades -- see
the comment there. Not carried: the original's free-running counter phase at a
note, a note the duration gate damped with `CMD_VIBRATO 0` (it still steps),
and the +6% depth of the interval above the note. Built but off,
`vibrato_hold.LIFT_ODD_BOUND` mirrors an odd bound's swing back (Samantha_Fox
`tiefr` 74% -> 91%, `aud` -0.015 summed over 22 files).

**At the player rate** (`-S1`, no multiplier) the option answers a different
defect. The packed player runs no continuous effect on tick 0 of a row
(`REALTIMEOPTIMIZATION`), so at rows of three calls the instrument vibrato holds
the pitch on one call in three where the original steps every frame (I_Ball
voice 0: ours `15EE 173C 173C 15EE 14A0 14A0 1352`, the original `15EB 1727 1863
1727 15EB 14AF 1373 14AF`), and `_classic_vibrato_entry` pays for the missing
calls with depth. A `$F4 nn` command row is not an effect and runs every call, so
the held program steps once a call, starting on the original's own gate (`first`
= the gate's frames, not the instrument's `vibdelay`). Forced on I_Ball
(`-t 180 --presets --sound`): `travel` 0.72x -> 1.08x, `depth` 0.82x -> 1.06x,
`tiefr` 71% -> 74%, `vib` .99x -> 1.00x, `cents` flat, `aud` .8666 -> .8659.
Forced on the other 21 multiplier-1 files with a held record it lowers `cents`
on 16 and `aud` on 9 and raises `aud` on none (the free-running counter phase,
as at ACE_II), so it is per song; Wiz's melody falls 100% -> 5% under it and
that is not examined. Packing with `-R0` reads `travel` and `depth` 1.06x, but
double-corrects the pattern portamento (`patterns._scaled_step`).

**Set in presets.json for Thanatos only** (user decision 2026-11-01). Forced
A/B at f3d8987 (-t 180 --presets --sound): `aud` .9440 -> .9482, `loud`
.9854 -> .9877, `tiefr` 15% -> 72%, tie .31 -> .92, bend .69 -> 1.07, travel
.66 -> 1.05, depth .86 -> 1.05; nothing printed falls, and the corpus
byte-hash moves only Thanatos.

At `-S1` the held program is a command row on every call, and a wavetable command
displaces the pattern's own, so a `300` tie under it never ran. Since v0.5.754 such
a tie restarts the loop on its own note, and a program's closing `+0` row is kept
where it follows a row on another note (I_Ball, 600 s `aud` .9286 -> .9376;
`tests/test_vibrato_hold_single_speed.py`).

## `--vibrato-phase` (each note in the original's free-running vibrato phase)

The classic `$78/$07` counter is per voice and nothing resets it at a note, so
a note's swing starts wherever the voice's history left the triangle (ACE_II
voice 0: all eight phases), while Goattracker restarts `vibtime` at every
pitch write. `--vibrato-hold` therefore swings every note in ONE phase, which
is what costs ACE_II `tiefr` .806 -> .749 and `cents` .959 -> .936 when its
depth is corrected. The option (`h2g/vibrato_phase.py`) starts a note in the
original's phase: zero-speed `$F4` steps advance `vibtime` without moving the
pitch, one `$F1`/`$F2` puts the swing where the original already is on its
first active frame (age 4), and the held program's steps follow from frame 5.
The original's triangle is simulated per voice over the rows from the player's
own clock (two counted gates; a fetch where the outer counter is non-zero and
the speed counter holds its reload), which reproduces the 107 voice-0 attacks
of ACE_II's first 60 s and 59 of 60 measured note phases.

A class `(record, nulls, move)` is a wavetable chain; the note's base clone
carries the record's events and `CMD_SETWAVEPTR chain` sits on the note's
second row, because the whole class table (38 classes in ACE_II's first minute,
361 rows) does not fit the 255-row wavetable (126 in use). The classes are
taken by frames covered per row and chains share their common row suffix; a
note whose class is left, or whose second row is a fetch or has a command,
keeps its per-call vibrato. Only the first lap of the orderlist is walked.
Reads only the update whose row clock is two counted gates and whose swing
waits for age 4: ACE_II and Saboteur_II (forced on, the corpus byte-hash moves
exactly those two; 89 convert, 6 refuse as always).

Forced on, ACE_II at `-t 180 --presets --sound` (historical; shipped in
brackets): `depth` 1.05 (.52), `travel` .93 (.62), `bend` .94 (.73), `tiefr` 89%
(81%), `cents` 97% (96%), `aud` .9468 (.9451), `loud` .9774 (.9771); `vib` falls
1.00 -> 0.97 and `ctrl` .8610 -> .8605. Saboteur_II: `bend` .66 -> .81,
`travel` .70 -> .78, `vib` .96 -> .99, every other column within 0.001.
The oracle that bounds it (a stub PSID substituting the original's offsets for
voice 0's vibrating notes, 60 s): `tiefr` .749 -> .934, `cents` .958 -> .981.
Per song, off by default (`presets.EXCLUDED_FROM_ALWAYS`). Shipped in `presets.json`
at v0.5.700 on 14 files: ACE_II, Bangkok_Knights, Chain_Reaction, Deep_Strike,
Dragons_Lair_Part_II, IK_plus, Knucklebusters, Nineteen, Pandora, Pygmies_Revenge,
Saboteur_II, Thanatos, Trans-Atlantic_Balloon_Challenge and Zoolook (the "stay
off" verdicts below are the historical ones; later rounds re-measured and
adopted some of them).

**Players that enter through an outer gate** (v0.5.744;
`vibrato_phase.READ_ENTRY_GATE`). A gated call returns before the speed
counter, the fetch and the triangle, so the counter steps once per passing
call and a tick is m*(O+1)/O of our calls. Read on Bump_Set_Spike,
Formula_1_Simulator, International_Karate, Kentilla, Las_Vegas_Video_Poker,
Proteus and Warhawk; shipped on Proteus and Warhawk only, the other five being
trades. `tests/test_vibrato_phase_entry_gate.py`. Thrust's gate runs into two
play-flag tests instead of a new-song `BIT`; it is read and shipped since
v0.5.746 (`READ_PLAY_FLAGS`, `goatwriter/held_stair.py`).

**At -S1** (task `listen-sub99-trans-atlantic-balloon-challenge`, v0.5.678;
figures historical). The pass also runs at one play call a frame, where the
multispeed design has no free call for a zero-speed step (a three-call row, the
swing starting on the fifth call), so a class is `(record, j, A)`: `j` the row
of an explicit cycle (`bound` `$F1` ups then `bound` `$F2` downs, one depth
each, no `vibtime`) the chain jumps into, `A` the frame-4 move as before
(`vibrato_phase.cycle_rotation`). Two limits follow from the call being the
program's. A wavetable command row takes the whole call, so a program that
outlives its note starves the pattern effect of what follows: with the
record-level held program forced on at -S1 (`vibrato_hold`) Trans-Atlantic
voice 0 held 11897 where the original slid 10000 -> 11380 and `cents` fell
.973 -> .885 (817 and 784 of 1249 `$0879` frames over 50 cents). So a
program with a tie or a slide ahead of the next note is stopped, `CMD_SETWAVEPTR
0`, on the row before it (`vibrato_phase.STOP_AT_FETCH`; a next note that is no
tie restarts the wavetable by itself, and stopping those too cost short notes
their last three frames, travel .64 against .79), a note that needs the stop
and cannot have it keeps the per-call vibrato, and a note with a pitch command
on any of its own rows is left out;
the original's vibrato UNDER a tied note's slide stays unsounded, one call
cannot be both. The pass reads Trans-Atlantic's clock (outer 109, inner 2,
three frames a row, the outer gate skipping one call in 113: at -S1 our row is
the tempo's whole three calls, the fraction is the re-grid's) and the same
shape in Bangkok_Knights, IK_plus, Nineteen and Pandora: with the option forced
on those five are the only files whose bytes this change moves (corpus
byte-hash against the tree without it, 89 convert, 6 refuse; ACE_II and
Saboteur_II byte-identical). Forced on, `-t 180 --presets
--sound`: Trans-Atlantic (with `ZERO_WAVE_LEAD`, which is not this option)
`depth` .72 -> .85, `bend` .73 -> .81, `travel` .61 -> .64, `tiefr` 78% -> 82%,
`cents` 95% -> 97%, `aud` .9415 -> .9432, `vib` 1.01 -> 0.97, 185 of 301
vibrating notes (141 of 166 in the first 9000 frames) phased, the rest keeping
the per-call vibrato; Nineteen `depth` .80 -> 1.05, `bend` .64 -> .67, `cents`
.848 -> .853; Pandora `tiefr` 66% -> 69%, `bend` .60 -> .62, `cents` 85% ->
86%; but IK_plus `travel` .98 -> .96 and Bangkok_Knights `aud` .9481 -> .9471,
so those two stay off. `tests/test_vibrato_phase_s1.py`.

**The duration-gated vibrato at -S1** (v0.5.750; `h2g/vibrato_s1.py`). Sanxion
ships it: its lead is mostly legato, so ties are written as notes on a legato
clone of the record, which frees the command column for the program pointer.
`tests/test_vibrato_s1.py`. Tarzan ships it too (v0.5.751): its counter cells are
in zero page, read by `unison_vibrato.counter_cells_zero_page` only where the
absolute spelling matched nothing. `tests/test_vibrato_s1_zero_page.py`.
Sigma_Seven's update has no gate, neither on a note's age nor on its length
(`vibrato_phase._ungated`), and is read as one whose swing shows from frame 1:
180 of 181 notes and ties, `aud` .9593 -> .9665, `bend` .65 -> .99, `tiefr` 60 ->
93% (whole song, v0.5.767, historical). `tests/test_vibrato_s1_ungated.py`.
Wiz's counter runs free behind an age gate; its voices 0 and 2 are written in long patterns to
make room for the clones, and a `$DF` waveform is moved out of the packed player's command range:
2304 of 2447 notes, `aud` .9666 -> .9756 (180 s, v0.5.768, historical).
`tests/test_vibrato_long_patterns.py`.

**The digi dialect** (v0.5.699; `vibrato_phase.READ_DIGI`, `DIGI_VERIFIED`).
Pygmies_Revenge's player drives a fourth, sampled voice (`track_voices` 4), but
its vibrato update is the classic all-absolute one, run for the three SID voices
only, with the same age-4 gate, so the pass reads it as a three-voice player
(`_counter_cells`). Three more things had kept `note_phases` empty on it: its
init runs `SEI` / `LDA $DD0D` / `CLI`, which the init interpreter declines
(`_init_run` re-runs it on a copy with those turned into no-ops, only where an
`LDA #imm` overwrites the CIA read); a voice's first event may select
instrument 0 (`$80 00`), so the record the walk keeps must come from the
original's own events rather than the converted blob (`_digi_rows` reads `$80`,
`$82`/`$83`, `$C0`+ and `$81` along the orderlist's first lap); and `$83 b d`
gives one event its own vibrato byte after a delay, which the blob cannot say
(such a note keeps its record's vibrato, but its steps are still walked). With
these the model's counter and direction equal the traced cells on every frame
of the first lap, 14848 frames on each of the three voices (v0.5.698,
historical). `DIGI_VERIFIED` names only Pygmies_Revenge: After_8, Off_the_Cuff,
Mr_Meaner and Rock_Tells_the_Tale use the same update, but they are DIGI files on
hold (`hold.py`), and Rock_Tells_the_Tale's voices 0 and 2 leave the model from
frame ~435. Adopted on Pygmies_Revenge (`-t 180 --presets --sound`): `tiefr`
41% -> 60%, `cents` 89% -> 95%, `aud` +.0027, no printed column falling.
`tests/test_vibrato_phase_pygmies.py` pins it; with `READ_DIGI` off 6 of its 7
tests fail.

## `--pitch-lead-tie` (drum attacks open on their own pitch)

Goattracker's packed player writes only `$D404` when a new note starts
(`player.s:909`, `jmp mt_loadregswaveonly`); the frequency follows one call
later from the wavetable. Hubbard's players write the note's frequency on the
attack frame. So under a real first waveform every drum hit's first frame
sounds at the *previous* note's pitch -- the wrong-pitch blip the user heard on
Auf_Wiedersehen_Monty voice 2 from 0:38.

The option turns the bare rest row before such a note into a tone-portamento
tie to it (`[note, ins, $03, $00]`; speed `$00` is "tie note", `player.s:410`),
which loads the channel's frequency a row early without starting the note. A
row-0 note is led from the previous pattern's last row; where different
successors want different pitches, the predecessor is copied per pitch (within
`MAX_PATTERNS`) and a repeat into itself is split. `pitch_lead.py`.

**It is a trade, per song, off by default.** For the rest of the tie row the
previous note sounds at the new pitch. Measured at v0.5.583 over the 13 files
it moves (180 s, forced on): stale-pitch drum hits 9115 -> 2661, Monty 880 ->
77, Tarzan 1643 -> 125, Pacific_Coast 1521 -> 103; it costs little where the
previous note has released (Monty, Tarzan, Pacific_Coast, Powerplay, Ninja) and
leaks audibly where it is still gated (Chicken_Song, Hollywood_or_Bust), and
Pygmies_Revenge gets worse (stale 44 -> 168). `melody` and `sequence` cannot
judge it: a run where every attack is one note stale reads as the original
shifted and scores about 1.0, so a partial fix lowers them while attacks get
right. Judge it on the drum census (`C:/t/drum-attack-first-frame/census.py`,
not yet a harness column) and on listening. Adopting it in `presets.json` waits
on the user's A/B.

## `--voice-arp` (Ninja's per-voice arpeggio, with the outer gate's skips)

Ninja's player reads effect bit `$04` as an arpeggio whose interval and counter
mask are per *voice* (`$CB1E`: `LDA counter,X / AND mask,X / BEQ / LDA note,X /
ADC interval,X`, tables `$CC69` = `FB FB 20`, `$CC6C` = `03 03 01`). Neither
arpeggio shape the converter knew matches it, so records 3, 5, 6 and 9 played
plain notes: voice 2's lead (`$380A`) held one pitch where the player sounds a
fourth below on three working calls in four. `detect._find_voice_arp` reads it
and `goatwriter.arpeggio.voice_arp_entries` lays one block per record frame by
frame, holding the frame the outer gate skips (`$C806`, one call in four, on
the same frame of every note: `voice_arp_skip_phase` steps the two counters
from their file bytes). Bit `$01`'s per-voice waveform alternation rides the
same counter and gets the same block (record 5 both, records 1 and 12 bit
`$01` alone).

**A trade on the harness, per song, off by default.** Measured at e0b17bd
(-t 180, presets, Ninja forced on; historical): `aud` .851 -> .878, `onset` 75%
-> 100%, while `melody`/`seq` read 100% -> 61% and `pitch` 97% -> 82%: they name
our note by its first post-attack pitch, and the init call writes no frequency
(see `--pitch-lead-tie`), so a note whose second frame is the interval is named
as the interval. At the gate-aligned lag (5 frames) voice 2's frames more than
half a semitone off go 1536 -> 512 of 2048 in 90 s, the 512 being exactly that
init frame. Bit `$01` alone reads `wave` .879 -> .855 (the harness aligns on the
pitch, a frame behind our gate), so it is not a default either. Only Ninja has
the block (corpus census, 95 files).

**Adopted on Ninja, 2026-10-31: the trade above is gone.** Retaken at cb1530c
(-t 180, presets, `--sound`, forced A/B): `aud` .862 -> .908, `onset` 75% ->
100%, `tie` .03 -> .76, `wave` 94% -> 99%, and `melody` stays .9996 -- the
`melody`/`seq` loss above no longer reproduces. No agreement column falls;
`vib` .68 -> 1.19 moves nearer 1 in log space. `tests/test_voice_arp.py`.

## `--drum-gate-off` (the drum block's gate-off, where the gate was held)

Hubbard's drum block (effect bit `$01`) closes the gate after the note's first
frame whatever the record's sustain: Commando writes its noise tick as `$5331
LDA #$80 / STA $D404,Y` and the rest as `$5324 LDA $54F8,X / AND #$FE`; Deep
Strike masks the gate instead (`$C302 LDA #$FE / STA $C4AF,X`, written through
`$C3B5 AND $C4AF,X` every frame). A note on such a record rings on its release.
Three conversion shapes held the gate there, and the note rode its decay to
the sustain level instead -- the user's "Commando's arps are too quiet",
"Deep Strike's drums decay too slowly" and "Hunter Patrol's drums are not
cutting off":

* a drum+arpeggio record's noise tick was gated (`$81`); under the option it
  takes `_drum_tick_noise`'s byte, gate-off at -S1 as the drum-only shape's is
  (Hunter_Patrol `$0508`: original `81 80 80 80`);
* a drum+arpeggio record whose envelope sustains lost the drum entirely to
  v0.5.164's sustaining-record rule, so its tails held the gate (Commando
  record 1, ADSR `$064B`: original `41 80 80 40 40`, ours `41 81 81 41 41`);
  the option keeps the drum for it -- the arpeggio overwrites the sweep every
  frame, so the gate-off is all the drum leaves audible. A drum-only
  sustaining record keeps the v0.5.164 rule (a listening verdict) unless the
  song also takes `--drum-sustain-gate-off` (below);
* effect bit `$02`'s alternation on a drum record alternated two gated halves;
  under the option the pair loses the gate after the tick (Deep_Strike record
  7, `$0F07`: original `11 11 81 10 80 10 80`).

Off by default and per song: forced on it moves 32 of the 89 converting files
under presets and none under defaults (Commando stays byte-exact). The tick
half is the repair the ticked shape refused corpus-wide for melody on seven
files (see the comment at `noise` in `_wavetable_entries`), which is why it is
per song. Census, A/B and the files it is proposed for: run record
`commando-arp-one-frame-gate`. `tests/test_drum_gate_off.py`,
`tests/test_drum_sustain_gate_off.py`.

## `--drum-sustain-gate-off` (the drum shape for a sustaining drum record)

The player's drum block closes the gate after the tick and falls the pitch
whatever the record's sustain. Crazy_Comets record 1 (`$1A69`, S=6) reads
`81 80 80 ...` with freq-hi `$13 -> $0E` from each onset in the original,
where v0.5.164's sustaining-record rule held it `81`, gated and flat, even
under `--drum-gate-off`. This option gives such a record the drum shape
(`_drum_entries`, sweep included).

Forced over the 28 songs shipping `--drum-gate-off` (f016698, -t 180
--presets --sound; C:/t/gate-rest-encoding/proto2.json): bytes move on 8;
gate Crazy_Comets .869 -> 1.000, Spellbound .714 -> .924, Warhawk .860 ->
.908; travel Crazy_Comets .81 -> .99; melody, wave and adsr unchanged; `aud`
inside the 0.0095 noise floor everywhere. Heard 2026-10-25: Spellbound
"right on", Warhawk "very good", Crazy_Comets right only with
`--keep-hard-restart` as well. Per song, adopted on exactly those three; the
other five movers (Commando, Geoff_Capes, International_Karate,
Phantoms_of_the_Asteroid, and Last_V8_C128_version, approved by ear) were
not heard with it. `tests/test_drum_sustain_gate_off.py`.

## `--drum-split-tick` (INERT: the split tick is unconditional)

**Unconditional since the Thrust decision (task decide-thrust-unconditional-split-tick).** The flag and the `convert()` parameter are kept so presets.json's Bump_Set_Spike key still loads; nothing reads them. Moved relative to the option-off conversion: International_Karate (gate .897 -> .928), Kentilla (no printed column) and Thrust (gate .869 -> .879), plus Bump_Set_Spike as before; aud/loud within .0002. The text below is the option's history.

The player's drum block writes its noise as `LDA #$80 / STA $D404,Y`: gate
clear on every tick frame (Bump_Set_Spike's `$090A` records read `41 80 80 40`
from each onset). Above -S1 the conversion writes the whole tick gated
(`_drum_tick_noise`), because a gate-off FIRST frame releases the voice before
the SID's ADSR delay (up to 520 lines) has let its attack start: forced on
Bump_Set_Spike it costs loud .977 -> .946 (loud_ratio 1.009 -> .804), and
`--keep-hard-restart` buys back .003 of it (task listen-sub99-bump-set-spike,
v0.5.674, historical).

The split keeps the first tick frame gated -- lead plus one frame is `2m`
calls, past 520 lines at every -S >= 2 -- and writes the noise runs that start
at call `multiplier` or later gate-off (`ticked_nibble_arp_entries`,
`split_tick`). It adds no wavetable entry: the alternation already puts each
tick frame on its own row. A run straddling the frame boundary stays gated and
a one-frame tick (Game_Killer, Warhawk, Proteus) has nothing to split.

Forced on all 95 files (presets,
v0.5.674) it changes bytes on 4: Bump_Set_Spike (gate .728 -> .767, heard
instr .390 -> .613), International_Karate (gate .897 -> .928), Thrust (gate
.869 -> .879) and Kentilla (no printed column moves); aud and loud move by at
most .0002 on all four, and loud_ratio drifts up by .0002-.0068. The
rest of the `$090A` gap is the first tick frame itself, which `heard.py`
exempts as `gated_tick` but `gate` still charges, and the two-frame drum
records of `_drum_entries`, whose split would cost two wavetable rows each in
Bump_Set_Spike's 248-of-255-row table (records 18 and 21 would lose their
tick; both are played after the 180 s window). `tests/test_drum_split_tick.py`.

## `--keep-hard-restart` (Goattracker's hard restart, for one song)

Overrides `--no-hard-restart` for one song: every instrument keeps the hard
restart, so Goattracker writes `adparam` (`$0F00`) ahead of each note and the
envelope's rate period is lowered before the gate rises. The originals do the
same with `$0000`: 36 of the 89 converting originals write it before
essentially every note (census at f016698, C:/t/gate-rest-encoding/
hrcensus.json). Without it, a drum that releases on a slow R into a short
note's attack meets the SID's ADSR delay (`_drum_tick_noise`'s docstring),
and the note can fail to sound: Crazy_Comets under `--drum-sustain-gate-off` lost
beats on voice 2 (solo-voice `loud_ratio` .220 against the original; .738
with this option, the same as `-A0000`). Heard 2026-10-25: "full match".

Per song (`presets.EXCLUDED_FROM_ALWAYS`): it costs `adsr` agreement where
`$0F00` is read against the original's `$0000`, and turning it on for all 36
is a listening question. Adopted for Crazy_Comets.
`tests/test_drum_sustain_gate_off.py`.

## `--release-held-stored-wave` (Commando's `$68` notes, for the corpus rip)

Ten players reach a `$68` note byte that lands on the per-voice
stored-waveform cells, so it sounds what voices 0 and 1 hold at that fetch
(`stored_wave`, `past_table_wave`). Nine ship that pitch; Commando was held
by name (`HELD`) at the clamp's G#7 because `Commando.sng` is the byte-exact
fixture. This option lifts the hold. It is per song
(`presets.EXCLUDED_FROM_ALWAYS`) and set in presets.json for the corpus
Commando only (user decision 2026-10-31), so the fixture, converted without
presets, keeps its bytes.

Measured at e873cce (-t 180 --presets --sound, forced A/B against
build/fidelity.json): Commando melody 97% -> 100%, pitch and seq 95% -> 100%,
travel 2.06 -> 0.96; `aud` up on both subtunes, `loud` -0.0003 (inside the
floor); nothing else moved. `tests/test_stored_wave_pitch.py`.

**A past-table byte can land on the sequencer's own read pointers**
(v0.5.639, no option -- always on). Thing_on_a_Spring's `$64` (Y=$C8) reads
past the 96-entry table onto `$C471/$C472`, voices 1 and 2's pattern read
pointers, so the original sounds `ptr[2] << 8 | ptr[1]` at the fetch -- a ramp
F#1..E-6 -- where the clamp played a constant G#7. `stored_wave.pointer_landings`
names such a cell and its walk tracks the pointers per fetch (all 60 voice-1
fetches equal a py65 run of the player). Melody .977 -> 1.000, seq and pitch
-> 1.000; `loud` -0.025 pp, unprinted; corpus byte-hash moves only
Thing_on_a_Spring. 36 players can land there; only this one reaches `$64`.
`tests/test_stored_wave_pointer.py`.

**A pinned copy that does not fit past the wavetable's end is laid over a
duplicate program** (v0.5.642, no option). `retarget_mixed_steps` only
appended past the table, so on Warhawk the second pinned copy (11 rows, for
the A#7 entry 94 the note column cannot name) found 10 rows left and was
dropped: the 34 plays of it stayed on the clamp's G#7. The table holds
duplicate stop-terminated blocks `note_rise.reclaimable_holes` already frees,
and the copy now goes there. Forced A/B at bf244a1 (-t 180 --presets
--sound): Warhawk melody .982 -> 1.000, pitch .964 -> 1.000; Crazy_Comets
`aud` .922 -> .925; W_A_R pitch 96% -> 100% with `aud` .9312 -> .9281 and
`loud` .9810 -> .9805, both unprinted (adopted without a name hold, user
decision 2026-11-01). The corpus byte-hash moves exactly those three.
`tests/test_past_table_split.py`.

## `--drum-fall` (Tarzan's bit-$01 drum: the pitch falls, the gate opens)

Tarzan's player has its own spelling of the bit-$01 drum (`$57EA`,
`detect.DRUM_FALL16_SHAPE`, the only corpus file in it): from the first frame
of a note's second tick it subtracts `$0080` from the 16-bit frequency every
frame and masks the gate off, until the note ends or the high byte reaches
zero. Warhawk's two-guard shape does not match it, so the converter read no
drum there and held the pitch flat with the gate on to the note's last tick --
the user's "the base drum is a bit off" on voice 3 (the `$0908` kick, which
falls `$1168 -> $09E8`, about ten semitones, over 15 frames).

The option puts a `CMD_SETWAVEPTR` on the row after each drum note into a
head that clears the gate (`wave & $FE`, frequency kept) and steps two, then
a shared chain of single `$0080` steps ending where the player's own
high-byte guard would stop the lowest pitch the row is played at
(`goatwriter/drum_fall.py`). It starts on a row rather than after a wavetable
delay because Tarzan's subtunes tick at different speeds. The fall's first
frame is one step high; every later frame is the player's (subtune 0, 120 s:
2739 of 2740 fall frames exact, gate off on the right frame on all 1052 hits).

**It is a trade, per song, off by default.** Goattracker's init call writes
`$D404` alone (see `--pitch-lead-tie`), so the next note's first frame now
sounds the FALLEN pitch where it sounded the unfallen one, and every
attack-named column reads that frame: at 03eb34f + the option, `-t 180`,
presets, Tarzan's melody 99% -> 42%, sequence 99% -> 44%, pitch 100% -> 88%,
against travel 0.31x -> 0.83x and bend 0.29x -> 0.54x (historical).
`--pitch-lead-tie` cannot lead a two-row note's successor: the row before it
carries the fall's pointer. Re-measured at 64c8265 with the gate-off head
re-timed to the original's +3 frames (`drum_gate_records`), Tarzan's melody
stayed 100% and `gate` rose .8175 -> .9943 (aud .9331 -> .9311, loud .9675 ->
.9708); the 42% above did not reproduce. Tarzan ships it since v0.5.662 (user
decision 2026-11-11).

## `--drum-long` (the bit-$01 drum's fall on its longer notes)

The bit-$01 drum block (Monty `$82DE`, Warhawk `$1366`) subtracts one from the
frequency high byte every call while the note's remaining-unit counter sits in
`1 .. W-1`, so a note of `W + 1` units sweeps for `W - 1` units after its first
unit of noise, and a two-unit note not at all. A Goattracker wavetable program
is per instrument, and `_drum_entries` sizes its one sweep from the record's
MEDIAN played length. Monty_on_the_Run's record 1 is played at four rows (G-5,
440 plays) and two (G-6 / G-7, 880 plays): the median is two, the program
carries no sweep, and the original's G-5 fall `3426 -> 3326 -> 3226 -> 3126`
on frames +3..+5 never reached the chip. That was the whole of Monty's voice-2
bend deficit over 40-60, 70-100, 110-120 and 150-180 s (91136 of 445006 bend
lines; `C:/t/monty-voice-2-bend-deficit-mid-tune/finding.md`).

The option puts a `CMD_SETWAVEPTR` on the row after each drum note of three or
more rows whose record's median is shorter than three, into a head holding the
record's gate-off waveform for `multiplier + 1` calls and then a jump into one
shared chain of `CMD_PORTADOWN` steps, entered `(L - 2) * row_calls -
multiplier` entries before its stop (`goatwriter/drum_long.py`). Monty's
frames 2051-2053 then read `3329 / 3229 / 3129`, the original's values. It is
calibrated at `-S2` and above only: the one-call hold is a whole frame at
`-S1`, where Crazy_Comets lost 12 noise frames to a head entered early.

At `-S1` it is planned only where the record carries its own program
(Geoff_Capes_Strongman_Challenge, rows of 3 calls; `tests/test_drum_long_s1.py`).
Since v0.5.703 the head there may replace a next-row `4 00` (`CMD_VIBRATO 0`,
the vibrato damp; the record has no vibrato of its own), and the chain is sized
on the RECORD's own row (`_record_row_calls`) rather than the file's shortest.
Geoff's declined rows fell 16 -> 1 (`--sound` aud .9263 -> .9294, subtune 2
bend .57 -> .71, gate .10 -> .66, nothing printed falling; measured at
7a16cdd, historical). Forced on Gerry_the_Germ (not shipped) it gives
subtune 6's voice 1 the original's `-$0100` falls (bend .44 -> 1.13, the
overshoot being voice 0's `$68` wobble) while subtune 0 slips (bend 1.59 ->
1.94); `tests/test_gerry_the_germ_below_99.py`.

**Per song, off by default.** Measured at 1ee1557 (`-t 180 --presets --sound`,
historical): Monty_on_the_Run bend .88 -> 1.09 (an overshoot, see
`--wobble-copy-depth`), slides 5958 -> 6312, travel .55 -> .69, tie .92 ->
.95, gate 92% -> 94%, aud -.0001 and loud -.0006, both inside noise;
Devils_Galop bend .78 -> .97, travel .65 -> .82, gate .920 -> .937;
International_Karate within noise on every column, so it stays off. Monty and
Devils_Galop ship it (`tests/test_drum_long.py`).

## `--wobble-copy-depth` (a `$68` copy's vibrato sized on its own pitch)

`stored_wave.sweep_depths` sizes a `$68` pattern's extra vibrato depth once
per (pattern, event), on the pattern-wide MAJORITY pitch, and `decode_entry`
hands that depth to every waveform-state copy of the pattern. Monty's opening
B-5 (record 13, `$4141`) shares its pattern with three B-6 plays, so its copy
took the B-6 depth (6 quarter-octaves against an interval of 2000) on B-5's
interval of 1000: half the swing, printed by siddump as 208 small bend lines
(70000 of voice-2 bend over 0-10 s) where the original's `$0540`-a-frame
sweep prints as notes and one bend line. HEAD's file bend of .88 was that
over-bend cancelling the missing drum fall above; with `--drum-long` alone it
reads 1.09.

The option re-sizes a copy that sounds another pitch than the one the depth
was sized on against ITS note's interval (`stored_wave.depth_quarters`) plus
`COPY_DEPTH_EXTRA` quarter-octaves, clamped at `MAX_DEPTH_QUARTERS`, and
clones the note-free pattern after it per carried vibrato index
(`note_passes._wobble_clone`) so each side keeps its own sweep.

**`COPY_DEPTH_EXTRA = 2` is a measured constant, not a derived one** (user,
2026-11-08, with the ladder in view). The B-5 copy's own-pitch depth is 10
quarters; the ladder at 1ee1557, 0-10 s voice-2 bend / file aud: 6 (HEAD +
drum_long) 70000 / .93481; 10 without the clone 38244 / .93480; 10 with it
46244 / .93460; 11 45744 / .93467; 12 (the clamp) 0 / .93480. The player's
own step is a semitone and more, so siddump names each of its steps a note;
only the clamp reproduces that. Per song, off by default: it moves
Monty_on_the_Run alone (bend 1.09 -> .92 on top of `--drum-long`, travel .69
-> 1.05, tie .95 -> .98, no printed column lower by more than its noise), and
Monty ships it (`tests/test_wobble_copy_depth.py`). The original's one-sided
upward sweep (ours is symmetric about B-5) and its 13 `+-0380` lines at frames
451-499 are not reproduced.

## `--regrid` (a row that is not a whole number of play calls)

A Goattracker row is a whole number of play calls, so a player whose row is
384/127 = 3.0236 frames (Auf Wiedersehen Monty, subtune 0) is emitted at 3 and
loses 0.0236 frames every row. Nothing about the music is wrong — `--pace` reads
the ratio as 1.000 over 436 gaps — but the tune runs 0.78% fast and the error
INTEGRATES: 15 frames by 38 seconds, which is where a listener reported voice 2
entering early after a 12-second rest. A voice that never stops is inaudibly
fast; a voice that re-enters is audibly early against the ones that did not.

`effective_frames` already declines the exact row when its denominator exceeds
`MAX_ROW_DENOMINATOR`, and 3 is the best rational approximation to 3.0236 at
every denominator up to 10 — the next candidate, 31/10, is three times worse —
so no tempo can fix this. The flag gives one row in 42 an extra call with
`CMD_SETTEMPO` and takes it back on the next row. See `regrid_tempos` for the
three refusals the schedule makes (row 0 belongs to the subtune's clock, the
restore must stay inside the pattern, and a pattern reached by subtunes with
different clocks is left alone).

**A pair whose row is already carrying a command is MOVED, not dropped**
(`patterns._shifted_regrid_spot`). The budget is debited before rows are
chosen, so a declined pair is a call paid for and never delivered, once per
play of the pattern. The moved pair goes to the nearest row whose own and next
command cells are empty and which does not inherit a running 1XY-4XY (a
`CMD_SETTEMPO` is one-shot and would carry a slide or a tie's `3 00` through
both rows; 0XY is what stops one). Measured at 075a175 + this change, presets,
the 15 `regrid` adopters: 69 declined pairs before (36 on a tie cell), 6
after. 11 files' bytes move, which is exactly the 11 that had a declined pair.
Their whole-orderlist ledger (calls delivered minus owed, subtune 0) goes Monty
-16.5 -> -2.5 and Rikky -22.4 -> -0.4. At `-t 180`, `drift` per 1000 goes
Monty -0.45 -> 0.00, Nemesis -0.33 -> 0.00, Pandora -0.46 -> 0.00,
Sigma_Seven -0.81 -> 0.00, Nineteen -3.02 -> -1.61, Rikky -1.44 -> -0.77 and
Trans-Atlantic -0.33 -> -0.22. Arcade_Classics (a held DIGI file, moved
as a corpus-wide side effect) goes 0.00 -> +0.13. Bangkok, IK_plus and I_Ball do not move
(their moved pairs are outside subtune 0's traced path). Monty's `gate` falls
0.60 -> 0.50 at the harness's lag 5. That is alignment, not damage: the new
build's gate scores 0.70 at lag 7, above the old build's best of 0.66 at
lag 4.

**A pair no clean row can take goes inside a run of identical 1XY/2XY**
(`patterns._slide_covered_regrid_spot`, tried only after the shift finds
nothing). `CMD_SETTEMPO` is one-shot (player.s `mt_tick0_f` never writes
`mt_chnfx`), so over a repeated slide cell it leaves the slide running exactly
as the cell would have set it; rows r-1, r and r+1 must carry the same command
and parameter. Ties (3XY) are excluded: the cell decides whether its note is
retriggered. Of the 7 pairs declined at f75cc7f (Arcade 2, Monty 1, Nineteen 1, Trans-Atlantic 3), the blocking cells are: Nineteen 1
(`1XY` on every row 7-55, so this rule takes it); Trans-Atlantic 3 (a `3 00`
tie on every second row, so no two adjacent rows are free); Monty 1 and Arcade
2 (tie cells; Arcade's free rows sit right behind a tie). Measured on
the 95-file corpus under presets: only Nineteen moves. Its ledger -5.6 -> -4.6
calls, `drift` per 1000 at `-t 180` -1.61 -> -1.46. The tie cases stay open.

**It reaches 17 corpus files and is adopted on 13.** Measured by corpus
byte-hash at f0fd20c: every file converted on its shipped preset with `regrid`
forced False and then True, 89 of 89 converting in both arms, exactly 17 moved.
The four refusals are `BMX_Kidz`, `One_on_One_Jordan_vs_Bird`,
`Powerplay_Hockey_USA_vs_USSR` and `Sanxion` — and they are not one kind of
refusal. BMX_Kidz's drift is `-7.87 -> -7.87`, identical to two decimals: the
compensation does not reach that file's phase error at all, so there is no
measured decision to record. The other three are damaged, which is the
incompatibility below.

**Sanxion adopts it since v0.5.553**, and the refusal above is historical:
it was measured while Sanxion's preset carried `no_test_restart`, which it no
longer does. At f28b063 under presets, `-t 180 --sound`, regrid off -> on:
`melody` 1.00 -> 1.00 (4511 attacks on both sides, the original's 4511),
`drift` per 1000 -9.17 -> -0.13 (`--pace` median -9.17 -> -0.33), `gate`
.347 -> .375, `wave` .690 -> .727, `adsr_exact` .800 -> .878, `aud` .860 ->
.870, `loud` .895 -> .898, `length_delta` -2.98 -> -0.48 s.
The cost: `regrid_tempos` runs in `convert`, before `build_sng`'s
attack-hold pass, so its pairs take the command column on 4 of Sanxion's 51
short notes, which then lose the held attack pointer
(`tests/test_attack_hold_row0.py` pins both counts).

**Through v0.5.511 it could not reach a multispeed file at all**, whatever
the flag said. `convert` compared `effective_frames` (frames per row) with the
subtune's tempo value (CALLS per row, frames x multiplier), and the two are the
same number only at `-S1`. All 17 reached files above and all 15 shipped
`regrid: true` songs are `-S1`, which is why nobody saw it. The comparison is
now `regrid_deficits` in `convert.py`, in frames on both sides. Corpus
byte-hash on the staged tree after 8586101: under presets **0 of 89 move**.
With `regrid` forced on, 4 more files are reached, all `-S2`: `Delta`,
`Dragons_Lair_Part_II`, `Ricochet` and `Star_Paws`.

Star_Paws is the file that found it. Its player freezes the speed counter one
frame in 128 (`DEC $B712 / BPL / LDA #$7F / STA $B712 / JMP $B06B`), so its
row is 256/127 frames. Without regrid it ran one frame in 128 fast.
`tests/test_regrid_multispeed.py` pins the fix. Star_Paws A/B at `-t 180`,
regrid off -> on:

- `drift`: -7.81 -> -1.83 per 1000
- `melody`: 99.6 -> 99.9
- `wave`: 66.7 -> 69.7
- `tie_orig_only_firstwave`: 1369 -> 757

Ricochet reads drift -7.81 -> 0.00. Delta and Dragons_Lair_Part_II move bytes
and no column at all, because their compensation lands in subtunes other than
the one measured. Adopting the flag for any of these files is a separate
`presets.json` decision.
**Delta adopts it since v0.5.555.** Measured at 2a13c5f under presets,
`-t 180 --sound`, regrid off -> on. Subtune 8: `drift` per 1000 -25.0 -> 0.0,
`gate` .047 -> .400, `wave` .956 -> .976, `aud` .922 -> .955, `loud` .958 ->
.968, melody 1.00 both (55 attacks a side), `depth` .615 -> .598. The default
subtune (11) is unchanged to four decimals, apart from `aud` -.0002.

**`--regrid-full-debt` (`regrid_full_debt`) pays the debt the budget loses.**
Measured at 6e467ff with `regrid` forced, Star_Paws' subtune 0 owes 147.28
calls a pass and `--regrid` delivered 124. Two leaks account for the 23.3
calls, every one of them: 16.4 + 9 - 4, plus 1.9 left in the accumulator at
the end of the pass. (1) The budget walk
reads a packed orderlist repeat `$D0+n, P` as ONE play of P. Nine `$D2`/`$D3`
runs hold 34 of voice 0's 96 plays, so it counted 4155 of 4676 rows (16.4
calls never charged). It also debited pattern 15's bought rows for one play
where three fire (4 calls over). (2) A bought row the writer cannot place is
debited anyway: pattern 29 bought 6 with one free pair, and patterns 58, 61, 62
and 64 have a command column full of `3 00` tie cells (9 calls). With the flag,
the walk expands repeats (`patterns._regrid_order`) and the budget charges only
the rows the writer's own placement (`patterns._regrid_spots`, on a copy)
actually writes. An unplaceable row's debt now carries forward to the next
exclusive pattern. Star_Paws `-t 180`, regrid -> regrid + full debt (sha
66fbd7dea3fb -> 9b6c41746706):

- delivered per pass: 124 -> 147 of 147.28 calls; rows written 68 -> 89
- `drift`: -1.57 -> -0.21 per 1000; `drift_total` -14.1 -> -1.9 frames;
  `drift_mad` 2.26 -> 0.75
- attacks 2805 -> 2803 (original 2803); `melody` 99.92 -> 99.96;
  `wave` 68.8 -> 71.2; `adsr` 83.3 -> 88.9;
  `tie_orig_only_firstwave` 847 -> 440; `gate` 33.4 -> 33.1
- index-paired attack offset (voices 2 and 3): minimum -17 -> -10 frames,
  end of window -11 -> -1

The -10 that remains is structural. Voice 0 plays patterns 57-64 31 times in
a row (plays 47-77), and none of them has a clean command pair: every row
carries a `3 00` tie cell, or the one free pair inherits row 0's. The debt
those plays raise is paid by pattern 65 straight after (22 rows). It is **off by default** because
both corrections also move ten `-S1` files that ship `regrid` (Arcade_Classics,
Auf_Wiedersehen_Monty, Bangkok_Knights, IK_plus, I_Ball, Nemesis_the_Warlock,
Nineteen, One_on_One_Jordan_vs_Bird, Pandora,
Trans-Atlantic_Balloon_Challenge). Each of those adoptions was measured under
the old budget, so each must be re-measured before it changes. With the flag
off, the corpus byte-hash moves 0 of 89 under presets and 0 of 89 with `regrid`
forced. `tests/test_regrid_full_debt.py` pins both budgets.

**Adopted on Pandora, IK_plus and Nineteen since v0.5.564**
(`adopt-regrid-full-debt-regrid-per-play`, with the IK_plus and Nineteen
candidates of `regrid-full-debt-adopter-census`), re-taken at fde80d0, `-t 180`
`--sound`, shipped -> `+ regrid_full_debt`:

| file | drift/1000 | onset_timing | gate | wave | adsr | aud | costs |
|---|---|---|---|---|---|---|---|
| Pandora | 0.00 / 0.00 | .012 -> .531 | .346 -> .620 | .722 -> .850 | .928 -> .953 | .901 -> .923 | sequence -.0004, travel .886 -> .881 |
| IK_plus | 0.91 -> 0.21 | .210 -> .315 | .431 -> .486 | .587 -> .589 | .758 -> .761 | .860 -> .860 | depth .939 -> .938 |
| Nineteen | -1.46 -> 0.00 | .193 -> .242 | .492 -> .600 | .477 -> .569 | .721 -> .842 | .862 -> .882 | melody -.0001 |

`regrid_per_play` gives Pandora the same bytes. Bangkok_Knights stays on the
shipped budget: `regrid_full_debt` trades its drift 0.62 -> 2.58 for onset
timing, which is the user's call.

**`--regrid-per-play` (`regrid_per_play`) debits each row at the play that
delivers it.** Both budgets above charge a pattern for all of its plays at the
visit that buys a row. A pattern's bytes are global, so the walk's timeline is
not the song's. A count raised on a later visit also fires at the earlier
plays, so the conversion runs late until the debt catches up. Measured at
39b5de2 under presets with `regrid_full_debt` (calls delivered minus owed,
voice 0, one pass), the late peak is Bangkok_Knights +16.90, Nineteen +5.27 and
Auf_Wiedersehen_Monty +2.46. With the flag, every play is one ledger
(`patterns._regrid_per_play`). A count may rise only by what keeps that ledger
at or below zero at every play boundary from the pattern's first play on. The
flag implies `--regrid-full-debt`'s walk. The forward pass is greedy, and
that used to cost some files their debt: Star_Paws (`regrid` forced) was paid
135 of 147.28 calls a pass, against 147 under `--regrid-full-debt`, because its
patterns 33-38 play twice in a row and pattern 33's second play left the others
no room. Where the pass ends a call or more short, a repair now lowers one
pattern and re-spends its room on the others, keeping the ledger at or below
zero, and stops once the end is within a call. Star_Paws is paid 147 of 147.28.
Files the pass already pays within a call are byte for byte as before. With
`regrid` and the flag forced, the repair moves 9 of 95 corpus files (After_8,
Bangkok_Knights, I_Ball, IK_plus, Nineteen, Sanxion, Star_Paws,
Trans-Atlantic_Balloon_Challenge, Wiz) and none under presets
(`tests/test_regrid_per_play_repair.py`). The table below was taken BEFORE the
repair, so its N column is historical for those rows. On the 15 files that ship
`regrid`, `-t 180`, S shipped / F `+ regrid_full_debt` / N `+ regrid_per_play`
(39b5de2):

| file | drift/1000 S / F / N | gate S / F / N | wave S / F / N |
|---|---|---|---|
| After_8 | 0.00 / 0.00 / 0.00 | 54.5 / 54.5 / 59.5 | 94.3 / 94.3 / 95.9 |
| Arcade_Classics | 0.13 / 0.00 / 0.21 | 51.4 / 56.6 / 68.0 | 73.5 / 74.8 / 76.8 |
| Auf_Wiedersehen_Monty | 0.00 / 0.00 / 0.00 | 59.3 / 59.3 / 73.3 | 84.2 / 84.2 / 89.3 |
| Bangkok_Knights | 0.62 / 2.58 / 0.00 | 50.2 / 67.0 / 78.1 | 51.6 / 59.8 / 68.9 |
| I_Ball | 3.06 / 0.00 / -0.49 | 39.3 / 40.6 / 44.5 | 55.9 / 60.9 / 60.9 |
| IK_plus | 0.91 / 0.21 / 0.39 | 43.1 / 48.6 / 56.5 | 58.7 / 58.9 / 59.2 |
| Nemesis_the_Warlock | 0.00 / 0.00 / 0.00 | 28.8 / 27.6 / 29.6 | 85.2 / 81.3 / 85.5 |
| Nineteen | -1.61 / 0.00 / 0.00 | 48.5 / 60.1 / 63.4 | 48.2 / 57.0 / 62.9 |
| One_on_One_Jordan_vs_Bird | 1.56 / 0.44 / 0.00 | 39.0 / 41.6 / 53.3 | 81.0 / 80.7 / 86.1 |
| Pandora | 0.00 / 0.00 / 0.00 | 34.6 / 62.0 / 62.0 | 72.2 / 85.0 / 85.0 |
| Powerplay_Hockey_USA_vs_USSR | 0.99 / 0.99 / 1.09 | 46.3 / 46.3 / 45.2 | 95.3 / 95.3 / 95.4 |
| Rikky | -0.77 / -0.77 / -0.64 | 46.9 / 46.9 / 46.9 | 95.1 / 95.1 / 95.2 |
| Sigma_Seven | 0.00 / 0.00 / 0.00 | 26.4 / 26.4 / 50.5 | 88.2 / 88.2 / 89.6 |
| Trans-Atlantic_Balloon_Challenge | -0.22 / -0.22 / 0.00 | 65.2 / 65.2 / 58.0 | 78.4 / 78.4 / 78.6 |
| Wiz | -0.24 / -0.24 / -0.58 | 22.6 / 22.6 / 25.0 | 78.6 / 78.6 / 77.7 |

`melody` moves at most 0.18pp (Arcade_Classics) from S to N. Against S, `drift`
is better on seven files, worse on three (Arcade_Classics, Powerplay, Wiz) and
level on five. Against F it is better on four and worse on five. `gate` is up
on 12 of 15 against S and down on two (Powerplay, Trans-Atlantic). The flag is
**off by default** and adopted per song like `regrid`. With it off, the corpus
byte-hash moves 0 of 89 under presets. Forced on, it moves exactly the 15 files
that ship `regrid`. `tests/test_regrid_per_play.py` pins it.

**`--regrid-prepay CALLS` (`regrid_prepay`) lets that ledger run ahead.**
`--regrid-per-play` keeps the ledger at or below zero, which is one-sided, and
the one side costs two things (Star_Paws, `regrid` forced, `-t 180`, measured
at 82d60ac).

1. *The song sits early.* A ledger that is never late is early on average, and
   the frame-aligned columns read it as a constant offset: the median
   `onset_timing_offset` is -1 under `--regrid-full-debt` and under
   `--regrid-per-play`, and `otime` reads 11.6 and 19.1 against 19.5 with no
   `regrid` at all.
2. *The trough.* The residual -10 frames that `--regrid-full-debt` left are
   structural, and `--regrid-per-play` makes them -12. Voice 0 plays patterns
   57-64 for 31 plays in a row (plays 47-77), and not one has a free command
   pair: every row carries a `3 00` tie cell or the one free pair inherits row
   0's (and pattern 60 is also played by voice 1, so it is not exclusive). The
   stretch raises 16.6 calls of debt that nothing in it can pay, and pattern 65
   pays 22 rows at once right after. (Patterns 46-48 at plays 79-83 are shared
   and buy nothing either: a second, shallower dive.) Ledger, calls delivered minus owed: -23.8 at the
   bottom under per-play, -19.8 under full debt.

The option sets the ledger's ceiling to `CALLS` instead of 0, at every play
boundary but the last, so one pass never delivers more than it owes (a looped
song would integrate the surplus). And when the deepest trough is more than
`CALLS` below zero it **prepays it**: the ceiling is lifted by `x` over plays
`a` through the trough's recovery, over a bounded grid of `a` (the first play
of an exclusive pattern before the trough) and `x`, and the pair that leaves
the fewest rows away from `CALLS` wins (ties to the later window, then the
smaller lift). This repeats for up to four troughs. A row bought in a pattern
raises the ledger at every play after it, so a lift over the trough alone buys
nothing: the exclusive patterns in front of the stretch that can place rows
(26, first played at play 35, and 29 at play 46 with one free pair) are 12
plays or fewer before it, and the lift has to cover the way from them. Star_Paws, `regrid` forced, `-t 180`:

| | full debt | per-play | prepay 1 | prepay 2 |
|---|---|---|---|---|
| ledger min / max (calls) | -19.8 / +1.3 | -23.8 / 0 | -14.8 / +7.3 | -14.8 / +7.3 |
| index-paired attack offset, frames | -10 / 0 | -12 / +1 | -7 / +3 | -7 / +3 |
| `drift` per 1000 | -0.21 | -0.31 | 0.00 | 0.00 |
| `drift_total` frames | -1.9 | -2.8 | 0.0 | 0.0 |
| `melody` | 99.96 | 99.96 | 99.96 | 99.96 |
| `wave` | 71.2 | 71.6 | 78.6 | 78.2 |
| `adsr` | 88.9 | 88.8 | 93.8 | 93.8 |
| `gate` | 33.1 | 37.9 | 47.5 | 47.6 |
| `otime` | 11.6 | 19.1 | 41.6 | 39.9 |
| `hold` | 90.9 | 90.9 | 72.7 | 72.7 |

The residual is **halved, not removed**, and the table says why: no pattern
before the stretch has room for more, so the trough bottoms at -14.8 whatever
`CALLS` is. `hold` falls from 10 of 11 instruments to 8 (two instruments' modal
hold lands a frame off at the new phase); nothing else in the table moves the
wrong way. **This is not a general win and is never a default.** Forced on the
21 files `--regrid` reaches (`regrid_prepay: 1` against `--regrid-per-play`,
`-t 180`), `otime` is up on seven (Arcade_Classics, BMX_Kidz, Bangkok_Knights,
Ricochet, Sigma_Seven, Star_Paws, Wiz), down on twelve (Rikky 70.9 -> 12.9 and
Auf_Wiedersehen_Monty 41.9 -> 6.8 among them) and level on two; `wave` is up on
seven and down on twelve; `melody` moves at most 0.2pp; and `drift` moves the
wrong way on Sanxion (0.00 -> 0.79), Sigma_Seven (0.00 -> 0.42) and Wiz
(-0.53 -> 1.21). A ceiling above zero moves
the whole song later by the same amount, and whether the harness's estimated
`startup_lag` agrees is a property of the file. So it is hand-adopted per song
like `regrid`. Star_Paws was the first candidate (`regrid`, `regrid_prepay: 1`,
~0.3 s of search). **Bangkok_Knights adopts `regrid_prepay: 1`** (user
decision 2026-11-01): its outer gate reload stalls the row counter, and
`regrid` paid that debt only through voice-0-exclusive patterns. Forced A/B
at f3d8987 (-t 180 --presets --sound): drift .62 -> 0.00, adsr 69 -> 81,
gate 51 -> 77, aud 87 -> 90, loud 90 -> 93; `noise` 5137 -> 5134 and `pul`
12603 -> 12586 fall, melody .9688 -> .9679 unprinted. The corpus byte-hash
moves only Bangkok_Knights.

An earlier form of this option, a single ceiling over the whole pass, was
tried first. A small one centres the song better than the windowed form does
(Star_Paws, ceiling 2: `wave` 80.0, `gate` 49.0, `otime` 48.6, `drift` -0.28)
and leaves the trough where it was (about -11 frames). A large one is refuted
as a way to reach the trough: ceilings 8, 10 and 12 took it to -17, -15 and -13
calls and put the whole song 4 to 7 frames late, and `gate` fell to 28.8, 24.5
and 22.0 against 37.9 per-play (`wave` 71.3, 70.0, 68.9 against 71.6). The
windowed form is what the table measures. Off by default; the corpus byte-hash moves 0 of 89 under presets, 0 of
89 with `regrid` forced and 0 of 89 with `regrid` and `--regrid-per-play`
forced (the refactor is byte for byte at `CALLS` 0), and exactly the 21 reached
files when prepay is forced. `tests/test_regrid_prepay.py` pins it.

**`--regrid-park` (`regrid_park`) pays the trough through another voice.**
`CMD_SETTEMPO` under `$80` lengthens a row for all three channels, so a pair
written in *any* voice's pattern pays voice 0's debt. `--regrid` writes only
into voice 0's exclusive patterns because that is where the debt is raised, but
it is not the only place that can pay it. A voice whose orderlist is one
pattern looped forever fires every pair in it once per loop, evenly, whatever
voice 0 is playing, so it pays a steady `n / L` calls a row and has no trough
to dive into. Star_Paws' voice 1 is exactly that: orderlist `$F0 00 $FF 00`,
pattern 0, 65 rows. Voice 0 owes 0.0315 calls a row at `-S2`, which is 2.047
calls over the loop, and two pairs in the loop deliver 2. The option clones
the pattern for that track (subtune 2's voice 1 plays pattern 0 too, on its
own clock), writes the largest `n` that does not exceed the debt, and hands
`--regrid`'s budget what is left: 0.0007 calls a row, 3.4 calls a pass, which
voice 0's free command pairs pay without a run of plays to find. Of two
looping voices the one that takes more pairs wins. Star_Paws, `regrid` forced,
`-t 180`, measured at 5c5e0c0:

| | none | per-play | prepay 1 | park + per-play | park alone |
|---|---|---|---|---|---|
| index-paired attack offset, frames | | -12 / +1 | -7 / +3 | -1 / +1 | -1 / 0 |
| `drift` per 1000 | -7.81 | -0.31 | 0.00 | 0.00 | 0.00 |
| `melody` | 99.62 | 99.96 | 99.96 | 99.96 | 99.96 |
| `wave` | 66.7 | 71.6 | 78.6 | 78.9 | 76.0 |
| `adsr` | 74.9 | 88.8 | 93.8 | 95.1 | 94.7 |
| `gate` | 27.0 | 37.9 | 47.5 | 60.4 | 58.2 |
| `tie_agreement` | 52.1 | 57.9 | 64.9 | 68.0 | 64.9 |
| `otime` | 19.5 | 19.1 | 41.6 | 42.4 | 31.5 |
| `hold`, instruments matched | 0 of 11 | 10 of 11 | 8 of 11 | 7 of 11 | 8 of 11 |

(The `none` column is the shipped preset, no `regrid`; its offset was not
taken, the song having drifted 70 frames by the end.) The residual -10 frames
the trough left are paid, not halved: the offset is within a frame of zero,
which is `startup_lag`'s own resolution. `hold` is the one column that goes the wrong way,
10 of 11 instruments to 7, the same cost `--regrid-prepay` pays (8): two or
three instruments' modal hold lands a frame off at the new phase. That is why
the option is **per song and never a default**, and why it composes with
`--regrid-per-play` or stands alone, the remainder being small either way.

It acts on exactly the files with such a loop long enough to take one whole
call: of the 21 files `--regrid` reaches, Star_Paws and Ricochet (a held DIGI
file, so not measured further). One_on_One's voice 2 loops 17 rows, which owes
0.5 calls, and is left alone. Off by default; the corpus byte-hash moves 0 of
89 under presets, 0 of 89 with `regrid` forced and 0 of 89 with `regrid` and
`--regrid-per-play` forced. `tests/test_regrid_park.py` pins it. Adopting it
for Star_Paws (`regrid`, `regrid_park`, with or without `regrid_per_play`) is a
`presets.json` decision, like `regrid` itself.

**`--regrid-park-shift ROWS` (`regrid_park_shift`) rotates the parked pairs.**
The park spreads its pairs evenly over the loop, so which rows run long is
fixed by the loop's length, not by the music. The original's extra frame comes
off a free-running counter, and on Star_Paws the even rows put the 64/65-frame
split of the `$0AA9` lead notes (voice 0, 125-144 s) on the wrong notes: the
instrument's modal held length flips from 64 frames to 32 and `hold` loses it.
A shift of 16 rows reproduces the original's slot sequence note for note over
85-165 s; shifts 13-19 all give `hold` 11 of 11, 43-50 give 10, 0 gives 9. A
static rotation cannot align a free-running counter over the whole song, so the
value is measured per song. Star_Paws ships `regrid_park` with shift 16,
measured at aa7614c (`-t 180 --presets --sound`): `aud` .9238 -> .9388, `hold`
91% -> 100%; `pspan` .9895 -> .9803 and `travel` .4512 -> .4382 fall, and are
the park's own (identical at shifts 0, 16 and 46). 0 is the even spread, and
no other file sets it. `tests/test_regrid_park.py` pins it.

**`--regrid-unshare-rest` (`regrid_unshare_rest`) gives voice 0 its own rest.**
`--regrid` writes only into patterns voice 0 alone plays, so a rest-only pattern
all three voices open on pays nothing. Nineteen's voice 0 plays shared pattern 0
(32 rows) for 21 s; the original's 3.0268-frame row accrues about 9 frames in
that time, ours delivers none, and the next exclusive pattern repays it in one
24-call burst (attack lag ours-original 6 -> -3 -> +6 frames against one global
audio lag). The option repoints voice 0's orderlist at a private copy of each
such rest-only pattern, which the budget can then pay into; the shared one and
the other voices are untouched, a pattern carrying a note is never copied, and
`patterns.MAX_PATTERNS` is respected. Nineteen ships it, measured at aa7614c:
`aud` .8885 -> .8996; the printed `slides`, `bend` and `sync` falls are one
over-long note now matching the original and one spurious bend removed. Off by
default and on for Nineteen only; `tests/test_regrid_unshare_rest.py` pins both.

**`--regrid-floored` (`regrid_floored`) pays an exact row the multiplier does not
carry.** `regrid` pays a row `effective_frames` DECLINED (a denominator over
`MAX_ROW_DENOMINATOR`). A row it ACCEPTED, p/q frames with q small, is p calls
only at a multiplier q divides; the file has ONE `-S`, chosen by its start
subtune, so another subtune's row is floored by `tempo_command_value`.
Knucklebusters.sid packs at `-S3` (start subtune 1: 7/3 frames, tempo 7 exactly).
Its subtune 2 runs the same player with an outer counter of 16, a row of
2 * 17/16 = 17/8 frames = 6.375 calls at `-S3`, emitted as 6: a row of exactly
2.0 frames against the original's 2.125, so 1360 rows in 2720 frames where the
original has 1280 (a 6502 emulation of the file: gaps 2 x 1119, 3 x 160) --
`drift` -58.82 per 1000 (exactly -1/17), `len` -3.1 s, every edge 160 frames
early at the end. The flag makes `regrid_deficits` owe the dropped 0.375 call.
Measured at 64c8265 + this change, `-a 2 -t 180 --sound`, shipped -> `regrid` +
`regrid_floored`: `drift` -58.82 -> 0.00, `len` -3.10 -> +0.10 s, `gate` .490 ->
.901, `wave` .833 -> .932, `adsr_exact` .809 -> .996, `aud` .895 -> .948,
`loud` .938 -> .988, `otime` .277 -> .755, `hold` 29% -> 43%, `--pace` ours /
theirs .941 -> 1.000; `heard.py` instr .301 -> .832 (301 missing and 301
invented notes -> 0); `melody` 1.00 both. `depth` .553 -> .543 and `sync`
.675 -> .673 fall (the first is the printed one).
**Per song, off by default, and not adopted anywhere.** The same arithmetic reaches
nine corpus files with `regrid` forced and moves, among the four that ship it,
Auf_Wiedersehen_Monty (subtunes 5, 7, 11: `drift` -111 -> 0 on 5 and 7), Delta
(2, 10), Star_Paws and Wiz -- and there it is not a gain across the board:
Star_Paws subtune 1 melody .944 -> .909, Wiz subtune 2 `drift` -111.1 -> -110.8
(nothing paid) with `otime` .57 -> .05. Shipped presets are byte-identical with
the flag off (89 of 89 converted, 0 moved). `tests/test_regrid_floored_row.py` pins
the arithmetic and the Knucklebusters bytes.

**`--regrid-phase` (`regrid_phase`) puts the extra frame on the rows the original
puts it on.** `--regrid` keeps the RATE of a fractional row and gives up its
PHASE: the pairs are spread evenly per pattern, and a pattern played at four
different phases needs four different pairs. IK_plus' extra frame comes off a
free-running outer counter (113 calls; `$E056`), so which row takes it is
fixed by the two counters' power-on values. `goatwriter.step_durations`
emulates the pair from the file image -- it lands on 539 of 539 voice-0 and
975 of 975 voice-1 attacks of a 180 s siddump of the original, frame for
frame -- and `patterns.regrid_phase_tempos` walks voice 0's orderlist play by
play, giving every play that has a lengthened row its own CLONE of the pattern
with the pair on that row (or on the nearest clean pair), sharing a clone
between plays that agree and unrolling a `$Dn` repeat only where its plays
differ. Needs `regrid`. Measured on IK_plus at 5b64289 (`-t 180 --sound`, with
`sfx_drum` and `sfx_drum_stage` on beside it): the first pass's rows start on
the original's frame 21.2% -> 99.4% of the time (drift up to 30 frames -> 1),
every attack of all three voices lands at one lag, and `gate` 58% -> 100%,
`onset` 75% -> 88%, `wave` 65% -> 84%, `tiefr` 18% -> 40%, `aud` .872 -> .907,
at 50 -> 133 patterns. **44 of the 89 corpus files read a schedule and one
(IK_plus) has been checked against a trace**; `--regrid-phase` forced moves 14
of them, none of which has been measured. Off by default, per song.
**Wiz and Sanxion ship it** (measured at 64c8265, `-t 180 --presets --sound`): the
schedule lands on 673/673, 559/559 and 420/420 Wiz attacks and 442/442, 827/827 and
1238/1238 Sanxion attacks of a siddump of the original, rows start on its frame
19.1% -> 99.9% (Wiz) and 0.9% -> 99.3% (Sanxion), `gate` 18% -> 56% and 42% -> 93%,
`instr` .630 -> .854 and .717 -> .929. Wiz has three subtunes, so the gate in
`convert` reads the schedule for subtune 0 whatever the subtune count
(`tests/test_regrid_phase_wiz_sanxion.py`).
**A lengthened row on a pattern too short for a pair is carried to the next play,
not dropped.** I_Ball joins its sections through pattern 8, one musical row long,
and the schedule lengthens that row 3 times in the first pass (rows 895, 2239,
3135). A pair needs a pattern of 4 or more rows, so those were dropped without a
count and the rows' starts walked 0 -> -3 frames from the original's (18.2%
exact, `regrid_phase` forced, cb2d3e3, `-t 180`). `regrid_phase_tempos` now asks
the next play for the row, at the first row the guards allow (row 1, one row of
transient): 99.6% exact, never more than 1 frame off (`tests/test_regrid_phase_short_pattern.py`).
**I_Ball ships it** (`-t 180 --presets --sound`): `wave` .604 -> .896, `gate`
.408 -> .815, `otime` .130 -> .993, `drift` 0.00 -> 0.00, `aud` .859 -> .867.
No other corpus file's bytes move.

**`--regrid-phase-passes` (`regrid_phase_passes`) gives each later pass its own long
rows** (v0.5.754, `h2g/regrid_passes.py`). The player's outer counter runs free over
the restart, so where its period does not divide the loop every pass takes its long
rows elsewhere: Pandora's 1856-row loop against a 28-row period closes after 7
passes. This writes voice 0's loop out once per pass, as far as 254 orderlist
entries and 208 patterns allow. Needs `--regrid-phase` and GTS5. Pandora,
Trans-Atlantic_Balloon_Challenge and Nineteen ship it. Nineteen (since v0.5.755) goes
from 600 s `aud` .9315 to .9399; the .0004 it loses at 180 s, where every register
column is unchanged, is inside the .0010 that storing the same patterns in another
order moves it (`tests/test_regrid_phase_passes.py`). Beside
`--phase-split-over-passes` the passes come first: both spend the same orderlist
entries and patterns, and a pass is not given up for a lap
(`tests/test_pitch_pair_beside_regrid_passes.py`).

**Bangkok_Knights, Sigma_Seven, Nemesis_the_Warlock and Trans-Atlantic_Balloon_Challenge
ship it** (measured at cb2d3e3, `-t 180 --presets --sound`): the same schedule lands on
every voice-0 and voice-1 attack of each (Bangkok 364/364, 765/765; Sigma 81/81, 87/87;
Nemesis 209/209, 227/227; Trans-Atlantic 256/256 on voice 0), rows start on the original's
frame 11.3% -> 99.8%, 18.1% -> 99.5%, 17.7% -> 99.6% and 24.6% -> 72.8%, `wave` .568 -> .859,
.916 -> .995, .873 -> .983 and .833 -> .929. Trans-Atlantic stops at 72.8% because 5
lengthened rows find no free command column (`5 skipped` in the log) and each leaves a
permanent frame of debt. Forced, the option LOWERS Nineteen (`wave` .771 -> .740)
and Auf_Wiedersehen_Monty (with the
single-subtune guard relaxed the walk drifts to -52 frames), so those stay off.
`tests/test_regrid_phase_onset_jitter.py` pins the four.

**With `regrid_park`, and above one call a frame** (v0.5.750). Where voice 2 or 3
loops one pattern, that voice's orderlist carries every long row, for as many
loops as the loop and the schedule take to come round together
(`patterns._regrid_phase_park`). Star_Paws ships it: 127 loops of 64 rows. Its
`first_rows`, `regrid_full_debt`, `regrid_per_play` and `regrid_park_shift` keys
then have no effect. `tests/test_regrid_phase_park.py`.

**Past the pattern budget the clock comes first** (v0.5.750). Where the clones
pass 208 patterns, one clone of each pattern nothing plays any more is written
over it (`patterns._regrid_reuse`). `tests/test_regrid_budget.py`.

**`--first-rows` (`first_rows`) gives the first rows the lengths the original's
gate gives them.** A JMP-form outer gate (`call_phase.jmp_gate`) counts down from
the byte the file holds, so until its first underflow the rows are not the
cycle's rows. Star_Paws (cell `$06`, reload 127): the call skipped on the 7th
call lands in its third row, 3 frames where every other row is 2, so voice 1
attacks at 1, 10, 18, 26 where ours (lead removed) were 1, 9, 17, 25.
Knucklebusters subtune 0 (cell `$03`, reload 1): fetches on 1, 6, 12, 18 -- its
first row is 5 frames where the rest are 6. `startup_lag` takes the lead from
the FIRST attack, so both were scored a frame off their own steady lag. The
three cells are read off the init run (`arpeggio._init_cells`), the fetch
frames walked by `jmp_gate_ticks` (which lands on the first 40 notes of
Star_Paws voice 1 and on `siddump -w` of both gates' cells), and the first
pattern's play gets a clone with `CMD_SETTEMPO` `row + delta` on the row and
the steady tempo on the row after (`patterns.first_rows_tempos`). Only the
rows up to the first underflow's are touched: the later skips of a long gate
are the rate `skip_gate` and `regrid` already pay for, and a subtune whose
tempo is neither the gate's exact average nor paid by `regrid` is left alone
(Knucklebusters subtune 2 lost `wave` .833 -> .656 with its correct first row
in front of an unpaid 6% rate error). Measured at 64c8265 (`-t 180 --presets
--sound`, the option on for those two files only): Star_Paws `wave` .768 ->
.934, `onset` .188 -> .805, `gate` .647 -> .798, `ctrl` .694 -> .851, `tiefr`
66% -> 83%, `adsr` 94% -> 98%; Knucklebusters_1 `wave` .847 -> .998, `onset`
.003 -> 1.000, `hold` 89% -> 100%, `ctrl` 79% -> 100%, `gate` 82% -> 87%. Star_Paws'
`aud` .940 -> .925 and `loud` .982 -> .973 fall: both are scored at the whole-frame
prior `0.02 * startup_lag`, and the packed song's notes sit half a frame off a
frame boundary (odd call of a 2-call frame), so the prior was 0.4 frame off
before and 0.6 after; scored at its best prior (60 s prefix) each reads .9409 / .9808
before and .9409 / .9804 after. Off by default and per song: Knucklebusters_1 ships it.
Star_Paws was kept off for the `aud`/`loud` fall above until v0.5.700: after the
sub-frame `aud` alignment of v0.5.686 the fall no longer reproduces (re-measured
at ec0e6f6, `-t 180 --presets --sound`: `otime` 19% -> 80%, `wave` 77% -> 93%,
`gate` 65% -> 80%, `aud` .9395 -> .9400, `loud` .9814 -> .9816, no printed
column falling), and it ships it too (`tests/test_presets_below_99_round17.py`).
Forced on it also
moves Auf_Wiedersehen_Monty, Delta, Kings_of_the_Beach_ingame, Nineteen,
Sigma_Seven, Trans-Atlantic_Balloon_Challenge and Wiz, none measured.
`tests/test_first_rows.py` pins it.

**`--drum-held` (`drum_held`) keeps a drum note's noise for the frame the
outer gate withholds.** Measured on the originals at `-m1` over 120 s: a drum
note whose gate rises on frame s keeps its noise 2 frames exactly when call
s+3 is the call the outer gate withholds, else 1 (Spellbound 742/742, Warhawk
605/605, Proteus 735/735). The option points each held note's row at a copy of
its wave program with the noise doubled (`goatwriter/drum_held.py`). A program
that stops (`FF:00`) gets the noise appended; since v0.5.667 a looping tail
gets it IN PLACE of the tail's first one-call row, so the call count up to the
jump is unchanged (appending it put the loop entry a frame late for good), and
only where the first two tail rows are plain waveform rows and the record's
top-note row is not pinned by the past-table split. Off by default; shipped on
Spellbound, Warhawk and Proteus at v0.5.666 (wave .984->.990, .985->.987,
.985->.986, no printed column falling); the looping tails took them to .992,
.989 and .988 at v0.5.667. **Speed gates of 2 and 3.** At a gate of 3 the
noise is two frames and three where call s+2 or s+3 is withheld (Bump_Set_Spike
346/346 and 703/703 plain, Thrust 239/239 at s+3; International_Karate's
unit of four calls WITHOUT a withheld call between reads two, so the rule is
the withheld call, not the unit's length). Its programs (`overlay_key`) are
not the doubled-noise copies: a program that stops gets the frame put IN
before the pulse row (its drum sweep starts a frame later on a held note, as
the original's does), a looping one has the noise written over the rows
that start inside the window `[noise start, noise start + gate x multiplier)`
with the loop's timeline untouched. A note whose row a tempo-duty or phase
split renames takes the clone's program. Not reached: Thrust (wavetable
full), notes whose orderlist repeat visits land on different clock residues
(the orderlist is laid before this pass; counted as `visits disagree` in the
log).

**`--sfx-drum-stage` (`sfx_drum_stage`) holds the attack waveform a bit-$04
record sets after the drum's hit.** IK_plus' pulse+drum records read
`41 81 81 40` in the original (the hit on frame 1, the stage's second frame on
frame 2 at the played note), where the sfx drum wrote `41 81 41 40`: 1274 of
1487 voice-2 noise runs are two frames and every one of ours was one, so `nrun`
fell 100% -> 75% with the drum on. The stage frames go in the prologue the loop
skips (once per note, as the `$40` pitch does). Needs `sfx_drum`; off by
default and per song, because forced it also moves Pandora (wave +0.3pp,
`aud` -0.0001, measured). `tests/test_sfx_drum_stage.py` pins both.

**`--phase-split-over-passes` (`phase_split_over_passes`) runs bit $10's
per-note phase clones where a pass would stand down for them.** The bit-$10
phase cell is global and a wavetable restarts at every note, so a record's
notes attacking in more than one state of the cell need one clone per state
(`pitch_seq_phase_split_plan`). On the outer-gated clocks the plan is declined
wherever the entry-instrument split or the free-note respell has work
(`build._phase_split_displaces_passes`: both stand down beside any phase
split), so those files play one majority phase per record: I_Ball's row is the
counter's period, three frames, so every fetch reads the same state until the
outer gate's 112-call skip moves the grid off it; Shockway_Rider's row is two
frames against the same period and its first eight fetches read all three
states (`2 0 0 1 1 2 2 0`). The option removes the check, and the free-note
respell then runs BESIDE the split: the split's clones are records of their
own by the time it runs (their instrument columns are written first), so each
is handed the start and pulse pointer of its record, and the respell takes the
same rows, variants and declines it takes with the split off
(`beside_phase` in `build._build_sng`; `note_passes._free_note_variants`'
pulse-only test reads a clone as its record). The entry-instrument split
does not run beside a phase split unless `--pitch-tie-phase` is set too. Measured at v0.5.668 (2036237),
`-t 180 --sound`, forced on Shockway_Rider, Saboteur_II and Pandora: `pulse_phase`
stays 1.0 on all three (before the respell ran beside the split it fell to
.625, .692 and .533), heard `instr` Shockway_Rider 92.1 -> 97.9, Saboteur_II
87.3 -> 94.1, Pandora 59.4 -> 71.0. Still down on a moved file: I_Ball's
`loud_ratio` .942 -> .931 and `tie_ratio` .931 -> .923, Saboteur_II's
`tie_ratio` .917 -> .903, Pandora's `tie_ratio` .999 -> .986 and Star_Paws'
`pitch_cents_agreement` .756 -> .728 (the last measured at v0.5.667, untouched
by the respell change). Off by default and per song; Star_Paws ships it, with
`--pitch-tie-phase`.
`tests/test_phase_split_over_passes.py` pins it.

**`--ilv-start-cutoff` (`ilv_start_cutoff`) gives a filter record whose every
note starts on a `$87 nn mm` its start cutoff per note.** The player's `$87`
writes the voice's cutoff cell and sets `$1A63`, which makes the note-start
loader skip its two start loads (`$1335 LDA $1A63 / BNE $1346`); step, limits
and direction are still loaded from the record. Sun_Never_Shines' voice-0
filter record (record 8, program `24 91 00 AE 4F 06 03 80`) takes it on all of
its notes (621 in 180 s, 71 distinct values, 83% of them nowhere near the
record's own `$24`), so a table row, one value per instrument, started 515 of
them on the wrong cutoff and `cfrm` read 25%. Under the option the value is
the data byte of the note's row, a marker (command 0) that every pass wanting
the command column displaces; `goatwriter.filters.finalize_start_cutoffs`
turns what survives into `CMD_SETFILTERCUTOFF` as the last act of `build_sng`.
The routing's `CMD_SETFILTERCTRL` takes a note row before the cutoff does and
moves the cutoff to the note's first hold row when that is free (a row late,
not lost): writing the cutoff first moved 594 `B` rows onto voice 1's hold
rows, where a command silences the instrument vibrato (travel .983 -> .970,
route .988 -> .984). The record's table loses its cutoff row (it would
overwrite the command a tick later) and runs the first leg at the player's
fractional step: `$00AE` is 0.68 of a high-byte step a frame, which the
one-row leg rounded to 1 (`cut` 1.02 -> 1.05 with the starts alone); a cycle of
two stepping calls in three gives 0.667 (`_ilv_first_leg_fractional`). The
file's other filtered record reloads its own start at every note and so keeps
the full ping-pong the `$87` rule had withheld from the whole file. Measured at
v0.5.676 (a3792d2), `-t 180 --presets --sound`, Sun_Never_Shines: `cfrm`
.2527 -> .8575, `cut` 1.02 -> 1.00, `aud` .9112 -> .9364, `loud` .9769 -> .979;
every voice register of the 180 s trace is byte-identical, so every pitch,
gate and wave column is unmoved. Corpus byte-hash: option off moves none of
89 converted files, forced on moves Sun_Never_Shines alone. What is left of
`cfrm` is the cutoffs a `B` displaced, one row late (about 2 frames of 10).
Off by default and per song; nothing is adopted. `tests/test_ilv_start_cutoff.py`
pins it.

**Nothing in `FIDELITY.md` can adjudicate this option.** Every column compares
*what* is played, so a tune playing the right music 0.78% fast forever scores
perfectly. `--pace`'s `drift` line is the only instrument that reads it and it is
not a report column, so each adoption is a hand-recorded measurement rather than
a search result — and `fidelity_better` must not be given it.

### Incompatible with `--no-test-restart` on some files, and the discriminator needs a trace

`--no-test-restart` deletes the testbit frame, the only frame our conversions
spend below `$10`, and siddump needs a frame below `$10` to name an attack at all
(`siddump.c:434-437`). So that option OWNS FRAME 0 — and a compensating row moves
the frame boundary underneath it. Turning `no_test_restart` off removes the
collapse on both casualties, and the damaged voice lands on the original's own
note count:

    Sanxion     -19.9pp -> +0.2pp   v1 collapsed 346 -> 343 (orig 344)
    One_on_One  -37.0pp -> +0.5pp   v2 collapsed 188 -> 186 (orig 186)

**NECESSARY, NOT SUFFICIENT — a blanket veto would be wrong.** Seven of the 17
carry both, and FOUR of those seven are fine and ship `--regrid`:

| carries both | `--regrid` |
|---|---|
| `Arcade_Classics`, `Rikky`, `Sigma_Seven`, `Wiz` | **adopted, measured** |
| `One_on_One_Jordan_vs_Bird`, `Powerplay_Hockey_USA_vs_USSR`, `Sanxion` | refused (Sanxion: historical, adopted since v0.5.553 without `no_test_restart`) |

Refusing the option whenever `no_test_restart` is set would throw away four
measured adoptions.

**THE DISCRIMINATOR IS THE DIRECTION OF THE COLLAPSED-NOTE SURPLUS** (v0.5.436),
and it separates all seven with no overlap. `melody` is a difflib ratio over the
COLLAPSED attack sequence, so a rename costs three collapsed notes when it lands
INSIDE a run of identical attacks and one when it does not. Without `--regrid`
every one of the seven sits just above the original's collapsed count; with it
the refused files' surplus GROWS and the adopted files' SHRINKS toward zero —

    REFUSED   One_on_One +6 -> +24   Sanxion +6 -> +12   Powerplay +4 -> +6
    ADOPTED   Rikky +4 -> -1   Sigma_Seven +2 -> +1   Arcade +3 -> +1   Wiz +9 -> +3

— and the melody loss is monotone in the growth (+18 -> -37.0pp, +6 -> -19.9pp,
+2 -> -2.9pp).

**That test requires a trace, and no trace-free proxy for it exists.** Sixteen
candidate discriminators are recorded dead in `runs.jsonl` under
`rikky-immunity-to-regrid-is-unexplained`, and three more — built from the
emitted patterns' repeated-attack run structure, with and without knowing where
the compensation lands — were refuted at f0fd20c. The reason is structural:
`--regrid` changes NO note the patterns emit. Across all 17 files, **0 of 67,847
pattern rows differ in the note and instrument columns** while 2,214 differ in
the command column and nothing else, so a collapsed-note count derived from the
patterns is identical in both arms *by construction* and the separating quantity
is purely a RENAMING one, decided by the per-call pitch phase at the shifted
frame.

**A ROW GUARD CANNOT SUBSTITUTE, and that was measured rather than assumed.**
The compensation is written only into voice 0's exclusive patterns, so a guard
declining rows where a note starts can inspect voice 0 and nothing else. Two
numbers close it: only **142 of 1,107 lengthened rows (12.8%)** have a voice-0
note on the row after the lengthened one — One_on_One 7 of 41, Sanxion 7 of 73,
Powerplay 6 of 45 — and the damage is in **voice 2** on One_on_One and **voice 1**
on Sanxion, invisible to any voice-0 test. A cross-voice positional guard is
ill-defined for the same reason the schedule is pattern-global: 169 of the 304
written patterns are replayed, Wiz's up to 14 times, so "what the other voices
play at this row" has up to 14 answers.

**So the rule is per song, and it is a measurement rather than a policy: do not
adopt `--regrid` on a file carrying `--no-test-restart` without tracing that file
and reading its collapsed surplus.**


## `--master-fade` (a volume the orderlist position decides)

Sanxion fades to silence by deriving `$D418` from a voice's orderlist
position: the player computes the level from the position counter at the row
fetch, so the fade is a property of *where* the song is, not of any pattern's
contents. A Goattracker pattern cannot read its position, so the option gives
each fading position its own pattern copy carrying its own `CMD_SETMASTERVOL`
(`D0v`) on row 0, so ours steps at the pattern boundary while the original's
write lags the position change by 0-13 frames. A song without the shape is
unchanged. Sanxion ships it, measured at aa7614c (`-t 180 --presets --sound`):
`aud` .8759 -> .8844, `loud` .9048 -> .9312, and the corpus byte-hash with it
forced moves Sanxion only.

Confuzion carries a second spelling, `detect.MASTER_FADE_SHAPE_FETCH`: the
level is computed only when a row is fetched, from a version-5 orderlist. The
option reads it there too, and keeps only the positions some fetch actually
sees (`master_fade.written_positions`), because the formula's value for any
other position never reaches `$D418`. The spelling is in ten more corpus files.
Zoolook carries it under a version-0 orderlist (`V = $4F - pos`, F to 0 over
positions 65-79 of voice 2), which the option reads too since 2026-11-07; its
tune ends on `V=0` a position before the last, so the option also writes `D00`
on the last event row of the previous position's copy
(`MASTER_FADE_TUNE_END`). Zoolook ships it, measured at 080a3ce (`-t 180
--presets --sound`): `aud` .9179 -> .9231, `loud` .9613 -> .9755, `vol` .9092
-> .9942, its last two seconds .36/.44 -> .58/.96. Forced on every file, the
option also moves Master_of_Magic, Spellbound, Thing_on_a_Spring and Zoids,
which were not measured and stay off (`tests/test_master_fade_fetch.py`).

**Tune-end silence.** Confuzion's end routine (`detect.TUNE_END_VOLUME_SHAPE`,
`LDA #$00 / STA flag / STA $D418 / CLI`) zeroes the volume when the tune ends.
Under `--master-fade` with `--legal-restart` and `--silent-park`, the first
voice of each parked subtune is pointed at a copy of the silent pattern with
`D00` on row 0 (`master_fade.park_end_volume`). The copy is appended after
every other pattern, last of every pass that adds one, because patterns are
stored in index order: editing the silent pattern in place moves every later
pattern by a byte. sidplayfp 2.15.2 renders such a layout change as a
whole-tune shift with the registers unchanged: its `Mixer::begin`/`doMix`
(`src/mixer.cpp`) resizes its buffer only when a remainder exists, so a buffer
boundary that leaves none copies the never-cleared store again and the render
repeats 61-78 samples (one engine call) and stays that late. Which boundaries
do so depends on the cycle phase, so a one-byte layout change moves them.
libsidplayfp 2.16.2 fixes it. This retracts the earlier explanation, the
frontend's 32-bit `getBufSize` overflow (`(remainingMs*frequency)/1000` wraps
above 97391 ms at 44.1 kHz): that wrap is real and still in 2.16.2, but it only
makes one short buffer per 97.39 s and is harmless once the mixer is fixed
(measured 2026-11-06, `sidplayfp-getbufsize-overflow-render-fix`). The harness
renders with 2.16.2 since 2026-11-07 (`listen.SIDPLAYFP`, folded into the
render cache key as `listen.SIDPLAYFP_BUILD`; `tests/test_sidplayfp_build.py`).

A census over all 95 files (siddump with a PC hook on every `$D418` store,
600 s a subtune) finds the explicit tune-end zero only in Confuzion and in
Up_up_and_Away, which `convert` refuses. Confuzion ships the option, measured
at 0e0167e (`-t 180 --presets --sound`): `aud` .9569 -> .9602, `loud` .9628 ->
.9772, `vol` .9119 -> .9780. The corpus byte-hash moves Confuzion only. Off by
default; on for Sanxion and Confuzion only. `tests/test_master_fade.py`
pins the list, and `tests/test_master_fade_tune_end.py` pins the park write.

## `--park-wave` (waveform $00 when the original stops)

Hubbard's `$FE` pattern byte makes the player `JSR` its stop entry, which sets
a flag; the NEXT play call writes `$00` to `$D404` on every voice in one call
(Kings_of_the_Beach_ingame `$9121 -> $9070`, then `$90AD`: `LDA #$00 / LDX
last / LDY base,X / STA $D404,Y / DEX / BPL`) and the player freezes on its
pulse/filter tail. The plain silent park only closes the gate, so each of our
voices rings out its release against the original's silence. The option swaps
`tracks.WAVE_PARK_PATTERN` in for the park (`master_fade.park_end_wave`, one
shared copy appended after every other pattern, for the reason `park_end_volume`
gives): `CMD_SETWAVE 0` on the first free row, then `CMD_SETPULSEPTR 0`, then
`CMD_SETWAVEPTR 0` and `CMD_SETWAVE 0` again, so a wavetable that is still
running cannot keep the waveform. It composes with `--master-fade`'s tune-end
`D00`. Gated on `Detection.stop_zeroes_ctrl` (`STOP_ZEROES_CTRL_SHAPE`, 28 of
the 95 files) plus `--legal-restart` and `--silent-park`. Off by default.

Measured at 1c9d17c (`-t 180 --presets --sound`, the option on in `always`):
Kings_of_the_Beach_ingame `wave` .9689 -> .9971 (the 120 excused tail frames
and the 33 charged ones both go; 3 frames, one a voice, remain because a park
row is a whole tempo step after the KEYOFF row), `aud` .9248 -> .9329. The
corpus byte-hash moves 13 of 89 converted files (6 refused), and Kings is the
only one whose register columns move: on the other 12 every printed column is
identical and `aud`/`loud` move by at most .0023, the render jitter's size (why
no column sees the write there was not traced).
`tests/test_park_wave.py` pins the pattern, the swap and the gate.

## Per-song presets — `presets.json`

No single setting is right for the whole corpus: `--max-rows 128` fits tunes
that 94 cannot, `--pack-repeats` rescues others from the orderlist limit, and
`--prune-patterns` / `--dedup-patterns` only ever shrink. `python/presets.py`
searches the combinations per song and records the winner:

```sh
cd python
python presets.py <sid_dir> -o ../presets.json     # search
python -m h2g song.sid --presets ../presets.json   # apply
```

```powershell
.\convert.ps1 song.sid -Presets presets.json
.\play.ps1    song.sid -Presets presets.json
```

"Best" is, in order: **most subtunes that actually play**, then **most rows
actually played**, then **smallest file**. The second is measured by walking
the orderlists rather than counting stored rows — counting storage would
punish pruning for removing patterns nothing can reach, and dedup for making
identical ones share. With playback as the measure both become free, and the
size tie-break picks them up: 76 of 78 songs take dedup, 73 take packing.

Options given on the command line always beat the stored preset. A song with
no entry converts at the defaults. The file's `always` block carries what is
right for every song rather than searched per song — `gts5`, `--tempo auto`,
`--legal-restart`, `--slides`, `--effects`, `--status-bit6`
and `--fold-transpose`, each of them either the player's
own reading or a no-op in the files it does not reach (`--initial-instrument`
is deliberately *not* among them -- see its section above) — which is what lets a
preset reproduce the exact bytes
it records, and what makes the `gt2reloc` step at the end of the block
succeed for all 78.

### `--fidelity`: the options no structural score can see

**It searches at `-t 180`, the window `FIDELITY.md` is published at**
(v0.5.459; it was 60 s from v0.5.235 and 10 s before that). The move to 180 was
not a refinement of the numbers — it was measured on the DECISIONS. Run over
the whole corpus at both windows with the same carry source, the seven-toggle
search picks differently on **25 fields across 17 of the 89 songs**, so 60 s
was not reporting less, it was choosing differently on a fifth of the corpus.
Four of those seventeen were predicted before the run: `pitch_seq` on
Flash_Gordon, Lightforce, Saboteur_II and W_A_R moves bytes and moves no
numeric column at 60 s, and `fidelity_better` cannot prefer a candidate that
moves no column — so a 60 s search *cannot* select them whatever their merit.
All four come back at 180 s. Six parallel shards take **53 minutes** at 180 s
against 9 at 60 s (timed, v0.5.459); use `--shard` with `--carry-from`. v0.5.195 had already found 10 s too short for the report —
a fifth of the corpus contributed nothing to some columns — and the search kept
its own default for forty versions. Sanxion's 10 s window holds one comparable
instrument and zero noise frames against eight and 1669 at 60 s, so two of the
criterion's five terms had nothing to read; five files lost a `two_stage` that a
60 s A/B scores at `onset` 40–83% → 100% with `melody` unmoved. A full corpus
search at 60 s takes **about 8 minutes** — timed twice at v0.5.300 (8m11s and
~8m, 83 songs, no failures). This sentence read "about four hours" for forty
versions; that figure was never timed.

Those three criteria are all structural, and some options change no structure at
all — same subtunes, same rows, **same byte count**. `_score` cannot tell them
apart, so putting one in the searched set would tie every time and silently pick
the default. `--no-test-restart` is the first of them.

```sh
python presets.py <sid_dir> -o ../presets.json --fidelity
```

This plays both settings: converts, packs with `gt2reloc`, traces both against
the original with siddump, and records the setting only where it demonstrably
plays better. Seven files take something: `--no-test-restart` for `Last_V8` in
both rips, and `--two-stage` for ACE II, Pandora, Thundercats and Trans-Atlantic.

There are **two ways to win**, both one-sided questions rather than agreement
percentages. Either the setting **plays more of the tune** — a `melody` gain of
at least `FIDELITY_MARGIN`, which is what `--no-test-restart` offers its two
files — or it **sounds a register the original sounds and we do not**, which is
the only thing that can select `--two-stage`, whose files have *no noise at
all* without it. Neither may cost notes.

The first form is scored on `melody` **and guarded on both `sequence` and our
own attack count**, which is not belt and braces. The candidate this search exists for
reached `wave` 99.5% on Commando by deleting 79 notes: any per-frame agreement
rewards losing the events it scores, and `melody` collapses consecutive repeats
so it cannot see a re-struck note lost either. A setting must gain on what is
played *and* drop no note. `FIDELITY_MARGIN` (2 points) keeps difflib noise out.

**What it accepted for those three is a trade, not a clean win**, and the report
shows both halves. `Last_V8` goes from 41 attacks to 79 against the original's
77 — `retrig` 0.53 → 1.03, `melody` 46 → 62%, `seq` 45 → 61%, `wave` 54 → 59% —
but `pitch` falls 91 → 56%, because it played a strict *subset* of ten correct
pitches before and now plays fourteen, nine shared and **five the original never
plays**. `pitch` is a set overlap that ignores order and count, so a conversion
playing less always scores well on it; that is why it does not veto here, and
why the guard is `melody`, `seq` and the attack count. Half the notes missing is
the worse fault, but the five invented pitches are real and a listen is the only
thing that can settle it.

It is **off by default** — it traces four emulations per song and needs
`siddump` and `gt2reloc`, where the structural search is stdlib-only and runs on
every commit. So a plain run **carries forward** whatever `--fidelity` settings
the output file already records, and says how many; `--no-carry` opts out.
Without that, the next routine regeneration would quietly return those three
files to the default and nothing would report it.

Each song also records a **`multiplier`** — the `gt2reloc -S` value its
`.sng` is tempo'd for. It is not a searched option but a property of the
tune's player: the classic players gate their sequencer behind a countdown
(`DEC counter / BPL / LDA reload / STA counter`), so one pattern row lasts
`reload+1` frames, per subtune where init loads the reload from a table.
`--tempo auto` reads that value out of the file and writes it as each
subtune's `CMD_SETTEMPO`. A tune ticking every 3+ frames plays exactly right
at `multiplier` 1; one ticking every 1–2 frames cannot (Goattracker's fastest
steady row is three calls), so its tempo is written as `frames × multiplier`
calls and the packing step must raise the call rate to match:

```powershell
gt2reloc song.sng song.sid -S2      # when "multiplier": 2
```

**Options go after both filenames.** `gt2reloc` reads `argv[1]` and `argv[2]`
positionally, so `gt2reloc -S2 song.sng song.sid` takes `-S2` as the input
name and writes nothing — silently, the same way every other `gt2reloc`
refusal looks.

`convert.ps1 -Sid` and `play.ps1` both apply the recorded multiplier when
given `-Presets`: the first passes `-S{n}` to the packer, the second prints
the number of `SHIFT+F6` presses the editor needs, which is the same setting
reached a different way. A `.sng` packed without it plays uniformly
`multiplier` times too slow.

**The multiplier changes more than the tempo.** Everything this converter
reads out of a player is a rate *per frame* — a slide's step, the drum's
sweep, the chromatic rise, the length of an instrument's attack waveform —
and everything Goattracker applies them with runs *per play call*
(`gplay.c:707/748/758`). At `-S2` those are not the same unit, so until
v0.5.82 every one of them ran at twice the player's rate in exactly the 33
songs that pack at `-S2`. Since v0.5.82 the converter divides each rate by
the multiplier it wrote the tempo for, so the file is correct at the `-S`
value `presets.json` records — and only at that value. Packing a
`multiplier: 2` song at `-S1` was always wrong (it plays half speed); it is
now wrong in the slides as well. Two rates keep a stated residual — the
drum's own attack, and the rise at a non-power-of-two multiplier — see
H2G-CONVERSION-METHOD.md § 7.bb. The arpeggio alternation was the third until
v0.5.130 (§ 7.mm), which also corrected the attack transient: a wavetable
delay entry is current for `value + 1` calls, not `value`, so the attack had
been running a call long in every multispeed file since the rates were first
divided.

**Stock siddump cannot check this** — it ignores the PSID speed field and
calls the play routine 50 times a second regardless (`siddump.c:309/325`), so
`-S` changes the packed bytes and not the trace. Measured A/B on
`Chain_Reaction`: identical melody, sequence, retrigger ratio and attack counts
with and without it; and the same `.sng` packed at `-S1` and `-S2` traces
byte-identically at a given rate. So for six versions `FIDELITY.md` scored
every `multiplier > 1` row against a file played at half its speed.

**Since v0.5.99 it can.** `python/tools/siddump-rt` is siddump 1.08 plus
`-m<n>`, "playroutine calls per displayed frame", and `fidelity.py` passes each
song its own multiplier — a dump row stays one PAL frame of real time, so the
two sides share a time axis whatever the call rate. The result is not the
uniform lift it was expected to be: **15 of the 33 score better at the packed
rate** (Ricochet 70% → 100%, Flash_Gordon 30% → 75%, Warhawk 68% → 96%) and
**17 score better at 50 Hz**.

That second group was written up in v0.5.99 as "a factor of two out". It is
not, and `--pace` refuted it: **32 of the 33 are closest to the original's
speed at the rate they are packed for**, with errors of 1–33%. `melody` is a
sequence ratio inside a fixed window and the two errors are not symmetric
there — see [`--pace`](MEASURING.md#timing-one-file----pace), which is now the mode to
use before saying anything about speed. `--calls-per-frame 1` reproduces the
old numbers. See `python/tools/siddump-rt/README.md`.

## `--release-row` (a gate lead longer than one row)

Goattracker clears the gate `gatetimer` calls before the next row, and
`gplay.c:334` stops the song when the gatetimer exceeds the channel's tick, so
no gatetimer reaches a lead of one row (`row_hard_restart` takes it to the row
itself). W_A_R's player clears the gate on the last tick of every note, 12
calls (3 frames at -S4) before the next note; its rows are 9 calls, so the
gatetimer stops at 8 and `gate` read 77%.

The lead is one row **plus** the gatetimer once a KEYOFF stands on the rest row
before the note: that KEYOFF is fetched `gatetimer` calls before its own row
and clears the gate there. `--release-row` writes the KEYOFF on the rest row
before each note and sets the gatetimer of the instruments it releases to
`lead - row`, where the lead is `--hard-restart-frames` x multiplier calls and
must lie strictly between one row and two. Only a free REST row before a
non-tied note is taken, only where the track's own row is the instrument's, and
a pattern its positions want differently is copied (`goatwriter/release_row.py`,
run on the finished song).

Per song, off by default, and **a measured choice, not a default**: at
`-t 180` W_A_R `gate` 77% -> 99% with `--hard-restart-frames 3`, and Lion_Heart
88.8% -> 93.9% and Dragons_Lair_Part_II 48.7% -> 55.1% likewise, but the same
option costs ACE_II, Deep_Strike, Food_Feud, Go_Go_Dash,
Kings_of_the_Beach_ingame, Las_Vegas_Video_Poker, Lightforce, Shockway_Rider
and Thanatos 8-16 points of the `gate` they already had, and Saboteur_II's
`melody` falls 100% -> 83% (v0.5.676, historical; the cause on those files is
not isolated).

[`presets.json`](../presets.json) is the committed result for the Hubbard corpus:
78 songs, every one reproducing its recorded size exactly.

## `--drum-alt-sweep` (`--drum-alt-fall` for a record whose budget declined it)

W_A_R_Preview's `$0A09` record (`00 08 41 0A 09 00 00 03`, voice 2, 96 hits in
180 s) sets bit $01 (the drum) and bit $02 (the every-other-frame waveform),
so the player runs both blocks: the waveform alternates `40 / 80` while the
frequency high byte falls `$106E -> $0F6E -> $0E6E -> $0D6E -> $0C6E`, one
`$0100` a frame for four frames on every hit. Ours held `$106E`: voice 2's whole
travel (98,304 of the original's 481,870 against 0 of ours), 60% of the file's
`travel` 0.66x (`--diagnose`, `-t 180`).

`--drum-alt-fall` already emits exactly this shape
(`attack._wave_alternate_entries(sweep=)`), but holds
`attack.ALT_FALL_HEADROOM` (20) entries back in the record's budget, and this
record's budget is 36-42 entries, so it declined. `--drum-alt-sweep` is the
same mechanism with the headroom set to 0 (`sweep_headroom`): one mechanism,
not a second emitter. The headroom guarded W_A_R, whose whole wavetable is at
254 of 255 rows, so `convert` takes the option only where the plain conversion
leaves `DRUM_ALT_SWEEP_ROOM` (32) rows free (W_A_R_Preview: 114) and returns
the plain bytes otherwise. Per song, off by default; W_A_R_Preview ships it.

Measured at v0.5.681, `-t 180 --presets --sound`: travel .66 -> .87 (voice 2 now
98,304, the original's), tie .95 -> .97, tiefr 91% -> 93%, cents 95% -> 96%,
aud 92% -> 93%; no printed column falls. Corpus byte-hash: 1 of 89 moved
(W_A_R_Preview), Lightforce's bytes unchanged. `tests/test_drum_alt_sweep.py`.

## `--triangle-loop` (the global triangle's two held frames)

The player folds one counter into 0 1 2 3 3 2 1 0, so the pitch holds on two
frames of eight; Goattracker's vibrato moves it on all eight. This writes the
triangle as a looping wavetable program entered at the counter's own state.
Rows of two frames at a multiplier of 2, `--format gts5`. Per song, off by
default (`goatwriter/tri_loop.py`).

## `--triangle-swing` (the global triangle above its note, through the fall)

The same fold, for `-S1` and `-S2`: a long note plays 0..3 units above its
pitch in the player's phase, the bit-$02 fall carries the swing between its
stores, and notes under the player's length gate stay still. Per song, off by
default (`goatwriter/triangle_swing.py`). An alternative to `--triangle-loop`;
with both on, the loop runs afterwards on the notes the swing left (Last_V8).

Where the wavetable has no room, the pass retries on a compacted table (dead
rows dropped, duplicate programs merged); a table that already fits keeps its
bytes. At one call a frame a note whose first move would be three units keeps
its record's own vibrato and the others swing. Where the compacted table is
still short, the instruments with the fewest vibrato frames in the song keep
their record and the rest swing.

## `--swing-record-depth` (the swing's depth where the note tables differ)

With `--triangle-swing`: the loop reads its unit off Goattracker's note table,
the player off its own, and on a few notes the two are one apart. A note keeps
the record's vibrato where that lands strictly nearer the player's depth than
the loop. Nothing without `--triangle-swing`. Per song, off by default
(`goatwriter/triangle_swing.py`).

## `--vibrato-exact-speed` (a classic vibrato's step at any call rate)

An instrument's note-relative speed can only halve the semitone, so at a call
rate that is no power of two it misses the player's step. This writes
`CMD_VIBRATO` with an absolute speed per pitch on each note's free rows. Needs
`--vibrato-command`. Per song, off by default
(`goatwriter/vibrato_speed.py`). With `--vibrato-phase` the exact speeds are
written after the phased notes, into the command columns those left free.

## `--pulse-resync` (the bounds sweep put back in step after a tie)

The per-record-bounds player holds the pulse width for one frame at every
fetch and carries it through a tie; a Goattracker pulse program steps on, so a
long chain of ties drifts a step a tie. This runs on the finished song: it cuts
pulse rows no play reaches, then writes `CMD_SETPULSEPTR` on free hold rows
after ties and rests, into two- or three-row entries that jump back into the
record's own program. It takes every `GT_KEYOFF` for the player's rest, which
is not true of the ones `--release-row` writes, so those are told apart by a
snapshot taken before that pass (v0.5.746). Per song, off by default
(`goatwriter/pulse_resync.py`). Shipped on Knucklebusters, ACE_II,
Dragons_Lair_Part_II, Flash_Gordon, Food_Feud, Saboteur_II, Shockway_Rider,
Thanatos, W_A_R and Zoolook.

## `--pulse-carry` (one running pulse loop shared by the notes)

For the triangle pulse engine, whose width lives in the record and is never
reseeded at a note, where the entry-per-phase table of `--pulse-phase` does not
fit 255 rows. Each sweep is laid as one running loop, its instruments get pulse
pointer 0 (which leaves the running program alone), and `CMD_SETPULSEPTR` is
written only on a note where the loop stands more than half a step off. Needs
`--pulse-phase`; replaces `--pulse-phase-thin` where it applies. Where the
phases do fit, they are the better layout. Per song, off by default
(`goatwriter/pulse_carry.py`). Shipped on Gremlins.

## `--pulse-dwell` (a pulse loop that stands still where the player does)

For the triangle pulse engine, where the player moves the width on some frames
and holds it on others (the entry gate's skipped call, a fetch tick) while a
table slews at the mean rate. Each (step, direction) is a loop that never turns;
a turn is a `CMD_SETPULSEPTR` on its row, and a width is set only where the
voice changes record. It costs patterns: the first three minutes are written
step by step, and the rest of ten minutes plays, for each block, the stored one
whose width is nearest the original's (v0.5.747; Mozart would need 427 patterns
to be exact). Since v0.5.753 those later laps are chosen pattern by pattern with
the width carried from one to the next, never outside the range the original's
voice itself covers (`goatwriter/pulse_dwell_laps.py`). A player that runs several ticks a row, or steps the width every
few ticks, is laid on the finished song instead (`goatwriter/pulse_dwell_ticks.py`,
v0.5.748): the step delay is part of the phase, and a turn inside a row is a lead
into the other loop. Those loops are planned over three minutes or one lap of the
orderlist. A song that does not fit 208 patterns is laid as without the option.
Needs `--pulse-phase`. Per song, off by default (`goatwriter/pulse_dwell.py`).
Shipped on Mozart, Monty_on_the_Run, Thing_on_a_Spring, Devils_Galop, Confuzion,
Battle_of_Britain, Last_V8, Geoff_Capes_Strongman_Challenge and, since v0.5.749,
Commodore_64_Music_Examples and Master_of_Magic.

## `--vibrato-resync` (a held vibrato in the original's phase through ties)

The duration-gated classic vibrato steps one free-running counter a frame;
ties and rests hold it a frame and never reset it, so one cycle is `2 * bound`
frames. Goattracker's own vibrato steps every play call but a row's tick 0, at
a power-of-two depth, about .60 to .67 of the player's at -S3, and loses the
phase. This runs last on the finished song: one looping wavetable program a
vibrato byte (`$F1`/`$F2` steps of the player's own size, a note row at the
centre), entered by `CMD_SETWAVEPTR` on a hold row at the step the counter is
on. Patterns that play at two phases are copied, and the slots come from joining
patterns that always follow each other. A slide tied to the standing note moves
to the tie's own row. Needs gts5, three play calls a frame and rows of a whole
number of frames. Per song, off by default (`goatwriter/vibrato_resync.py`).
Shipped on Knucklebusters.

## `--row-schedule` (each row as long as the player's)

A player whose rows are a fraction of a frame count (8/3 frames, played 3, 3, 2)
gets its tempo written row by row instead of as an average, and each note's
gate-off as a KEYOFF on its last row. Kings_of_the_Beach_ingame ships it. Forced
on, the other files it reaches lose something, so it is per song and off by
default (`goatwriter/row_schedule.py`, `tests/test_row_schedule.py`).

## `--pulse-carry-stair` (every lap's pulse from one staircase loop)

Each sweeping record's own staircase as a running pulse-table loop (a set row a
step, a wait between), over every lap of the sweeps' period, so a later lap costs
no pattern. A command is written only on a note the running loop gets wrong.
Needs `--pulse-phase` and one play call a tick. 5_Title_Tunes ships it: its voices
come round after 3, 11 and 11 laps, of which `--pulse-phase-passes` had room for 3
(`goatwriter/pulse_carry_stair.py`, `tests/test_pulse_carry_stair.py`).

## `--pulse-phase-spare-laps` (the second lap's pulse in the free patterns)

On the finished song, writes the loop out once more and gives second-pass plays a
copy carrying that pass's pulse pointers, while a pattern slot is free. Adds no
pulse-table row and changes no first-pass pattern. Needs `--pulse-phase`.
Human_Race and Game_Killer ship it. It moves the packed layout, so measure travel
before keying a song whose wave steps read past the table (Commando: travel .96 ->
2.63 with it on) (`goatwriter/pulse_lap.py`, `tests/test_pulse_spare_laps.py`).

## `--pulse-dwell-long` (the same loops planned past one lap)

`--pulse-dwell` planned as far towards ten minutes as 208 patterns go, instead of
for one lap: the width runs free across the orderlist's end. Reaches only the
finished-song spelling (`goatwriter/pulse_dwell_ticks.py`). Thing_on_a_Spring ships
it, planned for 454 s; its conversion takes about 23 s instead of 1
(`tests/test_master_fade_restore.py`). Where a voice's orderlist would pass 254
entries, the plays that make it too long are joined into longer patterns until
the list holds them (v0.5.753); Master_of_Magic is then planned for 600 s and
Commodore_64_Music_Examples for 561 s, and both ship it. With
`--pulse-phase-lap-recut` beside it, later laps also name the pointers of a
record that does not dwell (`tests/test_pulse_dwell_list_room.py`).

## `--pulse-dwell-cover` (the planned pulse loops in fewer table rows)

`--pulse-dwell-long` gives up plays once the 255-row pulse table is full:
Devils_Galop asks for 572 rows. A pointer only has to be right until the next row
that can carry a command, so the plays need a small set of short speed strings and
any table row a string can be read from will serve
(`goatwriter/pulse_dwell_cover.py`). It lays those strings, names a row wherever one
is needed, and gives a note whose command column is taken a copy of its instrument.
No width is approximated; where it does not fit, the plan without the option is
used. Needs `--pulse-dwell-long`. Devils_Galop (planned for 600 s) and
Battle_of_Britain (404 s) ship it, with every planned call on the original's width
(`tests/test_pulse_dwell_cover.py`).

## `--pulse-dwell-tail` (the laps past the plan's end)

`--pulse-dwell-long` stops where the 208 patterns do, and the orderlist then replays
the first pass's widths. From there up to ten minutes this plays each stretch by the
stored pattern of the same rows whose width stands nearest the original's, carrying
the width from one to the next (`goatwriter/pulse_dwell_tail.py`). It costs orderlist
entries alone. Needs `--pulse-dwell`. Thing_on_a_Spring (planned to 454 s: 600 s
`aud` .9516 -> .9531) and Battle_of_Britain (.9544 -> .9549) ship it. Not on
Monty_on_the_Run, whose pulse offset falls .904 -> .837
(`tests/test_pulse_dwell_tail.py`).

**`--master-fade` on a tune that loops** (v0.5.751). The volume comes back at the
position past the fade, and where the write follows the status byte it counts on
every row fetch (`detect.master_fade_every_fetch`). Thing_on_a_Spring ships it.

## `--pulse-phase-lap-recut` (every lap's pulse in patterns cut anew)

Where `--pulse-phase-spare-laps` stops because the 208 patterns are used up, this
writes each planned voice's laps out in full and folds short patterns into their
neighbours until the table holds them: up to 128 rows a pattern, 256 packed bytes
and 254 orderlist entries. The rows played do not change, only where a pattern
ends; the orderlist loops to the lap whose widths the next one is nearest. Laps
that start inside ten minutes are added while they fit. Needs `--pulse-phase`.
Human_Race, Game_Killer, Ninja, Crazy_Comets and, since v0.5.753, Hunter_Patrol
and Master_of_Magic ship it. Never key Commando
(`goatwriter/pulse_recut.py`, `tests/test_pulse_lap_recut.py`).

## `--master-fade-fetch-row` (each fade step on the row the player writes it)

A player that computes its volume in the row fetch steps the position on the fetch
of a pattern's LAST row, so the next fetch on any voice writes the new level.
`--master-fade` alone puts the level on row 0 of the next pattern, 8-32 ticks late.
This puts it on the row of the original's write, and reads the orderlist of
Chain_Reaction's player too. Needs `--master-fade`. Master_of_Magic, Spellbound,
Zoids, Chain_Reaction, Confuzion and Zoolook ship it; Thing_on_a_Spring does not
(aud .9588 -> .9586 at 180 s) (`tests/test_master_fade_fetch_row.py`).

## `--pulse-lo-run` (a pulse sweep nothing reseeds)

The accumulate pulse engine keeps its low byte in the instrument record, so a new note
goes on where the last one on that record stopped. This lays each sweep as one loop of
the pulse table that runs on across the notes: its records get pulse pointer 0, and a
`CMD_SETPULSEPTR` stands only behind another record's note, or where the loop has
drifted (`goatwriter/lo_run.py`). Planned for ten minutes of the start subtune. Takes
`--pulse-lo-phase`'s place where the player can be read. Chimera (beside
`--pulse-dwell`, `-long` and `-cover`), Geoff_Capes_Strongman_Challenge and
One_Man_and_his_Droid ship it. Also reads the player whose vibrato counts per voice
(`goatwriter/voice_vib.py`): the carry its add meets comes from each voice's own
counter, replayed from the song's start; International_Karate and Proteus ship it, and
Warhawk does not (600 s `aud` .9294 -> .9288). Not on Zoids, Phantoms_of_the_Asteroid,
Last_V8_C128_version or Game_Killer, where a pulse column or the ten-minute `aud`
falls (`tests/test_lo_run.py`).

## `--tie-landing` (a tie onto another record's envelope)

`--tie-restart` respells such a tie where the pattern is written, so it leaves one that
is heard at only some of the pattern's plays. This gives those plays their own copy, in
which the row is a note on a legato clone (`goatwriter/tie_landing.py`). Chimera ships
it. Not on Flash_Gordon (`aud` -.0053) (`tests/test_tie_landing.py`).

## `--regrid-passes-first` (each pass on the original's vibrato phase)

With `--regrid-phase-passes`: writes the passes before `--vibrato-phase`, not after it, so
a later pass's notes start in the phase the original's free-running vibrato counter has
there, and not in the first pass's. Per song; Pandora ships it. Not on Nineteen (travel and
bend fall) or Trans-Atlantic (`aud` flat, `loud` a little lower)
(`tests/test_regrid_passes_first.py`).

## `--drum-long-outlast` (a drum note longer than its record's median)

`--drum-long` sizes a bit-$01 record's high-byte fall on the median length of its notes, so
a longer note stopped falling early. This writes the fall for each note's own length. Per
song; Thing_on_a_Spring ships it. Not on the other songs with that drum: at 180 s Monty_on_the_Run
loses .0017 `aud`, Gremlins and Hunter_Patrol .0007, Crazy_Comets .0005, and eight more
lose a column for nothing; Human_Race gains .0009 at 180 s and loses .0021 at 600 s
(`tests/test_thing_frame_rise.py`).

## `--drum-two-row` (a two-row drum note stays on its noise)

A bit-$01 drum note of two rows has no unit left in which the player writes the record's own
wave, and with status bit 5 set nothing cuts its end, so its noise sounds, gate shut, to the
next fetch. This gives such a note a `CMD_SETWAVEPTR` into a copy of the record's program that
never leaves the noise (`goatwriter/drum_two_row.py`), read from the player's own patterns. A
note is left alone where its row has another command, its pattern's plays disagree, or the
wavetable has no room. Per song; International_Karate and Formula_1_Simulator ship it. Thrust
is the only other song with such notes and has no room (251 rows used, 6 needed, 255 the
most) (`tests/test_drum_two_row.py`).

## `--pulse-dwell-tail-band` (the tail's width limits from what it plays)

`--pulse-dwell-tail` read a voice's lowest and highest width over its whole walk, two laps
past the ten minutes it plans, and so let a width run past the original's turn. This reads
them over the seconds the tail plays. Needs `--pulse-dwell-tail`. Per song; Last_V8 ships
both (`tests/test_pulse_dwell_tail.py`).

## `--pass-fill` (the next lap's head in the room an orderlist has left)

A looping song on a free-running row schedule replays its first lap's long rows and its
first lap's pitch and vibrato phases, while the original's counters run on. This fills each
looping orderlist with the head of its next lap and restarts exactly one lap before the
end, before the phase passes plan (`h2g/pass_fill.py`); the length is what 254 bytes hold.
Skipped where a song has `$FE nn` tempo steps. Per song; Bangkok_Knights and Wiz ship it.
Not on Auf_Wiedersehen_Monty (600 s `aud` .9575 -> .9236, past the pattern budget) or
Nemesis_the_Warlock (travel and bend fall) (`tests/test_pass_fill.py`).

## `--past-table-vibrato` (a vibrato step read past the note table)

A note near the end of the frequency table takes its vibrato step from bytes behind it.
Where those bytes are constant in the player, this writes the player's two pitches as a
wavetable program instead of a semitone vibrato (`h2g/past_table_vibrato.py`). Notes that
read stored waveforms (`$68`) are left alone. Per song; Crazy_Comets ships it
(`tests/test_past_table_vibrato.py`).

## `--prev-class-after-dwell` (the init frame's class, decided on the written plays)

`--prev-class-firstwave` makes one choice a pattern row, by the majority of its visits.
This decides after `--pulse-dwell` has given the plays their own patterns. Needs both. Per
song; Last_V8_C128_version ships it. Not on Last_V8, Devils_Galop or Thing_on_a_Spring
(600 s `aud` flat or lower), nor on Battle_of_Britain (.9564 -> .9563)
(`tests/test_prev_class_after_dwell.py`).

## The release gap: which of the hard-restart options a song wants

After a gate fall the SID's envelope moves only when its rate counter wraps, 33.3 ms later,
so a gate-off gap half a frame off the original's shifts the next note's swell or changes
the level it starts from. Compare the gaps on cycle-exact `$D404` writes, not in the `gate`
column. Mozart ships `--aligned-firstwave` for it (ours was half a frame long);
Devils_Galop, Master_of_Magic, Thing_on_a_Spring and Star_Paws ship `--max-hard-restart` (ours was
short) (`tests/test_gate_gap_swell.py`).

## `--row-schedule-gap` (each release gap as long as the player's last row)

Needs `--row-schedule`. Behind an outer gate rows are 3, 3 and 2 frames long, and the
player's release gap is the note's last row. This gives that row a record whose gatetimer
is its own length less one, and starts vibrato chains on the note's own second row. Per
song: Zoolook, Deep_Strike, Thanatos and Kings_of_the_Beach_ingame ship it, and since
v0.5.763 Chain_Reaction, Food_Feud, ACE_II, Saboteur_II, Shockway_Rider and Lightforce,
once the row's tempo stopped taking the empty cell that ends a slide. Do not key it on
Go_Go_Dash (600 s aud .9351 -> .9334), Dragons_Lair_Part_II (.9574 -> .9573) or
W_A_R_Preview (.9612 -> .9609), all v0.5.764. Lion_Heart rises (.9328 -> .9345, with
`--release-row` off) but adds pitch changes the original does not make. Do not key it
together with `--release-row` on Thanatos (.9614 -> .9478)
(`tests/test_row_schedule_gap.py`).

## `--testbit-firstwave` (a silent init frame)

`--aligned-firstwave` with the note-init call's byte spelled `$08` plus the record's own
sync and ring bits, gate clear, instead of the record's waveform. Implies
`--aligned-firstwave`. Per song: Rasputin ships it with `--max-hard-restart`, which it needs
there (alone it gives aud .9365 for .9376). `aud` falls with it on Chimera, Gerry_the_Germ,
Zoids and Commando (`tests/test_testbit_firstwave.py`).

## `--tie-vibrato-delay` (vibrato behind a tie)

A tied note on a vibrating record names a clone whose vibrato delay is what the player's own
gate has left at the tie; the row behind it names the record again. Per song: W_A_R ships it.
Trades, not shipped (600 s aud): Sun_Never_Shines .9348 -> .9359, Radio_ACE .9481 -> .9489,
Flash_Gordon .9504 -> .9509, Pygmies_Revenge .9507 -> .9511, each with a pitch column further
from the original. Does nothing where `--row-schedule-gap` is on, which sets the same delays
itself (`tests/test_tie_vibrato.py`).

## `--drum-note-fall` (drums that fall for the whole note)

Each note of a drum record that alternates its waveform falls `$0100` a frame from its second
row to its last, where the player's drum block runs on every frame. `-S3` and above, gts5 only.
Per song: Deep_Strike and W_A_R ship it (`tests/test_drum_note_fall.py`), and, falling a frame at
a time where the player has no outer gate, Commando and Crazy_Comets
(`goatwriter/drum_frame_fall.py`, `tests/test_drum_frame_fall.py`).

## `--vibrato-rows` (the player's vibrato on the rows)

A duration-gated vibrato written as a `CMD_VIBRATO` on every free row of a swing, at the
player's depth and on its running counter, where the instrument vibrato is too shallow and
starts over at each note. gts5 only. Since v0.5.767 a song whose loop opens at another count of
the counter gets rows for its later passes, and a gate that is the note's age is read. Per song:
Knucklebusters, Flash_Gordon, Chain_Reaction, Deep_Strike, Dragons_Lair_Part_II, Lightforce,
Thundercats and Zoolook ship it (`tests/test_vibrato_rows.py`, `tests/test_vibrato_row_laps.py`).

## `--gate-held-effects` (effects that stand still on a skipped frame)

Holds a drum's fall and a bit-`$04` octave still on the frames where the play routine returns
at its outer gate, and ends the fall with the note's own rows. `-S2` and above. Per song:
Rasputin ships it (`tests/test_gate_held_effects.py`).

## `--arp-gate-lattice` (wavetable steps on the outer gate's passing calls)

Where an entered outer gate makes the player's step no whole number of our calls (Thrust, one
frame in ten skipped at `-S3`: a step is 3, 3, 4 calls), the nibble arpeggio's halves, the noise
tick and a rise whose first step falls inside the note's first row are counted from the note's
fetch on the player's own passing calls. The tick keeps the gate for its first frame alone (the
player writes `$80`), and the arpeggio programs the table budget cut are laid whole. With
`--drum-note-fall` a drum behind such a gate falls on those calls too, through the rests behind
it. Does nothing in a song without such a gate. Per song: Thrust ships it
(`tests/test_gate_lattice.py`). Trade, not shipped (600 s): Bump_Set_Spike aud .9377 -> .9384,
gate .881 -> .921, but its reversals 1.00 -> 1.01 of the original's. Refused:
Formula_1_Simulator, aud .9452 -> .9449.

## `--gate-swing`, `--gate-slide` (a triangle and a slide on the outer gate's own ticks)

For a player that skips play calls behind an outer gate and steps a global triangle vibrato
(Ninja: three calls of four, so a row is 4 frames and 3 ticks). `--gate-swing` writes the
triangle as wavetable programs, a step on each of the player's ticks, above the note, each note
at the phase the counter has reached. `--gate-slide` steps a decoded slide on the same ticks,
the note's first row included. Need `--format gts5`. Per song: Ninja ships both; the swing
alone moves its bend further from the original (`goatwriter/gate_ticks.py`,
`tests/test_gate_ticks.py`).

## `--set-step-exact` at one call a frame

At `-S1` the option gives the step between a drum's two pitches the player's own size and
changes nothing else. Pygmies_Revenge ships it: its drum moved 3565 units where the player
moves 1280 (`tests/test_set_step_exact.py`).

# LESSONS.md — the full CLAUDE.md, archived

This is the verbatim text of `CLAUDE.md` as it stood at **v0.5.475 (commit
d3775b4)**, before it was compacted into an index. Nothing here has been
edited: every measured figure, every retraction, every grading pass is as it
was written, with whatever staleness it carried.

It is **not** loaded into an agent's context automatically. `CLAUDE.md` now
carries the rules; this file carries the evidence behind them. When a rule in
`CLAUDE.md` needs its numbers, its worked example, or the session that produced
it, grep here — the wording of every rule was preserved on both sides so a grep
for a phrase in one lands in the other.

New lessons go in `CLAUDE.md` as a rule, and their evidence here.

---

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

H2G ("Hubbard 2 Goattracker") — a VB6 desktop tool that converts C64 `.SID` files
containing music by Rob Hubbard into Bitops Goattracker (`.sng`, v2.34+) format.
Originally written by Stilianos "Stello" Doussis in Aug 2005, released as free/open
source ("can be modified and republished ... used freely by others without notice").

The tool is a **signature-based disassembly ripper**: it does not emulate the 6502 or
run the SID player code. Instead it scans the raw SID file bytes for known 6502 opcode
byte-patterns ("fingerprints") specific to each Rob Hubbard player-engine variant, uses
matches to locate the tune's instrument table, pattern table, and track table in memory,
then re-encodes that data into Goattracker's native binary song format.

User-facing docs live in `README.md` (usage, versioning, testing, survey) and
`H2G-CONVERSION-METHOD.md` (how the ripping method works). This file covers only
what an agent working in the repo needs that those don't say.

Repository layout:
- `python/h2g/` — **active development target**: a from-scratch Python CLI port of the
  VB6 tool (see "Python port" below). This is what new features should be built on.
- `VB6 Sourcecode/h2g.frm` — the original VB6 application (UI + logic) in a single form
  file (~1300 lines), kept as the reference implementation the Python port was derived
  from and is verified against. `h2g.frx` is VB6's companion binary resource file
  (icon/picture blobs referenced from `.frm` — not human-readable).
- `VB6 Sourcecode/h2g.vbp` / `.vbw` — VB6 project files (target: Win32 EXE, `h2g.v1.2.exe`).
- `arkiv/` — archived VB6 build (`h2g.v1.2.exe`, `h2g.v1.2.zip`) and sample `.sid` test files.
- `Commando.sid` / `Commando.sng` — reference input/output pair used for regression
  testing: `Commando.sng` was produced by the original `h2g.v1.2.exe` and the Python
  port must reproduce it byte-for-byte (`python/tests/test_commando.py`).

There is no build script, test suite, or CI for the VB6 side — it's a legacy GUI app
that would be maintained by hand-editing `h2g.frm` in the VB6 IDE if ever needed again.

## Python port (`python/h2g/`)

Plain-stdlib Python 3 CLI, no third-party runtime dependencies (`pytest` is a dev-only
test dependency).

- Run: `python -m h2g <input.sid> [-o output.sng] [-q]` (from `python/`). From the
  repo root, `.\convert.ps1` wraps the same thing and `.\play.ps1` also opens the
  result in GoatTracker.
- **Open a song for listening with `.\play.ps1 -Presets presets.json`, never by
  launching `goattrk2.exe` yourself.** **Most preset songs pack above `-S1`**
  (the population is counted, and guarded, in the per-frame-rate bullet under
  Emitting: "A rate read out of the player is per *frame*") -- so they advance
  a row every 2-3 frames or faster, and the editor calls the player once a
  frame, so a bare launch plays them at 1/multiplier speed. The `.sng` cannot encode the rate —
  Goattracker's fastest steady row is 3 calls (`TEMPO_FASTEST_STEADY`) — but the
  *editor* can be set to it with **SHIFT+F6**, and `play.ps1` reads the song's
  multiplier and prints how many presses. Bypassing it in v0.5.177 produced a
  half-speed audition of Last_V8, a listening verdict that reversed the
  measurement, and a `vsid` re-test that reversed it back: at speed, the
  187-note version is right and the 71-note one is not. A packed `.sid` played
  in `vsid` is the other correct way, and the only one for a `.sng` you cannot
  set the multiplier on. Output-shaping flags are documented in README.md;
  `python -m h2g --help` is the authoritative list — don't restate it here, it
  drifts.
- **Opening output in GoatTracker requires `--format gts5`.** GoatTracker's legacy
  GTS2 importer overruns its pattern array on the portamento commands this
  converter emits, so a GTS2 file loads and then crashes on play. `gts2` stays the
  default because the byte-exact fixture encodes it; `play.ps1` defaults to gts5.
  See README.md § `--format`.
- **Versioning — bump on every commit** (not just releases): run
  `python python/bump_version.py "short description"` before staging, and
  regenerate any doc embedding the version. See README.md § Versioning.
- **Regenerate the generated artefacts on every commit**, in this order, from
  `python/`:

  ```sh
  python survey.py <sid_dir> -o ../docs/SURVEY.md --legal-restart --gt2reloc   # corpus report
  python presets.py <sid_dir> -o ../presets.json                          # per-song best options
  ```

  `presets.py` also has a `--fidelity` mode, for options that change no
  *structure* and so are invisible to its scoring (currently
  `--no-test-restart`). Do not add it to the routine command: it traces four
  emulations a song. A plain run **carries forward** whatever `--fidelity`
  already recorded and prints how many, so the fast path cannot silently
  revert a measured per-song decision — but a run with `--no-carry`, or an
  output path with no previous file, will drop them.

  `--gt2reloc` is what fills the report's pack-back column at all — omit it
  and the column comes out empty, silently. `--legal-restart` is part of the
  same command because without it `greloc.c:244` refuses every tune that ends
  on Hubbard's `$FE` marker — the column would measure the option's absence
  rather than the converter. The report states which setting produced it.

  Both embed the version and both are derived from conversion behaviour, so a
  commit that changes either leaves them stating something that is no longer
  true. `presets.json` is the easier one to forget because it is not
  human-facing — but it is what `--presets` applies, so a stale entry silently
  converts a song with the wrong options. Regenerate **after** the tree is
  coherent and the tests pass, never while another change is half-applied: a
  run taken mid-edit records a state that never existed.
- **`FIDELITY.md` is generated too, but on demand rather than every commit.**
  `python fidelity.py <sid_dir> -t 180 --presets ../presets.json -o ../docs/FIDELITY.md`
  packs each conversion back to a `.sid` with gt2reloc and compares SID register
  traces against the original. It is the closest thing in the repo to a measure
  of whether a conversion *sounds* right, so regenerate it after a commit that
  changes what the converter emits — and never from a working tree with
  unrelated edits in `h2g/`, for the same reason as the artefacts above.
  Regenerate `docs/QUEUE.md` in the same pass, from `python/`:
  `python fidelity_queue.py --from-json ../build/fidelity.json -o ../docs/QUEUE.md --json ../build/queue.json`
  — it reads that same `build/fidelity.json` (plus `build/approvals.json` and
  `build/search_refusals.json`) and turns the report's misses into a ranked
  queue of causes, so it is only as fresh as the fidelity run it was taken
  from and belongs right after it, never before.
  Since v0.5.66 each run gets its own scratch directory, so two of them (or a
  `fidelity.py` and a `listen.py`) can run at once. Before that they shared
  one directory with fixed filenames and silently measured each other's
  files — plausible numbers about the wrong tune. Pass `--workdir` only to
  keep the intermediates, and never pass the same one twice concurrently.
- **Do not treat `FIDELITY.md` as the last word on fidelity.** It compares note
  *attacks* and, since v0.5.78, every SID register beside them — waveform
  class, noise frames, the envelope pair, duty-cycle movement, filtered
  frames, cutoff travel and (v0.5.83) pitch travel. It still cannot see tempo
  or the volume nibble — note *length* it does see, since v0.5.196's `hold`,
  though only below `-S4` — and none of the register columns is a
  listening test: `pul`
  counts movement without judging the sweep, `adsr` scores a register value
  and not when it arrives. **Prefer a travel measure to a count whenever the
  change is to a step *size*** — `slides` reported v0.5.83's slide-dialect fix
  as a regression because siddump splits pitch movement between two printed
  forms and it counts one; `bend` (travel) reads the same fix as 0.30x → 0.66x.
  `cut` exists next to `filt` for the identical reason. **And take the
  measurement from the tool rather than re-deriving it**: `bend` needed four
  corrections in six versions, and the three wrong ones all re-computed pitch
  travel by differencing siddump's frequency column (counting first attacks,
  then ties, then the bare frequency write a note onset makes on its own
  frame). The version that sums siddump's own `(+ xxxx)` lines needed none.
  v0.5.46 fixed a
  real defect that rewrote 66 rows of one file and moved the report by zero
  percent. A flat report is not evidence a change did nothing — when a fix is
  invisible to the metric, say so in the doc beside the fix.
  `python listen.py <sid_dir> --from-json ../build/fidelity.json` stages WAV
  pairs for the only check that covers the rest; it needs `--json` from a
  `fidelity.py` run and writes to gitignored `build/listen/`.
- **A lesson recorded in one emitter is not a lesson in the file.**
  `_drum_entries` was corrected in v0.5.172 to put the record's own `+2`
  waveform on the note's first frame, because the player writes it there and
  reaches the effect block only from the second -- and its docstring says so at
  length. `_wave_program_entries` and `_two_stage_entries` sit in the same file
  and carried the identical defect for 45 more versions, because nothing
  measured it and the fix had been written as prose about one function rather
  than as a shared helper. When a fix is really a *rule about the player*, give
  it a name every emitter has to call, and a column that fails when one of them
  stops -- `_first_frame_entry`/`_first_frame_lead` and `onset` are that pair.
  **And the rule had a second half nobody had stated**: one frame is
  `multiplier` play *calls*, so `_drum_entries` -- which had opened on the
  record's waveform correctly since v0.5.172 -- still put the drum tick inside
  frame 0 on every multispeed file, because its lead was one call at every
  `-S`. Its docstring said so outright ("its attack entry lasts one play call
  at every -S value") and read as a description rather than as the bug it was.
  20 of the 23 instruments still reading a frame early after v0.5.218 were on
  `-S2` files against 3 on the 45 single-speed ones; fixing it took corpus
  onset agreement 237 -> 254 matched with **melody, seq, adsr, nrun, tail and
  pitch all exactly unchanged**, which is the signature of a change that moves
  a waveform *within* frame 0 and nothing else. **And a fourth emitter still
  did not call it**: v0.5.226 found the plain `tick` block of
  `_wavetable_entries` reading its tick length from a hardcoded constant where
  `_drum_entries` derived it, and opening it one *call* into frame 0 where
  `_first_frame_lead` exists to open it one frame in. Extracting a helper is
  not the same as every caller using it -- grep for the constant the helper
  replaced, not just for the helper.
- **This repo has two players, and they do not agree about the schedule.**
  Every number here comes from `gt2reloc`'s packed player (`player.s`); the
  editor's `gplay.c` is the more readable and the more often read. The packed
  one does **not** execute the wavetable on a note's first call -- it jumps
  straight to the register writes after the init (`player.s:908-911`) where
  `gplay.c` falls through to `WAVEEXEC` on the same call. So `firstwave` is
  what reaches `$D404` on frame 0 and wavetable entry 0 lands on frame 1. That
  is invisible with the default `$09` firstwave and costs a frame with
  `--no-test-restart`, which writes the record's own waveform there: the
  frame-0 lead then repeats it and every effect runs one frame late. Read
  `player.s` before concluding anything about *when* a table entry lands.
  **They also disagree about the wavetable's right-side byte -- and the packer
  inverts it, which is the half this paragraph got wrong for eight versions.**
  In the packed player `$00` is **no frequency write at all**
  (`player.s:976-977` tests `bne`) and `$80` is `adc chnnote / and #$7f` --
  `(128+n) & 127 == n`, a no-op transposition that still writes. Both true,
  and both about the byte **after** `gt2reloc` has touched it:
  `greloc.c:1340-1341` does `insertbyte(rtable[c][d] ^ 0x80)`, commented "For
  normal notes, reverse all right side high bits". So for anything **writing a
  `.sng`** the mapping is inverted, and the byte that leaves a bend alone is
  **`$80`**, not `$00`:

      .sng $80 -> packed $00 -> no frequency write
      .sng $00 -> packed $80 -> writes the pattern's own note

  `_hold_wave_program_entry` wrote `$00` on the strength of the old reading, so
  a `>= $80` opcode's absolute pitch was re-asserted away by the base note one
  call later; at `-S2` an opcode is entry+hold, so the pitch landed on the
  frame's first call and was gone by its second, and siddump -- one sample a
  frame -- read a flat pitch and reported no defect. Fixed at v0.5.336: 8
  files move, exactly `{wave_program AND multiplier > 1}`, `vib` is the only
  dimension that moves on any of them, and the `program` bucket's missing
  reversals go 2021 -> 549. Confirmed on bytes rather than argued -- Ricochet's
  `.sng` right column against the same run in its packed `.sid` differs by
  exactly bit 7 ($00<->$80, $C2->$42). This is the same lesson as the
  `$E0`-`$EF` range two bullets down: **read `greloc.c` beside `player.s`, and
  settle it on the packed bytes**, because every rule here is a rule about what
  to *emit* and the packer sits in between.

  **RETRACTED, and it is v0.5.336's own commit message that says it.** That
  message closes "two whose programs are made entirely of `slide` opcodes and
  so carry no absolute pitch to keep (Saboteur_II `$0888`, Shockway_Rider
  `$0889`)". Both halves are false, and the sentence never reached a doc --
  which is why it is written down here rather than corrected in place: it is
  in the history, greppable, and the next reader of that commit needs the
  retraction to be findable from the same words. Decoded from the players'
  own bytes, **every** wave program in the five files opens with a `set`
  opcode, and a `set` carries the absolute frequency high byte:

      Saboteur_II   rec 4 ($0888)  set $81 $2C / set $81 $20 / slide $11 $0180 ...
      Shockway      rec 2 ($0889)  set $81 $30 / slide $41 $01C0 / slide $40 $0140 ...

  We emit that pitch, and have since before the sentence was written. The real
  defect was the *slide's* right byte, fixed at v0.5.341 -- a `< $80` opcode
  subtracts from a frequency accumulator and exits through a path that writes
  it, so the slide returns to the note, not to the last `set`.

  **The same message's second error is inherited by anything quoting it**:
  neither record is single-speed. Saboteur II packs at `-S3` and Shockway
  Rider at `-S2` (`presets.json`). The three single-speed wave-program records
  are Pandora `$0C99`, IK+ `$0505` and Nemesis `$0CC8`, and after v0.5.341 all
  five have the same one remaining cause -- the slide's *travel*, which is a
  linear frequency subtraction and so wants `WAVECMD_PORTADOWN` rather than a
  right-side note byte, whose semitone size depends on the note played
  (Saboteur's first slide is -1.16 st under `$1739` and -0.36 st under
  `$49B8`). The general rule: **a commit message is not a doc, and it is also
  not erasable** -- when one turns out to carry a wrong mechanism, retract it
  somewhere a grep for its own words will land.

  **The travel is emitted now, above `-S1`** (`_wave_program_travel_entry`).
  What made it look impossible was reading the wavetable's right column as the
  only place a pitch can live: it names notes, so a linear frequency
  subtraction cannot go there. `WAVECMD_PORTADOWN` can, and a slide opcode is
  one of the player's *frames* -- `multiplier` play calls -- so at `-S2` and
  above the waveform entry does not need them all and the spare call carries
  the portamento inside the same frame. It moves exactly
  `{wave_program AND multiplier > 1}` -- 8 files when it shipped, **9 now**;
  the set is what is stated, not the count, because the count moves whenever
  a speed-gate reading changes a multiplier. **8 and 13 at v0.5.407, re-counted
  from `presets.json`; 9 and 12 at v0.5.453**, re-counted again from the same
  file (89 songs now against 83 then; the population this option reaches has
  shifted with the corpus, not been re-derived). The single-speed ones are
  still byte-identical, because at `-S1` a second entry would halve the
  program's rate (the trade v0.5.203 measured and refused). ACE II `$EB0A` now
  reproduces the original frequency for frequency -- `0EA3 40A3 0B23 0923
  03CE` -- where it held the base note and rang its whole release two octaves
  high. A/B over the 8: `melody`, `seq`, `pitch`, `retrig`, `wave`, `noise`,
  `adsr`, `gate`, `nrun`, `hold`, `onset`, `tail`, `pul`, `filt`, `cut` and
  `drift` all flat on all 8, `vib` moves on 7 (Ricochet 0.78 -> 1.02, Star
  Paws 0.89 -> 1.04, three others within 0.07 of 1 either way).

  **And the entry that re-anchors is the one to watch, not the portamento.**
  The first version wrote `WAVE_NOTE_BASE` plus a portamento of the whole
  running sum on *every* slide -- exact in the player's terms, and it read as
  a completely flat pitch on the trace, because the note lands on the frame's
  first call and the correction on its second while siddump samples once a
  frame. The shipped form anchors only where it must (the first slide, and
  any slide after a `>= $80` opcode, which leaves an absolute pitch in the
  register) and otherwise carries that opcode's own operand from where the
  last one left off, so the frequency only ever moves the way the player
  moves it. **Two encodings can be equally correct per call and differ
  entirely in what a per-frame instrument can see.**

  The Hollywood or Bust case that produced the old wording is still real and is
  a different one: choosing `$80` there took melody to 25% against 47% by
  re-asserting the base note every frame -- but that was a *waveform* entry
  reasoned from `gplay.c`, the editor, with no packer transform in the
  argument. On a **delay** entry the two are equivalent: `player.s` reads as
  though the jump path leaves carry set (a semitone up), and tracing W_A_R both
  ways gives 0 of 1500 frames differing on all three voices.
- **When five derivations fail against one measurement, ship the measurement.**
  Twenty player builds park `$08` in a voice's stored waveform until its first
  instrument is named, so a note before then sounds NOTHING; Goattracker has no
  such state and sounded them. Five routes to deriving that flag statically were
  each scored against the same ablation ground truth and each refuted -- four
  cheap static rules, an init interpreter, a play interpreter, and the value the
  store writes. `detect.PRE_INSTRUMENT_SILENCE` is the 20/30 split shipped as a
  DATA TABLE, keyed on `(cell, clearing-store)` -- two addresses read out of the
  file, so the key names the player BUILD and files sharing a build share a
  verdict (no key in the population of 50 spans both). **A measured table is
  honest where a fifth guess would not be**, and the honesty is in the check:
  `tests/test_pre_instrument.py` re-ablates both endpoints every suite run.
  Three lessons around it. **An ablation tells you THAT a byte matters, never
  WHERE it runs and never WHAT it writes** -- four consecutive runs produced a
  correct measurement and a wrong label for it (the guard byte, "the init clear
  loop", "clears the cell"); reachability is a set of PCs and the value is one
  memory read, and both must be instrumented in the SAME run as the ablation.
  The value is `$08`, the test bit, not `$00`. And **a byte-hash over PRESET
  options does not bound a change's reach over FORCED ones**: this change
  reported MOVED 1 under presets and also silently made `--initial-instrument`
  inert on Bangkok, which no preset run could see.
- **`_initial_for` is off by one on every song, and the option it feeds has
  therefore never been measured in a state where it could help.** It returns
  `initial_instruments[voice] + 2` unconditionally and its docstring claims that
  matches "the `+ 2` in `patterns.decode_entry`" -- but `convert()` passes
  `instr_base = 1 if compact_instruments else 2`, and `compact_instruments` is in
  `presets.json`'s `always` block. Delta's `(3, 9, 0)` yields `[5, 11, 2]`; voice
  2 should get instrument 1 and gets 2, a drum/wave-program record carrying
  `$81`. Measured at v0.5.435: with compact numbering ON the flag invents
  `[15, 0, 1488]` noise frames, with it OFF `[0, 0, 0]`. So README's "no measured
  beneficiary" is a statement about a bug, not about the mechanism. NOT FIXED.
- **A fixture is not the corpus.** `_noise_tick_frames` took the modal speed
  gate over a file's subtunes; the corpus rip of Commando carries 19 (four
  songs and fourteen one-frame sound effects, which outvote the music) where
  the repo's `Commando.sid` fixture carries 3. The test pinning the derivation
  reads the fixture, so it passed for as long as the defect existed while
  every fidelity number for that file -- and the drum a listener validated by
  ear -- was emitted at the wrong length. The rule is now the gate at the
  subtune the file *starts* on (`resolve_subtune`'s rule), which is exact on
  27 of the 28 corpus files whose run is short against the mode's 24. When a
  reduction over per-subtune data is pinned by a fixture, check the corpus
  copy of the same tune has the same subtunes.
- **A PSID header's subtune count is not a promise, and there are now THREE
  bounds on it.** The track table has no length field, so the header routinely
  over-declares and reading past the end yields whatever bytes follow. Applied
  in order, tighter wins: the player's own init dispatch
  (`detect.find_music_subtunes`, a `CMP #imm / BCS / JMP` at the entry — 8
  files, 97 subtunes), the digi engine's `subtunes_available`, and the layout
  extent (`tracks.track_table_extent`, where the track table runs into the
  pattern table — 22 files, 204 subtunes). Each dropped subtune is attributed
  to the bound that dropped it, which is what makes `SUBTUNES.md`'s by-cause
  table readable rather than a single bucket.
  **Two things worth carrying.** The dispatch and the extent were derived
  independently, by agents that never saw each other's work, and they AGREE on
  seven of the eight files that carry both; Spellbound is the one disagreement
  (layout 4, dispatch 3) and the dispatch wins, because it says what the player
  *does* where the extent says only what the table has *room for*. And the
  census's old headline — "essentially all of the loss is reading past the
  end" — is now three quarters true rather than all: 97 subtunes have a
  positive, player-derived cause.
  **THE "STILL IN survey.py's TEMPLATE" HALF IS HISTORY: THE CODE EDIT
  LANDED, GRADED AT v0.5.469 BY READING THE TEMPLATE RATHER THAN THIS
  BULLET.** This used to end "That sentence is still in `python/survey.py`'s
  template and therefore in every regenerated `SUBTUNES.md`; fixing it is a
  code edit, not a doc edit." Grep for the old headline over `survey.py`
  returns **nothing**, and over `docs/SUBTUNES.md` **nothing**. The template
  now says the opposite in its own words — *"But not all of the loss below is
  that kind: the player's own init dispatch ... names {sfx_count} subtune(s)
  across {sfx_files} file(s) as sound effects rather than music, which is a
  positive, player-derived reason and not a garbage read past the table's end.
  That is {sfx_pct}% of the {loss_total} lost below; the remaining {rest_pct}%
  is still read-past-the-end, as the old headline said of all of it."* — with
  the counts INTERPOLATED rather than written down, so they cannot go stale
  the way this bullet did. `SUBTUNES.md` carries the by-cause table the
  paragraph above promises, `97 | 8 | sfx` among its rows.
  The lesson is this file's own grading rule pointing at itself: a bullet that
  prescribes a fix decays exactly like a measured figure, and it decays
  SILENTLY, because nothing re-reads the code it prescribes against. Prefer
  "check X against Y" to "X is still wrong" when writing a to-do into prose.
- **`onset` is the column that sees a mechanism emitted one frame out of
  phase**, and until v0.5.217 nothing could. `wave` averages per-frame
  agreement over the whole window, so a wrong opening frame on a 43-note
  instrument is a rounding error against 3000; `nrun` compares run *lengths*
  and is position-independent by design, so a run that is right but a frame
  early scores 100%. Both read `$D404` and neither could see that
  `_wave_program_entries` and `_two_stage_entries` opened on the effect where
  the player opens on the record's own `+2` waveform. It reports the
  *direction* (`onset_ours_early` / `_late`), because a wrong waveform and a
  right one a frame out have different fixes -- and the corpus split is
  **32 early, 0 late**, which is what a systematic defect looks like and what
  noise does not. It takes **no startup-lag correction**: each side is read at
  its own attack frames, so the latency cancels, and the first wiring of the
  column passed a lag in and would have manufactured the error it detects.
- **To read what a conversion *says* rather than what it measured, use
  `songview.py`** (`python songview.py <sng|sid> -o out.html --presets
  ../presets.json`). It decodes the whole `.sng` to one self-contained HTML
  page: orderlists with transposes resolved, wavetable entries with
  **cumulative call timing** (a delay entry is current for `value + 1` calls,
  the off-by-one that stood from v0.5.82 to v0.5.130), instruments tagged with
  the effect bits recovered from their provenance stamp, and every pattern
  labelled with **all three** of its identities — GT's hex number, the
  post-dedup index and the Hubbard source. It scores nothing, so unlike a new
  dimension it cannot be silently wrong in a way that changes a decision; when
  a column disagrees with a wavetable, read the wavetable here before
  theorising. Its parser is a *second* reader of the format, not a re-use of
  `build_sng` — `tests/test_songview.py` checks the two against each other and
  against the byte-exact fixture, which is the only thing making the
  independence worth anything.
- **`--vice` is the register dimensions at 312 samples a frame** (v0.5.131),
  from VICE's per-rasterline `dump` device, both sides. Use it for any change
  that moves a register *within* a frame -- siddump samples once per frame, so
  v0.5.130's attack fix moved `wave` on 0 of 82 files. The per-frame reduction
  is forced (the two sides write at different rasterlines, so rasterline
  against rasterline would report that offset) and was **measured, not
  chosen**: under an inaudible 0-48 rasterline shift `last` -- what siddump
  reports -- moves up to 2.64pp and `overlap` 0.13pp, so the default is
  `overlap` and `any` is disqualified for saturating. Resolution and stability
  are different properties; do not assume the coarser instrument is the
  steadier one.
  **And translate the old rule exactly before believing a difference.**
  `wave_compare` drops a frame both sides spend silent; v0.5.131's `--vice`
  translated that as "both whole histograms silent", which scored a frame one
  side flickered through as a full agreement and inflated Bangkok_Knights from
  2.3% to 14.8%. v0.5.132 then published that inflation as evidence of the
  finer trace. The graded rule is that the *overlapping silent share* leaves
  numerator and denominator alike (`_graded_agreement`), and the check that
  catches this class is: run the new instrument under the old instrument's
  rule and confirm it reproduces the old number first. See
  H2G-CONVERSION-METHOD.md section 7.nn.
- **"No column moved" has two causes, and a third: the register is one every
  column deliberately ignores -- and a FOURTH, added at v0.5.459: the WINDOW
  did not contain the material.** The fourth is the one with no fingerprint in
  the report, because every column reads as flat exactly as it does for a
  change that reaches nothing, and `output_sha` says only that the bytes moved.
  It is not the subtune case two bullets down -- that is a change outside the
  subtune `--baseline` traced, and `subtune_content_shas()` names it. This is a
  change INSIDE the traced subtune whose music falls outside the traced
  SECONDS. Measured: `pitch_seq` on Mega_Apocalypse moves bytes and leaves
  **every numeric column identical at `-t 60`**, and is plain at `-t 180`; four
  files (Flash_Gordon, Lightforce, Saboteur_II, W_A_R) move bytes and no column
  at 60 s, which is why a 60 s search DROPPED an adoption it cannot see --
  `fidelity_better` can never prefer a candidate that moves no column. Before
  concluding a change is invisible to every dimension, widen the window and
  re-run; the window is the cheapest of the four causes to exclude and the only
  one that costs nothing but time.
  `--rest-keyoff` moves 19 files' bytes and one
  file's report row, because a Goattracker KEYOFF clears the *gate* and
  nothing else -- and `wave` excludes the gate bit by construction, `hold`
  counts frames with a waveform selected, `adsr` reads registers it does not
  write. The blindness is structural rather than accidental, and it made a
  whole class of change unscoreable without anyone deciding that. **When a
  column documents what it ignores, read that list as a list of things you
  will not be able to ship on evidence** -- and then *build the column*
  rather than shipping on a hand-rolled probe. `gate` (v0.5.270) took
  `--rest-keyoff` from "flat on 18 of 19 files" to "12 files, all 12 upward"
  and moved it into `presets.FIXED`. The gap between correct-by-the-player
  and shippable was one dimension, not a listening session. See § 7.fffff.
- **Do not conclude a change did nothing from a flat table — make the tool
  say it.** Since v0.5.77 every dimension declares the SID registers it reads,
  every row records which dimensions it actually compared, and the report ends
  with *What this run compared* naming the registers nothing in it reads —
  regenerated from the rows, so read it there rather than from any list
  written down elsewhere. `fidelity.py --baseline old.json` A/Bs a
  saved `--json` run against the current tree and hashes the converter's
  output per row, so it distinguishes **"no dimension this report measures can
  see this change"** from **"this change reaches nothing"** — the two readings
  of one flat table, and this repo has shipped the second believing the first
  twice. It refuses (exit 2) across different `-t` or subtunes, and *names*
  rather than refuses a conversion-option difference, because an option A/B is
  the mode's main use. Adding a report column means adding a `Dimension` entry;
  `tests/test_fidelity.py` fails if the registry and the printed header
  disagree. See README.md § *A/B against a previous run*.
- **"No dimension can see this change" can be true of the report and false of
  the file, when the bytes that moved are in a subtune `--baseline` never
  traced.** A row's `output_sha` hashes the *whole* `.sng`, so it correctly
  says the converter's output changed, but every `Dimension` reads only the
  one subtune the run traced -- so a change confined to another subtune
  prints the same "structurally incapable of registering it" verdict as a
  change genuinely invisible to every register, and a reader has no way to
  tell the two apart. This is not hypothetical: `boundary-tie-loop-around-
  restart-position` (cycle 4) cost Star_Paws -38pp of melody in a subtune
  outside the traced one, and the verdict read as though nothing could be
  said. Fixed by `subtune_content_shas()` -- one sha1 per subtune, over its
  own three orderlist tracks plus the raw bytes of every pattern those
  tracks reach (a pattern several subtunes share folds into all of their
  hashes, so a shared-pattern change is attributed to every subtune that
  plays it, not just the first one that names it). `compare_runs()` now
  prints which subtune(s) actually differ per file, in the "no dimension
  sees this" branch and in the partial "blind" case alike, and says loudly
  when the traced subtune is **not** among them. A row from before this
  field existed (`subtune_shas` absent) falls back to naming the traced
  subtune rather than asserting silence it has not earned -- the same
  backward-compatibility shape `output_sha` itself uses.
- **A low score in `FIDELITY.md` is a claim about the harness until it is a
  claim about the converter.** Six separate defects have now been *in the
  measurement*, the largest being that **every per-frame column was charged
  for the packed player's startup lag** until v0.5.175: gt2reloc's player
  reaches its first note some 3-8 frames after the original, and comparing
  frame k to frame k made that a disagreement on every file (mean `wave`
  67.0 → 70.2%, `adsr` 71.9 → 76.4%, Commando's `wave` +32pp). It is
  `startup_lag`, the difference between the two sides' first attack frames —
  **estimated from that signal, never fitted**, because a shift chosen to
  maximise agreement can only raise the score. The estimator was validated
  against that search: it lands on the fitted optimum for 20 of 36 files and
  gives a mean within 0.1pp of it. **And the same columns can be too kind:**
  `wave` reached 99.5% on Commando for a v0.5.176 candidate that deleted 79
  notes, because fewer attacks mean fewer transitions to disagree about. Read
  any register agreement next to both sides' note counts — a change that
  removes the events a column scores will always appear to improve it. Also: NTSC originals named in the wrong key (v0.5.63), subtune 0
  traced where the header names another default (v0.5.64), a 10 s window
  shorter than a file's opening rest, and (v0.5.97) **rows whose two sides are
  not the same piece of music**, because the `.sid`'s own init routine
  renumbers the subtune before the player sees it. **Run `fidelity.py
  <file> --diagnose` before calling any row a conversion bug.** It asks the
  questions in the order they have to be asked: the subtune correspondence
  matrix first, then a per-voice cause. **All four** of the files the report
  filed under "plays something else" were the harness, and they were three
  different harness defects. Two were the correspondence: Dragons_Lair_Part_II
  is 14% on the diagonal and **88%** at its real counterpart o9, all three
  voices matching (0.89/0.89/0.88, pitches 96/81/95%), and
  Commodore_64_Music_Examples is a clean off-by-one, s1→o0 at 93%.
  Flash_Gordon's traced subtune is its worst of nine.
  **The 60%-and-"voice 2 still reads different music" this paragraph carried
  from v0.5.325 was a THIRD harness defect, in `--diagnose` itself.**
  `subtune_matrix` and the per-voice section traced OUR side with siddump's
  default 1 call a frame while `_measure` traces it at the packed `-S`, so
  every cell for a multispeed file compared the original at speed against our
  conversion at 1/multiplier of it. Spellbound's diagonal read 57% where the
  report's own row for the same pair reads 93%, and its voice 0 was filed as
  "under-produced: 18 attacks against 93" — half-speed, not under-produced.
  Fixed by passing `multiplier` through; the original stays at `-m1`, which is
  the rule of *The multiplier belongs to our side only* two bullets up. The
  lesson is that one: a diagnostic that re-derives what the harness already
  resolved will get one of the three inputs wrong, and here the wrong number
  reached a doc and stood for two sessions as evidence of a converter defect. The other two were
  **the original ending inside the window**: Hubbard's `$FE` means *tune
  ended*, a Goattracker orderlist cannot say that, so our conversion restarts
  and every sequence column was charged for a loop the original never plays.
  Geoff Capes read `retrig` 3.21 / `melody` 49% and reads **1.02 / 100%** over
  the 17 s the rule gives it; Kings of the Beach ingame **7.82 / 23% → 1.04 /
  98%** over 8 s. `fidelity.original_ended` is the rule, and it is gated on the
  original *stopping* — a trailing silence longer than twice its own largest
  gap between attacks, and 5 s outright — never on the two sides disagreeing,
  because shortening a window can only remove our surplus and so flatters every
  column it touches. The report names the rows it shortened. See v0.5.328.
  `--search-subtunes` cannot substitute: it varies *our* index while holding
  the original's fixed, and in these files the original's is the one that
  moved. On the per-voice question, a modal semitone delta's share degrades
  when either side drops notes, so a *low* share is not evidence of
  scrambling — `--diagnose` sweeps a constant transposition through a difflib
  alignment instead and reports the peak, signed as ours against the
  original's.
- **A register zeroed at a *rest* is not a register zeroed at a *note end*,
  and the option that fixes one destroys the other.** ACE_II's lead rings a
  release-9 tail through 575 of voice 1's 2996 frames where the original's
  ADSR reads `$0000` -- and `--cut-release` is inert on it, because
  `det.envelope_cut` is false. The reflex is to widen `ENVELOPE_CUT_SHAPES`
  until it matches. That would be wrong: `cut_release` zeroes the release
  nibble in the *instrument*, so it applies at **every** note end, and this
  player cuts only at the bit-6 rest -- its ordinary note end just clears the
  gate (`$E1E6 LDA #$FE` into the mask `AND`ed at `$E464`) and the release
  really does sound. Two mechanisms, two populations, and they are
  **disjoint**: `envelope_cut` 33 files, `rest_silence_envelope` 21, zero
  overlap — **re-verified live at v0.5.410**, all three numbers unchanged —
  which is the check that says they are different players rather
  than one probe missing a spelling. The faithful write is a `CMD_SETSR $00`
  on the rest row, self-restoring exactly as the player's is (the next note
  reloads it, gplay.c:398 / player.s:882). See README § `--rest-envelope-
  silence`. **The same reading corrected an old name**: `_rest_silence_kind`'s
  `"testbit"`/`"envelope"` split is over the *waveform* byte left in A at the
  store; the envelope zero is the half all 21 share, and reading the two
  names as two families put 17 files in the wrong bucket for as long as they
  existed.
- **Row 0's command column belongs to the subtune's clock, and nothing else
  may take it.** `apply_tempo`/`apply_tempos` *skip* a pattern whose command
  column is occupied, so a row-0 command silently costs that subtune its
  `CMD_SETTEMPO` and it plays at Goattracker's default 6. This has now caught
  three changes -- v0.5.284's rest waveform (melody -43pp over 8 files),
  `_apply_boundary_ties` on Star_Paws (`drift` -111 -> +1667), and the rest's
  `CMD_SETSR` (ACE_II `drift` 0.00 -> **1250**, mean melody **-47pp** over 12
  of 19 files, on a change whose real reach is one register between notes).
  It is `patterns.TEMPO_OVERWRITABLE` now, one named set, and **a new row-0
  command must declare itself there as well as in `ONE_SHOT_COMMANDS`** --
  the two are different questions (does it repeat down the hold rows / may
  the tempo take it back) and the second is the one that looks like a
  catastrophe.
- **A per-subtune value written into a global structure is read by every
  subtune that reaches it.** Goattracker's patterns are global, its orderlists
  are per subtune, and a `CMD_SETTEMPO` under `$80` sets all three channels
  (`gplay.c:494`) — so `apply_tempo`'s "a pattern shared by several positions
  simply re-applies the same tempo, which is harmless" was true within one
  subtune and false across two. Seven corpus files and eleven subtunes were
  executing another subtune's clock, Human_Race's by 25%: **note gaps of 24
  frames against the original's 32**, on an identical note sequence. Fixed at
  v0.5.330 by `apply_tempos`, which compares the values before writing any of
  them and clones a contested entry pattern. Two lessons beyond the fix. **A
  guard tested on one variant does not cover the other**: v0.5.320 tested
  exactly this hypothesis — "the value lands on a row another subtune plays" —
  found the *widened* write byte-identical when restricted to exclusive
  patterns, and concluded sharing was not the cause; the **default** write had
  the same exposure and was never tested. And **read all three voices before
  concluding what a subtune does**: v0.5.323 read Knucklebusters' subtune 0 as
  "`CMD_SETTEMPO` row 0 → 6" from voice 0 alone, where the three entry patterns
  read `[6, 3, 3]` and the player executes 3. That misreading is why its
  50 → 81 pp melody gain stood for two sessions as a lever with "no identified
  mechanism".
- **A wrong clock masks the defects underneath it.** Correcting Human_Race's
  tempo took its `drift` −250 → **0.00**, `wave` 63 → 92% and voice 0 to exact
  (40 attacks against 40, the same gap histogram) — and its `melody` 65 → 56%,
  because voice 1 turns out to re-strike on nearly every row and the right clock
  is what made that audible to the trace. The subtune's pattern bytes are
  identical either side of the change, which is how you tell an unmasked defect
  from an introduced one: **diff the structure, not the score**.
- **A bit tested with `BIT`/`BVC` is invisible to an `AND #$xx` scan.** Effect
  bit `$40` went unread for the whole project because detection looks for
  `AND #$40`; bit 6 (and bit 7, via `BPL`/`BMI`) have 6502 idioms of their own.
  When a record byte's bits are being catalogued, scan for all three forms. And
  identify the cell before trusting a hit: `BIT addr / BVC` is everywhere, so the
  address only counts as the effect byte if the player also tests it with masks
  whose meaning is already known.
- **An encoding is only as good as the *packer's* reading of it.** `$E0`-`$EF`
  is "set the waveform to `$00`-`$0F`" in the editor (`gplay.c:527`) and this
  converter believed that for the packed player too. `gt2reloc` rewrites the
  range (`greloc.c:1270-1271`): low nibble, then `+$10` back **only if the song
  uses a wavetable delay at all** (`nowavedelay`, over the rows an instrument
  reaches). A song without one ships `$E0` as a literal `$00`, which
  `player.s:944` reads as *no wave change* -- so the entry writes nothing and
  the previous waveform keeps sounding, while the identical entry in a song
  that does use delays works. Skate or Die intro's terminating `slide $00` and
  Nineteen's `$E1` drum tick are the two outcomes. Silence from a wavetable is
  `$18` -- triangle with the test bit, which both players write and which
  outputs nothing. Read `greloc.c` beside `player.s` before trusting a range,
  and settle it on the packed bytes. See § 7.bbbbb.
- **A byte copied from the player into a Goattracker table is in Goattracker's
  encoding now.** `_wave_program_entries` writes a program opcode's waveform
  into the wavetable's left column, where `$F0`-`$FF` are *commands*: an
  opcode of `$FF` becomes a **jump** and its pitch byte becomes the jump
  target. Wiz's is `$FF`/`$DE` -- 222 in a 112-row table -- and `gt2reloc`
  refuses the file with exit code 0 and no message. Three corpus files carry
  such opcodes and two of them (Kings of the Beach intro, Mega Apocalypse)
  shipped with `--wave-program` on. Fixed in v0.5.237 by routing the command
  range through the `$E0`-`$EF` encoding `_wave_byte` already used for
  waveforms below `$10` -- and **the general form is now
  `tests/test_table_validation.py`**, which replicates `exectable` over every
  corpus conversion. When a pack fails silently, walk the tables: it turns
  "gt2reloc will not pack it" into an instrument and a row.
- **A `-` in the report is a finding, not a gap.** Powerplay Hockey printed
  `-` for `onset`, `nrun`, `hold` and `tail` from the day each was written,
  and `adsr` 0%, while `melody` said 72% and `--diagnose` confirmed the
  traced pair was the right music. Those four columns key instruments by
  their ADSR pair, so `-` means *no shared key*: the original sounded four
  envelope pairs that appear at no offset of any record in the table
  detection had found. The file carries **two copies of the player** and the
  chains took the orderlists from one and the instruments from the other --
  right notes, wrong instruments. Picking the table nearest the pattern
  pointers (the rule `find_song_speeds` already uses for gates) takes it to
  melody 99%, `adsr` 99.9%, `retrig` 1.01, and moves no other file. See
  § 7.iiiii.
- **A guard that reads like a sanity check can be a population filter.**
  `detect._effect_byte_address` opened with `if det.instr_stride != 8: return
  None`, which switched off *every* routine that reads the instrument effect
  byte -- two-stage attack, bit $02's alternation, bit $40's pitch -- for the
  9 corpus files whose records are 16 bytes. It computes record 0's `+7` and
  searches for `LDA base,Y`; neither step depends on the stride, so it
  excluded a dialect rather than an error, and behind it sat the onset
  census's largest remaining group. Lifting it took `onset` to 100% on seven
  of the nine and landed five files within 3% of the original's noise-frame
  count from zero. When a probe declines, ask whether it declined the *file*
  or the *family*.
- **A walk that steps a fixed number of bytes over an instruction has assumed
  its addressing mode.** `find_wave_program` stepped 3 for the `STX save`
  between the gate's branch and the pointer load -- `STX abs`, which 28 of the
  29 files carry. Mega Apocalypse stores to zero page, so the walk looked for
  the branch opcode inside the `AND`'s operand and reported the gate as
  *unread* -- and unread is `_wave_program_entries`' refusal condition, so
  forcing `--wave-program` on that file changed nothing on any measure and it
  was filed for two sessions as an unimplemented mechanism. Same shape as
  `detect._burst_cutoff_start` (v0.5.210). When a fix widens a walk, run the
  old one beside the new one over the corpus and require the difference to be
  exactly the files you meant.
- **A veto on a ratio must be sized, not merely signed.** `presets`'
  oscillation guard first asked "is the candidate worse", via `_closer` --
  whose margin is a fraction of the *remaining* gap, so on a ratio already far
  from 1 any wobble clears it. Chicken Song's 0.32 -> 0.29 blocked a 100-point
  `hold` gain while After_8's 0.93 -> 0.29, the same absolute move, is the one
  that matters. `_oscillation_lost` asks whether the candidate ends up **more
  than twice as far** from the original's rate (17x against 1.09x) -- a claim
  about audibility rather than a constant fitted to the corpus. And when a
  guard needs a bound, check the quantity's noise floor first: requiring melody
  not to fall *at all* blocked seven of eight files over thousandths of a
  difflib ratio.
- **Compare a ratio in log space.** `presets._closer` scores how near a ratio
  sits to 1 logarithmically, because 2.0x and 0.5x are the same size of wrong
  where `abs(r - 1)` calls one twice the other. Applies to every `x`-suffixed
  column in `FIDELITY.md`, not just the scorer.
- **A rate that looks wrong may be a mechanism that is absent.** `vib` 0.17x on
  the balloon song was read as a vibrato-rate bug; the one instrument that *has*
  a vibrato byte was within 20% of the original, and the missing 1812 reversals
  belonged to effect bit `$10` -- an arpeggio never read at all. **Attribute a
  ratio per instrument before tuning the mechanism you assume produces it.**
- **A mechanism driven by a *global* counter cannot be put in a per-note
  wavetable.** Bit `$10`'s phase is global; a wavetable restarts at every note,
  so which step a note opens on is unreproducible and no rotation is right more
  than 1/steps of the time. Emitting it takes median `vib` 0.22x -> 0.58x and
  costs 5 points of mean melody. That is a per-song trade, not a fix -- and
  `fidelity_better` cannot select it, because it scores a melody *gain*. Two
  mechanisms now wait on a scorer that weighs oscillation and noise pitch. See
  § 7.ttt.
- **The vibrato DEPTH is about 2.4x too shallow, no column can see it, and the
  obvious repair is refuted twice over.** A listener reported ACE II's lead as
  under-vibratoed; measured within notes (segmented on GATE RISING EDGES, not
  on note names -- siddump prints the *nearest* note, which flickers during
  vibrato and chops every note into fragments too short to measure), its
  instruments 9/10 and 6 swing 1.6% of pitch against the original's 5.6%.
  Restricted to the population that carries a vibrato byte at all --
  `record + det.vibrato_offset` non-zero, the § "a discriminator is only
  meaningful on the population the behaviour occurs in" rule -- the corpus
  median is **2.39x over 33 files, and every multiplier group exceeds 1**,
  including `-S1` at 1.91x where the multiplier term is zero. **A first pass
  that did NOT restrict to that population is worthless and was discarded**:
  it reported "depths" of 273% and 397% of pitch, which are portamento slides
  and drum sweeps, and its by-multiplier medians all sat at ~1.0.
  `vib` cannot see any of this -- it counts pitch *reversals*, i.e. the RATE,
  which we already get right (ACE II reads 1.09x). This is the § "prefer a
  travel measure to a count whenever the change is to a step size" case, still
  unbuilt for oscillation depth.
  **Dropping the `+1` from `rshift = shift + 1 + _rate_shift(multiplier)` is
  not the fix**, and the second refutation is now on the record with numbers.
  It moves exactly the 55 files carrying this engine and reproduces v0.5.129's
  rejection *to three decimals* -- Powerplay 0.993 -> 0.922 and Sigma Seven
  0.990 -> 0.972, the figures already written down -- while adding two
  casualties that were not: International Karate 0.980 -> 0.826 and
  **One_on_One_Jordan_vs_Bird 0.986 -> 0.299**. Zero files improve on melody,
  sequence or pitch. The cause is that a deeper swing has already moved the
  pitch by the frame siddump names the attack on, so it renames attacks. The
  Commando fixture is unaffected either way (`vibrato_offset` is None on both
  its rips), so the fixture is not what blocks this.
  **The lead was right, and it is now the fix (v0.5.369).** If the swing renames
  attacks because it is already deep AT the attack, the lever is `vibdelay`, not
  `rshift`: siddump names a note from the frequency on the frame the gate rises,
  so delaying the oscillator until frame 0 is over removes the CAUSE rather than
  paying for it -- the attack keeps the note's own pitch and the deeper swing is
  then free. `rshift` loses its `+ 1` and the classic engine's `vibdelay` becomes
  `multiplier + 1` calls. The four files the rshift-only route destroyed are
  UNMOVED: One_on_One_Jordan_vs_Bird 0.9864, International Karate 0.9800,
  Powerplay 0.9930, Sigma Seven 0.9903, against 0.299/0.826/0.922/0.972 under
  rshift alone. Corpus: 55 of 83 files move -- exactly this engine's population --
  depth median **0.399 -> 0.817**, `vib` |log ratio| median 0.199 -> 0.171, and
  **zero files worse on any of melody, seq, pitch, wave, onset, hold, gate, adsr,
  nrun or tail**. **Scope it to the classic engine**: the first cut delayed the
  LFO table too and broke its documented "starts on the note" property.
  **AND THE COST IS ONE NO COLUMN CAN SEE.** The oscillator now starts
  `multiplier` calls later -- 1 frame at `-S1`, 1.33 at `-S3` -- and nothing in
  FIDELITY.md measures when an oscillation STARTS, so the corpus A/B that
  justifies this change is structurally blind to its only downside.
  `_vibrato_delay`'s docstring already records a listener reporting the vibrato
  starting late. A clean sweep on every column is not evidence here; it is the
  shape of a measure that cannot look. If a late onset is ever reported, the
  delay is tunable below `multiplier + 1`, trading depth back for onset.
  **That measure now exists**: `depth` (`depth_ratio`), the column immediately
  right of `vib`, added because this deficit was invisible to every other one.
  It reads $D400/$D401, segments on gate rising edges, and is restricted to the
  records that carry the mechanism -- which turned out to need MORE than the
  vibrato byte being non-zero: a record also setting a bit the player reads as
  a pitch mover reported Commando at 59% of pitch and Zoids at 67%, eight
  semitones and an octave, which no vibrato is. Excluding those takes them to
  2.19% and 2.18% and leaves ACE_II untouched. ACE_II reads **0.27x** where
  `vib` reads a flat 1.09x, and the 15-file subset median is 0.399 = 2.51x,
  against the 2.39x this paragraph recorded from a scratch probe. Two rows are
  unexplained and were not chased: Thrust reads an original depth of 22.44% and
  Warhawk 11.24% on clean populations.
- **A column can read 100% because the trace cannot see the defect.** `hold`
  measures a note-length deficit that is a fixed number of play *calls* -- the
  next-note fetch is `gatetimer & $3f` calls early -- so at `-S4` it is a
  quarter of a frame and siddump, sampling once per frame, reports zero. The
  corpus splits exactly that way. **Re-measured at v0.5.410** from
  `fidelity.py --hold-census` over 526 instruments in 82 files, the `fetch`
  kind (the -1 deficit) runs **109 of 138 instruments at `-S1`**, 144 of 154
  at `-S2`, 12 of 66 at `-S3` and **0 of 28 at `-S4`**, 0 above it. The old
  figures here were `-S1` 106 of 121 and `-S4` 17 of 17, which were right in
  shape and stale in both counts. **A zero up there means "not visible", not
  "correct"**, and it predicts that the preset search can never take
  `--no-test-restart` above `-S3` -- all nine files that carry it are `-S1`
  but for Delta. The census makes the same point a second way: the `-S1` rows
  WITH `--no-test-restart` show `fetch` 0 of 59, because that option deletes
  the very frame the column reads. State the
  blindness in the Dimension itself; a column reading well for the wrong reason
  is worse than one reading badly.
- **The multiplier belongs to our side only.** `_measure` traces the original
  at `-m1` and the conversion at `-m{multiplier}`, because the original is a
  50 Hz VBI tune and the `-S` factor is a property of what `gt2reloc` packed.
  A probe of mine traced *both* at the multiplier, which plays the original
  three times too fast, and reported a clean bimodal distribution of
  one-frame gate edges that does not exist -- with a mechanism-shaped story
  already attached to it. The tool's own census says zero such edges on that
  file. **What caught it was that two numbers could not both be true**, not
  that either looked wrong. Add the question to the harness, which already
  resolves the subtune, the multiplier and the startup lag; a probe
  re-derives all three and need only get one wrong. See § 7.ggggg.
- **A census of what a column misses is a queue, not a report.** Grouping
  `onset`'s disagreeing instruments by the record byte that causes them turned
  "18% disagree" into "$01 x19, $04 x11, $80 x6, $0A x6" -- and the `$0A` entry
  was a decoded mechanism (bit `$02`'s alternating waveform, 21 files, 98
  records) within the same session. When a dimension's level is unexplained,
  classify its misses by cause before trying to move it. It is
  `fidelity.py --census PATH` since v0.5.234, written from the traces the
  column itself scored rather than from a second pipeline -- **a scratch
  script that answers a question twice is a tool that was not committed**, and
  this one had to be rewritten from scratch a session after it earned its keep.
  Promoting it found a defect in the column beneath it: `$01 x19` is one cause
  and one fix, and the census is what says so.
- **A modal shape over a key two records share compares two instruments.**
  `onset`'s key is the ADSR pair, which is a verbatim copy of the record and so
  a good key -- but not a unique one. Nineteen's records 0 and 4 both carry
  `$0B06`/`$A0`; split by shape the original's voice 3 is 113 bass notes
  (`pul noi pul pul`, exactly ours) and 151 drum ticks (`noi -- -- --`, all one
  note), and the mode picked the drum on one side and the bass on the other and
  called it the census's only `wrong`. Two things follow. **Split a population
  before reducing it** -- `instrument_stamps` already flags `ambiguous` on our
  side and the census does not print it, and the original's side is not checked
  at all. And **siddump's "notes" are not all note onsets**: its keyoff-keyon
  test fires when the waveform reaches `>= $10` with the gate set after a frame
  below `$10` (`siddump.c:434-437`), so a drum whose instrument holds `$01`
  between hits prints one note per hit. Underneath it was a real defect --
  `_sfx_drum_entries` *declined* a record with no waveform of its own, which is
  the drum alone, and Nineteen's 58 pattern rows of percussion emitted three
  delays and a stop. See H2G-CONVERSION-METHOD.md § 7.zzzz.
- **A degenerate match is not evidence.** `onset`'s phase test asks whether
  `ours[:-1] == orig[1:]`, which on a shape the original holds *constant* is
  true of anything agreeing in its first three frames -- so a note of ours that
  merely *ends* inside the window (`noi noi noi --`) was reported as a one-frame
  phase error, on 3 of the corpus's 6. The fix is to require the shifted
  reading to explain something the unshifted one does not; the remainder is the
  `short` kind, a note-*length* difference no column here measures. A
  diagnostic naming the wrong cause is worse than one naming none.
- **A symptom can be diagnosed right and explained wrong, and the explanation
  is what propagates.** `_sfx_drum_entries` put the bit-$80 drum's hit at the
  *end* of its period because a measurement showed melody collapsing 94.7% ->
  50.4% when the noise opened the block. The collapse was real; the reason
  written down for it -- "the player's counter is per voice and free-running"
  -- was not. It is zeroed at note start in both dialects (`STA $8934,X` at
  Bangkok `$80CE`), and the collapse was the noise landing on **frame 0**,
  where siddump names the note. One misread cause reached a docstring, a
  constant's comment and three tests, all agreeing with each other, and the
  drum fired three frames late for as long as it existed. When a fix rests on
  "we measured that the other way is worse", check that the *other way* is the
  one you would fix next -- there were three placements here and only two were
  ever tried.
- **A detection flag about a player is not a fact about a record.**
  `det.effect_bit40` says the player *reads* bit $40; only a record's own effect
  byte says it is *set*. Gating the fixed attack pitch on the file alone reached
  Thundercats' drum, whose records carry $80 and $A0 -- 99 noise frames at a
  pitch its original never sounds, and melody 77% -> 72%. Every per-record effect
  bit needs both checks, and the per-record one is the one easy to forget because
  the file-level flag is what detection hands you.
- **A per-frame profile measured on one file can encode that file's structure
  rather than the mechanism's.** Bit `$40`'s pitch fires once per *note*; the
  drum block loops once per *period*. Trans-Atlantic has one burst per note, so
  the two coincide there and the composed emission measured exact -- on Pandora
  the same change put 281 frames at that pitch where the original has 35. It
  surfaced only because Pandora ships with `--sfx-drum` on and had to be checked
  before committing. **Verify a newly derived shape on a second file that uses
  the mechanism differently**, and prefer the one whose options are already
  enabled, since that is where a regression actually reaches. Also: `nrun`
  compares run lengths and `melody` reads the attack frame, so **no report
  column sees a noise frame's pitch** -- both the gain and the regression here
  were invisible to `FIDELITY.md`. See § 7.rrr.
- **Where an effect's frames *land* is part of the mechanism.** The balloon
  song's second drum is bits `$04`, `$80` and `$40` interleaved by frame --
  played note at offset 0, `$80`'s pitch at offset 1, `$40`'s at offset 2. Each
  bit alone puts its pitch on a frame that belongs to another: emitting `$40`
  correctly derived but on frame 0 took melody 85% -> 39%. **Before emitting a
  newly decoded effect, measure the original's per-offset-from-attack profile**,
  not just the aggregate it contributes. See H2G-CONVERSION-METHOD.md § 7.qqq.
- **Goattracker numbers patterns in hex, and the editor's pattern is not the
  converter's intermediate.** A listener's "PATT.12" is pattern **18**; three
  dumps of `new_patterns[12]` disagreed with the screenshot before that landed,
  and each looked plausible enough to keep chasing. The editor's pattern is also
  post-dedup (GT 18 was Hubbard 15) and the orderlist's leading `D3` transposes,
  so neither the index nor the pitches match the source bytes. **Identify a
  pattern by its note-row positions**, and read the final `.sng` rather than an
  intermediate when comparing against what a listener sees.
- **Reading a bit is not drawing its consequence.** Status bit 5 was decoded for
  years as `no_adsr` and emitted a `CMD_TONEPORTA` on the tied row itself, where
  the slide branch overwrote it a few lines later -- inert. Its actual meaning is
  "don't close the gate at this note's end", whose consequence lands on the
  *next* note (no gate edge, so no attack). Three separate defects came out of
  that one bit (§ 7.mmm, 7.nnn, 7.ooo). When a flag is already parsed but
  nothing observable depends on it, that is a lead, not a finished feature.
- **A minimum is the reduction for a safety bound; a median is the reduction
  for an approximation.** `_drum_max_steps` said "the safety bound and the
  musical target turn out to be the same number" -- they coincide only when
  the note is long enough that the player's wrap guard fires before its
  *duration* guard, and Commando's instrument 13 has room for 13 steps, was
  capped at 8, and gets 5 because its note is four rows long. One wavetable
  sweep stands for every note an instrument plays, so the value that minimises
  the total error against that distribution is its **median**. Taking the
  minimum -- by analogy with `min_played_notes`, which really is a safety
  bound -- would have emitted **zero** steps for Bump_Set_Spike's record 0,
  whose original sweeps 5 steps 221 times in 240 s, because it is also played
  at two rows in a third of its occurrences. Corpus L1 error: 320070 (pitch
  bound alone), 117806 (minimum), 99983 (median). And weight the distribution
  by how often the orderlist *plays* each pattern -- a duration in a pattern
  played sixteen times is not one occurrence. See § 7.ccc.
- **`bend` counts our drum sweep and not the original's**, because a 256-unit
  step is more than a semitone and siddump names the player's steps as *notes*,
  which `bend` excludes as ties (§ 7.ii). So any change to sweep depth moves
  our numerator alone: over-1 files march toward 1 and under-1 files away, and
  neither is evidence. Settle a sweep change by comparing the frames at
  gate-edge onsets on both sides -- and take those onsets from siddump's
  *bare* note (`siddump.c:376-380`), never from a waveform change, which the
  drum's own noise tick fires three times a note.
- **Widening a window is not automatically the safer reduction.** v0.5.200
  measured a note's release as the minimum over the whole gap to the next note,
  on the reasoning that a minimum cannot depend on which frame the player writes
  on. True, but it also cannot tell this note's cut from the *next* note's
  setup: the column scored every instrument as cut, the writer zeroed every
  release, Commando's drums lost their tails and a listener heard it one build
  later. Read on the gate-off frame the same three builds score 64.6% / 62.1% /
  97.4% -- v0.5.200 was a net regression published as an improvement. **When two
  reductions of one signal disagree by 5x, one of them is counting a different
  event**; settle it by looking at the frames, not by picking the more plausible
  number. See H2G-CONVERSION-METHOD.md § 7.nnn.
- **A discriminator is only meaningful on the population the behaviour occurs
  in.** "Effect bit $01 clear" scored 59.8% over all 95 files and was dismissed
  as a correlation; over the 33 files that actually have the routine it is 98.6%
  with zero false negatives -- it was the mechanism. The 62 files where the
  phenomenon cannot occur could only contribute false positives. A **necessary**
  condition with no false negatives is worth more than its raw accuracy implies.
- **An attribution key must not contain the quantity being attributed.** The
  `tail` column keys each note ending by the instrument's ADSR pair and
  measures the release nibble in that pair; keyed on the whole pair, emitting a
  zero release moved every one of our keys, no instrument was shared with the
  original, and the column reported "nothing to compare" for the one change it
  was built to measure. Mask the measured field out of the key. Same trap as
  reading a duration at a fixed offset from the event whose duration changed,
  in the other axis.
- **A correlation over instruments is not a mechanism.** Two hypotheses fitted
  Commando's seven instruments perfectly and scored 59.8% and 79.0% corpus-wide;
  the answer was in six lines of player code (`AND #$20 / BNE` on a tie flag).
  When a per-instrument split looks clean, that is the moment to go read the
  routine, not to generalise the split. And **check the reduction before
  believing a rate**: the same behaviour measured 20.7% read at the gate-off
  edge frame and 100% read as a minimum over the gap, because the player does
  not write on the edge frame. See H2G-CONVERSION-METHOD.md § 7.mmm.
- **So is a terminator.** `tracks.py` read `$FE` as "tune ended" for all of
  versions 0/1/3 and anything below it as a pattern number. Rasputin's reader
  says otherwise -- `$FD` ends a voice's list, and `$FE nn` is a two-byte
  tempo command that *continues* it -- and applying that reading to the whole
  version rewrote **23 files and broke the byte-exact fixture**. Only three
  players test `$FD` at all (Knucklebusters, Rasputin, Tarzan) and only
  Rasputin has the two-byte `$FE`, so both are flags read from each player's
  own reader, anchored on the 48 bytes after its `CMP #$FF` -- anchoring on the
  file is too loose, `CMP #$FD` occurs all over the corpus. **When a fix's
  blast radius is an order of magnitude larger than the evidence for it, the
  rule is scoped wrongly**, and that is visible before any score is read.
- **A value written into a counter is not a quantity until you know what the
  counter does.** Rasputin's orderlist `$FE nn` writes the counter *above* its
  speed gate, not the gate -- so the operand scales the row by `(R+1)/R` where
  reading it as the row itself gives 121 frames against a neighbour's 3, a 60x
  error on the same byte. The two gates sit 78 bytes apart and differ only in
  where the reload comes from (`LDA abs` against `LDA #imm`, which is also why
  `OUTER_GATE` does not match this one). What separated the readings was not
  more disassembly: it was asking whether the music the operand implies could
  be the music the patterns around it contain. See § 7.ddddd.
- **A constant read from one player is a constant about one player.**
  `TRIANGLE_VIBRATO_GATE = 8` was read from a single file's `CMP #$08` and used
  for all 25 in the dialect; 5 compare against something else, and Commando --
  the file listening sessions use -- compares against 6. Assuming 8 there
  damped 695 of its 705 notes and vibrated 10, the opposite of the intent.
  Before generalising an immediate, **search the other files for the same
  shape and print the operand**; where several copies of a shape exist, anchor
  at a fixed delta from something already located rather than scanning (these
  players carry a second gate on the same cell 377 bytes on). And prefer a
  constant that can be *checked* against the trace: Commando's 6 selects the
  24-and-30-frame notes, of which voice 1 has exactly the 31 the original is
  measured to vibrate. See H2G-CONVERSION-METHOD.md § 7.lll.
- **The same number can be right for a mechanism and wrong for its
  approximation.** The per-file gate above improves the pattern-command path
  (92.1% vs 90.3%) and *degrades* the `vibdelay` fallback it replaces (78.9%
  vs 85.5%), because a delay is also doing the suppressing that the commands
  took over. `_vibrato_delay` takes a `commanded` flag for exactly this
  reason -- when a fix moves work from one place to another, re-measure the
  constants left behind rather than propagating the new one to both.
- **When a change alters an event's *duration*, do not measure it at a fixed
  offset from an attack.** Four boundary errors in one session came from asking
  what a register held at `a + k` for a gate-edge attack `a`: GT 4's "one frame
  short" was the next note's `$09`, the drum's frames 1-2 against its routine's
  "first vbl" was the init path writing `$D404` after it, and the noise-tick
  comparison came back flat twice — once blamed on a pitch sweep that budget
  testing then exonerated. `fidelity.noise_runs` is the shape that works: find
  maximal runs of the register, record their *lengths*, drop any run touching the
  window edge, attribute by the ADSR at the run's midpoint. It took the drum
  tick from "flat, cause unknown" to 19/74 → 43/74 in one run. `nrun` reports it.
- **The report is generated at `-t 60`, not `-t 10`** (v0.5.195). At 10 s
  `slides` and `bend` were near-vacuous: 17 of 82 rows showed `0/0` slides and
  19 had no `bend` at all, so a fifth of the corpus contributed nothing to those
  columns — and
  two corpus A/Bs in one session read "identical on every file" from a window
  that simply contained no slides. The same comparison at 60 s had 75 files with
  slide activity and a clear verdict. Check what a window contains before
  comparing settings in it. Every figure in the report moved when the window
  did, so **numbers either side of v0.5.195 are not comparable**; the header
  records the window that produced them. Settled by the same measurement: **`gt2reloc -R0` is
  not the fix for the slide deficit** — `patterns._scaled_step`'s `row_calls`
  correction already compensates for the dropped call, so disabling the skip
  double-corrects (median slide ratio 1.04 → 1.23, worse on 47 of 75 files).
  **AND 60 IS ALSO TOO SHORT, MEASURED AT v0.5.453 — IT STAYS ON COST, NOT ON
  MERIT.** The move from 10 to 60 was right and did not go far enough. Two
  censuses over the 89 files measured in both windows, `-t 60` against
  `-t 180`, same shipped presets:
  * **COVERAGE. Exactly 2 of 89 files are fully contained in a 60 s window.**
    12 are known prefixes whose originals run to a **median 247 s** and a max
    of 381 s; the other 75 have no measurable ending, i.e. are still playing.
    So the report scores a PREFIX on essentially the whole corpus — 60 s sees
    about a quarter of the median prefix file's music.
    **RE-TAKEN AT THE WINDOW THIS FILE NOW USES, from `build/fidelity.json`
    (`seconds: 180`, v0.5.458): 6 of 89 are fully contained at 180 s** --
    Action_Biker, Geoff_Capes_Strongman_Challenge, Kings_of_the_Beach_ingame,
    Las_Vegas_Video_Poker, Samantha_Fox_Strip_Poker and Sigma_Seven -- against
    8 prefixes and the same 75 that never end. The 14-with-an-ending / 75-still-
    playing split is unchanged by the window, as it must be; only the split
    WITHIN the 14 moves, 2/12 at 60 s to 6/8 at 180 s.
    **AND THE 60 s FIGURES ABOVE ARE CONFIRMED RATHER THAN MERELY OLD**, which
    is worth more than the re-count: the 8 prefixes' implied lengths
    (`180 / window_coverage`) are 195.4, 245.4, 249.2, 259.2, 305.1, 337.0,
    375.0 and 380.8 s, so the max reproduces as **380.8 against the 381**
    recorded, and the 12-prefix median reproduces as **247.3 against the 247**
    -- but ONLY under the reading that 2 files were contained at 60 s. Under 3
    the median would be 249.2. So the 2 and the 247 stand or fall together and
    the artefact supports the pair; a later run record claiming **3** at 60 s
    (Action_Biker, Geoff_Capes, Kings_of_the_Beach_ingame) is inconsistent with
    the median beside it, and a 180 s artefact cannot settle it either way
    because it stores no end time for a file that ends inside the window.
    **ONE FIGURE FROM THAT CENSUS MUST NOT BE QUOTED AS A MEASUREMENT: the
    median coverage of 0.100.** `window_coverage` for a tune with no ending is
    the window over a FLOOR of 1800 s (`window_coverage_bounded` is true on
    exactly the 75 of them), so all 75 read 180/1800 = 0.1 identically and the
    corpus median is that constant rather than anything about the music. The
    quantity with content is the 14 rows where the floor does not bite.
  * **THE WINDOW'S OWN CONTRIBUTION. 87 of 89 files have a scored column move
    between the two windows, 81 move by >= 5pp and 76 by >= 10pp.** Per-column
    medians: `pphase` 0.116, `nrun` 0.144, `tail` 0.110, `onset` 0.107, `bend`
    0.077, `pspan` 0.060. The extremes are enormous — `pspan` up to 2.71 of
    |log| (Ricochet 0.030 -> 0.451), `depth` 2.26 (Phantoms), `bend` 1.95
    (Thrust 17.66 -> 2.50).
  * **`melody` and `seq` are the exception and that is why this went unnoticed
    for so long**: median movement 0.0047 and 0.0037, max 0.088 and 0.176. The
    two columns read first are the two the window barely touches, so a
    window-sensitive verdict on a register column looks stable when checked
    the usual way.

  **THE CONSEQUENCE IS NOT "the numbers are noisy", IT IS "a verdict can
  flip".** The window moves most columns by as much as the effects the preset
  search selects on, and three files did flip in one session: Mega_Apocalypse's
  whole `pitch_seq` trade is INVISIBLE at 60 s (every numeric column identical
  while `output_sha` differs) and plain at 180; BMX_Kidz's `--regrid` drift is
  bit-identical at 60 s and reads **-7.81 against +72.18** at 120; and
  **Flash_Gordon REVERSES SIGN** — `pitch_seq` makes its `vib` worse at 60 s
  (|log| 0.0155 -> 0.0359) and much better at 180 (0.2754 -> 0.0230), so a
  decision taken at 60 s is wrong rather than merely uninformed.

  **SETTLED AT v0.5.459: THE WINDOW IS 180, AND WHAT SETTLED IT WAS THE ONE
  MEASUREMENT NOBODY HAD TAKEN.** Everything above establishes that the window
  moves the reported NUMBERS. That was never the question worth deciding on: a
  report that moves is a cost of the instrument, where a DECISION that moves is
  a cost of being wrong. So the seven-toggle search was run over the whole
  corpus at BOTH windows, same carry source, and the two sets of decisions
  diffed. **They differ on 25 fields across 17 of the 89 songs.** The 60 s
  search was not reporting less than the 180 s one; it was choosing
  differently on a fifth of the corpus.
  **AND FOUR OF THE SEVENTEEN WERE PREDICTED BEFORE THE RUN, WHICH IS WHAT
  MAKES THE DIRECTION KNOWN RATHER THAN MERELY THE MAGNITUDE.** Flash_Gordon,
  Lightforce, Saboteur_II and W_A_R had `pitch_seq` DROPPED by the 60 s search
  earlier in the same session. Those are precisely the files whose `pitch_seq`
  moves bytes and moves no numeric column at 60 s — measured, and recorded
  under `four-pitch-seq-files-move-bytes-and-no-column-sees-them-at-either-
  window`. `fidelity_better` cannot prefer a candidate that moves no column, so
  a 60 s search CANNOT select those adoptions whatever their merit. All four
  come back at 180 s. That is not a tie broken by preference: at 60 s the
  search is blind, at 180 s it can see.
  **THE COST IS MEASURED, NOT EXTRAPOLATED, AND IT IS WORSE THAN THE OLD
  ESTIMATE.** Six PARALLEL shards of the seven-toggle corpus search take **9
  minutes at 60 s and 53 minutes at 180 s** (both timed at v0.5.459) — a 5.9x
  step for a 3x window, because longer traces contend harder for the machine.
  Serial it is about 25m21s and 75 minutes. **The report with `--sound` is
  4m21s at 60 s and 58 MINUTES at 180 s -- a 13x step for a 3x window, and
  this line carried "about 13 [minutes]" for the 180 s figure, which was an
  extrapolation of the 3x and is wrong by 4.5x.** The cause is not the trace:
  `sound.py` keys its render cache on the window (`...t60.wav` / `...t180.wav`),
  so raising the window makes every one of the 178 renders a cache MISS.
  **AND EVERY `--sound` TIMING HERE IS COLD AGAINST WARM, WHICH NOTHING USED
  TO SAY.** The three figures this file has carried are three different cache
  states of the same command, each traced to the run that took it:
  **15m46s** at 60 s (commit `64c795b`, the `ab-3-aud-and-loud-report-columns`
  run) was the one that BUILT the cache -- cold, 188 WAVs written;
  **5m08s** at 60 s (commit `8b7b218`, the v0.5.455 artefact regeneration) and
  **4m21s** at 60 s (commit `7969d85`) are the same report against a WARM
  cache; and the **58 minutes** at 180 s (`7969d85`, the same v0.5.459 timing
  run that produced the 9-and-53 figures above) is cold by construction,
  because the window is in the cache key. So the 15m46s and the 4m21s never
  disagreed -- they are a cold and a warm reading nobody labelled, and quoting
  either without the label mis-states the cost by 3.6x in whichever direction
  the reader needs. `--shard I/N` is the mitigation and it is now safe to use:
  a sharded run needs `--carry-from`, and without it `presets.py` REFUSES
  rather than silently dropping every per-song decision it cannot re-derive
  (v0.5.458 — before that fix, six shards merged had lost 30 of them).
  **NUMBERS EITHER SIDE OF v0.5.459 ARE NOT COMPARABLE**, exactly as they are
  not across v0.5.195's 10 -> 60 move. Every figure in this file measured at
  `-t 60` is HISTORY and is left saying so; nothing above was rewritten to the
  new window, because a figure re-labelled rather than re-measured is the
  decay this file's own grading rule exists to prevent.
  **THE REPORT IN PARALLEL: 5m18s AT `--jobs 16`, MEASURED (v0.5.498, commit
  `9bab8d4`).** The full `-t 180 --sound` refresh with both census flags ran
  09:21:54 -> 09:27:12 on the i9-12900KF (24 threads) over all 95 files, 89
  measured and 6 not converted. Each row's `measure_seconds` sums to 4771 s,
  so the pool ran about 15x over the per-song work -- near-linear, unlike the
  preset search's 75 -> 53 minutes at six shards above. The cache state is
  PARTLY WARM: the originals' 180 s renders existed from earlier runs, and
  ours were new on the 54 files whose bytes moved. So it is not comparable to
  the cold 58 minutes as a speed-up figure; the 15x is the comparable one,
  because both sides of it come from the same run. The slowest songs set the
  tail: Confuzion 174 s, Battle_of_Britain, 5_Title_Tunes and
  Auf_Wiedersehen_Monty about 167 s each, all measured under 16-way
  contention, so a serial run would read each one lower.
  **AND 16 IS TOO MANY: THE LIMIT IS MEMORY, NOT CORES (v0.5.499).** A
  second `--jobs 16` run of the same command, every render now CACHED, took
  **954 s** wall and 15008 s of summed per-song time -- three times the first
  run, with less work to do. During it the 16 workers held 23.6 GB of the
  32 GB machine (0.4-2.7 GB each) with 1.9 GB free, and Claude Code killed
  the follow-up run for low memory. Alone, Confuzion takes 8.4 s warm and
  50.6 s cold (42 s of it the two renders), against 174 s inside the first
  16-way run. The 15x of the first run held only because other load on the
  machine left it room; it is not a property of 16 workers. Size `--jobs` to
  RAM: 10 is the working figure (user, 2026-10-03), not yet timed.
  **THE MEMORY WAS ONE FUNCTION, AND IT IS FIXED (v0.5.501).** Timed at 10:
  3m23s warm (v0.5.500), 1958 s summed, but free RAM sampled every 10 s still
  hit 0.0 GB four times. tracemalloc per step on one song put the whole peak
  in `sound.compare_sids` -- 6044 MB on Confuzion, 6655 MB on Sanxion, every
  other step under 50 MB -- and inside it in `sound.features`, which framed
  the whole render as one [frames x 2048] matrix and held the windowed copy,
  the complex128 rfft, its power and the RMS squares at once: 3452 MB for a
  180 s render, 7213 MB for 376 s. Framed in blocks of 2048 frames it peaks
  at 127 / 160 MB and runs slightly faster. Not bit-identical: the mel matrix
  multiply sums in a different order per block shape, so log-mel moves by at
  most 1.4e-14 dB (RMS is exact). A whole-corpus `--jobs 10` pass, warm,
  reproduced EVERY field of every row of the v0.5.500 fidelity.json, in 110 s
  wall against 203 s, 997 s summed against 1958, with free RAM never below
  18.9 GB (sampled every 5 s). `sound.features_reference` keeps the unblocked
  form for the test that holds them together.
  **AFTER THE FIX THE LIMIT IS CORES, AND 16 IS THE SETTING (v0.5.501).** Real
  refreshes, warm, same command, one run each: `--jobs 16` 1m27s wall,
  1251 s summed, slowest song 43.8 s, free RAM never under 16.7 GB; `--jobs
  20` 1m24s, 1502 s summed, slowest 50.8 s, never under 15.5 GB. Three
  seconds is inside one run's noise, and the summed time rising 20% says the
  four extra workers contended for the same CPU rather than adding any: the
  i9-12900KF has 16 P-core threads, and 17-20 land on E-cores beside the OS.
  A cold refresh (renders of every moved file) will be slower than these.
- **Check the fixture's bytes, not its length.** `len(convert(...)) == 15193`
  passes for any edit that moves a byte between two wavetable entries, which is
  most of them: v0.5.197's first attempt cleared that check and broke 26
  byte-exactness tests. Read `Commando.sng` and compare — `got == ref`.
- **Keep the *command* short; put the long text in a file.** A commit message
  or a probe script piped through `git commit -F -` / `python - <<'PY'` makes
  the command itself thousands of characters long, and past a limit the
  harness cannot security-scan it: it stops and asks a human, in the middle of
  work a fork was supposed to do unattended. Write the message or the script
  with the Write tool and pass a path -- `git commit -F <path>`,
  `python <path>`. This is the same fix as the heredoc-mangling rule below and
  the permission-allowlist one: a short command with a fixed script name is
  also the only shape an allowlist entry can generalise over.
- **A probe that wraps `convert()` must assert its own success rate.** A
  scratch byte-hash script passed `quiet=True`, which `convert` does not
  accept, so it recorded `ERR TypeError` for all 95 files and every comparison
  was between two identical sets of error strings -- publishing "0 of 95 files
  move" as evidence in **two** commits that had measured nothing. Both claims
  turned out to be true (re-verified from clean worktrees with presets held
  constant), which is exactly why it survived: a vacuous check and a correct
  conclusion look identical from the outside. It is the third probe in one
  session to fail by not reproducing the harness's calling convention -- the
  others omitted `--tempo auto` (§ 7.kkkkk) and the frequency-table
  calibration (§ 7.mmmmm), each producing a confident wrong reading. Refuse to
  write a result where most conversions failed, and prefer a *test* over a
  probe: v0.5.279's identical claim was sound because
  `test_engine_zero_is_byte_identical_across_the_corpus` is a test.
- **A probe reading a SUBSET of a report's columns must assert every column
  it names exists.** A narrower failure than the one above, and it shipped
  and was retracted (v0.5.352/353, 864d096): the probe DID follow the "assert
  your own success rate" rule -- it went through `fidelity._preset_opts` with
  the right keys and every conversion succeeded. What it did not do is check
  that the *columns* it compared exist. It asked each row for `pitch`, `seq`,
  `hold`, `retrig`, `noise`, `onset`, `tail` and `nrun`, none of which are
  keys in `build/fidelity.json`'s per-file records; checked against a live
  record (95 entries as of this writing), all eight are present under
  different names: `pitch` is `pitch_jaccard`, `seq` is `sequence`, `retrig`
  is `retrigger_ratio`, `hold` is `sound_run_agreement`, `onset` is
  `onset_agreement`, `tail` is `release_tail_agreement`, `nrun` is
  `noise_run_agreement`, and `noise` is `our_noise_frames`. `dict.get` returned
  comparison reported on six and announced "5 better, 1 worse" -- on which an
  adoption was made and then retracted. Silently comparing fewer columns is
  indistinguishable from comparing all of them and finding no movement, which
  is the same shape of lie as the probe above, one level down: that rule
  guards *whether the conversions ran*, this one guards *whether the report
  actually read what it claims to have compared*. What caught it was not the
  probe -- it was regenerating `FIDELITY.md` and reading the row, which
  showed `pitch 100% -> 93%` and `seq 100% -> 99%`, columns the probe had
  never looked at. Regenerating the artefact is a second, independent reader
  of the same measurement; prefer it *before* adopting a candidate, not
  after.
- **Three ways a probe returns a confident answer about nothing, each caught
  in-run and each having cost more than one task.** They sit beside the two
  rules above -- *assert your own success rate* and *assert every column you
  name exists* -- and they are the same failure one level down again: the probe
  ran, nothing raised, and the number was empty.
  * **`songview.parse_sng`'s `patterns` entries are FLAT LISTS OF BYTES, four
    per row -- not row objects.** Probes that iterated them element-wise
    reported `max_ref = 0` for every file, which is a silently vacuous answer
    that was nearly believed twice, and it also produced an empty instrument
    census in the I_Ball task. Chunk in fours: `pat[4*k+1]` is the instrument
    column. This is `songview`'s value working against you -- it is a SECOND
    reader of the format, which is exactly why its output gets trusted.
  * **A probe that re-imports a module cannot compare that module's dataclasses
    with `==`.** `dataclass.__eq__` begins `other.__class__ is self.__class__`,
    so a probe that deletes modules from `sys.modules` to hold two trees at once
    compares equal-valued instances as UNEQUAL. A Detection diff reported **7**
    fields moved -- including `pitch_seq`, `filter` and `freq_table`, which
    printed IDENTICALLY on both sides; re-diffed BY REPR it is **4**. The
    failure mode is the dangerous direction: it manufactures differences that
    look like the change you are hunting.
  * **A verify written from a SYMPTOM can name a fix that is worse than the
    defect.** A task described Confuzion's end-of-file peek as "drops the last
    valid record" and the repair its wording implies -- move the `n += 1` --
    **crashes Action_Biker**, because a readable `+2` byte is not a whole
    record. The real quantity is record COMPLETENESS, and the two corpus files
    whose table abuts EOF want opposite answers. Read a verify's prescription
    as a description of the symptom, and re-derive the fix.
- **An explanation that fits the shape of a regression is not thereby its
  cause -- turn the proposed cause off and see if the effect survives.** A
  bit-6 rest parks `$08` in the stored waveform on 17 files and a Goattracker
  KEYOFF cannot express that (it is a gate mask, `wave & gate`), so the rest
  emitted `CMD_SETWAVE $08`. It cost **melody -43pp over 8 files**. § 7.ooooo
  attributed that to `gplay.c` reloading `firstwave` and the wavetable pointer
  only `if (newcommand != CMD_TONEPORTA)` -- a slide landing after the rest
  never taking the `$08` back. The reading was correct about `gplay.c`,
  predicted the right shape (worst where slides are most common), and is
  **wrong**: suppressing TONEPORTA after a rest changes **zero bytes** on all
  fifteen files, so the mechanism occurs nowhere in the population it was
  meant to explain. One run would have falsified it before publishing.
  **And count what you emitted**: the change wrote 673 command bytes where 61
  were designed -- a bit-6 event's `wait` hold rows reuse `cmd1`/`cmd2` -- so
  the A/B measured something other than the change as described. That is
  visible from the output in one query. See §§ 7.ooooo and 7.ppppp; the real
  cause is not yet known.
  **AND THE -43pp IS HISTORY: RE-MEASURED AT `0aa0d5c` THE OPTION COSTS
  ESSENTIALLY NOTHING.** Every figure above belongs to v0.5.284's emission and
  must be quoted with that version or not at all. `--rest-wave-silence` was
  re-run over its whole present population -- the 17 files whose
  `det.rest_silence_kind` is `testbit`, of which **15 move bytes** (the two
  that do not are One_on_One_Jordan_vs_Bird and Powerplay_Hockey) -- through
  the harness's own option-A/B mode rather than a probe, two presets files
  differing in this one key, `--baseline` on the second, 15 of 15 rows measured
  in both arms. **`melody` moves on exactly ONE file and by -0.4pp**
  (Bangkok_Knights 97.9% -> 97.5%); every other file is identical to three
  decimals. So the collapse this bullet is built on no longer occurs, and the
  bullet survives as a lesson about explanation rather than as a live cost.
  **The likely cause of the original collapse is named two hundred lines up and
  was fixed there**: `patterns.TEMPO_OVERWRITABLE` now carries `CMD_SETWAVE`,
  the rest's own command, so a row-0 rest no longer displaces that subtune's
  `CMD_SETTEMPO` -- which is the documented signature of exactly this symptom
  (drift 0 -> ~1000 with melody -43pp). Named as the strong candidate, NOT
  proven: nobody has A/B'd the guard itself, and this file's own rule is that
  an explanation fitting the shape of a regression is not thereby its cause.
- **A trace that shows what is wrong does not tell you what writes it.** IK+'s
  wave-program instruments end their notes on `$08` where ours latch `$40`,
  visible frame by frame -- and emitting that silence directly took Nemesis
  the Warlock's `wave` from 75% to 30% while gaining at most 3 points on four
  files. The mechanism was never located (`$E44C` restores
  `LDA $E58F,X / AND $E5E0,X`, and `$40 AND anything` is not `$08`, so a
  second write path exists and was not found); what shipped would have been an
  approximation standing in for it. Reverted. See § 7.nnnnn -- and note the
  related trap that **`$18` is not `$08`**: both are silent to the ear, but
  `wave` scores the waveform class, `hold` counts frames with a waveform
  selected, and siddump needs a frame below `$10` to name the next attack, so
  the `$18` version moved not one column on any file.
- **A scripted edit must assert its match.** `str.replace` with a search string
  that does not match returns the input unchanged and raises nothing, so a
  `python - <<PY` rewrite can report success while changing no bytes. v0.5.192
  and v0.5.193 both shipped commit messages describing edits that never applied
  — including "`_noise_tick_frames` is now wired", which it was not — and
  neither the test suite nor the byte-exact fixture could catch it, because the
  affected file's derived value happened to equal the constant it replaced.
  `assert old in s` before every replace, and check the change is in
  `git diff`, not merely that the tests still pass.
- **`cd X && <edit>` when already in X short-circuits, and the check on the
  next line passes anyway.** The Bash tool's working directory PERSISTS
  between calls, so `cd python && <cmd>` succeeds the first time and FAILS the
  next -- the shell is already in `python/`, `cd python` errors, and `&&`
  never runs what follows. The exit is non-zero, but the *output* reads like
  an ordinary command failure, not "your edit did not happen". THREE
  sightings. Twice in one session the shape was `cd python && python - <<PY`
  editing a file, followed on the next line by `pytest` -- the edit never
  ran, and the pytest then PASSED because it ran the unmodified file; belief
  and reality diverged silently, and only `git status` / `git diff`
  disagreeing with belief exposed it. Third, v0.5.408:
  `cd python && python fidelity.py ... -o ../docs/FIDELITY.md`, a ~12-minute
  corpus regeneration, silently did not run at all --
  `cd: python: No such file or directory`, exit 1, no artefact written. Use
  ABSOLUTE paths, or assert the command actually ran; never infer from a
  later check that an earlier edit landed. Same failure as the rule above
  with a different mechanism: there, a non-matching `str.replace` returns
  input unchanged and raises nothing; here, a failed `cd` short-circuits
  `&&` and the shell reports failure honestly but the next command still
  reads as though nothing upstream went wrong.
- **THE CONVERSION MUST BE THE SAME LENGTH AS THE ORIGINAL, WITHIN ±5 SECONDS.**
  A listener's rule, and it is an invariant no column enforces. Where the
  original *ends*, ours must end too. This is not about tempo — `drift`,
  `retrig` and `--pace` all measure the rate of a row and are all satisfied by
  a conversion that plays the right music at the right speed **forever**.
  **HISTORY (v0.5.375):** measured on Action_Biker, traced 180 s both sides: the
  original makes 291 attacks, its last at frame 2977 = **59.54 s**, and then
  120 s of silence — it STOPS. Ours made 856 and never stopped, looping with
  period **61.44 s**. Per loop it carried exactly 52/52/187 attacks per voice
  against the original's 52/52/187 *in total*, so the music was right and only
  the ending was wrong. A listener hears this as "the H2G song is longer",
  which is the only instrument that reports it.
  The cause is documented and is a property of the target format: Hubbard's
  `$FE` track byte means *tune ended*, a Goattracker orderlist cannot say that,
  and `--legal-restart` turns it into a restart at position 0 — which is what
  makes the file packable at all. The repair is not a new mechanism but a
  choice of restart target: an orderlist can loop a SILENT pattern instead of
  position 0, which ends the tune in every way a listener can hear.
  **Since fixed, re-verified at v0.5.476 against `build/fidelity.json`'s
  Action_Biker.sid record:** `length_delta` +0.14 s, `our_attacks` 291 against
  `orig_attacks` 291 — identical to the original, no more forever-loop. The
  park onto a silent restart target closed this gap; the figures above stay as
  the historical baseline it was measured against.
  **And note where this rule bites the harness, because it is the same failure
  this project has now hit twice.** `fidelity.original_ended` already detects
  the condition and uses it to SHORTEN the comparison window so our surplus is
  not charged — the score is protected and the shipped `.sng` still plays
  forever. That is exactly the `--search-subtunes` shape corrected in v0.5.375
  (*a shim that hides a defect from the score does not hide it from the file*),
  one level over. Any tune whose window `original_ended` shortens is a tune
  that FAILS this rule; the report names them, and that list should be read as
  a defect queue rather than as a methodology note. Action Biker is not among
  them only because its 60 s window happens to end where the tune does, so its
  `melody` 100% is honest — the surplus is entirely outside the window.
- **A score is not a clock.** Every column of `FIDELITY.md` compares
  *what* is played, never *when*: `melody` is a difflib ratio over a note
  sequence in a fixed window, and a conversion playing too fast overruns that
  window and is charged for the surplus while one playing too slow returns a
  prefix. So a score can prefer the wrong call rate, and in v0.5.99 one did —
  17 files were written up as "a factor of two out" on that evidence and
  `fidelity.py <file> --pace` refuted it: timed over difflib-matched notes,
  32 of those 33 are closest to the original at the rate they are packed for.
  **Use `--pace` before saying anything about speed, tempo or `-S`.** What it
  found instead was the speed-gate under-read, and **`--skip-gate` (v0.5.119)
  is its mechanism**: every file this paragraph used to cite as proof — Tarzan,
  Delta, ACE II, Deep Strike, Lightforce, Thanatos, Pygmies Revenge, Human
  Race — now measures **0% out**, packed exactly via the multiplier (Delta's
  row is 5/2 at `-S2`, Deep Strike's 8/3 at `-S3`). **Corpus re-swept at
  v0.5.410**: of the 83 converting files, 69 carry enough matched notes to be
  timed at all, and **all 69 read 0% out at the rate they are packed for** --
  the printed figure is an integer percentage, so 0% means under half a
  percent. The line here used to read "of 63 timed files, 47 exact and 50
  within 2%"; the distribution has closed completely since, which is the
  accumulated effect of the gate readings (`SPEED_GATE_IMM` v0.5.248, the
  rescue spellings v0.5.402, the PAL/NTSC table v0.5.410) rather than of any
  one of them. TWO THINGS THAT NUMBER DOES NOT SAY, both of which this
  paragraph goes on to make elsewhere and which a bare "69 of 69" would
  contradict. The 14 files that cannot be timed are NOT evidence of correct
  pacing -- `--pace` declines them because too few of the original's notes
  matched. And "0% out" is the MEDIAN RATIO, which is structurally blind to a
  row wrong by a fraction of a frame: Auf Wiedersehen Monty reads 0% out here
  and still drifted -9.30 before `--regrid`. The integrated `drift` line, not
  this one, is the instrument for that. That idiom — an outer gate ending in
  `RTS` rather than `JMP past-the-gate`, which `OUTER_GATE` did not match, in
  **9 files** — is read since v0.5.248: Formula 1 Simulator's melody went
  88 → 100% and Thrust's 75 → 94%, both with `retrig` landing on 1.00 and
  0.92 from 1.28 and 1.26. See §§ 7.rrrr and 7.tttt. ~~**Read `--pace`'s
  least-squares fit, not its median**: the original's gaps are whole frames,
  so a row of 2.286 quantises to a mix whose median reads 2.25, and that
  gap looked like a refutation of the factor twice.~~ **THAT PRESCRIPTION IS
  RETRACTED AT v0.5.476 — READ THE MEDIAN.** The quantisation it describes is
  real, but it argues for care in reading the DERIVED row length, not for
  preferring a statistic that is not a row-length estimator at all. `pace()`
  computes `slope = sum(a*b)/sum(a*a)` over gap pairs, so each gap is weighted
  by the SQUARE of the original's — one long rest outweighs a hundred ordinary
  gaps — and the corpus shows what that costs. Sampled at `-t 180` on eight
  files, with `median` (ratio), `IQR`, `fit` and `drift` per 1000 side by side:
  Action_Biker 1.000 / 1.000-1.000 / 1.000 / +0.00; ACE_II 1.000 /
  0.909-1.100 / 0.999 / +0.00; Ricochet at `-m2` 1.000 / 1.000-1.000 / 0.992 /
  -7.81; Commando 1.000 / 1.000-1.000 / **0.964** / +0.00; Rikky 1.000 /
  0.996-1.000 / **0.964** / -1.43; Wiz 1.000 / 1.000-1.000 / **0.838** / -0.29;
  Sigma_Seven 1.000 / 1.000-1.000 / **0.676** / -0.81; and **Tarzan 1.000 /
  1.000-1.000 / 0.360 / +0.00**. Tarzan is the settling case and it needs no
  argument: both quartiles are exactly 1.000 over 2728 gaps and the drift is
  exactly zero across 8982 frames, while the fit says 0.360 — a row that short
  would run 2.8x fast and drift about 1780 frames per 1000. Three reductions of
  the SAME two traces, and the fit is the one that cannot be reconciled with
  the other two. **The docstring in `fidelity.pace` had it right all along**,
  and its own example has since decayed: it cites ACE_II as fit 0.727 against
  median 1.509, which at v0.5.476 reads 0.999 against 1.000. The code was never
  in doubt either — `ours/theirs`, `**their row is N frames**` and `N% out` are
  every one of them derived from the median, and `slope` is only ever printed
  beside them, exactly as the docstring says: a signal that the material
  diverges, not a row length. **And neither can see a
  row wrong by a *fraction* of a frame** — a Goattracker row is whole play
  calls, so such an error is zero on most gaps and one whole frame on the
  occasional one, and the median of those ratios is exactly 1.000. That is
  structural, not a threshold to tune: the fix was a different statistic of
  the same two traces, `--pace`'s `drift` line, which integrates the offset
  instead of averaging ratios. **That 37-by-zero / 29-drifting split is
  HISTORY: it was measured before `--regrid` shipped at v0.5.397**, which
  exists to remove exactly this drift and is adopted on **13** songs (at
  v0.5.437). The report's
  own `drift` column reads 59 of 80 measured files at zero and 21 drifting at
  v0.5.407 -- a different instrument from `--pace`'s integrated offset, and
  the two have never been checked against each other, so neither figure
  licenses the other. The cause is exact — **`drift = -1/(skip + 1)`**, the outer gate's
  skipped call, which `effective_frames` corrects only when the corrected
  row can be packed (Delta 5/2 at `-S2`) and declines when it cannot (IK+'s
  3 x 113/112 wants 339 calls at `-S112`). So it is a known limitation with
  a number on it, not a new defect; the fix is re-gridding, not a tempo.
  **`--regrid` is that fix, and it shipped in v0.5.397.** A row is a whole
  number of play calls, so a player whose row is 384/127 = 3.0236 frames
  (Monty subtune 0) ships at 3 and runs 0.78% fast -- and 3 is the nearest
  ratio at *every* denominator up to 10, so no tempo can do better and the
  exact value wants `-S127`. The option gives one row in 42 an extra call
  with `CMD_SETTEMPO` and takes it back on the next row. It reaches **17**
  corpus files (measured by corpus byte-hash at v0.5.437: every file
  converted on its shipped preset with `regrid` forced False and True, 83 of
  83 converting in both arms; **RE-TAKEN AT v0.5.453 over 89 songs with 0
  errors and still exactly 17**, all 13 adopted among them and the same four
  refused -- BMX_Kidz, One_on_One, Powerplay, Sanxion).
  **THE DRIFT FIGURES ARE GRADED AT v0.5.453, and the counts were wrong while
  the named numbers were exact.** At `-t 60`, the window the claim was made
  at: drift improves on **15** of the 17, not 14 (0 worse, BMX_Kidz
  unchanged, One_on_One not measurable) -- and **3** land on exactly 0.00,
  not five. The three are precisely the three the next clause already named,
  reproduced to the digit: After_8 -12.35 -> 0.00, Arcade Classics
  -7.79 -> 0.00, Nemesis -7.75 -> 0.00. So the parenthetical was right and
  the count above it was not, which is the same shape as the wave-program
  "8 and 13" two hundred lines up: **state the SET, and a count decays.**
  Monty's -9.30 -> -1.56 with `hold` +12.5, `adsr` +5.9, `gate` +3.1 and
  `pitch` -2.7 is EXACT at `-t 60`. **Per song, never a default** --
  `melody` collapses on One_on_One (-37.0pp) and Sanxion (-19.9pp).
  **AND EVERY DRIFT FIGURE HERE IS A 60-SECOND FIGURE, which matters more for
  this column than for any other.** `drift_per_1000` is an INTEGRATED offset,
  so it is the most window-sensitive number the report carries. Re-measured
  at `-t 180`: improves on **16** of 17, **1 worse**, and only **1** lands on
  0.00 (After_8 alone -- Arcade Classics goes to 0.15 and Nemesis to -0.47).
  Two of those movements settle open questions rather than merely restating
  them:
  * **BMX_Kidz is not "unchanged", it is a 5.7x OVER-correction in the
    opposite direction**: -7.81 -> **+44.88** at 180 s where 60 s reads
    -7.87 -> -7.87. That is the over-supply its own task suspected and the
    short window was hiding, now with a number on it.
  * **One_on_One's drift IS measurable at 180 s** -- -7.81 -> -3.25,
    improving -- where at 60 s it cannot be fitted at all. Before widening
    `MIN_DRIFT_COVERAGE` into a spread gate, check whether the 60 s window
    simply held too few matched onsets; that is the cheaper explanation and
    it is now the one the evidence favours.
  * Rikky's own drift is window-dominated either way: off-arm -13.49 at 60 s
    against -38.93 at 180 s, so its "improves" is real at both windows and
    its magnitude is not a fixed quantity.
  Three things worth carrying beyond the option. **The schedule is one voice
  per subtune**, because `CMD_SETTEMPO` under $80 sets all three channels --
  compensating in all three lengthens the same row three times, which turned
  Monty's 15-frame deficit into a 21-frame surplus and read, wrongly, as the
  mechanism not working. **The compensation is a property of the PATTERN, not
  the orderlist position**, which is what makes it affordable: patterns are
  global and 56 of Monty's 153 are replayed, so a per-position schedule would
  need a copy per phase -- the cost that stopped the pulse-phase work. And
  **the restoring row must stay inside the pattern**: the row after the last
  is whatever the orderlist plays next, and a first version let the restore
  land on the `GT_END_PATTERN` marker, leaking the raised tempo into the
  next pattern. A test caught that one, not a listener.
  **And nothing in `FIDELITY.md` can adjudicate this option** -- every column
  compares *what* is played, so a tune playing the right music 0.78% fast
  forever scores perfectly. `--pace`'s `drift` line is the only instrument
  that reads it, and it is not a report column, so each of the **13**
  adoptions (at v0.5.437, after IK_plus was adopted in bc01875; 4 remaining
  refusals -- BMX_Kidz, One_on_One, Powerplay, Sanxion) in `presets.json` is
  a hand-recorded measurement rather than a search
  result. `fidelity_better` cannot select it and must not be given it.
  Its intercept is the startup lag as a free by-product, and **that
  by-product is what caught two wrong estimators** — a least-squares fit
  reporting +38 frames of lag where the harness measures 5 was the signal
  it was fitting difflib's outliers. See § 7.mmmmm. **And a file packed
  above `-S4` cannot be judged on a normal trace** — Bump Set Spike reads
  68% at `-S5` and 97% under `--equal-calls`, which is the first time that
  caveat has decided a ship-or-refuse. Both of those reversals were
  instruments read wrongly, not measurements. It changes
  packing, so it is `[main]` work. **This paragraph told two sessions the
  mechanism "has to be found in the players" after it had been found** — the
  fix landed and the note did not move. Write evidence with filenames in it:
  it decays loudly instead of quietly. Per-file targets are in
  `build/pace.txt`; `tests/test_pace.py` pins the estimator.
- **Update the docs as part of the build, not afterwards.** `SURVEY.md` and
  `presets.json` are generated, but `README.md`, `CLAUDE.md` and
  `H2G-CONVERSION-METHOD.md` are not — if a change alters behaviour those
  files describe (an option's effect, a player dialect, a limit), the edit
  belongs in the same commit. Docs that drift are worse than absent ones: the
  method write-up is used as reference material by another project.
- **A measured figure written in the present tense decays into a false one,
  so GRADE IT.** This file is largely numbers -- corpus counts, per-option
  populations, before/after percentages -- and nothing re-derives them. A
  figure is either **historical**, and then it carries the version it was
  measured at ("W_A_R converted to exactly 208 **at v0.5.400**"), or it is
  **live**, and then someone has re-checked it and says so. The ungraded
  middle is the dangerous one, because it reads as current and is cited as
  current: `melody 18.6% -> 100%` was quoted from this file into a task's
  verify long after the tree had moved, and W_A_R's 208 was four commits
  stale before an agent building a test tripped over it.
  Graded at v0.5.407, cheaply, from `presets.json` and `build/fidelity.json`
  rather than from a sweep: **stale** -- "37 of the 82 measured files" (83
  files, and 44 pack above `-S1`), "33 of the 83 preset songs pack at `-S2`"
  (18 do), "37 corpus files drift by zero and 29 drift" (59 and 21 at
  v0.5.407; the original figure predates `--regrid`). **Re-verified live** --
  wave_program's 8 multispeed against 13 single-speed, `--regrid`'s 12
  adoptions, the corpus's 95 files / 83 converting, Skate or Die intro's 829
  attacks against the original's 1021, Kings of the Beach ingame's wave 57.3%
  / gate 11.0%. **One of those "re-verified" figures was wrong anyway**: the
  wave_program split had since moved to 9 and 12 (re-counted from
  `presets.json` at v0.5.453) -- the sharpest example this file has of its own
  grading rule, because it sat under the heading that claims a figure was
  checked and was checked wrong.

  **RE-GRADED AT v0.5.454, AND THREE OF THAT LIST'S FIVE ENTRIES ARE NOW
  STALE -- WHICH IS THE FINDING: "re-verified" IS A TIMESTAMP, NOT A
  PROPERTY.** Everything above is HISTORY, kept because the decay is the
  lesson. Re-taken from the same two artefacts, no sweep:
  * **CONFIRMED, unchanged.** wave_program **9 multispeed / 12 single-speed**
    and `--regrid` **13 adoptions**, both counted from `presets.json` at
    v0.5.454 -- the v0.5.453 re-counts still hold. And the drift split holds
    exactly: **68 zero / 18 drifting of the 86 rows carrying a drift fit** (89
    measured, 3 without one), identical to the v0.5.453 figure to the file.
    **RE-GRADED AGAIN AT v0.5.459, AND BOTH HAVE MOVED -- the line above is
    now HISTORY and is left saying what it said.** wave_program is
    **10 multispeed / 12 single-speed** (Off_the_Cuff's multiplier moved;
    re-graded at v0.5.581 to **11 multispeed / 12 single-speed** when
    Go_Go_Dash adopted wave_program at multiplier 4, the 10 now HISTORY;
    re-graded at v0.5.618 to **11 multispeed / 14 single-speed** when
    Lakers_vs_Celtics and Sun_Never_Shines adopted it at multiplier 1, the
    12 now HISTORY; re-graded at v0.5.625 to **11 multispeed / 16
    single-speed** when Pacific_Coast and Radio_ACE adopted it at multiplier
    1, the 14 now HISTORY; re-graded at v0.5.630 to **12 multispeed / 16
    single-speed** when Lion_Heart adopted it by ear at multiplier 3, the 11
    now HISTORY; re-graded at v0.5.670 to **12 multispeed / 17 single-speed**
    when Wiz adopted it at multiplier 1 (wave .835 -> .985), the 16 now
    HISTORY) and
    `--regrid` has **14 adoptions** (One_on_One_Jordan_vs_Bird adopted; its
    recorded -37.0pp melody collapse does not reproduce -- melody IMPROVES
    0.9903 -> 0.9952 at 180 s). **What caught both was a TEST, not a reading**:
    `tests/test_claude_md_figures.py` re-derives these from `presets.json` and
    fails when this file disagrees, which is the whole argument for committing
    the grading pass rather than repeating it by hand. **RE-GRADED AGAIN AT
    v0.5.481: `--regrid` has **15 adoptions** -- Powerplay_Hockey_USA_vs_USSR
    adopted after the 180 s re-measure the interview asked for, the same
    reversal shape as One_on_One's; the 14 above is now HISTORY.** **RE-GRADED
    AT v0.5.553: **16 adoptions** -- Sanxion adopted once its preset no longer
    carried `no_test_restart` (melody 1.00 both ways, drift -9.17 -> -0.13 per
    1000 at f28b063); the 15 above is now HISTORY.** **RE-GRADED AT v0.5.555: **17 adoptions** --
    Delta adopted (subtune 8 drift -25.0 -> 0.0 per 1000 at 2a13c5f); the 16
    above is now HISTORY.** **RE-GRADED AT v0.5.595: **18 adoptions** -- Star_Paws adopted (regrid +
    regrid_full_debt + regrid_per_play; drift -7.8 -> -0.3 per 1000, gate +12.4
    pp); the 17 above is now HISTORY.** **RE-GRADED AT v0.5.662: **19 adoptions** -- Knucklebusters
    adopted (regrid + regrid_floored; subtune 2 drift -58.8 -> 0.0 per 1000, gate .49 -> .90);
    the 18 above is now HISTORY.** The drift split is not
    re-graded here and must not be: it is a per-file measurement and the
    artefact is now `-t 180` where that figure was taken at `-t 60`, so the
    test SKIPS it rather than comparing two different quantities.
  * **STALE, and its own parentheticals decayed with it.** The corpus is 89
    songs now, not 83; **49 pack above `-S1`**, not 44; **19 at `-S2`**, not
    18. A correction written into a "stale" bucket goes stale on the same
    schedule as what it corrected.
  * **STALE -- "95 files / 83 converting", and the replacement needs TWO
    numbers because the two artefacts answer DIFFERENT QUESTIONS.** 95 files
    tested; **6 are not Hubbard-player tunes** (the same six in both
    artefacts: Casio_Extended, Dont_Step_on_My_Wire, Era_of_Eidolon, Robs_Life,
    Task_Force, Up_up_and_Away), leaving 89 in reach. Of those, **89 convert
    under their PRESET options** (`presets.json`'s 89 songs are exactly
    `build/fidelity.json`'s 89 `measured` rows) and **86 convert on DEFAULT
    options** (`docs/SURVEY.md`, which runs `survey.py ... --legal-restart`
    and nothing else). The three-file gap is **Delta, Dragons_Lair_Part_II and
    W_A_R**, all failing defaults with "TOO MANY NEW PATTERN CREATED" and all
    rescued by their own presets: `prune` and `dedup`, which default False and
    are **not in the `always` block**, plus W_A_R's `max_rows 128`. So **"N
    converting" is not a well-defined quantity unless you say under which
    options** -- and anyone reconciling the two artefacts without that will
    read a real 3-file difference as one of them being wrong.
  * **STALE -- Skate or Die intro is 1020 attacks against the original's
    1021**, `melody` 100%, at v0.5.454. The 829 is a PRE-`_pal_ntsc_indexed`
    number: it is the 20% deficit this very file describes being found and
    fixed at v0.5.410, quoted three hundred lines further down as
    "re-verified live". A figure can be stale against a fix recorded in the
    same document.
  * **STALE -- Kings of the Beach ingame reads `wave` 84.8% / `gate` 85.2%**
    at v0.5.454 (subtune 4, `-S3`), against the 57.3% / 11.0% recorded here.

  **RE-TAKEN AT `-t 180` AT v0.5.460, BECAUSE THE ARTEFACT IS 180 NOW AND
  THESE THREE WERE THE ONLY LIVE FIGURES THE COMMITTED CHECK COULD NOT READ.**
  Every figure above is a 60-SECOND figure and is left saying so; these are the
  same quantities measured in the window every generated document now uses, from
  `build/fidelity.json` (`seconds: 180`, v0.5.459, 89 measured rows). The three
  were SKIPPED by `tests/test_claude_md_figures.py`'s window guard, which is
  what a 60 s figure against a 180 s artefact should do -- and re-measuring is
  what turns the skip back into a check rather than papering over it.
  * **The drift split at 180 s is **84 zero / 5 drifting of 89 rows** (v0.5.663, Trans-Atlantic_Balloon_Challenge's regrid_phase took its drift -0.22 -> 0.00 per 1000; 83 / 6 at v0.5.662, Knucklebusters' regrid_floored took its subtune 2 to 0; 82 / 7 at v0.5.658; 81 / 8 before IK_plus' regrid_phase took its drift 0.21 -> 0.00 per 1000; 80 / 9 before Nineteen's opening rest unroll took its drift 0.24 -> 0.00 per 1000) (95
    traced, 89 measured, all 89 with a fit; re-graded at v0.5.644 against
    that refresh's `build/fidelity.json`, where Bangkok_Knights' drift went
    .62 -> 0/1000 (the v0.5.644 `regrid_prepay` adoption); 79 / 10 at
    v0.5.638, where Dragons_Lair_Part_II's drift
    went -62.5 -> 0/1000 (the v0.5.637 init song remap); 78 / 11 at
    v0.5.623, where Wiz's drift went
    -0.25 -> 0/1000 (the v0.5.623 `aligned_firstwave` adoption) -- it read
    77 / 12 from v0.5.603, where I_Ball's drift went
    +3.06 -> 0/1000 (the v0.5.603 `regrid_full_debt` adoption) -- it read
    76 / 13 from v0.5.566, where Nineteen's drift went
    -1.5 -> 0/1000 (the v0.5.564 `regrid_full_debt` adoption), and
    74 / 15 from v0.5.548, where After_8's drift went
    0 -> -0.13/1000 (held DIGI, moved by cycle 30's digi bit-5 tie fix,
    which raised its melody .93 -> .99; not targeted), 75 / 14
    from v0.5.528, where Arcade_Classics' drift went +0.1 -> 0 (held DIGI,
    moved by the cycle-11 corpus-wide changes, not targeted), 74 / 15 from v0.5.520 (Bump_Set_Spike to 0,
    `bump-set-spike-ntsc-gate`), 73 / 16 from v0.5.517 (Rasputin to 0), 72 / 17 from v0.5.513, 69 / 20 from v0.5.495,
    whose refresh gave the last two rows a fit, 68 / 19 / 87 from v0.5.489
    and 67 / 19 / 86 from v0.5.459), against 68 / 18 / 86 at 60 s (v0.5.495,
    when one file crossed).** `drift_per_1000` is an INTEGRATED offset and so the most
    window-sensitive number the report carries, which is exactly why the two
    windows disagree here and not on `melody`.
  * **Skate or Die intro at 180 s is 3151 attacks against the original's
    3152**, `melody` 100%. This is NOT a correction of the 1020 / 1021 pair
    above: attack counts scale with the window, so the two are the same file
    measured over different spans and both are right. Anyone quoting one must
    say which.
  * **Kings of the Beach ingame reads `wave` 84.8% / `gate` 85.2% at BOTH
    windows** -- identical to four significant figures. It is the only one of
    the three that is window-robust, and that is worth stating: the window
    moves most register columns, and a reader who has learned that would
    otherwise assume this pair had moved too. **RE-GRADED AT v0.5.481: the pair
    is no longer window-robust in the sense above, because `wave` moved for a
    different reason -- Kings of the Beach ingame now reads
    `wave` 94.4% / `gate` 85.2%** after the pulse writer reached it (`pul`
    3 -> 1182, `pspan` 0.00 -> 1.00 in the 0.5.475 -> 0.5.481 A/B); `gate` is
    unchanged, and the 84.8% above is HISTORY. **RE-GRADED AGAIN AT v0.5.511
    (`build/fidelity.json` at 317c259, `-t 180`, presets): the live pair is
    `wave` 94.1% / `gate` 71.1%.** The 94.4% / 85.2% pair of v0.5.481 is now
    HISTORICAL too. Both moved somewhere between v0.5.481 and v0.5.511; the
    v0.5.510 drain (898b491) is one candidate -- `5tt-multirate-subtunes` names
    this file among its 13 movers -- but which change cost `gate` 14 points is
    NOT measured. TODO: bisect it before quoting a cause.
    **BISECTED at 39b5de2** (`kotb-898b491-patch-bisect`, each converter patch
    of 898b491 applied alone onto 3105806, `-t 180`, that tree's presets):
    `5tt-multirate-subtunes` alone reproduces the whole fall, gate 85.16% ->
    71.09%, wave 94.35% -> 94.08%, and 898b491's exact output_sha
    (828c4c688679 -> 7c3e3ee909db); the other five converter patches leave the
    row byte-identical. WHY that change costs the gate is still not measured,
    and whether the loss is accepted is a user decision.
    **RE-GRADED AT v0.5.588 (`build/fidelity.json` at 07c986d-dirty,
    `-t 180`, presets with the `gate_off_firstwave_instruments` adoption):
    the live pair is `wave` 96.6% / `gate` 78.1%.** The 94.1% / 71.1% pair
    above is HISTORICAL. Measured as a single-file A/B at 07c986d (`-t 180
    --sound`, committed presets.json against the adopted one): 94.1% / 71.1%
    -> 96.6% / 78.1%, output_sha 81b08d8a8b64 -> 0b70a3cc7bca -- the
    adoption alone moves it; the 5tt fall is recovered only in part.
    **RE-GRADED AT v0.5.668 (`build/fidelity.json` at 846c788, `-t 180`,
    presets with `row_hard_restart` on this file): the live pair is
    `wave` 96.9% / `gate` 100.0%.** The 96.6% / 78.1% pair above is
    HISTORICAL. The round's adoption A/B read gate .781 -> 1.000; output_sha
    is now ca1924712100.
    **RE-GRADED AT v0.5.682 (`build/fidelity.json` at 892d7a7, `-t 180`,
    presets with `park_wave` on this file): the live pair is
    `wave` 99.7% / `gate` 100.0%.** The 96.9% / 100.0% pair above is
    HISTORICAL; park_wave alone moved `wave`. output_sha is now 96c27bbcc4d2.
  And the sentence this paragraph used to end on -- "the last two matter
  because two OPEN tasks key their verify on them" -- is itself HISTORY:
  checked against `.claude/tasks/whattask.json` at v0.5.454, **no task quotes
  either figure** (the one apparent hit is a line number, `goatwriter.py:3829`,
  not an attack count). The rule it states is still the point; the count of
  tasks depending on it was a fact about one plan.
  **ONE PROVENANCE CAVEAT ON EVERY FIGURE RE-TAKEN HERE.**
  `build/fidelity.json` is labelled **`64c795b-dirty`** -- generated one commit
  back from a working tree carrying uncommitted converter work -- while its
  rows stamp `version 0.5.454`. So these are v0.5.454 numbers from a DIRTY
  tree, which is the state this file elsewhere forbids taking a fidelity number
  from. They are the right numbers to grade against because they are what the
  artefact says; they are not numbers from a clean HEAD, and the owed corpus
  refresh will move some of them.
  **The cheap grader is the pair of generated artefacts**, not a corpus run --
  `presets.json` for populations and `build/fidelity.json` for per-file
  figures, both regenerated on the commit that changed them. (Every
  `README.md §` cross-reference elsewhere in this file was checked against
  README.md at v0.5.453 and all exist, `--regrid` included -- that check
  passes clean.)
- **A gate signature encodes an ADDRESSING MODE, and three files were paying
  for it.** `SPEED_GATE`, `SPEED_GATE_IMM`, `OUTER_GATE` and `OUTER_GATE_RTS`
  all open on `Î` -- `DEC abs`. A player whose counter lives in ZERO PAGE
  spells the identical idiom `DEC zp` (two bytes) and `STA zp` (two), so the
  branch between them steps over one byte fewer and reads `BPL +5` where the
  absolute form needs `+6`. **Two differences, not one**, which is why a
  near-miss search never finds it. This is the third sighting of that shape:
  Ninja's `SPEED_GATE_IMM` (v0.5.248) and the `OUTER_GATE_RTS` spelling before
  it. `SPEED_GATE_ZP` and `OUTER_GATE_RTS_ZP` are the zero-page pair, each
  consulted only where the existing spellings matched nothing.
  **And one gate picks its reload from the PAL/NTSC flag.** This was written
  as "the standing hypothesis this file carries for Skate or Die intro, found
  real somewhere else". **It is no longer a hypothesis: at v0.5.410 it was
  found real in Skate or Die intro itself**, and it was the whole of that
  file's 20% deficit. Its init reads `LDX $02A6` and indexes THREE tables by
  it — two of which the gate readers already locate — so entry 0 gave NTSC's
  127 and 2 (row 384/127, refused by `MAX_ROW_DENOMINATOR`, falling back to a
  flat 3) where PAL's 4 and 1 give `2 x 5/4 = 5/2 = 2.50` frames, packing
  exactly as tempo 5 at `-S2`. `--pace` read the old state as a ratio of
  exactly 1.200 with IQR 1.200-1.200 over 826 gaps, and the fixed state as
  1.000 with IQR 1.000-1.000 and drift 0.00. `_pal_ntsc_indexed` is the
  reading, shared by both gate readers, and it matches **exactly one corpus
  file**. Note why nothing had reached it: that file installs its own IRQ, so
  its header's `playAddress` is 0 and the play-address-anchored rescue
  spellings below correctly decline — a file can be unreachable by every
  spelling and still have a readable gate. The original sighting was Las
  Vegas, which reads `$02A6` (the KERNAL flag, 0 = NTSC) and
  chooses between two immediates, carrying the value in **Y** -- `LDY #imm ...
  STY` where every other spelling is `LDA #imm ... STA`. Nothing anchored on
  an `LDA #` opcode could ever have seen it. `OUTER_GATE_PAL` takes the PAL
  branch, because this corpus is PAL and every measurement here compares
  against a 50 Hz trace.
  Both files were reported by the `len` column as ending ~20 s early, which is
  how they were found at all -- **no other column can see a tune that plays
  the right notes at the wrong speed**, and both read `melody` in the high 80s
  or 90s throughout. `--pace` named the cause in one line each: a ratio of
  exactly 0.800 with an interquartile range of 0.800-0.800 and MAD 0.0, which
  is *a wrong constant, not a mechanism*, and `drift = -1/(skip + 1)` with
  drift -200/1000 gives skip 4 before any disassembly. Both files' gates
  reload 4.
  **The rescue spellings are ANCHORED AT THE PSID PLAY ADDRESS** (v0.5.402),
  and that is not tidiness: searched file-wide, the zero-page shape matched
  ordinary code in Spellbound and took its melody from 93% to 38%. An outer
  gate is the first thing the frame routine does, so it sits exactly at the
  header's `playAddress` -- Samantha Fox $7006, Las Vegas $5006, Spellbound
  $E012 are all precisely that, and moving the anchor ONE BYTE finds nothing.
  A file whose header names no play routine (it installs its own IRQ) anchors
  nothing and declines, which is the right answer rather than a guess. Note
  the asymmetry: only the OUTER gates take this anchor. `SPEED_GATE_ZP` is the
  inner gate and lives wherever the player put it (Samantha Fox $70C7), so it
  is still a file-wide search and still carries that risk.
  Fixed at v0.5.401: Las Vegas and Samantha Fox both reach **attacks exact
  (1051/1051 and 958/958), melody/sequence/pitch 100% and `len` +0.1 s**;
  Spellbound, which carried the same unread zero-page gate, goes melody
  93 -> 95% and `drift -90.9 -> len +0.1s`. Exactly three corpus files move.
  **The multiplier is part of the fix, not a separate step.** Reading a gate
  changes `effective_frames`, so `recommended_multiplier` changes, so
  `presets.json`'s `multiplier` is stale until regenerated -- at v0.5.401, Las
  Vegas and Samantha Fox `-S1 -> -S4`, Spellbound `-S2 -> -S5`. Between the
  two, the conversion emits a row for one rate and is packed at another: Las
  Vegas converted to **silence** and Samantha Fox played three times too
  fast, both with `melody` still reading 100%. A detection change that moves
  a row length is not testable until presets are regenerated with it. The
  play-address anchoring above (v0.5.402) is a later hardening of this same
  v0.5.401 fix, not a separate one -- both this "Fixed" result and the
  multiplier flip belong to v0.5.401, which this paragraph did not say until
  now (its own "ungraded middle" problem, per the grading rule above).
- **The corpus byte-hash is the check of last resort, and this is its recipe.**
  Named all over this file and never spelled out until now, which is how it
  ended up living in a handoff doc:

      rm -rf <scratch> && mkdir -p <scratch>
      git archive HEAD | tar -x -C <scratch>
      cp python/tools/siddump-rt/siddump.exe <scratch>/python/tools/siddump-rt/

  then convert every corpus `.sid` on both sides through
  `fidelity._preset_opts` against the repo's `presets.json`, sha the bytes, and
  report *converted / refused / compared / moved*. The `cp` is not optional:
  `siddump.exe` is gitignored, so a clean export has none, and without it the
  harness silently measures only the single-speed files -- v0.5.235 read a
  whole invalid baseline that way.
  It answers the one question nothing else does -- **which files a change
  actually reaches** -- and it has repeatedly been the thing that separated
  "no dimension can see this" from "this reaches nothing". Expect an exact
  number and name the files: "exactly 1 moved (W_A_R)" is evidence, "no
  regressions" is not.
- **Four small readings that cost a session each, and lived only in a handoff
  doc until now.** None is a lesson about method; each is a fact about this
  code that reads the opposite way round if you guess.
  * **`instr 00` means "keep the current instrument", not "no instrument".**
    Goattracker holds the last non-zero instrument column until a row sets one
    (`gplay.c:914`), so a pattern full of `00` is inheriting, not silent. 5
    Title Tunes has 160/160/32 such rows and they are all correct; Pygmies
    Revenge's 256/4/128 are all *before* that channel's first instrument and
    are also correct. **The third sentence used to name International Karate
    as "the one real case -- channels 1 and 3 set no instrument on ANY row".
    That is FALSE and was checked at v0.5.410**: its three voices name an
    instrument on 263 / 71 / 94 rows and IK+'s on 105 / 127 / 27, censused
    over every pattern each voice's orderlist reaches and read back with
    `songview.parse_sng` rather than from the emitter. Ask the precise
    question instead -- how many NOTES sound before their own voice has ever
    named an instrument, walking the orderlist in play order -- and the answer
    is **four files and 61 notes**: Dragons_Lair_Part_II 32 (subtunes 5 and 6,
    voice 2), Bangkok_Knights 20 (voice 0), Delta_Mix-E-Load_loader 8 (voices
    0 and 2), Gremlins 1. Neither IK file is among them. The lesson is the one
    this bullet is about: `instr 00` is inheritance, so "names no instrument"
    is never the quantity you want -- "sounds a note before the first one" is.
  * **`songview`'s `instruments[0]` has `number = 1`.** The list is 0-based and
    the numbering is not; with Goattracker numbering patterns in HEX and the
    editor's pattern being post-dedup, three separate off-by-somethings sit
    between a listener's screenshot and an index in this code.
  * **`_preset_opts` passes `False` for an absent key, never `None`.** So
    `opts.get(k) is None` is never how to ask whether a song set an option, and
    a probe testing for `None` sees every option as unset.
  * **`gplay.c:334` stops the song outright** when the gatetimer reaches the
    channel's tick -- total, not graceful, which is why `_hard_restart_ticks`
    bounds by the row and why the silent park bounds by `MAX_PATTERNS`.
- **A bound the codebase KNOWS is not a bound the emitter ENFORCES, and
  gt2reloc will not tell you.** `patterns.MAX_PATTERNS` is 208, matching
  GoatTracker's own `MAX_PATT` (gcommon.h:30), and three call sites already
  respect it -- `apply_tempos` drops a clone rather than exceed it,
  `reindex_tracks` refuses a copy at the limit. `legalise_restarts` did not:
  `--silent-park` appends one silent pattern per file, and W_A_R converted to
  exactly 208 **at v0.5.400**, so it shipped **209**.
  **That number is history, not a present fact, and the tense matters.** At
  v0.5.404 W_A_R converts to 163 patterns (164 with the park) and the corpus
  maximum is Gremlins at 195 -- its `rows` field moved 47102 -> 45674 in
  `087f192`, the speed-gate commit, and nothing since sits near the boundary.
  So the literal historical repro no longer occurs through the live pipeline,
  and two OTHER guards (`convert_patterns`' own `>= MAX_PATTERNS: raise` and
  `apply_initial_instruments`' `break`) keep every appender below it before
  `legalise_restarts` is reached. The guard is a second line of defence now
  rather than the only one. Found by the agent asked to write the test for
  it, which had to construct the boundary state deliberately to prove its
  test could fail -- and that is the lesson worth keeping: **a regression
  test whose scenario the pipeline has drifted away from will pass forever
  without ever exercising the guard**, so pin it at the seam the guard owns
  rather than at the file that once reached it. Nothing anywhere reported that. gt2reloc
  packed it and returned success, the byte-exact fixture was unaffected, the
  suite was green, and `survey.py` counted it as converted -- while the packed
  player ran subtune 0 at gplay.c:198's DEFAULT tick (`6 * multiplier - 1`)
  instead of the `CMD_SETTEMPO 9` sitting on row 0 of the pattern its orderlist
  enters on. 24 calls a row against 9 is the 8/3 that a previous session
  measured and could not explain.
  Fixing the one condition took the corpus's third-worst melody row to a
  perfect one: **melody 18.6% -> 100%, sequence 19.4% -> 100%, pitch 73.7% ->
  100%, adsr 25.7% -> 100%, wave 59.6% -> 97.9%, gate 14.7% -> 79.9%, and the
  attack count 70 -> 327 against the original's 327 exactly.** One corpus file
  moves and it is W_A_R.
  Three things generalise. **The failure was silent in every channel this repo
  has** -- an overrun one index past a table's end is the same class as the
  `exectable` case that `tests/test_table_validation.py` exists for, and the
  pattern COUNT had no such test. **The right failure was already written down
  beside the missing guard**: the `MAX_TRACK_LEN` branch declines to park
  "because an unpackable file is worse than a looping one", and a file one
  pattern over the limit is worse still, because it is not unpackable and so
  nothing announces it. And **the previous session's frame was the trap**: it
  had located the symptom exactly ("subtune 0 runs at the default tick") and
  named the next step as reading `greloc.c`'s tempo handling -- which is
  correct code doing nothing wrong (`greloc.c:1823-1830` keeps a global tempo
  and merely decrements it). A correctly located symptom can still point at
  the wrong file; the census that found it was "which files exceed a limit the
  code already names", not more disassembly.
- **Packing passes `gt2reloc -O0`, and that is not optional.** Its
  pulse-optimization skipping is default-on and makes the packed player execute
  no pulse table on the note-fetch tick, so a duty cycle advances on two calls
  in three where the player advances it every frame. All three packing sites
  (`fidelity.pack_sid`, `survey.py`'s own packer, `convert.ps1`) pass it;
  `pack_sid(pulse_skip=True)` restores the default for an A/B. A pulse
  measurement taken before v0.5.189 is not comparable to one after.
- **Packing back to a `.sid` needs `--legal-restart`.** Hubbard's `$FE` track
  byte means "tune ended", and the only way an orderlist can say that is an
  out-of-range restart position — which `greloc.c:244` rejects, so `gt2reloc`
  writes nothing and reports nothing (its error path goes to a console that
  does not exist headless; **test for the output file, never the exit code**).
  Off by default because it changes the bytes and the fixture carries three
  such tracks; `presets.json`'s `always` block sets it. See README.md
  § `--legal-restart`.
- **`multiplier` is not the only thing between the player's calls and ours.**
  Two more stand there, they point in opposite directions, and Ninja's bit
  `$02` had both. A call the player *skips* -- the outer gate, `RTS` spelling
  or not -- is a call our wavetable steps anyway, so `n` of its working calls
  occupy `n * (O + 1) / O` of ours (`goatwriter._gate_calls`; **not**
  conditional on `--skip-gate`, which is about how long a row lasts). And a
  call it *makes without running the block* -- the note-start path jumping
  past the effect code -- means a per-note counter reads 1, not 0, on the
  first call that reaches it, so a threshold of `t` buys `t - 1` calls. Both
  readings look reasonable and both were settled by tracing patched copies of
  the file rather than by reading the 6502 again: `threshold = 1` sounds the
  attack for zero frames, and redirecting one `LDA` printed the counter into
  `$D404`, where it read `1 1 2 3 4 4 5` and named the gate. See § 7.aaaaa.
- **Read `--pace`'s spread before its number: a tight ratio is a constant, a
  loose one is a mechanism.** Ninja measured `0.750` with an interquartile
  range of `0.750-0.750` over 858 gaps -- three quarters on *every* gap, which
  no musical irregularity can produce and only a wrong constant can. It was
  the fallback tempo, taken because `SPEED_GATE` missed the player's gate by
  **one byte of branch offset**: `DEC / BPL +5 / LDA #$02 / STA` against the
  pattern's `BPL +6 / LDA abs`, because `LDA #imm` is two bytes where
  `LDA abs` is three. A signature that encodes an addressing mode encodes an
  instruction length, and that length is in every branch offset around it --
  so two spellings of one idiom differ in two places at once, and matching
  neither is indistinguishable from the player not having the feature.
  Reading it took Ninja to melody/seq/pitch 100% and `retrig` 1.00 from
  85/86/79% and 1.33. `SPEED_GATE_IMM` is a **fallback**, consulted only
  where the absolute form found nothing: 35 files carry its shape and 33 of
  them already read a gate, and a wrong tempo is worse than the old constant.
  See § 7.eeeee.
- **The same lesson, one table over: the "music selector" signature encoded an
  addressing mode, and what it read was the DESTINATION of a copy.** Three
  players (Action Biker `$C2AB`, Samantha Fox `$7D35`, Spellbound `$EF9A`)
  copy the six bytes of the selected subtune's three pointers out of the track
  table into a fixed six-byte scratch buffer, and the rest of the player reads
  the buffer. The subsong chain fingerprints that reader (`LDA buf,X / STA $4B
  / LDA buf+3,X / STA $4C`), so it names the **buffer**; the selector
  signature exists to correct it to the table. See § 4.4. It opened on `CLC / ADC $abs / TAX` (`18 6D lo hi AA`), which
  these three spell `ASL / STA $zp / ASL / CLC / ADC $zp / TAX`, one of them
  with four more instructions before the load -- so all three kept the buffer,
  which holds whatever subtune the *ripper* last inited. That is the header's
  `startSong`, and it shows: Action Biker (startSong 2) had our o0 = the
  original's s1 and its o2 duplicating it, Samantha Fox (startSong 10) was
  shifted by one across all fourteen with our o0 = the original's s9, and
  Spellbound (startSong 1) got the harmless case where the buffer happens to
  equal entry 0 and only its later subtunes shifted. The invariant is the copy
  loop the arithmetic feeds, not the arithmetic: `BD ?? ?? 99 ?? ?? E8 C8 C0
  06 D0 F4` names the same address as the old shape in all 38 files that
  carried both, and rescues exactly these three. **Anchor a signature on the
  instruction that names the address you want, never on the arithmetic in
  front of it** -- and when a load and a store in the same idiom both name a
  table, ask which one the *player* reads.
  Two things fell out of it. `--diagnose`'s correspondence matrix had been
  reporting the defect correctly for as long as it existed, while the report's
  rows were fine, because `--search-subtunes 3` (the default) was silently
  compensating: **a shim that hides a defect from the score does not hide it
  from the file**, and the shipped `.sng` played its subtunes in the wrong
  order the whole time. And Spellbound was the single file where the init
  dispatch (3) and `track_table_extent` (4) disagreed; reading the table one
  entry early is what gave the layout one row more of room. **A standing
  disagreement between two independent readings is a lead, not a tie to be
  broken by preference** -- they now agree on all eight files that carry both,
  and `tests/test_tracks.py` pins the count at 8.
- **To ask whether a constant matters, hash the output -- do not re-derive
  the quantity it is bounded by.** Two scripts asked whether
  `HARD_RESTART_FRAMES` changes anything by reconstructing each song's row:
  one parsed it out of a log line and swept up the "in N pattern(s)" count,
  the other took the header's subtune count where the converter uses the
  emitted one. They answered 0 files and 2 files; converting at each value
  and hashing answers 3, needs no row, and cannot drift. Same shape as the
  probe of § 7.ggggg: a re-derivation has to get every input right, and the
  tool already has them.
- **The option that removes a defect is not always the fix for it.**
  `--no-test-restart` deletes the testbit frame on every note's first frame,
  and that frame is the only one our conversions spend below `$10` -- which
  is what siddump requires to print a note at all (siddump.c:434-437). Forced
  corpus-wide it takes `hold` +69.9pp and `melody` **-26.3pp on 68 files**,
  Delta Mix-E-Load to 0%: four columns collapse because the instrument can no
  longer see our attacks, not because the music changed. The frame is
  standing in for the release the players make at the end of every untied
  note and we never made. What was wanted was the release --
  `HARD_RESTART_FRAMES`, Goattracker's own gate-off before a note, which was
  **2 calls** where every other rate here is `frames * multiplier` and is now
  2 frames. Five files gain 25-45 points of melody and none loses half a
  point on anything. See § 7.hhhhh.
- **A rate read out of the player is per *frame*; every table Goattracker
  applies it with steps per *play call*.** They agree only at `gt2reloc -S1`,
  and **49 of the 89 preset songs pack above `-S1` -- 18 at `-S2`, 31 at
  `-S2` or `-S3`**, the rest higher (re-counted from `presets.json` at v0.5.638,
  when Dragons_Lair_Part_II went from `-S2` to `-S3`; 19 at `-S2` at v0.5.520,
  when Bump_Set_Spike went from `-S5` to `-S3`; 30 at v0.5.454; it was 44 of 83 with 18 and 26 at v0.5.407). Anything new that carries a
  rate — a slide step, a sweep, a table delay, a transient length — must be
  divided by `multiplier` at the point it is encoded, the way
  `build_speed_table`, `_drum_speed`, `_rise_speed_index`, `_wave_hold_byte`
  and the pulse programs now are -- and `_wave_program_entries` since
  v0.5.235, which until then simply *refused* every multispeed file rather
  than dividing, and **`_filter_entries` only since v0.5.363**. That one is
  the cautionary case for this whole bullet: the list above was *written down*
  and the filter emitter was simply never added to it, so the rule sat two
  paragraphs from an emitter that broke it for the life of the project. It was
  not even given a `multiplier` parameter to ignore -- the call site passed
  four arguments and the fifth did not exist. A listener reported ACE II's
  filter as "missing"; it was routed correctly (`filt` 2994/2997) and sweeping
  **three times too far**, 2304 a frame against the player's 768, which is
  exactly its `-S3`. `cut` had been reporting it all along, at 2.39x. **When a
  rule names the functions that obey it, that list is a checklist to re-run
  against the tree, not a record to append to** -- grep for what writes a rate
  byte, not for what already calls `multiplier`. Fixing it moved 9 files, zero
  of them `-S1`, and `cut` was the ONLY column that moved on any of them:
  Saboteur II 3.99x -> 1.48x, Thundercats 3.13x -> 1.13x, Food Feud
  2.96x -> 1.13x, ACE II 2.39x -> 0.79x. **A restriction is not a neutral default.** That one was
  written down honestly in its own docstring, stood for 32 versions, and was
  holding back the largest group of the onset census: seven files whose
  `--wave-program` the preset search had measured twice and could never
  select, because at `-S2` and above the option changed no bytes at all. When
  an option is offered and never chosen, hash the output before theorising
  about the criterion (`--baseline` prints it). **Encode the rate against the
  loop that consumes it, not the constant that names it**: a wavetable delay entry is
  current for `value + 1` calls, not `value` (gplay.c:697-704), and reading
  the range out of `gcommon.h` instead left every multispeed file's attack a
  call too long from v0.5.82 to v0.5.130. `tests/test_call_rate.py` now
  transcribes that loop and times the shapes against it. **And check that a
  rate byte is only a rate**: the triangle pulse engine (v0.5.174, 24 files)
  packs the step in `& $E0` and the frames between steps in `& $1F` at the
  same record `+6` the other two pulse engines read as a plain per-frame rate,
  so reading it as one would make a slow sweep frantic and a static record
  swept. Until v0.5.99 **no number in `FIDELITY.md` could
  move on such a change**: stock siddump calls the play routine `seconds × 50`
  times whatever the PSID speed field says (`siddump.c:309/325`), so the trace
  saw every file as multiplier 1. `python/tools/siddump-rt` (vendored siddump
  1.08 plus `-m<n>`, calls per displayed frame) closes that, and `fidelity.py`
  now traces each conversion at the rate it was packed for. **Build it before
  taking a fidelity number** — the harness refuses a multiplier > 1 song
  without it rather than trace one at half speed. A differential hash over the
  corpus is still the check that a multiplier-dependent edit *reaches*
  anything (the multiplier-2 songs must change bytes and the multiplier-1 ones
  must not); the trace now says whether it lands in real time. It also said
  something new: 17 of the 33 *score* better at 50 Hz than at the rate they
  are packed for. **That is a fact about `melody`, not about the files** —
  see the bullet above; timed with `--pace`, 32 of the 33 are closest to the
  original at their packed rate. See H2G-CONVERSION-METHOD.md § 7.bb,
  `tests/test_call_rate.py`, `tests/test_calls_per_frame.py` and
  `tests/test_pace.py`.
- **`--max-rows` defaults to 94 — do not change the default.** It is what the
  byte-exact `Commando.sng` fixture encodes, and that fixture is the project's only
  fidelity anchor. See README.md § `--max-rows`.
- Test: `python -m pytest tests/ -q` (from `python/`). Treat any output-changing edit
  as a regression unless it's an intentional new feature (in which case update/extend
  the reference fixtures, don't just delete the assertion).
- Module layout mirrors the VB6 pipeline 1:1, each stage in its own file:
  - `sidfile.py` — PSID/RSID header parsing (`load_sid`), plus
    `find_relocation`, which reads the page-copy loop of a file that moves
    part of itself at init (I, Ball) so `to_offset` can resolve the
    addresses its player names. Consulted only when the plain formula
    lands outside the file, so it cannot change a file that already works.
    Also `find_init_writes`, for a player whose table addresses are not in
    its instructions at all but written over them by the init routine
    (Devils Galop). Applied only to a file whose tables as they stand name
    no patterns, so — like the relocation — it can rescue a file that reads
    nothing and never disturb one that reads correctly.
    Also `find_freq_table`, which locates the player's own note frequency
    table and places it against Goattracker's. It returns two numbers that
    mean opposite things: a `shift` (the note byte is offset, a converter
    defect — one corpus file, Skate or Die intro, whose table has a `$0000`
    at entry 0) and a `detune` (the whole table is tuned elsewhere, which
    no Goattracker file can express — four files carrying NTSC tables).
    Only the shift is applied; the detune is reported and used by
    `fidelity.py` to name the original's notes on its own tuning.
  - `search.py` — wildcard opcode-pattern search (`search_file`, port of `SSearchfile`).
  - `detect.py` — player-engine signature chains (`detect`, port of the
    `FindInstruments`/`FindSubSongs`/`FindTrackSelector`/`FindPattern`/
    `FindPlayerVersion` blocks in `loadfile()`). Returns a `Detection` dataclass.
    Every signature in the instrument chain fingerprints the *store* into the
    SID (`LDA record,X / STA $D40x,Y`), which is why a player that reaches the
    SID through subroutines matched none of them. `INSTRUMENT_INDEX_SHAPE`
    fingerprints the *load* instead (`LDA idx,X / STX / ASL ASL ASL / TAX /
    LDA record+2,X`) and is consulted last, so it can rescue a file that finds
    nothing and never disturb one that reads correctly — the same rule as
    `find_relocation` and `find_init_writes`. The one match it yields names
    two things: the instrument table, and the per-voice instrument index array
    (`Detection.initial_instruments`).
    `_find_table_vibrato` follows the same rule for the *other* vibrato: the
    command-table engine (Hollywood or Bust, Chicken Song) parameterises it
    with an LFO table rather than the `$78`/`$07` pair every other player
    shares, so it is consulted only where `_find_vibrato` returned None.
    Note what finding it turned up about the target: Goattracker's vibrato
    half-period is `cmp + 2` play calls, **not** `cmp / 2` -- simulated from
    `gplay.c:795-801` rather than read off it. `_classic_vibrato_entry` was
    built on the `cmp / 2` reading and oscillated at about half the player's
    rate until **v0.5.129**, which corrected `cmp` to
    `bound * multiplier - VIBRATO_CMP_BIAS` across 49 files. `rshift` was
    *not* touched: the old derivation equated the player's peak-to-peak with
    a Goattracker amplitude, and that error cancelled the doubled period
    exactly -- correcting both would have doubled every file's depth. **No
    dimension of `FIDELITY.md` measures an oscillation rate**, so the report
    could not adjudicate the fix (15 files toward the original, 15 away, mean
    melody unchanged); `--baseline` byte-hashing settled its reach instead.
    See H2G-CONVERSION-METHOD.md sections 7.kk and 7.ll -- and note that the
    two sections formerly both numbered 7.jj are now 7.jj and 7.kk.
  - `tracks.py` — `convert_tracks`, port of `GoatConvertTracks`. Also
    `apply_initial_instruments` (behind `--initial-instrument`), which gives a
    voice the instrument the player starts it on where no pattern names one.
    **Off by default and deliberately not in `presets.json`'s `always`
    block**: the index array is mutable player state, so its file-image value
    is the starting instrument only for a rip of a single tune, and wrong for
    a fifteen-subtune demo. **IT HAS A BENEFICIARY, MEASURED AT f0fd20c: `Delta_
    Mix-E-Load_loader`, which is now adopted in `presets.json`.** The v0.5.410
    figures this bullet used to carry (Delta losing `wave` 99.7 → 66.4% and
    `adsr` 66.7 → 33.3%, Bangkok_Knights losing too) were taken under the
    off-by-one numbering `3262907` fixed, so they measure the bug and are
    HISTORY -- do not re-quote them. Re-taken at -t 60 against the shipped
    preset, Delta **gains** `adsr` 66.7 → **100.0%** with `adsr_gated_off`
    44 → 0, `reversal_ratio` 0.484 → 0.978, `bend_ratio` 0.792 → 0.940 and
    `wave` 99.73 → 99.83%, and its comparable-instrument count goes 2 → 3 with
    all three matched. The option reaches **3 of 89** songs; the other two
    (`Dragons_Lair_Part_II`, `Gremlins`) move bytes and leave EVERY numeric
    column identical, and they emit 10 and 7 subtunes against Delta's 1, so the
    hazard above argues against them independently of the score. Note too that
    `Delta_Mix-E-Load_loader`'s PSID header declares **16** subtunes while its
    `.sng` emits **1**: the criterion for the hazard is the EMITTED count, not
    the header's, and the docstring does not say which it means. See
    README.md § `--initial-instrument`.
  - `patterns.py` — `convert_patterns` + `reindex_tracks`, port of `GoatConvertPattern`
    (pattern decode, >376-byte pattern slicing, track pattern-number re-indexing).
  - `goatwriter.py` — `build_sng`, port of `GoatClear` + `GoatSave` (assembles the
    final `.sng` byte buffer: header, tracks, instruments, wave/pulse tables, patterns).
  - `convert.py` — orchestrates the above into one `convert(sid_path) -> bytes` call.
  - `cli.py` / `__main__.py` — argparse entry point.
- Unlike the VB6 original (which uses giant pre-sized, zero-initialized 2D arrays and
  1-indexed loop quirks), the port models data as plain Python lists/dataclasses. Where
  that required reasoning through non-obvious VB behavior (off-by-one loop bounds that
  read one past written data and rely on implicit zero-fill, e.g. the pattern-slicing
  loop in `GoatConvertPattern`), the equivalence is explained in a docstring/comment at
  the point it matters — see `patterns.py`'s `_slice_pattern`. When extending this port,
  re-derive from `h2g.frm` rather than from the Python code's comments alone if the two
  ever appear to disagree; the VB6 source is still the ground truth for what the
  original tool did, even though the Python port is now where new work happens.

## Parallel work: branches, worktrees, PRs

Several agents have repeatedly worked this repo at once. Sharing one working
tree does not survive that, and the failures are not theoretical — both of
these happened:

- A fork had to **blob-stage** its commit because siblings held uncommitted
  edits in the same files. That left `cli.py`/`convert.py`/`goatwriter.py` in
  the tree *without* its hunks while the committed `presets.py` referenced
  options those copies did not accept. For a while, no measurement taken from
  the working tree was valid — and nothing announced that.
- v0.5.72 shipped `--filter` wired into `convert()` and README but into
  neither `presets.py` nor `_preset_opts`. It reached nothing. A regeneration
  taken in that window would have written an `always` block without it and
  shipped the feature inert.

So, for any work that runs concurrently:

- **One branch per unit of work, one PR per branch.** Branch from a pushed
  `master`, never from a tree holding someone else's uncommitted edits.
- **Each concurrent agent gets its own git worktree** (`isolation: "worktree"`
  on the Agent tool). There is then no shared working tree to corrupt, and a
  sibling's half-finished edit cannot silently enter your measurement.
- **NEVER `git stash` in a fan-out. A worktree is not a whole repo, and
  `refs/stash` is one of the refs it does not get its own copy of.** Two agents
  stashed concurrently to snapshot their work before an A/B; one `git stash
  pop` returned a *sibling's* diff — a 47-line `goatwriter.py` change that
  belonged to another task entirely — and afterwards `git stash list` was
  empty while `git fsck --unreachable` showed **100+ dangling stash-shaped
  commits** in the object store. So this has been happening unnoticed across
  earlier sessions, not just once. Both agents concluded the other's work had
  been destroyed and opened recovery tasks; **neither was right** — the
  surviving worktree held a superset and the only lines that differed were
  docstring prose. That is the part worth fearing: the failure is silent, the
  diagnosis from inside one worktree is *wrong in both directions*, and the
  recovery was luck. Snapshot with `git diff > x.patch` and `git apply -R`, or
  copy the file, or use a scratch branch. The same caution applies to anything
  else stored per-repo rather than per-worktree — `refs/stash`, the object
  store, `.git/config`, and the index of any worktree you did not create.
- **A worktree isolates the CHECKOUT. It does not isolate the SCRATCHPAD, and
  concurrent agents share the orchestrator's.** Seen at v0.5.409: a delegated
  agent's `bh_probe.py` and a whole `bh_scratch/` corpus export appeared in the
  *orchestrator's* scratchpad directory, and the orchestrator's own
  identically-purposed `bytehash.py` had vanished by the time it was next
  needed. Nothing announced either. This is exactly the shared-fixed-filename
  failure this project already fixed **inside** `fidelity.py` at v0.5.66 --
  two runs writing one directory with the same filenames and silently
  measuring each other's intermediates, producing plausible numbers about the
  wrong tune -- reappearing one level up, between the agents instead of
  between the runs. The isolation flag does not reach it because the
  scratchpad is not in the repo and so is not in anybody's `touches`.
  The convention: **give every probe a name no sibling would choose** -- a
  per-agent subdirectory, or a task-id/cycle prefix on the file itself
  (`bh_cycle1.py`, `rec1.jsonl`) -- and never a bare `probe.py`, `scratch/` or
  `out.json`. The same rule covers a scratch path that escapes the session
  directory at all: `cp x /tmp/...` **succeeds** on this machine, so an
  `|| <scratchpad fallback>` after it never runs and the file lands somewhere
  the next command cannot find. Two sightings, one session apart.
  The dispatch-template half of this -- telling each agent where to put its
  scratch -- lives in the `mit-setup` plugin outside this tree, so it cannot
  be fixed here; this bullet is the half that belongs to the repo.
- **No PR touches `SURVEY.md`, `presets.json` or `FIDELITY.md`.** They are
  generated; parallel branches conflict on every line of them, and a
  per-branch regeneration records a tree state that never existed.
  `master` regenerates **once**, after the merges, per the rule above.
- **Re-take every number after rebasing onto what landed.** HEAD moving under
  a fork has invalidated measurements more than once; numbers from the tree
  you started on are not numbers about the tree you are merging into.
- **Verify the staged path list before committing** (`git diff --cached
  --name-only`). One fork committed nine duplicate files at the repo root and
  then swept a sibling's uncommitted work in while trying to amend it.
- Worktree checkouts can be CRLF against LF blobs, which shows up as bogus
  whole-file merge conflicts. Normalise before concluding the conflict is
  real — and note that it usually is real anyway.
- **A worktree has no build artefacts, and this harness needs one.**
  `python/tools/siddump-rt/siddump.exe` is gitignored, `fidelity.SIDDUMP`
  resolves it relative to the module, and a multiplier > 1 song is *refused*
  rather than traced at the wrong rate — so a `--fidelity` search run in a
  fresh worktree silently scores only the single-speed files. It produced a
  clean-looking baseline of 15 selected songs against the real 30, and the
  difference was read as a converter change for a while before the missing
  binary turned up. Copy or build it in the worktree first, and sanity-check a
  known multispeed file before trusting anything a fresh checkout measured.

### Say, for every proposed task, whether it can be delegated

**Whenever you list next steps — in a handoff, in a "what next", in a plan —
tag each item with how it can be run.** The three tags, and what qualifies:

* **`[subagent]`** — safe to hand to one agent (the Agent tool, `/subtask`).
  Qualifies when the change is confined to `python/h2g/` or one harness module,
  is verified by a corpus byte-hash plus a targeted A/B, and **touches none of
  `SURVEY.md`, `presets.json`, `FIDELITY.md`**. Always give it
  `isolation: "worktree"`, and brief it to copy
  `python/tools/siddump-rt/siddump.exe` into that worktree first — the binary
  is gitignored, and without it the harness silently measures only the
  single-speed files (v0.5.235 read a whole invalid baseline that way).

  **A worktree is not a third kind of delegation.** It is the isolation flag,
  and a subagent *and* an agent inside a workflow can each take it
  (`isolation: "worktree"` on the Agent tool, `opts.isolation` in a workflow
  script). What it buys is one checkout per agent, which is what stops two of
  them corrupting a shared working tree. The choice to make is subagent vs
  workflow — one report, or many.
* **`[main]`** — this session only. Anything that regenerates an artefact, runs
  `presets.py --fidelity` (it writes `presets.json`), or commits. Cost scales
  with the toggle count -- and the seven-toggle figure is TIMED now rather
  than extrapolated. **8 minutes at five toggles** (v0.5.300, 83 songs), 15 at
  six, and **25m21s at seven** (127 combinations): measured at v0.5.455 with a
  stopwatch around the whole corpus run, **1521 s over 89 songs = 17.1 s a
  song**, 89/95 convertible with zero failures. This line used to read "about
  a minute a song ... which is 80 serially", **3.2x the truth**; and a
  six-file sample extrapolated to 40 minutes, still 1.6x, because
  `_redundant_combination` prunes more on a typical song than on those six.
  **Extrapolating a per-song cost from a handful of files over-estimates it**
  -- the sample is not the corpus, and this is the second time a cost figure
  here has been wrong in the direction that refuses work.
  **`--shard I/N` splits it across processes** and `--merge` recombines them —
  each song's walk is independent of every other's, and `fidelity.py` has had
  a private scratch directory per run since v0.5.66 precisely so concurrent
  runs cannot read each other's intermediates. Six shards take the
  seven-toggle search from 80 minutes to about 15. This paragraph used to say
  "there is no reason to run them in parallel", which was true of two whole
  searches contending and wrong about shards; the equivalence is checked
  rather than assumed (three structural shards merged reproduce the unsharded
  run's `songs` dict exactly).
* **`[user]`** — needs a human. Every listening verdict, and any decision about
  what a tune should sound like. Stage the material with `listen.py` so the ask
  is a link rather than a task.

A **workflow** (multi-agent fan-out) is worth proposing only for *independent
investigations that return findings rather than patches* — "classify these 18
census misses by cause, one agent per effect byte", "read the `$80` routine in
each of these four players". It is the wrong tool for anything that ends in a
measurement of the whole corpus, because those serialise on the same binaries
and the same generated files. And it is never started without the user asking.

The point of the tag is that the user can hand a `[subagent]` item to a fork
and keep the session for the `[main]` ones. An untagged list makes everything
look like it needs this session.

`/whattask` lists `docs/QUEUE.md` as a source beside `todo.md` — its tiers are
already tagged `[user]`/`[main]`/`[subagent]` per the same scheme, so reading
it before drafting a task list is cheaper than re-deriving the same causes
from `FIDELITY.md` by eye.

A new `convert()` option is inert until it is in **three** places: the
signature, `presets.py`'s `FIXED`, and `_preset_opts`. `_preset_opts` now
derives its keys from `inspect.signature(convert)` and
`tests/test_preset_passthrough.py` fails if any option escapes, with
`presets.EXCLUDED_FROM_ALWAYS` naming deliberate omissions. Do not hand-edit
that list back into existence.

- **A staleness skip keyed on the version fires on every commit, because the
  version changes on every commit.** That guard skipped unless
  `presets.json`'s `generator` stamp contained the running `__version__`. The
  skip is *right* — the artefact is regenerated after a conversion-changing
  commit, not during one, so between the two it legitimately lacks the option
  it should carry, and asserting against it would fail for the one reason the
  test is not about. But `bump_version.py` rewrites `__init__.py` and
  `CHANGELOG.md` and **never touches `presets.json`**, so the stamp fell
  behind on the next commit whatever that commit did. The guard was therefore
  live only in the commit that regenerated the artefact — and not even then,
  because `bump_version.py` runs *after* `presets.py`, so that commit ships a
  stamp one version behind. That is the likeliest reading of this file's own
  note that the guard once stayed off for ten versions, and at v0.5.337 it was
  watched happening again inside a single commit.
  The version was only ever a **proxy** for "could the option set have changed
  since this file was written". Ask that directly: `_always()` now skips only
  when an option is genuinely unaccounted for in the artefact **and** the
  stamp predates the running version. Every current option accounted for → the
  test runs whatever version stamped the file; an option missing while the
  versions match → it fails, which is the defect it exists to catch. All three
  branches are exercised in `tests/test_preset_passthrough.py`.
  The general rule: **a skip condition must be keyed on the thing that would
  make the assertion lie, never on a proxy that moves more often.** A guard
  that goes dark on a schedule nobody chose is worse than no guard, because
  the suite still reports green.

**HISTORY, AND THE HEADING WAS LEFT IN THE PRESENT TENSE FOR FOUR VERSIONS
AFTER IT STOPPED BEING TRUE. `presets.py --fidelity` searched at `-t 60` from
v0.5.235; SINCE v0.5.459 IT SEARCHES AT `-t 180`**, the window every generated
artefact now uses. The paragraph below is the record of the 10 -> 60 move and
every figure in it is a 60-second figure; it is kept because the lesson it
draws is the one that then had to be drawn a second time at 180. This heading
is its own example: it asserted a live default, the default moved, and nothing
re-derived it -- the decay the grading rule two sections up exists to catch.
v0.5.195 moved the *report*
to 60 s because a fifth of the corpus contributed nothing to some columns at
10 s; the search kept its own default for forty versions. Sanxion's 10 s window
holds one comparable instrument and zero noise frames against eight and 1669 at
60 s — two of `fidelity_better`'s terms are noise terms and a third is `onset`,
so the criterion was not disagreeing, it was blind, and five files lost a
`two_stage` that a 60 s A/B scores at onset 40-83% -> 100% with melody unmoved.
A corpus search at 60 s is **8 minutes AT FIVE TOGGLES** — timed twice at
v0.5.300, 8m11s and ~8m, both over 83 songs with zero failures. **That is a
FIVE-toggle figure and it has been quoted where seven were meant**; at seven it
is **25m21s over 89 songs** (v0.5.455, stopwatch). The figures this paragraph carried
for forty versions ("about four hours rather than forty minutes") were never
timed and were wrong by a factor of about thirty; the 10 s cost has still not
been measured, so no ratio is claimed here. **A cost written down but never
timed is a planning input, and this one refused a feature** — see
`presets.py`'s sixth-toggle note. When a window is found to be too short, the
finding is about the window: grep for every other place the same one is
chosen — and when a cost is quoted as a reason, time it before it decides
anything.

**Forcing one option on top of a preset measures the pair.** Star Paws with
`--wave-program` forced over its shipped settings loses 39 points of melody and
looks like a broken emitter; the actual cause is `--no-test-restart`, which that
preset carried and which owns frame 0, so the program's first opcode lands *in*
frame 0 at `-S2` and renames every attack. Left to vary all five toggles, the
search drops `no_test_restart`, keeps `wave_program`, and the song gains (onset
56% -> 78%, noise 944 -> 1614 of 2372) with melody unmoved. When a forced option
produces a *collapse* rather than a shortfall, suspect the combination before
the mechanism.

**A search that fails is not a search that says no.** One combination of
W_A_R's overflowed Goattracker's 255-entry wavetable, the exception escaped
`play()`, and `presets.py` abandoned the whole 31-combination walk for that
song and fell back to the *structural* defaults -- silently dropping the
`two_stage` an earlier search had measured. Two rules come out of it: a
candidate that will not convert is one unplayable candidate (`play` returns
None for it, exactly as it already did for a `.sng` gt2reloc refuses), and a
song whose search genuinely fails keeps what the previous run recorded rather
than reverting to a default that then looks like a decision. Read the search's
stderr for `will not convert` and `search failed` before adopting its output --
`presets.json` is a record of measurements, and a missing entry and a measured
"no" are indistinguishable in the file.

**A guarantee written in the caller is a comment.** `_wavetable_layout`
reserves `WAVE_ENTRIES_PER_INSTR` = 5 per later record and calls it "nobody
starves" -- but handed a budget of 5, **197 records across 40 corpus files
emitted 6, 7 or 8**: `_drum_entries` checked the budget for its *sweep* and not
its base, and the tick block checked nothing. Above `-S1` the frame-0 lead is
two entries and the tick's delay a third, so the five-entry assumption stopped
being true when multispeed timing arrived and nothing said so. Fixed in
v0.5.239, byte-identical on all 83 files, with the order of surrender chosen
rather than incidental: the tick block keeps the five-entry shape, and
`_drum_entries` gives up its multiplier padding before its tick. If an
invariant spans two functions, test it across both -- `tests/
test_instrument_bound.py` now does.

And an option can be inert in the other direction: **`fidelity_better` is not a
total order**, so the 31-combination `--fidelity` walk is a greedy path rather
than a maximum. Two consequences, and they needed separate fixes. It can stop
on a combination carrying a flag that changes nothing — `presets.prune_inert`
re-converts once per selected flag and drops any whose removal leaves the bytes
identical, because a preset entry is a record of a measured decision and a flag
that changes nothing was not one. And **the path can run downhill**: IK+
accepted `--wave-program` (noise 140 -> 1170 of 1517, onset 0.45 -> 0.75) and
then replaced it with a candidate worse on both, which won on a fourth term.
`fidelity_better` now also requires the candidate to be no worse than the
reference on `onset`, and never to lose the noise outright. **Two vetoes, not
five**: written to cover every comparable term it rejected the candidate it was
built to protect, because the oscillation ratio and the noise *pitch* are
estimated over the frames the setting itself creates (IK+: 140 noise frames
without `--wave-program`, 1170 with) -- the veto form of "read a register
agreement next to both sides' note counts". That version lost seven measured
settings corpus-wide and gained one; it was caught by diffing the search result
against the shipped presets before adopting it, which is the check to run on
every search. Do not read the greedy path itself as a defect to fix with a
single scalar score — five incommensurable dimensions collapsed into one number
would be the worse lie. **"Any one improving" is a sound acceptance rule and an
unsound replacement rule**, and that distinction generalises past this repo.

## VB6 original — build / run (reference only, not actively developed)

Requires Visual Basic 6.0 (IDE or `VB6.EXE` command-line compiler) on Windows, plus the
`COMDLG32.OCX` common-dialog control referenced by the project.

- Open in IDE: open `VB6 Sourcecode/h2g.vbp` in the VB6 IDE, then Run (F5).
- Command-line compile: `VB6.EXE /make "VB6 Sourcecode\h2g.vbp"` (requires VB6 installed
  and `COMDLG32.OCX` registered via `regsvr32`).
- No automated test suite. Manual verification = load a known-Hubbard `.sid` file (e.g.
  `Commando.sid`, or the samples in `arkiv/`), confirm the status log detects a player
  and produces a `.sng`, then load that `.sng` in Goattracker to check playback.

## Architecture (all in `h2g.frm`)

Everything lives in one `Form1` code-behind file, organized as a top-to-bottom pipeline
triggered by `loadfile()` (from `Command1_Click`, drag-and-drop, or Browse):

1. **`loadfile()`** — the core driver.
   - Parses the PSID/RSID header (name/author/release strings, load address, subtune
     count) from fixed offsets (`&H17`, `&H37`, `&H57`, `&H7D`, `&H10`) per the PSID spec.
   - Loads the whole file into the `SIDfile()` byte array (max 64KB, C64 address space).
   - Calls `SSearchfile()` repeatedly with wildcard opcode-pattern strings (`??` = any
     byte) to locate, in order: the instrument table, the track/subsong table, an
     optional track-selector, the pattern table, and finally the specific Hubbard
     player-engine variant (`SIDRHreadTrackVersion`, 0–7) — each `If i <= -1 Then i =
     SSearchfile(...)` chain tries one known game's byte signature at a time (patterns
     are commented with the game they came from: IK+, Warhawk, Mega Apocalypse,
     Ricochet, Last V8, Delta, Battle of Britain, Samantha Fox, SaboteurII, ACE2,
     Chimera, Rasputin, Human Race, Hollywood or Bust, Harvey Smith Show Jumper, Auf
     Wiedersehen Monty, Delta Mix-E-Load loader). Every player variant needs its own hard-coded byte pattern
     here — adding support for a new game means adding a new signature + offset (`so`)
     to one of these chains.
   - If instrument/track/pattern locations were all found, calls the conversion
     pipeline: `GoatClear` → `GoatConvertTracks` → `GoatConvertPattern` → `GoatSave`.
2. **`GoatConvertTracks()`** — rewrites Hubbard's track data (which references
   pattern numbers with format/version-specific end/repeat markers, `$FE`/`$FF`,
   depending on `SIDRHreadTrackVersion`) into `GoatTracks()`.
3. **`GoatConvertPattern()`** — rewrites Hubbard's note/pattern data into
   `GoatPattern()` / `GoatPLength()`, including waveform/pulse table extraction
   (`GoatTableWave`, `GoatTablePulse`) and ADSR remapping for instruments.
4. **`GoatSave()`** — serializes `Goatfile()` header bytes + tracks + instruments +
   patterns into the on-disk Goattracker `.sng` binary structure via a file dialog
   (`FS`, the `MSComDlg.CommonDialog` control) and raw `Put #fsff` byte writes.

Helpers: `SSearchfile` (wildcard byte-pattern search over `SIDfile()`), `HexToDec`/
`FormHex` (hex string helpers used both for pattern parsing and instrument naming),
`FileExist`/`TrimPath` (filesystem helpers for the save dialog).

### Key constraint to know before editing

Because detection is entirely pattern-matching against known games' compiled player
code, **the tool only works on SID files whose player binary happens to match one of
the hard-coded signatures** — it explicitly cannot handle arbitrary/unknown Hubbard
player revisions, and README/UI text says so ("some RH tunes are not convertable to
Goattracker at all"). When modifying detection logic, preserve the existing
`If i <= -1 Then i = SSearchfile(...)` fallback chains — each entry is a distinct game
fingerprint and removing/reordering one can silently break detection for that game.

## A grep returning 0 is evidence about the counter, not about the file

Three finding-shaped non-findings this session, all from a counter that could
not see its own container:

- **`python/survey.py:669-670`**: the phrase "a positive, player-derived
  reason" is real prose in `SUBTUNE_CENSUS_DOC`, but it wraps across the line
  break between 669 (`... which is a positive,`) and 670 (`player-derived
  reason ...`). A single-line grep for the whole phrase returns 0 hits even
  though the sentence is right there.
- **`python/fidelity.py:2780-2781`**: same shape — the phrase `not visible`
  (inside a bolded sentence) wraps between the word "not" ending line 2780 and
  "visible" opening line 2781, so a single-line search for the phrase misses
  it despite the sentence being intact prose.
- **`docs/H2G-CONVERSION-METHOD.md:4511`**: a `rshift` formula line inside a
  fenced code block uses Python's exponentiation operator (two consecutive
  asterisks) on `unit_shift`. A naive scan counting asterisk-pairs to check
  Markdown bold-marker parity calls that lone operator a defect — it is an
  odd-total false positive from a counter that does not know it is inside a
  code fence.
- **`docs/H2G-CONVERSION-METHOD.md`'s "NAMING ARTEFACTS" correction** (~line
  7471): a reader called `dict.get("wave_agreement")` and `dict.get("onset")`
  against `build/fidelity.json` rows. The real columns are `wave` and
  `onset_agreement`/`onset_frame_agreement` — the misnamed keys returned
  `None` for every row, and the reader recorded that `None` as a measured
  disagreement between two runs, not as its own typo.

The rule: before treating a count (or a `None`) as a defect, subtract what the
counter cannot see — a line-oriented tool cannot see across a line break, and
a `.get()` on a wrong key cannot see the value that is actually there.

**A fifth instance is structural, not a counting accident:
a grep for a retracted sentence hits the retraction itself.** This repo's own rule (see
"Grading measured figures" above) requires a wrong mechanism to be RETRACTED
where a grep for its own words lands — the retraction has to quote the wrong
wording, on pain of being unfindable by the person searching for it. Two live
examples: `docs/H2G-CONVERSION-METHOD.md:7470` retracts a naming-artefact
misreading in a paragraph that begins *"THE TWO 180-SECOND READINGS OF THIS
FILE DO NOT DISAGREE..."* and goes on to quote the very sentence it retracts;
`docs/LESSONS.md:1329-1333` strikes through the "read the least-squares fit,
not its median" prescription and immediately follows it with **"THAT
PRESCRIPTION IS RETRACTED AT v0.5.476"**, again quoting the retracted words in
full. A bare `grep -c` for either wrong phrase, or a check that merely asserts
"the bad wording is gone", returns a *hit* on both — the retraction that fixes
the record is indistinguishable, to a plain count, from the mistake it fixes.
This is not accidental and not fixable by wording the retraction more
carefully: the retraction is REQUIRED to quote what it retracts, so any check
for "is the bad wording gone" will always collide with it. **The check must be
anchored** — a specific line number or line range known to hold the *original*
claim, or a check confined to text outside blockquotes/strikethrough markup —
never a bare "count is zero" or "count is nonzero" over the whole file.

## An id prefix is a naming convention, not a type

Measured against `.claude/tasks/whattask.json` on 2026-09-07: a check keyed on
the regex `^ab-\d+` over every task id in the plan's `closed` list matches 6
tasks and, finding no `Files` block on any of them, reports 6 of 6 AB grants
failing. The honest count, read from the same 6 tasks, is 3 of 3 — because
three of the six ids merely *begin* `ab-N` and belong to a different family
entirely: plan-hygiene meta-tasks about those grants (`ab-5-step-5-prescribes-
hashing-convert-ats-return-value-which-is-a-packed-sid-not-the-sng`, `ab-8s-
run-record-swaps-tiers-3-and-5-and-the-plan-verify-inherited-the-error`,
`ab-9-carries-a-gate-in-its-plan-document-that-the-generated-depends-on-
dropped`), never intended to carry a `Files` block, filed under a slug that
happens to start the same way as the grant it is about. The other three
(`ab-5-approvals-inheritance`, `ab-6-abpage-three-approval-states`,
`ab-8-fidelity-queue`) are the actual AB grants, and all three are genuinely
missing their `Files` block — 3 of 3, not 0 of 3 and not 6 of 6.

The discriminator that works is `title.startswith("AB task")`: every real
grant's title is machine-generated as "AB task N: …", while every meta-task's
title is hand-written prose describing the defect it found. The id prefix
cannot make this distinction because it was never designed to — it is a slug
namespace, assigned to keep related work adjacent for a human skimming the
plan, not a field that partitions tasks by kind. The active (non-closed)
`tasks` list carries two more ids in the same `ab-N`-prefixed slug family
(`ab-5s-verify-is-written-as-an-instruction-to-create-files-that-now-exist`,
`ab-5s-dependency-on-the-step-5-correction-is-prose-not-a-depends-on-edge`),
both meta-tasks, confirming the prefix keeps being reused for commentary-on-N
rather than only for N itself.

**Grade this as historical, not live**: the plan has been regenerated several
times since; a re-run of the same query against a later `whattask.json` may
find a different population (more, fewer, or zero `ab-N`-prefixed ids), and
whoever cites this figure next should re-run the count above rather than
restate it. See CLAUDE.md's "identifier prefix is a naming convention, not a
type" bullet for the rule, and the "grep returning 0" section above for the
sibling failures in the same family (a container-blind counter that still
returns a number).

## Documenting a naming collision creates one

**HISTORICAL, measured at 665939c (working tree, uncommitted), 2026-09-08:** a
task documented that `fidelity.py`'s `sound_note_runs` / `sound_runs` /
`sound_run_agreement` / `sound_run_delta` / `sound_run_instruments` /
`sound_run_matched` family (a register-based note-length reduction feeding the
`hold` column) is unrelated to `sound.py`'s rendered-audio family
(`sound_frames`, `sound_lag_ms`, `sound_cache`, `sound_failed`, `aud`, `loud`),
by writing a NAMING NOTE into *both* files naming both families
(`python/fidelity.py`, above `sound_note_runs`; `python/sound.py:8-14`).
`git show 665939c:python/sound.py | grep -c sound_run` reads **0**; the same
grep against the working tree reads **5** — all five inside the note the task
itself added, none inside a naming collision it did not know about. The
agent's own measurement ("zero occurrences of `sound_run` in `sound.py`")
became false as it finished writing the note that stated it.

The count is not even stable across counting methods, which is worth
recording beside the rule rather than only in it: a plain substring grep
(`sound_run`) reads 5 in the working-tree file (`sound_runs` counts once,
each of `sound_run_agreement` / `sound_run_delta` / `sound_run_instruments` /
`sound_run_matched` counts once more); a word-boundary regex (`\bsound_run\b`)
reads **0**, because every real occurrence is either followed by a
letter (`sound_run` + `s`) or by an underscore before more letters
(`sound_run` + `_agreement` etc.) — word boundaries in most regex engines
treat `_` as a word character, so none of the six real identifiers is the
bare token `sound_run`. A check written to confirm "the note didn't create a
collision" and keyed on either count would report a different verdict
depending only on which regex it used, on the same file, unchanged. See
CLAUDE.md's "Documenting a naming collision creates one" bullet for the rule.

## The player sources are not in the repo

**HISTORICAL, measured at 5a2fa2d (v0.5.479) and again this session at
01389ae (v0.5.487).** CLAUDE.md's "Reading the players" section tells every
reader to open `player.s`, `greloc.c` and `gplay.c`, and none of the three is
in the repository: `git ls-files | grep -E 'player\.s|greloc\.c|gplay\.c'`
reads 0, and `python/tools/` holds only `siddump-rt`. At 5a2fa2d two agents
instructed by the rule could not comply -- one spent over 120 s on a
filesystem-wide search before abandoning it (recorded by
`the-filter-emitter-holds-the-circuit-in-where-the-player-toggles-it`). At
01389ae two more agents found them on their own at
`C:/Users/mit/Downloads/GoatTracker_2.77/src/` and read `gplay.c:354`,
`player.s:833-892`, `gplay.c:62/223/375`, `player.s:619-621` and
`player.s:1252` from there (`pulse-table-allocate-by-usage-not-record-order`,
`samantha-fox-voice1-missing-mid-note-instrument-switch-0f9f`). The rule now
names that path. The sources are not vendored: they are GPL GoatTracker 2.77
files the converter does not import, and a path beside the rule costs nothing
to keep current while a vendored copy would need its own version pin against
the `gt2reloc.exe` the harness actually runs.

## A presence guard must assert against the slice, not the file

**HISTORICAL, measured at 5a2fa2d (v0.5.479) by a worktree agent; recorded here
at v0.5.486 (working tree, uncommitted).** Counting every guarded fragment
against its whole file before touching the guards found three figures whose
presence check would pass after the line it guards was deleted, because a
second copy of the same words sat elsewhere in the same file:

- `'49 of the 89 preset songs'` occurred **twice** in `docs/LESSONS.md` — the
  listening bullet (v0.5.454) and the per-frame-rate bullet — and
  `test_the_multiplier_population_is_what_presets_says` asserted it against
  the whole file. Deleting either copy left the guard green. Reduced to one
  copy at v0.5.486 (the listening bullet now cites the per-frame-rate one), so
  a grep for the phrase now reads 1; before that it read 2 and the guard could
  not tell which it had found.
- Kings of the Beach ingame `wave` 84.8% / `gate` 85.2% occurs **twice** in
  `docs/LESSONS.md` still (the `STALE` v0.5.454 entry and the 180 s re-take
  that quotes it to retract it), and `test_kings_of_the_beach_ingame_reads_what_
  the_artefact_says` asserts the artefact's figure against the whole file.
  This one is the structural case CLAUDE.md's grep-returning-0 rule names: the
  retraction is *required* to quote the wording it retracts, so a whole-file
  guard for the figure will always find the retraction too.
- `'no-calibration'` / `'approved-build-absent'` each occur **twice**
  in `python/approvals.py`'s module docstring (the cause table and the
  sentence that retracts the calibration-only wording), and `test_the_module_docstring_states_all_three_causes`
  asserts each name `in doc` — any one occurrence satisfies it.

The fix the agent wrote — `_says(region, ...)` with `_item_from(text, anchor)`
(anchor sentence to the end of its markdown list item) and `_section(text,
heading)`, and test_approvals slicing the docstring to its `THREE DISJOINT
CAUSES` paragraph — was verified in its worktree (32 passed, 5 skipped) and
did not reach master until v0.5.488: at v0.5.486 `grep -n _item_from
python/tests/test_claude_md_figures.py` read 0. LANDED at v0.5.488 by
`land-the-region-slicing-presence-guard-that-was-lost-in-a-worktree`:
`tests/test_claude_md_figures.py` has `_item_from` and `_section`, every
figure caller slices before `_says`, and
`test_every_lessons_figure_guard_asserts_on_a_slice` reads the module's own
source and refuses a new whole-file `_says(text, ...)`; `tests/test_approvals.py`
slices the docstring to its `THREE DISJOINT CAUSES` paragraph plus the cause
table and requires each cause to open a row there. Measured on a scratch copy:
blanking the rate bullet's `49 of the 89 preset songs` while the copy in this
section survives — old guard passed, new guard failed; deleting approvals.py's
table key `"no-calibration"` while the retraction sentence survives — old
guard passed, new guard failed. The Kings of the Beach instance is no longer
discriminating on its own (since v0.5.481 the guarded figure is `wave` 94.4%
and the STALE copy says 84.8%, so the whole-file guard already failed that
deletion); the slice from the re-take item's opening sentence (its `RE-GRADED AT`
v0.5.481 anchor -- not quoted here, because quoting it would make the anchor
ambiguous, which is this rule one level up) to the end of its
item is what keeps it discriminating the next time a re-take quotes the figure
it retracts. `grep -c _item_from python/tests/test_claude_md_figures.py`
reads 24; grep for it before believing this paragraph, as before.

## A misspelled preset key downgrades the hardest files and still returns a count

**REFUTED, and the refutation is recorded here because the claim was a task.**
The task `three-files-abort-under-preset-opts-that-claude-md-records-as-converting`
rested on a probe at `4b5d7f0` which, converting the corpus through
`fidelity._preset_opts`, reported **86 of 95 converted** with **Delta,
Dragons_Lair_Part_II and W_A_R raising `ConversionAbort` in BOTH arms** — the
same three files this document elsewhere records as converting under their
presets and failing only on defaults.

**Re-measured live at `5a2fa2d` (v0.5.479), all three convert**, and each
reproduces `build/fidelity.json`'s own recorded `output_sha` exactly, which is
what establishes that the call was the harness's rather than a probe's
re-derivation:

| file | `max_rows` | preset rescue | bytes | `output_sha` (SHA-1[:12]) |
|---|---|---|---|---|
| `Delta.sid` | 94 | `prune`, `dedup` | 47391 | `be38f7421f3b` |
| `Dragons_Lair_Part_II.sid` | 94 | `prune`, `dedup` | 23169 | `17bff1cbc684` |
| `W_A_R.sid` | 128 | `prune`, `dedup`, `pitch_seq` | 58481 | `b0b85d8b98c3` |

**THE CAUSE IS THE KEY, NOT THE CONVERTER.** `presets.json` keys `songs` with
the `.sid` extension, and `_preset_opts` on any other spelling returns the
`always` block alone. Measured on `W_A_R` at the same HEAD:

| key passed | `max_rows` | `prune` | `dedup` | `pitch_seq` |
|---|---|---|---|---|
| `'W_A_R.sid'` | 128 | True | True | True |
| the absolute path to the same file | 94 | False | False | False |
| `'W_A_R'` (bare stem) | 94 | False | False | False |

Rows two and three are precisely the default options, and precisely the option
set on which these three files fail with `TOO MANY NEW PATTERN CREATED`. So the
probe measured **its own key** and reported a fact about the converter: every
per-song option is a rescue, so a lookup miss hands the *hardest* files the
*easiest* options, and the run still produces a plausible number rather than an
error. The same family as this file's grep-returning-0 and id-prefix sections —
a check that cannot tell its subject from its container.

**THE MECHANISM WAS ALREADY FIXED BEFORE THIS TASK RAN, and by accident.**
`_preset_opts` has warned on an absent-key-with-populated-`songs` since
`e2fd3f8`, and that warning's own comment cites this figure by name. What was
outstanding was never the code — it was that a wrong number had been written
down and not withdrawn. It warns rather than raises deliberately: `listen.py`'s
`--diff` path calls it on a name it already knows is absent, to fall back to
default options for a not-yet-measured corpus file.

**What does NOT change:** the 89-under-presets / 86-on-defaults split recorded
earlier in this file is correct and is a different quantity. That gap is between
two OPTION SETS on the same three files; this one was between a real option set
and a lookup that missed.

## The pulse-phase table overflows on four VBI carriers, and what the degrade keeps

**RE-GRADED AT v0.5.495 (2026-10-02, `one-records-phase-set-costs-130-rows-and-could-share-its-ramps`):
"four" no longer holds, and the four no longer degrade.** On the tree at
1dde44a plus the drain, a corpus byte-hash under forced `pulse_phase` names
**eight** overflowing files, not four: the four below plus Battle_of_Britain,
Crazy_Comets, Gremlins and Human_Race, each named by its own log line (Crazy_Comets
`PULSE PHASE NEEDS 178 TABLE ROWS FOR INSTRUMENT 17`, Human_Race `139 ...
INSTRUMENT 20`). And the shared-ramp layout (a ramp segment one tick short of
each phase's set row, so every phase on the speed lattice enters one shared leg;
`gplay.c:874-879`) cuts the row cost of the four records named here -- Last_V8
instrument 7 130 -> 87, instrument 9 64 -> 43, Master_of_Magic 14 112 -> 76,
Phantoms 17 70 -> 47 -- so all four sweep instead of falling to a static width,
with every planned phase kept. Shipped presets move 0 files (none carries
`pulse_phase`). Merging phases within one speed step merges nothing: on all four
records same-direction phases sit exactly 4 speed steps apart. The table below
is HISTORY, the v0.5.488 state the re-grade replaces. The off-lattice remainder
(Gremlins 10 and 20, Human_Race 20 and 21) was measured at d52a1bf by
`off-lattice-phase-records`: one block over the union of phase sets per (speed,
lo, hi, wrap) fits all five Gremlins records (196 rows against 227 of room) and
leaves only Human_Race 21 degraded; not built.
**BUILT on be0aeb1 (v0.5.510) by `pulse-phase-union-blocks` (2026-10-05), and
"fits all five" did NOT survive the tree it was built on.** Both Gremlins unions
together ((3, 7) and (6, 20)) keep 10 and 20 swept but leave the table 255/255 with
record 22 -- 1344 note rows, the file's most played -- on pointer 0, because a union
lays a later member's rows at the group's FIRST member, ahead of the records in
between. So a union is adopted group by group only where it improves (silent,
dropped, rows): Gremlins takes (6, 20) alone, 20 swept and 10 degraded (was 10 and 20),
252 rows, none silent; Human_Race keeps 23 (20 still degrades); Master_of_Magic /
Phantoms / Battle_of_Britain ship 172 -> 103, 200 -> 59, 225 -> 147 rows. A union is
also restricted to records of one `_union_kind`: on 5_Title_Tunes' first table
records 3 and 6 share a sweep, and a union across kinds ships (under
`prefer_short`) and plays 22 of 56 entries off the per-phase widths within 3200
calls. Every index entry and tracked start of the shared layout plays the unlimited
per-phase layout's widths for 3200 calls on all 11 files with a sweep group
(`tests/test_pulse_phase_union.py`; probes `C:/t/pulse-phase-union-blocks/r2/`).
**Freeing the dropped records' rows was REFUTED at 8586101 (v0.5.511, 2026-10-05).**
The follow-up guessed that the blocks laid for the 11 records `drop_unnamed_instruments`
removes ($0E, $17-$20) would free the rows Gremlins 10 lacks. They cost the shared pass
no rows: each is a standalone `XX 00 / FF 00` pair that `reuse` already points at a named
record's copy. A pass skipping them was built and measured (254 / 255 / 252 / 255 rows
for no union / (3, 7) / (6, 20) / both, with or without the skip). Both unions need 258
rows, 3 past `GT_MAX_TABLELEN`, and every record still holding rows sounds notes. Only
laying record 9's sweep (179 notes) or 15's (156) as its static width closes the gap
(255 / 253 rows, 10 swept, 22 kept), and that trade is a listening question. On the
forced corpus the skip moved only Last_V8 and its C128 version, and there it was a
loss: the 12 pointer-0 records it seemed to rescue sound 0 notes, and the layout it
preferred silenced 16 (4 notes) and 17 (64). Not shipped; the measurement sits above
`_lay_pulse_phase_pass` and `tests/test_pulse_phase_shortfall.py` pins it.
**Re-measured once the statics reserve merged in the same cycle (8586101 + cycle,
2026-10-05).** "The 12 pointer-0 records it seemed to rescue" describes the layout
WITHOUT the reserve, which still has exactly those (22-33, 254 / 255 rows, 14 degraded);
it is no longer what ships. The shipped Last_V8 table has no pointer-0 record (223 rows,
224 on the C128 version; 2, 7 and 8 swept, 9 alone degraded), so the skip as built, still
(2, 2) silent/degraded with 16 and 17 on pointer 0, would not be adopted at all, and laid
under the reserve it keeps the same three records swept and saves only 12 rows (211 /
212). Gremlins' figures above are unchanged: its chosen layout puts nothing on pointer 0,
so the reserve never runs for it.

**Measured at v0.5.488 (04fdcb5), on a `git archive HEAD` tree with
`siddump.exe` copied in, each file converted under its own `presets.json`
options plus `pulse_phase` forced** (`C:/t/pulse-phase-overflow/measure.py`;
the four are shipped with `pulse_phase` OFF, so nothing here reaches the
shipped `.sng`). Since 922c782 `goatwriter.build_pulse_phase_table` no longer
declines a file whose phase set will not fit `GT_MAX_TABLELEN` (255): the
overflowing record falls to a static width (`dropped`), then to pointer 0
(`silent`), and `convert.py` ships the partial table. The row counts a
reader would otherwise have to re-derive, and what each degrade costs:

| file | asked for | verdict | note rows on that instrument (pattern data, not orderlist-weighted) | PTBL rows forced / shipped |
|---|---|---|---|---|
| `Last_V8.sid` | instrument 7 (`08:02-41-04`) **130** rows; instrument 9 (`0A:00-81-00`) **64** rows | both static; 5 dropped, 3 silent in the log | 16 and 34 of 1225 note rows | 255 / 104 |
| `Last_V8_C128_version.sid` | the same two, 130 and 64 | the same 5 / 3 | 16 and 34 | 255 / 100 |
| `Master_of_Magic.sid` | instrument 14 (`0F:00-41-00`) **112** rows | static; 1 dropped | 16 of 743 | 160 / 44 |
| `Phantoms_of_the_Asteroid.sid` | instrument 17 (`12:02-81-02`) **70** rows | static; 1 dropped | 63 of 1113 | 250 / 64 |

**Read the Last_V8 log line beside the table, because 5 / 3 overstates the
loss.** The two phase-tracked records (7 and 9) are the only ones the
`PULSE PHASE NEEDS n TABLE ROWS` line names; the other three `dropped`, and
all three `silent`, are records 31, 32 and 33 -- reached AFTER the table was
full, degraded through the ordinary `_pulse_layout` fallback, and they play
**0 notes** in the file. So on both Last_V8 files exactly two audible
instruments play static under `--pulse-phase` (50 note rows between them),
and the pointer-0 records are inaudible. Master_of_Magic's 160 forced rows
show the overflow is not a whole-table shortage: instrument 14 alone asks
for 112 of the 255, the same shape as instrument 7's 130 on
Last_V8 -- one record's phase SET is the cost, not the corpus's table.

**What the forced table still delivers on each file:** `CMD_SETPULSEPTR` on
546 note rows over 31 distinct pointers (Last_V8, both), 187 rows over 40
(Master_of_Magic), 468 rows over 64 (Phantoms) -- so the degrade keeps the
option live on every other sweeping record; before 922c782 all four files
lost the whole expansion to the one record that did not fit. The row counts
above are the second arm of the task
`four-vbi-carriers-need-70-to-130-pulse-phase-table-rows-for-one-instrument-and-overflow`;
its first arm ("the table fits") is moot now nothing is declined. Instrument
numbers are Goattracker's (1-based, `songview.Song.instruments[i].number`),
and the name in parentheses is the record label `songview` prints.

## Retraction: "Commando as 1 of 24" counted the phantom walk, not the tune

The v0.5.480 commit message (`babf9e6`: "... and Commando as 1 of 24") and the
census comment above the clamp line in `patterns._build_raw_pattern` as it
stood from 5a2fa2d to v0.5.488 both rested on a census that read **698 clamp
events over 34 files, 24 of them past their own table**. **RETRACTED.** The
census re-taken at 24b9f1d (`C:/t/trace-what-lies-past-the-tab/census_retake.json`,
one row per file with `n` = events in the emitted phase and `n_other_phase` =
events in `phantom_patterns`' full-table walk) shows the 698 was
**207 emitted + 491 phantom**: `phantom_patterns` walks EVERY pattern-table
entry whether or not an orderlist names it, so the first census double-counted
each emitted pattern and counted entries no tune plays. Re-derived from the
JSON at v0.5.488, this session, rather than re-quoted: 26 files clamp in an
emitted pattern (207 events); **16** of them clamp a byte past their own table
in an entry an orderlist reaches (102 events: Commando 25, Proteus / Warhawk /
Thing_on_a_Spring 12 each, Gerry_the_Germ 11, Geoff_Capes 6, Sanxion 6, W_A_R 5,
Gremlins 4, Crazy_Comets 2, Mega_Apocalypse 2, and one each on Devils_Galop,
both Last_V8s, Monty_on_the_Run and Phantoms). The first take's worst five --
Ricochet 71, BMX_Kidz 49, Skate_or_Die_intro 33, Arcade_Classics 31,
Kings_of_the_Beach_ingame 10 -- are all in unreferenced entries. So the
Commando fixture decision is bounded by **1 of 16** reached files, not 1 of 24,
and the comment in `patterns.py` now says so (grep it for `census_retake`). A
commit message cannot be edited, which is why this paragraph exists where a
grep for its words lands.

## Retraction: Sanxion's `$60` past-table rest is not silent, and not voice 2

`patterns.past_table_rests`' docstring, from its introduction through v0.5.491,
claimed Sanxion's `$60` event -- landing on `$B50D`/`$B50E`, two of the three
zero bytes between the frequency table and its next data -- "sounds as
silence," and that "siddump shows `0000 C-0` on voice 2 at every one of them."
**RETRACTED**, found wrong at v0.5.491 (e362bd6). Measured: instrument 01's
frame 1 is a noise burst at `41B8/81`, and it lands on siddump's **third**
voice (channel 3), not voice 2 -- 41 hits in 100 s, audible. The frequency
cell is genuinely `$0000`, so the oscillator does not advance, but a noise
waveform's pulse frames are not DC silence the way a triangle/sawtooth cell's
would be; "sounds as silence" described the wrong waveform's behaviour at
that frequency. The docstring in `python/h2g/patterns.py` now says so in
place (grep it for `RETRACTED`); no behaviour changed, since the function's
byte-level rule (`$00 $00` in the file, uncited by any operand) is unaffected
by which channel or waveform the cell happens to sound on.

## Retraction: Sanxion's post-gate-off frequency write is vibrato, not an early note fetch

An orchestrator note on `sanxion-instr-0e-freq-write-after-gate-off` (partial
record at 59fbe1b, in `.claude/tasks/runs.jsonl`, which is gitignored and so not
durable) read the write one frame after gate-off on voice 3 (ours frame 4140,
`41B8` after `3E08`) as
"the packed player's EARLY NOTE FETCH under the 2-call hard-restart hold", i.e. `mt_getnewnote` fetching the next row's pitch
`gatetimer` calls early. **RETRACTED.** Measured at 57c086e (convert sha1
`c15cf6f387f4`, siddump `-a0 -t100`, multiplier 1): the value is the OLD note
plus one semitone (A#5 -> B-5 at 4140, F-5 -> F#5 at 4044, C-6 -> C#6 at 4280),
not the next row's pitch (at 4044 the next gate-on is F-5, not F#5), and
`mt_getnewnote` writes no frequency. The cause is instrument 0E's vibrato
(`vib_ptr` 28, `vib_delay` 2, packed as 1): the wave program (note / C#6 / note
/ stop) owns frames N..N+2, the delay reaches 0 at N+3, and `mt_effect_4` steps
the old note up a semitone at N+4. `convert(vibrato=False)` removes the write:
24 of 24 instr-0E notes write at gate-off+1 in ours, 0 of 24 with vibrato off
and 0 of 24 in the original. Voice 1's apparent match (F#4 at 4140) was a
coincidence of a chromatic ascent. Audible for about 20 ms in release. The
original gates vibrato on a per-note duration test (`$B257`: `CMP #$03`), so it
vibrates only notes of 3+ frames -- handed to the classic-vibrato gate task.

## `-t` became a floor at v0.5.489: the figures behind the rule

Measured from a `git archive HEAD` (04fdcb5) tree with the change applied,
presets keyed `<name>.sid` (`C:/t/fidelity-per-file-window-fro/eight_floor.json`
against `eight_nofloor.json`): re-measured `orig_ends_at` and the window the
floor traces -- Confuzion 305.08 s -> 307, Flash_Gordon 374.96 -> 376,
Food_Feud 245.4 -> 247, Knucklebusters 195.44 -> 197, Rock_Tells_the_Tale
380.84 -> 382, Saboteur_II 249.18 -> 251, Sanxion 336.98 -> 338, Zoolook
259.22 -> 261 (the +1 s margin is `original_ended`'s own, `last // 50 + 2`,
so 247 rather than `ceil(245.4)`). All eight `cov` 1.00; all eight
`output_sha` identical floor vs no-floor and identical to `build/fidelity.json`
at v0.5.488. Melody floor vs no-floor: Rock_Tells_the_Tale 0.882 vs 0.853,
Flash_Gordon 0.994 vs 0.989, Sanxion 0.979 vs 0.972, Knucklebusters 0.999 vs
0.998, the other four 1.000 on both. Cost 76 s against 54 s for the eight.
`--baseline` with the no-floor JSON as baseline against a floor run refuses
`Food_Feud.sid: window 180 -> 247`; two floor runs accept. The next
`build/fidelity.json` regeneration moves exactly those eight rows' `cov`
(and re-scores their columns over the whole tune) with no sha moving, and
the old artefact cannot be `--baseline`d against the new on those eight --
expected, not a defect.

## `noise_run_agreement`: the gate-blind Confuzion citation

A task brief cited `24b9f1d` as "the gate-blind nrun finding" behind CLAUDE.md
§ Measurement discipline's `noise_run_agreement` bullet (the Confuzion
8998-frame whole-window run dropped whole, `nrun` `-`). `24b9f1d` is
"Regenerate SURVEY.md and presets.json at v0.5.480, and both move only their
stamp" -- a SURVEY/presets regeneration with no `noise_runs` change in it.
`git log -S"noise_runs" --oneline` and `git log --oneline 24b9f1d~1..50a6178`
agree: the gate-blind reading is fixed at **011ccd7** (v0.5.483, "the
pulse-phase budget lifts the multiplier gate, a past-table zero cell is a
rest, `noise_runs` reads the gate bit, and the artefact guard learns the
difference between an invocation and a mention"), landed the same day as
50a6178 ("nrun moves on 30 byte-identical files because it can finally see
the note"). Cite 011ccd7 for the mechanism, not 24b9f1d.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
- **`graphify update` is the orchestrator's job, not a delegated agent's.** A
  fan-out task's declared `touches` list is what makes concurrent agents safe
  to run at once (rule 1 in every dispatched task), and `graphify-out/` is
  essentially never in it — so an agent that ran `graphify update .` anyway
  would be writing an undeclared path, exactly the failure mode `touches`
  exists to prevent. One agent in this repo hit that and correctly refused to
  update the graph rather than grant itself the path. Nothing else ran it
  either, and the graph rotted silently across the whole fan-out: found once
  15.5 hours stale with six modified files unreflected in it. The fix is not
  to make the rule looser for agents — it is to put the refresh where the
  contention control already lives: whoever owns the cycle (the orchestrator
  or the main session, after the fan-out's writes have landed) runs
  `graphify update .` once, the same way `SURVEY.md`/`presets.json`/
  `FIDELITY.md` are regenerated once on `master` after merges rather than by
  each branch.

- **The repo fixture is not the corpus copy, even of the same tune.**
  `Commando.sid` in the repo root is the corpus `Commando.sid`'s player saved
  mid-run: `fixed_arp_first_fetch` reads 1 on the fixture and 0 on the corpus
  file, so the first attack lands one frame later, and a fixed-arp phase
  tabled from the fixture's siddump was one frame off on every corpus file
  sharing that player (v0.5.485, `tests/test_arp_octave.py` pins both
  readings: fixture base 0 / first 1, corpus `PHASE_READINGS`). The
  byte-exact test could not see it — the fixture converts with `effects`
  off. Rule in `CLAUDE.md` § Emitting, the global-counter bullet: read the
  counter's base and first fetch off the player, never off a trace of one
  file. Same family as "A fixture is not the corpus" under Preset search.

## The refresh's A/B lives in stdout, and a detached launch can drop it (v0.5.491)

The v0.5.491 fidelity refresh was launched detached (`Start-Process`, because
the shell tool's ten-minute ceiling would have killed a forty-minute run) from
a detached worktree of HEAD at `C:/t/refresh-fidelity-491/tree` with `build/`
junctioned to the repo's, so that a sibling agent's concurrent edits to
`listen.py`/`sound.py` -- which `fidelity.py` imports lazily under `--sound`
-- could not reach the run, and so that the header stamped `59fbe1b` rather
than `-dirty`. It worked: the header reads `(h2g 0.5.491, 59fbe1b)`. What it
lost was the `--baseline` table, which `main()` prints to stdout: the
redirected `run.log` came back 0 bytes while `run.err` held every row. The
A/B was recomputed from the two JSONs with `fidelity.compare_runs` -- a pure
function of the rows, so the same table -- and read: converted bytes differ on
exactly 1 of 89 files (Game_Killer), wave 91 -> 95%, gate 74 -> 71%, onset
100 -> 91%, every other column `.`, no refused rows. The rule the CLAUDE.md
bullet now carries: pass `--ab-output PATH` on any launch whose stdout you do
not own.

## ACE_II's approved build does not reproduce from any tree (v0.5.491)

`approvals.py --recover` at 59fbe1b rebuilt Devils_Galop's approved `.sng`
from 0.5.418 (sha 035f3445, exact) and measured it: `aud` against the original
0.9290 approved / 0.9295 current, `aud` against the approved build 0.9761,
2419 attacks on the original, the current and the approved sides alike,
melody 0.99957 both -- a verdict the FAIL calibration then withheld
(`calibrated: false`, cause `no-calibration`). ACE_II it reported NOT
recoverable at 0.5.369, and a probe over 0.5.366 .. 0.5.375
(`C:/t/run-approvals-recover/probe`, each tree converted with its own
`presets.json`) reads 2297af87 at every commit from 0.5.369 through 0.5.375,
f6d4b737 at 0.5.367-368 and 1bf4e06f at 0.5.366 -- never the approved
7bc6dfad. The build the listener heard was staged with options that tree's
presets did not carry, and `approved.json`'s `version` is provenance only,
as its own comment says. The only route is a fresh listening approval at the
current sha.

## The unread stash commits: accepted loss (2026-09-30, at 57c086e)

The stash rule above was earned by 100+ dangling stash-shaped commits left by
concurrent `git stash` in a fan-out; `git fsck --unreachable` counted 92 at
e28179a and 96 of 117 unreachable commits at 665939c (2026-09-07), none read.
Re-measured at 57c086e with `git fsck --unreachable --no-reflogs`: 7
unreachable commits, of which only **2 are stash-shaped** -- gc pruned the
other ~94 before anyone opened them, so the recover-or-accept choice was made
by gc, not by a person. Recorded as ACCEPTED LOSS (decision in
`.claude/tasks/decisions.jsonl`, 2026-09-30):

- `6dc8817` `index on master: 9ec3133 runqueue cycle 3 recorded...` -- an
  empty index snapshot (`git show --stat` lists no file), nothing to lose.
- `2d60335` `On master: local CLAUDE.md task-observer addition` -- three
  lines adding `## Task observation / Activate the task-observer skill at the
  start of every task-oriented session.` to CLAUDE.md; that instruction lives
  on in `~/.claude/CLAUDE.md`, so nothing is lost.

The other five unreachable commits (`0b105b7`, `361f059`, `e3adfaa`,
`ed91dd2`, `96bb685`, all 2026-08-17 `v0.5.309`-`v0.5.311: LISTENING.md
states the renderer...`) are version commits rewritten before they landed,
not stash-shaped, and outside this entry. No branch was created.

## RETRACTED: "THE SWEEP STEPS PER FRAME, MEASURED AT v0.5.460" -- for the triangle engine it steps per CALL (2026-10-01, at 1dde44a)

convert.py's pulse-phase block opens with **"THE SWEEP STEPS PER FRAME,
MEASURED AT v0.5.460, three ways that agree"**, and its first bullet says the
triangle engine's `DEC counter,X / BPL` has "one ENTRY to that routine" as its
unit. For the triangle engine that is retracted. On Game_Killer (`-S9`, the
one multispeed triangle carrier whose first pass the trace covers) the walk's
planned onset buckets agree with the original's 63% / 61% over the first
100 / 200 sweeping notes on the CALL clock and 19% / 21% on the frame clock
(chance ~14% on the 7-bucket alphabet), pinned by
`tests/test_pulse_phase.py::test_game_killers_onsets_put_the_triangle_sweep_on_the_call_clock`.
The counter sits inside the multispeed core that the once-a-frame entry runs
`multiplier` times. `PulsePhaseSim` (per call) and `PulseBoundsSim` (per
frame, Saboteur_II) are placed on different clocks by measurement.

What survives from v0.5.460 is the ENTRY half: 10 of 11 multispeed triangle
carriers declare VBI, so the play routine is ENTERED once per displayed frame.
"A rate read out of a player is per frame" is a rule about that entry. Where a
counter runs inside the core is a separate question, answered per engine by
measurement, never by reading the entry. Still open: convert.py's block header
keeps the retracted wording (that file was read-only to the task that wrote
this), and the v0.5.460 claim that `_pulse_tri_program`'s division by
`multiplier` is "the correct treatment rather than a guess" rests on the
retracted bullet and is unverified against Game_Killer's call clock.

### AND THAT REPLACEMENT IS ITSELF RETRACTED (2026-10-02, same uncommitted tree)

The section above replaced the frame-clock reading with **"for the triangle
engine it steps per CALL"**, citing Game_Killer's **"63% / 61% over the first
100 / 200 sweeping notes on the CALL clock and 19% / 21% on the frame clock"**.
That figure is a one-note pairing slip: the old probe paired the plan's i-th
entry with the i-th original attack whose width one frame on is $800 or more,
and that list opens with a static $84D note (frame 641, record 2) the walk never
plans, so every pair compared planned note i+1 with original note i. Paired by
note identity the plan agrees **0.135 on the call clock and 0.215 on the frame
clock at the attack, chance ~0.14** -- neither clock is supported, and the
triangle counter's clock is unmeasured. The plan does reach the packed output
(200 of 200 planned phases), so the loss is in `PulsePhaseSim`'s model, not the
table. Measured by pulse-phase-plan-does-not-reach-the-packed-output-on-game-killer
(`C:/t/game-killer-plan-reach/gk_align.py`), pinned by
`tests/test_pulse_phase.py::test_game_killers_plan_paired_by_note_reads_at_chance_on_both_clocks`.
What survives is only the ENTRY half (10 of 11 multispeed triangle carriers
declare VBI). convert.py's `calls_per_frame` comment still states the 63%/61%
as a measurement and is owed the same retraction.

### THE CLOCK IS NOW MEASURED: per ORIGINAL TICK (2026-10-03, at 3b1c66d, uncommitted tree)

Both retractions above stand, and the question they left open is answered.
The triangle sweep steps once per ORIGINAL TICK -- a play call that passes the
player's outer gate, read off the disassembly (One_Man `$1167 JMP $1389`,
Game_Killer `$0826 DEC $0C8C / BPL` skipping one frame in ten, Rasputin's `R`
from the track's `$FE nn`) -- with direction and delay cells per VOICE seeded
from the file image and no reseed at note fetch. On that clock the walk opens
notes on the original's width, paired by note: Game_Killer 563/563, Rasputin
950/950, One_Man 735/736, 5_Title_Tunes 486/488, Gerry_the_Germ 498/498
(runs.jsonl `triangle-sim-model-fails-on-rasputin-and-one-man`). The GT pulse
speed is divided by our calls a TICK, `multiplier * (O+1) / O` under an outer
gate: Game_Killer's packed ramp 225 -> 198 a frame against the original's
200, Samantha_Fox 32 -> 24 against 25, Ninja 127 -> 96 against 94.5; One_Man
(no gate) is the unmoved control (runs.jsonl
`pulse-tri-program-multiplier-division-vs-call-clock`). convert.py's block
header and its `calls_per_frame` comment now quote and retract both earlier
wordings.

## The 0.5.495 drain (2026-10-02, at 1dde44a, committed as 7418932)

Figures dated 0.5.495, each from the run record of the task named; every one
is historical. The mechanisms are in `H2G-CONVERSION-METHOD.md` § 7.mmmmmm.

* **Nibble period** (`nibble-arp-alternation-period`): the originals' run
  lengths at 60 s are Warhawk `$090E` {2:159, 3:65}, `$080C` {2:79, 3:33},
  `$0F08` {1:397, 2:65}; IK `$0A08` {2:103, 3:25}, `$0F0B` {2:128, 3:32},
  `$090A` {1:1638, 2:168} -- periods 2/2/1, each plus one frame at the stall.
  Exactly the 11 nibble files with period code move under presets.
* **Ticked nibble** (`ik-ticked-tick-first-toggle-two-frames-late`): IK's first
  toggle frame 4-5 -> 2 (the original's 2), Warhawk's 3/1; exactly the 7 nibble
  files with ticked records move. Warhawk `$0F0A` and Proteus `$090A`, read as
  not reaching that path, are drum-only records (`+7 = $01`) whose "toggle" was
  the drum's pitch sweep -- refuted at d52a1bf (`nibble-ticked-records-not-reached`).
* **Formula_1 half rounding** (`formula-1-simulator-reversal-doubles-under-the-ticked-hold`):
  the gated one-step half was rounded from 2.5 calls to 2; spread over an even
  loop, reversal_ratio F1 1.211 -> 1.021, Thrust 1.172 -> 1.078.
* **Per-note split** (`per-note-split-unticked`): Hunter_Patrol offset-1 up-fraction
  0.32 -> 0.40 (original 0.40); Game_Killer reversal_ratio 0.234 -> 0.527 at
  -t 60, melody 1.0 both runs; exactly the six split-vote files move. Zoids' and
  Hunter_Patrol's `tie` dipped (0.853 -> 0.837, 0.682 -> 0.669 at -t 60): refuted
  as a regression at d52a1bf (`zoids-hunter-tie-dip`) -- the split removed
  wrong-phase ties the original never plays, which the count ratio had credited;
  no same-frame tie was lost.
* **Chimera tie rows** (`chimera-and-game-killer-duty-reversals-fall-under-one`):
  of 3091 missing reversals at -t 180, 1620 were GT 5 (original 2763, ours 1143)
  and 778 vs 394 GT 8, both playing tie rows on 377/380 and 157/161 note rows; the
  original re-pitches a multiple of 3 frames after the chain's attack on 1707 of
  1707. Row-locked shape: vib 0.48 -> 0.85, tie 0.66 -> 0.80, frame agreement on
  the two records 0.457 -> 0.870; octave-every-call arm rejected (0.457 -> 0.309).
* **Food_Feud pitch-seq phase** (`pitch-seq-global-phase-per-instrument`): under
  `pitch_seq` forced, voice-2 ties 3907 -> 5239 against the original's 5139, and
  the `$29F9` records' first moves land at +1 as the original's do. No preset arm.
* **`$68` stored wave** (`any-commando-pitch-fix-requires-recutting-the-byte-exact-fixture`):
  exactly the nine authorised files move, Commando byte-exact; every predicted
  frequency appears in the originals' 900 s traces. Eight change only note bytes
  (`$BC` G#7 -> `$A7` B-5, `$B3` B-6 or `$93` D#4). Devils_Galop's earlier
  "silence" was the 180 s window: its one `$68` fetch comes later. Crazy_Comets'
  `$7F` (entry `$1B`) still clamps to G#7: at d52a1bf its landing cell `$550D`
  holds a constant `$2003` (B-4) written only on the SFX path, not a global
  counter (`crazy-comets-7f-global-counter`, partial; the fix needs `patterns.py`).
* **Zero-page triangle** (`detect-the-zero-page-per-voice-triangle-pulse-engine-on-samantha-fox-and-spellbound`):
  `pul` Samantha Fox 209 -> 13363 (original 10706), Spellbound 536 -> 10015
  (original 9154); melody, attacks and `pphase` unmoved; exactly those two move.
  The v0.5.495 refresh confirms both rows.
* **Sanxion past-table drum** (`sanxion-past-table-drum-keeps-its-noise-frame`, partial):
  0 -> 42 noise-drum hits in 100 s against the original's 41 (the extra one is
  tempo drift); only Sanxion moves; melody 98 -> 97% by siddump's naming of a
  test-bit frame (`siddump.c:434` names no note at a frequency of `$0000`; the
  decision that the melody/seq columns should name such an attack from the
  next nonzero tie is `siddump-testbit-attack-naming`, d52a1bf, not built).
* **5_Title_Tunes** (`multi-player-conversion`): the subtune matrix pairs on the
  diagonal at 99.7 / 80.6 / 100 / 100 / 81.7, each equal to its player converted
  alone at -S1; only 5_Title_Tunes moves.
* **The refresh at v0.5.495** (`refresh-the-fidelity-artefacts-at-v0-5-493`,
  d52a1bf): converted bytes differ on 84 of 89 files against 0.5.493, every one
  attributed by a three-step byte-hash -- 24 at 0.5.494, 30 in this drain with
  the drop off, 71 from `drop_unnamed_instruments` -- and 0 unattributed. The
  subtune pins lift Commodore_64_Music_Examples' melody 7% -> 96% (s1/o0) and
  Dragons_Lair_Part_II's 9% -> 95% (s0/o9).
* **What the commit got wrong.** 7418932 turned `drop_unnamed_instruments` on in
  the always block and shipped with seven tests failing that quote the player's
  own instrument numbers (`test_instrument_drop` x5, `test_arp_octave`'s split
  residue, `test_note_alternate`'s coincident record) plus Sanxion's held-attack
  test: the suite was not green at the commit, and why the pre-commit run missed
  them is not established. Repaired
  after the push by pinning the option off in those tests, as
  `test_instrument_bound`'s had been. The rule it re-teaches is CLAUDE.md's own:
  an always-block change is an output change, and the suite is its check.

## The 0.5.496 drain (2026-10-02, at d52a1bf, committed as a5ea6d1)

Figures dated 0.5.496, each from the run record of the task named; historical.

* **Self-modified vibrato gate** (`selfmod-vibrato-gate`): on seven players the
  classic gate's `CMP #n` operand is rewritten per frame from an instrument
  table (Thundercats `EEE8 LDA $F787,Y / EEEB STA $EF77`). A py65 trace
  checked every compare against `table[instrument*8]` with 0 mismatches:
  Thundercats subtune 0 1215 compares, Star_Paws subtunes 0-2 1704 + 2951 +
  2965, Mega_Apocalypse subtune 0 1584 (its subtunes 1-5 traced no compare
  through a plain init and are not evidence). Seven files move `vib_delay`
  bytes only, three of them held; Commando byte-exact. The columns moved mixed:
  `vib` Thundercats 1.17x -> 1.12x, Star_Paws 0.98x -> 1.04x; `slides`
  Mega_Apocalypse 1497 -> 1704 against the original's 880.
* **Vibrato-pass instrument carry** (`c64-music-examples-vibrates-nothing`):
  24 files move bytes, exactly the files whose vibrated-note count moves, and
  NO scored column and no siddump frequency trace moves (C64ME identical on all
  three voices over 600 s). The task's premise -- "vibrates nothing" -- was a
  claim about a log count, not about sound: a note without the command already
  vibrated through its instrument's own pointer.
* **C64ME gate hold** (`gate-hold-lsr-cmp-spelling-arms-c64me-zero-wait-ties`):
  only C64ME moves; at s1/o0 melody 0.961 -> 0.999, voice-3 ties 0 -> 72 against
  the original's 72, attacks 565 -> 493 against 494.
* **Unticked nibble phase** (`nibble-unticked-counter-phase`): 8 files move
  (Bump_Set_Spike, Formula_1_Simulator, International_Karate, Kentilla,
  Las_Vegas_Video_Poker, Spellbound, Thrust, Warhawk). First-toggle offset at
  120 s, original | before | after: International_Karate `$5800` {2:51, 3:13} |
  {0:13, 1:51} | {2:51, ...}; Thrust `$0800` {2:128} | {0:40, 1:88} | {2:86, ...}.
  Las_Vegas `$0AA0` and Spellbound `$AFFF` match in neither arm.
* **Crazy_Comets' `$7F`** (`crazy-comets-7f-global-counter`, partial): its
  landing cell `$550D/$550E` holds a constant `$2003` (B-4) because its only
  writers are on the SFX path (`$5396 BIT $550A / BPL`, `$550A = $FF` during
  music). The earlier census wording "reads global counters" is retracted: it is
  a dormant cell, not a counter.

## The 0.5.497 drain (2026-10-02, at 3b1c66d, committed as 54d3b74)

Figures are historical: each is from its task's run record at 3b1c66d, under
presets, and has not been re-taken since. The mechanisms are in
`docs/H2G-CONVERSION-METHOD.md` § 7.nnnnnn.

* **Legato clones** (`monty-tied-note-drops-instrument-restart`): ties landing on
  a bit-7-clear note in the -S1 note-flag family are spelled as plain notes on
  gatetimer-$40 legato clones. Monty voice 3 noise 210 -> 269 ticks against the
  original's 240, exact 45 -> 61; 9 files move. Declined at -S>1 because
  `greloc.c:811-815` mis-packs the first legato record, and at the instrument
  cap. Three tests that assumed no appended instruments were repaired.
  `entry-instruments-second-lap` then made `_entry_instruments` walk one restart
  lap (`gplay.c:966-969`), which stopped `legato_tie_clones` double-lapping; 0
  corpus movers.
* **Gate skip, triangle clock** (`pulse-tri-program-multiplier-division-vs-call-clock`):
  the sweep divided by calls per original tick, `multiplier*(O+1)/O`. Packed
  ramp per frame, original | before | after: Game_Killer 200 | 225 | 198,
  Samantha_Fox 25 | 32 | 24, Ninja 94.5 | 127 | 96. 4 gated triangle files move
  (Game_Killer, Ninja, Samantha_Fox, Spellbound). The leg-span defect it
  uncovered (Game_Killer leg 7.33 against 6.62) and Rasputin's `$FE nn` gate
  were opened, not fixed.
* **Gate skip, nibble arpeggio** (`nibble-gate-stall-phase`): the skipped call
  modelled per frame from the gate cell's file byte and walked mod
  lcm(period, O). Formula_1 base half 91/91 (was mixed), Las_Vegas_Video_Poker
  one-step arpeggio 321/321 (was all inverted), its octave 12/12; 2 files move,
  capped at 4 halves so IK and Kentilla keep their table room; 10 of 11
  sabotages caught (the eleventh redundant, its property named).

## The 0.5.511 drain (2026-10-05, at be0aeb1, committed as 3a76e95)

These figures are historical. Each comes from its task's run record at be0aeb1,
under presets, and none has been re-taken since. The mechanisms are in
`docs/H2G-CONVERSION-METHOD.md` § 7.rrrrrrr (free-note variant) and § 7.ll (vibrato).

* **Free-note variant** (`monty-bit7-note-skips-drum-and-pulse`, run r2,
  siddump-rt). A bit-7 note in the legato-marker family now plays a variant of its
  record that starts on the second stage with pulse pointer 0
  (`free_note_variants`).
  - Monty subtune 0, 60 s:
    - Voice-3 noise frames: original 240, before 269, after 239.
    - The 30 flagged notes: the original ticks on none; before, we ticked on all 30; after, on 0.
    - Plain notes: 208/209 both before and after.
    - Writes of the `$200` reset PW on voice 3: original 210, before 239, after 209.
    - The PW sweep runs through a flagged note, `2F0 -> 320 -> 350`, as in the
      original; before, it reset to `200`.
    - Log: "21 flagged note row(s) on 2 variant(s)".
  - Second files:
    - ACE_II (-S3) at local frames 4945 and 5542: the original has no `$43` attack
      and keeps sweeping. Before, we attacked and reset to 295/280; after, we match.
    - Deep_Strike (-S3): the original attacks at 3671, 3692 and 3714 and on none of
      the 6 flagged notes. After the change we play exactly those 3, shifted +5/+6.
  - Attack-frame counts (original / before / after):
    - Sigma_Seven `$11`: 120 / 136 / 120
    - Sanxion subtune 0 `$11`: 32 / 40 / 32
    - Food_Feud `$11`: 60 / 69 / 59
  - Corpus byte-hash: 89 compared, 11 moved: ACE_II, Auf_Wiedersehen_Monty,
    Deep_Strike, Delta, Flash_Gordon, Food_Feud, Knucklebusters, Pandora, Sanxion,
    Sigma_Seven, W_A_R. Commando.sng is byte-identical.
  - Declined as "no two-stage attack to skip", still resetting PW and ADSR: Lightforce
    82, Delta 22, Saboteur_II 19, Pandora 15, Knucklebusters 7, Flash_Gordon 6.
  - The agent's own full suite did not finish. The orchestrator's merged-tree run was
    green apart from the expected `test_output_sha` and one pre-existing failure.

* **RETRACTED: the classic vibrato "only ever subtracts"** (`lvvp-vibrato-phase`).
  - What was claimed: the `_classic_vibrato_entry` Excursion bullet, and § 7.ll's
    paragraph, said the player's apply loop only ever subtracts. They quoted Warhawk
    `$1251` `LDA ctr,X / LSR / TAY / DEY / BMI out / freq -= depth`, so "the note is
    the top of the swing and `(bound >> 1) * depth` is a peak-to-peak", which gave
    `rshift = shift + 1 + log2(multiplier)`.
  - Why it is wrong: the loop loads `$15C3`, the BOUND cell (the split's
    `STA bound,X` at `$11F5`), not the counter. The derivation also missed the add
    loop after it: Warhawk `$1278` / LVVP `$5251`, `LDY ctr,X / DEY / BMI / CLC ... ADC depth`.
  - The corrected reading: the frequency is `note + (ctr - (bound >> 1)) * depth`, so
    the peak-to-peak is `bound * depth` and `rshift = shift + log2(multiplier)`.
  - That is what has been emitted since v0.5.369 (3ec87b1). It dropped the `+ 1`
    because the depth measured too shallow. So that drop removed the old derivation's
    error; it was not a fit against a correct derivation.
  - Census (C:/t/lvvp-vibrato-phase/census.py) over the 61 corpus files the
    `VIBRATO_SHAPES` split matches:
    - All 61 carry the subtract loop.
    - 59 carry the add loop on the counter cell. Mozart and Tarzan were not resolved.
      RESOLVED at 6e467ff (`classic-vibrato-census-unresolved`, landed in 86ac533,
      read off the disassembly for all 61): Mozart's add loop is `LDY $0C24` with
      no `,X`, so voices 1 and 2 add voice 0's counter; Tarzan is the same
      mechanism in another spelling (zero-page counter `$49,X`). The shared
      counter is opened as `mozart-vibrato-voice-zero-counter`, whose model was
      held unmerged at 39b5de2 for a user decision (per-record swing right,
      file-level vib/depth/bend worse).
  - No byte moved: the retraction corrects the explanation, not the emitted value.
  - The retraction text quoting the old words stands in
    `python/h2g/goatwriter/vibrato.py` (the `_classic_vibrato_entry` Excursion
    bullet) and in METHOD.md's bullet list and § 7.ll.

## The 0.5.512 drain (2026-10-06, at 8586101, committed as 00d67fb)

Historical figures from the run records at 8586101, under presets unless stated.

* **The triangle walk runs in lockstep** (`triangle-lockstep-walk`). Each tick takes a group's three voices in the order X=2,1,0, and a record two voices sweep is stepped by both voices, each on its own cell. Both declines are gone. Human_Race s0 exact phases went 1547/1582 -> 1702/1702, s0 v1 from declined to 120/120. Under forced `pulse_phase` 6 files move (Chimera, Devils_Galop, Human_Race, Monty_on_the_Run, Ninja, Thing_on_a_Spring) and none under presets. The extra writes starve later subtunes: Human_Race s3 v0 138/138 -> 0/138 (opened as `pulse-phase-capacity-in-subtune-order`). Pinned in `tests/test_triangle_lockstep.py`.
* **The walk reads the decoder's event starts** (`decoder-event-start-rows`): `TrackIndex.event_rows` is threaded through `_walk_triangle_group` into `_triangle_rows`, so a no-note event without an instrument byte is a fetch tick. Alone it moved 0 files. Merged with the lockstep it moves Thing_on_a_Spring under forced `pulse_phase` (v0/v1/v2 exact 144/225, 0/25, 871/871 -> 225/225, 25/25, 871/871).
* **The statics reserve** (`pulse-phase-table-statics-starve-on-last-v8`): `_lay_pulse_phase_pass(..., reserve=True)` holds back (`held_back`) the static-width rows later records need. Last_V8 under forced `pulse_phase`: 254 -> 223 rows, 14 -> 1 degraded, 12 -> 0 records on pointer 0. Instrument 9's shared block asks 47 rows and 32 are left. The re-measure beside the union blocks is the paragraph headed "Re-measured once the statics reserve merged" (grep for it).
* **greloc's -S>1 legato slip lands on a decoy** (`greloc-multispeed-legato-slip`). `greloc.c` bumps `numnohr` at multiplier > 1, so `FIRSTLEGATOINSTR` sits one past the first legato record, which then packs as no-HR. `legato_slip_decoy` names a copy of the held instrument on a `GT_REST` row, numbered below every clone, and the copy takes the slip. The packed thresholds were read on all 12 movers (ACE_II, Deep_Strike, Delta, Dragons_Lair_Part_II, Flash_Gordon, Food_Feud, Knucklebusters, Lightforce, Shockway_Rider, Star_Paws, Thanatos, W_A_R). Shockway_Rider noise frames 1144 -> 1167, equal to the original's 1167.
* **Legato starts count as note starts in fidelity's per-note splits** (`fidelity-legato-start-attribution`, `fidelity.note_starts`). Spellbound's 1.64x `0F0A` excess was the split's attribution: the 13 `0FFF->0F0A` legato transitions were charged to the wrong instrument, and it now reads 0.94. Chimera's original depth 0.613 was a swing measured across a legato jump that spliced two notes; it now reads 0.022.
* **The plain wavetable program withholds effect calls 1-3** (`expanding-vibrato-early-frames`): H2G-CONVERSION-METHOD.md § 7.sssssss.

## The 0.5.514-0.5.516 drain (2026-10-07, at 6e467ff, committed as 86ac533, c2f625a and 8d6445c)

Historical figures from the run records, under presets unless stated.

* **The triangle walk's turns** (`triangle-table-wraps-out-of-band-phases`, `triangle-leg-span-turns-on-the-nibble-lattice`). The entry ramps follow the sweep out of its band (`_leg_ramps`, METHOD § 7.ttttttt), and the walk turns on the first lattice width whose high nibble matches the bound, as `PulsePhaseSim` does, not at the bound (23 files moved under presets at 6e467ff). The phased legs and the per-record-bounds engine still aim at the bound: opened as `phase-block-legs-on-the-nibble-lattice` and `bounds-engine-lattice-turns`.
* **Skipping unused records in the statics reserve buys nothing** (`pulse-reserve-skip-unused-records`): letting `pulse_usage == 0` records skip the reserve frees 12 rows on Last_V8 (223 -> 211; the C128 version 224 -> 212) and gains no record anywhere its phases, so nothing shipped, by the task's own gate.
* **The vibrato damp on plain instruments was inert** (`vibrato-damp-on-non-vibrato-instrument`): dropping it moved 25 triangle-vibrato files, every one of the 31,788 changed bytes `$04 -> $00`, and moved no measured fidelity field.
* **The reset idiom is a census now** (`reset-idiom-census-silent-power-on-record`): `python/reset_idiom_census.py`, pinned by `tests/test_reset_idiom_census.py`, finds every corpus file's reset idiom (`LDA #imm / STA cell,X` on a voice's instrument cell), the index it resets to, and whether that record is all-zero -- a silent power-on instrument, as Mega_Apocalypse's record 17 is. A "missing instrument" report against that shape is checked against it before it is believed.
* **`tie_restart` was held, then re-adopted** (`tie-restart-adoption-review`). Adopted corpus-wide by the v0.5.514 presets regeneration it failed 8 tests pinned under the shipped presets, so v0.5.515 moved it to `presets.EXCLUDED_FROM_ALWAYS`. Traced one by one: 5 walked instruments assuming nothing is appended past the written records (the legato clones and decoys carry gatetimer bit 6), 1 pinned the declined spelling, and 2 (Thing_on_a_Spring g0v0, Devils_Galop g0v2, forced `pulse_phase`) lost a `CMD_SETPULSEPTR` while the packed width at the attack was still the planned one by `_reach`'s own rule. None was a regression in what the original plays; re-adopted at v0.5.516.
* **The first adoption's other changes were presets.py's own size search**, not hand-chosen: the v0.5.514 regeneration (the first after `drop_unplayed_patterns` and the rest of the drain landed; which change made each choice flip was not traced) turned `prune` on for 15 songs, raised `max_rows` 94 -> 128 on 6 and turned `dedup` on for Bangkok_Knights. Four tests pinned to the old settings were re-pinned with the reason (Flash_Gordon's split sources renumbered, Monty voice 1 reaching 61 of 61).

## The 0.5.517 drain (2026-10-07, at 39b5de2, committed as 3ea1cac)

Historical figures from the run records, `-t 180`, under presets unless stated.

* **An orderlist command that stores into a gate's counter restarts the cycle; it does not just reload it** (`rasputin-clock-drift`, `detect.track_fe_restarts_gate`). Rasputin's `$FE` handler (`C0A5 LDA ($FC),Y / STA $C539 / STA $C53A`) writes the outer gate's reload AND its counter, so every tempo change starts a fresh cycle and drops the skip the old one was working towards. Each segment of W working calls is then `W/R - (W-1)//R` frames (more than 0, at most 1) shorter than the average row the compensator aimed at, and it never cancels: the per-window offset crept 8 -> 11 frames against `startup_lag` 7. The original's trace confirms it -- an opening gap of 11 frames where ours was 12, and segment 1's attacks on the restarted grid. Costing rows on the restarted clock took it to 7 in every window: drift +0.271 -> 0.0 per 1000, wave .768 -> .824, gate .507 -> .748. The `+-74 frames` premise the task opened with had already been fixed at v0.5.510; it was quoted from the docs, not measured.
* **The first `LDA #imm / STA $D418` is not always the player's mode** (`first-d418-passband-choice`): on IK_plus, I_Ball, Nineteen, Pandora, Star_Paws, Thundercats and Trans-Atlantic it is the sfx drum's one-frame bandpass, and `find_filter` now passes over it. No column moved: `filtered_frames` counts any passband (opened as `fidelity-passband-agreement-column`).
* **`gate_off_firstwave`'s gate loss is call phase, not instruments** (`gate-off-firstwave-gate-loss`, `tests/test_gate_off_firstwave_call_phase.py`): all 181 played singletons on the 16 losing files lower gate, and their extra gate-off frames sum exactly to the forced arm's. A loser's visible init sits inside the original's onset frame, a gainer's in the frame before it.
* **`regrid_per_play`** (`regrid-debit-per-delivered-play`): debits a pattern's regrid rows per delivered play; off by default, 0 movers under presets, 15 regrid adopters move when forced. Star_Paws still falls short (135 of 147.28 calls).
* **Kings_of_the_Beach_ingame's gate fall is `5tt-multirate-subtunes` alone** (`kotb-898b491-patch-bisect`; the paragraph headed "BISECTED at 39b5de2" above).
* **Mega_Apocalypse adopts `pitch_seq`** (`mega-0a06-frame-2-pitch-move`): reversal_ratio 0.722 -> 0.883, tie_agreement 0.579 -> 0.630, melody, sequence and pitch unchanged. Applied by the main lane DURING the fan-out, it made every agent's `test_output_sha` fail on Mega_Apocalypse -- by construction, not their change.
* Not merged: `mozart-vibrato-voice-zero-counter`'s shared-counter model (per-record swing 0.653 -> 0.108, but file-level vib 2.26 -> 2.76) is held for a user decision.

## The 0.5.518 drain (2026-10-09, at faef27d)

Historical figures from the run records, `-t 180`, under presets unless stated.

* **A classic-vibrato counter update is not one frame on an entry-gate player** (`mozart-classic-vibrato-file-wide-rate`). Mozart's play routine skips 1 call in 3 (`$0829 DEC $0C33 / BPL`), its update holds the bound for two updates (period 2b+1), and its depth loop tests the count last, so it shifts `shift + 1` times. `_classic_vibrato_entry` now models all three (`gate_skip`, `dwell`, `depth_extra`; `detect.vibrato_dwell`, `detect.vibrato_shift_extra`). Turned off one at a time, the skip alone or the dwell alone does not match; both together give the original's 5-frame half-period. Mozart vib 2.264 -> 1.615, bend 1.476 -> 0.786, melody/sequence flat. The 7 entry-gate classic-vibrato files move; Thrust's bend goes the wrong way (2.54 -> 2.79). The rest of Mozart's vib is voices 1/2 adding voice 0's counter (`mozart-vibrato-voice-zero-counter`, still held).
* **Per-row clock placement for fractional rows** (`fraction-runs-per-row-clock-placement`): on the restarted-clock path `_fraction_runs` deals 8-row stretches (`FRACTION_CLOCK_CHUNK_ROWS`) against the player's per-row cost. Rasputin voice 2's worst gap 9.0 -> 6.0 calls, rows 7+ calls out 15 -> 0, drift still 0. It costs patterns: 117 -> 166 of 208, 23912 -> 30365 bytes.
* **`regrid_per_play`'s greedy pass needs a repair** (`regrid-per-play-greedy-shortfall`): a pattern replayed later doubles its first visit's rows and starves its neighbours. Lowering one exclusive pattern and refilling the rest takes Star_Paws from 135 to 147 of 147.28 owed calls. Still off by default; 0 movers under presets.
* **Two new fidelity columns, harness only**: `otime` (`onset-timing-column`) pairs each lag-shifted original attack with ours within +-2 frames and reads Food_Feud 0.668, all misses late, where `onset` reads 1.000 -- the call-phase offset `onset` cannot see. `band` (`fidelity-passband-agreement-column`) scores frames where both sides route a voice under the same $D418 passband.
* **Kings_of_the_Beach_ingame's gate fall is a correct fix the column penalises** (`kotb-5tt-multirate-gate-diagnose`): the `own_row_calls` key correction swaps two gatetimers (0x84/0x86), giving instrument 5 its own 8-call row and a 4-call hard restart (1.33 frames) against the original's 2-4 frame gate-off. `max_hard_restart` + `hard_restart_frames 3` recovers s4 gate .711 -> .930.
* Not merged: `multispeed-call-phase-one-call-earlier`'s `startup_early` shifts every onset window by exactly one call (gate_off_firstwave turns into a gain on Food_Feud and 6 others) but would be adopted corpus-wide, moving 42 files, with Rock_Tells_the_Tale's melody down 0.042. Held for an adoption decision.

## The 0.5.519 drain (2026-10-09, at 82d60ac)

Historical figures from the run records, `-t 180`, under presets unless stated.

* **A rise+arp record's climb is a note stair, not a slide** (`rise-arp-pattern-stair`). The rise block INCs the note index when the shared counter reads 0 mod 4, and the arp block rewrites the frequency from that index every frame, so the climb is in whole notes. A step due on an event-fetch frame is lost (the fetch tick runs no effect), which is why Spellbound's 128-row note climbs 60, not 63. `goatwriter/rise_stair.py` emits each step as a pattern note on `CMD_TONEPORTA` naming a zero-speed STBL row: speed `$00` would be the tie and pull back to the base note on the arp's hold calls (`gplay.c:810`). Climb frames agreeing: Spellbound 22 -> 1274 of 1406, Warhawk s7 411 -> 8724 of 8967, Thrust 82 -> 776 of 1227, Bump_Set_Spike 200 -> 882 of 1167. `melody` and `pitch_jaccard` do not move, because both are read at attacks and a step is not an attack.
* **A wave-program restore keeps the gate only if you also read who writes the stored cell** (`wave-program-restore-releases-gate-early`). Keeping the gate alone regressed Pygmies_Revenge; in 9 of 29 players the `>= $80` opcode also writes the stored cell, so the hold sounds the last opcode's waveform (`detect.wave_program_set_stores_wave`). Nemesis 0B09/0C5A and Pygmies now match the original's waveform per frame. 8 files move.
* **The JMP form's outer gate is its own clock** (`jmp-form-outer-gate-clock`). Frame 0 bypasses the gate (the new-song path), and a fetch due on the cell-zero call is held one call. Read that way, the startup phase is exact on every onset of 9 of the 12 movers and removes the late third of notes on Chain_Reaction, Zoolook and Kings_intro. Costs: `adsr` -.0001 to -.015 on 8 movers, Rock_Tells_the_Tale melody .8818 -> .84 and sequence .8962 -> .8579, Off_the_Cuff sound_run_agreement .4286 -> .2857.
* **Appenders bounded by `clone_number_ceiling`** (`instrument-appenders-dangling-refs`): the duty split, the phase splits and the past-table drum plan could have numbered a clone onto an instrument a pattern names. 0 collisions in the corpus, so the change is byte-inert.
* **A ledger kept at or below zero sits early, and a trough no pattern can pay cannot be lifted by a flat ceiling** (`star-paws-residual-debt`, measured at 82d60ac, Star_Paws `regrid` forced): `regrid_per_play` never runs late, so the frame-aligned columns read it as a -1 frame offset (`otime` 19.1 with the median offset -1), and patterns 57-64 (31 plays, no free command pair) dive the ledger to -23.8 calls. `regrid_prepay` raises the ceiling and prepays the trough over a window: -14.8 / +7.3 calls, attack offset -7 / +3 frames (from -12 / +1), `drift_total` 0.0, `wave` 71.6 -> 78.6, `gate` 37.9 -> 47.5, `otime` 19.1 -> 41.6, `hold` 90.9 -> 72.7. A flat ceiling of 8-12 puts the whole song 4-7 frames late and `gate` falls to 22-29; a flat ceiling of 2 scores higher columns on this file and leaves the trough. Forced on the 21 reached files it is `otime` up on 7 and down on 12 against per-play, so it is hand-adopted per song and no song adopts it. 0 movers under presets.
* **A debt a trough cannot pay in one voice can be paid in another: `CMD_SETTEMPO` is global** (`star-paws-residual-debt`, second pass, measured at 5c5e0c0, Star_Paws `regrid` + `regrid_per_play` forced): `regrid_tempos` writes only into voice 0's exclusive patterns, and the comment there called a cross-voice guard a category error, which is true of a guard and says nothing about a payer. Voice 1 of subtune 0 plays pattern 0 (65 rows) in a one-pattern loop (`$F0 00 $FF 00`), so two pairs in a clone of it fire evenly once per loop and deliver 2 of the 2.047 calls a loop owes, with no dependence on what voice 0 is playing. `regrid_park` does that and leaves voice 0 the 3.4-call remainder: attack offset -12/+1 -> -1/+1 frames, `drift_total` 0.0, `wave` 71.6 -> 78.9, `gate` 37.9 -> 60.4, `otime` 19.1 -> 42.4, `hold` 10 -> 7 of 11 instruments. Census of the 21 files `--regrid` reaches: a one-pattern loop in a deficit subtune exists in three (Star_Paws 65 rows, Ricochet 33, One_on_One 17), and only the first two are long enough for one whole call. The parked pattern must be a clone: Star_Paws' subtune 2 plays pattern 0 on a different `base`. 0 movers under presets.
* `travel` beside `bend` in FIDELITY.md (`travel-column-in-the-report`): the within-note frequency travel ratio, which does not depend on siddump's bend/tie split.
* Not merged: `tick0-grid-vs-onset-grid` and `food-feud-voice2-row-grid-tie-deficit` both rewrite `goatwriter/call_phase.py`'s startup phase, which `jmp-form-outer-gate-clock` also rewrote, and their movers overlap; held for re-dispatch on the merged tree. Food_Feud's voice-2 tie deficit is a constant one-call startup phase, not tempo rounding (deficit 134 -> 69 under that patch).

## The 0.5.520 drain (2026-10-09, at 9d1ff22)

Historical figures from the run records, `-t 180`, under presets unless stated.

* **The outer gate is the one the play routine enters, not the first one in the file** (`bump-set-spike-ntsc-gate`). Bump_Set_Spike carries two RTS-form gates: the NTSC compensator at $B00B (reload 5) and the PAL gate at $B016 (reload 9), and the PSID play address is $B016. Three readers took `OUTER_GATE_RTS.search()`'s first hit; `tempo.outer_gate_match` now prefers a gate `play_entry` reaches. Multiplier 5 -> 3; onsets v0 3/214 -> 219/219 exact, where the old clock drifted to about -1195 frames by the end of 60 s. bend 1.061 -> .676 at -S3 is open.
* **An arpeggio block that runs after the drum block owns the frequency** (`warhawk-proteus-0f09-never-swept`). The player does not skip the sweep: the arpeggio block's `SBC #nibble` with nibble 0 rewrites `$D400/$D401` from the note table every frame, so only the drum's waveform write survives. A zero nibble had dropped `arp` and sent the record down the drum path. 5 files move, three of them by a wavetable budget cascade.
* **A looping orderlist is not one lap** (`game-killer-voice2-residue-repeat`): when a lap's call count is not a multiple of the counter period, the residues differ per lap. Game_Killer voice 2 (36 calls a lap, period 8) alternates two spellings; `fixed_arp_unrolled_tracks` writes the body out until the phase repeats. Voice-2 octave disagreements 260 -> 149 frames at 60 s; the rest sit on the gate's skipped frame.
* **A tie that lands on a residue with no phase clone gets its own block** (`tie-restart-phase-mismatched-ties`): `_note_phase_split` votes on untied notes only, so such a tie restarted the majority block. Rasputin, Gremlins, Geoff_Capes and Formula_1_Simulator move; Las_Vegas has no wavetable room and Chimera's 477 row-locked ties stay declined.
* Read-only or byte-inert: Food_Feud voice 2's grid deficit was the constant one-call startup phase that `jmp-form-outer-gate-clock` already fixed (339 notes -1 frame and 339 +1 before, all 1041 windows exact after; test added). Las_Vegas $6B9A now over-swings (3.46 depths vs 2.99) after v0.5.517's gate stretch, a rate-vs-depth trade left to the user (decided 2026-10-09, "keep the original's depth for Las_Vegas": record 6 alone trimmed to cmp 11 at v0.5.522, see that drain). Nemesis $0C5A's onset-3 notes are a free-running per-voice vibrato phase.

## The 0.5.521 drain (2026-10-09, at 81a766c)

Historical figures from the run records, `-t 180`, under presets unless stated.

* **The startup record's phase includes the note-init call** (`tick0-grid-vs-onset-grid`). At `-S m` the onset sits one call after tick 0, so on one note in m the init falls on the previous frame's LAST call, which the trace samples: the testbit `$09` selects no waveform and the note reads a frame short. A song that gets a startup record now takes `gate_off_firstwave` on every instrument (`call_phase.GATE_OFF_FIRSTWAVE`), and the build is kept only if `add_startup_tempo` writes the record. 18 phased files move; sound_run_agreement up on 15, down on 0 (Game_Killer .4545 -> 1.0, Food_Feud .2727 -> 1.0); Rock_Tells_the_Tale gate .4120 -> .4084 is the one cost.
* **A split that patches an immediate hides its record from a backward scan** (`classic-vibrato-period-dwell-family`). Six dwell files (Go_Go_Dash, Lakers_vs_Celtics, Lion_Heart, Pacific_Coast, Radio_ACE, Sun_Never_Shines) read the vibrato byte from a cell with two writers -- the record's +5 as default, pattern `$86 nn` as a one-event override -- through a self-modified `LDA #imm`, so no `LDA record+n,Y` sits before the split and they emitted no classic vibrato at all. reversal_ratio rose from ~0 to .12-1.0; bend now overshoots on four (1.2-1.6), the open rate-vs-depth trade. `$86` itself is still dropped.
* **Bit `$02` has a fifth reading** (`mega-09f9-record-0b-fall-alternation`): Mega_Apocalypse's high byte falls on odd values of a per-voice frame counter past a per-record threshold, wrapping through `$00`. The record without a vibrato byte is emitted (985 of 1010 frames match, was 299); the two alternating records would need ~3318 wavetable steps and are counted, not emitted.
* **A frame-exact program can still be a regression elsewhere** (`skydive-vibrato-held`, patch held). Carrying the skydive's vibrato frame by frame grew the wavetable, and 5_Title_Tunes voice 0's past-table cells -- read by the packed player out of the orderlists' address bytes -- moved with it: travel_ratio 0.856 -> 1.637 with no window involved. The layout hazard is pinned before the patch lands.
* Read-only or byte-inert: Bump_Set_Spike's "starts upward" premise does not hold (the original starts up about as often as down; bend .676 is amplitude). Star_Paws' legato clones are pitch-sequence records restarting at phase 0 on each tie row, not vibrato restarts (premise test only). Thrust's gate-off drum tick buys gate .831 -> .914 for loud -0.76pp and has no safe corpus key.

## The 0.5.522 drain (2026-10-09, at ae5b063)

Historical figures from the run records, `-t 180`, under presets unless stated.

* **A wave step that one note overflows and another does not cannot be pinned; split it by note row** (`past-table-cells-layout-independent-then-skydive-carry`). 5_Title_Tunes' arpeggio `+12` reads past note 95 only on C#7/D#7, so the packed player took the high byte from the orderlists' address bytes and any table growth moved it (`$F701` -> `$8B01`). The overflowing note row now points at a pinned copy of the wave program (a `CMD_SETWAVEPTR`, or an instrument clone where the column holds `CMD_VIBRATO 0`); 9 files move. Saboteur_II and Rock_Tells_the_Tale still read the cell, because the same pattern row overflows under one transpose and not another. With the split in, the held skydive carry landed: 5_Title_Tunes -a 1 travel 0.856 -> 0.878 instead of 1.637; Hunter_Patrol and Zoids keep their in-window gains.
* **A travel score can be blind to the very cell that moves it**: `TRAVEL_NOTE_STEP` excludes a step over 1/8 of the pitch as a note change, so `$F701` against the original's `$000E` was excluded and `$8B01` was counted. The swing measured the layout, not the vibrato; the evidence for the split is the packed siddump.
* **A command byte shared by two players is not one command** (`knucklebusters-subtune0-underplay`). Knucklebusters reads `$FD a b` as a three-byte tempo change that continues the list; it had been grouped with Rasputin/Tarzan, where `$FD` ends the voice. Subtune 0 voice 2 stopped at its first `$FD`: melody 76.8% -> 99.8% at -t 600, the startSong's length -4.16 s -> +0.1 s. Tarzan's `$FD` reading is now suspect too (opened).
* **The user's depth decision for Las_Vegas is a per-record trim** (`las-vegas-classic-vibrato-original-depth`). No integer cmp reaches the original's 2.99 depths because the swing is sampled once a frame against 4 calls; record 6 ($6B9A) goes cmp 12 -> 11 (3.46 -> 2.73 depths, bend 1.027 -> 0.962). Record 11 ($0AA0), which shares the entry, is left at 12: trimming it costs voice-0 bend -11.4%.
* Held: `sigma-seven-free-running-filter-start` seeds the cutoff at the file's `$08` (first 300 frames' error 4.67 -> 3.33) but the whole-tune error rises 18.2 -> 25.4, because the start error had been cancelling an unrelated drift (ours misses 48 of 129 note-fetch holds, +2 each). It lands with the hold fix, not before.
* Read-only or byte-inert: Warhawk/Proteus' late drum frames are gone at the new base (`gate_off_firstwave`); the residue is the original's own outer-gate skip, a function of the frame mod 8. Gremlins' initial instrument index is 0-based and correct; adopting `initial_instrument` for it gains voice-0 adsr 81.6 -> 84.3% at -a3. Dragons_Lair_Part_II swaps a pattern bank in at init, so six of its banked subtunes are converted from the wrong bank -- a decision about how to ship them is open.

## The 0.5.523 drain (2026-10-09, at 862f703)

Historical figures from the run records, `-t 180`, under presets unless stated.

* **A start-value fix that worsens the whole tune was cancelling a second error, so the two land together** (`sigma-seven-filter-fetch-hold-with-start`). Goattracker holds the cutoff on a new note for free (the instrument's params row adds no step), but a tie or KEYOFF loads no instrument; Sigma_Seven's 48 missed holds were exactly those rows. With the holds emitted and the file's `$08` start, the whole-tune mean circular |cutoff diff| is 18.23 -> 0.17 (start alone had made it 25.43).
* **A layout hazard can sit past the measured window** (`past-table-transpose-dependent-pattern-clone`). Saboteur_II's and Rock_Tells_the_Tale's transpose-dependent past-table rows only play after ~196 s, so a 180 s layout comparison reads 0 on the unfixed base too. The evidence is a 900 s packed siddump; the rows are now split per transpose by cloning the pattern.
* **A boundary tie must take the intra-pattern tie's slide shape** (`knucklebusters-g0v0-e4-restrike-runs`): `_tie_step` declined a row 0 whose command column held a slide, so a pattern entered tied re-attacked. Knucklebusters voice-0 attacks 516 -> 493 (original 493).
* **A decline measured on a broken clock is not a decline** (`rasputin-eor-toggle-emit`): the bit-$02 EOR toggle that `detect.WAVE_EOR_SHAPE` recorded as LOWER on every static arm gains wave 0.821 -> 0.874 once the clock drift is repaired.
* Read-only or held: Tarzan's `$FD` really does end a voice (voice 3 only, through the loop start index). `$86` explains almost none of the interleaved files' missing reversals. Game_Killer's triangle model over-swings 1.5x because the shift rounded `log2 9` to 3 before adding `log2(4/3)`, where rounding the sum gives 4; the user chose the period ("keep the period for Game_Killer"), so the triangle swings 0.75x at the original's rate -- the opposite choice from Las_Vegas, where the user kept the depth.
* **A hand-recorded preset moves pins that no routine gate runs** (finish-runqueue-cycle-6-at-862f703). Gremlins' `initial_instrument` (5681fc2) added one use of pulse record 22, so `test_pulse_phase_shortfall` pinned 1344 against 1345 from v0.5.522 on; that commit ran only test_output_sha, test_commando and test_claude_md_figures, so the full suite on the cycle-6 merge was the first to see it. With 5681fc2^'s presets the file passes.

## The 0.5.524 drain (2026-10-09, at 7d02efe)

Historical figures from the run records, `-t 180`, under presets unless stated.

* **A row of three ticks holds a store on alternating ticks, so the program is keyed on the row's parity** (`note-rise-row-parity`). A store every second tick against a 3-tick row lands on tick 0, 1 or 2, or on 0 and 2; Crazy_Comets' and Chimera's rises had been declined outright. Crazy_Comets depth_ratio 0.207 -> 0.795. The first build spent 117 of 120 free wavetable rows and starved the past-table split, which only the full suite saw; the rise now rebuilds with the split's shortfall held back.
* **Two arms that fix the measured defect and cost more than it** (`drum-release-and-adparam`): release nibble 0 on drum records removes the envelope wrap (Rasputin attacks within 5 lines of the rise 0.019 -> 0.864) but cuts the ring after gate-off (`adsr_exact` -24 pp on 28 files); `gt2reloc -A0000` moves no byte because every preset carries `no_hard_restart`.
* **A test reading a generated artefact pins whatever the artefact last said** (finish of the 0.5.523 commits): the routine `presets.py` run moved Rasputin to `max_rows` 94, and `test_pattern_budget`'s Rasputin case, which needs patterns past 256 packed bytes, stopped reproducing. The regeneration commit ran no tests. The case now pins its measured configuration; run the suite after a presets regeneration, not only after a converter change.
* Built off by default, not adopted: `--sfx-drum-bandpass` (a listening check is open). Held: `--adsr-prime` (its agent advises against). Inert: the init-instrument entry walk (0 of 89 files move). Already met: the past-table variant split (0 residual visits on all 11 files; Commando held by name).
* **A fixed attack pitch on `$40`-only records moves the slide count and no pitch frame** (`fixed-attack-pitch-40-only-records`, measured at 7d02efe): Lightforce slides 1946 -> 1866 (original 2100) while pitch frames agree 64/64. Knucklebusters' records play only in subtune 0 at 418 s and 513 s, off the traced window, and there the played note equals the fixed pitch ($2BD6), so the emission is neutral.
* **Most originals are prompt from rise to attack; three are late themselves** (`adsr-attack-delay-fix-candidates`, rise census at 7d02efe): 9 of the 12 files measured are prompt in the original, because the player zeroes ADSR at every note-off and writes the real ADSR after the gate. Delta (597/598), Pandora (8/8) and Sanxion (105/205) are late in the original too, so lateness on those three is not a conversion defect. The census read ENV3 from a VICE dump with the voice swapped onto voice 3; that dump's ADSR word is `(AD<<8|SR)`, and a sign-extending read destroys the AD byte whenever SR >= $80.

## The 0.5.525-0.5.531 drains (2026-10-09..12, cycles 8-14, at 0d18fce..5c5e0c0)

Historical figures from the run records, `-t 180`, under presets unless stated; each carries the head it was measured at.

* **A per-record rate fed by a dynamic outer gate is weighted by sounding time** (`rasputin-dynamic-outer-gate-pulse-rate`, 0d18fce). Rasputin's outer-gate reload comes from the track, so its triangle sweep runs `128*R/(R+1)` a frame per tempo section (R2 85.3 ... R120 127.5); `track_set_tick_ratios` (goatwriter/pulse.py) gives each record the clock it sounds at, weighted by the seconds record 0 sounds under each section: packed 128 -> 122 against the original's 121.0. The "complete legs" reading is long-note-weighted (109 against 121 time-weighted), so the two are not interchangeable. `--pulse-phase` (`_phase_sweep_params`) does not read the ratio; Rasputin does not ship it. One speed per record cannot follow R mid-song: +43% at R=2, -4% at R=120 (opened as `rasputin-triangle-per-section-clones`).
* **Two voices stepping one triangle record in opposite directions put it back every tick, so each reads a constant** (`devils-galop-two-voice-triangle-hold`, f75cc7f; METHOD 7.hhhhhhhh). The routine writes the pulse register only on a tick it stepped; voice 1 steps first and reads W-step, voice 0 reads W. A `(w, d)` pair cannot say "hold", so a hold is the phase `(opening_width, HOLD+k)`. Devils_Galop v0 12-frame agreement 66/624 -> 623/624 under forced pulse_phase; no shipped preset moves.
* **An index-shape match can belong to another player in the same file** (`one-on-one-instrument-index-shape`, 6f346b6). One_on_One holds four players; `INSTRUMENT_INDEX_SHAPE`'s first match (3x ASL, stride 8, array `$3689`, image `3F 42 88`) is not the tune player (stride 16, 4x ASL, array `$1199` -> `0F 0F 0F`). Powerplay_Hockey has the same defect. `detect._reconcile_instrument_index` checks the array's table against `det.instr_start` and reads the stride-16 shape where they disagree; in 75 of the 77 matching files the first match already named the right table. Detection fields only: no file moves under presets. `tests/test_init_instrument.py` had pinned the wrong values.
* **The reset idiom's literal and the initial-instrument image disagree on 34 of 36 site files** (`reset-idiom-image-vs-literal`, 6f346b6, census `python/reset_idiom_census.py --all`): 51 files carry a strict reset site, 36 of them an image shape, and 34 of those images differ from the literal the reset stores. The image reading is wrong for them; the two files shipping `initial_instrument` at v0.5.531 are Delta_Mix-E-Load_loader and Gremlins (hand-recorded at v0.5.522), and the census finds no reset site in either (C:/t/reset-idiom-image-vs-literal/census_all.txt). The correction is the task's remaining half. **RETRACTED at 8618f82** (`reset-idiom-image-vs-literal`, v0.5.535): "The correction is the task's remaining half" was wrong -- the correction had landed at v0.5.524 (0d4a2e5), where `tracks._initial_for` returns `det.init_instrument` (the init-written literal) before it consults the image, so `apply_initial_instruments` never started a voice on the image for these files. See the 0.5.535-0.5.538 section.
* **A legato clone whose wavetable opens on a waveform takes firstwave 0** (`note-flag-legato-clone-firstwave-gate`, 6f346b6). Goattracker's init call writes only the firstwave byte and the pitch arrives a call later (`player.s` `mt_loadregswaveonly`), so a clone at `waveform|1` put the record's waveform and gate on the OLD pitch one frame early; the original (Monty `$E5A3`/`$E7F7`) writes them with the frequency in one frame. Trans-Atlantic sub 0 voice 2 frames 6494/6592/6883/6981 now change waveform and pitch together; 17 files move, the wave column within 4e-4.
* **Samantha_Fox_Strip_Poker's classic vibrato does run** (`samantha-fox-vibrato-never-runs`, 5c5e0c0). The earlier census reading ("never runs the add loop") held only for subtunes 0-7 and 13; over 3000 frames the split executes 142, 2980, 1261, 178 and 166 times on subtunes 8-12, so detect keeps counting the file. The figure came from scratch census files (`C:/t/classic-vibrato-census-unresolved/dyn3000.txt`, `census2.txt`), not from a doc in this repo; whether the modulation reaches the SID register is opened as `samantha-fox-vibrato-siddump-subtune9`.
* **About a tenth of the original-only ties sit on our firstwave frame** (`mega-0a06-six-frame-note-frame5`). Re-taken from build/fidelity.json at v0.5.531 (stamp checked, `-t 180`, presets): `tie_orig_only_firstwave` sums to 23551 of 226884 `tie_orig_only` frames over the 95 rows, 479 of 2698 on Mega_Apocalypse (the run record's 23568 of 229180 came from an unchecked stamp). Letting the firstwave frame carry the step is opened behind an option (`firstwave-frame-carries-arp-step`).

## The 0.5.532-0.5.534 drains (2026-10-12..13, cycles 15-17, at d29fbb5..0421071)

Historical figures from the run records, `-t 180`, under presets unless stated; each carries the head it was measured at.

* **A tied row casts no vote in the nibble gate and arpeggio walks** (`gate-majority-counts-tied-notes`, 0421071, v0.5.534). `nibble_arp_phases` and `nibble_gate_phases` (goatwriter/arpeggio.py) now skip `CMD_TONEPORTA 00` rows, as `fixed_arp_phases` already did. Las_Vegas_Video_Poker's GT 18/20/21 residues move to 3 and one gate clone goes (13816 -> 13741 bytes); with the ties out of the vote its tie rows land off their record's residue, so `tie_restart` no longer moves it and `presets.LIVE_ON['tie_restart']` falls 26 -> 25. No trace difference on subtune 0.
* **A pattern's last event is measured to its successor's first event** (`chimera-record8-drum-on-last-event`, 0421071, v0.5.534). `median_played_durations` dropped the last event of every pattern; `patterns._pattern_successors` (next orderlist entry, a REPEAT's own pattern, the `$FF` restart target) now supplies the rows to the successor's first event. Chimera record 8, every note of which is a last event, gets `note_rows` 1 and the one-row rule removes its drum: noise frames 2562 -> 2508 against the original's 2644. Gerry_the_Germ travel 0.88 -> 0.95, Human_Race tie 0.84 -> 1.04; no column regressed.
* **Mega_Apocalypse's 12-frame `$09F9` notes lose their last opcode to a Goattracker limit** (`mega-09f9-12-frame-prep-frame`, e16bddb, v0.5.533). The new-note init call never runs the wavetable (`player.s`: `mt_newnoteinit` branches to `mt_loadregswaveonly`), and the note's last opcode is lost. Both reachable fixes measured worse: a real firstwave 3,7 took melody 0.933 -> 0.749, merging a duplicate set took depth 1.009 -> 0.726. No change shipped.
* **IK_plus' 1.78x over-bend on `$00C9` is a metric artefact** (`ik-00c9-vibrato-overbend`, e16bddb, v0.5.533). The bend is counted on a latched, released-out tail where the original parks waveform `$08` and ADSR `0000`; nothing audible bends. Rest-wave arms traded bend for wave and none beat the base on aud. A bend metric that excludes the released tail is opened for main.
* **Dragons_Lair_Part_II swaps a per-subtune pattern bank in at init** (`dragons-lair-unmatched-subtunes`, 0421071, v0.5.534). Init copies `$AF80` pages over `$BE00`/`$BF00` per subtune, and the static window is PSID 5's bank, so subtunes 0, 1, 3, 4, 5 and 6 are converted from the wrong patterns; with the window patched by hand their melody reads 98-100% against 3-10%. The bank table is pinned in `tests/test_dragons_lair_banks.py`; the per-subtune bank reader is open (`dragons-lair-banked-subtunes-shipping`).
* **A vibrated record gets no closing travel at any `-S`** (`s2-closing-travel-vibrated-records`, d29fbb5, v0.5.532). The exclusion covered `-S1` only; `_wave_program_entries` now skips the closing travel for a record the player vibrates at every multiplier. Only Kings_of_the_Beach_intro (`-S5`) moved; no fidelity column moved.

## The 0.5.535-0.5.538 drains (2026-10-13..14, cycles 19-22, at 8618f82..1aae7cc)

Historical figures from the run records, `-t 180`, under presets unless stated; each carries the head it was measured at.

* **The reset-idiom image-vs-literal question is closed** (`reset-idiom-image-vs-literal`, 8618f82, v0.5.535). `tracks._initial_for` has returned `det.init_instrument` (`detect._find_init_instrument`, the `LDA #imm / STA array,X / DEX / BPL` store) before the file image since v0.5.524; all 36 census site files with an image shape have `init_instrument` equal to the census literal (34 differ from the image; ACE_II and BMX_Kidz match it), and the store precedes the first read of the cell in all 36 (35 in play frame 0, I_Ball in init). Pinned in `tests/test_reset_idiom_literal_first.py`. The two earlier partial runs (6f346b6, d29fbb5) assumed the image was used. The 15 site files with no image are skipped (`det.initial_instruments` empty); whether a literal seed helps them is open (`reset-site-no-image-initial-instrument`).
* **An `nrun` `-` with noise 0/0 is a noise-free original; 0/N is the conversion dropping noise** (`nrun-noise-free-files`, 8618f82, v0.5.535). A scratch siddump-rt logging every `$D400-$D418` change after every emulated instruction (stdout byte-identical to the stock build on Commando) found no bit-`$80` waveform write in 8 of the 10 measured `-` files over their traced windows. Hollywood_or_Bust and Rock_Tells_the_Tale are the conversion's loss: Rock's original has 1655 noise frames on four ADSR keys and ours none (`rock-tells-the-tale-noise-drums`).
* **A new note resets the running effect before the row's command is read** (`command-guard-new-note-reset-audit`, 8618f82, v0.5.535). Both players do it (`gplay.c`'s new-note path, `player.s` `mt_newnoteinit`); `patterns._inherits_continuous_effect` walked command columns only and so saw a slide surviving a note, and `_slide_covered_regrid_spot` let a SETTEMPO over a note row's 1XY/2XY through. Only Nineteen and Rikky move (Rikky's shifted regrid pairs 23 -> 19), fidelity-neutral. Rule in `docs/RULES.md` (Emitting).
* **`siddump -a` is 0-based** (`past-table-split-layout-perturbation`, 1aae7cc, v0.5.538). The earlier layout A/B (`past-table-variant-record-split`) read 0 on six split files for two harness reasons: forced `pulse_phase` changed neither the `.sng` nor the packed size on 5 of the 6 (a null perturbation), and its `-a1..-a{n}` loop never traced subtune 0 (Star_Paws' only overflow is orderlist 0). With gt2reloc `-E1/-D1/-B1` layout shifts the dependence is measured and pinned in `tests/test_past_table_split_layout_perturbation.py`. Rule in `docs/RULES.md` (Measurement discipline); an audit of other `-a{` loops is open (`siddump-a-zero-based-audit`).
* **Two multispeed gate spellings were unread** (`multispeed-call-phase-one-call-earlier`, 6f6de05, v0.5.537): a prescaled JMP-form gate (Go_Go_Dash, Lion_Heart; the fetch test 79 bytes past the landing behind a 25-byte prescaler block the file keeps off) and an entry gate whose counter is in zero page (Spellbound, Samantha_Fox). `goatwriter.call_phase` reads both from the player bytes; Go_Go_Dash and Spellbound onset_timing .555 -> 1.000 and .599 -> 1.000. An init phase is uniform over 0..m-1, so a call-phase shift translates the census window and cannot concentrate it at 0.
* **Rasputin's EOR toggle is clocked by the outer gate's working calls** (`rasputin-eor-five-call-residue-offset`, 1aae7cc, v0.5.538), restarted by `$FE nn` and skipping one frame in R+1; modelled per gate-cycle position for R=2/3/5, 376/376 record-10 notes predicted, wave .8737 -> .8786. The ring still toggles once more on each note's last tick (`rasputin-eor-extra-toggle-on-note-end`).

## Main-lane records, cycles 35+ (2026-10-16)

* **A triangle's "all sweep frames" shortfall at -S2 is a turn folded into a frame, not lost travel** (`tri-turn-frame-dilution`, 9a0a452; recorded as `docs-tri-turn-fold` at v0.5.558). Rasputin record 0 traced 115.2 a frame over all sweep frames against the 122 emitted. Its program is `(137,0)` then legs of 23 calls at +/-61 at mult 2, and `player.s` steps on every call: the jump resolves on the same call as the previous entry's last step (`mt_nextpulsestep`), a new entry steps on the call that loads it, and the only no-step call is the Set at note start. So real travel is 61 a call, 122 a frame, turns included. A 23-call leg is odd, so one turn a 23-frame cycle lands mid-frame, where a -61 and a +61 net 0: the per-frame deltas read `122 x10, -122 x11, 0, 122 x11, -122 x11, 0`, identical in a call-level model (`C:/t/tri-turn-frame-dilution/model.py`) and in the packed trace. The steady mean is 22 x 122 / 23 = 116.8, and the 115.2 is that less the note-start Set and the dropped frames. Record 11's legs are 14 calls, even, and do not fold. Making record 0's legs even would move the band one 61-step (~4%) to remove a fold the SID never hears; the remedy, if one is wanted, is a metric counting travel per call, not a converter change. The rule: **a per-frame net delta cancels at a vertex inside the frame; check leg length against `multiplier` before calling a sweep metric's shortfall travel.**

* **A rate on a clock the track reloads gets clock-class clones, not one speed** (`rasputin-triangle-per-section-clones`, 9a0a452; recorded as `docs-tri-clock` at v0.5.560). Rasputin's `$FE nn` reloads its outer gate per section (R 2, 3, 5, 10, 60, 120, 6, 2), and a pulse program is per instrument, so `track_set_tick_ratios`' one time-weighted speed (record 0 x1.057, 61 a call) ran +48/+32/+16% fast on complete legs at R 2/3/5. `goatwriter/tri_clock.py` clones the record for notes whose clock that speed misses by more than `CLOCK_BAND` (7%), at most `MAX_CLOCK_CLASSES` (3) a record, numbered and appended after every other pass (`tri_clock_clones`, just before the tables are written): classes x1.196, x1.321, x1.490, speeds 53/48/43. Packed at -S2 against the original at -m1, 310 s, voice 0, complete legs original/base/new: R2 82.3/122.0/86.0, R3 92.2/122.0/96.0, R5 105.3/122.0/106.0, R60 121.3/122.0/122.0; R60/R120 stay on the record's own program. Two reading cautions from the same run: **the complete-legs metric is long-note weighted** (109 against 121 time-weighted for the whole song), so it and the time-weighted mean are not interchangeable; and **widening the sweep filter's median band (40..260) lets non-triangle segments into the R6 section**, which then reads +23.6% in base and new alike -- not a figure to fit. The all-sweep-frames shortfall at R60/R120 (0.907, 0.902) is the turn fold above, not a rate error.

* **The from-zero attack stall is reSID's one-clock decay window, and a rig with the screen on cannot see it** (`resid-from-zero-envelope-mechanism`, 5813a45; recorded as `record-the-mechanism-in-docs-lessons-md` at v0.5.562). This retracts `adsr-attack-delay-fix-candidates` (7d02efe): "the mechanism stays unnamed because VICE 3.9's resid source is not on disk and the 0.16 copies model none of it". reSID's `EnvelopeGenerator` (`envelope.cc` `writeCONTROL_REG`, `envelope.h` `state_change()`) installs the ATTACK period one clock after a gate-on write, so for exactly one clock the rate counter is compared against the DECAY period. With A=0 (attack period 8) and the hard-restart hold R=0 (release period 8), a write landing where `rate_counter == 8` without the reset flag set fails to flag (D != 0), the counter steps to 9, above the restored period 8, and the ADSR delay bug runs it to `0x7fff` and round: 32771 cycles, about 520 lines, before the first attack step. That is 1 of 9 counter phases (about 7%); a following rise inside the stall cascades, lifting the rate to 11-19% in the rigs. A Python port of the single-cycle clock (`C:/t/resid-from-zero-envelope-mechanism/w/envmodel.py`) agrees with vsid 3.9 rise for rise: GT order AD=$01 SR=$00 24/164 late in VICE, 24/163 in the model, no rise late on one side only; D=0, A=4 and Hubbard's gate-then-ADSR order give 0 on both; stall length within 0.83 line over 27 late rises; making the decay period equal the attack period in the window removes every late rise. **Two corrections to the earlier figures:** that rig left the VIC screen on, so badline DMA stole cycles and no cycle model could line up (writing `$D011=$0B` makes the timeline exact, rise spacing 366.4 lines against 366.45); and its 100-line "late" threshold mixed real delays with iterations that never rose before gate-off -- D=F, recorded 25 late there, gives 0 of 127 from-zero rises in the corrected rig. The exposure is A=0 with D != 0 (more generally release period >= attack period); A >= 1 is immune. **No sound-neutral fix exists in Goattracker:** `player.s` writes SR, AD, then the control register (883, 893, 1358-1372), so the original's gate-first order is not expressible; priming D:=A and restoring AD by a wavetable `$F5` removes the stall but lands after the attack at every multiplier (calls are 19656/S cycles apart, 2457 at -S8, over the 2295-cycle attack) and flattens decay for S<F; a permanent D:=A is neutral only at S=F. In the corpus under presets 1101 of 2506 instruments are exposed, 978 of them S<F; 34255 of 50047 instrument-naming note-ons use an exposed instrument, 2882 of those S=F. The rule: **a cycle-level envelope claim needs a rig with badlines off before its numbers mean anything, and a chip quirk named in the emulator's source is replayed against the emulator before it is called unnamed or fixed.**

* **A regeneration moved two shipped shapes on size alone, and the smaller file had lost a feature** (v0.5.563 -> v0.5.564). After cycle 39 merged `note_rise._isolate`, the plain `presets.py` run re-picked Human_Race `max_rows` 128 -> 94 (25292 against 25405 bytes, the same 5 subtunes and 21036 played rows) and Game_Killer `dedup` true -> false (12790 bytes each; a tie keeps the first combination tried). The `-t 180 --sound` A/B on the default subtune saw nothing worth refusing (Game_Killer aud .9235 -> .9223, Human_Race bend .955 -> .981), and fde80d0 was committed WITHOUT the full suite. The suite on the next commit then failed six tests: at 94 rows the slicing leaves Human_Race no pattern room for the rest-row copies (`252 store row(s)` instead of 258, no `pattern copy(ies)` line), and `test_triangle_lockstep` read its pulse-window class (2,1) at 30 of 120 frames where 128 rows give 63 -- subtunes the fidelity row never scores. `best_options` now keeps the shipped shape wherever it plays as many subtunes and rows as the winner, and the two entries were restored. The rules: **a byte-size tie-break rewards a file for doing less**, and **run the full suite after every presets regeneration, including the one an A/B already looked at** (the A/B measures one subtune; the suite pins the others).

* **A probe that traces a fixed `-t` window without `fidelity.original_ended` charges our surplus to a subtune whose original has stopped, and one quoted bend figure is retracted** (`fidelity-diag-harnesses-window`, measured at 3fabf47, v0.5.569; supersedes the figure in `file-wide-short-row-costs`, 2b64d25). The audit covered every scratch probe that quotes `bend` or `slides` in `runs.jsonl` and traces a fixed window: the `bendsplit.py` family (`nf = 180 * 50`; Mega_Apocalypse, whose original does not end inside 180 s), `diag.py` of `file-wide-short-row-costs` and of `real-firstwave-stale-init-mid-slide` (both fixed 180 s), and `perinst.py` (Las_Vegas_Video_Poker, which already uses its own 107 s window). Against `build/fidelity.json` only 14 of 95 matched rows have an original that ends inside the window, and none of the other probes' subjects is among them except Las_Vegas, so the only figure over music the original had already stopped playing is one: **retracted, `file-wide-short-row-costs`'s Monty "s1 bend 2330 -> 1557" (the rejected per-record-rows experiment).** Subtune 1's original stops at frame 431 (window 8 s by `original_ended`); the fixed 180 s window scored 8999 frames of our last note still vibrating against 431 of the original (`monty-classic-vibrato-bend-15x`: orig_bend 41196, our_bend 960209). Its window-correct values are the real harness's: base s1 bend 0.927, and 0.652 with the experiment (`vibrato-layout-record-row-calls`, f28b063), i.e. the experiment moved s1 bend further from 1, not from 2330 to 1557, and the "1557" was never a depth. Re-taken with the same `fidelity.compare` at 3fabf47, once at a fixed 180 s and once at `original_ended`'s window, per Monty subtune: s0 0.743 (full window, nothing to cut), s1 1.075 -> 0.927 (8 s), s2 0.997 -> 0.844 (10 s), s3 0.886 -> 0.871 (7 s), s4 0.895 -> 0.892 (9 s), s5 0.854 = (9 s), s7 0.625 -> 0.684 (8 s), s8 0.803 = (6 s), s9 0.718 -> 0.700 (9 s), s10 1.142 = (9 s), s11 0.639 = (8 s), s12 0.519 = (12 s), s6 no bends in the original. The 2330 itself no longer reproduces on the tree (the ringing past the tune end was closed by `converted-tune-end-keeps-last-note-ringing`, 7ee69be), so it is historical twice over. **Stands, because the subtune runs the full window:** Monty s0 "bend 95.0 -> 83.9" and "tie 82.0 -> 96.0", Gerry_the_Germ s0-s6 and Human_Race s0-s4 and 5_Title_Tunes s0-s4 (none ends inside 180 s, so fixed 180 s and the harness window are the same window); the figures quoted from the real harness (`--baseline`, `tick0-retake-on-append-ladder`, `global-triangle-vibrato-tick0`) were windowed by construction. **Not re-taken:** the s10 and s12 melody figures quoted from the same `diag.py` (s10 ends at 9 s, s12 at 12 s) -- `vibrato-layout-record-row-calls` reproduces s10's through the real harness (-0.021), s12's "unchanged" has no windowed counterpart. **Opened, not settled here:** Gerry_the_Germ s0 reads bend 3.385 over a full 180 s window on the current tree; `original_ended` finds no ending, so it is not this artefact, and no task records it. The rule stays the one in the length-rule entry above (`original_ended` shortens the window; a probe that skips it measures our restart): a probe that wraps `run_siddump` must call `original_ended` on its own original trace before it quotes a ratio, and say the window beside the figure.

* **A CIA-timed original packed on the VBI played 1.1969x slow, and every siddump column agreed with it** (`cia-timed-tunes-play-too-slow`, at 03eb34f, v0.5.583; heard by ear 2026-10-17 on Confuzion and Human_Race). A PSID speed bit means CIA 1 timer A at the KERNAL's `$4025` latch, 985248/16422 = 59.996 Hz on PAL. gt2reloc writes speed `$00000000` at -S1 and a stub at `$4CC7/S` above it (greloc.c:140, 1606-1659); `player.s` never touches `$DC04/$DC05`. Measured under sidplayfp with a probe PSID toggling `$D418` each call (`C:/t/cia-tempo/probe.py`): VBI 50.114 Hz, CIA with no timer write 59.983 Hz, CIA after an explicit `$4025` 59.983 Hz, after `$2663` 100.229 Hz (all 0.02% low by the same factor). Tempo-matched renders, ours against the original, 40 s (`C:/t/cia-tempo/tempo.py`): 1.1975 on Confuzion, Battle_of_Britain (-S2), Human_Race s0-s3, 5_Title_Tunes s2 and Commodore_64_Music_Examples s1; 1.000 on Human_Race s4 and every VBI file; 1.000 everywhere after `pack_sid(original=sid)` (`call_rate.retime_packed`: speed bits at -S1, the stub re-latched at -S2). Packed bytes moved on those 5 files only, the `.sng` on none (89 compared). `-t 180 --sound`, default subtune, aud/loud before -> after: Confuzion .709/.741 -> .787/.785, Human_Race .878/.926 -> .923/.961, Battle_of_Britain .868/.895 -> .929/.937, Commodore_64_Music_Examples .803/.902 -> .921/.933; melody and drift unchanged to the digit, because siddump calls both sides once a row (siddump.c:309/325). So **`aud` is not blind to a 20% clock error**, whatever its Dimension text says about the 3b091c0 one. The rule: **a trace in ticks cannot see the clock issuing them; the rate is a header fact and is read off both headers** (the `rate` column).

## The 0.5.597-0.5.607 drain (2026-10-24..25, at 70e9bf0..03a494f): the blind-spot columns

Evidence for the three durable rules CLAUDE.md's "Measurement discipline" now
carries as headlines. Every figure carries its version; none is live.

- **An alignment search over a long render and a short one aligns on the long
  one's tail.** `sound_calibrate.rerender_movements` called
  `sound.align(feats, b)` with the 180 s cached render and a 60 s repeat render;
  the envelope correlation zero-pads `b`, so 120 s of `a` that `b` cannot match
  decided the lag. At v0.5.597 Last_V8's two identical `--delay=0` renders
  (`aud` .99995 at lag 0, verified by hand) aligned -165 hops apart (`aud`
  .8813) and read a re-render movement of 0.1187, which became the calibration's
  noise floor for every tune while the other 13 approved tunes re-rendered at
  0.0000-0.0002; `5_Title_Tunes`'s known-bad build (+0.0148) then fell "inside
  the render floor". Cutting the cached features to the repeat's frame count
  first returns lag 0: v0.5.605, noise floor 0.0095, PASS, all three known-bad
  builds seen. `tests/test_sound_calibrate.py::test_rerender_aligns_on_the_extent_the_repeat_render_covers`
  failed at 0.1415 before the fix. **The rule: align like with like; cut the
  longer side to the shorter's extent before a search, and check a surprising
  floor against one hand-scored pair before adopting it.**

- **A statistic that finds a deficit by comparing a series to its own median
  cannot find a uniform one, and a floor under single-sample scatter finds
  noise.** The first `aud_first_dip_s` attempt (never merged: its patch was
  built on the v0.5.598 tree and held) took the first of three consecutive seconds below the song's median
  by more than the 0.0095 shift floor. On real build pairs it read second 0 on
  W_A_R's whole render and on both *good* builds (their opening seconds simply
  score below their median), and a spurious second 27-28 on Action_Biker
  0.5.371, whose deficit is uniform (it plays a different piece on the traced
  subtune) while single-second scatter is ~0.02. The replacement takes the
  lowest 8-second run and reports it only above 7 x a rolling-median scatter
  (the MAD about the global median swallowed the signal on W_A_R, .076 with the
  deficit filling half the window): W_A_R 0.5.399 located at 46 s on both
  windows, Action_Biker `flat`. The ratios are 9.9-45.6 where a stretch is real
  and 0.9-4.8 where it is not, so the margin is thin on the high side.
  **The rule: validate a locator on a known-bad pair whose deficit is uniform and
  on a known-good build, not only on the case it was designed for.**

- **A lag estimated on a song's opening anchors every lag-sensitive column on
  the body, and one anchor is not a clock.** `onset_timing` compared our gate
  rises against `startup_lag`, which anchors on the *pitched* frame; GoatTracker
  raises the gate one frame earlier, so Pygmies_Revenge, Pacific_Coast,
  Radio_ACE and Hollywood_or_Bust read 0.0 (v0.5.601 subtracts
  `pitch_anchor_shift`: 0.0 -> 1.0 on all four; 10 of 95 files moved, none by a
  per-attack rule, which was tried first and moved 65 of 95 with false late
  notes). The residue is not a lag: I_Ball under `regrid_full_debt` (v0.5.603)
  went `onset_timing` .291 -> .126 while drift fell +3.06 -> 0.00 per 1000,
  because the opening sits 2 frames later than the body (scored at lag 4 it reads
  .309); Sigma_Seven's per-note delta random-walks between 1 and 4 frames because
  `regrid_tempos` places the extra call by pattern geometry (v0.5.601 record:
  `regrid_per_play` would lift it .223 -> .535, unadopted, approved by ear).
  **The rule: before calling a drop in a lag-sensitive column real, score it at
  neighbouring lags and look at the per-note delta.**

- **The scratch-path rule held, with one exception to remember.** Every
  worktree agent in this drain was told to copy `siddump.exe`, to keep probes in
  a task-named directory, and not to discard tree changes; none did. A
  `--workdir` typo made one stray sibling directory (`C:/t/...-melodyw`), and a
  `--vice` probe overwrote the shared default dump `C:/t/vice_dump.txt`:
  `vicetrace.run` should always be given `out=`.

- **The suite is parallel-safe except for the render cache.** `sound.render_cached`
  writes its WAV in place, so under `pytest -n 12` two workers could read a
  half-written render; `tests/conftest.py` takes a lock file in `build/audio`
  around it. 3079.86 s serial -> 834.89 s (v0.5.604), the same 7148 passed and
  25 skipped, the same skip locations; the floor is one 417 s test.

## What `-t 180` could not see (v0.5.747, 2026-12-23; historical)

At `-t 600` on v0.5.746 Knucklebusters_1 played 2421 of 3417 attacks and read .68 aud in its last minute, while every note matched at `-t 180`. A notes-only check of all 93 scored rows took 3 minutes and found real late losses in five songs. Warhawk and Pandora also scored lower with equal note counts: the matcher had aligned on the wrong repeat. Two harness runs over the same song at once hit the render-cache race above (an empty recording, a shape error in `_scored_sounding`); the same run alone was clean.
